"""一次完整的「蒐集 → 分析 → 歸併 → 日報」流程，在背景執行緒中跑，並回報進度。"""
from __future__ import annotations

import json
import re
import threading
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta
from typing import Callable

from . import db, kinds
from .collector import browser, diagnose, extractor, health, images, memory, strategy
from .llm import client as llm
from .processor import analyze, cluster, events, rank
from .report import render

_lock = threading.Lock()
_cancel = threading.Event()
_listeners: list[Callable[[str, dict], None]] = []

state: dict = {
    "running": False,
    "run_id": None,
    "trigger": None,
    "phase": "idle",       # idle | collect | analyze | report | done | failed | cancelled
    "message": "",
    "done": 0,
    "total": 0,
    "started_at": None,
    "finished_at": None,
    "log": [],
    "stats": {},
}


def on_event(fn: Callable[[str, dict], None]) -> None:
    """註冊事件（例如系統匣通知）：fn(event, data)，event = finished | failed。"""
    _listeners.append(fn)


def _emit(event: str, data: dict) -> None:
    for fn in _listeners:
        try:
            fn(event, data)
        except Exception:
            pass


def _log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    state["log"] = (state["log"] + [line])[-200:]
    state["message"] = msg


def _progress(phase: str, done: int, total: int, msg: str | None = None) -> None:
    state.update(phase=phase, done=done, total=total)
    if msg:
        _log(msg)


def is_running() -> bool:
    return state["running"]


def cancel() -> None:
    _cancel.set()


def start(trigger: str = "manual", rescore_date: str | None = None) -> bool:
    """啟動背景流程；已在執行則回傳 False。rescore_date：不蒐集，只重新分析那一天的新聞。"""
    if not _lock.acquire(blocking=False):
        return False
    _cancel.clear()
    run_id = db.execute("INSERT INTO runs(trigger, started_at) VALUES(?, ?)", (trigger, db.now_iso()))
    state.update(
        running=True, run_id=run_id, trigger=trigger, phase="analyze" if rescore_date else "collect", message="開始",
        done=0, total=0, started_at=db.now_iso(), finished_at=None, log=[], stats={},
    )
    if not rescore_date:
        db.set_state("missed", None)
    threading.Thread(target=_run, args=(run_id, rescore_date), daemon=True, name="pipeline").start()
    return True


# 同時送幾則給模型。Ollama 開啟平行處理（OLLAMA_NUM_PARALLEL）時會一起算，快 2 倍以上；
# 沒開的話 Ollama 會自己排隊，結果一樣，只是不會變快
LLM_WORKERS = 4


def _parallel(fn: Callable, items: list, on_done: Callable[[int, object, object], None] | None = None) -> list:
    """用 LLM_WORKERS 個執行緒處理 items，結果依原順序回傳；例外會原樣放在結果裡。
    按下取消時，還沒開始的就不做，正在跑的等它結束。"""
    results: list = [None] * len(items)
    if not items:
        return results
    with ThreadPoolExecutor(min(LLM_WORKERS, len(items))) as ex:
        pending = {ex.submit(fn, x): i for i, x in enumerate(items)}
        n = 0
        try:
            while pending:
                done, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                for f in done:
                    i = pending.pop(f)
                    try:
                        results[i] = f.result()
                    except Exception as e:  # noqa: BLE001
                        results[i] = e
                    n += 1
                    if on_done:
                        on_done(n, items[i], results[i])
                _check_cancel()
        except BaseException:  # 取消或嚴重錯誤：還沒開始的不做了
            for f in pending:
                f.cancel()
            raise
    return results


class Cancelled(Exception):
    pass


def recover_interrupted() -> None:
    """App 啟動時呼叫：上次蒐集途中 Newses 被關閉（或電腦關機）的話，把那次標成未完成，
    畫面會提示「上次蒐集沒有完成」並可以再試一次。已抓到的文章還在，下次會接著分析。"""
    rows = db.query("SELECT id FROM runs WHERE status='running'")
    if not rows:
        return
    msg = "Newses 在蒐集途中被關閉。已抓到的文章都還在，按「再試一次」會接著分析。"
    for r in rows:
        db.execute("UPDATE runs SET status='failed', finished_at=?, log=COALESCE(log,'') || ? WHERE id=?",
                   (db.now_iso(), "\n中斷：" + msg, r["id"]))
    state.update(phase="failed", message=msg, finished_at=db.now_iso())


def _check_cancel() -> None:
    if _cancel.is_set():
        raise Cancelled()


