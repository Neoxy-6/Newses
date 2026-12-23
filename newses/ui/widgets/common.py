"""共用的小元件：分數條、標籤、字卡格線、頁面骨架、文字。"""
from __future__ import annotations

import math
import time
from collections import OrderedDict

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QTextLayout, QTextOption
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLayout, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (BodyLabel, CaptionLabel, FlowLayout, ScrollArea, StrongBodyLabel, TitleLabel,
                            isDarkTheme, qconfig, setFont, themeColor)
from qfluentwidgets.components.date_time.picker_base import DigitFormatter, PickerBase, PickerPanel


def tc(light: str, dark: str) -> QColor:
    """依目前深淺色挑顏色。"""
    return QColor(dark if isDarkTheme() else light)


SECONDARY = ("#5C5C5C", "#C5C5C5")
ERROR = ("#C42B1C", "#FF99A4")
HOT = ("#CA5010", "#FF9C5B")       # Windows 橘
CRED = ("#107C10", "#6CCB5F")      # Windows 綠
WARN = ("#9D5D00", "#FCE100")
NEWS = ("#005FB8", "#60CDFF")
# 其他來源類型的標籤：(淺色字, 深色字, 淺色底)
KIND_COLORS = {
    "official": ("#6B2FA0", "#D0B0FF", "#F0E6FA"),
    "blog": ("#0E6A0E", "#7FD67F", "#DFF3DF"),
    "research": ("#99255F", "#FFA6CF", "#FBE4EF"),
}


def notice(text: str) -> str:
    """跳出來的提示（右上角提示、系統匣通知）不用句號：句中的句號換成逗號，結尾的拿掉。"""
    text = (text or "").strip().rstrip("。")
    return text.replace("。", "，")


def _text_width(lb, text: str) -> int:
    return max((lb.fontMetrics().horizontalAdvance(t) for t in (text or "").split("\n")), default=0) + 2


def wrap_px(text: str, lb, width: int, max_lines: int = 3) -> str:
    """把文字依像素寬度斷行；超過 max_lines 行的部分用「…」。"""
    lines: list[str] = []
    for para in (text or "").split("\n"):
        raw = para.encode("utf-16-le")
        tl = QTextLayout(para, lb.font())
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        tl.setTextOption(opt)
        tl.beginLayout()
        while (ln := tl.createLine()).isValid():
            ln.setLineWidth(width)
            i, n = ln.textStart() * 2, ln.textLength() * 2     # Qt 以 UTF-16 計算位置
            lines.append(raw[i:i + n].decode("utf-16-le").rstrip())
        tl.endLayout()
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lb.fontMetrics().elidedText(lines[-1] + "……", Qt.TextElideMode.ElideRight, width)
    return "\n".join(lines)


def short(text: str, n: int = 24) -> str:
    """對話框標題、按鈕裡的名稱：太長就截斷，不讓視窗被撐寬。"""
    return text if len(text) <= n else text[: n - 1] + "…"


def _plain_infobar() -> None:
    """所有 InfoBar 的文字都經過 notice()，包含錯誤訊息這類動態文字。"""
    from qfluentwidgets import InfoBar

    if getattr(InfoBar, "_newses_plain", False):
        return
    orig = InfoBar.new.__func__

    def new(cls, icon, title, content, *a, **k):
        return orig(cls, icon, notice(title), notice(content), *a, **k)

    def adjust(self):
        """依實際像素寬度換行。原本用字數估，視窗小、文字長時提示會比視窗還寬，圖示和關閉鈕被切掉。"""
        room = min((self.parent().width() if self.parent() else 900) - 48, 680) - 116
        for i in range(self.widgetLayout.count()):
            it = self.widgetLayout.itemAt(i)
            room -= it.sizeHint().width() + self.widgetLayout.spacing()
        room = max(room, 160)
        for lb in (self.titleLabel, self.contentLabel):
            lb.ensurePolished()
        tw = _text_width(self.titleLabel, self.title)
        cw = _text_width(self.contentLabel, self.content)
        if tw + cw > room and self.content:
            tw = min(tw, max(int(room * 0.4), room - cw))
        self.titleLabel.setText(wrap_px(self.title, self.titleLabel, min(tw, room)))
        self.contentLabel.setText(wrap_px(self.content, self.contentLabel, max(room - tw, 80), max_lines=5))
        self.adjustSize()

    add = InfoBar.addWidget

    def add_widget(self, widget, stretch=0):
        """提示顯示後才加按鈕（復原…）會變寬：重算位置，不然右邊的按鈕會超出視窗。"""
        from qfluentwidgets import InfoBarManager

        add(self, widget, stretch)
        widget.show()              # 還沒顯示的元件不算進大小
        self._adjustText()
        self.layout().activate()
        self.adjustSize()
        ani = self.property("slideAni")
        if ani:
            m = InfoBarManager.make(self.position)
            ani.stop()
            ani.setStartValue(m._slideStartPos(self))
            ani.setEndValue(m._pos(self))
            ani.start()

    InfoBar.new = classmethod(new)
    InfoBar.addWidget = add_widget
    InfoBar._adjustText = adjust
    InfoBar._newses_plain = True


