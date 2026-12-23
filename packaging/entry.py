"""安裝版的進入點。--browser 是給動態網站、登入視窗用的背景程序。"""
import os
import sys
import warnings

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

if len(sys.argv) > 1 and sys.argv[1] == "--browser":
    del sys.argv[1]
    from newses.core.collector import browser

    browser.main()
elif sys.argv[1:] == ["--selftest"]:
    # 打包後的檢查：容易漏包的零件都真的用一次（build.py 會執行，資料夾用暫存的）
    from newses.core import db
    from newses.core.collector import extractor
    from newses.core.llm.client import to_traditional
    from newses.core.report import render

    db.init_db()
    words = "行政院今天通過新的法案，要求各部會在年底以前提出完整的執行計畫，並且定期公布進度讓民眾查詢。"
    page = f"<html><head><title>測試新聞</title></head><body><article><h1>測試新聞</h1>{f'<p>{words}</p>' * 8}</article></body></html>"
    art = extractor.extract_html(page, "https://example.com/news/1")
    assert art and words[:10] in art.content, "抽內文"
    assert to_traditional("这个国家发展计划") == "這個國家發展計劃", "簡轉繁"
    assert "每日新聞整理" in render.render("2026-01-01"), "日報模板"
    import ssl

    import certifi
    import httpx
    import psutil  # noqa: F401
    from PySide6.QtWebEngineWidgets import QWebEngineView  # noqa: F401

    ssl.create_default_context(cafile=certifi.where())
    httpx.Client().close()
    print("SELFTEST OK", flush=True)
else:
    if sys.stdout is None or sys.stderr is None:
        from newses.core import config

        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        log = open(config.DATA_DIR / "newses.log", "a", encoding="utf-8", buffering=1)
        sys.stdout, sys.stderr = sys.stdout or log, sys.stderr or log
    from newses.ui.app import main

    main()
