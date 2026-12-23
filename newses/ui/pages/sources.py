"""新聞來源：加入網站、啟用／停用、改名、切換類型、重新學習、移除。"""
from __future__ import annotations

from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (Action, CheckableMenu, MenuIndicatorType, FluentIcon as FI, IconWidget, IndeterminateProgressRing, InfoBar,
                            InfoBarPosition, LineEdit, MessageBox, MessageBoxBase, RoundMenu, SimpleCardWidget,
                            SubtitleLabel, SwitchButton, TransparentToolButton)

from ...core import kinds, services
from ..fmt import fmt_time, strategy_text
from ..tasks import run_bg
from ..widgets.add_source import AddSource
from ..widgets.common import Chip, ElidedBody, ElidedCaption, Page, caption, clear_layout, section_title, short


class RenameDialog(MessageBoxBase):
    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("重新命名"))
        self.edit = LineEdit()
        self.edit.setText(name)
        self.edit.selectAll()
        self.edit.setMinimumWidth(320)
        self.viewLayout.addWidget(self.edit)
        self.yesButton.setText("儲存")
        self.cancelButton.setText("取消")
        self.edit.setFocus()


KIND_ICONS = {"news": FI.GLOBE, "official": FI.MEGAPHONE, "forum": FI.CHAT, "blog": FI.EDIT, "research": FI.EDUCATION}


