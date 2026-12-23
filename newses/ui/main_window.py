"""主視窗：左側導覽（含蒐集狀態）、各頁面、提醒列、快速鍵。"""
from __future__ import annotations

import base64

from PySide6.QtCore import QByteArray, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (FluentIcon as FI, FluentWindow, InfoBar, InfoBarPosition, NavigationItemPosition,
                            PrimaryPushButton, ProgressBar, PushButton, TransparentPushButton,
                            IndeterminateProgressBar)

from ..core import db, pipeline, scheduler
from .fmt import fmt_time
from .update import Updates
from .pages.news import NewsPage
from .pages.report import ReportPage
from .pages.settings import SettingsPage
from .pages.setup import SetupPage
from .pages.sources import SourcesPage
from .pages.tags import TagsPage
from .widgets.common import ElidedCaption, MessageBar, body, notice
from .widgets.tags import bus as tag_bus

PHASE = {"collect": "正在蒐集新聞", "analyze": "AI 正在分析", "report": "正在產生日報"}


class RunStatus(QWidget):
    """導覽列底部：蒐集進度與「立即蒐集」。"""

    run = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(236)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(6)
        self.title = body(wrap=False, bold=True)
        v.addWidget(self.title)
        self.bar = ProgressBar()
        self.ibar = IndeterminateProgressBar(start=False)
        v.addWidget(self.bar)
        v.addWidget(self.ibar)
        self.msg = ElidedCaption()
        v.addWidget(self.msg)
        row = QHBoxLayout()
        self.cancelBtn = TransparentPushButton("取消")
        self.cancelBtn.clicked.connect(pipeline.cancel)
        row.addWidget(self.cancelBtn)
        row.addStretch(1)
        v.addLayout(row)
        self.runBtn = PrimaryPushButton(FI.SYNC, "立即蒐集")
        self.runBtn.setToolTip("立即蒐集（F5）")
        self.runBtn.clicked.connect(self.run.emit)
        v.addWidget(self.runBtn)

    def update_state(self, p: dict, next_run: str | None) -> None:
        running = p["running"]
        det = running and p["phase"] in ("collect", "analyze") and p["total"] > 0
        self.title.setVisible(running)
        self.bar.setVisible(det)
        self.ibar.setVisible(running and not det)
        (self.ibar.start if running and not det else self.ibar.stop)()
        self.cancelBtn.setVisible(running)
        self.runBtn.setVisible(not running)
        if running:
            self.title.setText(PHASE.get(p["phase"], "處理中") + (f"　{p['done']}/{p['total']}" if det else ""))
            if det:
                self.bar.setRange(0, p["total"])
                self.bar.setValue(p["done"])
            self.msg.setText(p["message"])
        elif p.get("finished_at") and p["phase"] == "done":
            self.msg.setText(f"上次整理 {fmt_time(p['finished_at'])}，新增 {(p.get('stats') or {}).get('new_articles', 0)} 篇")
        elif next_run:
            self.msg.setText(f"下次自動蒐集 {fmt_time(next_run)}")
        else:
            self.msg.setText("自動蒐集已關閉")


