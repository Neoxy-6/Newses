"""介面會用到的操作：新聞來源、日報、設定、模型。全部是一般函式，由畫面直接呼叫。

會連網或呼叫 AI 的函式（preview_source、relearn_source、test_model…）比較慢，
畫面要在背景執行緒呼叫，避免視窗卡住。
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field

from . import config, db, kinds, scheduler
from .collector import browser, extractor, strategy
from .llm import client as llm
from .llm import hardware, ollama_setup
from .report import render


class ServiceError(Exception):
    """要顯示給使用者看的錯誤訊息。"""


# ---------------- 新聞來源 ----------------

@dataclass
class CheckResult:
    """網址檢查結果。"""
    ok: bool
    url: str
    site_type: str                 # 見 kinds.KINDS
    strategy: dict
    site_name: str
    message: str = ""
    note: str = ""                 # 成功但要提醒的事
    problem: dict | None = None    # 失敗原因：code、title、detail、hint
    samples: list[dict] = field(default_factory=list)


def normalize_url(url: str) -> str:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _result(res: strategy.LearnResult, url: str) -> CheckResult:
    p = res.problem
    return CheckResult(
        ok=res.ok, url=url, site_type=res.site_type or strategy.guess_site_type(url), strategy=res.strategy,
        site_name=res.site_name, message=res.message, note=res.note,
        problem={"code": p.code, "title": p.title, "detail": p.detail, "hint": p.hint, "choices": p.choices}
        if p else None,
        samples=[{"url": l.url, "title": l.title} for l in res.samples],
    )


def list_sources() -> list[dict]:
    rows = db.query("SELECT * FROM sources ORDER BY id")
    for r in rows:
        r["strategy"] = json.loads(r["strategy"] or "{}")
        r["enabled"] = bool(r["enabled"])
    return rows


def preview_source(url: str) -> CheckResult:
    """連到網站、請 AI 分析結構（還不儲存）。慢，請在背景呼叫。"""
    url = normalize_url(url)
    return _result(strategy.learn(url), url)


def add_source(url: str, name: str, strat: dict, site_type: str = "news") -> int:
    url = normalize_url(url)
    if db.query_one("SELECT id FROM sources WHERE url=?", (url,)):
        raise ServiceError("這個網址已經加入過了")
    return db.execute(
        "INSERT INTO sources(name, url, kind, strategy, site_type, created_at) VALUES(?,?,?,?,?,?)",
        (name.strip() or url, url, strat.get("type", "pending"), json.dumps(strat, ensure_ascii=False),
         kinds.get(site_type).key, db.now_iso()),
    )


def update_source(sid: int, *, name: str | None = None, enabled: bool | None = None,
                  site_type: str | None = None) -> None:
    if name is not None:
        db.execute("UPDATE sources SET name=? WHERE id=?", (name.strip(), sid))
    if enabled is not None:
        db.execute("UPDATE sources SET enabled=? WHERE id=?", (int(enabled), sid))
    if site_type in kinds.KINDS:
        db.execute("UPDATE sources SET site_type=? WHERE id=?", (site_type, sid))


def delete_source(sid: int) -> None:
    db.execute("DELETE FROM sources WHERE id=?", (sid,))
    browser.clear_profile(sid)  # 一併刪掉這個來源的登入資料


@dataclass
class LoginResult:
    saved: bool          # 視窗裡有沒有存到任何登入狀態
    checked: bool        # 有沒有拿付費文章試讀
    readable: bool       # 試讀成功
    message: str


def login_source(sid: int) -> LoginResult:
    """開登入視窗讓使用者自己登入，關掉後拿這個來源讀不到的付費文章試讀一篇。會等到視窗關閉，請在背景呼叫。"""
    src = db.query_one("SELECT * FROM sources WHERE id=?", (sid,))
    if not src:
        raise ServiceError("找不到這個新聞來源")
    from . import pipeline

    if pipeline.state["running"]:
        raise ServiceError("正在蒐集新聞，請等蒐集完成後再登入")
    saved = browser.login(src["url"], sid, src["name"])
    st = json.loads(src["strategy"] or "{}")
    if not saved and not st.get("login"):
        browser.clear_profile(sid)
        return LoginResult(False, False, False, "沒有登入，登入視窗已關閉")
    st["login"] = {"source": sid, "at": db.now_iso()}
    _save_strategy(sid, st)

    paid = db.query_one(
        "SELECT url, orig_title FROM articles WHERE source_id=? AND status='skipped' AND error LIKE '%付費%' "
        "ORDER BY id DESC LIMIT 1", (sid,))
    if not paid:
        return LoginResult(True, False, False, "已保存登入狀態，下次蒐集會用你的帳號讀取")
    html = browser.render_one(paid["url"], profile=browser.profile_dir(sid))
    art = extractor.extract_html(html, paid["url"], paid["orig_title"]) if html else None
    if art is not None and not art.skip_reason:
        db.execute("DELETE FROM articles WHERE url=? AND status='skipped'", (paid["url"],))  # 下次蒐集會重新抓
        return LoginResult(True, True, True, f"登入成功，付費文章「{paid['orig_title'][:20]}」讀得到了")
    return LoginResult(True, True, False,
                       "已保存登入狀態，但試讀付費文章還是讀不到：可能沒有登入成功，或這個帳號沒有訂閱這類文章")


def logout_source(sid: int) -> None:
    """登出並刪除這個來源的登入資料。"""
    row = db.query_one("SELECT strategy FROM sources WHERE id=?", (sid,))
    if row:
        st = json.loads(row["strategy"] or "{}")
        st.pop("login", None)
        _save_strategy(sid, st)
    browser.clear_profile(sid)


def _save_strategy(sid: int, st: dict) -> None:
    db.execute("UPDATE sources SET strategy=? WHERE id=?", (json.dumps(st, ensure_ascii=False), sid))


def relearn_source(sid: int) -> CheckResult:
    """重新分析網站結構。慢，請在背景呼叫。"""
    src = db.query_one("SELECT * FROM sources WHERE id=?", (sid,))
    if not src:
        raise ServiceError("找不到這個新聞來源")
    res = strategy.learn(src["url"])
    if res.ok:
        old = json.loads(src["strategy"] or "{}")
        from . import pipeline

        for k in pipeline.KEEP_ON_RELEARN:  # 保留內文讀法記憶、平常的抓取狀況、登入
            if old.get(k):
                res.strategy[k] = old[k]
        db.execute(
            "UPDATE sources SET kind=?, strategy=?, last_status=? WHERE id=?",
            (res.strategy["type"], json.dumps(res.strategy, ensure_ascii=False), "已重新學習爬取方式", sid),
        )
    return _result(res, src["url"])


# ---------------- 新聞與日報 ----------------

def news_dates() -> list[dict]:
    """有新聞的日期（新到舊）：date、n。"""
    return db.query(
        """SELECT news_date AS date, COUNT(*) AS n FROM articles
           WHERE status='analyzed' GROUP BY news_date ORDER BY news_date DESC LIMIT 90"""
    )


def stories(d: str) -> list[dict]:
    """每則多了 pref（follow|mute|None）和 pref_tags：使用者對標籤的偏好。"""
    from . import stories as st
    from . import tags

    return tags.apply(st.list_stories(d))


# ---------------- 標籤偏好 ----------------

def set_tag_pref(kind: str, tag: str, pref: str | None) -> None:
    from . import tags

    tags.set_pref(kind, tag, pref)


def tag_prefs() -> list[dict]:
    from . import tags

    return tags.list_prefs()


def tag_stats(days: int = 14) -> dict:
    from . import tags

    return tags.recent_counts(days)


def article_content(aid: int) -> dict | None:
    from . import stories as st

    return st.article_content(aid)


def digest(d: str) -> dict | list | None:
    """今日統整；還沒寫過回傳 None（和「寫了但當天沒有新聞」的空清單分開）。"""
    row = db.query_one("SELECT points FROM digests WHERE news_date=?", (d,))
    return json.loads(row["points"]) if row else None


def make_digest(d: str) -> dict | list | None:
    """請 AI 寫（或重寫）這一天的今日統整，並更新日報 Markdown。"""
    from . import pipeline
    from .report import render

    pipeline.make_digest(d)
    rep = db.query_one("SELECT run_id FROM reports WHERE news_date=?", (d,))
    if rep:
        render.render(d, rep["run_id"])
    return digest(d)


def report_markdown(d: str) -> str:
    row = db.query_one("SELECT markdown FROM reports WHERE news_date=?", (d,))
    return row["markdown"] if row else ""


def regenerate_report(d: str) -> str:
    return render.render(d)


# ---------------- 設定 ----------------

def settings() -> dict:
    return {k: v for k, v in db.get_settings().items() if not k.startswith("_")}


def save_settings(patch: dict) -> dict:
    from .. import autostart

    before = db.get_settings()
    if "schedule_time" in patch:
        try:
            h, m = (int(x) for x in str(patch["schedule_time"]).split(":"))
            assert 0 <= h < 24 and 0 <= m < 60
            patch["schedule_time"] = f"{h:02d}:{m:02d}"
        except Exception:
            raise ServiceError("時間格式應為 HH:MM")
    after = db.update_settings(patch)
    if (before["schedule_time"], before["schedule_enabled"]) != (after["schedule_time"], after["schedule_enabled"]):
        scheduler.schedule_changed()
    if "autostart" in patch and before["autostart"] != after["autostart"]:
        autostart.set_enabled(bool(after["autostart"]))
    return settings()


# ---------------- 模型（Ollama：Qwen、Gemma…） ----------------

model_task: dict = {"running": False, "kind": None, "status": "", "total": 0, "completed": 0, "error": None}


def _run_model_task(kind: str, fn) -> None:
    if model_task["running"]:
        raise ServiceError("已有下載工作進行中")
    model_task.update(running=True, kind=kind, status="準備中", total=0, completed=0, error=None)

    def progress(d: dict) -> None:
        model_task.update(
            status=d.get("status", model_task["status"]),
            total=d.get("total", model_task["total"]) or model_task["total"],
            completed=d.get("completed", model_task["completed"]) or model_task["completed"],
        )

    def target():
        try:
            fn(progress)
            model_task["status"] = "完成"
        except Exception as e:
            model_task["error"] = str(e)
        finally:
            model_task["running"] = False

    threading.Thread(target=target, daemon=True).start()


def model_status() -> dict:
    """Ollama 狀態、硬體與建議模型。會連線 Ollama，請在背景呼叫。"""
    hw = hardware.detect()
    ol = llm.status()
    return {
        "ollama_installed": ollama_setup.find_exe() is not None,
        "engine": ollama_setup.engine_kind(),
        "ollama": ol,
        "hardware": hw,
        "speed": ollama_setup.speed_status(hw["vram_gb"]) if ol["running"] else None,
        "model": db.get_settings()["model"],
        "task": dict(model_task),
    }


def set_speed(on: bool) -> None:
    """開關「加速分析」：設定 Ollama 同時處理幾則，並重新啟動 Ollama。"""
    from . import pipeline

    if pipeline.is_running():
        raise ServiceError("正在蒐集新聞，等蒐集完成再切換。")
    if model_task["running"]:
        raise ServiceError("正在下載模型，等下載完成再切換。")
    n = ollama_setup.recommended_parallel(hardware.detect()["vram_gb"]) if on else 1
    try:
        ok = ollama_setup.set_speed(n)
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"設定失敗：{e}") from e
    if not ok:
        raise ServiceError("已更改設定，但 Ollama 沒有重新啟動成功。請從開始選單開啟 Ollama。")


def start_ollama() -> bool:
    return ollama_setup.start_server()


def install_ollama() -> None:
    """下載內建 AI 引擎（免安裝版 Ollama）。"""
    _run_model_task("install", ollama_setup.install_runtime)


def pull_model(model: str) -> None:
    def fn(progress):
        llm.pull(model, progress)
        db.update_settings({"model": model})

    _run_model_task("pull", fn)


def test_model() -> tuple[bool, str]:
    try:
        d = llm.chat_json(
            "你是助理，請用繁體中文回答。",
            "用一句話介紹你自己。",
            {"type": "object", "properties": {"reply": {"type": "string"}}, "required": ["reply"]},
        )
        return True, d.get("reply", "")
    except llm.LLMError as e:
        return False, str(e)


# ---------------- 回報錯誤 ----------------

FEEDBACK_KINDS = ["人物身分或立場寫錯", "俚語或用詞被改寫", "把評論寫成事實", "內容和原文不符", "漏掉重點",
                  "只寫了單方說法", "分類不對", "其他"]


def save_feedback(story: dict, kinds: list[str], comment: str, expected_cred: int | None = None) -> int:
    """存下這則新聞當時的原文與 AI 輸出，之後改提示詞或換模型時拿來重測。"""

    if not kinds and not comment.strip():
        raise ServiceError("請勾選錯在哪裡，或寫下正確的說法。")
    ids = [a["id"] for a in story["articles"]]
    marks = ",".join("?" * len(ids))
    rows = db.query(
        f"""SELECT a.id, a.url, a.orig_title, a.content, a.news_date, a.title, a.one_line, a.outline, a.why_matters,
                   a.category, a.keywords, a.signals, a.statements, a.engagement, a.hot_llm, a.cred_llm, a.hotness, a.credibility,
                   a.hot_reason, a.cred_reason, s.name AS source_name, s.site_type
            FROM articles a JOIN sources s ON s.id = a.source_id WHERE a.id IN ({marks})""",
        tuple(ids),
    )
    for r in rows:
        for k in ("outline", "keywords", "signals", "statements", "engagement"):
            r[k] = json.loads(r[k] or "null")
    keys = ("id", "title", "one_line", "outline", "statements", "viewpoints", "why_matters", "differences",
            "category", "keywords",
            "hotness", "hot_reason", "credibility", "cred_reason", "signals", "merged", "sources", "site_type")
    snapshot = {"story": {k: story.get(k) for k in keys}, "articles": rows}
    return db.execute(
        """INSERT INTO feedback (created_at, news_date, title, kinds, comment, expected_cred, model, prompt_version, snapshot)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (db.now_iso(), rows[0]["news_date"] if rows else None, story.get("title", ""),
         json.dumps(kinds, ensure_ascii=False), comment.strip(), expected_cred,
         db.get_settings()["model"], (story.get("signals") or {}).get("pv", 1), json.dumps(snapshot, ensure_ascii=False)),
    )


def feedback_list() -> list[dict]:
    rows = db.query("SELECT id, created_at, news_date, title, kinds, comment, expected_cred, model, prompt_version "
                    "FROM feedback ORDER BY id DESC")
    for r in rows:
        r["kinds"] = json.loads(r["kinds"] or "[]")
    return rows


def feedback_count() -> int:
    return (db.query_one("SELECT COUNT(*) AS n FROM feedback") or {"n": 0})["n"]


def delete_feedback(fid: int) -> None:
    db.execute("DELETE FROM feedback WHERE id=?", (fid,))


def export_feedback(path: str) -> int:
    """匯出成 JSON Lines（一行一則），可以當測驗集或訓練資料。"""
    rows = db.query("SELECT * FROM feedback ORDER BY id")
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            for k in ("kinds", "snapshot"):
                r[k] = json.loads(r[k] or "null")
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)


CATEGORIES = config.CATEGORIES
