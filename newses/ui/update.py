"""更新按鈕背後的流程：定時檢查 → 提醒 → 下載 → 結束並重新開啟。設定頁和上方提醒列共用。"""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from ..core import config, pipeline, updater
from .tasks import run_bg


class Updates(QObject):
    changed = Signal()
    progress = Signal(int, int)
    ready = Signal(object)      # 安裝檔準備好了（原始碼版是 None）：App 啟動它並結束
    refused = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.info: dict | None = None
        self.busy = False
        self.applying = False
        self.text = ""
        self.progress.connect(self._show_progress)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.check(quiet=True))
        # 原始碼版只看檔案時間，可以常看；安裝版要連網，幾小時看一次
        self.timer.start(6 * 3600 * 1000 if config.FROZEN else 30 * 1000)
        QTimer.singleShot(8000, self, lambda: self.check(quiet=True))

    def check(self, quiet: bool = False) -> None:
        """quiet：自動檢查，查不到就算了，不顯示錯誤。"""
        if self.busy:
            return
        self.busy = True
        if not quiet:
            self._say("檢查中…")

        def done(info):
            self.busy = False
            self.info = info
            if info:
                self._say(f"有新版本 {info['version']}" if info["version"] else "有新版本")
            else:
                self._say("" if quiet else "已是最新版")

        def fail(e):
            self.busy = False
            if not quiet:
                self._say(str(e))

        run_bg(updater.check, done, fail, owner=self)

    def apply(self) -> None:
        if self.busy or not self.info:
            return
        if pipeline.is_running():
            self.refused.emit("正在蒐集新聞", "完成後再更新")
            return
        info = self.info
        if info.get("restart"):
            self.ready.emit(None)
            return
        self.busy = self.applying = True
        self._say("正在下載…")

        def done(path):
            self.busy = self.applying = False
            if pipeline.is_running():      # 下載時剛好開始自動蒐集
                self._say(f"有新版本 {info['version']}")
                self.refused.emit("正在蒐集新聞", "完成後再更新")
                return
            self._say("正在安裝…")
            self.ready.emit(path)

        def fail(e):
            self.busy = self.applying = False
            self._say(str(e))
            self.refused.emit("沒有更新成功", str(e))

        run_bg(lambda: updater.download(info, self.progress.emit), done, fail, owner=self)

    def _show_progress(self, done: int, total: int) -> None:
        if self.applying and total:
            self._say(f"正在下載 {done * 100 // total}%")

    def _say(self, text: str) -> None:
        self.text = text
        self.changed.emit()
