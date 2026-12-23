"""標籤：整理關注和不感興趣的分類、關鍵字、媒體，也可以從最近常見的標籤挑。"""
from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (ComboBox, FluentIcon as FI, InfoBar, InfoBarPosition, LineEdit, PrimaryPushButton,
                            PushButton, SimpleCardWidget, TransparentPushButton, TransparentToolButton)

from ...core import services, tags as core_tags
from ..tasks import run_bg
from ..widgets.common import (Chip, ElidedBody, Page, caption, clear_layout, fit_combo, flow, loading,
                              section_title)
from ..widgets.tags import bus, chip_kind, set_pref

DAYS = 14
SUGGEST = 30  # 「最近常見」最多列幾個


class PrefRow(SimpleCardWidget):
    """一個已設定的標籤：類型、名稱、最近幾則，改成另一種或移除。"""

    def __init__(self, p: dict, n: int | None, page: "TagsPage"):
        super().__init__()
        kind, tag, pref = p["kind"], p["tag"], p["pref"]
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 8, 8, 8)
        h.setSpacing(12)
        type_chip = Chip(core_tags.KINDS.get(kind, kind))
        h.addWidget(type_chip)
        h.addWidget(ElidedBody(tag, bold=True))
        if n is not None:
            h.addWidget(caption(f"最近 {DAYS} 天 {n} 則" if n else f"最近 {DAYS} 天沒有相關新聞", wrap=False))
        h.addStretch(1)
        other = core_tags.MUTE if pref == core_tags.FOLLOW else core_tags.FOLLOW
        sw = TransparentPushButton(FI.HIDE if other == core_tags.MUTE else FI.HEART,
                                   "改成不感興趣" if other == core_tags.MUTE else "改成關注")
        sw.clicked.connect(lambda: set_pref(kind, tag, other, page))
        h.addWidget(sw)
        look = TransparentToolButton(FI.FILTER)
        look.setToolTip(f"看所有「{tag}」的新聞")
        look.clicked.connect(lambda: bus.filter.emit(kind, tag))
        h.addWidget(look)
        rm = TransparentToolButton(FI.DELETE)
        rm.setToolTip("移除")
        rm.clicked.connect(lambda: set_pref(kind, tag, None, page))
        h.addWidget(rm)


class TagsPage(Page):
    def __init__(self, parent=None):
        super().__init__("標籤", "tagsPage", parent, max_width=900)
        self._stats: dict | None = None
        self._busy = False

        L = self.bodyLayout
        # 自己輸入
        add = QWidget()
        h = QHBoxLayout(add)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.kindBox = ComboBox()
        for k in ("keyword", "category", "source"):
            self.kindBox.addItem(core_tags.KINDS[k], userData=k)
        fit_combo(self.kindBox, 90)
        h.addWidget(self.kindBox)
        self.edit = LineEdit()
        self.edit.setPlaceholderText("例如：台積電、颱風、某家媒體")
        self.edit.setClearButtonEnabled(True)
        self.edit.returnPressed.connect(lambda: self._add(core_tags.FOLLOW))
        h.addWidget(self.edit, 1)
        fol = PrimaryPushButton(FI.HEART, "關注")
        fol.clicked.connect(lambda: self._add(core_tags.FOLLOW))
        h.addWidget(fol)
        mute = PushButton(FI.HIDE, "不感興趣")
        mute.clicked.connect(lambda: self._add(core_tags.MUTE))
        h.addWidget(mute)
        L.addWidget(add)

        self.content = QWidget()
        self.cv = QVBoxLayout(self.content)
        self.cv.setContentsMargins(0, 0, 0, 0)
        self.cv.setSpacing(6)
        L.addWidget(self.content)
        bus.changed.connect(self._changed)

    def _add(self, pref: str) -> None:
        tag = self.edit.text().strip()
        if not tag:
            self.edit.setFocus()
            return
        kind = self.kindBox.currentData()
        if kind == "category" and tag not in services.CATEGORIES:
            InfoBar.warning("沒有這個分類", "分類有：" + "、".join(services.CATEGORIES), duration=5000,
                            position=InfoBarPosition.TOP_RIGHT, parent=self.window())
            return
        self.edit.clear()
        set_pref(kind, tag, pref, self)

    # ---------- 載入 ----------

    def reload(self) -> None:
        """切到這頁時：先用記憶體裡的偏好馬上畫，再到背景算最近的數字。"""
        self._render()
        if self._busy:
            return
        self._busy = True

        def done(st):
            self._busy = False
            self._stats = st
            self._render()

        def fail(_e):
            self._busy = False

        run_bg(lambda: services.tag_stats(DAYS), done, fail, owner=self)

    def _changed(self) -> None:
        if self.isVisible():
            self.reload()
        else:
            self._stats = None

    def _render(self) -> None:
        prefs = core_tags.list_prefs()
        st = self._stats
        sb = self.scroll.verticalScrollBar()
        pos = sb.value()
        clear_layout(self.cv)
        L = self.cv
        follow = [p for p in prefs if p["pref"] == core_tags.FOLLOW]
        mute = [p for p in prefs if p["pref"] == core_tags.MUTE]

        def rows(items: list[dict]):
            for p in items:
                n = st["matched"].get((p["kind"], p["tag"]), 0) if st else None
                L.addWidget(PrefRow(p, n, self))

        L.addWidget(section_title("關注", f"{len(follow)} 個" if follow else ""))
        if follow:
            rows(follow)
        else:
            L.addWidget(caption("還沒有關注的標籤"))
        L.addWidget(section_title("不感興趣", f"{len(mute)} 個" if mute else ""))
        if mute:
            rows(mute)
        else:
            L.addWidget(caption("還沒有不感興趣的標籤"))

        L.addWidget(section_title("最近常見的標籤", f"最近 {DAYS} 天"))
        if st is None:
            L.addWidget(loading())
        else:
            set_keys = {(p["kind"], p["tag"]) for p in prefs}
            top = [(k, n) for k, n in st["counts"].most_common()
                   if k not in set_keys and k[0] != "source" and k[1] != "其他"][:SUGGEST]
            if top:
                L.addWidget(flow([Chip(f"{tag}  {n}", chip_kind(kind, tag), tag=(kind, tag))
                                  for (kind, tag), n in top]))
            else:
                L.addWidget(caption("最近還沒有新聞"))
        sb.setValue(pos)
