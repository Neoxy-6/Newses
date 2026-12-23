"""爬取策略：自動學習（RSS 偵測 → 連結分群 → 交給 Qwen 判斷）與套用。

策略格式（存在 sources.strategy）：
  {"type": "rss",  "feed_url": "..."}
  {"type": "html", "list_url": "...", "selectors": ["div.list > ul > li > a", ...],
   "url_patterns": ["^/news/\\d+$", ...], "reason": "..."}
"""
from __future__ import annotations

import calendar
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup, Tag

from .. import kinds
from ..llm import client as llm
from . import browser, diagnose, fetch
from . import forum as forum_mod

COMMON_FEED_PATHS = ["/rss", "/feed", "/rss.xml", "/feed.xml", "/atom.xml", "/index.xml", "/rss/",
                     "/latest.rss"]  # latest.rss：Discourse 論壇
MAX_FEEDS = 10  # 一頁最多試幾個 RSS
MIN_TITLE_LEN = 6
MAX_GROUPS_FOR_LLM = 10


@dataclass
class Link:
    url: str
    title: str
    updated: str = ""  # 列表上這一則最後更新（最後回覆）的時間，ISO 格式；列表沒寫就空白
    published: str = ""  # RSS 標示的發布時間，比從文章頁猜的準
    pinned: bool = False  # 列表上標成置頂或公告
    replies: int = 0  # 列表或 RSS 標示的留言數


@dataclass
class LearnResult:
    ok: bool
    strategy: dict
    site_name: str = ""
    samples: list[Link] = field(default_factory=list)
    message: str = ""
    problem: "diagnose.Problem | None" = None  # 失敗原因與建議
    site_type: str = ""  # 看過頁面後判斷的類型（kinds.KINDS）；空白表示只能從網址猜
    note: str = ""  # 成功但值得提醒的事，例如 AI 沒啟動只能用規則判斷


def _fail(p: "diagnose.Problem", name: str = "", strategy: dict | None = None, samples=None) -> LearnResult:
    return LearnResult(False, strategy or {}, name, samples or [], f"{p.title}：{p.detail}", p)


# ---------------- 工具 ----------------

