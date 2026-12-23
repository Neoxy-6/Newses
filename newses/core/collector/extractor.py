"""從文章頁面抽出標題、日期、內文；論壇貼文另外抽出網友留言與推文數。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

import trafilatura
from bs4 import BeautifulSoup

from . import diagnose, fetch, forum as forum_mod

MIN_CONTENT_LEN = 120
MIN_FORUM_LEN = 30  # 論壇貼文常常很短，靠留言補足
MAX_COMMENTS = 40   # 交給模型的留言最多幾則
MAX_FORUM_BODY = 1800  # 原 PO 文章太長時截斷，留位置給留言
MAX_COMMENT_LEN = 300

COMMENTS_MARK = "【網友留言】"


@dataclass
class Article:
    url: str
    title: str
    published_at: str | None
    content: str
    engagement: dict = field(default_factory=dict)  # 例如 {"推": 120, "噓": 8, "→": 40, "留言": 168}
    skip_reason: str = ""  # 有值表示這頁沒有內文可分析（付費文章、只抓到選單…），不要交給 AI


# 付費文章：頁面上沒有內文，只用程式把讀者轉到付費網站（例如聯合報 VIP）
_PAYWALL_REDIRECT = re.compile(r"""location\.href\s*=\s*["']https?://vip\.udn\.com""", re.I)


# 文章開頭的語音播放器文字，例如聯合新聞網的「聽新聞 0:00 / 0:00」
_PLAYER = re.compile(r"\A\s*聽新聞\s*(?:\d{1,2}:\d{2}\s*/?\s*)*")


def looks_like_menu(text: str) -> bool:
    """抓到的是網站選單、年齡確認頁之類的導覽文字，而不是文章：大量很短的行（「政治」「社會」「會員中心」…）。
    正常新聞的段落很長，短行比例通常不到四成。"""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 20:
        return False
    short = sum(1 for l in lines if len(l) <= 6)
    return short / len(lines) >= 0.5


def skipped(url: str, title: str, reason: str) -> Article:
    return Article(url=url, title=title, published_at=None, content="", skip_reason=reason)


def extract(url: str, fallback_title: str = "", forum: bool = False) -> Article | None:
    try:
        res = fetch.get(url)
    except Exception as e:
        # 網站明確拒絕程式讀取：到此為止，不再換瀏覽器引擎去試（那等於繞過對方的檢查）
        return skipped(url, fallback_title, BLOCKED) if _refused(diagnose.from_exception(e, url)) else None
    if urlparse(res.url).hostname in ("www.ptt.cc", "ptt.cc"):
        return _extract_ptt(res.text, url, fallback_title)
    problem = diagnose.check_page(res)  # 回應正常，但其實是「確認你不是機器人」或登入頁
    if problem:
        return skipped(url, fallback_title, BLOCKED) if _refused(problem) else None
    if _PAYWALL_REDIRECT.search(res.text):
        return skipped(url, fallback_title, "付費文章，頁面上沒有內文")
    art = _extract_generic(res, url, fallback_title, forum)
    if art and not forum and looks_like_menu(art.content):
        return skipped(url, art.title or fallback_title, MENU_ONLY)
    return art


BLOCKED = "網站不允許程式讀取這篇"


def _refused(p: diagnose.Problem) -> bool:
    return p.code in ("bot_check", "forbidden")


MENU_ONLY = "只抓到網站選單或確認頁，沒有內文"


def needs_browser(art: Article | None) -> bool:
    """一般下載拿不到內文，值得用瀏覽器引擎再試一次（付費文章、網站拒絕程式讀取的除外）。"""
    return art is None or art.skip_reason == MENU_ONLY


def extract_html(html: str, url: str, fallback_title: str = "", forum: bool = False) -> Article | None:
    """從瀏覽器引擎畫好的 HTML 抽內文（動態網站用）。"""
    if diagnose.is_bot_check(html):
        return skipped(url, fallback_title, BLOCKED)
    if _PAYWALL_REDIRECT.search(html):
        return skipped(url, fallback_title, "付費文章，頁面上沒有內文")

    class _Res:
        text = html

    _Res.url = url
    art = _extract_generic(_Res, url, fallback_title, forum)
    if art and not forum and looks_like_menu(art.content):
        return skipped(url, art.title or fallback_title, MENU_ONLY)
    return art


def _extract_thread(res, url: str, fallback_title: str) -> Article | None:
    """認得的論壇系統：原 PO 文章和留言分開，並記下留言數。"""
    th = forum_mod.parse_thread(res.text)
    if th is None or len(th.body) + sum(map(len, th.comments)) < MIN_FORUM_LEN:
        return None
    meta = trafilatura.extract_metadata(res.text, default_url=res.url)
    content = th.body[:MAX_FORUM_BODY] or "（這則貼文只有標題、連結或圖片，沒有文字）"
    if th.comments:
        content += f"\n\n{COMMENTS_MARK}\n" + "\n".join(
            "- " + c.replace("\n", " ")[:MAX_COMMENT_LEN] for c in th.comments[:MAX_COMMENTS])
    return Article(url=url, title=(fallback_title or (meta.title if meta else "") or "").strip(),
                   published_at=meta.date if meta else None, content=content,
                   engagement={"留言": th.replies})


