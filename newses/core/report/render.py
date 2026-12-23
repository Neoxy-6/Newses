"""產生每日 Markdown 日報。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime

from jinja2 import Environment, FileSystemLoader

from .. import config, db, kinds

WEEKDAYS = "一二三四五六日"

_env = Environment(
    loader=FileSystemLoader(str(config.TEMPLATE_DIR)),
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)
_env.filters["cell"] = lambda s: str(s).replace("|", "｜").replace("\n", " ")


def build_stories(news_date: str) -> list[dict]:
    """同一件事的多篇報導合併成一則（多家報導時用模型整合後的內容）。"""
    from ..stories import list_stories

    out = []
    for s in list_stories(news_date):
        s["links"] = [{"source": a["source_name"], "url": a["url"]} for a in s["articles"]]
        out.append(s)
    return out


def _digest(news_date: str) -> dict | list:
    row = db.query_one("SELECT points FROM digests WHERE news_date=?", (news_date,))
    return json.loads(row["points"]) if row else []


def render(news_date: str, run_id: int | None = None) -> str:
    settings = db.get_settings()
    everything = build_stories(news_date)
    stories = [s for s in everything if kinds.is_news(s)]
    others = [(k, items) for k in kinds.OTHERS if (items := [s for s in everything if s["site_type"] == k.key][:8])]
    threshold = int(settings.get("report_hot_threshold", 4))
    highlights = [s for s in stories if s["hotness"] >= threshold][:8]
    hl_ids = {s["id"] for s in highlights}

    by_cat: dict[str, list[dict]] = {}
    for s in stories:
        if s["id"] not in hl_ids:
            by_cat.setdefault(s["category"], []).append(s)
    by_category = [(c, by_cat[c]) for c in config.CATEGORIES if c in by_cat]


    d = date.fromisoformat(news_date)
    md = _env.get_template("daily.md.j2").render(
        date_label=f"{d.year}/{d.month:02d}/{d.day:02d}（{WEEKDAYS[d.weekday()]}）",
        others=others,
        generated=datetime.now().strftime("%Y/%m/%d %H:%M"),
        total=sum(s["n_articles"] for s in stories),
        n_sources=len({src for s in stories for src in s["sources"]}),
        others_text=kinds.others_text(everything),
        stories=stories,
        highlights=highlights,
        by_category=by_category,
        stats=[(c, n) for c, n in Counter(s["category"] for s in stories).most_common()],
        digest=_digest(news_date),
    )
    db.execute(
        "INSERT INTO reports(news_date, markdown, run_id, created_at) VALUES(?,?,?,?) "
        "ON CONFLICT(news_date) DO UPDATE SET markdown=excluded.markdown, run_id=excluded.run_id, created_at=excluded.created_at",
        (news_date, md, run_id, db.now_iso()),
    )
    config.ensure_dirs()
    (config.REPORT_DIR / f"{news_date}.md").write_text(md, encoding="utf-8")
    return md
