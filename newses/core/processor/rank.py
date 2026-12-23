"""當天新聞的相對排名：把今天所有事件一次給模型，請它由重要到不重要排序。

單篇評分沒有比較對象，容易每篇都「看起來很重要」。排名一定會拉開差距，
再依名次換算成 1–5 分，和單篇特徵分數平均，得到當天的熱門程度。
"""
from __future__ import annotations

from ..llm import client as llm

MAX_RANKED = 40  # 一次最多排序幾則，超過的依特徵分數保留原分

SYSTEM = (
    "你是資深新聞編輯，正在決定今天日報的版面順序。"
    "請把下列新聞依「對一般台灣讀者的重要性與關注度」由高到低排序："
    "影響人數多、後果嚴重、讀者會討論的排前面；例行、小眾、軟性、宣傳內容排後面。"
    "每一則都要出現且只出現一次。"
)

def _schema(n: int) -> dict:
    # 限定陣列長度與數字範圍：沒有限制時，模型可能一直重複輸出數字，直到逾時（一次卡 5 分鐘）
    return {
        "type": "object",
        "properties": {"order": {"type": "array", "minItems": n, "maxItems": n,
                                 "items": {"type": "integer", "minimum": 1, "maximum": n}}},
        "required": ["order"],
    }


# 名次換分數的比例：前 5% 5 分、接下來 15% 4 分、35% 3 分、30% 2 分、最後 15% 1 分。
# 熱門程度是「當天的相對熱門」，一定要拉開差距，不然每則看起來都很重要。
BANDS = [(0.05, 5), (0.20, 4), (0.55, 3), (0.85, 2)]


def band_score(pos: int, total: int) -> int:
    """名次（0 起算）換成 1–5 分；第一名一定是 5 分。"""
    if pos == 0:
        return 5
    p = (pos + 0.5) / total
    for limit, score in BANDS:
        if p <= limit:
            return score
    return 1


def _rank_once(pool: list[dict]) -> list[int] | None:
    """請模型排序一次，回傳 pool 的索引（由重要到不重要）；模型漏掉太多則回傳 None。"""
    lines = [
        f"{i + 1}. [{s['category']}] {s['title']}：{s['one_line']}"
        + (f"（{s['n_sources']} 家媒體報導）" if s["n_sources"] > 1 else "")
        for i, s in enumerate(pool)
    ]
    user = "今天的新聞：\n" + "\n".join(lines) + "\n\n請回傳 order：新聞編號由最重要排到最不重要。"
    try:
        order = llm.chat_json(SYSTEM, user, _schema(len(pool)), temperature=0,
                              num_predict=len(pool) * 8 + 64, timeout=180).get("order", [])
    except llm.LLMError:
        return None
    seen: list[int] = []
    for n in order:
        if isinstance(n, int) and 1 <= n <= len(pool) and n - 1 not in seen:
            seen.append(n - 1)
    if len(seen) < len(pool) * 0.6:
        return None
    return seen + [i for i in range(len(pool)) if i not in seen]


def _feat(s: dict) -> int:
    """檢核題分數加多家報導加分（2 家 +1、3 家以上 +2）。"""
    return s["base"] + (0 if s["n_sources"] <= 1 else 1 if s["n_sources"] == 2 else 2)


def order_all(stories: list[dict]) -> list[int]:
    """把當天所有事件排出完整順序（由重要到不重要），回傳 id 清單。

    小模型一次排 40 則不太穩（例如會把社會案件排第一），所以排序依據是兩者各半：
    模型給的名次（換成 1–5）和檢核題分數加多家報導加分。模型沒排到的只看後者。"""
    ranked = rank(stories)
    n = max(2, len(ranked))

    def composite(s: dict) -> float:
        rk = ranked.get(s["id"])
        if not rk:
            return _feat(s)
        return (5 - 4 * (rk["pos"] - 1) / (n - 1) + _feat(s)) / 2

    return [s["id"] for s in sorted(stories, key=lambda s: (-composite(s), -s["n_sources"], s["id"]))]


def rank(stories: list[dict]) -> dict[int, dict]:
    """stories: [{id, title, one_line, category, n_sources, base}]，回傳 {id: {pos, of, score}}。

    模型會偏向照列出的順序排，所以用「正序」和「倒序」各排一次，取平均名次，抵銷順序偏差。
    """
    if len(stories) < 4:
        return {}
    pool = sorted(stories, key=lambda s: s["base"], reverse=True)[:MAX_RANKED]
    pool.sort(key=lambda s: s["id"])  # 列出順序與分數無關，避免暗示模型
    passes = []
    for listing in (pool, pool[::-1]):
        r = _rank_once(listing)
        if r is not None:
            passes.append({listing[i]["id"]: pos for pos, i in enumerate(r)})
    if not passes:
        return {}
    avg = {s["id"]: sum(p[s["id"]] for p in passes) / len(passes) for s in pool}
    base = {s["id"]: s["base"] for s in pool}
    ordered = sorted(avg, key=lambda i: (avg[i], -base[i]))
    total = len(ordered)
    return {sid: {"pos": i + 1, "of": total, "score": band_score(i, total)} for i, sid in enumerate(ordered)}
