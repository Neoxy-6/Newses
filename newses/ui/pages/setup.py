"""第一次開啟：設定 AI 模型 → 加入新聞網站 → 每日時間。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (FluentIcon as FI, PrimaryPushButton, PushButton, SettingCard,
                            StrongBodyLabel, TitleLabel, setFont)

from ...core import services
from ..widgets.add_source import AddSource
from ..widgets.common import Page, body, caption, tc, time_picker
from ..widgets.model_panel import ModelPanel

STEPS = ["AI 模型", "新聞網站", "每日時間"]


class StepDot(QWidget):
    def __init__(self, n: int, text: str):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.num = StrongBodyLabel(str(n))
        self.num.setFixedSize(24, 24)
        self.num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text = body(text, wrap=False)
        h.addWidget(self.num)
        h.addWidget(self.text)
        self.n = n

    def set_state(self, state: str) -> None:
        accent = tc("#005FB8", "#60CDFF").name()
        if state == "current":
            self.num.setStyleSheet(f"background:{accent};color:{tc('#FFFFFF', '#000000').name()};border-radius:12px;")
            setFont(self.text, 14, QFont.Weight.DemiBold)
        elif state == "done":
            self.num.setText("✓")
            self.num.setStyleSheet(f"color:{accent};border:1px solid {accent};border-radius:12px;")
            setFont(self.text, 14)
        else:
            self.num.setText(str(self.n))
            self.num.setStyleSheet(f"color:{tc('#5C5C5C', '#C5C5C5').name()};"
                                   "border:1px solid rgba(128,128,128,0.5);border-radius:12px;")
            setFont(self.text, 14)


class SetupPage(Page):
    finished = Signal()

    def __init__(self, parent=None):
        super().__init__("", "setupPage", parent, max_width=760, center=True)
        self.titleLabel.hide()
        self.step = 0
        self.model_ready = False
        L = self.bodyLayout
        L.addSpacing(12)
        L.addWidget(TitleLabel("設定 Newses"))
        L.addSpacing(8)

        steps = QHBoxLayout()
        steps.setSpacing(28)
        self.dots = [StepDot(i + 1, t) for i, t in enumerate(STEPS)]
        for d in self.dots:
            steps.addWidget(d)
        steps.addStretch(1)
        L.addLayout(steps)
        L.addSpacing(8)

        # 1. 模型
        self.model = ModelPanel()
        self.model.auto_install = True
        self.model.ready_changed.connect(self._model_ready)
        L.addWidget(self.model)
        # 2. 新聞網站
        w = QWidget()
        wv = QVBoxLayout(w)
        wv.setContentsMargins(0, 0, 0, 0)
        self.add = AddSource()
        self.add.added.connect(self._sources_changed)
        wv.addWidget(self.add)
        self.addedLabel = caption()
        wv.addWidget(self.addedLabel)
        wv.addStretch(1)
        L.addWidget(w)
        # 3. 時間
        self.time = time_picker(8, 0)
        tcard = SettingCard(FI.DATE_TIME, "每天幾點整理新聞")
        tcard.hBoxLayout.addWidget(self.time)
        tcard.hBoxLayout.addSpacing(16)
        tw = QWidget()
        tv = QVBoxLayout(tw)
        tv.setContentsMargins(0, 0, 0, 0)
        tv.addWidget(tcard)
        tv.addStretch(1)
        L.addWidget(tw)
        # 只顯示目前這一步。不用 QStackedWidget：它的高度是最長的那一頁，會把「下一步」推到畫面外
        self.steps = [self.model, w, tw]

        foot = QHBoxLayout()
        self.prevBtn = PushButton("上一步")
        self.prevBtn.clicked.connect(lambda: self.go(self.step - 1))
        foot.addWidget(self.prevBtn)
        self.hint = caption(wrap=False)
        foot.addWidget(self.hint, 1)
        self.nextBtn = PrimaryPushButton("下一步")
        self.nextBtn.clicked.connect(self._next)
        foot.addWidget(self.nextBtn)
        L.addSpacing(12)
        L.addLayout(foot)

    def reload(self) -> None:
        self.model.reload()
        self._sources_changed()
        self.go(self.step)

    def _model_ready(self, ok: bool) -> None:
        self.model_ready = ok
        self._update()

    def _sources_changed(self) -> None:
        self.sources = services.list_sources()
        self.add.set_existing(self.sources)
        self.addedLabel.setText("已加入：" + "、".join(s["name"] for s in self.sources) if self.sources else "")
        self._update()

    def go(self, step: int) -> None:
        self.step = max(0, min(2, step))
        for i, w in enumerate(self.steps):
            w.setVisible(i == self.step)
        self.scroll.verticalScrollBar().setValue(0)
        self._update()

    def _update(self) -> None:
        for i, d in enumerate(self.dots):
            d.set_state("current" if i == self.step else "done" if i < self.step else "todo")
        can = self.model_ready if self.step == 0 else bool(getattr(self, "sources", [])) if self.step == 1 else True
        self.prevBtn.setVisible(self.step > 0)
        self.nextBtn.setEnabled(can)
        self.nextBtn.setText("開始使用" if self.step == 2 else "下一步")
        self.hint.setText("" if can else ("選好模型後就能繼續" if self.step == 0 else "至少加入一個新聞網站"))

    def _next(self) -> None:
        if self.step < 2:
            self.go(self.step + 1)
            return
        services.save_settings({"schedule_time": self.time.time.toString("HH:mm"),
                                "schedule_enabled": True, "setup_done": True})
        self.finished.emit()
