"""用 AI 分析單篇新聞：分類、中文標題、重點（誰說了什麼），以及熱門程度的「特徵檢核」。

小型模型直接打 1–5 分時，幾乎都給 4 分。所以改成讓模型回答具體、可檢查的是非題
（影響範圍多大、是否影響民眾……），分數由程式依固定規則計算，
這樣標準一致，也能在介面上顯示「為什麼是這個分數」。
"""
from __future__ import annotations

import re

from .. import config, kinds
from ..llm import client as llm
from . import speakers
from .grounding import Source

# 提示詞或評分規則改版時加 1；回報錯誤會記下版本，方便比較改版前後
PROMPT_VERSION = 8

SCOPES = ["全球", "全國", "地方", "特定產業或族群", "個人或軟性"]

# 寫標題、大綱時共用的規則（新聞、論壇、多家整合都用）
WRITING_RULES = """寫作規則（很重要）：
1. 分清楚「主張」和「事實」：評論者、名嘴、政治人物、網友的看法、推測、預言，一定要寫出是誰說的
   （例如「李○○認為…」「網友指…」），不可以寫成已經發生或已證實的事。
2. 網路用語、俚語、遊戲用語、迷因、綽號（例如「破防」「韭菜」「躺平」「塔綠班」「藍白」）照原文加引號引用，
   連同前後幾個字一起引用（例如寫「○○『破防』了」），不要換成其他詞，也不要用自己的話解釋它的意思；
   原文用了比喻或俚語，摘要就保留那個說法，不要改寫成你猜的具體行為。
3. 人物的身分、所屬組織、立場或陣營，只寫文章明確寫出的，文章沒寫就不要提，不可以用你自己的知識補上或推測。
   「被視為…」「被認為…」這類句子，主詞和對象照原文寫，不要套到別人身上。
4. 數字、人名、地名、引述照原文，不要四捨五入或替換。
5. 用中性的動詞（表示、指出、認為、批評、回應），不要用「痛批」「怒嗆」「打臉」「狠酸」「神回」這類帶情緒的字，
   除非是引號裡的原文。不要替任何一方下結論，不要評價誰對誰錯，也不要加入文章沒有的背景或立場。"""

STATEMENT_KINDS = ["事實", "看法", "預測"]

STATEMENTS_RULE = f"""重點（第一個寫）：
- statements：這篇文章的重點，3 到 5 則，依重要性排序，要涵蓋讀者需要知道的主要內容。
  每則是「誰說了什麼」，有三個欄位：
  - speaker：誰說的，照文章的稱呼寫（例如「交通部」「政論節目主持人李○○」「分析師」「網友」「路透社」）；
    一定是「人或機構」；記者自己敘述、已經發生的事寫「報導」。
    國家或政府宣布的事寫「某國政府」或文中的機關（例如「義大利政府」），不要只寫國名；
    句子的主詞是地名、會議或活動（例如「台灣和日本互為貿易夥伴」「峰會落幕」）時，speaker 寫「報導」
  - content：說了什麼，40 字以內，盡量沿用原文的句子與用語（保留引號、俚語、比喻），不要換成你自己的解讀
  - kind：只能選一個：{"、".join(STATEMENT_KINDS)}，看的是「內容」，不是「誰說的」：
    事實＝已經發生或正在發生的事、決定、數字、某人做過的事（例如「交通部修正辦法，明年元旦實施」
    「黃國昌說上週和盧秀燕見過面」「民眾黨曾提出公投提案」「股價漲 6%」），由誰說出來都還是事實；
    某人「做了」的動作也是事實：正式提出要求、致函、提案、提告、宣布、判決、逮捕
    （例如「議員致函商務部，要求提供出口紀錄」），content 要把這個動作寫出來；親眼目擊者描述看到的經過也是事實；
    看法＝批評、評價、感受、對動機或原因的解讀、只是口頭主張應該怎麼做（例如「這是雙標」「真的很恐怖」「政府應該補貼」）；
    預測＝對未來或假設情況的說法（例如「若不是…就會…」「明年可望…」「可能催生…」）
標題和一句話摘要要根據這些重點寫，不要加入重點裡沒有的內容；看法和預測要寫出是誰說的。"""

