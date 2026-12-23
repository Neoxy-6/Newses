"""今日統整：排成一張報紙的頭版。

報頭 → 頭條（大標、主照片）和右欄（今日提要、數字、沒有照片的重點）→ 其他重點 → 趨勢 → 其他要聞
→ 各方說法、後續發展、接下來關注。零件在 paper.py。
每一則都可以點，點了打開那則新聞。資料格式見 core/processor/digest.py；舊版（字串清單）照舊顯示成條列。
"""
from __future__ import annotations

import html
from datetime import date

from PySide6.QtCore import QCoreApplication, QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon as FI, IndeterminateProgressRing, PushButton, SimpleCardWidget, TransparentToolButton, isDarkTheme

from ...core import config
from .common import ElidedCaption, KeyFocus, bullets, caption, clear_layout, tc
from .paper import (PAD, PAPER, Columns, DayBars, Headline, Photo, Rule, SectionBar, Tag, Weight, serif, split_title,
                    text)


def _esc(t: str) -> str:
    return html.escape(t or "")


class Clickable(KeyFocus, QWidget):
    """點了打開某則新聞的區塊：滑過時淡淡的底色，像清單項目。"""

    opened = Signal(int)

    def __init__(self, story_id: int | None, parent=None):
        super().__init__(parent)
        self.story_id = story_id
        self._hover = self._down = False
        if story_id is not None:
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def enterEvent(self, e) -> None:
        self._hover = self.story_id is not None
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def activate(self) -> None:
        self.opened.emit(self.story_id)

    def mousePressEvent(self, e) -> None:
        self._down = e.button() == Qt.MouseButton.LeftButton and self.story_id is not None
        self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        self._down = False
        self.update()
        if e.button() == Qt.MouseButton.LeftButton and self.story_id is not None and self.rect().contains(e.pos()):
            self.opened.emit(self.story_id)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _e) -> None:
        if self._hover:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            # 按下時比滑過時淡一點，和 Windows 11 的清單項目一樣
            a = (8 if self._down else 15) if isDarkTheme() else (6 if self._down else 9)
            p.setBrush(QColor(255, 255, 255, a) if isDarkTheme() else QColor(0, 0, 0, a))
            p.drawRoundedRect(QRectF(self.rect()), 4, 4)
            p.end()
        self.paint_focus(4)


def has_content(d, show_forum: bool = True) -> bool:
    """有沒有東西可以排成報紙（還沒寫、舊版的條列都不算）。"""
    return isinstance(d, dict) and (any(d.get(k) for k in ("points", "trends", "sections", "lead"))
                                    or bool(show_forum and d.get("forum")))


def to_image(d: dict, day: str, width: int = 1100, scale: float = 2.0) -> QImage:
    """把今日統整整張畫成圖片（不會出現在螢幕上）。深淺色跟著目前的主題。"""
    card = DigestCard(d, day=day, room=width, printed=True)
    try:
        card.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        card.resize(width, 1000)
        card.show()
        for ph in card.findChildren(Photo):
            ph.scale = scale
        for _ in range(4):           # 套用樣式後字型會變，高度要再算到不變為止
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            h = card.v.totalHeightForWidth(width)
            if h == card.height():
                break
            card.resize(width, h)
        card.v.activate()
        img = QImage(round(width * scale), round(card.height() * scale), QImage.Format.Format_RGB32)
        img.setDevicePixelRatio(scale)
        img.fill(tc(*PAPER))
        card.render(img)
        return img
    finally:
        card.hide()
        card.deleteLater()