def _domain(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _same_site(url: str, base: str) -> bool:
    a, b = _domain(url), _domain(base)
    return bool(a) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def _looks_like_feed(res: fetch.FetchResult) -> bool:
    ct = res.content_type.lower()
    head = res.body[:500].lstrip().lower()
    return (
        "xml" in ct or "rss" in ct or "atom" in ct
        or head.startswith(b"<?xml") or head.startswith(b"<rss") or head.startswith(b"<feed")
    )


def parse_feed(body: bytes) -> list[Link]:
    d = feedparser.parse(body)
    out = []
    for e in d.entries:
        link = _clean_url(e.get("link") or "")
        title = (e.get("title") or "").strip()
        if link and title:
            out.append(Link(link, title, published=_feed_time(e), replies=_feed_replies(e)))
    return out


def _feed_time(e) -> str:
    t = e.get("published_parsed") or e.get("updated_parsed")
    if not t:
        return ""
    return datetime.fromtimestamp(calendar.timegm(t)).isoformat()


# 「Replies: 33」或「33 replies」；前面是冒號的不算（「11:14 Replies: 33」的 14 是時間）
_REPLY_LABEL = re.compile(r"(?:replies|回[覆應]數?|留言數?)\s*[:：]\s*(\d[\d,]*)", re.I)
_REPLY_COUNT = re.compile(r"(?<![\d.,:])(\d[\d,]*)\s*(?:篇貼文|則?回[覆應]|則?留言|replies|reply|posts?|comments?)\b", re.I)


def _reply_count(text: str) -> int:
    t = re.sub(r"\s+", " ", text)
    m = _REPLY_LABEL.search(t) or _REPLY_COUNT.search(t)
    return int(m.group(1).replace(",", "")) if m else 0


def _feed_replies(e) -> int:
    n = str(e.get("slash_comments") or "")
    if n.isdigit():
        return int(n)
    # Discourse 的 RSS 在摘要最後寫「3 posts - 2 participants」，第一篇是原 PO
    m = re.search(r"(\d+) posts? - \d+ participants?", e.get("summary") or "")
    return max(0, int(m.group(1)) - 1) if m else 0


# 同一篇文章，網址後面卻每次不同的部分：連線編號（phpBB 的 sid）、目前回覆數（巴哈的 tnum）、跳到最新一則（action=new、?page=4#post_74）
_VOLATILE = re.compile(r"(?<=[?&])(?:sid|s|PHPSESSID)=[0-9a-f]{16,}(?:&|$)|(?<=[?&])action=(?:new|lastpost)(?:&|$)"
                       r"|(?<=[?&])tnum=\d+(?:&|$)|(?<=[?&])last=1(?:&|$)", re.I)


def _clean_url(url: str) -> str:
    """去掉網址裡會變動的部分，免得同一篇每次都被當成新文章。"""
    base, _, frag = url.partition("#")
    if frag.startswith(("!", "/")):  # 有些網站用 #! 或 #/ 當成真正的路徑
        return url
    base = _VOLATILE.sub("", base).rstrip("?&")
    if re.search(r"/t/[^/]+/\d+\?page=\d+$", base):  # Discourse 主題的第幾頁
        base = base.split("?")[0]
    return base


def guess_site_type(url: str) -> str:
    """從網址猜來源類型（使用者加入時可以改）。"""
    return kinds.guess(url)


def _site_name(soup: BeautifulSoup, url: str) -> str:
    m = re.match(r"https?://(?:www\.)?ptt\.cc/bbs/([^/]+)/", url)
    if m:
        return f"PTT {m.group(1)} 板"
    og = soup.find("meta", attrs={"property": "og:site_name"})
    if og and og.get("content"):
        return og["content"].strip()
    if soup.title and soup.title.string:
        # 英文字裡的連字號（Counter-Strike）不是分隔
        t = re.split(r"\s*(?:[|–—_｜]|(?<![A-Za-z])-|-(?![A-Za-z]))\s*", soup.title.string.strip())
        return (t[-1] if len(t) > 1 else t[0])[:40]
    return _domain(url)


# ---------------- RSS 偵測 ----------------

def _try_feed(url: str) -> list[Link]:
    try:
        res = fetch.get(url)
    except Exception:
        return []
    if not _looks_like_feed(res):
        return []
    return parse_feed(res.body)


def discover_feed(page_url: str, soup: BeautifulSoup) -> tuple[str, list[Link]] | None:
    cands: list[str] = []
    path = urlparse(page_url).path
    # Discourse 論壇的單一分類：頁面只標示全站 RSS，這個分類自己的 RSS 是網址加 .rss
    category = page_url.split("?")[0].rstrip("/") + ".rss" if re.fullmatch(r"/c/.+/\d+/?", path) else ""
    if category:
        links = _try_feed(category)
        if len(links) >= 3:
            return category, links
    for ln in soup.find_all("link", rel=lambda v: v and "alternate" in v):
        t = (ln.get("type") or "").lower()
        if ("rss" in t or "atom" in t) and ln.get("href"):
            cands.append(urljoin(page_url, ln["href"]))
    # 只有首頁才猜常見路徑，避免分類頁誤用全站 RSS
    if urlparse(page_url).path in ("", "/"):
        root = f"{urlparse(page_url).scheme}://{urlparse(page_url).netloc}"
        cands += [root + p for p in COMMON_FEED_PATHS]
    # 頁面可能標示好幾個 RSS（全站、部落格、其他專案），挑標題真的出現在這一頁上最多的；都沒有就用第一個
    cands.sort(key=lambda c: c.endswith("/posts.rss"))  # Discourse 的 posts.rss 是每一則留言，不是每一篇主題
    page_text = re.sub(r"\s+", "", soup.get_text())
    best, best_n = None, -1
    for c in list(dict.fromkeys(cands))[:MAX_FEEDS]:
        links = _try_feed(c)
        if len(links) < 3:
            continue
        n = sum(1 for l in links[:30] if re.sub(r"\s+", "", l.title) in page_text)
        if n > best_n:
            best, best_n = (c, links), n
        if n >= 3:
            break
    return best


# ---------------- HTML 連結分群 ----------------

_BAD_CLASS = re.compile(
    r"\d{3,}"
    r"|^(active|current|on|first|last|odd|even|selected|hover)$"
    r"|^css-"                                   # CSS-in-JS 產生的雜湊 class，改版就會變
    r"|^(?=[a-z0-9]*\d)(?=[a-z0-9]*[a-z])[a-z0-9]{6,}$",
    re.I,
)


def _css_ident_ok(s: str) -> bool:
    return bool(re.fullmatch(r"-?[A-Za-z_][\w-]*", s))


def _node_sel(el: Tag) -> str:
    classes = [c for c in (el.get("class") or []) if _css_ident_ok(c) and not _BAD_CLASS.search(c)]
    return el.name + "".join("." + c for c in classes[:2])


def _signature(a: Tag, depth: int = 4) -> str:
    parts = [_node_sel(a)]
    el = a.parent
    while el is not None and el.name not in (None, "body", "html", "[document]") and len(parts) < depth:
        parts.append(_node_sel(el))
        el = el.parent
    return " > ".join(reversed(parts))


_ID_SEG = re.compile(r"(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{8,}")


def _url_pattern(url: str) -> str:
    """把文章網址轉成樣式，例如 /news/aipl/202612160275.aspx → ^/news/aipl/\\d+\\.aspx$"""
    segs = []
    for seg in (urlparse(url).path or "/").split("/"):
        if _ID_SEG.fullmatch(seg):
            segs.append("[A-Za-z0-9]+")
        else:
            segs.append(re.sub(r"\d+", r"\\d+", re.escape(seg)))
    return "^" + "/".join(segs) + "$"


def _generalize_pattern(pats: list[str]) -> str | None:
    if not pats:
        return None
    pat, n = Counter(pats).most_common(1)[0]
    has_id = "\\d+" in pat or "[A-Za-z0-9]+" in pat
    return pat if n >= max(2, len(pats) // 2) and has_id else None


_ARXIV_ID = re.compile(r"^arXiv:\d{4}\.\d+$")
_BUTTON_TEXT = re.compile(r"^(view (paper|post|article)|read (more|article|post)|learn more|閱讀更多|繼續閱讀|了解更多|查看更多)\W*$", re.I)


def _anchor_title(a: Tag) -> str:
    text = a.get_text(" ", strip=True)
    if _ARXIV_ID.match(text):  # arXiv 的列表：連結是編號，論文標題在下一格
        row = a.find_parent("dt")
        near = row and row.find_next_sibling("dd")
        near = near and near.select_one(".list-title")
        return re.sub(r"^Title:\s*|\s+", lambda m: "" if m.group().startswith("Title") else " ",
                      near.get_text(" ", strip=True)) if near else text
    if len(text) < MIN_TITLE_LEN:
        text = (a.get("title") or "").strip() or text
    if _BUTTON_TEXT.match(text):
        text = ""  # 「View paper」「閱讀更多」是按鈕，標題在旁邊
    if not text and a.parent is not None:
        # 整列蓋一層空的連結，標題寫在旁邊（Steam 討論區）
        near = a.parent.select_one('[class*="topic_name"], [class*="title"], h2, h3, h4')
        text = near.get_text(" ", strip=True) if near else ""
    return re.sub(r"\s+", " ", text)


def collect_groups(soup: BeautifulSoup, page_url: str) -> list[dict]:
    groups: dict[str, list[Link]] = defaultdict(list)
    seen_url: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        url = _clean_url(urljoin(page_url, href).split("#")[0])
        if not url.startswith("http") or not _same_site(url, page_url) or url.rstrip("/") == page_url.rstrip("/"):
            continue
        title = _anchor_title(a)
        if len(title) < MIN_TITLE_LEN:
            continue
        sig = _signature(a)
        if url in seen_url:
            continue
        seen_url.add(url)
        groups[sig].append(Link(url, title))

    out = []
    for sig, links in groups.items():
        # 文字幾乎都一樣（「查看最後的貼文」「閱讀更多」）的是按鈕，不是標題
        if len(links) < 3 or len({l.title for l in links}) * 2 <= len(links):
            continue
        avg_len = sum(len(l.title) for l in links) / len(links)
        pats = [_url_pattern(l.url) for l in links]
        digit_ratio = sum(1 for l in links if re.search(r"\d{4,}", urlparse(l.url).path)) / len(links)
        out.append({
            "selector": sig,
            "links": links,
            "avg_len": avg_len,
            "url_pattern": _generalize_pattern(pats),
            "score": len(links) * min(avg_len, 40) * (1 + digit_ratio),
        })
    out.sort(key=lambda g: g["score"], reverse=True)
    return out


LEARN_SYSTEM = (
    "你是網頁爬蟲專家。使用者給你一個新聞網站頁面中，依 HTML 結構分群的連結清單。"
    "請判斷哪些群組是「指向單篇新聞文章」的連結（例如最新新聞列表、焦點新聞、分類新聞列表）。"
    "不要選：導覽選單、分類/標籤頁、作者頁、廣告、登入、外部服務、影音節目表、熱搜關鍵字。"
)

LEARN_SCHEMA = {
    "type": "object",
    "properties": {
        "selected": {"type": "array", "items": {"type": "integer"}},
        "reason": {"type": "string"},
    },
    "required": ["selected", "reason"],
}


def _ask_llm(page_url: str, groups: list[dict]) -> tuple[list[int], str]:
    lines = [f"頁面網址：{page_url}", ""]
    for i, g in enumerate(groups):
        lines.append(f"[群組 {i}] 共 {len(g['links'])} 個連結，CSS：{g['selector']}")
        for l in g["links"][:4]:
            lines.append(f"  - {l.title[:50]}  ({urlparse(l.url).path[:80]})")
        lines.append("")
    lines.append("請回傳 selected：所有屬於新聞文章連結的群組編號；reason：簡短說明判斷依據。")
    data = llm.chat_json(LEARN_SYSTEM, "\n".join(lines), LEARN_SCHEMA, temperature=0)
    sel = [i for i in data.get("selected", []) if isinstance(i, int) and 0 <= i < len(groups)]
    return sel, data.get("reason", "")


def learn(url: str) -> LearnResult:
    """分析使用者給的網址，產生爬取策略；失敗時說明原因。"""
    try:
        return _verified(_learn(url))
    except Exception as e:  # 任何意外都轉成看得懂的說明，不讓畫面只顯示錯誤代碼
        return _fail(diagnose.from_exception(e, url))


def _verified(r: LearnResult) -> LearnResult:
    """加入前先試讀兩篇：有些網站列表讀得到，點進去每一篇卻都要真人驗證，加了也沒用。"""
    if not r.ok or not r.samples:
        return r
    problems = []
    for l in r.samples[:2]:
        try:
            p = diagnose.check_page(fetch.get(l.url))
        except Exception as e:
            p = diagnose.from_exception(e, l.url)
        if p is None or p.code not in ("bot_check", "forbidden", "login"):
            return r
        problems.append(p)
    p = problems[0]
    return _fail(diagnose.Problem(p.code, "列表看得到，但文章讀不到",
                                  f"試讀了 {len(problems)} 篇，都不行：{p.title}。{p.detail}", p.hint),
                 r.site_name, r.strategy, r.samples)


def _page_site_type(url: str, html: str) -> str:
    return "forum" if forum_mod.is_forum_page(html) else guess_site_type(url)


_ARXIV_LIST = re.compile(r"^/(?:list|rss|atom|archive)/([\w.\-]+)")


def _arxiv(url: str) -> LearnResult | None:
    """arXiv 的分類：RSS 遇到假日是空的，改讀「最近」列表；每一頁的格式都一樣，不用問 AI。"""
    p = urlparse(url)
    m = _ARXIV_LIST.match(p.path)
    if not (p.hostname or "").endswith("arxiv.org") or not m:
        return None
    page = f"https://arxiv.org/list/{m.group(1)}/recent"
    st = {"type": "html", "list_url": page, "selectors": ['dt a[title="Abstract"]'], "url_patterns": [],
          "reason": "arXiv 分類列表"}
    links = list_links(st)
    if len(links) < 3:
        return None
    return LearnResult(True, st, f"arXiv {m.group(1)}", links[:10], "arXiv 分類列表", site_type="research")


def _learn(url: str) -> LearnResult:
    known = _arxiv(url)
    if known:
        return known
    try:
        res = fetch.get(url)
    except Exception as e:
        # 只打網域（例如 ptt.cc）時，很多網站的憑證只涵蓋 www.，自動改用 www. 再試一次
        p = urlparse(url)
        if p.hostname and not p.hostname.startswith("www.") and p.hostname.count(".") == 1:
            try:
                res = fetch.get(p._replace(netloc="www." + p.netloc).geturl())
            except Exception:
                return _fail(diagnose.from_exception(e, url))
        else:
            return _fail(diagnose.from_exception(e, url))
    forum = _ptt_problem(res) or _gamer_problem(res)
    if forum:
        return _fail(forum)
    bad = diagnose.check_page(res)
    if bad:
        return _fail(bad)

    # 1) 網址本身就是 RSS
    if _looks_like_feed(res):
        links = parse_feed(res.body)
        if links:
            name = feedparser.parse(res.body).feed.get("title", "") or _domain(url)
            return LearnResult(True, {"type": "rss", "feed_url": res.url}, name, links[:10],
                               f"這是 RSS 訂閱源，共 {len(links)} 則")

    soup = BeautifulSoup(res.text, "lxml")
    name = _site_name(soup, url)
    site_type = _page_site_type(url, res.text)

    # 單篇文章的網址：頁面上的「相關新聞」或整站 RSS 可能被誤認成列表，先擋下來，並找出它所在的分類頁
    if _looks_like_article(res.text, res.url) or _is_topic_url(res.url):
        p = diagnose.few_links(0, True)
        p.choices = list_page_candidates(soup, res.url)
        return _fail(p, name)

    # 2) 頁面有 RSS
    found = discover_feed(res.url, soup)
    if found:
        feed_url, links = found
        return LearnResult(True, {"type": "rss", "feed_url": feed_url}, name, links[:10],
                           f"偵測到 RSS 訂閱源（{feed_url}），使用 RSS 最穩定", site_type=site_type)

    # 3) 沒有 RSS：分析 HTML 結構，交給 Qwen 判斷
    groups = collect_groups(soup, res.url)[:MAX_GROUPS_FOR_LLM]
    page_html, rendered = res.text, False
    if not groups:
        # 動態網站：新聞列表是之後才用 JavaScript 載入的，改用瀏覽器引擎畫出完整頁面再找
        html = browser.render_one(res.url)
        if html:
            soup2 = BeautifulSoup(html, "lxml")
            groups = collect_groups(soup2, res.url)[:MAX_GROUPS_FOR_LLM]
            if groups:
                soup, page_html, rendered = soup2, html, True
                name = name or _site_name(soup, url)
    if not groups:
        spa = bool(soup.select("#root, #app, #__next, #__nuxt")) or len(soup.find_all("script")) >= 5
        return _fail(diagnose.no_links(len(soup.find_all("a", href=True)), spa), name)
    reason, note = "", ""
    try:
        selected, reason = _ask_llm(res.url, groups)
    except llm.LLMError as e:
        selected, reason = [], "依連結結構規則判斷"
        note = f"AI 模型沒有回應（{e}），這次只用規則判斷，結果可能不準。可以到「設定」確認模型後，用「重新學習抓取方式」再分析一次。"
    if not selected:
        # 退而求其次：網址含長數字（文章 ID / 日期）的最大群組
        selected = [i for i, g in enumerate(groups) if g["url_pattern"]][:2] or [0]
        reason = reason or "依連結結構規則判斷"
    chosen = [groups[i] for i in selected]
    strategy = {
        "type": "html",
        "list_url": res.url,
        "selectors": [g["selector"] for g in chosen],
        "url_patterns": sorted({g["url_pattern"] for g in chosen if g["url_pattern"]}),
        "reason": reason,
    }
    if rendered:
        strategy["render"] = True  # 之後每次蒐集都用瀏覽器引擎讀列表頁
        note = (note + "　" if note else "") + "這個網站要執行網頁程式才看得到新聞，Newses 會用內建的瀏覽器引擎讀取，蒐集會慢一點。"
    links = apply_html(strategy, page_html, res.url)
    if "ptt.cc" in (urlparse(res.url).hostname or "") and _PTT_BOARD.match(urlparse(res.url).path):
        links = _ptt_more_pages(strategy, links, res.text, res.url)
    if len(links) < 3:
        p = diagnose.few_links(len(links), False)
        p.choices = list_page_candidates(soup, res.url)
        return _fail(p, name, strategy, links)
    if not _is_ptt(res.url) and _links_are_lists(links, page_html, res.url):
        return _fail(diagnose.Problem(
            "section_list", "這頁列的是分類或看板，不是文章",
            f"「{name or _domain(res.url)}」這一頁的連結都通往其他列表頁（例如分類、看板），不是單篇文章，抓不到內容。",
            "從下面挑一個想追蹤的分類或看板，或點進去後複製那一頁的網址。",
            [{"name": _short(l.title), "url": l.url} for l in links[:10]]), name, strategy, links)
    # 預覽不列好幾年沒人回覆的置頂文（蒐集時也會略過）；最多排到後面，不影響抓法
    links = sorted(links, key=is_stale)
    return LearnResult(True, strategy, name, links[:10], f"AI 分析頁面結構，選出 {len(chosen)} 組新聞連結：{reason}",
                       note=note, site_type=site_type)


# ---------------- PTT ----------------

_PTT_BOARD = re.compile(r"^/bbs/([A-Za-z0-9_\-]+)/(index\d*\.html)?$")
_PTT_POST = re.compile(r"^/bbs/([A-Za-z0-9_\-]+)/M\.[^/]+\.html$")


def _ptt_hot_boards(limit: int = 8) -> list[dict]:
    """PTT 熱門看板，給使用者直接挑。"""
    try:
        soup = BeautifulSoup(fetch.get("https://www.ptt.cc/bbs/hotboards.html").text, "lxml")
    except Exception:
        return []
    out = []
    for b in soup.select("div.b-ent")[:limit]:
        a, name, title = b.select_one("a"), b.select_one(".board-name"), b.select_one(".board-title")
        if not (a and name):
            continue
        tag = re.search(r"\[(.+?)\]", title.get_text() if title else "")
        bname = name.get_text(strip=True)
        label = "八卦板 Gossiping" if bname == "Gossiping" else f"{tag.group(1)}板 {bname}" if tag else bname
        out.append({"name": label, "url": urljoin("https://www.ptt.cc/", a["href"])})
    return out


def _ptt_problem(res) -> "diagnose.Problem | None":
    """PTT 只能加「單一看板」：首頁、看板列表、單篇文章都要換成看板網址。"""
    p = urlparse(res.url)
    if (p.hostname or "").removeprefix("www.") != "ptt.cc" or _PTT_BOARD.match(p.path):
        return None
    post = _PTT_POST.match(p.path)
    if post:
        board = post.group(1)
        return diagnose.Problem(
            "single_article", "這是 PTT 的單篇文章",
            "這個網址是一篇貼文，不是看板，所以每天不會有新的東西。",
            f"改加這篇文章所在的看板（{board} 板）。",
            [{"name": f"{board} 板", "url": f"https://www.ptt.cc/bbs/{board}/index.html"}])
    return diagnose.Problem(
        "ptt_board_list", "這是 PTT 首頁，不是看板",
        "PTT 首頁和看板列表只有各看板的連結，沒有文章。Newses 要加入的是單一看板，例如八卦板、股票板。",
        "從下面的熱門看板挑一個，或在 PTT 點進想看的看板，複製那一頁的網址。",
        _ptt_hot_boards())


def _is_ptt(url: str) -> bool:
    return (urlparse(url).hostname or "").removeprefix("www.") == "ptt.cc"


# ---------------- 巴哈姆特哈啦區 ----------------

def _gamer_problem(res) -> "diagnose.Problem | None":
    """巴哈姆特：單篇文章（C.php / Co.php）改加所在看板（B.php?bsn=）。首頁的看板清單交給一般判斷。"""
    p = urlparse(res.url)
    if p.hostname == "forum.gamer.com.tw" and "<title>兒少保護警示" in res.text[:3000]:
        return diagnose.Problem("age_gate", "這個看板要先確認年滿 18 歲",
                                "巴哈姆特把這個看板列為不適合兒少瀏覽，要本人確認後才看得到，Newses 不會替你確認。",
                                "改加其他看板；沒有年齡限制的看板都可以加入。")
    if p.hostname != "forum.gamer.com.tw" or not re.match(r"^/Co?\.php$", p.path):
        return None
    bsn = parse_qs(p.query).get("bsn", [""])[0]
    choices = [{"name": "這篇文章所在的看板", "url": f"https://forum.gamer.com.tw/B.php?bsn={bsn}"}] if bsn else []
    return diagnose.Problem("single_article", "這是巴哈姆特的單篇文章",
                            "這個網址是一篇貼文，不是看板，所以每天不會有新的東西。",
                            "改加這篇文章所在的看板。", choices)


# ---------------- 貼錯頁面時，找出可以改加的列表頁 ----------------

_LIST_WORDS = re.compile(r"即時|最新|焦點|總覽|列表|新聞首頁|全部新聞|看板|分類")
_NOT_NEWS = re.compile(r"關於|產品|服務|訂閱|會員|登入|廣告|徵才|客服|隱私|about|product|service|member|login|privacy", re.I)


def _short(t: str, n: int = 18) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


_OG_ARTICLE = re.compile(
    r"""<meta[^>]+(property=["']og:type["'][^>]+content=["']article|content=["']article["'][^>]+property=["']og:type)""", re.I)


def _article_url(url: str) -> bool:
    """網址像單篇文章：路徑或參數有長串數字編號，或有很長的英文標題段落。"""
    p = urlparse(url)
    return bool(re.search(r"\d{5,}", p.path + "?" + p.query)) or any(len(seg) > 24 for seg in p.path.split("/"))


# 論壇貼文的網址：/topics/123、/threads/標題.123/、/t/標題/123、showthread.php?tid=1、viewtopic.php?t=1
_TOPIC_URL = re.compile(r"/(topics?|threads?|t|showthread|viewtopic)(\.php\?|/).*\d", re.I)


# 只有論壇才會長這樣的：Discourse、XenForo、phpBB／vBulletin、Steam 與 GitHub 討論區
_TOPIC_SURE = re.compile(r"^/t/[^/]+/\d+|/threads/[^/]+\.\d+/?|/(?:viewtopic|showthread)\.php\?.*\d"
                         r"|/discussions/(?:\w+/)?\d+/?$|/topic/\d+-[^/]+/?$", re.I)


def _is_topic_url(url: str) -> bool:
    p = urlparse(url)
    full = p.path + ("?" + p.query if p.query else "")
    return bool(_TOPIC_SURE.search(full)) or guess_site_type(url) == "forum" and bool(_TOPIC_URL.search(full))


def _page_kind(html: str, url: str, shared: set[str] = frozenset()) -> str:
    """article：單篇文章；list：列出很多連結的列表頁（分類、看板、即時新聞）；unknown：看不出來。"""
    # 論壇貼文裡有很多使用者、分頁、引用的連結，光看連結數量會誤認成列表，所以先看網址
    if _looks_like_article(html, url) or _is_topic_url(url):
        return "article"
    groups = collect_groups(BeautifulSoup(html, "lxml"), url)
    own = [n for g in groups if (n := sum(1 for x in g["links"] if _link_key(x.url) not in shared)) >= 3]
    if own and own[0] >= 8:
        return "list"
    return "unknown"


def _links_are_lists(links: list[Link], html: str, page_url: str) -> bool:
    """抽兩個連結點進去看：都是列表頁（不是文章）→ 這一頁是分類或看板的目錄。
    政府網站每一頁都有一大片相同的選單，所以列表頁本身也有的連結不算。"""
    def hrefs(text: str, base: str) -> set[str]:
        return {_link_key(_clean_url(urljoin(base, a["href"]).split("#")[0]))
                for a in BeautifulSoup(text, "lxml").find_all("a", href=True)}

    shared = hrefs(html, page_url)
    picks = [links[0], links[len(links) // 2]] if len(links) > 1 else links[:1]
    found = []
    for l in picks:
        try:
            r = fetch.get(l.url)
            found.append(_page_kind(r.text, r.url, shared))
        except Exception:
            found.append("unknown")
    return all(k == "list" for k in found)


def list_page_candidates(soup: BeautifulSoup, url: str, limit: int = 6) -> list[dict]:
    """從文章頁（或連結太少的頁面）找出可能的列表頁：麵包屑、「即時／最新」連結、上層路徑。逐一確認真的是列表頁。"""
    from concurrent.futures import ThreadPoolExecutor

    cands: list[tuple[str, str]] = []

    def add(u: str, name: str) -> None:
        u = _clean_url(urljoin(url, u).split("#")[0])
        if u.startswith("http") and _same_site(u, url) and u.rstrip("/") != url.rstrip("/") \
                and not _NOT_NEWS.search(name + " " + urlparse(u).path) and all(u != c[0] for c in cands) \
                and not re.search(r"/\d{4}/(\d{1,2}/){0,2}$", urlparse(u).path) \
                and (urlparse(u).hostname == urlparse(url).hostname or urlparse(u).path.strip("/") == ""):
            cands.append((u, _short(name)))

    for a in soup.select('[class*="breadcrumb"] a[href], [itemtype*="BreadcrumbList"] a[href], '
                         'nav[aria-label*="readcrumb"] a[href], [class*="crumb"] a[href]'):
        if a.get_text(strip=True):
            add(a["href"], a.get_text(strip=True))
    for a in soup.find_all("a", href=True):
        t = a.get_text(strip=True)
        if 2 <= len(t) <= 10 and _LIST_WORDS.search(t):
            add(a["href"], t)
    path = urlparse(url).path.rstrip("/").split("/")
    for i in range(len(path) - 1, 0, -1):
        parent = "/".join(path[:i]) + "/"
        add(parent, "上一層：" + parent)
    cands = cands[:12]

    def check(c):
        try:
            r = fetch.get(c[0])
            if _page_kind(r.text, r.url) != "list":
                return None
            name = c[1]
            if name.startswith("上一層"):
                t = BeautifulSoup(r.text, "lxml").title
                name = _short(re.split(r"[|｜:：\-–]", t.get_text(strip=True))[0]) if t else name
            return {"name": name, "url": r.url}
        except Exception:
            return None

    with ThreadPoolExecutor(6) as ex:
        found = [x for x in ex.map(check, cands) if x]
    out, seen = [], set()
    for x in found:
        key = (x["url"].rstrip("/"), x["name"])
        if x["url"].rstrip("/") in seen or x["name"] in seen:
            continue
        seen.update(key)
        out.append(x)
    # 首頁放最後：通常分類頁比較符合使用者想看的
    out.sort(key=lambda x: urlparse(x["url"]).path.strip("/") == "")
    return out[:limit]


def _looks_like_article(html: str, url: str) -> bool:
    """頁面是單篇文章：標示 og:type=article，而且網址像文章（有長串數字編號或長的英文標題）。"""
    return bool(_OG_ARTICLE.search(html)) and _article_url(url)


# ---------------- 套用策略 ----------------

def _link_key(url: str) -> str:
    """判斷是不是同一篇：論壇的 /topics/123 和 /topics/123?start=latest 是同一篇貼文。"""
    return url.split("?")[0] if _is_topic_url(url.split("?")[0]) else url


_PAGE_NO = re.compile(r"(?<=[?&])(?:page|start)=\d+&?")
_PINNED_CLASS = re.compile(r"(^|[-_])(sticky|pinned|announce|announcement)($|[-_])", re.I)


def _row_info(a: Tag, sel: str) -> tuple[str, int, bool]:
    """列表上這一列標示的 (最新時間, 留言數, 是否置頂)。往上找到只屬於這一則的那一列為止。"""
    el, updated, replies, pinned = a.parent, "", 0, False
    for _ in range(6):
        if el is None or el.name in (None, "body", "html", "[document]"):
            break
        # 同一列可能有好幾個連到同一篇的連結（標題、縮圖、第幾頁、最後回覆）
        if len({_link_key(_clean_url(_PAGE_NO.sub("", x.get("href", "")))) for x in el.select(sel)}) > 1:
            break
        updated = max((t["datetime"] for t in el.select("time[datetime]")), default="") or updated
        # 標題本身可能寫著「100 posts」，只看標題以外的文字
        replies = replies or _reply_count(el.get_text(" ", strip=True).replace(a.get_text(" ", strip=True), " "))
        pinned = pinned or any(_PINNED_CLASS.search(c) for c in el.get("class") or [])
        el = el.parent
    return updated, replies, pinned


def is_stale(link: Link, days: int = 30) -> bool:
    """最後回覆已經超過 days 天（論壇上方常有好幾年前的置頂文）；不知道時間就看是不是置頂。"""
    if not link.updated:
        return link.pinned
    try:
        t = datetime.fromisoformat(link.updated.replace("Z", "+00:00"))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.astimezone()
    return datetime.now(timezone.utc) - t > timedelta(days=days)


def apply_html(strategy: dict, html: str, page_url: str) -> list[Link]:
    soup = BeautifulSoup(html, "lxml")
    out: list[Link] = []
    seen: set[str] = set()

    def add(a: Tag, sel: str = "") -> None:
        url = _clean_url(urljoin(page_url, a.get("href", "")).split("#")[0])
        title = _anchor_title(a)
        if url.startswith("http") and _link_key(url) not in seen and len(title) >= MIN_TITLE_LEN:
            seen.add(_link_key(url))
            updated, replies, pinned = _row_info(a, sel) if sel else ("", 0, False)
            tnum = re.search(r"[?&]tnum=(\d+)", a.get("href", ""))  # 巴哈：這一串目前有幾篇（含原 PO）
            if tnum:
                replies = int(tnum.group(1)) - 1
            out.append(Link(url, title, updated, replies=replies, pinned=pinned))

    for sel in strategy.get("selectors", []):
        try:
            for a in soup.select(sel):
                add(a, sel)
        except Exception:
            continue
    if not out:
        # 網站改版導致 CSS 失效時，用網址樣式補救
        pats = [re.compile(p) for p in strategy.get("url_patterns", [])]
        for a in soup.find_all("a", href=True):
            path = urlparse(urljoin(page_url, a["href"])).path
            if any(p.match(path) for p in pats) and _same_site(urljoin(page_url, a["href"]), page_url):
                add(a)
    return out


def list_links(strategy: dict) -> list[Link]:
    """依策略列出目前的文章連結。"""
    if strategy.get("type") == "rss":
        res = fetch.get(strategy["feed_url"])
        return parse_feed(res.body)
    if strategy.get("type") == "html":
        if strategy.get("render"):
            login = strategy.get("login")
            html = browser.render_one(strategy["list_url"],
                                      profile=browser.profile_dir(login["source"]) if login else None)
            if html:
                return apply_html(strategy, html, strategy["list_url"])
        res = fetch.get(strategy["list_url"])
        links = apply_html(strategy, res.text, res.url)
        if _PTT_BOARD.match(urlparse(res.url).path) and "ptt.cc" in (urlparse(res.url).hostname or ""):
            links = _ptt_more_pages(strategy, links, res.text, res.url)
        return links
    return []


PTT_MIN_POSTS = 20
PTT_MAX_PAGES = 4


def _ptt_more_pages(strategy: dict, links: list[Link], html: str, url: str) -> list[Link]:
    """PTT 看板最新一頁可能只有幾篇（其他是置頂公告），往前翻幾頁湊到足夠的貼文。"""
    seen = {l.url for l in links}
    for _ in range(PTT_MAX_PAGES - 1):
        if len(links) >= PTT_MIN_POSTS:
            break
        prev = next((a for a in BeautifulSoup(html, "lxml").select("div.btn-group-paging a.btn")
                     if "上頁" in a.get_text() and a.get("href")), None)
        if not prev:
            break
        url = urljoin(url, prev["href"])
        try:
            html = fetch.get(url).text
        except Exception:
            break
        for l in apply_html(strategy, html, url):
            if l.url not in seen:
                seen.add(l.url)
                links.append(l)
    return links