_plain_infobar()


class PaintCache:
    """畫過的內容存成圖片重複用。捲動時每一格都要重畫畫面上所有字卡，重排文字和畫圓角很花時間，
    內容沒變就直接貼圖。只留最近用到的，不會一直吃記憶體。"""

    MAX_BYTES = 48 * 1024 * 1024

    def __init__(self):
        self._items: OrderedDict = OrderedDict()
        self._bytes = 0

    def draw(self, widget: QWidget, key: tuple, paint) -> None:
        """key 要包含所有會影響畫面的狀態；paint(QPainter) 負責真正的繪製。"""
        dpr = widget.devicePixelRatioF()
        key = (*key, widget.width(), widget.height(), dpr, isDarkTheme())
        pm = self._items.get(key)
        if pm is None:
            pm = QPixmap(math.ceil(widget.width() * dpr), math.ceil(widget.height() * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setFont(widget.font())
            paint(p)
            p.end()
            self._items[key] = pm
            self._bytes += pm.width() * pm.height() * 4
            while self._bytes > self.MAX_BYTES and len(self._items) > 1:
                _, old = self._items.popitem(last=False)
                self._bytes -= old.width() * old.height() * 4
        else:
            self._items.move_to_end(key)
        p = QPainter(widget)
        p.drawPixmap(0, 0, pm)
        p.end()


paint_cache = PaintCache()


class WheelScroller(QObject):
    """滑鼠滾輪捲動：更新頻率跟著螢幕，位置依實際經過的時間計算，電腦忙的時候也不會變慢。
    qfluentwidgets 內建的固定每秒 60 格，在高更新率螢幕上看起來會卡。"""

    STEP = 1.35      # 滾輪一格（120）捲動的像素倍數
    TAU = 0.065      # 每過這麼久（秒），剩下的距離約剩三分之一
    MAX_HZ = 144

    def __init__(self, area):
        super().__init__(area)
        self.area = area
        self.bar = area.verticalScrollBar()
        self.pos = self.target = self.last = 0.0
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        area.viewport().installEventFilter(self)

    def eventFilter(self, _obj, e) -> bool:
        if e.type() != QEvent.Type.Wheel:
            return False
        d = e.angleDelta().y()
        # 觸控板會送很細的位移，本來就順，交給原本的處理；Ctrl、Shift 也不攔
        if not d or d % 120 or e.modifiers() != Qt.KeyboardModifier.NoModifier:
            self.timer.stop()
            return False
        if not self.timer.isActive():
            self.pos = self.target = float(self.bar.value())
            self.last = time.perf_counter()
            self.timer.start(int(1000 / min(max(self._screen_hz(), 60), self.MAX_HZ)))
        self.target = min(max(self.target - d * self.STEP, self.bar.minimum()), self.bar.maximum())
        e.accept()
        return True

    def _screen_hz(self) -> float:
        return self.area.screen().refreshRate() or 60

    def _tick(self) -> None:
        if abs(self.bar.value() - self.pos) > 1.5:  # 使用者拖了捲軸，或內容變短：以目前的位置為準
            self.timer.stop()
            return
        now = time.perf_counter()
        self.pos += (self.target - self.pos) * (1 - math.exp(-(now - self.last) / self.TAU))
        self.last = now
        if abs(self.target - self.pos) < 0.5:
            self.pos = self.target
            self.timer.stop()
        self.bar.setValue(round(self.pos))


class KeyFocus:
    """可以點的自畫元件共用：Tab 移到時畫 Windows 的焦點框（滑鼠點的不畫），Enter、空白鍵等於點一下。
    和原生清單一樣，滑過時只變底色，不換成手形游標。"""

    _key_focus = False

    def activate(self) -> None:
        raise NotImplementedError

    def focusInEvent(self, e) -> None:
        self._key_focus = e.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e) -> None:
        self._key_focus = False
        super().focusOutEvent(e)
        self.update()

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activate()
        else:
            super().keyPressEvent(e)

    def paint_focus(self, radius: float = 5) -> None:
        if not self._key_focus:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(tc("#1A1A1A", "#FFFFFF"), 2))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), radius, radius)


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if w := item.widget():
            w.deleteLater()
        elif item.layout():
            clear_layout(item.layout())