def _extract_generic(res, url: str, fallback_title: str, forum: bool) -> Article | None:
    if forum:
        art = _extract_thread(res, url, fallback_title)
        if art:
            return art
    data, text = {}, ""
    min_len = MIN_FORUM_LEN if forum else MIN_CONTENT_LEN
    # 先用預設模式；內文太短（短新聞、版面特殊）再改用「盡量多抓」模式
    for opts in ({}, {"favor_recall": True}):
        raw = trafilatura.extract(
            res.text, url=res.url, output_format="json", with_metadata=True,
            include_comments=forum, include_tables=False, **opts,
        )
        if raw:
            data = json.loads(raw)
            text = strip_image_credits(_PLAYER.sub("", data.get("text") or "")).strip()
            if forum and data.get("comments"):
                comments = [c.strip() for c in data["comments"].split("\n") if c.strip()][:MAX_COMMENTS]
                text += f"\n\n{COMMENTS_MARK}\n" + "\n".join(comments)
            if len(text) >= min_len:
                break
    if len(text) < min_len:
        return None
    return Article(
        url=url,
        title=(data.get("title") or fallback_title or "").strip(),
        published_at=data.get("date"),
        content=text,
    )


# ---------------- 清掉圖片說明 ----------------
# 只抓文字、不抓圖片，所以「（首圖來源：shutterstock）」「圖／中央社」這類說明留著只會讓人困惑

_IMG = r"(?:首圖|圖片|照片|影片|封面圖?|示意圖|配圖|主圖|圖)\s*(?:來源|出處|提供|取自|翻攝|授權)?|Photo(?:\s*credit)?|Image(?:\s*credit)?|Credit|Source\s*image"
# 括號內以分號、頓號分隔的一段，例如「（譯者：李佩珊；首圖來源：shutterstock）」中的「首圖來源：shutterstock」
_IMG_PART = re.compile(rf"^\s*(?:{_IMG})\s*[：:／/]", re.I)
_PAREN = re.compile(r"[（(]([^（）()\n]{1,120})[）)]")
# 整行只有圖片說明，例如「圖片來源：經濟部」「圖／中央社」「（示意圖，Shutterstock）」
_IMG_LINE = re.compile(rf"^\s*[（(]?\s*(?:{_IMG})\s*[：:／/，,][^\n]{{0,80}}$", re.I)


def strip_image_credits(text: str) -> str:
    """移除內文裡的圖片來源、圖說；其他括號說明（例如譯者）保留。"""
    def paren(m: re.Match) -> str:
        parts = re.split(r"[；;]", m.group(1))
        keep = [p.strip() for p in parts if not _IMG_PART.match(p)]
        if len(keep) == len(parts):
            return m.group(0)
        return f"（{'；'.join(keep)}）" if keep else ""

    lines = []
    for line in text.split("\n"):
        if _IMG_LINE.match(line) and len(line) <= 100:
            continue
        line = _PAREN.sub(paren, line).rstrip()
        if line.strip() or not lines or lines[-1].strip():
            lines.append(line)
    return "\n".join(lines).strip()


_PTT_TIME = "%a %b %d %H:%M:%S %Y"


def _extract_ptt(html: str, url: str, fallback_title: str) -> Article | None:
    """PTT 文章：本文、推／噓／→ 數量、前幾則推文。"""
    soup = BeautifulSoup(html, "lxml")
    main = soup.select_one("#main-content")
    if not main:
        return None
    meta = {}
    for m in main.select(".article-metaline, .article-metaline-right"):
        tag, val = m.select_one(".article-meta-tag"), m.select_one(".article-meta-value")
        if tag and val:
            meta[tag.get_text(strip=True)] = val.get_text(strip=True)
        m.decompose()

    counts = {"推": 0, "噓": 0, "→": 0}
    comments = []
    for p in main.select(".push"):
        tag = p.select_one(".push-tag")
        t = tag.get_text(strip=True) if tag else ""
        if t in counts:
            counts[t] += 1
        user = p.select_one(".push-userid")
        msg = p.select_one(".push-content")
        if user and msg and len(comments) < MAX_COMMENTS:
            comments.append(f"{t} {user.get_text(strip=True)}{msg.get_text(strip=True)}")
        p.decompose()
    for f in main.select("span.f2"):  # ※ 發信站、文章網址、編輯紀錄
        f.decompose()

    body = main.get_text("\n")
    body = body.split("\n--\n")[0]  # 簽名檔之前
    body = "\n".join(line.rstrip() for line in body.splitlines()).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    if len(body) < MIN_FORUM_LEN and not comments:
        return None

    published = None
    if meta.get("時間"):
        try:
            published = datetime.strptime(meta["時間"], _PTT_TIME).isoformat()
        except ValueError:
            pass
    total = sum(counts.values())
    content = body
    if comments:
        content += f"\n\n{COMMENTS_MARK}（推 {counts['推']}・噓 {counts['噓']}・→ {counts['→']}）\n" + "\n".join(comments)
    return Article(
        url=url,
        title=meta.get("標題") or fallback_title,
        published_at=published,
        content=content,
        engagement={**counts, "留言": total},
    )