def _run(run_id: int, rescore_date: str | None = None) -> None:
    status = "done"
    try:
        today = rescore_date or date.today().isoformat()
        stats = {"sources": 0, "new_articles": 0, "fetch_failed": 0, "analyzed": 0, "skipped": 0, "analyze_failed": 0,
                 "warnings": []}
        state["stats"] = stats  # 同一份 dict 隨時更新：中途失敗或取消時，紀錄裡也有已完成的數字
        settings = db.get_settings()
        if rescore_date:
            db.execute(
                "UPDATE articles SET status='new' WHERE news_date=? AND status IN ('analyzed','skipped')", (rescore_date,)
            )
            _log(f"重新分析 {rescore_date} 的新聞")
        else:
            _collect(run_id, today, settings, stats)
        _analyze(settings, stats)
        _check_cancel()
        score_day(today)
        _check_cancel()
        make_digest(today)
        _check_cancel()
        render.render(today, run_id)
        _progress("report", 1, 1, "日報已產生")
        state["stats"] = stats
        _log(f"完成：新文章 {stats['new_articles']} 篇，分析 {stats['analyzed']} 篇")
        _emit("finished", {"run_id": run_id, "stats": stats, "news_date": today})
    except Cancelled:
        status = "cancelled"
        _log("已取消")
    except Exception as e:
        status = "failed"
        _log(f"發生錯誤：{e}")
        traceback.print_exc()
        _emit("failed", {"run_id": run_id, "error": str(e)})
    finally:
        state.update(running=False, phase=status, finished_at=db.now_iso())
        db.execute(
            "UPDATE runs SET finished_at=?, status=?, stats=?, log=? WHERE id=?",
            (db.now_iso(), status, json.dumps(state["stats"], ensure_ascii=False), "\n".join(state["log"]), run_id),
        )
        _lock.release()


# ---------------- 蒐集 ----------------

KEEP_ON_RELEARN = ("article", "health", "login")  # 重新學習列表抓法時保留：內文讀法記憶、平常的抓取狀況、登入


def ensure_strategy(src: dict, force: bool = False) -> dict:
    row = db.query_one("SELECT strategy FROM sources WHERE id=?", (src["id"],)) if force else None
    st = json.loads((row or src)["strategy"] or "{}")
    if st.get("type") and not force:
        return st
    res = strategy.learn(src["url"])
    if not res.ok:
        raise RuntimeError(res.message)
    for k in KEEP_ON_RELEARN:
        if st.get(k):
            res.strategy[k] = st[k]
    db.execute(
        "UPDATE sources SET kind=?, strategy=? WHERE id=?",
        (res.strategy["type"], json.dumps(res.strategy, ensure_ascii=False), src["id"]),
    )
    return res.strategy


_PINNED = re.compile(r"^\s*(\[|【)?\s*(公告|板務|置頂|版務|檢舉|申訴)")


