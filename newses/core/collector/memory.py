"""每個新聞來源的「內文讀法」記憶：蒐集時記下哪種方法有效，下次直接用。

記在來源的抓取策略（sources.strategy）裡的 "article" 欄位，重新學習列表抓法時會保留：

- browser：這個網站的內文要用瀏覽器引擎才讀得到（動態網站）。
  一般下載失敗、瀏覽器成功的次數明顯較多時開啟；之後直接用瀏覽器，省掉每篇先白試一次。
  每隔 RECHECK_EVERY 次蒐集會改回一般下載試一次，網站改版不再需要瀏覽器時就關掉。
- skip：網址區段（例如 udn.com/news/story/10930/）裡的文章總是付費或沒有內文，
  連續 SKIP_AFTER 篇都是這樣、而且沒有任何一篇成功過，之後這個區段的文章直接略過，不再下載。
- 計數會隨時間衰減，網站變了會慢慢跟著變。
"""
from __future__ import annotations

from urllib.parse import urlparse

DECAY = 0.7          # 每次蒐集前，舊的計數乘上這個數，讓最近的結果比較重要
RECHECK_EVERY = 10   # 用瀏覽器模式時，每幾次蒐集改回一般下載試一次
SKIP_AFTER = 3       # 同一個網址區段連續幾篇沒有內文就記下來略過
MAX_PREFIXES = 200   # 每個來源最多記幾個網址區段


def section(url: str) -> str:
    """網址所在的區段：網域加上去掉最後一段的路徑，例如 udn.com/news/story/10930/。"""
    p = urlparse(url)
    host = (p.hostname or "").removeprefix("www.")
    path = p.path.rsplit("/", 1)[0] + "/"
    return host + path


def load(strategy: dict) -> dict:
    m = dict(strategy.get("article") or {})
    m.setdefault("browser", False)
    m.setdefault("runs", 0)
    m.setdefault("static_ok", 0.0)
    m.setdefault("browser_ok", 0.0)
    m.setdefault("sections", {})   # {區段: [沒有內文的篇數, 成功的篇數]}
    m.setdefault("skip", [])
    return m


def use_browser_first(m: dict) -> bool:
    """這次蒐集是否直接用瀏覽器讀內文。"""
    return bool(m["browser"]) and m["runs"] % RECHECK_EVERY != 0


def should_skip(m: dict, url: str) -> bool:
    return section(url) in m["skip"]


def record(m: dict, *, static_ok: int, browser_ok: int, used_browser_first: bool,
           empty_urls: list[str], ok_urls: list[str]) -> dict:
    """依這次蒐集的結果更新記憶，回傳新的記憶。

    static_ok：一般下載就讀到內文的篇數；browser_ok：要靠瀏覽器才讀到的篇數；
    empty_urls：付費或只有選單、沒有內文的文章；ok_urls：讀到內文的文章。"""
    m = load({"article": m})
    m["runs"] += 1
    if static_ok or browser_ok:
        m["static_ok"] = m["static_ok"] * DECAY + static_ok
        m["browser_ok"] = m["browser_ok"] * DECAY + browser_ok
    # 這次直接用瀏覽器時，看不出一般下載行不行，所以只在「先用一般下載」的那幾次決定要不要切換
    if not used_browser_first:
        if m["browser"] and static_ok and not browser_ok:
            m["browser"] = False      # 重新檢查時一般下載就夠了：網站改版，不再需要瀏覽器
        elif browser_ok >= 2 and m["browser_ok"] >= 3 and m["browser_ok"] > 2 * m["static_ok"]:
            m["browser"] = True

    secs: dict = m["sections"]
    for u in empty_urls:
        secs.setdefault(section(u), [0, 0])[0] += 1
    for u in ok_urls:
        s = secs.setdefault(section(u), [0, 0])
        s[1] += 1
        s[0] = 0                      # 有成功的就不算「總是沒有內文」
    m["skip"] = sorted(k for k, (empty, ok) in secs.items() if empty >= SKIP_AFTER and ok == 0)
    if len(secs) > MAX_PREFIXES:      # 只留最近有用到的區段
        keep = set(m["skip"]) | {u and section(u) for u in empty_urls + ok_urls}
        m["sections"] = {k: v for k, v in secs.items() if k in keep}
    m["static_ok"] = round(m["static_ok"], 2)
    m["browser_ok"] = round(m["browser_ok"], 2)
    return m


def describe(strategy: dict) -> list[str]:
    """給「新聞來源」頁面看的說明。"""
    m = load(strategy)
    out = []
    if strategy.get("login"):
        out.append("用你的登入狀態讀取")
    if strategy.get("render"):
        out.append("列表要用瀏覽器引擎讀")
    if m["browser"]:
        out.append("內文要用瀏覽器引擎讀")
    if m["skip"] and not strategy.get("login"):  # 登入後付費區段不再略過
        out.append(f"略過 {len(m['skip'])} 個總是付費或沒有內文的網址區段")
    return out