_SYSTEM = f"""@INTRO@，以「繁體中文（台灣用語）」輸出 JSON。
外文請翻譯成繁體中文。只根據文章內容判斷，不要捏造文章中沒有的事實。

{WRITING_RULES}

{STATEMENTS_RULE}

內容欄位：
@EXTRA@- is_news：@IS_NEWS@
- title：重新撰寫的中文標題，客觀、具體、30 字以內，不要聳動用語；如果主角是某人的看法，標題要寫出是誰的看法
- one_line：一句話摘要，50 字以內
- why_matters：@WHY@，60 字以內；
  只能用文章裡的資訊，不要自己推論、評價或寫「反映…」「凸顯…」「有助於…」這類解讀；文章沒提到就回傳空字串
- category：只能從以下選一個：{"、".join(config.CATEGORIES)}
- keywords：3 到 5 個關鍵字（人名、組織、地名、事件）

影響力檢核（照實回答，不要每題都填 true）：
- scope：事件直接影響的範圍，只能選一個：{"、".join(SCOPES)}
  （全球＝多國受影響，例如國際峰會、戰爭、跨國協議；
    全國＝整個國家的民眾或政策，例如政府政策、兩國之間的協議、全國性選舉與政黨動態；
    地方＝單一縣市或社區，例如縣市長選舉、地方建設；
    特定產業或族群＝主要是某些企業、產業、族群才在意，例如公司營運、產品、產業合作；
    個人或軟性＝個人故事、生活小品、娛樂）
- affects_public：是否「直接」改變一般民眾的生活、荷包、安全或健康（例如漲價、停班停課、新法上路、疫情、災害）；
  只是間接相關、只影響特定公司或產業、政治人物的發言或互動，都填 false
- major_development：是否為重大突發事件、關鍵決策或重大轉折（例如法案三讀、重大災害、選舉結果、戰爭爆發）；
  例行公告、活動、會面、評論、預測、公司營運消息、個人事件都填 false。大部分新聞都是 false
- soft_or_promo：是否為娛樂八卦、生活小品、產品宣傳或活動推廣
- hotness_reason：一句話說明影響力判斷，30 字以內

觀點檢核：
- multiple_sides：文章是否讓兩方以上、立場或角度不同的人各自說話（例如被批評的一方有回應、
  政府決定與反對團體的意見並陳、正反專家意見並陳）；只有一方說話、或多人說法同一個方向，都填 false；網友留言不算"""

# 每種來源類型的 AI 讀法。論壇的格式不同，另外寫在 FORUM_SYSTEM
KIND_PROMPTS = {
    "news": {
        "intro": "你是專業的新聞編輯，負責整理每日新聞。請閱讀新聞",
        "is_news": "這是否為一則新聞報導（廣告、活動頁、目錄頁、純影音頁面請填 false）",
        "why": "文章中提到的影響或後續：誰會受影響、接下來會怎樣（例如何時生效、下一步程序）",
    },
    "official": {
        "intro": "你是專業的編輯，負責整理政府機關、企業和組織發布的官方公告。請閱讀公告",
        "is_news": "是否值得整理。有實質內容的公告、新聞稿、政策、產品或版本發布填 true；徵才、導覽頁、目錄頁、空白頁填 false",
        "why": "公告寫到的影響與時程：適用對象、何時生效、要做什麼",
        "extra": "這是發布單位自己寫的：重點的 speaker 寫發布單位的名稱；它對自己的稱讚或宣傳算「看法」，不可以寫成事實。",
    },
    "blog": {
        "intro": "你是專業的編輯，負責整理部落格和專欄文章。請閱讀文章",
        "is_news": "是否值得整理。有實質內容的分析、教學、經驗、評論填 true；業配、抽獎、目錄頁、只有幾句話的近況填 false",
        "why": "作者提到的結論、建議或影響",
        "extra": "這是作者個人的文章：作者的意見、經驗和判斷，重點的 speaker 寫「作者」，標題和摘要要看得出是作者的看法。",
    },
    "research": {
        "intro": "你是專業的科普編輯，負責整理研究論文，讓一般讀者看得懂。請閱讀論文摘要或內文",
        "is_news": "是否為一篇研究論文或研究報告（投稿說明、目錄頁、徵稿啟事填 false）",
        "why": "文中寫到的應用或研究限制",
        "extra": "重點要涵蓋研究問題、方法和主要發現，speaker 寫「研究團隊」；專有名詞可以保留英文。"
                 "只能寫研究發現了什麼，不可以誇大成已經證實或已經能應用。",
    },
}


