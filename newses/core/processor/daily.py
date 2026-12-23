"""每日日報裡需要「讀懂一整天」的欄目：今日重點、趨勢、後續發展、各方說法。

小模型一次看很多新聞時容易湊錯、寫錯，所以拆成小步驟，能用程式算的就不問 AI：
- 今日重點：最重要的 5 則，每則單獨請 AI 寫「發生什麼」和「影響」；數字對不上原文就退回分析好的摘要
- 趨勢：AI 先從今天的標題找出反覆出現的主題 → 每個主題再逐則確認哪些新聞真的屬於它（今天和前幾天）
  → 只用確認過的新聞寫一段話。「今天幾則、變多還是變少」由程式數，不是 AI 說的
- 後續發展：前幾天報過、今天有新進展的事（程式找出相似的，AI 逐對確認）
- 各方說法：重要新聞裡，有名有姓的人說的看法（不需要 AI）
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Callable

from .. import kinds
from ..llm import client as llm
from . import cluster, speakers
from .digest import GENERIC_SPEAKERS, _clean_lead, _shorten, _story_text, _summary, heat
from .grounding import Source

MAX_POINTS = 5
MAX_TRENDS = 4
MAX_FOLLOWUPS = 3
MAX_VOICES = 4
HISTORY_DAYS = 7          # 趨勢、後續發展往前看幾天

Parallel = Callable[[Callable, list], list]   # (fn, items) → 結果；某一項失敗時那格是例外


def _ok(results: list) -> list:
    """逐項結果裡失敗（例外）的當作沒有；全部失敗由呼叫的人決定怎麼辦。"""
    return [None if isinstance(r, Exception) else r for r in results]


def _truth(s: dict, originals: dict[int, str]) -> Source:
    return Source(originals.get(s["id"]) or "", *([] if originals.get(s["id"]) else [_story_text(s)]))


def _checked(text: str, src: Source, base: str, limit: int) -> str:
    """AI 寫的一段話：拿掉它自己加的解讀和對不上的子句，數字有錯的句子整句不用。"""
    keep = [t for t in _clean_lead(text or "", base).split("。") if t and src.ok(t)]
    out = ""
    for t in keep:
        if out and len(out) + len(t) > limit:
            break
        out += t + "。"
    return out


def _supported(text: str, base: str, least: float) -> str:
    """逐個子句看有多少比例的字詞在新聞裡找得到，太低的是 AI 自己推測的（「未來需加強溝通」），拿掉。"""
    have = cluster._bigrams(base)
    keep = []
    for part in re.split(r"(?<=[，；。])", text):
        g = cluster._bigrams(part)
        if g and len(g & have) / len(g) >= least:
            keep.append(part)
    return "".join(keep).strip("，；。")


def _repeats(text: str, other: str) -> bool:
    """text 大半的內容 other 已經寫過。"""
    g = cluster._bigrams(text)
    return bool(g) and len(g & cluster._bigrams(other)) / len(g) > 0.55


# ---------------- 今日重點 ----------------

POINT_SYSTEM = """你是報社編輯，要替日報的「今日重點」寫一則新聞。以「繁體中文（台灣用語）」輸出 JSON：
- what：發生了什麼事，剛好 2 句，全部 90 字以內。第一句寫誰做了什麼；第二句補上最關鍵的細節（數字、原因或經過），
  不要把標題換句話說
- impact：在原文裡找一句講「影響或下一步」的話（誰會受影響、何時生效、下一個程序、專家或官員的估計），
  盡量沿用原文的字句寫成 1 句，50 字以內；是某人的估計或看法就寫出是誰說的。
  不可以自己推測，不要重複 what 寫過的內容；原文真的沒有寫才回傳空字串
