"""新聞字卡、精簡列、詳細頁。"""
from __future__ import annotations

import html
import itertools

from PySide6.QtCore import QPointF, QRectF, QSize, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QTextLayout, QTextOption
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (BreadcrumbBar, CardWidget, FluentIcon as FI, IndeterminateProgressRing, InfoBar,
                            InfoBarPosition, PushButton, SimpleCardWidget, TitleLabel,
                            TransparentPushButton, TransparentToolButton, isDarkTheme, qconfig, setFont,
                            themeColor)

from ...core import kinds, services, tags as core_tags
from ..fmt import engagement_text, fmt_time
from ..tasks import run_bg
from .common import (CHIP_H, SECONDARY, Chip, CheckTag, KeyFocus, Page, body, bullets, caption, chip_font,
                     chip_width, flow, paint_cache, paint_chip, section_title, tc)

COMMENTS_MARK = "【網友留言】"


def is_forum(s: dict) -> bool:
    return s.get("site_type") == "forum"


def count_text(s: dict) -> str:
    if is_forum(s):
        return engagement_text(s.get("engagement")) or "論壇貼文"
    if not kinds.is_news(s):
        return kinds.get(s.get("site_type")).label
    if s["n_articles"] > 1:
        return f"{s['n_sources']} 家媒體・{s['n_articles']} 則報導"
    return "1 則報導"


# ---------------- 字卡 ----------------

_ICONS: dict = {}


def _icon_pixmap(icon, size: int, dpr: float):
    """Fluent 圖示每次畫都要重新算 SVG；字卡上百張，先畫成圖片重複用。"""
    from qfluentwidgets import isDarkTheme

    key = (icon, size, dpr, isDarkTheme())
    pm = _ICONS.get(key)
    if pm is None:
        pm = icon.icon().pixmap(QSize(size, size), dpr)
        _ICONS[key] = pm
    return pm


def _new_layout(text: str, font: QFont) -> QTextLayout:
    tl = QTextLayout(text, font)
    opt = QTextOption()
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    tl.setTextOption(opt)
    return tl


def _relayout(tl: QTextLayout, width: float) -> float:
    """換行排版，回傳高度。同一個 QTextLayout 重排很快（字形已經算好），第一次才慢。"""
    tl.beginLayout()
    y = 0.0
    while True:
        line = tl.createLine()
        if not line.isValid():
            break
        line.setLineWidth(max(1.0, width))
        line.setPosition(QPointF(0, y))
        y += line.height()
    tl.endLayout()
    return y


_uids = itertools.count()  # 快取用的編號；不用 id()，元件刪掉後會被重複使用


