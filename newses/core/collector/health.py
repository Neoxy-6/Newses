"""改版偵測：記住每個新聞來源平常的抓取狀況，這次明顯變差時判斷「網站可能改版了」。

記在來源的抓取策略（sources.strategy）裡的 "health" 欄位，重新學習時保留：

- links：平常列表抓到幾則（指數平均）
- ok_rate：平常讀到內文的比例（讀到內文的篇數 ÷ 有試的篇數，略過的付費文章不算）
- runs：記錄過幾次

至少要有 MIN_RUNS 次正常紀錄才會判斷，避免剛加入的來源被誤判。
"""
from __future__ import annotations

ALPHA = 0.3          # 這次的結果佔平均的比重
MIN_RUNS = 3         # 至少記錄幾次才開始判斷
LINKS_DROP = 1 / 3   # 列表連結數掉到平常的幾分之一以下算異常
MIN_USUAL_LINKS = 6  # 平常就很少連結的來源不判斷連結數
RATE_DROP = 0.35     # 內文成功率低於這個、而平常在 RATE_USUAL 以上算異常
RATE_USUAL = 0.7
MIN_TRIED = 4        # 至少試了幾篇才判斷成功率


def load(strategy: dict) -> dict:
    h = dict(strategy.get("health") or {})
    h.setdefault("links", 0.0)
    h.setdefault("ok_rate", 0.0)
    h.setdefault("runs", 0)
    return h


def links_problem(strategy: dict, n_links: int) -> str | None:
    """列表連結數明顯變少：回傳說明，正常回傳 None。"""
    h = load(strategy)
    if h["runs"] < MIN_RUNS or h["links"] < MIN_USUAL_LINKS:
        return None
    if n_links < h["links"] * LINKS_DROP:
        return f"列表只抓到 {n_links} 則，平常約 {round(h['links'])} 則"
    return None


def content_problem(strategy: dict, n_ok: int, n_tried: int) -> str | None:
    """內文大量讀不到（常常是抓到的連結已經不是文章）：回傳說明，正常回傳 None。"""
    h = load(strategy)
    if h["runs"] < MIN_RUNS or n_tried < MIN_TRIED or h["ok_rate"] < RATE_USUAL:
        return None
    if n_ok / n_tried < RATE_DROP:
        return f"{n_tried} 篇只讀到 {n_ok} 篇內文，平常約 {round(h['ok_rate'] * 100)}% 讀得到"
    return None


def record(strategy: dict, n_links: int, n_ok: int, n_tried: int) -> dict:
    """這次正常時才呼叫，更新平常的狀況。"""
    h = load(strategy)
    first = h["runs"] == 0
    h["links"] = round(n_links if first else h["links"] * (1 - ALPHA) + n_links * ALPHA, 2)
    if n_tried:
        rate = n_ok / n_tried
        h["ok_rate"] = round(rate if first or not h["ok_rate"] else h["ok_rate"] * (1 - ALPHA) + rate * ALPHA, 3)
    h["runs"] += 1
    return h