規則：
- 只能用提供的內容；數字、人名照寫，不要換算
- 看法、批評、預測要寫出是誰說的，不要寫成事實
- 用中性的動詞；不要寫「反映」「凸顯」「引發關注」這類解讀"""

POINT_SCHEMA = {
    "type": "object",
    "properties": {"what": {"type": "string"}, "impact": {"type": "string"}},
    "required": ["what", "impact"],
}


def pick_points(news: list[dict], others: list[dict]) -> list[dict]:
    """新聞取最重要的 5 則；新聞很少的日子（只追蹤論壇、公告的人）用其他類型補。"""
    top = news[:MAX_POINTS]
    if len(top) < 3:
        top = top + others[:MAX_POINTS - len(top)]
    return top


def points(top: list[dict], originals: dict[int, str], parallel: Parallel) -> tuple[list[dict], str]:
    """回傳（重點, 錯誤訊息）。AI 失敗的那幾則用分析好的摘要。"""
    def write(s: dict) -> dict:
        if not kinds.is_news(s):
            return {}
        user = (f"標題：{s['title']}\n摘要：{s.get('one_line') or ''}\n重點：\n"
                + "\n".join(f"- {o}" for o in s.get("outline") or [])
                + (f"\n影響：{s['why_matters']}" if s.get("why_matters") else "")
                + f"\n\n原文節錄：\n{(originals.get(s['id']) or '')[:2500]}")
        return llm.chat_json(POINT_SYSTEM, user, POINT_SCHEMA, temperature=0.2, num_predict=500)

    raw = parallel(write, top)
    err = next((str(r) for r in raw if isinstance(r, Exception)), "")
    out = []
    for s, d in zip(top, _ok(raw)):
        d = d or {}
        src = _truth(s, originals)
        base = _story_text(s) + "\n" + (s.get("why_matters") or "") + "\n" + (originals.get(s["id"]) or "")
        what = _checked(d.get("what", ""), src, base, 120)
        kind = kinds.get(s.get("site_type"))
        what = what or _summary(s, 100)
        # 影響：AI 這次寫的優先，不能用就用分析時寫的；兩個都要大半對得上原文，而且不是重複前面的話
        impact = ""
        for cand in (_checked(d.get("impact", ""), src, base, 60), _shorten(s.get("why_matters") or "", 60)):
            if kind.key == "news":   # 公告、論壇、論文可能是外文，沒辦法逐字比對，用分析時寫的
                cand = _supported(cand, originals.get(s["id"]) or base, 0.6)
            if len(cand) >= 8 and src.ok(cand) and not _repeats(cand, what + s["title"]):
                impact = cand
                break
        out.append({
            "id": s["id"], "title": s["title"], "kind": kind.key,
            "what": what,
            "impact": impact,
            "impact_label": "影響" if kind.key == "news" else kind.why,
            "n_sources": s.get("n_sources", 1), "category": s.get("category") or "",
            "source": (s.get("sources") or [""])[0],
        })
    return out, err


# ---------------- 趨勢 ----------------

THEME_SYSTEM = """你是報社的總編輯，從今天的標題裡找出「趨勢」：好幾件不同的事，都在講同一個具體的主題或同一個方向。
以「繁體中文（台灣用語）」輸出 JSON：
- themes：最多 5 個，最明顯的排前面。每個有：
  - ids：屬於這個主題的編號，至少 3 則，而且要是不同的事
  - name：主題名稱，12 字以內，要具體，例如「AI 晶片出口管制」「少子化對策」「皮膚製作求助」
  - about：什麼樣的新聞算這個主題，30 字以內