def _paint_card(card: CardWidget) -> None:
    """字卡背景：同大小、同狀態的卡片長得一樣，共用同一張圖。"""
    def paint(p: QPainter) -> None:
        r = card.getBorderRadius()
        p.setPen(QColor(0, 0, 0, 20 if isDarkTheme() else 15))
        p.setBrush(card.backgroundColor)
        p.drawRoundedRect(QRectF(card.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)

    paint_cache.draw(card, ("card", card.backgroundColor.rgba(), card.getBorderRadius()), paint)


class CardBody(QWidget):
    """字卡的文字部分整個自己畫：標題、摘要、三個重點、關鍵字、底部資訊。
    原本是十幾個文字元件，新聞頁一次上百張卡，建立和排版都很慢（換頁、捲動會卡）。"""

    GAP = 8
    FOOT_H = 18
    MAX_TAGS = 4

    def __init__(self, s: dict, featured: bool = False, parent=None):
        from qfluentwidgets import getFont

        super().__init__(parent)
        self.s = s
        self._uid = next(_uids)
        self.title = s["title"]
        self.summary = s.get("one_line") or ""
        self.points = list(s.get("outline") or [])[:3]
        self.tags = [("keyword", k) for k in (s.get("keywords") or [])[:self.MAX_TAGS]]
        self.f_title = getFont(17 if featured else 16, QFont.Weight.DemiBold)
        self.f_body = getFont(14)
        self.f_cap = getFont(12)
        self.f_cap_b = getFont(12, QFont.Weight.DemiBold)
        self.foot_icon = FI.CHAT if is_forum(s) else FI.DOCUMENT
        self.foot_count = count_text(s)
        self.foot_src = "、".join(s["sources"])
        self.foot_time = fmt_time(s["latest"])
        self._cache_w = -1
        self._hs: dict[int, int] = {}      # 寬度 → 高度
        self._tls: list | None = None
        self._items: list = []
        self._h = 0
        self._tag_rects: list[tuple[QRectF, str, str]] = []
        self._hover = -1
        self.setMouseTracking(True)
        sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        qconfig.themeChanged.connect(self.update)

    # ----- 排版 -----

    def _layout(self, w: int) -> None:
        """排出寬度 w 時每段文字的位置。各段的 QTextLayout 重複用，只有第一次要算字形。"""
        if w == self._cache_w:
            return
        from PySide6.QtGui import QFontMetrics

        if self._tls is None:
            self._tls = [("primary", _new_layout(self.title, self.f_title), 0)]
            if self.summary:
                self._tls.append(("secondary", _new_layout(self.summary, self.f_body), 0))
            self._indent = QFontMetrics(self.f_body).horizontalAdvance("•") + 8
            self._tls += [("bullet", _new_layout(pt, self.f_body), self._indent) for pt in self.points]
        self._cache_w = w
        items = []
        y = 0.0
        prev = None
        for role, tl, indent in self._tls:
            if prev is not None:
                y += 2 if role == prev == "bullet" else self.GAP
            items.append((role, tl, y, indent))
            y += _relayout(tl, w - indent)
            prev = role
        self._tag_rects = []
        if self.tags:
            y += self.GAP + 2
            fm = QFontMetrics(chip_font(self.f_cap))
            x = 0.0
            for kind, tag in self.tags:
                cw = min(w, chip_width(fm, tag, "follow"))  # 留星號的位置，偏好改了也不用重排
                if x and x + cw > w:
                    x = 0.0
                    y += CHIP_H + 6
                self._tag_rects.append((QRectF(x, y, cw, CHIP_H), kind, tag))
                x += cw + 6
            y += CHIP_H
        self._items = items
        self._h = int(y + self.GAP + 6 + self.FOOT_H + 0.999)
        self._hs[w] = self._h

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        if w not in self._hs:
            self._layout(w)
        return self._hs[w]

    def sizeHint(self) -> QSize:
        w = self.width() if self.width() > 50 else 300
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        return QSize(120, self.heightForWidth(max(self.width(), 120)))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._layout(self.width())

    # ----- 畫 -----

    def paintEvent(self, _e) -> None:
        from .tags import chip_kind

        kinds = tuple(chip_kind(k, t) for k, t in self.tags)
        paint_cache.draw(self, (self._uid, self._hover, kinds, themeColor().rgba()), self._paint)

    def _paint(self, p: QPainter) -> None:
        from PySide6.QtGui import QFontMetrics

        from .tags import chip_kind

        self._layout(self.width())
        primary, secondary = tc("#000000", "#FFFFFF"), tc(*SECONDARY)
        for role, tl, y, extra in self._items:
            if role != "bullet":
                p.setPen(primary if role == "primary" else secondary)
                tl.draw(p, QPointF(0, y))
            else:
                p.setPen(secondary)
                p.setFont(self.f_body)
                line = tl.lineAt(0)
                p.drawText(QPointF(0, y + line.ascent()), "•")
                p.setPen(primary)
                tl.draw(p, QPointF(extra, y))
        p.setFont(self.font())
        for i, (r, kind, tag) in enumerate(self._tag_rects):
            paint_chip(p, r, tag, chip_kind(kind, tag), hover=i == self._hover)

        # 底部：圖示、報導數、來源（太長就截斷）、時間
        fy = self.height() - self.FOOT_H
        pm = _icon_pixmap(self.foot_icon, 14, self.devicePixelRatioF())
        p.drawPixmap(QPointF(0, fy + 2), pm)
        x = 22.0
        p.setPen(secondary)
        bold = self.s["n_articles"] > 1
        fc = self.f_cap_b if bold else self.f_cap
        p.setFont(fc)
        cw = QFontMetrics(fc).horizontalAdvance(self.foot_count)
        p.drawText(QRectF(x, fy, cw + 1, self.FOOT_H), Qt.AlignmentFlag.AlignVCenter, self.foot_count)
        x += cw + 8
        p.setFont(self.f_cap)
        fm = QFontMetrics(self.f_cap)
        tw = fm.horizontalAdvance(self.foot_time)
        p.drawText(QRectF(self.width() - tw - 1, fy, tw + 1, self.FOOT_H), Qt.AlignmentFlag.AlignVCenter,
                   self.foot_time)
        room = self.width() - tw - 8 - x
        if room > 10:
            src = fm.elidedText(self.foot_src, Qt.TextElideMode.ElideRight, int(room))
            p.drawText(QRectF(x, fy, room, self.FOOT_H), Qt.AlignmentFlag.AlignVCenter, src)

    # ----- 點標籤 -----

    def _tag_at(self, pos) -> int:
        self._layout(self.width())
        for i, (r, _k, _t) in enumerate(self._tag_rects):
            if r.contains(QPointF(pos)):
                return i
        return -1

    def mouseMoveEvent(self, e) -> None:
        i = self._tag_at(e.position())
        if i != self._hover:
            self._hover = i
            self.update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e) -> None:
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self._tag_at(e.position()) >= 0:
            e.accept()
        else:
            e.ignore()

    def mouseReleaseEvent(self, e) -> None:
        i = self._tag_at(e.position())
        if e.button() == Qt.MouseButton.LeftButton and i >= 0:
            from .tags import show_tag_menu

            r, kind, tag = self._tag_rects[i]
            show_tag_menu(kind, tag, self, self.mapToGlobal(r.bottomLeft().toPoint()))
            e.accept()
        else:
            e.ignore()