def _collect(run_id: int, today: str, settings: dict, stats: dict) -> None:
    sources = db.query("SELECT * FROM sources WHERE enabled = 1 ORDER BY id")
    stats["sources"] = len(sources)
    max_n = int(settings.get("max_articles_per_source", 15))
    for i, src in enumerate(sources):
        _check_cancel()
        _progress("collect", i, len(sources), f"蒐集：{src['name']}")
        try:
            forum = src.get("site_type") == "forum"
            st = ensure_strategy(src)
            links = strategy.list_links(st)
            relearned = False
            # 改版偵測一：列表抓不到或明顯變少 → 重新學習抓法
            problem = health.links_problem(st, len(links)) if links else "列表抓不到任何連結"
            if problem and st.get("type") == "html":
                _log(f"{src['name']}：{problem}，網站可能改版，重新學習爬取方式")
                st = ensure_strategy(src, force=True)
                links = strategy.list_links(st)
                relearned = True
            results = _with_list_info(_extract_source(src, st, _new_links(_recent(links, src), forum, max_n), forum), forum)
            # 改版偵測二：內文大量讀不到（抓到的多半已經不是文章）→ 重新學習後再試一次
            n_ok, n_tried = _ok_counts(results)
            content_problem = health.content_problem(st, n_ok, n_tried)
            if content_problem and not relearned and st.get("type") == "html":
                _log(f"{src['name']}：{content_problem}，網站可能改版，重新學習爬取方式")
                st = ensure_strategy(src, force=True)
                links = strategy.list_links(st)
                tried = {l.url for l, _ in results}
                more = _extract_source(src, st, [l for l in _new_links(_recent(links, src), forum, max_n) if l.url not in tried], forum)
                results += _with_list_info(more, forum)
                n_ok2, n_tried2 = _ok_counts(more)
                if n_tried2 >= health.MIN_TRIED:
                    content_problem = health.content_problem(st, n_ok2, n_tried2)
                elif n_ok2:
                    content_problem = None
            problem = (health.links_problem(st, len(links)) if links else "列表抓不到任何連結") or content_problem
            login_problem = _login_problem(st, results)
            ok = 0
            _drop_old(results, src)
            for link, art in results:
                if art is None:
                    stats["fetch_failed"] += 1
                    db.execute(
                        "INSERT OR IGNORE INTO articles(source_id, run_id, url, orig_title, fetched_at, news_date, status, error) "
                        "VALUES(?,?,?,?,?,?, 'failed', '無法擷取內文')",
                        (src["id"], run_id, link.url, link.title, db.now_iso(), today),
                    )
                    continue
                if art.skip_reason:
                    stats["skipped"] += 1
                    db.execute(
                        "INSERT OR IGNORE INTO articles(source_id, run_id, url, orig_title, fetched_at, news_date, status, error) "
                        "VALUES(?,?,?,?,?,?, 'skipped', ?)",
                        (src["id"], run_id, link.url, art.title or link.title, db.now_iso(), today, art.skip_reason),
                    )
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO articles(source_id, run_id, url, orig_title, published_at, fetched_at, news_date, "
                    "content, engagement) VALUES(?,?,?,?,?,?,?,?,?)",
                    (src["id"], run_id, link.url, art.title or link.title, art.published_at, db.now_iso(), today,
                     art.content, json.dumps(art.engagement, ensure_ascii=False)),
                )
                ok += 1
            stats["new_articles"] += ok
            if login_problem:
                status = f"注意：登入可能已過期（{login_problem}）。請在「新聞來源」重新登入這個網站"
                stats["warnings"].append(f"{src['name']}：登入可能已過期")
                _log(f"{src['name']}：{status}")
            elif problem:
                status = f"注意：網站可能改版（{problem}）。重新學習也沒有改善，請確認網址還開得了，或換一個列表頁網址"
                stats["warnings"].append(f"{src['name']}：{problem}")
                _log(f"{src['name']}：{status}")
            else:
                status = f"成功：列表 {len(links)} 則，新文章 {ok} 篇"
                n_ok, n_tried = _ok_counts(results)
                _save_field(src["id"], "health", health.record(st, len(links), n_ok, n_tried))
            db.execute(
                "UPDATE sources SET last_status=?, last_count=?, last_run_at=? WHERE id=?",
                (status, ok, db.now_iso(), src["id"]),
            )
            _log(f"{src['name']}：新文章 {ok} 篇")
        except Cancelled:
            raise
        except Exception as e:
            p = diagnose.from_exception(e, src["url"])
            db.execute(
                "UPDATE sources SET last_status=?, last_run_at=? WHERE id=?",
                (f"失敗：{p.title}。{p.hint}", db.now_iso(), src["id"]),
            )
            stats["warnings"].append(f"{src['name']}：{p.title}")
            _log(f"{src['name']} 失敗：{p.title}（{e}）")
    _progress("collect", len(sources), len(sources))


MAX_BROWSER_PAGES = 15  # 每個來源最多用瀏覽器引擎重試幾篇（每篇約 3–8 秒）
REMEMBERED_SKIP = "這個網址區段的文章總是付費或沒有內文，Newses 已經記住，直接略過"


def _good(art) -> bool:
    return art is not None and not art.skip_reason


def _with_list_info(results: list, forum: bool) -> list:
    """用列表或 RSS 上寫的資訊補足：發布時間比從文章頁猜的準；論壇留言數取比較大的（文章頁只看得到第一頁）。"""
    for l, a in results:
        if not _good(a):
            continue
        if l.published:
            a.published_at = l.published
        if forum and l.replies > a.engagement.get("留言", 0):
            a.engagement["留言"] = l.replies
    return results


def _new_links(links: list, forum: bool, max_n: int) -> list:
    """還沒蒐集過的連結（論壇去掉置頂公告、板務文章、很久沒人回覆的舊文），最多 max_n 則。"""
    if forum:
        links = [l for l in links if not _PINNED.match(l.title) and not strategy.is_stale(l)]
    known = {r["url"] for r in db.query(
        f"SELECT url FROM articles WHERE url IN ({','.join('?' * len(links))})",
        tuple(l.url for l in links),
    )} if links else set()
    return [l for l in links if l.url not in known][:max_n]


MAX_AGE_DAYS = 30  # 部落格、公告、論文更新很慢，第一次蒐集時列表上常有好幾個月前的文章
OLD = "超過 30 天的舊文章"