# ---------------- 文字 ----------------

def body(text: str = "", *, selectable: bool = False, secondary: bool = False, wrap: bool = True,
         size: int | None = None, bold: bool = False) -> BodyLabel:
    lb = BodyLabel(text)
    lb.setWordWrap(wrap)
    if size or bold:
        setFont(lb, size or 14, QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    if secondary:
        lb.setTextColor(QColor(SECONDARY[0]), QColor(SECONDARY[1]))
    if selectable:
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lb.setCursor(Qt.CursorShape.IBeamCursor)
    return lb


def caption(text: str = "", *, error: bool = False, selectable: bool = False, wrap: bool = True) -> CaptionLabel:
    lb = CaptionLabel(text)
    lb.setWordWrap(wrap)
    c = ERROR if error else SECONDARY
    lb.setTextColor(QColor(c[0]), QColor(c[1]))
    if selectable:
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lb


class _Elide:
    """單行文字：放不下時結尾變成「…」，滑過看得到全文；不會把整頁撐寬。"""

    _full = ""

    def setText(self, text: str) -> None:
        self._full = text
        self.updateGeometry()
        self._fit()

    def _fit(self) -> None:
        fm = self.fontMetrics()
        cut = fm.horizontalAdvance(self._full) > self.width()
        shown = fm.elidedText(self._full, Qt.TextElideMode.ElideRight, self.width()) if cut else self._full
        if self.text() != shown:
            super().setText(shown)
        self.setToolTip(self._full if cut else "")

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 2, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(min(48, self.sizeHint().width()), super().minimumSizeHint().height())


class ElidedBody(_Elide, BodyLabel):
    def __init__(self, text: str = "", bold: bool = False):
        super().__init__()
        if bold:
            setFont(self, 14, QFont.Weight.DemiBold)
        self.setText(text)


class ElidedCaption(_Elide, CaptionLabel):
    def __init__(self, text: str = ""):
        super().__init__()
        self.setTextColor(QColor(SECONDARY[0]), QColor(SECONDARY[1]))
        self.setText(text)


def set_caption_error(lb: CaptionLabel, error: bool) -> None:
    c = ERROR if error else SECONDARY
    lb.setTextColor(QColor(c[0]), QColor(c[1]))


def section_title(text: str, note: str = "") -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 18, 0, 4)
    h.setSpacing(10)
    t = StrongBodyLabel(text)
    setFont(t, 18, QFont.Weight.DemiBold)
    h.addWidget(t)
    if note:
        n = caption(note, wrap=False)
        n.setContentsMargins(0, 0, 0, 3)     # 和標題的字底對齊
        h.addWidget(n, 0, Qt.AlignmentFlag.AlignBottom)
    h.addStretch(1)
    return w