class MainWindow(FluentWindow):
    hide_to_tray = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Newses 每日新聞整理")
        self.setMinimumSize(980, 640)
        self.quitting = False
        self._was_running = False
        self._missed_bar: MessageBar | None = None
        self._failed_bar: MessageBar | None = None
        self._failed_shown: str | None = None

        # 原生 App 換頁是直接換，不做滑入動畫
        self.stackedWidget.setAnimationEnabled(False)
        # 提醒列固定在頁面上方，不浮在內容上面
        self.widgetLayout.removeWidget(self.stackedWidget)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.notices = QVBoxLayout()
        self.notices.setContentsMargins(0, 0, 12, 0)
        self.notices.setSpacing(6)
        col.addLayout(self.notices)
        col.addWidget(self.stackedWidget, 1)
        self.widgetLayout.addLayout(col, 1)

        self.updates = Updates(self)
        self._update_bar: MessageBar | None = None
        self._update_shown = ""
        self.updates.changed.connect(self._update_changed)
        self.updates.refused.connect(lambda t, x: InfoBar.warning(
            t, x, duration=4000, position=InfoBarPosition.TOP_RIGHT, parent=self))

        self.report = ReportPage()
        self.news = NewsPage()
        self.sources = SourcesPage()
        self.tags = TagsPage()
        self.settings = SettingsPage(self.updates)
        self.addSubInterface(self.report, FI.DOCUMENT, "今日日報")
        self.addSubInterface(self.news, FI.TILES, "新聞")
        self.addSubInterface(self.sources, FI.GLOBE, "新聞來源")
        self.addSubInterface(self.tags, FI.TAG, "標籤")
        self.addSubInterface(self.settings, FI.SETTING, "設定", NavigationItemPosition.BOTTOM)
        self.report.go_sources.connect(lambda: self.switchTo(self.sources))
        tag_bus.filter.connect(self._filter_tag)
        tag_bus.manage.connect(lambda: self.switchTo(self.tags))
        self.stackedWidget.currentChanged.connect(self._page_changed)

        nav = self.navigationInterface
        nav.setExpandWidth(260)
        nav.setCollapsible(False)
        nav.setMenuButtonVisible(False)
        nav.setReturnButtonVisible(False)
        # 選單鈕隱藏後，導覽項目往下讓出標題列的位置
        m = nav.panel.vBoxLayout.contentsMargins()
        nav.panel.vBoxLayout.setContentsMargins(m.left(), 44, m.right(), m.bottom())
        self.runStatus = RunStatus()
        self.runStatus.run.connect(self.run_now)
        nav.panel.bottomLayout.insertWidget(0, self.runStatus)

        self.setup = SetupPage()
        self.setup.finished.connect(self._setup_done)
        self.stackedWidget.addWidget(self.setup)

        self._shortcuts()
        self._restore_geometry()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(1000)

        if db.get_settings()["setup_done"]:
            self.report.reload()
        else:
            nav.hide()
            self.stackedWidget.setCurrentWidget(self.setup)
            self.setup.reload()
        self.refresh_status()

    # ---------- 頁面 ----------

    def _page_changed(self, _i: int) -> None:
        w = self.stackedWidget.currentWidget()
        if w in (self.sources, self.settings, self.tags):
            w.reload()
        elif w is self.news and self.news.list.stories is None:
            self.news.reload()   # 第一次打開才載入

    def _filter_tag(self, kind: str, tag: str) -> None:
        """標籤選單的「看所有某標籤的新聞」。"""
        self.switchTo(self.news)   # 第一次打開會自己載入，載入完套用下面的篩選
        self.news.filter_tag(kind, tag)

    def _setup_done(self) -> None:
        self.navigationInterface.show()
        self.switchTo(self.report)
        self.report.reload()
        self.refresh_status()

    def _shortcuts(self) -> None:
        def sc(keys, fn):
            for k in keys if isinstance(keys, list) else [keys]:
                QShortcut(QKeySequence(k), self, activated=fn)

        sc(["F5", "Ctrl+R"], self.run_now)
        sc("Ctrl+W", self.hide_window)
        sc("Ctrl+1", lambda: self.switchTo(self.report))
        sc("Ctrl+2", lambda: self.switchTo(self.news))
        sc("Ctrl+3", lambda: self.switchTo(self.sources))
        sc("Ctrl+4", lambda: self.switchTo(self.tags))
        sc("Ctrl+,", lambda: self.switchTo(self.settings))
        sc("Ctrl+F", self._find)
        sc(["Esc", "Alt+Left", "Backspace"], self._back)
        QApplication.instance().installEventFilter(self)

    def _find(self) -> None:
        if self.navigationInterface.isVisible():
            self.switchTo(self.news)
            self.news.focus_search()

    def _back(self) -> None:
        w = self.stackedWidget.currentWidget()
        if getattr(w, "in_detail", lambda: False)():
            w.close_detail()

    def eventFilter(self, obj, e) -> bool:
        # 滑鼠「上一頁」鍵：從詳細頁返回
        if e.type() == e.Type.MouseButtonRelease and e.button() == Qt.MouseButton.BackButton and self.isActiveWindow():
            self._back()
            return True
        return super().eventFilter(obj, e)

    # ---------- 蒐集 ----------

    def run_now(self) -> None:
        if pipeline.is_running():
            return
        if not pipeline.start("manual"):
            InfoBar.warning("已經在執行中", "", duration=2000, position=InfoBarPosition.TOP_RIGHT, parent=self)
        self.refresh_status()

    def refresh_status(self) -> None:
        p = pipeline.state
        self.runStatus.update_state(p, scheduler.next_run())
        if self._was_running and not p["running"]:
            self.report.reload()
            self.news.reload()
            if self.stackedWidget.currentWidget() is self.sources:
                self.sources.reload()
        self._was_running = p["running"]
        self.timer.setInterval(1000 if p["running"] else 4000)

        missed = scheduler.get_missed()
        if missed and not p["running"] and not self._missed_bar and self.navigationInterface.isVisible():
            self._missed_bar = self._notice(
                "warning", "錯過了自動蒐集", f"排定在 {fmt_time(missed['slot'])} 執行時 Newses 沒有開著",
                "現在補跑", self.run_now, self._missed_closed)
        elif self._missed_bar and (p["running"] or not missed):
            self._missed_bar.close()

        if p["running"] and self._failed_bar:
            self._failed_bar.close()

        if not p["running"] and p["phase"] == "failed" and self._failed_shown != p.get("finished_at"):
            self._failed_shown = p.get("finished_at")
            if self._failed_bar:
                self._failed_bar.close()
            self._failed_bar = self._notice("error", "上次蒐集沒有完成", p["message"], "再試一次", self.run_now,
                                            self._failed_closed)

    def _update_changed(self) -> None:
        """有新版本：上方提醒一次；關掉後同一版不再提醒，設定頁仍然可以更新。"""
        info = self.updates.info
        if not info:
            if self._update_bar:
                self._update_bar.close()
            return
        if self._update_shown == info["key"] or not self.navigationInterface.isVisible():
            return
        self._update_shown = info["key"]
        if self._update_bar:
            self._update_bar.close()
        self._update_bar = self._notice("info", f"有新版本 {info['version']}".strip(), "", "立即更新", self.updates.apply,
                                        self._update_closed)

    def _update_closed(self) -> None:
        self._update_bar = None
        self._notice_gone()

    def _notice(self, severity: str, title: str, text: str, action: str, fn, closed) -> MessageBar:
        """頁面上方的提醒列：一個動作按鈕，加上右邊的關閉。"""
        bar = MessageBar(severity, notice(title), notice(text), closable=True)
        btn = PushButton(action)
        btn.clicked.connect(lambda: (bar.close(), fn()))
        bar.addWidget(btn)
        bar.closed.connect(closed)
        self.notices.setContentsMargins(0, 0, 12, 8)
        self.notices.addWidget(bar)
        return bar

    def _notice_gone(self) -> None:
        if not (self._missed_bar or self._failed_bar or self._update_bar):
            self.notices.setContentsMargins(0, 0, 12, 0)

    def _failed_closed(self) -> None:
        self._failed_bar = None
        self._notice_gone()

    def _missed_closed(self) -> None:
        self._missed_bar = None
        self._notice_gone()
        if scheduler.get_missed() and not pipeline.is_running():
            scheduler.dismiss_missed()

    def theme_changed(self) -> None:
        """Windows 切換深淺色：清單裡有寫死顏色的文字，重畫一次。"""
        rl, nl = self.report.list_page, self.news.list_page
        if rl._res:
            rl._show(rl._res)
        nl.refilter(keep_scroll=True)
        for host in (self.report, self.news):
            if host.detail:
                host.open_story(host.detail.story)
        self.setup._update()
        if self.stackedWidget.currentWidget() in (self.sources, self.settings, self.tags):
            self.stackedWidget.currentWidget().reload()

    # ---------- 視窗 ----------

    def _restore_geometry(self) -> None:
        g = db.get_state("window_geometry")
        if g:
            self.restoreGeometry(QByteArray(base64.b64decode(g)))
        else:
            self.resize(1240, 820)
            screen = QApplication.primaryScreen().availableGeometry()
            self.move(screen.center() - self.rect().center())

    def save_geometry(self) -> None:
        db.set_state("window_geometry", base64.b64encode(bytes(self.saveGeometry())).decode())

    def show_window(self) -> None:
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def hide_window(self) -> None:
        self.save_geometry()
        self.hide()
        self.hide_to_tray.emit()

    def closeEvent(self, e) -> None:
        # 關閉視窗 = 縮到系統匣，排程繼續運作
        if self.quitting:
            self.save_geometry()
            e.accept()
            return
        e.ignore()
        self.hide_window()