class SourceRow(SimpleCardWidget):
    def __init__(self, s: dict, page: "SourcesPage"):
        super().__init__()
        self.s, self.page = s, page
        kind = kinds.get(s.get("site_type"))
        h = QHBoxLayout(self)
        h.setContentsMargins(18, 12, 12, 12)
        h.setSpacing(14)
        ic = IconWidget(KIND_ICONS[kind.key])
        ic.setFixedSize(18, 18)
        h.addWidget(ic)

        col = QVBoxLayout()
        col.setSpacing(2)
        status = s.get("last_status") or ""
        top = QHBoxLayout()
        top.setSpacing(8)
        name = ElidedBody(s["name"])
        top.addWidget(name)
        top.addWidget(Chip(kind.label, kind.key))
        if s["strategy"].get("login"):
            top.addWidget(Chip("已登入", "accent"))
        if status.startswith(("失敗", "注意")):
            top.addWidget(Chip("需要處理", "error"))
        top.addStretch(1)
        col.addLayout(top)
        col.addWidget(ElidedCaption(s["url"]))
        self.statusLabel = caption(f"{fmt_time(s.get('last_run_at'))} {status}".strip() if status
                                   else strategy_text(s["strategy"]),
                                   error=status.startswith(("失敗", "注意")))
        col.addWidget(self.statusLabel)
        h.addLayout(col, 1)

        self.ring = IndeterminateProgressRing(start=False)
        self.ring.setFixedSize(18, 18)
        self.ring.hide()
        h.addWidget(self.ring)
        sw = SwitchButton()
        sw.setOnText("啟用")
        sw.setOffText("停用")
        sw.setChecked(s["enabled"])
        sw.setAccessibleName(f"啟用 {s['name']}")
        sw.checkedChanged.connect(lambda on: (services.update_source(s["id"], enabled=on), page.reload()))
        h.addWidget(sw)
        more = TransparentToolButton(FI.MORE)
        more.setToolTip("更多動作")
        more.clicked.connect(lambda: self._menu(more))
        h.addWidget(more)
        if not s["enabled"]:
            name.setTextColor("#8A8A8A", "#9A9A9A")

    def _menu(self, anchor) -> None:
        s = self.s
        now = kinds.get(s.get("site_type")).key
        m = RoundMenu(parent=self)
        m.addAction(Action(FI.EDIT, "重新命名", triggered=self.rename))
        sub = CheckableMenu("類型", self, MenuIndicatorType.RADIO)
        sub.setIcon(FI.TAG)
        group = QActionGroup(sub)
        for k in kinds.KINDS.values():
            act = Action(k.label, checkable=True)
            act.setChecked(k.key == now)
            act.triggered.connect(lambda _=False, key=k.key: self.set_kind(key))
            group.addAction(act)
            sub.addAction(act)
        m.addMenu(sub)
        m.addAction(Action(FI.SYNC, "重新學習抓取方式", triggered=self.relearn))
        m.addSeparator()
        if s["strategy"].get("login"):
            m.addAction(Action(FI.PEOPLE, "重新登入", triggered=self.login))
            m.addAction(Action(FI.CANCEL, "登出並清除登入資料", triggered=self.logout))
        else:
            m.addAction(Action(FI.PEOPLE, "登入這個網站…", triggered=self.login))
        m.addSeparator()
        m.addAction(Action(FI.DELETE, "移除", triggered=self.remove))
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def set_kind(self, key: str) -> None:
        services.update_source(self.s["id"], site_type=key)
        self.page.reload()

    def rename(self) -> None:
        d = RenameDialog(self.s["name"], self.window())
        if d.exec() and d.edit.text().strip() and d.edit.text().strip() != self.s["name"]:
            services.update_source(self.s["id"], name=d.edit.text())
            self.page.reload()

    def relearn(self) -> None:
        self.ring.show()
        self.ring.start()
        self.statusLabel.setText("正在重新學習…")
        name = self.s["name"]

        def done(r: services.CheckResult):
            if r.ok:
                self.page.notice(True, "已重新學習", f"{name}：{strategy_text(r.strategy)}" + (f"。{r.note}" if r.note else ""))
            else:
                p = r.problem or {}
                self.page.notice(False, "重新學習失敗",
                                 f"{name}：{p.get('title', '')}。{p.get('detail', r.message)} {p.get('hint', '')}")
            self.page.reload()

        def fail(e):
            self.page.notice(False, "重新學習失敗", f"{name}：{e}")
            self.page.reload()

        run_bg(lambda: services.relearn_source(self.s["id"]), done, fail, owner=self.page)

    def login(self) -> None:
        name = self.s["name"]
        box = MessageBox(
            f"登入{short(name)}",
            "用你自己的帳號登入，完成後按「完成」。Newses 不會保存你的密碼。\n\n"
            "有些網站不允許自動讀取，帳號可能被限制。",
            self.window())
        box.yesButton.setText("開啟登入視窗")
        box.cancelButton.setText("取消")
        if not box.exec():
            return
        self.ring.show()
        self.ring.start()
        self.statusLabel.setText("等你在登入視窗登入，完成後按「完成」…")

        def done(r: services.LoginResult):
            if r.saved:
                self.page.notice(r.readable or not r.checked, "已登入" if r.readable or not r.checked else "已保存登入狀態",
                                 f"{name}：{r.message}")
            self.page.reload()

        def fail(e):
            self.page.notice(False, "無法登入", f"{name}：{e}")
            self.page.reload()

        run_bg(lambda: services.login_source(self.s["id"]), done, fail, owner=self.page)

    def logout(self) -> None:
        box = MessageBox("登出", f"要登出「{short(self.s['name'])}」並刪除 Newses 保存的登入資料嗎？\n之後會略過付費文章。",
                         self.window())
        box.yesButton.setText("登出並清除")
        box.cancelButton.setText("取消")
        if box.exec():
            services.logout_source(self.s["id"])
            self.page.notice(True, "已登出", f"{self.s['name']}：登入資料已刪除")
            self.page.reload()

    def remove(self) -> None:
        box = MessageBox("移除新聞來源", f"要移除「{short(self.s['name'])}」嗎？\n已蒐集的新聞也會刪除。", self.window())
        box.yesButton.setText("移除")
        box.cancelButton.setText("取消")
        if box.exec():
            services.delete_source(self.s["id"])
            self.page.reload()


class SourcesPage(Page):
    def __init__(self, parent=None):
        super().__init__("新聞來源", "sourcesPage", parent, max_width=900)
        self.add = AddSource()
        self.add.added.connect(self.reload)
        self.bodyLayout.addWidget(self.add)
        self.listBox = QWidget()
        self.lv = QVBoxLayout(self.listBox)
        self.lv.setContentsMargins(0, 0, 0, 0)
        self.lv.setSpacing(4)
        self.bodyLayout.addWidget(self.listBox)

    def notice(self, ok: bool, title: str, text: str) -> None:
        (InfoBar.success if ok else InfoBar.warning)(
            title, text, duration=4000 if ok else -1, position=InfoBarPosition.TOP_RIGHT, parent=self.window())

    def reload(self) -> None:
        sources = services.list_sources()
        self.add.set_existing(sources)
        clear_layout(self.lv)
        if sources:
            self.lv.addWidget(section_title("已加入的網站", f"{len(sources)} 個"))
        for s in sources:
            self.lv.addWidget(SourceRow(s, self))

