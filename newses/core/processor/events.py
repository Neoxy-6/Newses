"""同一件事的多篇報導：讓模型判斷哪些是同一事件，再把多家報導整合成一則新聞。"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from .. import config
from ..llm import client as llm
from .analyze import WRITING_RULES
from . import speakers as speakers_mod

# ---------------- 判斷哪些報導是同一件事 ----------------

GROUP_SYSTEM = """你是新聞編輯，要把今天報導「同一件事」的新聞歸在一起。

同一件事的意思：同一場會議或活動、同一起事故或案件、同一項政策或宣布、同一場選舉結果等，
即使各家媒體的切入角度、標題用字不同，只要講的是同一件具體的事，就歸在一起。
不要只因為主題相近就歸在一起，例如「兩則不同的 AI 新聞」、「兩起不同的車禍」不是同一件事。

只回傳有兩則以上的組；只有自己一則的新聞不用列出。每個編號最多出現在一組。"""

GROUP_SCHEMA = {
    "type": "object",
    "properties": {
        "groups": {
            # 限制組數與每組篇數：小模型有時會不停重複同一組，限制住輸出格式它就必須結束
            "type": "array",
            "maxItems": 30,
            "items": {
                "type": "object",
                "properties": {
                    "event": {"type": "string"},
                    "ids": {"type": "array", "minItems": 2, "maxItems": 8, "items": {"type": "integer"}},
                },
                "required": ["event", "ids"],
            },
        }
    },
    "required": ["groups"],
}

MAX_GROUPED = 160  # 一次交給模型的上限


def group_events(articles: list[dict]) -> list[list[int]] | None:
    """articles: [{id, title, one_line, source_name}]。回傳同一事件的文章 id 群組（每組至少 2 則）；
    模型失敗時回傳 None，讓呼叫端改用標題相似度。"""
    if len(articles) < 2:
        return []
    pool = articles[:MAX_GROUPED]
    short = len(pool) > 60  # 新聞很多時只給標題，避免超出模型上下文
    lines = [
        f"{i + 1}. 〔{a['source_name']}〕{a['title']}" + ("" if short else f"：{a['one_line']}")
        for i, a in enumerate(pool)
    ]
    user = "今天的新聞：\n" + "\n".join(lines) + "\n\n請找出報導同一件事的新聞，回傳 groups。"
    try:
        # 上下文和其他呼叫一樣用 8192，Ollama 就不用為了這一次重新載入模型（開平行處理時特別明顯）；
        # 新聞非常多、放不下時才加大
        ctx = 8192 if len(user) <= 7000 else 16384
        data = llm.chat_json(GROUP_SYSTEM, user, GROUP_SCHEMA, temperature=0, num_ctx=ctx, num_predict=1500)
    except llm.LLMError as e:
        data = _salvage_groups(e.raw)  # 輸出被截斷：救回截斷前完整的組
        if data is None:
            return None
    used: set[int] = set()
    groups: list[list[int]] = []
    for g in data.get("groups", []):
        ids = []
        for n in g.get("ids", []):
            if isinstance(n, int) and 1 <= n <= len(pool) and n not in used:
                used.add(n)
                ids.append(pool[n - 1]["id"])
        if len(ids) >= 2:
            groups.append(ids)
    return groups


# ---------------- 逐對確認是不是同一件事 ----------------
# 一次看全部新聞分組時，小模型容易把主題相近的硬湊在一起；一次只比兩則就準確得多。

SAME_SYSTEM = """判斷兩則新聞是不是在報導「同一件具體的事」。

同一件事：同一個行動、同一場會面或會議、同一起案件或事故、同一項決定或宣布、同一場選舉。
兩則的標題、切入點、引用的人可以不同；一則講事情本身、另一則講這件事的細節、各方反應或後續，也算同一件事。例如：
- 「兩國元首在峰會會談」和「其中一國公布這場會談的內容」→ 是
- 「政府宣布電價不調整」和「環團批評電價不調整」→ 是
- 「某黨主席會晤某市長，互相打氣」和「同一場會晤沒有談到提名」→ 是（同一場會面的不同細節）
- 同一起事故或攻擊事件，一則講損失、另一則講服務暫停 → 是