class DigestCard(SimpleCardWidget):
    refresh = Signal()
    opened = Signal(int)

    def __init__(self, points, parent=None, show_forum: bool = True, day: str = "",
                 room: int = 0, printed: bool = False):
        super().__init__(parent)
        self.day = day             # 報頭的日期，YYYY-MM-DD
        self.room = room           # 預計的寬度；還沒放進頁面時用來估各欄高度
        self.show_forum = show_forum
        self.printed = printed     # 要存成圖片：沒有按鈕、沒有外框
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(20, 16, 20, 20)
        self.v.setSpacing(12)
        self.set_points(points)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        if self.printed:
            p.fillRect(self.rect(), tc(*PAPER))
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(0, 0, 0, 48) if isDarkTheme() else QColor(0, 0, 0, 20))
        p.setBrush(tc(*PAPER))
        r = self.borderRadius
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), r, r)

    # ---------- 狀態 ----------

    def set_busy(self, busy: bool) -> None:
        if not busy:
            return
        clear_layout(self.v)
        row = QHBoxLayout()
        ring = IndeterminateProgressRing()
        ring.setFixedSize(20, 20)
        row.addWidget(ring)
        row.addWidget(caption("AI 正在整理今天的新聞…", wrap=False))
        row.addStretch(1)
        self.v.addLayout(row)

    def _empty(self, text: str) -> None:
        row = QHBoxLayout()
        row.addWidget(caption(text), 1)
        b = PushButton(FI.EDIT, "整理今日統整")
        b.clicked.connect(self.refresh.emit)
        row.addWidget(b)
        self.v.addLayout(row)

    def _again(self) -> TransparentToolButton:
        b = TransparentToolButton(FI.SYNC)
        b.setToolTip("重新整理今日統整")
        b.clicked.connect(self.refresh.emit)
        return b

    def set_points(self, points) -> None:
        clear_layout(self.v)
        if points is None:
            self._empty("還沒有今日統整")
            return
        if isinstance(points, list):  # 舊版：一句一點
            if not points:
                self._empty("AI 這次沒有整理出重點")
                return
            top = QHBoxLayout()
            top.addWidget(bullets(points, selectable=True), 1)
            top.addWidget(self._again(), 0, Qt.AlignmentFlag.AlignTop)
            self.v.addLayout(top)
            return
        if not has_content(points, self.show_forum):
            self._empty("還沒有今日統整")
            return
        self._build(points)

    # ---------- 版面 ----------

    def _link(self, w: Clickable) -> Clickable:
        w.opened.connect(self.opened.emit)
        return w

    def _build(self, d: dict) -> None:
        self.v.addWidget(self._masthead())
        self.v.addWidget(Rule(double=True))

        points = d.get("points") or []
        # 排在最後的三塊；右欄比頭條短很多時，會先拿去補右欄
        blocks = {}
        if d.get("watch"):
            blocks["watch"] = self._block("接下來關注", [self._watch(x) for x in d["watch"]])
        if d.get("followups"):
            blocks["followups"] = self._block("後續發展", [self._followup(x) for x in d["followups"]])
        if d.get("voices"):
            blocks["voices"] = self._block("各方說法", [self._quote(x) for x in d["voices"]])

        rail = self._rail(d)
        if points:
            self._front(points, rail, blocks)
        elif rail:
            self.v.addWidget(Columns(rail, min_w=260))

        if d.get("trends"):
            self._band("趨勢", Columns([self._trend(x) for x in d["trends"]], min_w=205))
        if d.get("sections"):
            self._band("其他要聞" if points else "今日要聞",
                       Columns([self._section(s) for s in d["sections"]], min_w=230, flow=True, max_cols=3))
        rest = [blocks[k] for k in ("voices", "followups", "watch") if k in blocks]
        if d.get("forum") and self.show_forum:
            rest.append(self._block("論壇熱議", [self._forum(x) for x in d["forum"]]))
        if rest:
            self.v.addWidget(Columns(rest, min_w=260, flow=True, max_cols=2, rules=False))

    def _front(self, points: list[dict], rail: list[QWidget], blocks: dict[str, QWidget]) -> None:
        """頭版上半：左邊頭條、右邊右欄，兩邊盡量一樣高；下面一排是其他重點。"""
        def photo(x: dict) -> Photo | None:
            return Photo.load(config.DATA_DIR / x["image"], x.get("image_source", "")) if x.get("image") else None

        lead, rest = points[0], [(x, photo(x)) for x in points[1:]]
        first = photo(lead)
        left = [self._lead(lead, first)]
        if not first:            # 頭條沒有照片：下面接一則有照片的，版面還是有一張主照片
            j = next((i for i, (_x, ph) in enumerate(rest) if ph and ph.big), None)
            if j is not None:
                left.append(self._lead(*rest.pop(j), second=True))
        has_main = bool(first) or len(left) > 1

        # 以目前的寬度估兩邊的高度，把放得下的往短的那邊補
        width = max((self.width() if self.isVisible() else self.room) or 940, 640) - 40
        lw, rw = width * 5 // 7 - 8, width * 2 // 7 - 8
        tall = sum(Columns.height_of(w, lw) + 17 for w in left)
        used = sum(Columns.height_of(w, rw) + 17 for w in rail)

        def fits(w: QWidget) -> bool:
            nonlocal used
            h = Columns.height_of(w, rw) + 17
            if used + h > tall + (90 if has_main else 0):      # 主照片可以長高一點補滿
                return False
            used += h
            return True

        if has_main:
            for i, (x, ph) in enumerate(rest):
                if not ph:
                    w = self._story(x, None)
                    if fits(w):
                        rail.append(w)
                        rest.pop(i)
                    else:
                        w.deleteLater()
                    break
            for k in ("watch", "followups", "voices"):
                if k in blocks and fits(blocks[k]):
                    rail.append(blocks.pop(k))
        else:                    # 整版都沒有照片：頭條下面接下一則，和右欄齊高
            while len(rest) > 1:
                w = self._story(rest[0][0], None)
                h = Columns.height_of(w, lw) + 17
                if tall + h > used + 40:
                    w.deleteLater()
                    break
                tall += h
                left.append(w)
                rest.pop(0)

        main = self._stack(left)
        self.v.addWidget(Columns([main, self._stack(rail)], min_w=180, weights=[5, 2]) if rail else main)
        if len(rest) == 1:
            cells = [self._story(*rest[0], wide=True)]
        else:
            cells = [self._story(x, ph) for x, ph in rest if ph]
            plain = [self._story(x, None) for x, ph in rest if not ph]
            cells += [self._stack(plain)] if cells and plain else plain
        if cells:
            self.v.addWidget(Rule())
            self.v.addWidget(Columns(cells, min_w=205))

    def _band(self, name: str, w: QWidget) -> None:
        self.v.addWidget(SectionBar(name))
        self.v.addWidget(w)

    @staticmethod
    def _stack(widgets: list[QWidget]) -> QWidget:
        """上下疊放，中間細線。"""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        for i, w in enumerate(widgets):
            if i and not isinstance(w.property("head"), bool):      # 有版名的自己有粗線
                v.addWidget(Rule())
            v.addWidget(w, 1 if w.property("grow") else 0)
        if not any(w.property("grow") for w in widgets):
            v.addStretch(1)
        return box

    def _block(self, name: str, rows: list[QWidget]) -> QWidget:
        w = QWidget()
        w.setProperty("head", True)
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        v.addWidget(SectionBar(name))
        v.addWidget(self._stack(rows), 1)
        return w

    def _item(self, story_id: int | None, name: str, spacing: int = 4) -> tuple[Clickable, QVBoxLayout]:
        w = self._link(Clickable(story_id))
        w.setAccessibleName(name)
        v = QVBoxLayout(w)
        v.setContentsMargins(PAD, 6, PAD, 6)
        v.setSpacing(spacing)
        return w, v

    # ---------- 各種區塊 ----------

    def _masthead(self) -> QWidget:
        """報頭：左邊日期、中間報名、右邊重新整理。"""
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(PAD, 0, PAD, 0)
        h.setSpacing(8)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        if self.day:
            y, m, d = (int(n) for n in self.day.split("-"))
            lv.addStretch(1)
            for t, px, bold in ((f"{m}月{d}日", 17, True), (f"{y}年 星期{'一二三四五六日'[date(y, m, d).weekday()]}", 13, False)):
                lb = text(t, px, bold=bold)
                lb.setWordWrap(False)
                lv.addWidget(lb)
            lv.addStretch(1)
        right = QWidget()
        rh = QHBoxLayout(right)
        rh.setContentsMargins(0, 0, 0, 0)
        rh.addStretch(1)
        if not self.printed:
            rh.addWidget(self._again())
        side = max(left.sizeHint().width(), 110)
        for x in (left, right):
            x.setFixedWidth(side)
        h.addWidget(left)
        h.addWidget(Headline("今日統整", 44, 30, center=True), 1, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(right)
        return w

    def _rail(self, d: dict) -> list[QWidget]:
        """右欄：今日提要、數字。"""
        out = []
        if d.get("lead") or d.get("ai_failed"):
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(PAD, 6, PAD, 6)
            v.setSpacing(6)
            if d.get("lead"):
                v.addWidget(self._tag("今日提要"))
                v.addWidget(text(d["lead"], 15, selectable=True))
            else:                   # 有沿用上一次的導言時不會走到這裡
                v.addWidget(caption("沒有寫出導言，請到「設定」測試 AI 模型"))
            v.addStretch(1)
            out.append(w)
        if d.get("numbers"):
            cells = []
            for n in d["numbers"]:
                row, rv = self._item(n.get("id"), f"{n['label']} {n['value']}", 0)
                rv.setContentsMargins(PAD, 4, PAD, 4)
                rv.addWidget(Headline(n["value"], 25, 18, Weight.Black))
                rv.addWidget(caption(n["label"]))
                rv.addStretch(1)
                cells.append(row)
            out.append(Columns(cells, min_w=150, rules=False))
        return out

    @staticmethod
    def _tag(name: str) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(Tag(name))
        h.addStretch(1)
        return w

    @staticmethod
    def _kicker(x: dict) -> ElidedCaption:
        """標題上面的小字：哪一版、幾家媒體；論壇、公告寫來源。"""
        if x.get("kind", "news") != "news":
            parts = [x.get("source", "")]
        else:
            parts = [x.get("category", ""), f"{x['n_sources']} 家媒體" if x.get("n_sources", 1) > 1 else ""]
        return ElidedCaption("　".join(p for p in parts if p))

    @staticmethod
    def _credit(x: dict) -> ElidedCaption:
        return ElidedCaption(f"圖：{x.get('image_source', '')}")

    @staticmethod
    def _impact(x: dict, px: int) -> QLabel:
        return text(f"<b>{_esc(x.get('impact_label') or '影響')}</b>　{_esc(x['impact'])}", px, rich=True)

    def _lead(self, x: dict, photo: Photo | None, second: bool = False) -> QWidget:
        """頭條：大標、副標、整欄寬的照片，內文分兩欄。second：頭條沒有照片時接在下面的那一則。"""
        w, v = self._item(x["id"], x["title"], 6)
        main, sub = split_title(x["title"])
        v.addWidget(self._kicker(x))
        v.addWidget(Headline(main, 26 if second else 42, 22 if second else 30))
        if sub:
            v.addWidget(Headline(sub, 17 if second else 22, weight=Weight.Bold))
        if photo:
            photo.ratio = 0.56
            w.setProperty("grow", True)
            v.addSpacing(2)
            v.addWidget(photo, 1)
            v.addWidget(self._credit(x))
        px = 15 if photo else 17
        if x.get("what") and x.get("impact"):
            cols = Columns([text(x["what"], px), self._impact(x, px)], min_w=220, gap=25)
            v.addWidget(cols)
        elif x.get("what") or x.get("impact"):
            v.addWidget(text(x["what"], px) if x.get("what") else self._impact(x, px))
        if not photo:
            v.addStretch(1)
        return w

    def _story(self, x: dict, photo: Photo | None, wide: bool = False) -> QWidget:
        """次要的重點：一欄寬，照片在上。wide：整排只有這一則，照片在左、文字在右。"""
        w, v = self._item(x["id"], x["title"])
        side = wide and photo is not None
        tv = v
        if photo:
            photo.ratio = 0.64
            pic = QWidget()
            pv = QVBoxLayout(pic)
            pv.setContentsMargins(0, 0, 0, 0)
            pv.setSpacing(4)
            pv.addWidget(photo)
            pv.addWidget(self._credit(x))
            if side:
                pv.addStretch(1)
                words = QWidget()
                tv = QVBoxLayout(words)
                tv.setContentsMargins(0, 0, 0, 0)
                tv.setSpacing(4)
                v.addWidget(Columns([pic, words], min_w=200, weights=[2, 3], gap=25))
            else:
                v.addWidget(pic)
        main, sub = split_title(x["title"])
        tv.addWidget(self._kicker(x))
        tv.addWidget(Headline(main, 24 if side else 20))
        if sub:
            tv.addWidget(Headline(sub, 16 if side else 15, weight=Weight.Bold))
        if x.get("what"):
            tv.addWidget(text(x["what"], 15 if side else 14))
        if x.get("impact"):
            tv.addWidget(self._impact(x, 15 if side else 14))
        tv.addStretch(1)
        if side:
            v.addStretch(1)
        return w

    def _trend(self, x: dict) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        top = QWidget()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(PAD, 0, PAD, 4)
        tv.setSpacing(4)
        tv.addWidget(Headline(x["name"], 19))
        tv.addWidget(caption("　".join(m for m in (x.get("direction"), x.get("count_text")) if m)))
        if len(x.get("series") or []) >= 2:
            tv.addWidget(DayBars(x["series"]))
        if x.get("text"):
            tv.addWidget(text(x["text"], 14))
        v.addWidget(top)
        for it in x.get("items") or []:
            v.addWidget(Rule())
            row, rv = self._item(it["id"], it["title"])
            rv.addWidget(Headline(it["title"], 13, weight=Weight.Medium))
            v.addWidget(row)
        v.addStretch(1)
        return w

    def _section(self, s: dict) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        tag = self._tag(s["name"])
        tag.layout().setContentsMargins(PAD, 0, PAD, 2)
        v.addWidget(tag)
        for i, it in enumerate(s["items"]):
            row, rv = self._item(it["id"], it["title"], 2)
            rv.addWidget(Headline(it["title"], 18 if i == 0 else 15, weight=Weight.Black if i == 0 else Weight.Bold))
            if it.get("summary"):
                rv.addWidget(text(it["summary"], 13, gray=True))
            if it.get("n_sources", 1) > 1:
                rv.addWidget(caption(f"{it['n_sources']} 家媒體"))
            v.addWidget(row)
        v.addStretch(1)
        return w

    def _quote(self, x: dict) -> QWidget:
        row, v = self._item(x.get("id"), x["text"], 2)
        v.addWidget(text(x["text"], 15))      # 是整理過的說法，不是原話，不加引號
        if x.get("speaker"):
            v.addWidget(caption(f"— {x['speaker']}"))
        return row

    def _watch(self, x: dict) -> QWidget:
        row, v = self._item(x.get("id"), x["text"])
        who = f"<b>{_esc(x['speaker'])}</b>：" if x.get("speaker") else ""
        v.addWidget(text(who + _esc(x["text"]), 14, rich=True))
        return row

    def _followup(self, x: dict) -> QWidget:
        row, v = self._item(x["id"], x["title"], 4)
        _y, m, d = x["date"].split("-")
        v.addWidget(text(f"<b>{int(m)}/{int(d)}</b>　{_esc(x['before'])}", 13, gray=True, rich=True))
        v.addWidget(text(f"<b>今天</b>　{_esc(x['now'])}", 15, rich=True))
        return row

    def _forum(self, x: dict) -> QWidget:
        row, v = self._item(x.get("id"), x["title"], 2)
        v.addWidget(text(x["title"], 15, bold=True))
        meta = [x.get("source") or ""]
        if x.get("push") or x.get("boo"):
            meta.append(f"推 {x.get('push', 0)}・噓 {x.get('boo', 0)}")
        elif x.get("replies"):
            meta.append(f"{x['replies']:,} 則留言")
        v.addWidget(caption("　".join(m for m in meta if m)))
        return row
