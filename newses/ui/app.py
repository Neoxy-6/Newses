"""啟動 App：單一執行個體、系統匣、排程、主視窗。"""
from __future__ import annotations

import sys

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QSystemTrayIcon
from qfluentwidgets import Action, FluentIcon as FI, SystemTrayMenu, Theme, setFontFamilies, setTheme

from ..core import config, db, pipeline, scheduler, updater
from .theme import init_theme

def _server_name() -> str:
    """同一份資料只能開一個 Newses；不同資料夾（例如測試用）互不影響。"""
    import hashlib

    return "Newses-" + hashlib.md5(str(config.DATA_DIR).lower().encode()).hexdigest()[:10]


SERVER_NAME = _server_name()


def draw_icon(size: int) -> QPixmap:
    """藍色圓角方塊 + 四條白線（像一張報紙）。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 64
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(37, 99, 235))
    p.drawRoundedRect(QRectF(4 * s, 4 * s, 56 * s, 56 * s), 14 * s, 14 * s)
    p.setBrush(QColor("white"))
    for y, w in ((18, 32), (28, 32), (36, 24), (44, 28)):
        p.drawRect(QRectF(16 * s, y * s, w * s, (4 if y == 18 else 3) * s))
    p.end()
    return pm


def app_icon() -> QIcon:
    ico = config.DATA_DIR / "newses.ico"
    icon = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 256):
        icon.addPixmap(draw_icon(size))
    if not ico.exists():
        icon.pixmap(256, 256).save(str(ico))
    return icon


class Bridge(QObject):
    """背景執行緒的事件（蒐集完成、錯過排程）轉到畫面執行緒。"""

    pipeline_event = Signal(str, dict)
    missed = Signal(object)


def _already_running(message: bytes = b"show") -> bool:
    """已經有一個 Newses 在跑：叫它顯示視窗（或結束），這一個就結束。"""
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if sock.waitForConnected(500):
        sock.write(message)
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        return True
    return False


APP_ID = "Newses.DailyNews"


def set_app_id() -> None:
    """告訴 Windows 這是 Newses 自己的程式：工作列才會顯示 Newses 的圖示，而不是 Python 的。
    必須在建立任何視窗之前呼叫。登入視窗用同一個 ID，會和主視窗併在同一個工作列圖示。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


def run(argv: list[str]) -> int:
    tray_only = "--tray" in argv
    set_app_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(config.APP_NAME)
    app.setApplicationDisplayName("Newses")
    app.setQuitOnLastWindowClosed(False)
    if "--quit" in argv:         # 安裝、解除安裝時用
        _already_running(b"quit")
        return 0
    after = next((a[8:] for a in argv if a.startswith("--after=")), "")
    if after.isdigit():          # 更新後重新開啟：等舊的結束
        updater.wait_for(int(after))
    if _already_running():
        return 0

    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.listen(SERVER_NAME)

    setFontFamilies(["Segoe UI", "Microsoft JhengHei UI"])
    app.setFont(QFont("Microsoft JhengHei UI", 10))
    init_theme()
    icon = app_icon()
    app.setWindowIcon(icon)

    db.init_db()
    from .main_window import MainWindow

    win = MainWindow()
    win.setWindowIcon(icon)

    def follow_theme(*_):
        setTheme(Theme.AUTO)
        win.theme_changed()

    app.styleHints().colorSchemeChanged.connect(follow_theme)

    # ---------- 系統匣 ----------
    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip("Newses 每日新聞整理")
    menu = SystemTrayMenu(parent=win)
    menu.addAction(Action(FI.HOME, "開啟 Newses", triggered=win.show_window))
    menu.addAction(Action(FI.SYNC, "立即蒐集", triggered=lambda: _run_from_tray(tray)))
    menu.addSeparator()

    def quit_app():
        from ..core.llm import ollama_setup

        ollama_setup.stop_bundled()
        win.quitting = True
        win.close()
        tray.hide()
        app.quit()

    menu.addAction(Action(FI.CLOSE, "結束", triggered=quit_app))
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: r in (QSystemTrayIcon.ActivationReason.Trigger,
                                           QSystemTrayIcon.ActivationReason.DoubleClick) and win.show_window())
    tray.show()

    def tray_hint():
        if not db.get_state("tray_hint_shown"):
            tray.showMessage("Newses", "仍在系統匣執行，按右鍵可以結束",
                             icon, 5000)
            db.set_state("tray_hint_shown", True)

    win.hide_to_tray.connect(tray_hint)

    def on_new_connection():
        c = server.nextPendingConnection()
        c.readyRead.connect(lambda: quit_app() if bytes(c.readAll().data()) == b"quit" else win.show_window())

    server.newConnection.connect(on_new_connection)

    def update_ready(setup):
        try:
            updater.launch(setup)
        except OSError as e:
            win.updates.refused.emit("沒有更新成功", str(e))
            return
        quit_app()

    win.updates.ready.connect(update_ready)

    # ---------- 背景事件 → 通知 ----------
    bridge = Bridge()

    def notify(event: str, data: dict):
        if event == "finished":
            st = data["stats"]
            warns = st.get("warnings") or []
            if warns:
                more = f"等 {len(warns)} 個網站" if len(warns) > 2 else ""
                tray.showMessage("Newses", f"今日新聞整理完成：新文章 {st['new_articles']} 篇，"
                                 f"{'、'.join(w.split('：')[0] for w in warns[:2])}{more}抓不到新聞", QSystemTrayIcon.MessageIcon.Warning, 10000)
            else:
                tray.showMessage("Newses", f"今日新聞整理完成：新文章 {st['new_articles']} 篇、分析 {st['analyzed']} 篇",
                                 icon, 5000)
        elif event == "failed":
            tray.showMessage("Newses", f"蒐集失敗：{data['error'][:80].rstrip('。')}", QSystemTrayIcon.MessageIcon.Warning, 8000)
        win.refresh_status()

    bridge.pipeline_event.connect(notify)
    bridge.missed.connect(lambda slot: tray.showMessage(
        "Newses", f"錯過了 {slot:%m/%d %H:%M} 的自動蒐集，開啟 Newses 可以補跑", icon, 8000))
    pipeline.on_event(lambda ev, data: bridge.pipeline_event.emit(ev, data))
    scheduler.on_missed(lambda slot: bridge.missed.emit(slot))
    pipeline.recover_interrupted()
    scheduler.start()

    if not tray_only:
        win.show()
    return app.exec()


def _run_from_tray(tray: QSystemTrayIcon) -> None:
    if pipeline.start("manual"):
        tray.showMessage("Newses", "開始蒐集新聞…", QSystemTrayIcon.MessageIcon.Information, 3000)
    else:
        tray.showMessage("Newses", "已經在蒐集中", QSystemTrayIcon.MessageIcon.Information, 3000)


def main() -> None:
    sys.exit(run(sys.argv))