def system_for(kind: str | None) -> str:
    k = KIND_PROMPTS.get(kind or "news", KIND_PROMPTS["news"])
    extra = f"- {k['extra']}\n" if k.get("extra") else ""
    return (_SYSTEM.replace("@INTRO@", k["intro"]).replace("@IS_NEWS@", k["is_news"])
            .replace("@WHY@", k["why"]).replace("@EXTRA@", extra))


SYSTEM = system_for("news")

SCHEMA = {
    "type": "object",
    "properties": {
        "statements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "speaker": {"type": "string"},
                    "content": {"type": "string"},
                    "kind": {"type": "string", "enum": STATEMENT_KINDS},
                },
                "required": ["speaker", "content", "kind"],
            },
        },
        "is_news": {"type": "boolean"},
        "title": {"type": "string"},
        "one_line": {"type": "string"},
        "why_matters": {"type": "string"},
        "category": {"type": "string", "enum": config.CATEGORIES},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "scope": {"type": "string", "enum": SCOPES},
        "affects_public": {"type": "boolean"},
        "major_development": {"type": "boolean"},
        "soft_or_promo": {"type": "boolean"},
        "hotness_reason": {"type": "string"},
        "multiple_sides": {"type": "boolean"},
    },
    "required": [
        "statements", "is_news", "title", "one_line", "why_matters", "category", "keywords",
        "scope", "affects_public", "major_development", "soft_or_promo", "hotness_reason",
        "multiple_sides",
    ],
}

HOT_SIGNALS = ["affects_public", "major_development", "soft_or_promo"]

SCOPE_BASE = {"全球": 3.0, "全國": 2.5, "地方": 1.75, "特定產業或族群": 2.0, "個人或軟性": 1.0}


def _clamp(v: float) -> int:
    return max(1, min(5, int(v + 0.5)))


def hotness_from(sig: dict) -> int:
    """影響範圍為底分，影響民眾生活、重大進展加分，軟性或宣傳內容扣分。"""
    s = SCOPE_BASE.get(sig.get("scope", ""), 2.0)
    s += 0.75 if sig.get("affects_public") else 0
    s += 1.0 if sig.get("major_development") else 0
    s -= 1.0 if sig.get("soft_or_promo") else 0
    return _clamp(s)


_FUTURE = re.compile(r"將|會|可能|可望|預計|預估|預期|預料|估計|有望|恐|若|如果|未來|明年|下週|下月|即將|準備|計畫|打算|料")


def clean_statements(items) -> list[dict]:
    out = []
    for s in items or []:
        if not isinstance(s, dict):
            continue
        content = (s.get("content") or "").strip()
        if not content:
            continue
        speaker = (s.get("speaker") or "報導").strip()[:30]
        speaker, content = speakers.fix(speaker, content)  # 「義大利」「G20峰會」不是說話的人
        kind = s.get("kind") if s.get("kind") in STATEMENT_KINDS else "事實"
        if kind == "預測" and not _FUTURE.search(content):
            # 沒有任何「將、會、可能、預計…」的句子不是預測（小模型常把「要求提供紀錄」標成預測）
            kind = "事實" if speaker in ("報導", "記者") else "看法"
        out.append({"speaker": speaker, "content": content[:80], "kind": kind})
    return out[:5]


