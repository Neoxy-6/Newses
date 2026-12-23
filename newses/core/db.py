"""SQLite 存取層（標準函式庫 sqlite3，WAL 模式，多執行緒安全）。"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from . import config

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    url          TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL DEFAULT 'pending',   -- rss | html | pending
    strategy     TEXT NOT NULL DEFAULT '{}',        -- JSON：爬取策略
    enabled      INTEGER NOT NULL DEFAULT 1,
    last_status  TEXT NOT NULL DEFAULT '',
    last_count   INTEGER NOT NULL DEFAULT 0,
    last_run_at  TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger      TEXT NOT NULL,                     -- manual | schedule
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL DEFAULT 'running',   -- running | done | failed | cancelled
    stats        TEXT NOT NULL DEFAULT '{}',
    log          TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS articles (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    run_id        INTEGER,
    url           TEXT NOT NULL UNIQUE,
    orig_title    TEXT NOT NULL DEFAULT '',
    published_at  TEXT,
    fetched_at    TEXT NOT NULL,
    news_date     TEXT NOT NULL,                     -- YYYY-MM-DD（歸屬哪一天的日報）
    content       TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'new',       -- new | analyzed | skipped | failed
    error         TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL DEFAULT '',          -- 模型改寫後的中文標題
    one_line      TEXT NOT NULL DEFAULT '',
    outline       TEXT NOT NULL DEFAULT '[]',
    why_matters   TEXT NOT NULL DEFAULT '',
    category      TEXT NOT NULL DEFAULT '',
    keywords      TEXT NOT NULL DEFAULT '[]',
    hot_llm       INTEGER NOT NULL DEFAULT 0,
    hot_reason    TEXT NOT NULL DEFAULT '',
    cred_llm      INTEGER NOT NULL DEFAULT 0,
    cred_reason   TEXT NOT NULL DEFAULT '',
    hotness       INTEGER NOT NULL DEFAULT 0,        -- 最終熱門程度（含跨來源加權）
    credibility   INTEGER NOT NULL DEFAULT 0,        -- 最終可信度（含多方印證）
    cluster_id    INTEGER,
    cluster_size  INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_articles_date ON articles(news_date);
CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(status);
CREATE INDEX IF NOT EXISTS idx_articles_date_status ON articles(news_date, status);

-- 同一件事有多篇報導時，模型整合後的內容
CREATE TABLE IF NOT EXISTS events (
    news_date    TEXT NOT NULL,
    cluster_id   INTEGER NOT NULL,
    members      TEXT NOT NULL,                     -- 文章 id 的 JSON 陣列（排序後），內容沒變就不重新整合
    title        TEXT NOT NULL,
    one_line     TEXT NOT NULL,
    outline      TEXT NOT NULL,
    why_matters  TEXT NOT NULL,
    differences  TEXT NOT NULL DEFAULT '',
    category     TEXT NOT NULL,
    keywords     TEXT NOT NULL,
    PRIMARY KEY (news_date, cluster_id)
);

-- 今日統整：模型根據當天重要新聞寫的 3–5 點重點
CREATE TABLE IF NOT EXISTS digests (
    news_date   TEXT PRIMARY KEY,
    points      TEXT NOT NULL,                      -- JSON 字串陣列
    updated_at  TEXT NOT NULL
);

-- 使用者回報的分析錯誤：存下當時的原文與 AI 輸出，當測驗集（之後也能當訓練資料）
CREATE TABLE IF NOT EXISTS feedback (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    news_date      TEXT,
    title          TEXT NOT NULL DEFAULT '',          -- 回報時 AI 寫的標題（列表顯示用）
    kinds          TEXT NOT NULL DEFAULT '[]',        -- JSON：錯在哪裡
    comment        TEXT NOT NULL DEFAULT '',          -- 使用者寫的正確說法
    expected_cred  INTEGER,                           -- 使用者認為的可信度
    model          TEXT NOT NULL DEFAULT '',
    prompt_version INTEGER NOT NULL DEFAULT 0,
    snapshot       TEXT NOT NULL DEFAULT '{}'         -- JSON：原文、AI 輸出、分數
);

-- 使用者對標籤的偏好：關注（排前面）或不感興趣（隱藏）
CREATE TABLE IF NOT EXISTS tag_prefs (
    kind        TEXT NOT NULL,                      -- category | keyword | source
    tag         TEXT NOT NULL,
    pref        TEXT NOT NULL,                      -- follow | mute
    created_at  TEXT NOT NULL,
    PRIMARY KEY (kind, tag)
);

CREATE TABLE IF NOT EXISTS reports (
    news_date   TEXT PRIMARY KEY,
    markdown    TEXT NOT NULL,
    run_id      INTEGER,
    created_at  TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    config.ensure_dirs()
    with tx() as c:
        c.execute("PRAGMA journal_mode = WAL")
        c.executescript(SCHEMA)
        # 欄位升級：特徵檢核結果（JSON），含今日排名
        cols = {r[1] for r in c.execute("PRAGMA table_info(articles)")}
        if "signals" not in cols:
            c.execute("ALTER TABLE articles ADD COLUMN signals TEXT NOT NULL DEFAULT '{}'")
        if "engagement" not in cols:  # 論壇貼文的推文／留言數
            c.execute("ALTER TABLE articles ADD COLUMN engagement TEXT NOT NULL DEFAULT '{}'")
        if "statements" not in cols:  # 文中的說法清單：誰說了什麼、是事實還是看法
            c.execute("ALTER TABLE articles ADD COLUMN statements TEXT NOT NULL DEFAULT '[]'")
        ev_cols = {r[1] for r in c.execute("PRAGMA table_info(events)")}
        if "viewpoints" not in ev_cols:  # 多家報導：各家媒體的報導角度
            c.execute("ALTER TABLE events ADD COLUMN viewpoints TEXT NOT NULL DEFAULT '[]'")
        src_cols = {r[1] for r in c.execute("PRAGMA table_info(sources)")}
        if "site_type" not in src_cols:  # 見 kinds.KINDS
            c.execute("ALTER TABLE sources ADD COLUMN site_type TEXT NOT NULL DEFAULT 'news'")


def query(sql: str, params: tuple | dict = ()) -> list[dict]:
    with tx() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def query_one(sql: str, params: tuple | dict = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple | dict = ()) -> int:
    """執行並回傳 lastrowid。"""
    with tx() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid or 0


# ---------- settings ----------

_settings_cache: dict | None = None


def get_settings() -> dict:
    """設定會被畫面每幾秒讀一次（蒐集狀態），存在記憶體裡，改設定時才重讀。"""
    global _settings_cache
    with _lock:
        if _settings_cache is None:
            s = dict(config.DEFAULT_SETTINGS)
            for row in query("SELECT key, value FROM settings"):
                try:
                    s[row["key"]] = json.loads(row["value"])
                except json.JSONDecodeError:
                    pass
            _settings_cache = s
        return json.loads(json.dumps(_settings_cache))  # 給一份副本，呼叫端改了不會影響快取


def update_settings(patch: dict[str, Any]) -> dict:
    global _settings_cache
    _settings_cache = None
    with tx() as c:
        for k, v in patch.items():
            if k not in config.DEFAULT_SETTINGS and not k.startswith("_"):
                continue
            c.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, json.dumps(v, ensure_ascii=False)),
            )
    _settings_cache = None
    return get_settings()


_MISSING = object()


def get_state(key: str, default: Any = None) -> Any:
    """內部狀態（不顯示在設定頁），key 以底線開頭。"""
    v = get_settings().get("_" + key, _MISSING)
    return default if v is _MISSING else v


def set_state(key: str, value: Any) -> None:
    update_settings({"_" + key: value})
