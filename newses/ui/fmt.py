"""顯示用的文字格式。"""
from __future__ import annotations

from datetime import date, datetime


def fmt_time(iso: str | None) -> str:
    """ISO 時間 → 「12/16 08:00」（本地時間）。"""
    if not iso:
        return ""
    if len(iso) <= 10:  # 只有日期
        try:
            d = date.fromisoformat(iso)
            return f"{d.month}/{d.day}"
        except ValueError:
            return iso
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if d.tzinfo:
            d = d.astimezone()
        return f"{d.month}/{d.day} {d:%H:%M}"
    except ValueError:
        return iso[:16]


def date_label(d: str) -> str:
    """2026-12-16 → 12 月 16 日（三）"""
    y, m, day = (int(x) for x in d.split("-"))
    w = "一二三四五六日"[date(y, m, day).weekday()]
    return f"{m} 月 {day} 日（{w}）"


def today() -> str:
    return date.today().isoformat()


def engagement_text(e: dict | None) -> str:
    """「推 134・噓 71・→ 115」；沒有推噓的論壇寫「115 則留言」"""
    if not e or not e.get("留言"):
        return ""
    if "推" not in e:
        return f"{e['留言']:,} 則留言"
    return f"推 {e.get('推', 0)}・噓 {e.get('噓', 0)}・→ {e.get('→', 0)}"


def strategy_text(s: dict) -> str:
    from ..core.collector import memory

    if s.get("type") == "rss":
        text = "使用 RSS"
    elif s.get("type") == "html":
        text = "由 AI 判斷網頁結構"
    else:
        return "尚未分析"
    extra = memory.describe(s)
    return text + ("；" + "；".join(extra) if extra else "")