不算趨勢：
- 只是同一個分類或地區（「政治新聞」「國際動態」「科技發展」「社會事件」）
- 把兩個不相干的主題合在一起（「經濟與公共衛生」「醫療與社會議題」）
- 同一件事的不同報導
找不到就回傳空陣列，不要硬湊。"""

THEME_SCHEMA = {
    "type": "object",
    "properties": {
        "themes": {
            "type": "array", "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {"ids": {"type": "array", "items": {"type": "integer"}},
                               "name": {"type": "string"}, "about": {"type": "string"}},
                "required": ["ids", "name", "about"],
            },
        },
    },
    "required": ["themes"],
}

MEMBER_SYSTEM = """下面有一個主題，和一份標題清單。挑出「直接在講這個主題」的編號，輸出 JSON 的 ids。
標題的主要內容就是這個主題才算；只是提到同一個人、同一家公司、同一個國家，或要拐個彎才扯得上關係，都不算。
寧可少選，不要選錯；一則都沒有就回傳空陣列。"""

MEMBER_SCHEMA = {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "integer"}}},
                 "required": ["ids"]}

TREND_SYSTEM = """你是報社編輯，替日報的「趨勢」欄寫一段話。下面是同一個主題的幾則新聞，分成今天和前幾天。
以「繁體中文（台灣用語）」輸出 JSON：
- name：這幾件事共同的主題，10 字以內，越具體越好，用新聞裡的詞（例如「AI 晶片出口管制」「茲卡與 MERS 防疫」），
  不要用「政策」「議題」「動態」這種空泛的詞
- text：2 句，90 字以內。第一句寫這幾件事合起來的共同方向；第二句舉今天的 1 到 2 件具體的事當例子（誰、做了什麼）。
  有前幾天的新聞時，可以寫和前幾天相比有什麼不同