def outline_from(stmts: list[dict]) -> list[str]:
    """重點清單轉成純文字大綱（日報 Markdown、字卡、舊畫面用）：看法和預測一律標出是誰說的。"""
    out = []
    for x in stmts:
        if x["speaker"] in ("報導", "記者", ""):
            out.append(x["content"])
        else:
            out.append(f"{x['speaker']}：{x['content']}")
    return out


def _why(text, src) -> str:
    """「為什麼重要」：只留文章寫到的影響；模型自己的解讀、數字對不上的不要（介面上這一段會整段隱藏）。"""
    from .events import why_ok

    t = (text or "").strip()
    return t if why_ok(t) and src.ok(t) else ""


def _headline(d: dict, orig_title: str, stmts: list[dict], src) -> dict:
    """標題、一句話摘要的數字（含幣別）要對得上原文；對不上時標題用原始標題，摘要用第一個事實重點。"""
    t = (d.get("title") or "").strip()[:60]
    one = (d.get("one_line") or "").strip()
    if not t or not src.ok(t):
        t = orig_title.strip()[:60]
    if one and not src.ok(one):
        facts = [x["content"] for x in stmts if x["kind"] == "事實"]
        one = facts[0] if facts else ""
    return {"title": t, "one_line": one}


def analyze(source_name: str, title: str, content: str, char_limit: int, kind: str | None = None) -> dict:
    body = content[:char_limit]
    user = f"{'來源媒體' if kinds.get(kind).key == 'news' else '來源'}：{source_name}\n原始標題：{title}\n"
    user += f"\n內文：\n{body}"
    d = llm.chat_json(system_for(kind), user, SCHEMA)
    cat = d.get("category", "其他")
    src = Source(title, body)
    # 數字找不到出處的重點不用（原文寫「兩名」、重點寫「2名」也算對得上）
    stmts = [x for x in clean_statements(d.get("statements")) if src.ok(x["content"])]
    signals = {"scope": d.get("scope") if d.get("scope") in SCOPES else "特定產業或族群"}
    signals.update({k: bool(d.get(k, False)) for k in HOT_SIGNALS + ["multiple_sides"]})
    signals["pv"] = PROMPT_VERSION
    return {
        "is_news": bool(d.get("is_news", True)),
        "statements": stmts,
        **_headline(d, title, stmts, src),
        "outline": outline_from(stmts),
        "why_matters": _why(d.get("why_matters"), src),
        "category": cat if cat in config.CATEGORIES else "其他",
        "keywords": [k.strip() for k in d.get("keywords", []) if k and k.strip()][:6],
        "signals": signals,
        "hotness": hotness_from(signals),
        "hotness_reason": (d.get("hotness_reason") or "").strip(),
        "credibility": 0,           # 已不評可信度；資料庫欄位保留，固定填 0
        "credibility_reason": "",
    }


# ---------------- 論壇貼文 ----------------
# 論壇貼文不是新聞：重點放在「原 PO 說了什麼、網友怎麼看」。
# 熱門程度：有推文數時以網友參與度為主。

POST_TYPES = ["新聞轉貼", "爆料", "心得經驗", "問題討論", "情報整理", "閒聊"]

FORUM_SYSTEM = f"""你是網路輿情編輯，負責整理論壇上值得關注的討論。請閱讀貼文與網友留言，以「繁體中文（台灣用語）」輸出 JSON。
外文請翻譯成繁體中文。只根據貼文內容判斷，不要捏造。

{WRITING_RULES}
5. 原 PO 和網友的說法都是「網友說的」，大綱要寫成「原 PO 認為…」「網友指…」，不要寫成事實。

內容欄位：
- worth_reading：是否值得整理。有實質內容的討論、爆料、新聞轉貼、心得、情報填 true；
  板規公告、板務、徵求、交易、抽獎、內容空洞的閒聊填 false
- title：重新撰寫的中文標題，說清楚在討論什麼，30 字以內，不要聳動用語
- one_line：一句話說明原 PO 說了什麼，50 字以內
- outline：3 到 5 點重點，先寫貼文重點，最後一到兩點寫網友的主要看法，每點 40 字以內
- reactions：網友怎麼看，歸納留言中的主要立場或意見，60 字以內；沒有留言就回傳空字串
- category：只能從以下選一個：{"、".join(config.CATEGORIES)}
- keywords：3 到 5 個關鍵字

檢核（照實回答）：
- post_type：貼文類型，只能選一個：{"、".join(POST_TYPES)}
- scope：討論的事情影響範圍，只能選一個：{"、".join(SCOPES)}
- affects_public：是否直接影響一般民眾的生活、荷包、安全或健康
- major_development：討論的是否為重大事件或關鍵消息
- soft_or_promo：是否為娛樂八卦、生活小品、產品宣傳
- hotness_reason：一句話說明為什麼值得關注，30 字以內"""

