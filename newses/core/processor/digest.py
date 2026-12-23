"""每日日報：讓讀者幾分鐘看完今天。

結構（存在 digests.points，JSON 物件，"v": 3；每一則都記著事件 id，點了可以打開那則新聞）：
- lead：導言，2 到 3 句串起今天最重要的幾件事（AI 寫）
- points：今日重點，最重要的 5 則：發生什麼、影響（daily.py）
- trends：趨勢，好幾件不同的事指向同一個主題，和前幾天比變多還是變少（daily.py）
- followups：後續發展，前幾天報過、今天有新進展的事（daily.py）
- voices：各方說法，重要新聞裡有名有姓的看法（daily.py）
- sections：其他要聞（政治、國際、財經…），不含已經在今日重點的；標題、摘要直接用分析好的新聞，不再請 AI 改寫
- numbers：數字看今天（AI 挑，程式確認數字真的出現在那則新聞裡，對不上就丟掉）
- watch：接下來關注（重要新聞裡的「預測」，寫出是誰說的）
- forum：論壇熱議（推文最多的貼文）

舊版（v2 沒有重點、趨勢等欄目；更早是字串清單）介面和日報都還看得懂。
"""
from __future__ import annotations

import re
from typing import Callable

from .. import kinds
from ..llm import client as llm
from .grounding import Source

VERSION = 3

# 分版：新聞分類 → 版名（順序依當天最重要的一則決定）
SECTION_OF = {
    "政治": "政治", "國際": "國際", "財經": "財經", "科技": "科技", "社會": "社會",
    "健康醫療": "生活", "環境能源": "生活", "教育": "生活", "生活": "生活", "其他": "生活",
    "文化娛樂": "文體", "體育": "文體",
}
PER_SECTION = 4
TOTAL = 12            # 其他要聞總共幾則
MAX_SECTIONS = 6
MIN_HOT = 2           # 熱門程度 1 的新聞不上統整
GENERIC_SPEAKERS = {"", "報導", "記者", "新聞", "媒體", "本報", "文中"}

LEAD_SYSTEM = """你是報社的總編輯，要替今天的日報寫「導言」和「數字看今天」。
以「繁體中文（台灣用語）」輸出 JSON：
- numbers：從新聞裡挑 2 到 3 個最能說明今天的數字。每個有三個欄位：
  - value：數字和單位（幣別），照新聞原文寫，例如「120 人」「2.5%」「80 億美元」
  - label：這個數字是什麼，12 字以內，例如「地震死亡人數」
  - n：數字出自第幾則新聞（編號）
  不要用日期、年份、法條編號、電話；找不到有意義的數字就回傳空陣列
- watch：新聞裡明確提到「接下來會發生」的事（排定的時程、即將實施的措施、預計的結果），最多 3 個，
  每個有 text（30 字以內，誰說的要寫出來）和 n（出自第幾則新聞）；新聞裡沒寫的不要自己推測，沒有就回傳空陣列
- lead：導言，2 到 3 句，120 字以內，讓讀者一眼知道今天的重心：
  第一句一定寫第 1 則新聞；每一句只講一件事，不同的新聞不要接在同一句裡（它們之間沒有關係）；
  每句寫「誰、做了什麼」，不加自己的解讀（不要寫「反映」「顯示」「引發關注」）。
規則：
- 只能用提供的內容，不要自己補充背景、數字、立場或評價；論壇貼文要寫明是網友說的
- 看法、批評、預測要寫出是誰說的，不要寫成事實
- 用中性的動詞，不要用「痛批」「打臉」「重磅」這類帶情緒或誇張的字
- 不要用「今天的新聞涵蓋」「以下是」這類空話開頭，直接講事情"""

