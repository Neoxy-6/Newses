"""報紙版面的零件：明體字、自動調整大小的標題、照片、直欄（欄線、等高、補位）、報頭、版名。

digest.py 用這些零件排今日統整。直欄自己算每一塊的位置，視窗變窄時欄數跟著減少。
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from itertools import product

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QImage, QImageReader, QPainter, QPixmap, QTextLayout, QTextOption
from PySide6.QtWidgets import QSizePolicy, QWidget
from qfluentwidgets import BodyLabel, qconfig, themeColor

from .common import SECONDARY, tc

PAPER = ("#FAF8F3", "#292827")     # 紙
INK = ("#1A1918", "#F1EFEA")       # 墨
LINE = ("#CFCBC2", "#4B4944")      # 欄線
PAD = 8                            # 每一塊左右留的邊：滑過的底色才不會貼著字

Weight = QFont.Weight


@lru_cache(maxsize=1)
def _families() -> tuple[str, ...]:
    """Windows 11 內建的思源宋體；沒有的電腦用介面原本的字型（細明體放大很醜，不用）。"""
    have = set(QFontDatabase.families())
    for name in ("Noto Serif TC", "Noto Serif CJK TC", "Source Han Serif TC"):
        if name in have:
            return name, "Microsoft JhengHei UI"
    return "Segoe UI", "Microsoft JhengHei UI"


def serif(px: int, weight=Weight.Normal) -> QFont:
    f = QFont()
    f.setFamilies(list(_families()))
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


def text(t: str, px: int = 15, *, bold: bool = False, gray: bool = False, rich: bool = False,
         selectable: bool = False) -> BodyLabel:
    """內文：明體、左右對齊。有空格的文字（夾英文）靠左就好，不然空格會被拉得很開。"""
    lb = BodyLabel(t)
    lb.setFont(serif(px, Weight.Bold if bold else Weight.Medium))
    lb.setWordWrap(True)
    side = Qt.AlignmentFlag.AlignLeft if re.search(r"\S \S", re.sub(r"<[^>]*>", "", t)) else Qt.AlignmentFlag.AlignJustify
    lb.setAlignment(side | Qt.AlignmentFlag.AlignTop)
    lb.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    c = SECONDARY if gray else INK
    lb.setTextColor(QColor(c[0]), QColor(c[1]))
    if selectable:
        lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lb.setCursor(Qt.CursorShape.IBeamCursor)
    return lb


_CJK = r"[\u3400-\u9fff」』）》？！]"
_SPLIT = re.compile(rf"(?<={_CJK})[ \u3000]+(?=[「『（《\u3400-\u9fff])")


def split_title(title: str) -> tuple[str, str]:
    """「美國通過法案 中企受衝擊」→ 主標、副標。中文和英數字之間的空格不算。"""
    parts = _SPLIT.split(title.strip(), maxsplit=1)
    if len(parts) == 2 and len(parts[0]) >= 5 and len(parts[1]) >= 4:
        return parts[0], parts[1]
    return title.strip(), ""


class Headline(QWidget):
    """標題。給 min_px 時，在範圍內挑能排成一行的最大字；排不成一行就用 min_px 換行。
    換行時讓每一行差不多長，不會最後一行只剩一個字。"""

    def __init__(self, t: str, px: int, min_px: int | None = None, weight=Weight.Black, center: bool = False,
                 color: tuple[str, str] = INK, parent=None):
        super().__init__(parent)
        self.t, self.px, self.min_px, self.weight, self.center, self.color = t, px, min_px or px, weight, center, color
        self._fits: dict[int, tuple[QFont, list[str]]] = {}
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setAccessibleName(t)
        qconfig.themeChanged.connect(self.update)

    def _break(self, font: QFont, w: float) -> list[str]:
        raw = self.t.encode("utf-16-le")
        tl = QTextLayout(self.t, font)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        tl.setTextOption(opt)
        out = []
        tl.beginLayout()
        while (ln := tl.createLine()).isValid():
            ln.setLineWidth(max(w, 20))
            i, n = ln.textStart() * 2, ln.textLength() * 2     # Qt 以 UTF-16 計算位置
            out.append(raw[i:i + n].decode("utf-16-le").strip())
        tl.endLayout()
        return out or [""]

    def _natural_cut(self, font: QFont, w: float) -> int:
        """排兩行時，優先在空格、逗號的地方換行，不把詞拆開；兩行都放得下才行。"""
        fm = QFontMetricsF(font)
        ok = [m.end() for m in re.finditer(r"[ \u3000，、：；！？]", self.t)
              if fm.horizontalAdvance(self.t[:m.end()].strip()) <= w - 2
              and fm.horizontalAdvance(self.t[m.end():].strip()) <= w - 2 and 3 < m.end() < len(self.t) - 3]
        return min(ok, key=lambda i: abs(i - len(self.t) / 2) - (0 if self.t[i - 1].isspace() else 4), default=0)

    def _fit(self, w: int) -> tuple[QFont, list[str]]:
        if w not in self._fits:
            px = self.px
            while px > self.min_px and QFontMetricsF(serif(px, self.weight)).horizontalAdvance(self.t) > w - 2:
                px -= 1
            font = serif(px, self.weight)
            lines = self._break(font, w)
            if len(lines) == 2 and (cut := self._natural_cut(font, w)):
                lines = [self.t[:cut].strip(), self.t[cut:].strip()]
            elif len(lines) > 1:
                lo, hi = w // 2, w
                while hi - lo > 4:
                    mid = (lo + hi) // 2
                    if len(self._break(font, mid)) <= len(lines):
                        hi = mid
                    else:
                        lo = mid
                lines = self._break(font, hi)
            if len(self._fits) > 12:
                self._fits.clear()
            self._fits[w] = font, lines
        return self._fits[w]

    @staticmethod
    def _line_h(font: QFont) -> int:
        return round(font.pixelSize() * 1.32)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        font, lines = self._fit(w)
        return self._line_h(font) * len(lines) + 2

    def sizeHint(self) -> QSize:
        w = min(320, math.ceil(QFontMetricsF(serif(self.px, self.weight)).horizontalAdvance(self.t)) + 4)
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        return QSize(60, self._line_h(serif(self.min_px)))

    def paintEvent(self, _e) -> None:
        font, lines = self._fit(self.width())
        p = QPainter(self)
        p.setFont(font)
        p.setPen(tc(*self.color))
        h = self._line_h(font)
        al = Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignHCenter if self.center else Qt.AlignmentFlag.AlignLeft)
        for i, ln in enumerate(lines):
            p.drawText(QRectF(0, i * h, self.width() + 4, h), int(al | Qt.TextFlag.TextDontClip), ln)


@lru_cache(maxsize=24)
def _read(path: str, _mtime: float) -> QImage | None:
    """讀不到、太小或形狀像橫幅的圖（多半是標誌）回傳 None。"""
    r = QImageReader(path)
    r.setAutoTransform(True)
    s = r.size()
    if s.width() < 240 or s.height() < 140 or s.width() > 3.2 * s.height():
        return None
    if s.width() > 1600:
        r.setScaledSize(s.scaled(1600, 1600, Qt.AspectRatioMode.KeepAspectRatio))
    img = r.read()
    return None if img.isNull() else img


class Photo(QWidget):
    """新聞照片：填滿欄寬、方角。高度依 ratio；旁邊的欄比較高時會長高補滿。"""

    def __init__(self, img: QImage, source: str, ratio: float = 0.625, parent=None):
        super().__init__(parent)
        self._img, self.ratio = img, ratio
        self._pm: QPixmap | None = None
        self.scale = 0.0          # 存成圖片時的放大倍率；0 是照螢幕
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.setAccessibleName(f"新聞照片，來源 {source}")

    @classmethod
    def load(cls, path, source: str, ratio: float = 0.625) -> "Photo | None":
        try:
            img = _read(str(path), path.stat().st_mtime)
        except OSError:
            return None
        return cls(img, source, ratio) if img else None

    @property
    def big(self) -> bool:
        """夠清楚，可以放大當頭條照片。"""
        return self._img.width() >= 560

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        return round(w * self.ratio)

    def sizeHint(self) -> QSize:
        return QSize(240, self.heightForWidth(240))

    def minimumSizeHint(self) -> QSize:
        return QSize(80, 50)

    def paintEvent(self, _e) -> None:
        dpr = self.scale or self.devicePixelRatioF()
        want = QSize(math.ceil(self.width() * dpr), math.ceil(self.height() * dpr))
        if self._pm is None or self._pm.size() != want:      # 縮好存起來，捲動時不用每次重縮
            iw, ih = self._img.width(), self._img.height()
            k = max(want.width() / iw, want.height() / ih)
            w, h = want.width() / k, want.height() / k
            # 上下要裁時偏上，臉比較不會被切掉
            src = QRect(round((iw - w) / 2), round((ih - h) * 0.3), round(w), round(h))
            self._pm = QPixmap.fromImage(self._img.copy(src).scaled(
                want, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
        p = QPainter(self)
        p.drawPixmap(self.rect(), self._pm)
        if tc("#000000", "#FFFFFF").lightness():             # 深色模式把照片壓暗一點，不刺眼
            p.fillRect(self.rect(), QColor(0, 0, 0, 28))


class Columns(QWidget):
    """直欄。欄和欄之間畫細直線，上下兩排之間畫細橫線。

    min_w：一欄至少多寬，放不下就減少欄數。
    weights：指定各欄寬度比例（例如頭條 2、右欄 1）；放不下時改成上下排。
    flow：每一塊放哪一欄由高度決定，讓各欄盡量一樣長（各塊高度差很多時用）。
    gap：欄距；裡面的文字自己沒有留邊時要寬一點。rules：上下兩塊之間要不要細線（版名自己有粗線時不用）。
    """

    GAP, ROW = 13, 17

    def __init__(self, items: list[QWidget], min_w: int = 230, weights: list[int] | None = None, flow: bool = False,
                 max_cols: int = 4, gap: int = GAP, rules: bool = True, parent=None):
        super().__init__(parent)
        self.items, self.min_w, self.weights, self.flow, self.max_cols = items, min_w, weights, flow, max_cols
        self.gap, self.rules = gap, rules
        self._plans: dict[int, tuple] = {}
        self._lines: list[QRect] = []
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        for w in items:
            w.setParent(self)
            w.show()
        qconfig.themeChanged.connect(self.update)

    @staticmethod
    def height_of(item: QWidget, w: int) -> int:
        lay = item.layout()
        if lay is not None and lay.hasHeightForWidth():
            return lay.totalHeightForWidth(w)
        return item.heightForWidth(w) if item.hasHeightForWidth() else item.sizeHint().height()

    def _widths(self, w: int) -> list[int]:
        n = len(self.items)
        if self.weights:
            unit = (w - self.gap * (n - 1)) / sum(self.weights)
            ws = [int(unit * k) for k in self.weights]
            return ws if min(ws) >= self.min_w else [w]
        k = max(1, min(n, self.max_cols, (w + self.gap) // (self.min_w + self.gap)))
        if not self.flow:            # 不要最後一排只剩一塊：4 塊排 3 欄不如排 2 欄
            while k > 2 and n % k == 1:
                k -= 1
        return [(w - self.gap * (k - 1)) // k] * k

    def _balance(self, hs: list[int], k: int) -> tuple[int, ...]:
        """每一塊放第幾欄：最長的欄最短、各欄最平均；一樣好就照原本的順序。塊數很少，全部試一遍。"""
        if len(hs) > 8:
            bottom, out = [0] * k, []
            for h in hs:
                c = bottom.index(min(bottom))
                out.append(c)
                bottom[c] += h + self.ROW
            return tuple(out)

        def cost(plan):
            b = [0] * k
            for h, c in zip(hs, plan):
                b[c] += h + self.ROW
            return max(b), -min(b), plan

        return min(product(range(k), repeat=len(hs)), key=cost)

    def _plan(self, w: int) -> tuple[list[QRect], list[QRect], int]:
        """每一塊的位置、要畫的線、總高度。"""
        if w in self._plans:
            return self._plans[w]
        ws, rects, lines = self._widths(w), [], []
        xs = [sum(ws[:i]) + self.gap * i for i in range(len(ws))]
        if self.flow and len(ws) > 1:
            bottom = [0] * len(ws)
            hs = [self.height_of(it, ws[0]) for it in self.items]
            for it, c in zip(self.items, self._balance(hs, len(ws))):
                y = bottom[c] + (self.ROW if bottom[c] else 0)
                if bottom[c] and self.rules:
                    lines.append(QRect(xs[c] + PAD, y - self.ROW // 2 - 1, ws[c] - 2 * PAD, 1))
                h = self.height_of(it, ws[c])
                rects.append(QRect(xs[c], y, ws[c], h))
                bottom[c] = y + h
            y = max(bottom, default=0)
            lines += [QRect(x - self.gap // 2 - 1, 0, 1, y) for x, b in zip(xs[1:], bottom[1:]) if b]
        else:
            y = 0
            for r in range(0, len(self.items), len(ws)):
                row = self.items[r:r + len(ws)]
                if r:
                    lines.append(QRect(PAD, y + self.ROW // 2, w - 2 * PAD, 1))
                    y += self.ROW
                h = max(self.height_of(it, ws[i]) for i, it in enumerate(row))
                rects += [QRect(xs[i], y, ws[i], h) for i in range(len(row))]
                lines += [QRect(xs[i] - self.gap // 2 - 1, y, 1, h) for i in range(1, len(row))]
                y += h
        if len(self._plans) > 8:
            self._plans.clear()
        self._plans[w] = rects, lines, y
        return self._plans[w]

    def _place(self) -> None:
        rects, self._lines, _h = self._plan(self.width())
        for it, r in zip(self.items, rects):
            it.setGeometry(r)
        self.update()

    def event(self, e) -> bool:
        if e.type() == QEvent.Type.LayoutRequest:      # 裡面的字型或內容變了
            self._plans.clear()
            self.updateGeometry()
            self._place()
        return super().event(e)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._place()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        return self._plan(w)[2]

    def sizeHint(self) -> QSize:
        w = self.width() if self.width() > 200 else 800
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 0)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        for r in self._lines:
            p.fillRect(r, tc(*LINE))


class Rule(QWidget):
    """橫線：thin 細線；double 上粗下細的文武線。"""

    def __init__(self, double: bool = False, parent=None):
        super().__init__(parent)
        self.double = double
        self.setFixedHeight(7 if double else 1)
        qconfig.themeChanged.connect(self.update)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        w = self.width() - 2 * PAD
        if self.double:
            p.fillRect(PAD, 0, w, 3, tc(*INK))
            p.fillRect(PAD, 5, w, 1, tc(*INK))
        else:
            p.fillRect(PAD, 0, w, 1, tc(*LINE))


class SectionBar(QWidget):
    """版名：一條粗線，下面是明體粗字。"""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.name = name
        self.setFixedHeight(36)
        self.setAccessibleName(name)
        qconfig.themeChanged.connect(self.update)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(PAD, 0, self.width() - 2 * PAD, 2, tc(*INK))
        p.setFont(serif(18, Weight.Black))
        p.setPen(tc(*INK))
        p.drawText(QRectF(PAD, 4, self.width() - 2 * PAD, 30), int(Qt.AlignmentFlag.AlignVCenter), self.name)


class Tag(QWidget):
    """反白的小版名（國際、政治…）。"""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.name, self._font = name, serif(13, Weight.Bold)
        self.setFixedSize(math.ceil(QFontMetricsF(self._font).horizontalAdvance(name)) + 16, 22)
        qconfig.themeChanged.connect(self.update)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), tc(*INK))
        p.setFont(self._font)
        p.setPen(tc(*PAPER))
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self.name)


class DayBars(QWidget):
    """每天幾則的小長條圖：今天用主題色，前幾天灰色；數字直接標在上面。"""

    BAR, STEP = 26, 54

    def __init__(self, series: list, parent=None):
        super().__init__(parent)
        self.series = series
        self.setFixedHeight(78)
        self.setMinimumWidth(min(self.STEP, 28) * len(series))
        t = "、".join(f"{d} {n} 則" for d, n in series)
        self.setAccessibleName(f"每天則數：{t}")
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        f = QFont(self.font())
        f.setPixelSize(12)
        p.setFont(f)
        step = min(self.STEP, self.width() / len(self.series))
        bar = min(self.BAR, step - 8)
        top, base = 18, self.height() - 18
        most = max(n for _d, n in self.series) or 1
        for i, (day, n) in enumerate(self.series):
            now = i == len(self.series) - 1
            h = round((base - top) * n / most)
            cell = i * step
            p.fillRect(QRectF(cell + (step - bar) / 2, base - h, bar, h), themeColor() if now else tc("#A9A59C", "#77746D"))
            p.setPen(tc(*INK) if now else tc(*SECONDARY))
            p.drawText(QRectF(cell, base - h - 17, step, 16), int(Qt.AlignmentFlag.AlignCenter), str(n))
            p.drawText(QRectF(cell, base + 2, step, 16), int(Qt.AlignmentFlag.AlignCenter), day)
        p.fillRect(QRectF(0, base, step * len(self.series), 1), tc(*INK))
