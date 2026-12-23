"""分析品質：回報錯誤、已回報的錯誤清單。"""
from __future__ import annotations

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QAbstractItemView, QGridLayout, QHeaderView, QTableWidgetItem
from qfluentwidgets import (BodyLabel, CheckBox, FluentIcon as FI, MessageBoxBase, PlainTextEdit,
                            SubtitleLabel, TableWidget, TransparentToolButton, getFont)

from ...core import services
from .common import caption, set_caption_error


# ---------------- 回報錯誤 ----------------

class FeedbackDialog(MessageBoxBase):
    """新聞詳細頁的「回報錯誤」。"""

    def __init__(self, story: dict, parent=None):
        super().__init__(parent)
        self.story = story
        V = self.viewLayout
        V.setSpacing(10)
        V.addWidget(SubtitleLabel("回報分析錯誤"))
        V.addWidget(caption(story["title"]))

        V.addWidget(BodyLabel("錯在哪裡？"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(8)
        self.checks: dict[str, CheckBox] = {}
        for i, k in enumerate(services.FEEDBACK_KINDS):
            cb = CheckBox(k)
            cb.stateChanged.connect(self._changed)
            self.checks[k] = cb
            grid.addWidget(cb, i // 2, i % 2)
        V.addLayout(grid)

        V.addWidget(BodyLabel("正確應該是什麼？"))
        self.comment = PlainTextEdit()
        self.comment.setPlaceholderText("例如：把某人的看法寫成事實")
        self.comment.setFixedHeight(96)
        self.comment.textChanged.connect(self._changed)
        V.addWidget(self.comment)

        self.error = caption(error=True)
        self.error.hide()
        V.addWidget(self.error)

        self.yesButton.setText("送出")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(560)

    def _changed(self, *_):
        self.error.hide()

    def kinds(self) -> list[str]:
        return [k for k, cb in self.checks.items() if cb.isChecked()]

    def validate(self) -> bool:
        if self.kinds() or self.comment.toPlainText().strip():
            return True
        self.error.setText("請勾選錯誤，或寫下正確說法")
        set_caption_error(self.error, True)
        self.error.show()
        return False


# ---------------- 已回報的錯誤 ----------------

class FeedbackListDialog(MessageBoxBase):
    def __init__(self, parent=None):
        super().__init__(parent)
        V = self.viewLayout
        V.setSpacing(10)
        V.addWidget(SubtitleLabel("回報的錯誤"))
        self.table = TableWidget()
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["日期", "新聞", "錯在哪裡與正確說法", ""])
        self.table.verticalHeader().hide()
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setWordWrap(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 120)
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(3, 44)
        self.table.setFixedHeight(400)
        # 欄寬在視窗打開後才確定，列高要跟著重算，不然說明只看得到一行
        hh.sectionResized.connect(lambda *_: QTimer.singleShot(0, self, self._fit_rows))
        V.addWidget(self.table)
        self.empty = caption("還沒有回報")
        V.addWidget(self.empty)
        self._load()
        self.yesButton.setText("關閉")
        self.cancelButton.hide()
        self.widget.setMinimumWidth(760)

    def _load(self) -> None:
        rows = services.feedback_list()
        self.table.setRowCount(0)
        for r in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            self.table.setItem(i, 0, QTableWidgetItem((r["created_at"] or "")[:10]))
            self.table.setItem(i, 1, QTableWidgetItem(r["title"]))
            what = "、".join(r["kinds"])
            text = what + ("\n" + r["comment"] if r["comment"] else "")
            self.table.setItem(i, 2, QTableWidgetItem(text.strip()))
            rm = TransparentToolButton(FI.DELETE)
            rm.setToolTip("刪除這則回報")
            rm.clicked.connect(lambda _=False, fid=r["id"]: self._delete(fid))
            self.table.setCellWidget(i, 3, rm)
        self._fit_rows()
        self.table.setVisible(bool(rows))
        self.empty.setVisible(not rows)

    def _fit_rows(self) -> None:
        """列高放得下全部文字（表格內建的算法只留兩行，長的說明會被截斷）。"""
        fm = QFontMetrics(getFont(13))
        for i in range(self.table.rowCount()):
            h = 0
            for c in (1, 2):
                w = max(80, self.table.columnWidth(c) - 40)
                text = self.table.item(i, c).text()
                h = max(h, fm.boundingRect(QRect(0, 0, w, 10000), Qt.TextFlag.TextWordWrap, text).height())
            self.table.setRowHeight(i, max(40, h + 20))

    def _delete(self, fid: int) -> None:
        services.delete_feedback(fid)
        self._load()