這些「不是」同一件事：
- 同一個人物、公司或議題，但是不同的行動。例如「議員要求調查某公司產品流向」和「某公司暫停對某國出貨」→ 不是；
  「警方破獲某公司產品竊案」和「議員調查某公司產品流向」→ 不是
- 不同的兩場會面或談話，即使有同一個人參加。例如「甲黨主席會晤某市長」和「乙黨主席與同一位市長會面」→ 不是
- 研究報告或評論，和報告裡提到的另一件事。例如「智庫報告指某國軍方求購晶片」和「議員調查晶片流向」→ 不是
- 只是同產業、同主題、同地區

shared_event：兩則都在報導的那件具體的事（誰、做了什麼），25 字以內；找不到兩則共同的具體事件就回傳空字串。
same_event：有共同的具體事件就是 true。"""

SAME_SCHEMA = {
    "type": "object",
    "properties": {"shared_event": {"type": "string"}, "same_event": {"type": "boolean"}},
    "required": ["shared_event", "same_event"],
}

MAX_CHECKS = 100  # 一天最多確認幾對（同時處理 4 則時，每對平均 1.5 秒）


def _brief(a: dict) -> str:
    pts = json.loads(a["outline"] or "[]") if isinstance(a["outline"], str) else a["outline"]
    return f"〔{a['source_name']}〕{a['title']}\n{a['one_line']}\n" + "\n".join(f"- {p}" for p in pts[:2])


def _salvage_groups(raw: str) -> dict | None:
    """從被截斷的分組輸出救回完整的組；什麼都救不回來回傳 None。"""
    found = re.findall(r'"ids"\s*:\s*\[([\d,\s]*)\]', raw or "")
    groups = [{"ids": [int(x) for x in ids.split(",") if x.strip()]} for ids in found]
    return {"groups": groups} if groups else None


def pair_key(a: dict, b: dict) -> str:
    """一對報導的快取鍵：兩篇的 id 加上標題，重新分析後標題變了就會重新確認。"""
    x, y = sorted((a, b), key=lambda r: r["id"])
    h = hashlib.md5(f"{x['title']}\n{y['title']}".encode("utf-8")).hexdigest()[:8]
    return f"{x['id']}:{y['id']}:{h}"


def same_event(a: dict, b: dict) -> bool | None:
    """模型失敗時回傳 None。"""
    user = f"新聞甲：\n{_brief(a)}\n\n新聞乙：\n{_brief(b)}"
    try:
        d = llm.chat_json(SAME_SYSTEM, user, SAME_SCHEMA, temperature=0)
    except llm.LLMError:
        return None
    return bool(d.get("same_event")) and bool((d.get("shared_event") or "").strip())


MAX_GROUP = 6  # 模型一次提出超過這麼多則的一組，通常是把不相干的硬湊在一起，不採用


def candidate_pairs(groups: list[list[int]] | None, extra: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """要逐對確認的配對：標題相似的配對（extra，已依相似度排序）和模型分組內的配對輪流排，去除重複。

    兩邊輪流排：模型分組偶爾會提出一大組不相干的新聞，全部排在前面會用光確認的額度，
    標題明明很像的配對反而沒確認到。模型提出的組由小到大排（組越小通常越準）。"""
    from_groups: list[tuple[int, int]] = []
    for g in sorted((g for g in groups or [] if 2 <= len(g) <= MAX_GROUP), key=len):
        for i, x in enumerate(g):
            for y in g[i + 1 :]:
                from_groups.append((min(x, y), max(x, y)))
    sims = [(min(x, y), max(x, y)) for x, y in extra]
    out: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for i in range(max(len(sims), len(from_groups))):
        for src in (sims, from_groups):
            if i < len(src) and src[i] not in seen:
                seen.add(src[i])
                out.append(src[i])
    return out[:MAX_CHECKS]


# ---------------- 把多家報導整合成一則新聞 ----------------

MERGE_SYSTEM = f"""你是專業的新聞編輯。以下是多家媒體對「同一件事」的報導（每家附上文中的說法清單和內文開頭），
請整合成一則完整的新聞。以「繁體中文（台灣用語）」輸出 JSON。

