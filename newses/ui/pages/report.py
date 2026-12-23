"""今日日報：上面是重要的新聞字卡，接著公告、論壇、部落格、論文，最後其他新聞。"""
from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog, QVBoxLayout, QWidget
from qfluentwidgets import (Action, CommandBar, ComboBox, FluentIcon as FI, InfoBar, InfoBarPosition, MessageBox,
                            PrimaryPushButton)

from ...core import kinds, pipeline, services, tags
from ..fmt import date_label, today
from ..tasks import run_bg
from ..widgets.common import (fit_combo, CardGrid, Page, caption, clear_layout, empty_state, loading,
                              section_title)
from ..widgets.digest import DigestCard, has_content, to_image
from ..widgets.story import CompactRow, StoryCard, StoryHost
from ..widgets.tags import bus

BASE_HIGHLIGHTS = 6   # 焦點至少幾則；再依每排張數多放一排
MAX_HIGHLIGHTS = 8    # 焦點最多幾則
MAX_FORUMS = 6
CARD_MIN_W = 320


def _cols(width: int) -> int:
    return max(1, (width + 12) // (CARD_MIN_W + 12))


def _highlight_cap(cols: int) -> int:
    """焦點排滿整排，比原本多一排，但最多 8 則。"""
    return min(MAX_HIGHLIGHTS, cols * (math.ceil(BASE_HIGHLIGHTS / cols) + 1))


class ReportList(Page):
    open_story = Signal(dict)
    go_sources = Signal()

    def __init__(self, parent=None):
        super().__init__("今日日報", "reportList", parent)
        self.date = today()
        self.stories: list[dict] = []
        self.md = ""
        self._loading_dates = False
        self._res = None
        self._cols = 0

        self.dateBox = ComboBox()
        self.dateBox.setMinimumWidth(190)
        self.dateBox.currentIndexChanged.connect(self._date_picked)
        self.add_header_widget(self.dateBox)

        self.bar = CommandBar()
        self.bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.copyAct = Action(FI.COPY, "複製", triggered=self.copy)
        self.saveAct = Action(FI.SAVE, "另存新檔", triggered=self.save)
        self.rescoreAct = Action(FI.ROBOT, "重新分析", triggered=self.rescore)
        self.rescoreAct.setToolTip("重新分析這一天的新聞")
        self.regenAct = Action(FI.SYNC, "重新產生", triggered=self.regenerate)
        self.regenAct.setToolTip("用目前的設定重新產生 Markdown 日報")
        for a in (self.copyAct, self.saveAct, self.rescoreAct, self.regenAct):
            self.bar.addAction(a)
        # 視窗窄時，放不下的指令收進「…」選單，不會被切掉
        self.add_header_widget(self.bar)

        self.content = QWidget()
        self.cv = QVBoxLayout(self.content)
        self.cv.setContentsMargins(0, 0, 0, 0)
        self.cv.setSpacing(8)
        self.bodyLayout.addWidget(self.content)
        bus.changed.connect(self._prefs_changed)

    def _prefs_changed(self) -> None:
        if not self._res or not self.stories:
            return
        tags.apply(self.stories)
        sb = self.scroll.verticalScrollBar()
        pos = sb.value()
        self._show(self._res)
        QTimer.singleShot(0, lambda: sb.setValue(pos))

    # ---------- 載入 ----------

    def reload(self) -> None:
        def fetch():
            dates = services.news_dates()
            d = self.date
            if dates and not any(x["date"] == d for x in dates) and d == today():
                d = dates[0]["date"]
            return d, dates, services.stories(d), services.report_markdown(d), \
                bool(services.list_sources()), services.settings()["report_hot_threshold"], services.digest(d)

        clear_layout(self.cv)
        self.cv.addWidget(loading())
        run_bg(fetch, self._show, owner=self)

    def _fill_dates(self, dates: list[dict]) -> None:
        self._loading_dates = True
        self.dateBox.clear()
        opts = dates if any(x["date"] == self.date for x in dates) else [{"date": self.date, "n": 0}, *dates]
        for x in opts:
            self.dateBox.addItem(date_label(x["date"]) + (f"　{x['n']} 則" if x["n"] else ""), userData=x["date"])
        self.dateBox.setCurrentIndex(next(i for i, x in enumerate(opts) if x["date"] == self.date))
        fit_combo(self.dateBox, 150)
        self._fit_bar()
        self._loading_dates = False

    def _date_picked(self, i: int) -> None:
        if self._loading_dates or i < 0:
            return
        d = self.dateBox.itemData(i)
        if d and d != self.date:
            self.date = d
            self.reload()

    def _fit_bar(self) -> None:
        """指令列寬度剛好等於放得下的指令，右邊和頁面對齊。"""
        m, gap = self.headerLayout.contentsMargins(), self.headerLayout.spacing()
        room = (self.width() - m.left() - m.right() - self.titleLabel.sizeHint().width()
                - self.dateBox.width() - 3 * gap)
        w = self.bar.suitableWidth()
        if w > room:
            w = self.bar.moreButton.width()
            for b in self.bar.commandButtons:
                if w + b.width() + self.bar.spacing() > room:
                    break
                w += b.width() + self.bar.spacing()
        self.bar.setFixedWidth(w)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit_bar()
        # 每排張數改變時，焦點的則數跟著調整，維持排滿
        if self._res and self.stories and _cols(self.content.width()) != self._cols:
            self._show(self._res)

    def _show(self, res) -> None:
        self._res = res
        self.date, dates, self.stories, self.md, has_sources, threshold, self.digest = res
        self._cols = _cols(self.content.width() or 900)
        self._fill_dates(dates)
        for a in (self.copyAct, self.saveAct, self.rescoreAct, self.regenAct):
            a.setEnabled(bool(self.stories))
        clear_layout(self.cv)
        L = self.cv
        if not self.stories:
            if has_sources:
                L.addWidget(empty_state(FI.DOCUMENT, "這一天還沒有新聞"))
            else:
                btn = PrimaryPushButton("加入新聞來源")
                btn.clicked.connect(self.go_sources.emit)
                L.addWidget(empty_state(FI.GLOBE, "先加入想追蹤的新聞網站", btn))
            return

        all_news = [s for s in self.stories if kinds.is_news(s)]
        # 不感興趣的不放進日報（統計數字照算全部）；關注的另外列一區
        visible = [s for s in self.stories if s.get("pref") != tags.MUTE]
        n_muted = len(self.stories) - len(visible)
        news = [s for s in visible if kinds.is_news(s)]
        hl = [s for s in news if s["hotness"] >= threshold][:_highlight_cap(self._cols)] or news[:3]
        ids = {s["id"] for s in hl}
        followed = [s for s in visible if s.get("pref") == tags.FOLLOW and s["id"] not in ids]
        ids |= {s["id"] for s in followed}
        by_cat: dict[str, list] = {}
        for s in news:
            if s["id"] not in ids:
                by_cat.setdefault(s["category"], []).append(s)

        n_articles = sum(s["n_articles"] for s in all_news)
        n_sources = len({x for s in all_news for x in s["sources"]})
        # 日期在右上角的選單，這裡不重複
        others = kinds.others_text(self.stories)
        meta = f"{n_sources} 個來源的 {n_articles} 則報導，整理成 {len(all_news)} 個事件" if all_news else ""
        meta += ("，另有 " if meta and others else "") + others
        if n_muted:
            meta += f"。已隱藏 {n_muted} 則不感興趣的"
        L.addWidget(caption(meta))

        self.digestCard = DigestCard(self.digest, show_forum=False, day=self.date, room=self.content.width())  # 論壇另外有一區
        self.digestCard.refresh.connect(self._make_digest)
        self.digestCard.opened.connect(self._open)
        L.addWidget(self.digestCard)
        if hl:
            L.addWidget(section_title("今日焦點"))
            L.addWidget(self._grid(hl, featured=True))
        if followed:
            L.addWidget(section_title("你關注的", f"{len(followed)} 則"))
            for s in followed:
                row = CompactRow(s)
                row.opened.connect(self._open)
                L.addWidget(row)
        for k in kinds.OTHERS:
            items = [s for s in visible if s.get("site_type") == k.key and s["id"] not in ids][:MAX_FORUMS]
            if items:
                L.addWidget(section_title(k.section))
                L.addWidget(self._grid(items))
        n_others = sum(len(v) for v in by_cat.values())
        if n_others:
            L.addWidget(section_title("其他新聞", f"{n_others} 個事件"))
            for cat, items in sorted(by_cat.items(), key=lambda kv: -len(kv[1])):
                L.addWidget(caption(cat))
                for s in items:
                    row = CompactRow(s)
                    row.opened.connect(self._open)
                    L.addWidget(row)
                L.addSpacing(6)

    def _make_digest(self) -> None:
        if pipeline.is_running():
            self._toast("正在蒐集新聞", "蒐集完成時會自動寫好今日統整", ok=False)
            return
        card, d = self.digestCard, self.date
        card.set_busy(True)

        def done(points):
            self.digest = points
            if self._res:
                self._res = (*self._res[:6], points)
            if card is self.digestCard and d == self.date:
                card.set_points(points)
            err = points.get("ai_failed") if isinstance(points, dict) else points is None
            if err:
                why = err if isinstance(err, str) else "請到「設定」測試 AI 模型"
                self._toast("AI 沒有寫出導言", f"{why.rstrip('。')}；要聞已經更新", ok=False)

        def fail(e):
            if card is self.digestCard:
                card.set_points(self.digest)
            self._toast("今日統整撰寫失敗", str(e), ok=False)

        run_bg(lambda: services.make_digest(d), done, fail, owner=self)

    def _grid(self, items: list[dict], featured: bool = False) -> CardGrid:
        g = CardGrid(min_card_width=CARD_MIN_W)
        cards = []
        for s in items:
            c = StoryCard(s, featured=featured)
            c.opened.connect(self._open)
            cards.append(c)
        g.set_cards(cards)
        return g

    def _open(self, sid: int) -> None:
        s = next((x for x in self.stories if x["id"] == sid), None)
        if s:
            self.open_story.emit(s)

    # ---------- 指令 ----------

    def _toast(self, title: str, text: str = "", ok: bool = True) -> None:
        (InfoBar.success if ok else InfoBar.error)(
            title, text, duration=2500 if ok else 5000, position=InfoBarPosition.TOP_RIGHT, parent=self.window())

    def copy(self) -> None:
        if self.md:
            QGuiApplication.clipboard().setText(self.md)
            self._toast("已複製日報")

    def save(self) -> None:
        if not self.md:
            return
        types = {"Markdown 文件 (*.md)": ".md", "文字檔 (*.txt)": ".txt"}
        if has_content(self.digest):      # 還沒寫今日統整就沒有版面可以存
            types = {"PNG 圖片 (*.png)": ".png", "JPEG 圖片 (*.jpg)": ".jpg", **types}
        ext = next(iter(types.values()))
        path, chosen = QFileDialog.getSaveFileName(
            self.window(), "另存日報", str(Path.home() / "Documents" / f"新聞日報-{self.date}{ext}"), ";;".join(types))
        if not path:
            return
        to = Path(path)
        if to.suffix.lower() not in (*types.values(), ".jpeg"):      # 檔名沒寫副檔名：照選的類型
            to = to.with_name(to.name + types.get(chosen, ext))
        try:
            if to.suffix.lower() in (".png", ".jpg", ".jpeg"):
                if not to_image(self.digest, self.date).save(str(to), quality=-1 if to.suffix.lower() == ".png" else 92):
                    raise OSError
            else:
                to.write_text(self.md, encoding="utf-8")
        except OSError:
            self._toast("沒有存成功", "無法寫入這個位置，請換一個資料夾", ok=False)
            return
        self._toast("已儲存", str(to))

    def rescore(self) -> None:
        box = MessageBox("重新分析",
                         f"要用目前的模型重新分析 {date_label(self.date)} 的所有新聞嗎？\n"
                         "每則約需 5 到 30 秒。", self.window())
        box.yesButton.setText("重新分析")
        box.cancelButton.setText("取消")
        if box.exec():
            if not pipeline.start("rescore", rescore_date=self.date):
                self._toast("已經在執行中", "等目前的工作完成後再試", ok=False)

    def regenerate(self) -> None:
        self.regenAct.setEnabled(False)

        def done(md):
            self.md = md
            self.regenAct.setEnabled(True)
            self._toast("日報已重新產生")

        def fail(e):
            self.regenAct.setEnabled(True)
            self._toast("重新產生失敗", str(e), ok=False)

        d = self.date
        run_bg(lambda: services.regenerate_report(d), done, fail, owner=self)


class ReportPage(StoryHost):
    go_sources = Signal()

    def __init__(self, parent=None):
        self.list = ReportList()
        super().__init__(self.list, "今日日報", "reportPage", parent)
        self.list.open_story.connect(self.open_story)
        self.list.go_sources.connect(self.go_sources.emit)

    def reload(self) -> None:
        self.close_detail(refocus=False)
        self.list.reload()