LEAD_SCHEMA = {
    "type": "object",
    "properties": {
        "numbers": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {"value": {"type": "string"}, "label": {"type": "string"}, "n": {"type": "integer"}},
                "required": ["value", "label", "n"],
            },
        },
        "watch": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "n": {"type": "integer"}},
                "required": ["text", "n"],
            },
        },
        "lead": {"type": "string"},
    },
    "required": ["numbers", "watch", "lead"],
}


def _shorten(text: str, limit: int) -> str:
    """太長時在標點處截斷。"""
    text = (text or "").strip().rstrip("。")
    if len(text) <= limit:
        return text
    cut = max(text.rfind(c, 0, limit) for c in "，、；")
    return (text[:cut] if cut > limit // 3 else text[:limit]) + "…"


def _order(stories: list[dict]) -> list[dict]:
    """依當天重要性排序：有排名用名次，沒有的用熱門程度與報導家數。"""
    def key(s):
        rk = (s.get("signals") or {}).get("rank") or {}
        return (rk.get("pos") or 10_000, -s["hotness"], -s.get("n_sources", 1))
    return sorted(stories, key=key)


def _story_text(s: dict) -> str:
    return " ".join([s["title"], s.get("one_line") or "", *(s.get("outline") or []),
                     *((x.get("content") or "") for x in s.get("statements") or [])])


def _digits(v: str) -> str:
    return "".join(ch for ch in v if ch.isdigit() or ch == ".")


def _numbers(raw: list, top: list[dict], originals: dict[int, str]) -> list[dict]:
    """只留下真的出現在那則新聞裡的數字。"""
    out, seen = [], set()
    for x in raw or []:
        if not isinstance(x, dict):
            continue
        n, value, label = x.get("n"), (x.get("value") or "").strip(), (x.get("label") or "").strip()
        if not (isinstance(n, int) and 1 <= n <= len(top)) or not value or not label:
            continue
        d = _digits(value)
        text = _story_text(top[n - 1]).replace(",", "")
        if not d or len(d) < 1 or d not in _digits_spans(text) or re.fullmatch(r"(19|20)\d\d", d) or d in seen:
            continue
        orig = originals.get(top[n - 1]["id"])
        if not Source(orig or text).ok(value):
            continue  # 單位或幣別對不上（「66 億美元」：原文是「2 億美元（新台幣約 66 億元）」）
        seen.add(d)
        out.append({"value": value, "label": _shorten(label, 14 + sum(ch.isascii() for ch in label) // 2), "id": top[n - 1]["id"]})
    return out[:3]


# 導言只講事情；模型常在句尾加上自己的解讀（「反映市場的樂觀」），整個子句拿掉
_LEAD_OPINION = ("反映", "凸顯", "突顯", "顯示出", "意味", "象徵", "可見", "樂觀", "悲觀", "引發關注", "備受關注")


def _clean_lead(lead: str, source: str = "") -> str:
    """拿掉 AI 自己加的解讀；給了 source 時，連一段連續 4 個字都對不上新聞的子句（「災情持續擴大」）也拿掉。"""
    src = re.sub(r"\s", "", source)

    def made_up(part: str) -> bool:
        t = re.sub(r"[\s，。、；：「」（）！？]", "", part)
        return bool(src) and len(t) >= 4 and not any(t[i:i + 4] in src for i in range(len(t) - 3))

    out = []
    for sent in re.split(r"(?<=[。！？])", lead):
        parts = [p for p in re.split(r"(?<=[，；])", sent) if p]
        keep = [p for p in parts if not any(w in p for w in _LEAD_OPINION) and not made_up(p)]
        if keep:
            t = "".join(keep).rstrip("，；")
            out.append(t if t.endswith(("。", "！", "？")) else t + "。")
    return "".join(out)


def _digits_spans(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def _grounded(text: str, story: dict, n: int = 6) -> bool:
    """AI 寫的句子是否對得回那則新聞：至少有一段連續 n 個字出現在新聞內容裡。"""
    src = re.sub(r"\s", "", _story_text(story))
    t = re.sub(r"[\s，。、；：「」（）]", "", text)
    return any(t[i:i + n] in src for i in range(max(0, len(t) - n + 1)))


def _ai_watch(raw: list, top: list[dict], have: set[int]) -> list[dict]:
    out = []
    for x in raw or []:
        if not isinstance(x, dict):
            continue
        n, text = x.get("n"), (x.get("text") or "").strip()
        if isinstance(n, int) and 1 <= n <= len(top) and text and top[n - 1]["id"] not in have \
                and _grounded(text, top[n - 1]):
            out.append({"speaker": "", "text": _shorten(text, 64), "id": top[n - 1]["id"]})
            have.add(top[n - 1]["id"])
    return out


def _watch(top: list[dict], limit: int = 3) -> list[dict]:
    """接下來關注：重要新聞裡的預測（各家報導都看），一則新聞最多一條。"""
    out = []
    for s in top:
        said = [x for a in s.get("articles") or [s] for x in a.get("statements") or []]
        for x in said:
            if x.get("kind") != "預測" or not (x.get("content") or "").strip():
                continue
            who = (x.get("speaker") or "").strip()
            out.append({"speaker": "" if who in GENERIC_SPEAKERS else who,
                        "text": _shorten(x["content"], 64), "id": s["id"]})
            break
        if len(out) >= limit:
            break
    return out


def heat(s: dict) -> tuple:
    """論壇貼文的討論程度：留言數，一樣多時看熱門程度。"""
    return ((s.get("engagement") or {}).get("留言", 0), s["hotness"])


def _forum(forums: list[dict], limit: int = 3) -> list[dict]:
    out = []
    for s in sorted(forums, key=heat, reverse=True)[:limit]:
        e = s.get("engagement") or {}
        out.append({"title": s["title"], "text": _shorten(s.get("one_line") or "", 40), "id": s["id"],
                    "source": (s.get("sources") or [""])[0],
                    "push": e.get("推", 0), "boo": e.get("噓", 0), "replies": e.get("留言", 0)})
    return out


def _summary(s: dict, limit: int = 60) -> str:
    """摘要：用一句話摘要；和標題幾乎一樣時，改用第一個「事實」重點，讀者才會多知道一點東西。
    重點是「誰：說了什麼」的格式，放在要聞裡像斷掉的引述，所以拿掉前面的說話者。"""
    from difflib import SequenceMatcher

    title = s["title"]
    first = s.get("one_line") or ""
    if first and SequenceMatcher(None, title, first).ratio() < 0.8:
        return _shorten(first, limit)
    alts = [x.get("content", "") for x in s.get("statements") or [] if x.get("kind") == "事實"]
    alts += [re.sub(r"^[^：:]{1,15}[：:]", "", o) for o in (s.get("outline") or [])[:2]]
    for a in alts:
        if len(a) >= 15 and SequenceMatcher(None, title, a).ratio() < 0.6:
            return _shorten(a, limit)
    return _shorten(first or (alts[0] if alts else ""), limit)


def sections(news: list[dict]) -> list[dict]:
    """分版要聞：先挑當天最重要的 TOTAL 則，再分到各版（每版最多 PER_SECTION 則）；
    版的順序依各版最重要的那一則。這樣不會因為某版已滿就漏掉重要新聞、卻放進不重要的。"""
    by: dict[str, list[dict]] = {}
    n = 0
    for s in news:
        if s["hotness"] < MIN_HOT or n >= TOTAL:
            continue
        sec = SECTION_OF.get(s.get("category") or "其他", "生活")
        if len(by.setdefault(sec, [])) >= PER_SECTION:
            continue
        by[sec].append({"id": s["id"], "title": s["title"], "summary": _summary(s),
                        "n_sources": s.get("n_sources", 1), "hotness": s["hotness"]})
        n += 1
    return [{"name": k, "items": v} for k, v in by.items() if v][:MAX_SECTIONS]


def _lead_line(i: int, s: dict) -> str:
    pts = "；".join((s.get("outline") or [])[:3])
    kind = kinds.get(s.get("site_type"))
    tag = s.get("category") if kind.key == "news" else kind.label
    return (f"{i}. [{tag}] {s['title']}：{s.get('one_line') or ''}"
            + (f"（{s['n_sources']} 家媒體報導）" if s.get("n_sources", 1) > 1 else "")
            + (f"\n   重點：{pts}" if pts else ""))


def _one_by_one(fn: Callable, items: list) -> list:
    out = []
    for x in items:
        try:
            out.append(fn(x))
        except llm.LLMError as e:
            out.append(e)
    return out


def build(stories: list[dict], originals: dict[int, str] | None = None, history: list[dict] | None = None,
          parallel: Callable[[Callable, list], list] = _one_by_one, on_step: Callable[[str], None] = lambda _t: None) -> dict:
    """stories：list_stories() 的結果（所有類型）。originals：{事件 id: 原文}，數字以原文為準
    （AI 寫的摘要本身也可能把數字寫錯）；沒給就用分析好的內容比對。
    history：前幾天的事件（每則多一個 date），趨勢和後續發展用。parallel：同時請 AI 寫好幾則的方法。
    AI 無法使用時，標記 ai_failed；重點改用分析好的摘要，其他要聞、各方說法、論壇熱議不需要 AI，照樣產生。"""
    from . import daily

    originals, history = originals or {}, history or []
    news = _order([s for s in stories if kinds.is_news(s)])
    others = daily.order_others([s for s in stories if not kinds.is_news(s)])
    out = {"v": VERSION, "lead": "", "points": [], "trends": [], "followups": [], "voices": [], "sections": [],
           "numbers": [], "watch": [], "forum": _forum([s for s in stories if s.get("site_type") == "forum"]),
           "ai_failed": False}
    if not stories:
        return out

    top = news[:12] if len(news) >= 3 else news + others[:8]
    on_step("撰寫導言")
    d: dict = {}
    try:
        d = llm.chat_json(LEAD_SYSTEM, "今天最重要的內容（依重要性排序）：\n"
                          + "\n".join(_lead_line(i + 1, s) for i, s in enumerate(top)),
                          LEAD_SCHEMA, temperature=0.2, num_predict=800)
    except llm.LLMError as e:
        out["ai_failed"] = str(e) or True
    src = "\n".join(_story_text(x) + "\n" + originals.get(x["id"], "") for x in top)
    lead = _shorten(_clean_lead(d.get("lead") or "", src), 160)
    if lead and not lead.endswith(("。", "！", "？", "…")):
        lead += "。"
    out["lead"] = lead
    out["numbers"] = _numbers(d.get("numbers"), top, originals)

    picked = daily.pick_points(news, others)
    if out["ai_failed"]:  # 連不上 AI 就不用再試其他欄目；重點用分析好的摘要
        out["points"], _ = daily.points(picked, originals, lambda _fn, items: [None] * len(items))
    else:
        on_step("撰寫今日重點")
        out["points"], _ = daily.points(picked, originals, parallel)
        on_step("找出今天的趨勢")
        try:
            out["trends"] = daily.trends([*news, *others], history, parallel)
        except llm.LLMError as e:
            out["trends_failed"] = str(e) or True
        if history:
            on_step("比對前幾天的新聞")
            out["followups"] = daily.followups(news, history, parallel)

    shown = {p["id"] for p in out["points"]}
    out["sections"] = sections([s for s in news if s["id"] not in shown])
    out["voices"] = daily.drop_repeated(daily.voices(news), out["points"])
    watch = daily.drop_repeated(_watch(news[:10], 6), out["points"])
    if len(watch) < 3:
        watch += daily.drop_repeated(_ai_watch(d.get("watch"), top, {w["id"] for w in watch}), out["points"])
    out["watch"] = watch[:3]
    return out