FORUM_SCHEMA = {
    "type": "object",
    "properties": {
        "worth_reading": {"type": "boolean"},
        "title": {"type": "string"},
        "one_line": {"type": "string"},
        "outline": {"type": "array", "items": {"type": "string"}},
        "reactions": {"type": "string"},
        "category": {"type": "string", "enum": config.CATEGORIES},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "post_type": {"type": "string", "enum": POST_TYPES},
        "scope": {"type": "string", "enum": SCOPES},
        "affects_public": {"type": "boolean"},
        "major_development": {"type": "boolean"},
        "soft_or_promo": {"type": "boolean"},
        "hotness_reason": {"type": "string"},
    },
    "required": [
        "worth_reading", "title", "one_line", "outline", "reactions", "category", "keywords", "post_type",
        "scope", "affects_public", "major_development", "soft_or_promo",
        "hotness_reason",
    ],
}


def engagement_score(eng: dict) -> int | None:
    """依推文／留言數換算 1–5 分；沒有數據時回傳 None。"""
    n = eng.get("留言")
    if n is None:
        return None
    for limit, score in ((200, 5), (80, 4), (30, 3), (10, 2)):
        if n >= limit:
            return score
    return 1


def forum_hotness(sig: dict, eng: dict) -> int:
    topic = hotness_from(sig)
    e = engagement_score(eng)
    # 論壇的「熱門」主要看網友參與程度：推文數佔三分之二，話題本身佔三分之一
    return topic if e is None else _clamp((topic + 2 * e) / 3)


def analyze_forum(source_name: str, title: str, content: str, char_limit: int, eng: dict) -> dict:
    user = f"論壇：{source_name}\n原始標題：{title}\n"
    if eng.get("留言"):
        user += (f"互動：推 {eng.get('推', 0)}、噓 {eng.get('噓', 0)}、回應 {eng.get('→', 0)}\n" if "推" in eng
                 else f"互動：{eng['留言']} 則留言\n")
    body = content[:char_limit]
    user += f"\n貼文與留言：\n{body}"
    d = llm.chat_json(FORUM_SYSTEM, user, FORUM_SCHEMA)
    cat = d.get("category", "其他")
    signals = {
        "forum": True,
        "post_type": d.get("post_type") if d.get("post_type") in POST_TYPES else "閒聊",
        "scope": d.get("scope") if d.get("scope") in SCOPES else "個人或軟性",
    }
    signals.update({k: bool(d.get(k, False)) for k in HOT_SIGNALS})
    if eng.get("留言"):
        signals["engagement"] = eng
    signals["pv"] = PROMPT_VERSION
    return {
        "is_news": bool(d.get("worth_reading", True)),
        "statements": [],
        "title": (d.get("title") or title).strip()[:60],
        "one_line": (d.get("one_line") or "").strip(),
        "outline": [s.strip() for s in d.get("outline", []) if s and s.strip()][:5],
        "why_matters": (d.get("reactions") or "").strip(),  # 論壇貼文的這一欄是「網友怎麼看」
        "category": cat if cat in config.CATEGORIES else "其他",
        "keywords": [k.strip() for k in d.get("keywords", []) if k and k.strip()][:6],
        "signals": signals,
        "hotness": forum_hotness(signals, eng),
        "hotness_reason": (d.get("hotness_reason") or "").strip(),
        "credibility": 0,
        "credibility_reason": "",
    }
