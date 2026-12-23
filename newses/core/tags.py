"""標籤偏好：使用者可以關注（排前面）或設為不感興趣（隱藏）某個分類、關鍵字或媒體。"""
from __future__ import annotations

import threading
from collections import Counter
from datetime import date, timedelta

from . import db

KINDS = {"category": "分類", "keyword": "關鍵字", "source": "媒體"}
FOLLOW, MUTE = "follow", "mute"

_lock = threading.Lock()
_cache: dict[tuple[str, str], str] | None = None


def prefs() -> dict[tuple[str, str], str]:
    """{(kind, tag): follow|mute}，存在記憶體裡（每張字卡都會查）。"""
    global _cache
    with _lock:
        if _cache is None:
            _cache = {(r["kind"], r["tag"]): r["pref"]
                      for r in db.query("SELECT kind, tag, pref FROM tag_prefs")}
        return dict(_cache)


def pref_of(kind: str, tag: str) -> str | None:
    return prefs().get((kind, tag))


def set_pref(kind: str, tag: str, pref: str | None) -> None:
    """pref=None：取消（回到一般）。"""
    global _cache
    tag = (tag or "").strip()
    if kind not in KINDS or not tag:
        raise ValueError("標籤不正確")
    if pref is None:
        db.execute("DELETE FROM tag_prefs WHERE kind=? AND tag=?", (kind, tag))
    elif pref in (FOLLOW, MUTE):
        db.execute(
            "INSERT INTO tag_prefs(kind, tag, pref, created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(kind, tag) DO UPDATE SET pref=excluded.pref, created_at=excluded.created_at",
            (kind, tag, pref, db.now_iso()),
        )
    else:
        raise ValueError(pref)
    with _lock:
        _cache = None


def list_prefs() -> list[dict]:
    """管理頁用：新設的在前面。"""
    return db.query("SELECT kind, tag, pref, created_at FROM tag_prefs ORDER BY created_at DESC")


def story_tags(s: dict) -> list[tuple[str, str]]:
    out = [("category", s.get("category") or "其他")]
    out += [("source", x) for x in s.get("sources", [])]
    out += [("keyword", k) for k in s.get("keywords", [])]
    return out


def _hits(kind: str, tag: str, s: dict) -> bool:
    if kind == "category":
        return s.get("category") == tag
    if kind == "source":
        return tag in s.get("sources", [])
    # 關鍵字：AI 標的關鍵字，或標題裡出現（使用者自己輸入的詞，AI 不一定剛好標成同一個字）
    return tag in s.get("keywords", []) or tag in (s.get("title") or "")


def judge(s: dict, p: dict | None = None) -> tuple[str | None, list[str]]:
    """這則新聞是關注、不感興趣，還是一般；以及是哪些標籤造成的。
    同時符合時「關注」優先：關注的通常比較具體（例如關注台積電、但對財經不感興趣）。"""
    p = prefs() if p is None else p
    follow, mute = [], []
    for (kind, tag), pref in p.items():
        if _hits(kind, tag, s):
            (follow if pref == FOLLOW else mute).append(tag)
    if follow:
        return FOLLOW, follow
    if mute:
        return MUTE, mute
    return None, []


def apply(stories: list[dict]) -> list[dict]:
    """在每則新聞加上 pref（follow|mute|None）和 pref_tags。"""
    p = prefs()
    for s in stories:
        s["pref"], s["pref_tags"] = judge(s, p)
    return stories


def recent_counts(days: int = 14) -> dict:
    """最近幾天每個標籤出現在幾個事件：管理頁的建議和數字。"""
    from .stories import list_stories

    since = (date.today() - timedelta(days=days)).isoformat()
    dates = [r["d"] for r in db.query(
        "SELECT DISTINCT news_date AS d FROM articles WHERE status='analyzed' AND news_date >= ?", (since,))]
    counts: Counter = Counter()
    all_stories = []
    for d in dates:
        for s in list_stories(d):
            all_stories.append(s)
            for t in set(story_tags(s)):
                counts[t] += 1
    # 已設定偏好的標籤：用和實際篩選一樣的規則算（關鍵字也比對標題）
    matched = {}
    for key in prefs():
        matched[key] = sum(1 for s in all_stories if _hits(*key, s))
    return {"counts": counts, "matched": matched, "days": days}
