"""動態網站：用內建的瀏覽器引擎（Qt WebEngine，PySide6 內附）執行網頁上的程式，再取出完整的 HTML。

有些網站一開始只送出空白的網頁，新聞列表或內文是之後才用 JavaScript 載入，一般下載讀不到。
這裡另外開一個背景程序跑瀏覽器引擎：
- 不顯示任何視窗（offscreen），不打擾使用者
- 用無痕模式，不留 cookie、不登入任何帳號
- 不載入圖片，加快速度
付費文章、需要登入的內容，瀏覽器也一樣看不到，這裡不會嘗試繞過。

登入：使用者可以在 Newses 開的登入視窗裡，自己登入有訂閱的網站（login()）。
登入狀態（cookies）存在資料夾 browser/source_<來源編號>，每個來源分開；
蒐集那個來源時，背景程序用同一份登入狀態讀取（render(..., profile=...)）。
Newses 不會看到或保存密碼，也不讀取其他瀏覽器的 cookies。

    python -m newses.core.collector.browser https://example.com/news   # 手動測試
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]  # 專案根目錄：背景程序要從這裡才找得到 newses 模組


def profile_dir(source_id: int) -> Path:
    """這個來源的登入資料夾。"""
    from ..config import DATA_DIR

    return DATA_DIR / "browser" / f"source_{source_id}"


def clear_profile(source_id: int) -> None:
    """登出：刪掉這個來源的登入資料。"""
    import shutil

    shutil.rmtree(profile_dir(source_id), ignore_errors=True)


def _command() -> list[str]:
    """開背景程序的指令；安裝版沒有 python.exe，由 Newses.exe 自己擔任。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--browser"]
    return [sys.executable, "-m", "newses.core.collector.browser"]


def _env() -> dict:
    return {**os.environ, "QT_QPA_PLATFORM": "offscreen",
            "QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu --disable-gpu-compositing --mute-audio "
                                          "--blink-settings=imagesEnabled=false --log-level=3"}
PAGE_TIMEOUT = 25      # 每頁最多等幾秒
SETTLE_MS = 1500       # 載入完成後再等多久，讓程式把內容畫出來
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def render(urls: list[str], timeout: float | None = None, profile: Path | None = None) -> dict[str, str]:
    """用瀏覽器引擎載入每個網址，回傳 {網址: HTML}；載入失敗的網址不會出現在結果裡。
    profile：登入資料夾（使用者登入過的來源），不給就用無痕模式。"""
    urls = [u for u in dict.fromkeys(urls) if u]
    if not urls:
        return {}
    env = _env()
    args = [*_command(), "--worker"]
    if profile:
        args += ["--profile", str(profile)]
    try:
        p = subprocess.run(
            args,
            input="\n".join(urls), capture_output=True, text=True, encoding="utf-8", env=env,
            timeout=timeout or (PAGE_TIMEOUT + 5) * len(urls) + 20, creationflags=_NO_WINDOW, cwd=str(_ROOT),
        )
    except (subprocess.TimeoutExpired, OSError):
        return {}
    out = {}
    for line in p.stdout.splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("html"):
            out[d["url"]] = d["html"]
    return out


def render_one(url: str, profile: Path | None = None) -> str | None:
    return render([url], profile=profile).get(url)


def login(url: str, source_id: int, title: str) -> bool:
    """開登入視窗讓使用者自己登入，關掉視窗後回傳是否有存到登入狀態（cookies）。會等到視窗關閉。"""
    d = profile_dir(source_id)
    d.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("QT_QPA_PLATFORM", "QTWEBENGINE_CHROMIUM_FLAGS")}
    p = subprocess.run(
        [*_command(), "--login", url, str(d), title],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(_ROOT), creationflags=_NO_WINDOW,
    )
    return "COOKIES" in p.stdout


def _make_profile(path: str | None):
    """沒給資料夾＝無痕模式；給了就用那個資料夾保存登入狀態（包含關掉瀏覽器就失效的登入）。"""
    from PySide6.QtWebEngineCore import QWebEngineProfile

    if not path:
        return QWebEngineProfile()
    prof = QWebEngineProfile(Path(path).name)
    prof.setPersistentStoragePath(str(Path(path) / "storage"))
    prof.setCachePath(str(Path(path) / "cache"))
    prof.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
    return prof


# ---------------- 背景程序 ----------------