class StoryCard(KeyFocus, CardWidget):
    """一個事件一張卡：類型、分類、標題、摘要、三個重點、關鍵字、報導數。
    分類和關鍵字可以點（關注、不感興趣）。"""

    opened = Signal(int)

    def __init__(self, s: dict, featured: bool = False, parent=None):
        from .tags import chip_kind

        super().__init__(parent)
        self.story_id = s["id"]
        self.setAccessibleName(s["title"])
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(lambda: self.opened.emit(self.story_id))

        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        k = kinds.get(s.get("site_type"))
        top.addWidget(Chip(k.label, k.key))
        cat = s["category"]
        cat_chip = Chip(cat, chip_kind("category", cat), tag=("category", cat))
        cat_chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Tab 一次跳一張卡；鍵盤要改標籤時到詳細頁
        top.addWidget(cat_chip)
        if s.get("pref") == "follow" and chip_kind("category", cat) != "follow":
            mark = Chip("關注", "follow")
            mark.setToolTip("符合你關注的標籤：" + "、".join(s.get("pref_tags") or []))
            top.addWidget(mark)
        top.addStretch(1)
        v.addLayout(top)
        self.body = CardBody(s, featured)
        v.addWidget(self.body, 1)

    def activate(self) -> None:
        self.opened.emit(self.story_id)

    def paintEvent(self, _e) -> None:
        _paint_card(self)
        self.paint_focus()


class CompactRow(KeyFocus, CardWidget):
    """日報「其他新聞」：一行一則（整列自己畫，日報一次有上百列）。"""

    opened = Signal(int)
    H = 42

    def __init__(self, s: dict, parent=None):
        from qfluentwidgets import getFont

        super().__init__(parent)
        self.s = s
        self._uid = next(_uids)
        self.story_id = s["id"]
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(s["title"])
        self.setFixedHeight(self.H)
        self.clicked.connect(lambda: self.opened.emit(self.story_id))
        self.f_body, self.f_cap = getFont(14), getFont(12)
        self.title = ("★ " if s.get("pref") == "follow" else "") + s["title"]
        self.count = f"{s['n_articles']} 則" if s["n_articles"] > 1 else ""
        self.src = "、".join(s["sources"])
        self.setToolTip(s["title"])

    def paintEvent(self, _e) -> None:
        _paint_card(self)  # 卡片背景、滑過效果
        paint_cache.draw(self, (self._uid, themeColor().rgba()), self._paint)
        self.paint_focus()

    def _paint(self, p: QPainter) -> None:
        from PySide6.QtGui import QFontMetrics

        h = self.height()
        right = self.width() - 12
        pm = _icon_pixmap(FI.CHEVRON_RIGHT_MED, 12, self.devicePixelRatioF())
        right -= 12
        p.drawPixmap(QPointF(right, (h - 12) / 2), pm)
        right -= 12 + 150
        p.setFont(self.f_cap)
        p.setPen(tc(*SECONDARY))
        fm = QFontMetrics(self.f_cap)
        p.drawText(QRectF(right, 0, 150, h), Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(self.src, Qt.TextElideMode.ElideRight, 150))
        if self.count:
            cw = chip_width(QFontMetrics(chip_font(self.f_cap)), self.count)
            right -= 12 + cw
            p.setFont(self.font())
            paint_chip(p, QRectF(right, (h - CHIP_H) / 2, cw, CHIP_H), self.count, "accent")
        room = right - 12 - 16
        p.setFont(self.f_body)
        p.setPen(tc("#000000", "#FFFFFF"))
        p.drawText(QRectF(16, 0, max(0, room), h), Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(self.f_body).elidedText(self.title, Qt.TextElideMode.ElideRight, int(max(0, room))))

    def activate(self) -> None:
        self.opened.emit(self.story_id)