def _is_old(when: str | None) -> bool:
    try:
        t = datetime.fromisoformat((when or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if (t.month, t.day) == (1, 1) and "T" not in (when or ""):
        return False  # 只猜得到年份時會寫成 1 月 1 日，不準
    return datetime.now(t.tzinfo) - t > timedelta(days=MAX_AGE_DAYS)


def _recent(links: list, src: dict) -> list:
    """部落格、公告、論文：RSS 上標明是舊文章的不讀。"""
    if src.get("site_type") in (None, "news", "forum"):
        return links
    return [l for l in links if not _is_old(l.published)]


def _drop_old(results: list, src: dict) -> None:
    if src.get("site_type") in (None, "news", "forum"):
        return
    for _, a in results:
        if a is not None and not a.skip_reason and _is_old(a.published_at):
            a.skip_reason = OLD


PAYWALL = "付費文章"


def _login_problem(st: dict, results: list) -> str | None:
    """登入過的來源，付費文章大多還是讀不到 → 登入可能已過期（或帳號沒有訂閱）。"""
    if not st.get("login"):
        return None
    paid = sum(1 for _, a in results if a is not None and (a.skip_reason or "").startswith(PAYWALL))
    good = sum(1 for _, a in results if _good(a))
    if paid >= 2 and paid >= good:
        return f"{paid} 篇付費文章讀不到"
    return None


def _ok_counts(results: list) -> tuple[int, int]:
    """(讀到內文的篇數, 有試的篇數)；付費、記住要略過的不算在有試的篇數裡。"""
    tried = [a for _, a in results if a is None or not a.skip_reason or a.skip_reason in (extractor.MENU_ONLY, extractor.BLOCKED)]
    return sum(1 for a in tried if _good(a)), len(tried)


def _extract_source(src: dict, st: dict, links: list, forum: bool) -> list:
    """讀取一個來源的新文章內文，套用並更新這個來源的「內文讀法」記憶（collector/memory.py）。"""
    mem = memory.load(st)
    login = st.get("login")
    profile = browser.profile_dir(src["id"]) if login else None
    # 登入過的來源：付費文章用使用者自己的登入狀態讀，不再套用「總是付費、直接略過」的記憶
    skip = (lambda _u: False) if login else (lambda u: memory.should_skip(mem, u))
    skipped = [(l, extractor.skipped(l.url, l.title, REMEMBERED_SKIP)) for l in links if skip(l.url)]
    todo = [l for l in links if not skip(l.url)]
    if skipped:
        _log(f"{src['name']}：{len(skipped)} 篇在記住的付費或無內文區段，直接略過")

    def static(ls):
        # 論壇多半是小網站，一次少讀幾篇，不要造成負擔
        with ThreadPoolExecutor(max_workers=3 if forum else 6) as pool:
            return list(pool.map(lambda l: (l, extractor.extract(l.url, l.title, forum=forum)), ls))

    first = (login or memory.use_browser_first(mem)) and not forum and todo
    if first:
        _log(f"{src['name']}：" + ("用你的登入狀態讀取內文" if login else "這個網站的內文要用瀏覽器引擎讀（已記住）"))
        try:
            htmls = browser.render([l.url for l in todo[:MAX_BROWSER_PAGES]], profile=profile)
        except Exception as e:  # noqa: BLE001 — 瀏覽器引擎有問題時改用一般下載
            _log(f"瀏覽器引擎無法使用：{e}")
            htmls = {}
        by_browser = {l.url: extractor.extract_html(htmls[l.url], l.url, l.title, forum)
                      for l in todo if l.url in htmls}
        n_browser = sum(1 for a in by_browser.values() if _good(a))
        rest = [l for l in todo if not _good(by_browser.get(l.url))]
        again = {l.url: a for l, a in static(rest)}
        results = [(l, by_browser[l.url] if _good(by_browser.get(l.url)) else again.get(l.url) or by_browser.get(l.url))
                   for l in todo]
        n_static = sum(1 for a in again.values() if _good(a))
    else:
        results = static(todo)
        n_static = sum(1 for _, a in results if _good(a))
        results, n_browser = _browser_retry(src["name"], results, forum)

    if not forum and not login:
        new = memory.record(
            mem, static_ok=n_static, browser_ok=n_browser, used_browser_first=bool(first),
            empty_urls=[l.url for l, a in results if a is not None and a.skip_reason
                        and a.skip_reason != extractor.BLOCKED],
            ok_urls=[l.url for l, a in results if _good(a)],
        )
        if new["browser"] != mem["browser"]:
            _log(f"{src['name']}：記住了，之後內文" + ("直接用瀏覽器引擎讀" if new["browser"] else "改回一般下載"))
        if len(new["skip"]) > len(mem["skip"]):
            _log(f"{src['name']}：記住 {len(new['skip']) - len(mem['skip'])} 個總是付費或沒有內文的網址區段，之後直接略過")
        _save_field(src["id"], "article", new)
    return skipped + results


def _save_field(sid: int, key: str, value: dict) -> None:
    """只更新策略裡的一個欄位，不動列表抓法（讀最新的一份，避免蓋掉剛重新學習的結果）。"""
    row = db.query_one("SELECT strategy FROM sources WHERE id=?", (sid,))
    st = json.loads((row or {}).get("strategy") or "{}")
    st[key] = value
    db.execute("UPDATE sources SET strategy=? WHERE id=?", (json.dumps(st, ensure_ascii=False), sid))


def _browser_retry(name: str, results: list, forum: bool) -> tuple[list, int]:
    """一般下載拿不到內文的文章（動態網站），用瀏覽器引擎一次重試；付費文章不重試。回傳 (結果, 靠瀏覽器讀到的篇數)。"""
    retry = [l for l, a in results if extractor.needs_browser(a) and "ptt.cc" not in l.url][:MAX_BROWSER_PAGES]
    if not retry:
        return results, 0
    _check_cancel()
    _log(f"{name}：{len(retry)} 篇改用瀏覽器引擎讀取")
    try:
        htmls = browser.render([l.url for l in retry])
    except Exception as e:  # noqa: BLE001 — 瀏覽器引擎有問題時，維持原本的結果
        _log(f"瀏覽器引擎無法使用：{e}")
        return results, 0
    out, fixed = [], 0
    for link, art in results:
        html = htmls.get(link.url)
        if html and extractor.needs_browser(art):
            again = extractor.extract_html(html, link.url, link.title, forum)
            if again is not None and not again.skip_reason:
                fixed += 1
            art = again or art
        out.append((link, art))
    _log(f"{name}：瀏覽器引擎讀到 {fixed} 篇")
    return out, fixed


# ---------------- 分析 ----------------

def analyze_article(row: dict, settings: dict) -> str:
    """分析單篇並寫回資料庫，回傳新狀態。"""
    limit = int(settings["content_char_limit"])
    if row.get("site_type") != "forum" and extractor.looks_like_menu(row.get("content") or ""):
        # 舊資料裡只抓到選單的文章：不交給 AI，免得 AI 只看標題亂寫
        db.execute("UPDATE articles SET status='skipped', error=? WHERE id=?",
                   ("只抓到網站選單或確認頁，沒有內文", row["id"]))
        return "skipped"
    if row.get("site_type") == "forum":
        # 論壇貼文後面接著網友留言，多給一些字數
        eng = json.loads(row.get("engagement") or "{}")
        r = analyze.analyze_forum(row["source_name"], row["orig_title"], row["content"], limit + 1500, eng)
    else:
        r = analyze.analyze(row["source_name"], row["orig_title"], row["content"], limit, row.get("site_type"))
    status = "analyzed" if r["is_news"] else "skipped"
    db.execute(
        """UPDATE articles SET status=?, error='', title=?, one_line=?, outline=?, why_matters=?, category=?,
           keywords=?, signals=?, hot_llm=?, hot_reason=?, cred_llm=?, cred_reason=?, hotness=?, credibility=?,
           statements=? WHERE id=?""",
        (
            status, r["title"], r["one_line"], json.dumps(r["outline"], ensure_ascii=False), r["why_matters"],
            r["category"], json.dumps(r["keywords"], ensure_ascii=False),
            json.dumps(r["signals"], ensure_ascii=False), r["hotness"], r["hotness_reason"],
            r["credibility"], r["credibility_reason"], r["hotness"], r["credibility"],
            json.dumps(r.get("statements", []), ensure_ascii=False), row["id"],
        ),
    )
    return status


def _analyze(settings: dict, stats: dict) -> None:
    rows = db.query(
        """SELECT a.id, a.orig_title, a.content, a.engagement, s.name AS source_name, s.site_type FROM articles a
           JOIN sources s ON s.id = a.source_id WHERE a.status = 'new' ORDER BY a.id"""
    )
    if not rows:
        return
    if not llm.status()["running"]:
        from .llm import ollama_setup
        _log("Ollama 未啟動，嘗試自動啟動")
        if not ollama_setup.start_server():
            raise RuntimeError("無法啟動 Ollama，請到「設定」檢查模型")
    _progress("analyze", 0, len(rows), f"AI 分析（0/{len(rows)}）")
    fatal: list[Exception] = []

    def one(row):
        if fatal:
            raise fatal[0]
        return analyze_article(row, settings)

    def done(n, row, res):
        if isinstance(res, Exception):
            if not isinstance(res, llm.LLMError):
                raise res
            stats["analyze_failed"] += 1
            db.execute("UPDATE articles SET error=? WHERE id=?", (str(res), row["id"]))
            _log(f"分析失敗：{res}")
            if "無法連線" in str(res) or "尚未選擇模型" in str(res):
                fatal.append(res)
                raise res
        else:
            stats["analyzed" if res == "analyzed" else "skipped"] += 1
        _progress("analyze", n, len(rows), f"AI 分析（{n}/{len(rows)}）：{row['orig_title'][:30]}")

    _parallel(one, rows, done)
    _progress("analyze", len(rows), len(rows))


def score_day(news_date: str) -> None:
    """歸併同一件事的報導、整合成一則新聞，再計算某一天的最終分數：
    熱門程度 = 當天所有事件排出順序後，依名次比例給分（前 5% 5 分…最後 15% 1 分），
    但不超過單篇特徵分數加多家報導加分（軟性新聞在冷清的日子也不會變 5 分）。"""
    rows = db.query(
        """SELECT a.id, a.source_id, a.title, a.orig_title, a.one_line, a.outline, a.why_matters, a.category, a.keywords,
                  a.signals, a.statements, a.hot_llm, a.cred_llm, LENGTH(a.content) AS content_len, s.name AS source_name,
                  s.site_type
           FROM articles a JOIN sources s ON s.id = a.source_id
           WHERE a.news_date=? AND a.status='analyzed' ORDER BY a.id""",
        (news_date,),
    )
    # 論壇、部落格、公告、論文各自成篇，不和新聞歸併、不參加新聞排名；分數就是分析時算的分數
    for r in (r for r in rows if not kinds.is_news(r)):
        sig = json.loads(r["signals"] or "{}")
        sig.pop("rank", None)
        db.execute(
            "UPDATE articles SET cluster_id=?, cluster_size=1, hotness=?, credibility=?, signals=? WHERE id=?",
            (r["id"], r["hot_llm"], r["cred_llm"], json.dumps(sig, ensure_ascii=False), r["id"]),
        )
    rows = [r for r in rows if kinds.is_news(r)]
    if not rows:
        db.execute("DELETE FROM events WHERE news_date=?", (news_date,))
        return
    by_id = {r["id"]: r for r in rows}

    # 1. 哪些報導是同一件事：
    #    先讓模型一次看全部新聞提出候選分組，再加上標題相似的配對，最後逐對請模型確認。
    #    標題幾乎一樣的直接歸併；模型完全無法使用時只用標題相似度。
    _progress("report", 0, 3, "找出可能報導同一件事的新聞")
    groups = events.group_events(rows)
    sims = cluster.similar_pairs(rows)
    seen_sim = {(min(x, y), max(x, y)) for x, y in sims}
    sims += [p for p in cluster.keyword_pairs(rows) if p not in seen_sim]  # 標題不像、但有共同少見關鍵字的
    pairs = events.candidate_pairs(groups, sims)

    # 同一天每次重新歸併都會遇到同樣的配對：確認過、標題沒變的直接沿用上次的答案
    cache_all = db.get_state("pair_cache", {}) or {}
    cache = cache_all.get(news_date, {})

    def judge(todo: list[tuple[int, int]]) -> dict[tuple[int, int], bool | None]:
        keys = {p: events.pair_key(by_id[p[0]], by_id[p[1]]) for p in todo}
        ask = [p for p in todo if keys[p] not in cache]
        if len(ask) < len(todo):
            _log(f"{len(todo) - len(ask)} 組配對之前確認過，直接沿用")

        def pair_done(n, _pair, _res):
            state.update(phase="report", done=n, total=len(ask), message=f"確認是否為同一件事（{n}/{len(ask)}）")

        fresh = dict(zip(ask, _parallel(lambda p: events.same_event(by_id[p[0]], by_id[p[1]]), ask, pair_done)))
        out: dict[tuple[int, int], bool | None] = {}
        for p in todo:
            if p in fresh:
                a = fresh[p]
                if isinstance(a, Cancelled):
                    raise a
                if isinstance(a, bool):
                    cache[keys[p]] = a
                out[p] = a if isinstance(a, bool) else None
            else:
                out[p] = cache[keys[p]]
        return out

    verdict = judge(pairs)
    # 標題幾乎一字不差的（同一則通訊社稿、各家轉載）一定是同一件事，模型偶爾會判錯
    for x, y in cluster.similar_pairs(rows, cluster.SAME_TITLE):
        verdict[(min(x, y), max(x, y))] = True
    confirmed = [list(p) for p, same in verdict.items() if same]
    failed = sum(1 for same in verdict.values() if same is None)
    if groups is None and pairs and failed == len(pairs):
        _log("模型無法判斷，改用標題相似度歸併")
        clusters = cluster.cluster(rows)
    else:
        clusters = cluster.cluster(rows, confirmed, threshold=cluster.STRICT_THRESHOLD)
        # 三則以上串在一起的：組內每一對都確認過，多數判為相同的才留在同一組（避免主題相近的一路串成一團）
        comps: dict[int, list[int]] = {}
        for aid, (cid, _n) in clusters.items():
            comps.setdefault(cid, []).append(aid)
        big = [sorted(ids) for ids in comps.values() if len(ids) >= 3]
        inner = [(x, y) for ids in big for i, x in enumerate(ids[:10]) for y in ids[i + 1:10]
                 if (x, y) not in verdict][:120]
        if inner:
            verdict.update(judge(inner))
        if big:
            # 標題幾乎一樣、沒有問過模型的配對當成相同
            for x, y in cluster.similar_pairs(rows, cluster.STRICT_THRESHOLD):
                verdict.setdefault((min(x, y), max(x, y)), True)
            final = [ids for ids in comps.values() if len(ids) == 2]
            for ids in big:
                final += cluster.split_by_majority(ids, verdict)
            clusters = cluster.cluster(rows, final, threshold=2.0)
        n_yes = sum(1 for same in verdict.values() if same)
        _log(f"檢查 {len(verdict)} 組可能相同的報導，確認 {n_yes} 組是同一件事")
    cache_all = {d: v for d, v in cache_all.items() if d >= (date.fromisoformat(news_date) - timedelta(days=3)).isoformat()}
    cache_all[news_date] = cache
    db.set_state("pair_cache", cache_all)
    members: dict[int, list[int]] = {}
    for aid, (cid, _n) in clusters.items():
        members.setdefault(cid, []).append(aid)
    multi = {cid: ids for cid, ids in members.items() if len(ids) > 1}
    _log(f"{len(rows)} 則報導歸併為 {len(members)} 個事件，其中 {len(multi)} 個事件有多則報導")

    # 2. 多則報導的事件：整合成一則新聞（成員沒變就沿用上次的結果）
    old = {e["cluster_id"]: e for e in db.query("SELECT * FROM events WHERE news_date=?", (news_date,))}
    db.execute("DELETE FROM events WHERE news_date=?", (news_date,))
    merged: dict[int, dict] = {}
    todo = []
    for cid, ids in multi.items():
        prev = old.get(cid)
        if prev and prev["members"] == events.members_key(ids):
            merged[cid] = {**prev, "outline": json.loads(prev["outline"]), "keywords": json.loads(prev["keywords"]),
                           "viewpoints": json.loads(prev.get("viewpoints") or "[]")}
        else:
            todo.append(cid)

    def merge(cid):
        items = sorted((by_id[i] for i in multi[cid]), key=lambda r: (r["cred_llm"], r["content_len"] or 0),
                       reverse=True)
        texts = {x["id"]: x["content"] for x in db.query(
            f"SELECT id, content FROM articles WHERE id IN ({','.join('?' * len(items))})", tuple(r["id"] for r in items))}
        return events.merge_story([
            {**r, "outline": json.loads(r["outline"] or "[]"), "keywords": json.loads(r["keywords"] or "[]"),
             "statements": json.loads(r.get("statements") or "[]"), "content": texts.get(r["id"], "")}
            for r in items
        ])

    if todo:
        _progress("report", 1, 3, f"整合多家報導（0/{len(todo)}）")
    results = _parallel(merge, todo, lambda n, _c, _r: _progress("report", 1, 3, f"整合多家報導（{n}/{len(todo)}）"))
    for cid, ev in zip(todo, results):
        if isinstance(ev, Exception):
            if isinstance(ev, Cancelled):
                raise ev
            # 整合失敗（例如模型逾時）時，這個事件先用內容最完整的那一篇，不要讓整份日報失敗
            _log(f"整合多家報導失敗，改用其中一篇：{ev}")
            best = max((by_id[i] for i in multi[cid]), key=lambda r: r["content_len"] or 0)
            ev = {"title": best["title"], "one_line": best["one_line"],
                  "outline": json.loads(best["outline"] or "[]"), "why_matters": best["why_matters"] or "",
                  "differences": "", "category": best["category"],
                  "keywords": json.loads(best["keywords"] or "[]"), "viewpoints": []}
        merged[cid] = ev
    for cid, ids in multi.items():
        key = events.members_key(ids)
        ev = merged[cid]
        db.execute(
            """INSERT INTO events (news_date, cluster_id, members, title, one_line, outline, why_matters,
                                   differences, category, keywords, viewpoints) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                news_date, cid, key, ev["title"], ev["one_line"], json.dumps(ev["outline"], ensure_ascii=False),
                ev["why_matters"], ev["differences"], ev["category"], json.dumps(ev["keywords"], ensure_ascii=False),
                json.dumps(ev.get("viewpoints") or [], ensure_ascii=False),
            ),
        )

    # 3. 當天所有事件一起排名
    _progress("report", 2, 3, "排出今天新聞的重要性順序")
    stories = []
    for cid, ids in members.items():
        rep = by_id[max(ids, key=lambda i: by_id[i]["hot_llm"])]
        ev = merged.get(cid, rep)
        stories.append({
            "id": cid, "title": ev["title"], "one_line": ev["one_line"], "category": ev["category"],
            "n_sources": clusters[rep["id"]][1], "base": rep["hot_llm"],
        })
    order = rank.order_all(stories)
    total = len(order)
    ranks = {sid: {"pos": i + 1, "of": total, "score": rank.band_score(i, total)} for i, sid in enumerate(order)}

    for aid, (cid, n) in clusters.items():
        r = by_id[aid]
        sig = json.loads(r["signals"] or "{}")
        rk = ranks.get(cid)
        ceiling, cred = cluster.adjust(r["hot_llm"], r["cred_llm"], n)
        if rk and total >= 5:
            sig["rank"] = rk
            hot = min(rk["score"], ceiling)
        else:  # 當天新聞太少，排名沒有意義
            sig.pop("rank", None)
            hot = ceiling
        db.execute(
            "UPDATE articles SET cluster_id=?, cluster_size=?, hotness=?, credibility=?, signals=? WHERE id=?",
            (cid, n, hot, cred, json.dumps(sig, ensure_ascii=False), aid),
        )



def _history(news_date: str, days: int) -> list[dict]:
    """前幾天的事件（不含當天），每則多一個 date；日報的趨勢和後續發展用。"""
    from .stories import list_stories

    since = (date.fromisoformat(news_date) - timedelta(days=days)).isoformat()
    rows = db.query("SELECT DISTINCT news_date AS d FROM articles WHERE status='analyzed' AND news_date>=? AND news_date<? "
                    "ORDER BY d DESC", (since, news_date))
    return [{**s, "date": r["d"]} for r in rows for s in list_stories(r["d"])]


def make_digest(news_date: str) -> None:
    """寫每日日報（欄目見 processor/digest.py 和 daily.py）。失敗時保留上一次 AI 寫的部分。"""
    from .processor import daily, digest
    from .stories import list_stories

    def step(msg: str) -> None:
        if state["running"]:
            _check_cancel()
            _progress("report", 0, 1, msg)

    if not state["running"]:
        _cancel.clear()   # 上次蒐集按過取消的話，不要影響這次
    step("撰寫每日日報")
    stories = list_stories(news_date)
    if not llm.status()["running"]:  # 從「重新撰寫」按鈕來時，Ollama 可能還沒開
        from .llm import ollama_setup

        _log("Ollama 未啟動，嘗試自動啟動")
        ollama_setup.start_server()
    # 數字要對得上原文（不是 AI 寫的摘要），先把原文拿出來
    ids = [a["id"] for st in stories for a in st["articles"]]
    content: dict[int, str] = {}
    for part in llm.iter_chunks(ids, 500):
        content |= {r["id"]: r["content"] for r in db.query(
            f"SELECT id, content FROM articles WHERE id IN ({','.join('?' * len(part))})", tuple(part))}
    texts = {st["id"]: "\n".join(a["orig_title"] + "\n" + content.get(a["id"], "") for a in st["articles"])
             for st in stories}
    points = digest.build(stories, texts, _history(news_date, daily.HISTORY_DAYS), _parallel, step)
    step("加上新聞照片")
    images.attach(points["points"], {s["id"]: s["articles"] for s in stories}, news_date, _parallel)
    row = db.query_one("SELECT points FROM digests WHERE news_date=?", (news_date,))
    old = json.loads(row["points"]) if row else None
    if points["ai_failed"]:
        # AI 寫不出來時，要聞照樣更新；AI 寫的部分沿用上一次的（如果有）
        if isinstance(old, dict) and old.get("lead"):
            points.update(lead=old["lead"], numbers=old.get("numbers") or [], trends=old.get("trends") or [],
                          followups=old.get("followups") or [], lead_reused=True)
            if old.get("points"):
                points["points"] = old["points"]
                shown = {p["id"] for p in old["points"]}
                points["sections"] = [{**s, "items": it} for s in points["sections"]
                                      if (it := [x for x in s["items"] if x["id"] not in shown])]
        _log("AI 沒有寫出每日日報" + ("，沿用上一次的" if points.get("lead_reused") else ""))
    db.execute(
        "INSERT OR REPLACE INTO digests(news_date, points, updated_at) VALUES(?,?,?)",
        (news_date, json.dumps(points, ensure_ascii=False), db.now_iso()),
    )