def bullets(items: list[str], *, selectable: bool = False, secondary: bool = False, rich: bool = False,
            spacing: int = 4) -> QWidget:
    """條列。整個清單是一個文字元件（用表格排出圓點和縮排），比每行兩個元件快很多：
    新聞頁一次要畫上百張字卡，每個文字元件都要套一次樣式。rich：項目已經是 HTML。"""
    import html as _html

    dot = SECONDARY[1] if isDarkTheme() else SECONDARY[0]
    rows = "".join(
        f'<tr><td style="color:{dot};padding-right:8px;padding-bottom:{spacing}px">•</td>'
        f'<td style="padding-bottom:{spacing}px">{it if rich else _html.escape(it)}</td></tr>'
        for it in items
    )
    lb = body(f'<table cellspacing="0" cellpadding="0">{rows}</table>', selectable=selectable, secondary=secondary)
    lb.setTextFormat(Qt.TextFormat.RichText)
    return lb


# ---------------- 標籤 ----------------

CHIP_H = 22


def chip_font(base: QFont) -> QFont:
    f = QFont(base)
    f.setPixelSize(12)
    return f


def chip_text(text: str, kind: str) -> str:
    return "★ " + text if kind == "follow" else text


def chip_width(fm, text: str, kind: str = "neutral") -> int:
    return fm.horizontalAdvance(chip_text(text, kind)) + 16


def paint_chip(p: QPainter, rect: QRectF, text: str, kind: str = "neutral", hover: bool = False) -> None:
    """標籤的外觀。kind：neutral 分類/關鍵字、news 藍、forum 黃、official 紫、blog 綠、research 粉紅、error 紅、accent 強調色、
    follow 已關注（強調色＋星號）、mute 不感興趣（灰、刪除線）。"""
    dark = isDarkTheme()
    if kind == "forum":
        bg, fg = (QColor(252, 225, 0, 40), tc(*WARN)) if dark else (QColor("#FFF4CE"), tc(*WARN))
    elif kind == "news":
        bg, fg = (QColor(96, 205, 255, 40), tc(*NEWS)) if dark else (QColor("#DDEBF9"), tc(*NEWS))
    elif kind in KIND_COLORS:
        light, dark_fg, light_bg = KIND_COLORS[kind]
        fg = tc(light, dark_fg)
        bg = QColor(light_bg)
        if dark:
            bg = QColor(dark_fg)
            bg.setAlpha(40)
    elif kind == "error":
        bg, fg = (QColor(255, 153, 164, 40), tc(*ERROR)) if dark else (QColor("#FDE7E9"), tc(*ERROR))
    elif kind in ("accent", "follow"):
        c = themeColor()
        bg, fg = QColor(c.red(), c.green(), c.blue(), 60 if hover else 40), c
    elif kind == "mute":
        bg = QColor(255, 255, 255, 10) if dark else QColor(0, 0, 0, 8)
        fg = tc(*SECONDARY)
    else:
        bg = QColor(255, 255, 255, 18) if dark else QColor(0, 0, 0, 12)
        fg = tc("#1A1A1A", "#FFFFFF")
    if hover and kind not in ("accent", "follow"):
        bg = QColor(bg)
        bg.setAlpha(min(255, bg.alpha() + (24 if dark else 14)))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
    f = chip_font(p.font())
    f.setStrikeOut(kind == "mute")
    p.setFont(f)
    p.setPen(fg)
    text = chip_text(text, kind)
    fm = p.fontMetrics()
    if fm.horizontalAdvance(text) > rect.width() - 14:
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width() - 14))
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


class Chip(KeyFocus, QWidget):
    """小標籤：分類、來源類型、關鍵字。
    給 tag=(kind, 文字) 的話可以點：跳出關注／不感興趣選單。"""

    MAX_W = 300     # 再長就截斷

    def __init__(self, text: str, kind: str = "neutral", parent=None, tag: tuple[str, str] | None = None):
        super().__init__(parent)
        self.text, self.kind, self.tag = text, kind, tag
        self._hover = False
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if tag:
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self.setAccessibleName(f"標籤 {text}")
            self.setToolTip("關注、不感興趣…")
        qconfig.themeChanged.connect(self.update)

    def sizeHint(self) -> QSize:
        from PySide6.QtGui import QFontMetrics

        return QSize(min(chip_width(QFontMetrics(chip_font(self.font())), self.text, self.kind), self.MAX_W), CHIP_H)

    def set_kind(self, kind: str) -> None:
        self.kind = kind
        self.updateGeometry()
        self.update()

    def enterEvent(self, e) -> None:
        self._hover = bool(self.tag)
        self.update()

    def leaveEvent(self, e) -> None:
        self._hover = False
        self.update()

    def activate(self) -> None:
        if self.tag:
            from .tags import show_tag_menu

            show_tag_menu(*self.tag, self, self.mapToGlobal(self.rect().bottomLeft()))

    def mousePressEvent(self, e) -> None:
        if self.tag and e.button() == Qt.MouseButton.LeftButton:
            e.accept()      # 不要讓外面的字卡當成「打開新聞」
        else:
            super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if self.tag and e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.activate()
            e.accept()
        else:
            super().mouseReleaseEvent(e)

    def paintEvent(self, _e) -> None:
        paint_cache.draw(self, ("chip", self.text, self.kind, self._hover, themeColor().rgba()),
                         lambda p: paint_chip(p, QRectF(self.rect()), self.text, self.kind, self._hover))
        self.paint_focus(4)