規則：
- 只能用提供的內容，不要補充背景，不要預測未來
- 沒有證據不要說兩件事有因果關係；不要寫「越來越多」「持續升溫」「大幅增加」這類數量變化，數量由程式統計
- 看法要寫出是誰說的；論壇貼文要寫明是網友說的
- 不要寫「反映」「凸顯」「引發關注」這類解讀，不要寫「第 1 則」這種編號"""

TREND_SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}, "text": {"type": "string"}},
                "required": ["name", "text"]}

# 拿掉這些詞之後什麼都不剩的，是分類名稱，不是趨勢（「政治與立法動態」「經濟與公共衛生」）
_GENERIC_THEME = re.compile(
    "新聞|動態|事件|議題|發展|消息|話題|趨勢|討論|資訊|局勢|情勢|關係|活動|問題|政治|立法|行政|政策|政府|選舉|社會|經濟|財經|"
    "產業|市場|企業|國際|全球|地方|國內|外交|科技|技術|創新|應用|研究|醫療|公共|衛生|健康|生活|文化|娛樂|教育|環境|能源|體育|安全|"
    "台灣|臺灣|中國|美國|日本|兩岸|美中|台日|相關|重大|及其|[與和及、・/\\s的]")
_COUNT_WORDS = ("越來越", "愈來愈", "升溫", "增加趨勢", "日益", "持續增", "頻傳")


def _theme_name(name: str) -> str:
    """整理主題名稱；太空泛就回傳空字串。「醫療與防疫政策」這種把分類硬湊在一起的，只留具體的那一半。"""
    name = name.strip()
    if not 2 <= len(name) <= 20:
        return ""
    parts = [p.strip() for p in re.split("[與和及、]", name) if p.strip()]
    good = [p for p in parts if len(_GENERIC_THEME.sub("", p)) >= 2]
    return name if len(good) == len(parts) else good[0] if good else ""


def _line(i: int, s: dict) -> str:
    k = kinds.get(s.get("site_type"))
    tag = s.get("category") or "其他" if k.key == "news" else k.label
    return f"{i}. [{tag}] {s['title']}"


def _pool(theme: dict, seeds: list[dict], stories: list[dict], limit: int) -> list[dict]:
    """可能屬於這個主題的新聞：標題、關鍵字和主題或已知成員有重疊的，最像的排前面。"""
    grams = cluster._bigrams(theme["name"] + theme["about"])
    for s in seeds:
        grams |= {g for k in s.get("keywords") or [] for g in cluster._bigrams(k)}
    kws = {k.lower() for s in seeds for k in s.get("keywords") or []}

    def score(s: dict) -> int:
        return (len(grams & cluster._bigrams(s["title"] + "".join(s.get("keywords") or [])))
                + 3 * len(kws & {k.lower() for k in s.get("keywords") or []}))
    scored = sorted(((score(s), -i, s) for i, s in enumerate(stories)), key=lambda x: x[:2], reverse=True)
    return [s for v, _i, s in scored if v >= 2][:limit]


def _direction(n: int, total: int, prev: list[int], total_prev: int) -> str:
    """和前幾天相比（prev：前幾天每天幾則）。每天蒐集的則數不同，所以占比也往同一邊變、而且比前幾天每一天都多（少），
    才說變多（變少），不會和旁邊的圖矛盾；前幾天資料太少就不下結論。"""
    n_prev, days = sum(prev), len(prev)
    if total_prev < 20 or total < 10:
        return ""
    if not n_prev:
        return "新出現"
    by_day = n / (n_prev / days)
    share = (n / total) / (n_prev / total_prev)
    if n + n_prev >= 5 and by_day >= 1.5 and share >= 1.5 and n > max(prev):
        return "變多"
    if n + n_prev >= 5 and by_day <= 0.67 and share <= 0.67 and n < min(prev):
        return "變少"
    return "持續"


def _count_text(n: int, n_prev: int, days: int) -> str:
    """「今天 7 則，前幾天平均 5 則」"""
    if not n_prev:
        return f"今天 {n} 則"
    avg = n_prev / days
    return f"今天 {n} 則，前幾天平均" + (f" {avg:.0f} 則" if avg >= 1 else "不到 1 則")


def _recurring(stories: list[dict], limit: int = 20) -> list[tuple[str, int]]:
    """今天反覆出現的關鍵字（至少 3 則），當作找趨勢的線索；國名、分類名不算。"""
    texts = [s["title"] + "　" + "　".join(s.get("keywords") or []) for s in stories]
    kws = {k for s in stories for k in s.get("keywords") or []
           if len(k) >= 2 and k not in speakers.PLACES and _GENERIC_THEME.sub("", k)}
    n = Counter({k: sum(1 for t in texts if k in t) for k in kws})
    return [(k, c) for k, c in n.most_common(limit) if c >= 3]


def trends(today: list[dict], history: list[dict], parallel: Parallel) -> list[dict]:
    """today：今天的事件（依重要性排序）；history：前幾天的事件，每則有 date。"""
    pool = today[:60]
    if len(pool) < 5:
        return []
    hints = "、".join(f"{k}（{c} 則）" for k, c in _recurring(today))
    d = llm.chat_json(THEME_SYSTEM, "今天的標題：\n" + "\n".join(_line(i + 1, s) for i, s in enumerate(pool))
                      + (f"\n\n反覆出現的詞（線索）：{hints}" if hints else ""),
                      THEME_SCHEMA, temperature=0.2, num_predict=900)
    themes = []
    for t in d.get("themes") or []:
        name, about = (t.get("name") or "").strip(), (t.get("about") or "").strip()
        ids = list(dict.fromkeys(i for i in t.get("ids") or [] if isinstance(i, int) and 1 <= i <= len(pool)))
        # 「公共衛生」這種單一分類先留著，確認完成員再請 AI 取具體的名稱；「經濟與公共衛生」是硬湊的，不要
        name = _theme_name(name) or ("" if re.search("[與和及、]", name) else name)
        if len(ids) >= 2 and 2 <= len(name) <= 20:
            themes.append({"name": name, "about": about, "seeds": [pool[i - 1] for i in ids[:12]]})

    # 逐個主題確認成員：今天和前幾天分開問，清單短、判斷才準
    jobs = []
    for t in themes:
        near = {s["id"]: s for s in [*t["seeds"], *_pool(t, t["seeds"], today, 25)]}
        jobs.append((t, "today", list(near.values())[:30]))
        old = _pool(t, t["seeds"], history, 30)
        if old:
            jobs.append((t, "prev", old))

    def members(job) -> list[dict]:
        t, _when, items = job
        r = llm.chat_json(MEMBER_SYSTEM, f"主題：{t['name']}（{t['about']}）\n\n標題清單：\n"
                          + "\n".join(_line(i + 1, s) for i, s in enumerate(items)),
                          MEMBER_SCHEMA, temperature=0, num_predict=300)
        got = dict.fromkeys(i for i in r.get("ids") or [] if isinstance(i, int) and 1 <= i <= len(items))
        return [items[i - 1] for i in got]

    for (t, when, _items), got in zip(jobs, _ok(parallel(members, jobs))):
        t[when] = got or []

    order = {s["id"]: i for i, s in enumerate(today)}
    kept: list[dict] = []
    for t in themes:
        t["today"] = sorted(t.get("today") or [], key=lambda s: order[s["id"]])
        t["prev"] = t.get("prev") or []
        ids = {s["id"] for s in t["today"]}
        if len(ids) < 2 or len(ids) + len(t["prev"]) < 3:
            continue
        # 和前面的主題大半是同一批新聞：同一個趨勢換句話說
        if any(len(ids & k["ids"]) > min(len(ids), len(k["ids"])) / 2 for k in kept):
            continue
        t["ids"] = ids
        kept.append(t)
    kept = kept[:MAX_TRENDS]

    def write(t: dict) -> dict:
        def show(items):
            return "\n".join(f"- {s['title']}：{s.get('one_line') or ''}" for s in items)
        user = f"主題：{t['name']}\n\n今天：\n{show(t['today'][:6])}"
        if t["prev"]:
            user += f"\n\n前幾天：\n{show(t['prev'][:4])}"
        return llm.chat_json(TREND_SYSTEM, user, TREND_SCHEMA, temperature=0.2, num_predict=400)

    dates = sorted({s["date"] for s in history})
    n_prev_days = len(dates)
    out = []
    for t, d in zip(kept, _ok(parallel(write, kept))):
        text = (d or {}).get("text") or ""
        t["name"] = _theme_name((d or {}).get("name") or "") or _theme_name(t["name"])
        if not t["name"]:
            continue
        used = [*t["today"], *t["prev"]]
        base = "\n".join(_story_text(s) for s in used)
        text = "".join(x + "。" for x in text.split("。") if x and not any(w in x for w in _COUNT_WORDS))
        text = _checked(text, Source(base), base + t["name"], 130)
        out.append({
            "name": t["name"], "text": text,
            "n": len(t["today"]), "n_prev": len(t["prev"]), "prev_days": n_prev_days,
            "direction": _direction(len(t["today"]), len(today),
                                    [sum(s["date"] == d for s in t["prev"]) for d in dates], len(history)),
            "count_text": _count_text(len(t["today"]), len(t["prev"]), n_prev_days),
            # 每天幾則（畫圖用）；最後一筆是今天。只列有蒐集新聞的日子
            "series": [[d[5:].lstrip("0").replace("-0", "/").replace("-", "/"), sum(s["date"] == d for s in t["prev"])]
                       for d in dates] + [["今天", len(t["today"])]],
            "items": [{"id": s["id"], "title": s["title"]} for s in t["today"][:3]],
        })
    return out


# ---------------- 後續發展 ----------------

FOLLOW_SYSTEM = """甲是前幾天的新聞，乙是今天的新聞。判斷乙是不是「甲那件具體的事」的後續發展，以「繁體中文（台灣用語）」輸出 JSON：
- event：兩則共同的那件具體的事，20 字以內；沒有就回傳空字串。
  同一個案件、同一項政策或法案、同一場選舉、同一次談判才算；只是同一個人、同一家公司、同一個議題，不算