{WRITING_RULES}

欄位（照順序寫）：
- title：整合後的新聞標題，25 字以內，只寫各家都報導的核心事實
- one_line：一句話說明發生什麼事（誰、做了什麼），50 字以內
- outline：4 到 6 點重點，先寫核心事實（誰、做了什麼、什麼時候、數字），再寫各方的說法和反應；
  綜合各家報導，不要重複，每點 45 字以內；不要在每一點後面加媒體名稱；看法、預測要寫出是誰說的
- why_matters：報導中提到的影響或後續：誰會受影響、接下來會怎樣（例如何時生效、下一步程序），60 字以內；
  只能用報導裡的資訊，不要自己推論、評價或寫「反映…」「凸顯…」這類解讀；報導沒提到就回傳空字串
- differences：只有各家報導的「事實互相矛盾」時才寫（例如數字不同、時間不同、說法相反），寫出哪家說什麼，60 字以內；
  某家有提到、別家沒提到，不算；側重點不同，也不算；大部分情況都是回傳空字串
- category：從 {"、".join(config.CATEGORIES)} 中選一個
- keywords：3 到 6 個關鍵字
只能使用報導中有的資訊，不要自己補充；數字照報導寫，不要換算或合併。"""

MERGE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "one_line": {"type": "string"},
        "outline": {"type": "array", "items": {"type": "string"}},
        "why_matters": {"type": "string"},
        "differences": {"type": "string"},
        "category": {"type": "string", "enum": config.CATEGORIES},
        "keywords": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "one_line", "outline", "why_matters", "differences", "category", "keywords"],
}

# 各家報導角度：另外用一次小的呼叫。只給模型「程式比對出來、只有這家有」的內容，
# 小模型才不會又把各家的標題抄一遍。
ANGLE_SYSTEM = """幾家媒體報導了同一件事。各家都有的核心事件已經寫在最上面；
下面列出每家媒體「只有這家有、別家沒有」的內容（程式逐句比對出來的）。
替每家媒體寫一句 angle，告訴讀者「看這家能多知道什麼」，以「繁體中文（台灣用語）」輸出 JSON：
- 從這家的清單挑最重要的一兩項，35 字以內，直接寫出內容本身：具體的事實、數字，或誰說了什麼
  例如「市府說明新制明年 7 月上路，違者罰 6000 元」「店家：營業額少了三成」
  不要只說「補充了…」「多了…的數字」而不寫出內容