class CheckTag(QWidget):
    """評分檢核項目：✓ 具名消息來源 / ! 只有匿名消息"""

    def __init__(self, text: str, good: bool, parent=None):
        super().__init__(parent)
        self.text, self.good = text, good
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        qconfig.themeChanged.connect(self.update)

    def _font(self):
        f = self.font()
        f.setPixelSize(12)
        return f

    def sizeHint(self) -> QSize:
        from PySide6.QtGui import QFontMetrics

        return QSize(QFontMetrics(self._font()).horizontalAdvance(self.text) + 32, 24)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = isDarkTheme()
        p.setPen(QColor(255, 255, 255, 24) if dark else QColor(0, 0, 0, 22))
        p.setBrush(QColor(255, 255, 255, 10) if dark else QColor(255, 255, 255, 180))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        f = self._font()
        f.setBold(True)
        p.setFont(f)
        p.setPen(tc(*(CRED if self.good else WARN)) if self.good or not dark else QColor("#FCE100"))
        p.drawText(QRectF(8, 0, 14, self.height()), Qt.AlignmentFlag.AlignVCenter, "✓" if self.good else "!")
        p.setFont(self._font())
        p.setPen(tc("#1A1A1A", "#FFFFFF"))
        p.drawText(QRectF(22, 0, self.width() - 26, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text)


class _FlowBox(QWidget):
    """自動換行的一排元件。高度依實際寬度算好，視窗變窄多出一排時最後一排不會被切掉。"""

    def _fit(self) -> None:
        h = self.layout().heightForWidth(self.width()) if self.layout() else 0
        if h > 0 and h != self.minimumHeight():
            self.setMinimumHeight(h)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def event(self, e) -> bool:
        r = super().event(e)
        if e.type() == QEvent.Type.LayoutRequest:   # 標籤變寬變窄（例如加上星號）
            self._fit()
        return r


def flow(widgets: list[QWidget], spacing: int = 6) -> QWidget:
    w = _FlowBox()
    lay = FlowLayout(w, needAni=False)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setHorizontalSpacing(spacing)
    lay.setVerticalSpacing(spacing)
    for x in widgets:
        lay.addWidget(x)
    return w


# ---------------- 版面 ----------------

class CardGrid(QWidget):
    """字卡格線：依視窗寬度自動決定一排幾張，同一排一樣高。"""

    def __init__(self, min_card_width: int = 300, parent=None):
        super().__init__(parent)
        self.min_w = min_card_width
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(12)
        self.cards: list[QWidget] = []
        self.cols = 0

    def add_cards(self, cards: list[QWidget]) -> None:
        """接在後面加字卡（分批建立時用），不重排已經放好的。"""
        cols = self.cols or max(1, ((self.width() or 900) + 12) // (self.min_w + 12))
        start = len(self.cards)
        self.cards.extend(cards)
        if not self.cols:
            self._relayout()
            return
        for i, c in enumerate(cards, start):
            self.grid.addWidget(c, i // cols, i % cols)

    def set_cards(self, cards: list[QWidget]) -> None:
        for c in self.cards:
            self.grid.removeWidget(c)
            c.deleteLater()
        self.cards = cards
        self.cols = 0
        self._relayout()

    def _relayout(self) -> None:
        w = self.width() or 900
        cols = max(1, (w + 12) // (self.min_w + 12))
        if cols == self.cols:
            return
        self.cols = cols
        for c in self.cards:
            self.grid.removeWidget(c)
        for i, c in enumerate(self.cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for i in range(8):
            self.grid.setColumnStretch(i, 1 if i < cols else 0)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._relayout()


class Page(QWidget):
    """頁面骨架：上方標題列（標題 + 右側工具），下方可捲動的內容。"""

    def __init__(self, title: str, object_name: str, parent=None, max_width: int | None = None,
                 center: bool = False):
        super().__init__(parent)
        self.setObjectName(object_name)
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.outer.setSpacing(0)

        self.header = QWidget()
        self.headerLayout = QHBoxLayout(self.header)
        self.headerLayout.setContentsMargins(36, 20, 36, 12)
        self.headerLayout.setSpacing(8)
        self.titleLabel = TitleLabel(title)
        self.headerLayout.addWidget(self.titleLabel)
        self.headerLayout.addStretch(1)
        self.outer.addWidget(self.header)

        self.scroll = ScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.enableTransparentBackground()
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body.setObjectName("pageBody")
        self.body.setStyleSheet("#pageBody{background:transparent}")
        wrap = QHBoxLayout(self.body)
        wrap.setContentsMargins(36, 0, 36, 36)
        inner = QWidget()
        if max_width:
            inner.setMaximumWidth(max_width)
        self.bodyLayout = QVBoxLayout(inner)
        self.bodyLayout.setContentsMargins(0, 0, 0, 0)
        self.bodyLayout.setSpacing(8)
        self.bodyLayout.setAlignment(Qt.AlignmentFlag.AlignTop)
        if center:
            wrap.addStretch(1)
            wrap.addWidget(inner, 100)
            wrap.addStretch(1)
        else:
            wrap.addWidget(inner, 1)
            if max_width:
                wrap.addStretch(0)
        self.scroll.setWidget(self.body)
        self.wheel = WheelScroller(self.scroll)
        self.outer.addWidget(self.scroll, 1)

    def add_header_widget(self, w: QWidget) -> None:
        self.headerLayout.addWidget(w)


def empty_state(icon, text: str, button: QWidget | None = None) -> QWidget:
    from qfluentwidgets import IconWidget

    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 80, 0, 0)
    v.setSpacing(12)
    v.setAlignment(Qt.AlignmentFlag.AlignTop)
    ic = IconWidget(icon)
    ic.setFixedSize(40, 40)
    v.addWidget(ic, 0, Qt.AlignmentFlag.AlignHCenter)
    # 文字佔滿整個寬度再置中。用 addWidget 的對齊參數置中的話，寬度剛好等於文字寬，
    # 螢幕縮放 125%、150% 時差不到 1 像素就會換行，第二行被切掉。
    lb = body(text, secondary=True)
    lb.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    v.addWidget(lb)
    if button:
        v.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
    return w


def loading() -> QWidget:
    from qfluentwidgets import IndeterminateProgressRing

    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 80, 0, 0)
    ring = IndeterminateProgressRing()
    ring.setFixedSize(32, 32)
    v.addWidget(ring, 0, Qt.AlignmentFlag.AlignHCenter)
    return w


def label_pair(text: str, widget: QWidget) -> QWidget:
    """篩選列用：「分類 [下拉選單]」"""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    h.addWidget(body(text, wrap=False))
    h.addWidget(widget)
    return w



# ---------------- 提示列 ----------------

_BAR_BG = {
    "info": ("#F6F6F6", "#2B2B2B"),
    "success": ("#DFF6DD", "#393D1B"),
    "warning": ("#FFF4CE", "#433519"),
    "error": ("#FDE7E9", "#442726"),
}


class MessageBar(QFrame):
    """和 Windows 11 InfoBar 一樣的提示列，固定在版面裡（不浮動、不自動消失）。"""

    closed = Signal()

    def __init__(self, severity: str, title: str = "", text: str = "", parent=None, closable: bool = False):
        from qfluentwidgets import FluentIcon, IconWidget, InfoBarIcon, TransparentToolButton

        super().__init__(parent)
        self.severity = severity
        icon = {"info": InfoBarIcon.INFORMATION, "success": InfoBarIcon.SUCCESS,
                "warning": InfoBarIcon.WARNING, "error": InfoBarIcon.ERROR}[severity]
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 10, 12, 10)
        h.setSpacing(12)
        ic = IconWidget(icon)
        ic.setFixedSize(16, 16)
        h.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        if title:
            col.addWidget(body(title, bold=True))
        if text:
            col.addWidget(body(text, selectable=True))
        h.addLayout(col, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        h.addLayout(self.actions)
        if closable:
            x = TransparentToolButton(FluentIcon.CLOSE)
            x.setFixedSize(32, 32)
            x.setIconSize(QSize(12, 12))
            x.setToolTip("關閉")
            x.setAccessibleName("關閉提醒")
            x.clicked.connect(self.close)
            h.addWidget(x)
        qconfig.themeChanged.connect(self.update)

    def closeEvent(self, e) -> None:
        self.hide()
        self.closed.emit()
        self.deleteLater()
        e.ignore()

    def addWidget(self, w: QWidget) -> None:
        self.actions.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(tc(*_BAR_BG[self.severity]))
        p.setPen(QColor(255, 255, 255, 20) if isDarkTheme() else QColor(0, 0, 0, 15))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)


# ---------------- 時間選擇器 ----------------

_panel_exec = PickerPanel.exec


def _fit_panel_exec(self, pos, ani=True):
    """Qt 會把彈出視窗撐到至少 200 px 寬；欄位少的時候清單置中、選取框卻固定在最左邊，
    兩個就疊在一起。先把視窗縮到剛好包住清單。"""
    if not self.isVisible():
        self.resize(self.sizeHint())
    return _panel_exec(self, pos, ani)


PickerPanel.exec = _fit_panel_exec


def time_picker(h: int = 8, m: int = 0) -> "TimeBox":
    return TimeBox(h, m)


class _DigitPicker(PickerBase):
    """只有一欄的捲動選擇框（Windows 11 樣式），顯示兩位數。"""
    valueChanged = Signal(int)

    def __init__(self, name: str, count: int, parent=None):
        super().__init__(parent)

        class TwoDigits(DigitFormatter):
            def encode(self, value):
                return f"{int(value):02d}"

        self.addColumn(name, range(count), 64, formatter=TwoDigits())
        self.columns[0].setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._v = 0

    def setNumber(self, v: int) -> None:
        self._v = v
        self.setColumnValue(0, v)

    def number(self) -> int:
        return self._v

    def panelInitialValue(self):
        return [self.encodeValue(0, self._v)]

    def _onConfirmed(self, value: list):
        super()._onConfirmed(value)
        v = int(self.decodeValue(0, value[0]))
        if v != self._v:
            self._v = v
            self.valueChanged.emit(v)


class TimeBox(QWidget):
    """24 小時制時間：「08」「:」「00」兩個分開的框。"""
    timeChanged = Signal(QTime)

    def __init__(self, h: int = 8, m: int = 0, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.hour = _DigitPicker("時", 24, self)
        self.minute = _DigitPicker("分", 60, self)
        self.colon = BodyLabel(":", self)
        lay.addWidget(self.hour)
        lay.addWidget(self.colon)
        lay.addWidget(self.minute)
        self.setTime(QTime(h, m))
        self.hour.valueChanged.connect(lambda _v: self.timeChanged.emit(self.time))
        self.minute.valueChanged.connect(lambda _v: self.timeChanged.emit(self.time))

    def setTime(self, t: QTime) -> None:
        self.hour.setNumber(t.hour())
        self.minute.setNumber(t.minute())

    @property
    def time(self) -> QTime:
        return QTime(self.hour.number(), self.minute.number())

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.EnabledChange:
            self.colon.setEnabled(self.isEnabled())


def fit_combo(c, min_width: int = 0) -> None:
    """下拉選單寬度依最長的選項，文字和箭頭都不會被切掉。"""
    fm = c.fontMetrics()
    texts = [c.itemText(i) for i in range(c.count())] or [""]
    c.setFixedWidth(max(min_width, max(fm.horizontalAdvance(t) for t in texts) + 52))