# ---------------- 觀點 ----------------

def _view_items(a: dict) -> list[tuple[str, bool]]:
    """觀點：有沒有呈現多方說法。"""
    s = a.get("signals") or {}
    out = []
    kind = "forum" if s.get("forum") else a.get("site_type")
    if "multiple_sides" in s and kinds.is_news({"site_type": kind}):     # 論壇、部落格本來就是一個人的看法，不用說
        out.append(("呈現多方說法", True) if s["multiple_sides"] else ("只有單方說法", False))
    return out


def views_card(a: dict) -> QWidget | None:
    """觀點說明；沒有可以說的就不顯示。熱門分數只用來排序，不顯示給使用者看。"""
    views, legacy = _view_items(a), not a.get("signals")
    if not views and not legacy:
        return None
    card = SimpleCardWidget()
    v = QVBoxLayout(card)
    v.setContentsMargins(18, 12, 18, 12)
    v.setSpacing(10)
    if views:
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(caption("觀點", wrap=False), 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(flow([CheckTag(t, g) for t, g in views]), 1)
        v.addLayout(row)
    if legacy:
        v.addWidget(caption("這是舊版分析，可以在「今日日報」重新分析"))
    return card


# ---------------- 詳細頁 ----------------

# ---------------- 誰說了什麼、各家報導角度 ----------------

KIND_CHIP = {"事實": "accent", "看法": "forum", "預測": "forum"}


def statements_view(items: list[dict]) -> QWidget:
    """文中的說法：誰說的、是事實還是看法，讓讀者自己分辨。"""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(8)
    for s in items:
        row = QHBoxLayout()
        row.setSpacing(10)
        label = s.get("kind") if s.get("kind") in KIND_CHIP else "事實"
        chip = Chip(label, KIND_CHIP[label])
        row.addWidget(chip, 0, Qt.AlignmentFlag.AlignTop)
        text = f"<b>{html.escape(s.get('speaker') or '報導')}</b>：{html.escape(s.get('content') or '')}"
        lb = body(text, selectable=True)
        lb.setTextFormat(Qt.TextFormat.RichText)
        row.addWidget(lb, 1)
        v.addLayout(row)
    return w


def viewpoints_view(items: list[dict]) -> QWidget:
    """多家報導：每家媒體報導了什麼、引用了誰（只描述，不評論立場）。"""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(10)
    names = [body(p["source"], bold=True) for p in items]
    # 名稱欄一樣寬，右邊的文字才會對齊；好幾家合在一起的名稱在欄內換行
    col_w = min(168, max([96, *(n.fontMetrics().horizontalAdvance(n.text()) + 4 for n in names)]))
    for p, name in zip(items, names):
        row = QHBoxLayout()
        row.setSpacing(12)
        name.setFixedWidth(col_w)
        row.addWidget(name, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(body(p["angle"], selectable=True))
        if p.get("voices"):
            col.addWidget(caption("引用：" + "、".join(p["voices"]), selectable=True))
        row.addLayout(col, 1)
        v.addLayout(row)
    return w


def _article_text(text: str) -> QWidget:
    """內文段落；論壇貼文後面的網友留言用小字另外列出。"""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(10)
    i = text.find(COMMENTS_MARK)
    main, comments = (text[:i], text[i:].split("\n")) if i >= 0 else (text, [])
    for para in [p for p in main.split("\n") if p.strip()]:
        v.addWidget(body(para.strip(), selectable=True))
    if comments:
        box = SimpleCardWidget()
        b = QVBoxLayout(box)
        b.setContentsMargins(14, 10, 14, 10)
        b.setSpacing(2)
        head = caption(comments[0].replace(COMMENTS_MARK, "網友留言"))
        setFont(head, 12, QFont.Weight.DemiBold)
        b.addWidget(head)
        for c in [c for c in comments[1:] if c.strip()]:
            lb = caption(c, selectable=True, error=c.strip().startswith("噓"))
            b.addWidget(lb)
        v.addWidget(box)
    return w


class ArticleItem(SimpleCardWidget):
    """來源報導清單的一項：點標題展開內文。"""

    def __init__(self, a: dict, single: bool, expanded: bool, parent=None):
        super().__init__(parent)
        self.a, self.single, self.loaded = a, single, False
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.head = CardWidget()
        self.head.setBorderRadius(6)
        self.head.setStyleSheet("CardWidget{border:none;background:transparent}")
        h = QHBoxLayout(self.head)
        h.setContentsMargins(16, 12, 12, 12)
        h.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(caption(f"{a['source_name']}　{fmt_time(a.get('published_at') or a.get('fetched_at'))}", wrap=False))
        col.addWidget(body(a.get("title") or a["orig_title"], bold=True))
        h.addLayout(col, 1)
        self.chev = TransparentToolButton(FI.CHEVRON_DOWN_MED)
        self.chev.setFixedSize(28, 28)
        self.chev.setAccessibleName(f"展開或收合 {a['source_name']} 的內文")
        self.chev.clicked.connect(self.toggle)
        h.addWidget(self.chev)
        self.head.clicked.connect(self.toggle)
        v.addWidget(self.head)

        self.panel = QWidget()
        self.pv = QVBoxLayout(self.panel)
        self.pv.setContentsMargins(16, 4, 16, 16)
        self.pv.setSpacing(10)
        v.addWidget(self.panel)
        self.panel.hide()
        if expanded:
            self.toggle()

    def toggle(self) -> None:
        show = self.panel.isHidden()
        self.panel.setVisible(show)
        self.chev.setIcon(FI.UP if show else FI.CHEVRON_DOWN_MED)
        if show and not self.loaded:
            self.loaded = True
            self._build()

    def _build(self) -> None:
        a = self.a
        if not self.single:
            if a.get("one_line"):
                self.pv.addWidget(body(a["one_line"], selectable=True, secondary=True))
            if a.get("statements"):
                self.pv.addWidget(statements_view(a["statements"]))
            elif a.get("outline"):
                self.pv.addWidget(bullets(a["outline"], selectable=True))
        self.pv.addWidget(caption(f"原標題：{a['orig_title']}", selectable=True))
        ring = IndeterminateProgressRing()
        ring.setFixedSize(24, 24)
        self.pv.addWidget(ring)
        btn = PushButton(FI.LINK, "在瀏覽器開啟原文")
        btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(a["url"])))

        def done(row):
            ring.deleteLater()
            text = (row or {}).get("content") or "（沒有存到內文）"
            self.pv.insertWidget(self.pv.count() - 1, _article_text(text))

        run_bg(lambda: services.article_content(a["id"]), done, lambda e: done(None), owner=self)
        self.pv.addWidget(btn, 0, Qt.AlignmentFlag.AlignLeft)


