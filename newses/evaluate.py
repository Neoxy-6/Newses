"""拿「回報的錯誤」重新測試：用目前的提示詞（或指定的模型）重跑，產生對照報告。

    .venv\\Scripts\\python -m newses.evaluate                 用目前選的模型
    .venv\\Scripts\\python -m newses.evaluate --model qwen3:14b

不會改動資料庫裡的新聞；報告存在 data\\eval\\ 資料夾。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

from .core import config, db
from .core.llm import client as llm
from .core.processor import analyze, events


def _rerun(art: dict, limit: int) -> dict:
    if art.get("site_type") == "forum":
        return analyze.analyze_forum(art["source_name"], art["orig_title"], art["content"], limit + 1500,
                                     art.get("engagement") or {})
    return analyze.analyze(art["source_name"], art["orig_title"], art["content"], limit, art.get("site_type"))


def _story_now(arts: list[dict], limit: int) -> dict:
    results = [_rerun(a, limit) for a in arts]
    if len(results) == 1:
        return results[0]
    items = [{**r, "source_name": a["source_name"]} for a, r in zip(arts, results)]
    merged = events.merge_story(items)
    return {**items[0], **merged}


def _block(title: str, d: dict) -> list[str]:
    sig = d.get("signals") or {}
    out = [f"**{title}**", "", f"- 標題：{d.get('title', '')}", f"- 一句話：{d.get('one_line', '')}"]
    out.append("- 大綱：")
    out += [f"  - {p}" for p in d.get("outline") or []]
    if d.get("statements"):
        out.append("- 誰說了什麼：")
        out += [f"  - [{x['kind']}] {x['speaker']}：{x['content']}" for x in d["statements"]]
    if d.get("viewpoints"):
        out.append("- 各家報導角度：")
        out += [f"  - {v['source']}：{v['angle']}（引用：{'、'.join(v.get('voices') or [])}）" for v in d["viewpoints"]]
    out.append(f"- 為什麼重要／網友怎麼看：{d.get('why_matters', '')}")
    if "multiple_sides" in sig:
        out.append("- 多方說法：" + ("有" if sig["multiple_sides"] else "只有單方"))
    return out + [""]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", help="用哪個模型測試（預設：設定裡選的模型）")
    ap.add_argument("--out", help="報告存到哪裡（預設：data/eval/日期時間.md）")
    args = ap.parse_args(argv)

    db.init_db()
    if args.model:
        llm.current_model = lambda: args.model
    model = llm.current_model()
    rows = db.query("SELECT * FROM feedback ORDER BY id")
    if not rows:
        print("還沒有回報過錯誤。在新聞詳細頁按「回報錯誤」之後再來測試。")
        return 1
    limit = int(db.get_settings()["content_char_limit"])
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out_path = args.out or str(config.DATA_DIR / "eval" / f"{stamp}.md")

    lines = [f"# Newses 回報錯誤重新測試　{stamp}", "",
             f"模型：{model}　提示詞版本：{analyze.PROMPT_VERSION}　共 {len(rows)} 則", ""]
    for n, fb in enumerate(rows, 1):
        snap = json.loads(fb["snapshot"])
        story, arts = snap["story"], snap["articles"]
        t = time.time()
        try:
            now = _story_now(arts, limit)
        except llm.LLMError as e:
            print(f"[{n}/{len(rows)}] 失敗：{e}")
            return 2
        print(f"[{n}/{len(rows)}] {story.get('title', '')[:30]}　{time.time() - t:.0f} 秒", file=sys.stderr)
        kinds = "、".join(json.loads(fb["kinds"] or "[]"))
        lines += [f"## {n}. {story.get('title', '')}", "",
                  f"回報於 {fb['created_at'][:10]}（當時模型 {fb['model']}，提示詞版本 {fb['prompt_version']}）", "",
                  f"> **錯在哪裡：** {kinds or '（未勾選）'}" ,
                  ">", f"> **你的修正：** {fb['comment'] or '（沒有寫）'}", ""]
        lines += _block("當時 AI 寫的", story)
        lines += _block("現在 AI 寫的", now)
        lines += ["---", ""]

    config.DATA_DIR.joinpath("eval").mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"報告：{out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
