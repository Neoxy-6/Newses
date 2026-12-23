"""把同一事件的多篇報導彙整成一張「新聞字卡」。"""
from __future__ import annotations

import json

from . import db


def _load(v: str, default):
    try:
        return json.loads(v or "")
    except json.JSONDecodeError:
        return default


def list_stories(news_date: str) -> list[dict]:
    rows = db.query(
        """SELECT a.id, a.url, a.orig_title, a.title, a.one_line, a.outline, a.why_matters, a.category,
                  a.keywords, a.signals, a.hotness, a.hot_reason, a.credibility, a.cred_reason,
                  a.cluster_id, a.cluster_size, a.published_at, a.fetched_at, LENGTH(a.content) AS content_len,
                  a.engagement, a.statements, s.name AS source_name, s.site_type
           FROM articles a JOIN sources s ON s.id = a.source_id
           WHERE a.news_date = ? AND a.status = 'analyzed'""",
        (news_date,),
    )
    merged = {e["cluster_id"]: e for e in db.query("SELECT * FROM events WHERE news_date=?", (news_date,))}
    groups: dict[int, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["cluster_id"] or r["id"], []).append(r)

    stories = []
    for sid, items in groups.items():
        # 代表報導：內文最長的那篇
        items.sort(key=lambda r: r["content_len"] or 0, reverse=True)
        rep = items[0]
        sources: list[str] = []
        keywords: list[str] = []
        for r in items:
            if r["source_name"] not in sources:
                sources.append(r["source_name"])
            for k in _load(r["keywords"], []):
                if k not in keywords:
                    keywords.append(k)
        ev = merged.get(sid) if len(items) > 1 else None
        src = ev or rep
        stories.append({
            "id": sid,
            "rep_id": rep["id"],
            "merged": ev is not None,
            "site_type": rep["site_type"],
            "engagement": _load(rep["engagement"], {}),
            "title": src["title"] or rep["orig_title"],
            "one_line": src["one_line"],
            "outline": _load(src["outline"], []),
            "why_matters": src["why_matters"],
            "differences": ev["differences"] if ev else "",
            "viewpoints": _load(ev.get("viewpoints"), []) if ev else [],
            "statements": _load(rep["statements"], []),
            "category": src["category"] or "其他",
            "keywords": _load(ev["keywords"], [])[:8] if ev else keywords[:8],
            "signals": _load(rep["signals"], {}),
            "hotness": max(r["hotness"] for r in items),
            "hot_reason": rep["hot_reason"],
            "credibility": rep["credibility"],
            "cred_reason": rep["cred_reason"],
            "sources": sources,
            "n_articles": len(items),
            "n_sources": len(sources),
            "latest": max(r["published_at"] or r["fetched_at"] for r in items),
            "articles": [
                {
                    "id": r["id"], "source_name": r["source_name"], "orig_title": r["orig_title"],
                    "title": r["title"], "one_line": r["one_line"], "outline": _load(r["outline"], []),
                    "url": r["url"], "published_at": r["published_at"],
                    "fetched_at": r["fetched_at"], "credibility": r["credibility"], "cred_reason": r["cred_reason"],
                    "statements": _load(r["statements"], []),
                }
                for r in items
            ],
        })
    stories.sort(key=lambda s: (s["hotness"], s["n_articles"]), reverse=True)
    return stories


def article_content(article_id: int) -> dict | None:
    return db.query_one(
        """SELECT a.id, a.orig_title, a.url, a.content, a.published_at, s.name AS source_name
           FROM articles a JOIN sources s ON s.id = a.source_id WHERE a.id = ?""",
        (article_id,),
    )
