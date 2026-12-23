"""新聞：每個事件一張字卡，可以篩選、排序、搜尋。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import ComboBox, FlowLayout, FluentIcon as FI, HyperlinkButton, SearchLineEdit

from ...core import kinds, services, tags
from ..fmt import date_label, today
from ..tasks import run_bg
from ..widgets.common import fit_combo, CardGrid, Page, caption, clear_layout, empty_state, label_pair, loading
from ..widgets.story import StoryCard, StoryHost
from ..widgets.tags import bus

SORTS = [("hot", "推薦"), ("count", "報導數"), ("time", "最新")]


def _combo(items: list[tuple], width: int = 110) -> ComboBox:
    c = ComboBox()
    for value, text in items:
        c.addItem(text, userData=value)
    fit_combo(c, width)
    return c


FIRST_BATCH = 24  # 第一批字卡（大約兩個畫面）
BATCH = 12


class NewsList(Page):
    open_story = Signal(dict)

    def __init__(self, parent=None):
        super().__init__("新聞", "newsList", parent)
        self.date = today()
        self.stories: list[dict] | None = None
        self._loading_dates = False

        self.dateBox = ComboBox()
        self.dateBox.setMinimumWidth(190)
        self.dateBox.currentIndexChanged.connect(self._date_picked)
        self.add_header_widget(self.dateBox)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText("搜尋（Ctrl+F）")
        self.search.setFixedWidth(240)
        self._debounce = QTimer(self, singleShot=True, interval=200)
        self._debounce.timeout.connect(self.refilter)
        self.search.textChanged.connect(lambda _t: self._debounce.start())
        self.add_header_widget(self.search)

        bar = QWidget()
        h = FlowLayout(bar, needAni=False)
        h.setContentsMargins(36, 0, 36, 10)
        h.setHorizontalSpacing(16)
        h.setVerticalSpacing(8)
        self.kindBox = _combo([("", "全部"), *((k.key, k.label) for k in kinds.KINDS.values()),
                               ("follow", "關注的")], 110)
        self.catBox = _combo([("", "全部")] + [(c, c) for c in services.CATEGORIES], 110)
        self.sortBox = _combo(SORTS)
        for label, box in (("類型", self.kindBox), ("分類", self.catBox), ("排序", self.sortBox)):
            box.currentIndexChanged.connect(lambda _i: self.refilter())
            h.addWidget(label_pair(label, box))
        self.countLabel = caption(wrap=False)
        self.countLabel.setMinimumHeight(33)
        self.show_muted = False
        self.mutedBtn = HyperlinkButton()
        self.mutedBtn.clicked.connect(self._toggle_muted)
        self.mutedBtn.hide()
        # 則數和「顯示不感興趣的」放在一起，視窗窄時一起換行
        info = QWidget()
        ih = QHBoxLayout(info)
        ih.setContentsMargins(0, 0, 0, 0)
        ih.setSpacing(4)
        ih.addWidget(self.countLabel)
        ih.addWidget(self.mutedBtn)
        h.addWidget(info)
        bus.changed.connect(self._prefs_changed)
        self.outer.insertWidget(1, bar)

        self.content = QWidget()
        self.cv = QVBoxLayout(self.content)
        self.cv.setContentsMargins(0, 0, 0, 0)
        self.bodyLayout.addWidget(self.content)

    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape and self.search.text():
            self.search.clear()
        else:
            super().keyPressEvent(e)

    # ---------- 載入 ----------

    def reload(self) -> None:
        def fetch():
            dates = services.news_dates()
            d = self.date
            if dates and not any(x["date"] == d for x in dates) and d == today():
                d = dates[0]["date"]
            return d, dates, services.stories(d)

        clear_layout(self.cv)
        self.cv.addWidget(loading())
        run_bg(fetch, self._loaded, owner=self)

    def _loaded(self, res) -> None:
        self.date, dates, self.stories = res
        self._loading_dates = True
        self.dateBox.clear()
        opts = dates if any(x["date"] == self.date for x in dates) else [{"date": self.date, "n": 0}, *dates]
        for x in opts:
            self.dateBox.addItem(date_label(x["date"]) + (f"　{x['n']} 則" if x["n"] else ""), userData=x["date"])
        self.dateBox.setCurrentIndex(next(i for i, x in enumerate(opts) if x["date"] == self.date))
        fit_combo(self.dateBox, 150)
        self._loading_dates = False
        self.refilter()

    def _date_picked(self, i: int) -> None:
        if self._loading_dates or i < 0:
            return
        d = self.dateBox.itemData(i)
        if d and d != self.date:
            self.date = d
            self.reload()

    def _prefs_changed(self) -> None:
        if self.stories is not None:
            tags.apply(self.stories)
            self.refilter(keep_scroll=True)

    def _toggle_muted(self) -> None:
        self.show_muted = not self.show_muted
        self.refilter(keep_scroll=True)

    def filter_tag(self, kind: str, tag: str) -> None:
        """「看所有某標籤的新聞」：分類用下拉選單，其他用搜尋。"""
        self._debounce.stop()
        for box in (self.kindBox, self.catBox):
            box.blockSignals(True)
            box.setCurrentIndex(0)
            box.blockSignals(False)
        self.search.blockSignals(True)
        if kind == "category":
            i = self.catBox.findData(tag)
            if i < 0:
                self.catBox.addItem(tag, userData=tag)
                i = self.catBox.count() - 1
            self.catBox.blockSignals(True)
            self.catBox.setCurrentIndex(i)
            self.catBox.blockSignals(False)
            self.search.clear()
        else:
            self.search.setText(tag)
        self.search.blockSignals(False)
        if tags.pref_of(kind, tag) == tags.MUTE:
            self.show_muted = True
        self.refilter()

    def refilter(self, keep_scroll: bool = False) -> None:
        if self.stories is None:
            return
        kind, cat = self.kindBox.currentData(), self.catBox.currentData()
        sort = self.sortBox.currentData()
        kw = self.search.text().strip().lower()

        def hit(s: dict) -> bool:
            if kind == "follow":
                if s.get("pref") != tags.FOLLOW:
                    return False
            elif kind and s.get("site_type") != kind:
                return False
            if cat and s["category"] != cat:
                return False
            if kw:
                hay = " ".join([s["title"], s["one_line"], *s["outline"], *s["keywords"], *s["sources"],
                                *(a["orig_title"] for a in s["articles"])]).lower()
                return kw in hay
            return True

        # 關注的排前面（依推薦排序時）；不感興趣的隱藏，除非使用者按「顯示」
        keys = {
            "hot": lambda s: (s.get("pref") != tags.FOLLOW, -s["hotness"], -s["n_articles"]),
            "count": lambda s: (-s["n_articles"], -s["hotness"]),
        }
        matched = [s for s in self.stories if hit(s)]
        muted = [s for s in matched if s.get("pref") == tags.MUTE]
        shown = matched if self.show_muted else [s for s in matched if s.get("pref") != tags.MUTE]
        if sort == "time":
            shown.sort(key=lambda s: s["latest"] or "", reverse=True)
        else:
            shown.sort(key=keys[sort])

        total = len(self.stories)
        n_art = sum(s["n_articles"] for s in self.stories)
        self.countLabel.setText(f"{f'{len(shown)} / {total}' if len(shown) != total else total} 個事件，{n_art} 則報導")
        self.mutedBtn.setVisible(bool(muted))
        if muted:
            self.mutedBtn.setText(f"隱藏 {len(muted)} 則不感興趣的" if self.show_muted
                                  else f"顯示 {len(muted)} 則不感興趣的")

        sb = self.scroll.verticalScrollBar()
        pos = sb.value() if keep_scroll else 0
        clear_layout(self.cv)
        if not shown:
            self.cv.addWidget(empty_state(FI.SEARCH, "沒有符合條件的新聞" if total
                                          else "這一天還沒有新聞"))
            return
        grid = CardGrid(min_card_width=300)
        self.cv.addWidget(grid)
        # 分批建立字卡：第一批馬上畫出來，其餘在背後一批一批補上，換日期、篩選、搜尋時視窗不會卡住
        self._gen = getattr(self, "_gen", 0) + 1
        gen = self._gen

        def make(batch):
            out = []
            for s in batch:
                c = StoryCard(s)
                c.opened.connect(lambda sid, _s=s: self.open_story.emit(_s))
                out.append(c)
            return out

        first = len(shown) if keep_scroll else FIRST_BATCH  # 要回到原本位置，就一次建好
        grid.set_cards(make(shown[:first]))
        rest = shown[first:]

        def more():
            if gen != self._gen or not rest:  # 又重新篩選過了，舊的不用再補
                return
            grid.add_cards(make(rest[:BATCH]))
            del rest[:BATCH]
            if rest:
                QTimer.singleShot(0, more)

        if rest:
            QTimer.singleShot(0, more)
        if keep_scroll:  # 改了標籤偏好：停在原本的位置，不要跳回最上面
            QTimer.singleShot(0, lambda: sb.setValue(pos))


class NewsPage(StoryHost):
    def __init__(self, parent=None):
        self.list = NewsList()
        super().__init__(self.list, "新聞", "newsPage", parent)
        self.list.open_story.connect(self.open_story)

    def reload(self) -> None:
        self.close_detail(refocus=False)
        self.list.reload()

    def focus_search(self) -> None:
        self.close_detail(refocus=False)
        self.list.focus_search()

    def filter_tag(self, kind: str, tag: str) -> None:
        self.close_detail(refocus=False)
        self.list.filter_tag(kind, tag)