def _worker() -> None:
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings

    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    urls = [u.strip() for u in sys.stdin.read().splitlines() if u.strip()]
    app = QApplication(["newses-browser"])
    argv = sys.argv
    profile = _make_profile(argv[argv.index("--profile") + 1] if "--profile" in argv else None)
    s = profile.settings()
    s.setAttribute(QWebEngineSettings.WebAttribute.AutoLoadImages, False)
    s.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
    s.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, True)
    state = {"i": -1, "started": 0.0, "done": False, "page": None}
    watchdog = QTimer()
    watchdog.setInterval(500)

    def emit(url: str, html: str) -> None:
        sys.stdout.write(json.dumps({"url": url, "html": html}, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def next_page() -> None:
        # 每個網址用一個新的分頁，上一頁晚到的訊號（載入完成、計時器）不會影響下一頁
        if state["page"] is not None:
            state["page"].deleteLater()
        state["i"] += 1
        i = state["i"]
        state["done"] = False
        if i >= len(urls):
            watchdog.stop()
            app.quit()
            return
        page = QWebEnginePage(profile)
        page.setAudioMuted(True)
        page.loadFinished.connect(lambda ok, i=i: loaded(i, ok))
        state["page"], state["started"] = page, time.time()
        page.load(QUrl(urls[i]))

    def grab(i: int) -> None:
        if state["i"] != i or state["done"]:
            return
        state["done"] = True
        url = urls[i]
        state["page"].toHtml(lambda html: (emit(url, html), next_page()))

    def loaded(i: int, ok: bool) -> None:
        if state["i"] != i or state["done"]:
            return
        if not ok:
            state["done"] = True
            emit(urls[i], "")
            next_page()
            return
        QTimer.singleShot(SETTLE_MS, lambda: grab(i))

    def tick() -> None:
        i = state["i"]
        if 0 <= i < len(urls) and not state["done"] and time.time() - state["started"] > PAGE_TIMEOUT:
            state["page"].triggerAction(QWebEnginePage.WebAction.Stop)
            grab(i)  # 等太久就拿目前畫出來的內容

    watchdog.timeout.connect(tick)
    watchdog.start()
    QTimer.singleShot(0, next_page)
    app.exec()


def _login_window(url: str, path: str, title: str) -> None:
    """登入視窗：使用者自己登入，按「完成」或關掉視窗即結束。外觀和 Newses 主視窗一致（Fluent）。"""
    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtGui import QFont
    from PySide6.QtWebEngineCore import QWebEnginePage
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget
    from qfluentwidgets import BodyLabel, CaptionLabel, FluentWidget, PrimaryPushButton, setFontFamilies

    from ...ui.app import set_app_id

    set_app_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(["Newses"])
    app.setApplicationDisplayName("Newses")
    setFontFamilies(["Segoe UI", "Microsoft JhengHei UI"])
    app.setFont(QFont("Microsoft JhengHei UI", 10))
    from ...ui.app import app_icon
    from ...ui.theme import init_theme

    init_theme()
    app.setWindowIcon(app_icon())

    profile = _make_profile(path)
    got = {"n": 0}
    profile.cookieStore().cookieAdded.connect(lambda _c: got.__setitem__("n", got["n"] + 1))
    profile.cookieStore().loadAllCookies()

    win = FluentWidget()
    win.setWindowTitle(f"登入 {title}" if title else "登入網站")
    win.setWindowIcon(app_icon())
    win.resize(1100, 820)
    v = QVBoxLayout(win)
    v.setContentsMargins(0, win.titleBar.height(), 0, 0)
    v.setSpacing(0)
    bar = QWidget()
    h = QHBoxLayout(bar)
    h.setContentsMargins(20, 8, 16, 12)
    h.setSpacing(16)
    col = QVBoxLayout()
    col.setSpacing(2)
    col.addWidget(BodyLabel(f"用你自己的帳號登入{title or '這個網站'}"))
    tip = CaptionLabel("登入完成後按「完成」。Newses 只保存登入狀態，不會看到或保存你的密碼；"
                       "之後可以在「新聞來源」登出並清除。")
    tip.setWordWrap(True)
    col.addWidget(tip)
    h.addLayout(col, 1)
    done = PrimaryPushButton("完成")
    done.clicked.connect(win.close)
    h.addWidget(done)
    v.addWidget(bar)
    view = QWebEngineView()
    view.setPage(QWebEnginePage(profile, view))
    view.load(QUrl(url))
    v.addWidget(view, 1)
    win.show()
    app.exec()
    view.setPage(None)
    print("COOKIES" if got["n"] else "NONE", flush=True)


def main() -> None:
    if "--worker" in sys.argv:
        _worker()
    elif "--login" in sys.argv:
        i = sys.argv.index("--login")
        _login_window(sys.argv[i + 1], sys.argv[i + 2], sys.argv[i + 3] if len(sys.argv) > i + 3 else "")
    else:
        for u, h in render(sys.argv[1:]).items():
            print(u, len(h))


if __name__ == "__main__":
    main()
