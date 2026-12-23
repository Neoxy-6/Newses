"""每日排程：App 在系統匣時準時執行；錯過時間則記錄下來，等使用者開啟 App 時詢問是否補跑。"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta

from . import db, pipeline

GRACE = timedelta(minutes=15)   # 超過預定時間 15 分鐘還沒跑（例如電腦睡眠）就視為錯過
TICK_SECONDS = 20

_listeners: list = []


def on_missed(fn) -> None:
    _listeners.append(fn)


def _slot(d: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m)


def last_slot(now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    hhmm = db.get_settings()["schedule_time"]
    s = _slot(now.date(), hhmm)
    return s if s <= now else s - timedelta(days=1)


def _ran_since(t: datetime) -> bool:
    row = db.query_one("SELECT 1 FROM runs WHERE started_at >= ? AND status != 'failed' LIMIT 1", (t.isoformat(),))
    return row is not None


def check(now: datetime | None = None, startup: bool = False) -> None:
    now = now or datetime.now()
    s = db.get_settings()
    if not s["schedule_enabled"] or not s["setup_done"]:
        return
    slot = last_slot(now)
    handled = db.get_state("last_slot_handled")
    if handled is None:
        # 第一次啟用排程：從下一個時段開始算，不回報錯過
        db.set_state("last_slot_handled", slot.isoformat())
        return
    if datetime.fromisoformat(handled) >= slot:
        return
    db.set_state("last_slot_handled", slot.isoformat())
    if _ran_since(slot):
        return
    if not startup and now - slot <= GRACE:
        if not pipeline.start("schedule"):
            pass  # 已有流程在跑，就不重複
        return
    db.set_state("missed", {"slot": slot.isoformat()})
    for fn in _listeners:
        try:
            fn(slot)
        except Exception:
            pass


def schedule_changed() -> None:
    """使用者改時間後，若新的時段已過，視為已處理，避免立刻被判定錯過。"""
    db.set_state("last_slot_handled", last_slot().isoformat())
    db.set_state("missed", None)


def get_missed() -> dict | None:
    return db.get_state("missed")


def dismiss_missed() -> None:
    db.set_state("missed", None)


def next_run() -> str | None:
    s = db.get_settings()
    if not s["schedule_enabled"]:
        return None
    return (last_slot() + timedelta(days=1)).isoformat()


def _loop(stop: threading.Event) -> None:
    check(startup=True)
    while not stop.wait(TICK_SECONDS):
        try:
            check()
        except Exception as e:  # pragma: no cover
            print("scheduler error:", e)


def start() -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=_loop, args=(stop,), daemon=True, name="scheduler").start()
    return stop