- followup：乙是甲的後續，而且有新的進展，才是 true；兩則內容一樣、沒有新進展就是 false
- before：前幾天的情況，30 字以內
- now：今天的新進展，40 字以內
before 只能用甲的內容，now 只能用乙的內容；數字照寫。"""

FOLLOW_SCHEMA = {
    "type": "object",
    "properties": {"event": {"type": "string"}, "followup": {"type": "boolean"},
                   "before": {"type": "string"}, "now": {"type": "string"}},
    "required": ["event", "followup", "before", "now"],
}


def followups(today: list[dict], history: list[dict], parallel: Parallel) -> list[dict]:
    new, old = [s for s in today if kinds.is_news(s)][:40], [s for s in history if kinds.is_news(s)]
    feats = {s["id"]: cluster._features(s) for s in [*new, *old]}
    pairs = []
    for s in new:
        near = sorted(((cluster._sim(feats[s["id"]], feats[o["id"]]), o["date"], o["id"], o) for o in old),
                      key=lambda x: x[:3], reverse=True)[:2]
        pairs += [(v, s, o) for v, _d, _i, o in near if v >= 0.18]
    pairs = [(s, o) for _v, s, o in sorted(pairs, key=lambda x: -x[0])[:12]]

    def brief(s: dict) -> str:
        return f"{s['title']}\n{s.get('one_line') or ''}\n" + "\n".join(f"- {p}" for p in (s.get("outline") or [])[:4])

    def check(p) -> dict:
        s, o = p
        return llm.chat_json(FOLLOW_SYSTEM, f"甲（{o['date']}）：\n{brief(o)}\n\n乙（今天）：\n{brief(s)}",
                             FOLLOW_SCHEMA, temperature=0, num_predict=400)

    found: dict[int, dict] = {}
    for (s, o), d in zip(pairs, _ok(parallel(check, pairs))):
        if not d or not d.get("followup") or not (d.get("event") or "").strip() or s["id"] in found:
            continue
        before, now = (d.get("before") or "").strip(), (d.get("now") or "").strip()
        if not now or not Source(_story_text(s)).ok(now):
            now = _summary(s)
        if not before or not Source(_story_text(o)).ok(before):
            before = o["title"]
        if _repeats(before, now) or _repeats(now, before + o["title"]):
            continue  # 只是隔天又報了一次，沒有新進展
        found[s["id"]] = {"id": s["id"], "title": s["title"], "date": o["date"],
                          "before": _shorten(before, 45), "now": _shorten(now, 55)}
    return [found[s["id"]] for s in new if s["id"] in found][:MAX_FOLLOWUPS]


# ---------------- 各方說法 ----------------

def voices(news: list[dict]) -> list[dict]:
    """重要新聞裡有名有姓的看法，一則新聞最多一句、一個人最多一句。"""
    out, seen = [], set()
    for s in news[:15]:
        for x in (x for a in s.get("articles") or [s] for x in a.get("statements") or []):
            who, text = (x.get("speaker") or "").strip(), (x.get("content") or "").strip()
            if (x.get("kind") != "看法" or len(text) < 10 or "？" in text or who in GENERIC_SPEAKERS or who in seen
                    or who.startswith(("網友", "民眾")) or not speakers.is_source(who)):
                continue
            seen.add(who)
            out.append({"speaker": who, "text": _shorten(text, 64), "id": s["id"], "title": s["title"]})
            break
        if len(out) >= MAX_VOICES:
            break
    return out


def drop_repeated(items: list[dict], points: list[dict]) -> list[dict]:
    """今日重點的「影響」已經寫過的話，下面不再寫一次。"""
    said = {p["id"]: p["what"] + p["impact"] for p in points}
    return [x for x in items if not (x["id"] in said and _repeats(x["text"], said[x["id"]]))]


def order_others(items: list[dict]) -> list[dict]:
    """新聞以外的類型：公告先，再來論壇（回覆多的）、部落格、論文。"""
    rank = {k.key: i for i, k in enumerate(kinds.OTHERS)}
    return sorted(items, key=lambda s: (rank.get(s.get("site_type"), 9), -heat(s)[0], -s["hotness"]))