class StoryDetail(Page):
    """一則新聞（事件）的詳細資料。"""

    back = Signal()

    def __init__(self, s: dict, parent_label: str, parent=None):
        super().__init__("", "storyDetail", parent, max_width=860)
        self.titleLabel.hide()
        backBtn = TransparentToolButton(FI.LEFT_ARROW)
        backBtn.setToolTip("返回（Esc）")
        backBtn.clicked.connect(self.back.emit)
        self.headerLayout.insertWidget(0, backBtn)
        crumbs = BreadcrumbBar()
        crumbs.addItem("parent", parent_label)
        crumbs.addItem("here", s["category"])
        crumbs.currentItemChanged.connect(lambda k: k == "parent" and self.back.emit())
        self.headerLayout.insertWidget(1, crumbs, 1)
        self.story = s
        fb = TransparentPushButton(FI.FEEDBACK, "回報錯誤")
        fb.clicked.connect(self._feedback)
        self.add_header_widget(fb)

        L = self.bodyLayout
        kind = kinds.get(s.get("site_type"))
        forum, single = is_forum(s), len(s["articles"]) == 1
        meta = ("" if kinds.is_news(s) else f"{kind.label}　") + f"{s['category']}　" + \
            (s["sources"][0] + (f"　{count_text(s)}" if forum and s.get("engagement") else "") if single else count_text(s)) + f"　最新 {fmt_time(s['latest'])}"
        L.addWidget(caption(meta))
        t = TitleLabel(s["title"])
        t.setWordWrap(True)
        t.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        L.addWidget(t)
        L.addWidget(body(s["one_line"], selectable=True, size=16))
        views = views_card(s)
        if views:
            L.addSpacing(4)
            L.addWidget(views)

        if s.get("statements") and not s.get("merged"):
            L.addWidget(section_title("重點"))
            L.addWidget(statements_view(s["statements"]))
        else:
            L.addWidget(section_title("重點"))
            L.addWidget(bullets(s["outline"], selectable=True))
        if s.get("why_matters"):
            L.addWidget(section_title(kind.why))
            L.addWidget(body(s["why_matters"], selectable=True))
        if s.get("viewpoints"):
            L.addWidget(section_title("各家報導角度"))
            L.addWidget(viewpoints_view(s["viewpoints"]))
        if s.get("differences"):
            L.addWidget(section_title("各家說法不同之處"))
            L.addWidget(body(s["differences"], selectable=True))
        L.addWidget(section_title("標籤"))
        L.addWidget(self._tag_chips(s))

        L.addWidget(section_title("原文與留言" if forum else "原文" if single else f"來源報導（{s['n_articles']}）"))
        for a in s["articles"]:
            L.addWidget(ArticleItem(a, single, expanded=single))

    def _tag_chips(self, s: dict) -> QWidget:
        from .tags import bus, chip_kind

        self.chips = [Chip(tag, chip_kind(kind, tag), tag=(kind, tag))
                      for kind, tag in core_tags.story_tags(s)]
        bus.changed.connect(self._refresh_chips)
        return flow(self.chips)

    def _refresh_chips(self) -> None:
        from .tags import chip_kind

        for c in self.chips:
            c.set_kind(chip_kind(*c.tag))

    def _feedback(self) -> None:
        from .quality import FeedbackDialog

        dlg = FeedbackDialog(self.story, self.window())
        if not dlg.exec():
            return
        kinds, comment = dlg.kinds(), dlg.comment.toPlainText()

        def work():
            services.save_feedback(self.story, kinds, comment)

        def done(_r):
            InfoBar.success("已記下這則錯誤", "", duration=4000, position=InfoBarPosition.TOP_RIGHT,
                            parent=self.window())

        def fail(e):
            InfoBar.error("沒有存起來", str(e), duration=5000, position=InfoBarPosition.TOP_RIGHT, parent=self.window())

        run_bg(work, done, fail, owner=self)



class StoryHost(QStackedWidget):
    """列表頁 ↔ 詳細頁。返回時列表的捲動位置不變，焦點回到剛才那張卡。"""

    def __init__(self, list_page: QWidget, parent_label: str, object_name: str, parent=None):
        super().__init__(parent)
        self.setObjectName(object_name)
        self.list_page, self.parent_label = list_page, parent_label
        self.addWidget(list_page)
        self.detail: StoryDetail | None = None
        self.last_id: int | None = None

    def open_story(self, s: dict) -> None:
        self.close_detail(refocus=False)
        self.last_id = s["id"]
        self.detail = StoryDetail(s, self.parent_label)
        self.detail.back.connect(self.close_detail)
        self.addWidget(self.detail)
        self.setCurrentWidget(self.detail)

    def in_detail(self) -> bool:
        return self.detail is not None

    def close_detail(self, refocus: bool = True) -> None:
        if not self.detail:
            return
        self.setCurrentWidget(self.list_page)
        self.removeWidget(self.detail)
        self.detail.deleteLater()
        self.detail = None
        if refocus and self.last_id is not None:
            for w in self.list_page.findChildren(QWidget):
                if getattr(w, "story_id", None) == self.last_id and w.isVisible():
                    w.setFocus()
                    break
