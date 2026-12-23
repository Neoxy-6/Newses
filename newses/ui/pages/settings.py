"""設定：自動蒐集、整理方式、分析品質、AI 模型、執行紀錄。"""
from __future__ import annotations

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (ComboBox, FluentIcon as FI, InfoBar, InfoBarPosition, PlainTextEdit, PushButton,
                            SettingCard, SpinBox, SwitchButton)

from ...core import config, pipeline, services
from ..update import Updates
from ..widgets.common import Page, section_title, time_picker
from ..widgets.model_panel import ModelPanel


def _card(icon, title: str, desc: str | None, control) -> SettingCard:
    c = SettingCard(icon, title, desc)
    c.hBoxLayout.addWidget(control)
    c.hBoxLayout.addSpacing(16)
    return c


def _switch(checked: bool, on_change) -> SwitchButton:
    sw = SwitchButton()
    sw.setOnText("開啟")
    sw.setOffText("關閉")
    sw.setChecked(checked)
    sw.checkedChanged.connect(on_change)
    return sw


class SettingsPage(Page):
    def __init__(self, updates: Updates, parent=None):
        super().__init__("設定", "settingsPage", parent, max_width=900)
        s = services.settings()
        L = self.bodyLayout

        L.addWidget(section_title("自動蒐集"))
        g = QVBoxLayout()
        g.setSpacing(4)
        L.addLayout(g)
        g.addWidget(_card(FI.HISTORY, "每天自動蒐集並整理新聞", None,
                               _switch(s["schedule_enabled"], self._sched_enabled)))
        h, m = (int(x) for x in s["schedule_time"].split(":"))
        self.time = time_picker(h, m)
        self.time.setEnabled(s["schedule_enabled"])
        self.time.timeChanged.connect(lambda t: self.save({"schedule_time": t.toString("HH:mm")}))
        g.addWidget(_card(FI.DATE_TIME, "執行時間", None, self.time))
        g.addWidget(_card(FI.POWER_BUTTON, "登入 Windows 時啟動", None,
                               _switch(s["autostart"], lambda on: self.save({"autostart": on}))))

        L.addWidget(section_title("整理方式"))
        g = QVBoxLayout()
        g.setSpacing(4)
        L.addLayout(g)
        spin = SpinBox()
        spin.setRange(1, 100)
        spin.setValue(s["max_articles_per_source"])
        spin.valueChanged.connect(lambda n: self.save({"max_articles_per_source": n}, quiet=True))
        g.addWidget(_card(FI.GLOBE, "每個網站每次最多抓幾篇", None, spin))
        th = ComboBox()
        for n, text in ((3, "較多"), (4, "適中"), (5, "較少")):  # 背後是熱門分數的門檻
            th.addItem(text, userData=n)
        th.setCurrentIndex([3, 4, 5].index(s["report_hot_threshold"]) if s["report_hot_threshold"] in (3, 4, 5) else 1)
        th.currentIndexChanged.connect(lambda i: self.save({"report_hot_threshold": th.itemData(i)}))
        g.addWidget(_card(FI.DOCUMENT, "今日焦點的數量", None, th))

        L.addWidget(section_title("分析品質"))
        box = QWidget()
        bh = QHBoxLayout(box)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(8)
        vb = PushButton("檢視")
        vb.clicked.connect(self._view_feedback)
        eb = PushButton(FI.SAVE_AS, "匯出")
        eb.clicked.connect(self._export_feedback)
        bh.addWidget(vb)
        bh.addWidget(eb)
        self.feedbackCard = _card(FI.FEEDBACK, "回報的錯誤", "", box)
        L.addWidget(self.feedbackCard)
        self._quality_counts()

        L.addWidget(section_title("AI 模型"))
        self.model = ModelPanel()
        L.addWidget(self.model)

        L.addWidget(section_title("執行紀錄"))
        self.logBtn = PushButton("顯示")
        self.logBtn.clicked.connect(self._toggle_log)
        self.logCard = _card(FI.HISTORY, "最近一次蒐集的紀錄", "", self.logBtn)
        L.addWidget(self.logCard)
        self.log = PlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(260)
        self.log.hide()
        L.addWidget(self.log)

        L.addWidget(section_title("版本"))
        self.updates = updates
        self.updateBtn = PushButton("檢查更新")
        self.updateBtn.clicked.connect(self._update)
        self.versionCard = _card(FI.UPDATE, f"Newses {config.APP_VERSION}", "", self.updateBtn)
        L.addWidget(self.versionCard)
        updates.changed.connect(self._show_update)
        self._show_update()

    def _update(self) -> None:
        if self.updates.info:
            self.updates.apply()
        else:
            self.updates.check()

    def _show_update(self) -> None:
        self.versionCard.setContent(self.updates.text)
        self.updateBtn.setText("立即更新" if self.updates.info else "檢查更新")
        self.updateBtn.setEnabled(not self.updates.busy)

    def reload(self) -> None:
        self.model.reload()
        self._quality_counts()
        n = len(pipeline.state["log"])
        self.logCard.setContent(f"{n} 行" if n else "還沒有執行過")
        if self.log.isVisible():
            self.log.setPlainText("\n".join(pipeline.state["log"]))

    def _quality_counts(self) -> None:
        n = services.feedback_count()
        self.feedbackCard.setContent(
            f"{n} 則" if n else
            "還沒有回報")

    def _view_feedback(self) -> None:
        from ..widgets.quality import FeedbackListDialog

        FeedbackListDialog(self.window()).exec()
        self._quality_counts()

    def _export_feedback(self) -> None:
        if not services.feedback_count():
            InfoBar.info("還沒有可以匯出的回報", "", duration=3000,
                         position=InfoBarPosition.TOP_RIGHT, parent=self.window())
            return
        path, _ = QFileDialog.getSaveFileName(self, "匯出回報的錯誤", "newses-feedback.jsonl",
                                              "JSON Lines (*.jsonl);;所有檔案 (*.*)")
        if path:
            n = services.export_feedback(path)
            InfoBar.success("已匯出", f"{n} 則，存到 {path}", duration=4000,
                            position=InfoBarPosition.TOP_RIGHT, parent=self.window())

    def _toggle_log(self) -> None:
        show = self.log.isHidden()
        self.log.setVisible(show)
        self.logBtn.setText("隱藏" if show else "顯示")
        if show:
            self.log.setPlainText("\n".join(pipeline.state["log"]))

    def _sched_enabled(self, on: bool) -> None:
        self.time.setEnabled(on)
        self.save({"schedule_enabled": on})

    def save(self, patch: dict, quiet: bool = False) -> None:
        try:
            services.save_settings(patch)
        except services.ServiceError as e:
            InfoBar.error("沒有儲存", str(e), duration=4000, position=InfoBarPosition.TOP_RIGHT, parent=self.window())
            return
        win = self.window()
        if hasattr(win, "refresh_status"):
            win.refresh_status()