- 不要再寫一次核心事件；不要寫「著重…」「聚焦…」「深入報導…」這種空泛的話；不要評論媒體
- 只能用清單裡的內容，數字照寫"""

ANGLE_SCHEMA = {
    "type": "object",
    "properties": {
        "viewpoints": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"source": {"type": "string"}, "angle": {"type": "string"}},
                "required": ["source", "angle"],
            },
        },
    },
    "required": ["viewpoints"],
}

MAX_MERGED = 8  # 一個事件最多參考幾篇報導


_NUMBERED = re.compile(r"報導\s*([0-9０-９]+|[一二三四五六七八九十])")
_CN_NUM = {c: i + 1 for i, c in enumerate("一二三四五六七八九十")}


def _name_outlets(text: str, items: list[dict]) -> str:
    """模型有時用「報導3」稱呼某一篇，換成媒體名稱，讀者才看得懂。"""
    def repl(m: re.Match) -> str:
        t = m.group(1)
        n = _CN_NUM.get(t) or int(t.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
        return items[n - 1]["source_name"] if 1 <= n <= len(items) else m.group(0)

    return _NUMBERED.sub(repl, text)


EXCERPT = 700        # 每家附上內文開頭幾個字（數字、細節以內文為準）
EXCERPT_TOTAL = 3500  # 全部內文摘錄的上限，避免超出模型上下文

# 各家角度、說法不同：小模型常寫成這類空泛的話，或把「某家沒提到」當成說法不同
_VAGUE_ANGLE = re.compile(r"^(著重|聚焦|側重|強調|關注|偏重)[^，,、]{0,14}$")
_NOT_CONFLICT = ("未提", "沒有提", "沒提", "未報導", "側重", "著重", "聚焦", "角度", "強調", "較多", "較少",
                 "內容不同", "看法不同", "一致")


_SAID = ("表示", "指出", "聲稱", "認為", "強調", "說明", "判處", "被判", "呼籲", "批評")
# 「為什麼重要」只要報導裡寫到的影響；這些詞通常是模型自己的解讀
_OPINION = ("反映", "凸顯", "突顯", "顯示出", "意味", "象徵", "引發關注", "備受關注")


def why_ok(text: str) -> bool:
    return bool(text) and len(text) <= 90 and not any(w in text for w in _OPINION)


def _excerpt(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t[:n] + ("…" if len(t) > n else "")


_PUNCT = re.compile(r"[\s，。、；：「」『』（）()！？,.:;!?\"'《》〈〉—…\-]")
UNIQUE_COVER = 0.4   # 一句話的兩字詞有多少出現在別家：低於這個就算「只有這家有」
SAME_COVER = 0.85    # 兩家的內容幾乎一樣（同一則通訊社稿）


def _bigrams(text: str) -> set[str]:
    t = _PUNCT.sub("", text or "")
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _cover(text: str, other: set[str]) -> float:
    g = _bigrams(text)
    return len(g & other) / len(g) if g else 1.0


def _sentences(text: str, limit: int = 1500) -> list[str]:
    t = re.sub(r"\s+", " ", (text or "")[:limit])
    return [x.strip() for x in re.split(r"(?<=[。！？])", t) if 12 <= len(x.strip()) <= 120]


# 內文裡不是新聞內容的句子：編譯、記者署名、延伸閱讀、圖說
_JUNK = re.compile(r"編譯|責任編輯|記者.{0,6}(報導|攝)|延伸閱讀|更多新聞|圖／|圖/|點我|訂閱|下載.{0,4}APP|^\W*\d{6,}")


def _same_person(a: str, b: str) -> bool:
    """「美國民主黨籍參議員華倫」和「美國民主黨籍聯邦參議員華倫」是同一個人：名字結尾相同、頭銜大多重疊。"""
    if a in b or b in a:
        return True
    ga, gb = _bigrams(a), _bigrams(b)
    return a[-2:] == b[-2:] and len(ga & gb) / max(1, min(len(ga), len(gb))) >= 0.6


def outlet_uniques(items: list[dict]) -> dict:
    """逐句比對各家報導，找出「只有這家有、別家沒有」的說法和細節（不交給模型判斷，比較可靠）。
    同一家的多篇報導算在一起。回傳 {媒體: {"unique": [獨有內容], "speakers": [引用的人], "same_as": 內容幾乎一樣的另一家}}。"""
    by: dict[str, list[dict]] = {}
    for a in items:
        by.setdefault(a["source_name"], []).append(a)
    text = {src: " ".join(x for a in aa for x in (a.get("orig_title") or a["title"], a.get("content") or "",
                                                   *a["outline"], *(s["content"] for s in a.get("statements") or [])))
            for src, aa in by.items()}
    grams = {src: _bigrams(t) for src, t in text.items()}
    out: dict[str, dict] = {}
    for src, aa in by.items():
        others = [g for o, g in grams.items() if o != src]
        other = set().union(*others) if others else set()
        cands, speakers = [], []
        for a in aa:
            for st in a.get("statements") or []:
                who = st["speaker"].strip()
                if who in ("報導", "記者") or who in by:
                    cands.append(st["content"])
                    continue
                cands.append(f"{who}：{st['content']}")
                if len(who) <= 24 and not any(w in who for w in _SAID) and speakers_mod.is_source(who) \
                        and not any(_same_person(who, x) for x in speakers):
                    speakers.append(who)
            cands += _sentences(a.get("content") or "")
        unique: list[str] = []
        for x in cands:
            if _JUNK.search(x) or _cover(x, other) >= UNIQUE_COVER:
                continue
            if any(_cover(x, _bigrams(u)) > 0.6 for u in unique):
                continue
            unique.append(x)
        # 引用的人：別家沒引用的排前面
        speakers.sort(key=lambda w: _cover(w, other) >= 0.8)
        same_as = ""
        if not unique:
            same_as = next((o for o, g in grams.items() if o != src and _cover(text[src], g) >= SAME_COVER), "")
        out[src] = {"unique": unique[:5], "speakers": speakers[:3], "same_as": same_as}
    return out


def _angle_ok(angle: str, unique: list[str], other: set[str]) -> bool:
    """角度要講得出這家獨有的內容：和獨有清單重疊夠多，或大部分不在別家報導裡。"""
    g = _bigrams(angle)
    if not g or not unique or _VAGUE_ANGLE.match(angle):
        return False
    own = set().union(*(_bigrams(u) for u in unique))
    return len(g & own) / len(g) >= 0.4 or len(g & other) / len(g) < 0.5


_ANGLE_OPINION = _OPINION + ("顯示", "可見", "說明了", "代表", "仍處於")


def _strip_opinion(text: str) -> str:
    """拿掉模型自己加在後面的解讀子句（「…，顯示兩岸關係仍處於緊張狀態」）。"""
    parts = [p for p in re.split(r"(?<=[，；,])", text) if p]
    keep = [p for p in parts if not any(w in p for w in _ANGLE_OPINION)]
    return "".join(keep).rstrip("，；, ") if keep else ""


def _fallback_angle(unique: list[str]) -> str:
    """模型寫不出來時，直接用最短的一則獨有內容；太長就在逗號處截斷。"""
    if not unique:
        return ""
    u = min(unique[:3], key=len)
    if len(u) <= 40:
        return u
    cut = max(u.rfind(c, 0, 40) for c in "，；,")
    return u[:cut] if cut >= 15 else u[:39] + "…"


def outlet_angles(core: str, use: list[dict], ground) -> list[dict]:
    """各家報導角度：每家一行「看這家能多知道什麼」。只有一家媒體時不用比，回傳空的。"""
    info = outlet_uniques(use)
    if len(info) < 2:
        return []
    lines = [f"各家都有的核心事件：{core}"]
    for src, x in info.items():
        lines.append(f"\n【{src}】只有這家有：")
        lines += [f"  - {u}" for u in x["unique"]] or ["  （沒有）"]
    ask = [src for src, x in info.items() if x["unique"]]
    d = {}
    if ask:
        try:
            d = llm.chat_json(ANGLE_SYSTEM, "\n".join(lines), ANGLE_SCHEMA, temperature=0.2, num_predict=600)
        except llm.LLMError:
            d = {}
    got = {}
    for v in d.get("viewpoints") or []:
        if isinstance(v, dict) and v.get("source") in info and v.get("source") not in got:
            got[v["source"]] = (v.get("angle") or "").strip()
    texts = {src: set().union(*(_bigrams(a.get("content") or "") | _bigrams(a["title"]) for a in use
                                if a["source_name"] == src)) for src in info}
    out: list[dict] = []
    for src, x in info.items():
        other = set().union(*(g for o, g in texts.items() if o != src))
        angle = _strip_opinion(got.get(src, ""))
        if not (angle and ground.ok(angle) and _angle_ok(angle, x["unique"], other)):
            angle = _fallback_angle(x["unique"])
        if not angle:
            # 沒有獨有的內容：多半是轉載同一則通訊社稿，和那一家合成一行
            twin = next((v for v in out if x["same_as"] and x["same_as"] in v["source"].split("、")), None)
            if twin is None and x["same_as"]:
                twin = next((v for v in out if v["angle"] == "內容大致相同（同一則稿）"), None)
            if twin is not None:
                twin["source"] += "、" + src
                if not twin.get("own"):
                    twin["angle"] = "內容大致相同（同一則稿）"
                twin["voices"] = (twin["voices"] + [w for w in x["speakers"]
                                                    if not any(_same_person(w, v) for v in twin["voices"])])[:3]
                continue
            angle = "內容大致相同（同一則稿）" if x["same_as"] else "沒有別家以外的內容"
        out.append({"source": src, "angle": angle, "voices": x["speakers"], "own": bool(x["unique"])})
    # 有獨有內容的排前面；「內容相同」的放最後
    out.sort(key=lambda v: not v["own"])
    return [{"source": v["source"], "angle": v["angle"], "voices": v["voices"]} for v in out]


def _differences(text: str, names: set[str], src) -> str:
    """只留真的「說法互相矛盾」：要提到兩家以上的媒體、不是「某家沒提到」或「側重不同」、數字對得上原文。"""
    if not text or sum(1 for n in names if n in text) < 2:
        return ""
    if any(w in text for w in _NOT_CONFLICT) or not src.ok(text):
        return ""
    return text


def merge_story(items: list[dict]) -> dict:
    """items: [{source_name, title, one_line, outline(list), statements(list), why_matters, category, keywords(list),
    content(可省略)}]。模型失敗時改用第一篇的內容（呼叫端排好順序）。"""
    from .grounding import Source

    use = items[:MAX_MERGED]
    per = min(EXCERPT, EXCERPT_TOTAL // max(1, len(use)))
    parts = []
    for a in use:
        pts = "\n".join(f"  - {p}" for p in a["outline"])
        said = "\n".join(f"  - [{x['kind']}] {x['speaker']}：{x['content']}" for x in a.get("statements") or [])
        part = f"【{a['source_name']}】{a['title']}\n{a['one_line']}"
        part += f"\n說法：\n{said}" if said else f"\n重點：\n{pts}"
        if a.get("content"):
            part += f"\n內文開頭：{_excerpt(a['content'], per)}"
        parts.append(part)
    user = "\n\n".join(parts)
    ground = Source(*[x for a in use for x in (a["title"], a["one_line"], a.get("orig_title", ""), a.get("content", ""),
                                            *a["outline"], *(s["content"] for s in a.get("statements") or []))])
    try:
        d = llm.chat_json(MERGE_SYSTEM, user, MERGE_SCHEMA, temperature=0.2)
    except llm.LLMError:
        d = {}
    rep = items[0]
    cat = d.get("category")
    if cat not in config.CATEGORIES:
        cat = Counter(a["category"] for a in items).most_common(1)[0][0]
    # 數字找不到出處的句子不用（小模型整合時偶爾會把數字寫錯）
    outline = [s.strip() for s in d.get("outline", []) if s and s.strip() and ground.ok(s)][:6]
    names = {a["source_name"] for a in items}

    def grounded(key: str) -> str:
        v = (d.get(key) or "").strip()
        return v if v and ground.ok(v) else ""

    title = grounded("title") or rep["title"]
    one_line = grounded("one_line") or rep["one_line"]
    why = grounded("why_matters") if d else rep["why_matters"]
    why = why if why_ok(why) else ""
    return {
        "viewpoints": outlet_angles(f"{title}。{one_line}", use, ground),
        "title": title,
        "one_line": one_line,
        "outline": outline or rep["outline"],
        "why_matters": why,
        "differences": _differences(_name_outlets((d.get("differences") or "").strip(), use), names, ground),
        "category": cat,
        "keywords": [k.strip() for k in d.get("keywords", []) if k and k.strip()][:6] or rep["keywords"],
        "merged_by_ai": bool(d),
    }


MERGE_VERSION = 3  # 整合的寫法改了就加一：成員沒變的事件也會重新整合一次


def members_key(ids: list[int]) -> str:
    return f"{MERGE_VERSION}:{json.dumps(sorted(ids))}"


# ---------------- 今日統整 ----------------
