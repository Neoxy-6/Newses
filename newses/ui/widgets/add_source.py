"""加入新聞網站：輸入網址時自動檢查（格式、重複、能不能抓），失敗時說明原因與做法。"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (FluentIcon as FI, IconWidget, IndeterminateProgressRing, InfoBar, InfoBarPosition, LineEdit, PillPushButton, PrimaryPushButton, PushButton,
                            SegmentedWidget, SimpleCardWidget, StrongBodyLabel, setFont)

from ...core import kinds, services
from ..fmt import strategy_text
from ..tasks import run_bg
from .common import MessageBar, body, bullets, caption, clear_layout, flow, set_caption_error, short

SUGGESTED = [
]

# 暫時性的問題（網站慢、限流、故障），值得「再試一次」
RETRYABLE = {"timeout", "connect", "rate_limit", "server_error", "error", "http"}
# 同一個網站底下有很多看板的論壇：不同看板算不同來源
BOARD_SITES = {"ptt.cc", "forum.gamer.com.tw"}


def normalize(raw: str) -> str | None:
    """補上 https://、去掉空白；不像網址時回傳 None。"""
    u = raw.strip()
    if not u:
        return None
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    host = urlparse(u).hostname or ""
    if not re.fullmatch(r"[\w-]+(\.[\w-]+)+", host):
        return None
    return u


def _key(u: str) -> str:
    u = re.sub(r"^https?://", "", u, flags=re.I)
    return re.sub(r"^www\.", "", u, flags=re.I).rstrip("/").lower()


def _site_key(u: str) -> str:
    p = urlparse(u)
    h = re.sub(r"^www\.", "", p.hostname or "", flags=re.I).lower()
    if h not in BOARD_SITES:
        return h
    m = re.match(r"^/bbs/[^/]+", p.path, re.I)
    return h + (m.group(0) if m else "") + (parse_qs(p.query).get("bsn", [""])[0])


def local_check(raw: str, existing: list[dict]) -> tuple[str | None, str, str]:
    """不用連網的檢查 → (網址, 錯誤, 提醒)"""
    url = normalize(raw)
    if not url:
        return None, "這看起來不是網址", ""
    dup = next((e for e in existing if _key(e["url"]) == _key(url)), None)
    if dup:
        return None, f"這個網址已經加入過了（{dup['name']}）", ""
    same = next((e for e in existing if _site_key(e["url"]) == _site_key(url)), None)
    return url, "", f"同一個網站已經有「{same['name']}」，確定要再加入這個頁面嗎？" if same else ""


def _bar(severity: str, title: str, text: str) -> MessageBar:
    return MessageBar(severity, title, text)


class AddSource(SimpleCardWidget):
    added = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.existing: list[dict] = []
        self.req = 0
        self.checked_url = ""
        self.result: services.CheckResult | None = None
        self._last_text = ""

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 18)
        v.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        ic = IconWidget(FI.ADD)
        ic.setFixedSize(18, 18)
        head.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(0)
        t = StrongBodyLabel("加入來源")
        setFont(t, 15, QFont.Weight.DemiBold)
        col.addWidget(t)
        col.addWidget(caption("貼上首頁或文章列表頁的網址"))
        head.addLayout(col, 1)
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.input = LineEdit()
        self.input.setPlaceholderText("https://")
        self.input.setClearButtonEnabled(True)
        self.input.setAccessibleName("來源網址")
        self.input.textChanged.connect(self._changed)
        self.input.returnPressed.connect(self._check_now)
        row.addWidget(self.input, 1)
        self.ring = IndeterminateProgressRing(start=False)
        self.ring.setFixedSize(18, 18)
        self.ring.hide()
        row.addWidget(self.ring)
        self.status = caption(wrap=False)
        self.status.hide()
        row.addWidget(self.status)
        v.addLayout(row)

        self.localMsg = caption()
        self.localMsg.hide()
        v.addWidget(self.localMsg)

        self.suggest = QWidget()
        sh = QHBoxLayout(self.suggest)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.setSpacing(6)
        sh.addWidget(caption("常用：", wrap=False))
        self.suggestRow = sh
        v.addWidget(self.suggest)

        self.resultBox = QWidget()
        self.rv = QVBoxLayout(self.resultBox)
        self.rv.setContentsMargins(0, 4, 0, 0)
        self.rv.setSpacing(10)
        self.resultBox.hide()          # 沒有結果時不佔位置
        v.addWidget(self.resultBox)

        self._debounce = QTimer(self, singleShot=True, interval=800)
        self._debounce.timeout.connect(self._settled)

    # ---------- 外部 ----------

    def set_existing(self, sources: list[dict]) -> None:
        self.existing = [{"url": s["url"], "name": s["name"]} for s in sources]
        while self.suggestRow.count() > 1:
            w = self.suggestRow.takeAt(1).widget()
            if w:
                w.deleteLater()
        have = {_key(e["url"]) for e in self.existing}
        for name, url in SUGGESTED:
            if _key(url) in have:
                continue
            b = PillPushButton(name)
            b.setCheckable(False)
            b.setToolTip(url)
            b.clicked.connect(lambda _=False, u=url: self._pick(u))
            self.suggestRow.addWidget(b)
        self.suggestRow.addStretch(1)
        self.suggest.setVisible(self.suggestRow.count() > 2 and not self.input.text())

    # ---------- 輸入與檢查 ----------

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape:
            self.reset()
        else:
            super().keyPressEvent(e)

    def reset(self) -> None:
        self.input.clear()

    def _pick(self, url: str) -> None:
        self.input.setText(url)
        self._check_now()

    def _changed(self, text: str) -> None:
        pasted = len(text) - len(self._last_text) > 8  # 一次多了很多字 → 貼上，不用等
        self._last_text = text
        self.suggest.setVisible(not text and self.suggestRow.count() > 2)
        if not text.strip():
            self.req += 1
            self._debounce.stop()
            self._busy(False)
            self.checked_url = ""
            self.result = None
            self.localMsg.hide()
            self._set_status("")
            self._clear_result()
            return
        url, err, _ = local_check(text, self.existing)
        if err and err.startswith("這個網址已經加入"):
            self._local(err, error=True)       # 重複加入：馬上提示
        else:
            self.localMsg.hide()
        if url and url != self.checked_url:
            self._clear_result()
            self._set_status("")
        if pasted and url:
            self._debounce.stop()
            self._settled()
        else:
            self._debounce.start()

    def _check_now(self) -> None:
        self._debounce.stop()
        self.checked_url = ""   # Enter：就算同一個網址也重新檢查
        self._settled()

    def _settled(self) -> None:
        text = self.input.text()
        if not text.strip():
            return
        url, err, note = local_check(text, self.existing)
        if err:
            self._local(err, error=True)
            self._clear_result()
            self._set_status("")
            return
        if note:
            self._local(note, error=False)
        else:
            self.localMsg.hide()
        if url != self.checked_url:
            self._check(url)

    def _local(self, text: str, error: bool) -> None:
        self.localMsg.setText(text)
        set_caption_error(self.localMsg, error)
        self.localMsg.show()

    def _clear_result(self) -> None:
        clear_layout(self.rv)
        self.resultBox.hide()

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))      # 空的也會留間距，輸入框右邊就對不齊

    def _busy(self, on: bool) -> None:
        self.ring.setVisible(on)
        if on:
            self.ring.start()
        else:
            self.ring.stop()

    def _check(self, url: str) -> None:
        self.req += 1
        rid = self.req
        self.checked_url = url
        self.result = None
        self._clear_result()
        self._busy(True)
        self._set_status("檢查中…")
        set_caption_error(self.status, False)

        def done(r: services.CheckResult):
            if rid != self.req:
                return               # 網址已經改了，舊結果不要
            self._busy(False)
            self.result = r
            self._show_result(r)

        def fail(e):
            if rid != self.req:
                return
            self._busy(False)
            self._set_status("")
            self.resultBox.show()
            self.rv.addWidget(_bar("error", "檢查時發生錯誤", str(e)))

        run_bg(lambda: services.preview_source(url), done, fail, owner=self)

    # ---------- 結果 ----------

    def _show_result(self, r: services.CheckResult) -> None:
        self._clear_result()
        self.resultBox.show()
        if not r.ok:
            self._set_status("不能加入")
            set_caption_error(self.status, True)
            p = r.problem or {}
            code = p.get("code", "")
            text = p.get("detail") or r.message
            if p.get("hint"):
                text += f"\n可以這樣做：{p['hint']}"
            bar = _bar("warning" if code in RETRYABLE else "error",
                       f"不能加入：{p.get('title') or '這個網址抓不到新聞'}", text)
            if code in RETRYABLE:
                retry = PushButton("再試一次")
                retry.clicked.connect(self._check_now)
                bar.addWidget(retry)
            self.rv.addWidget(bar)
            if p.get("choices"):
                self.rv.addWidget(caption("改加這個："))
                btns = []
                for c in p["choices"]:
                    btn = PillPushButton(short(c["name"]))
                    btn.setCheckable(False)
                    btn.setToolTip(c["url"])
                    btn.clicked.connect(lambda _=False, u=c["url"]: self._pick(u))
                    btns.append(btn)
                self.rv.addWidget(flow(btns))
            return

        self._set_status("✓ 可以抓取")
        set_caption_error(self.status, False)
        self.rv.addWidget(_bar("success", "可以抓取", strategy_text(r.strategy)))
        if r.note:
            self.rv.addWidget(_bar("warning", "注意", r.note))
        if r.samples:
            self.rv.addWidget(caption(f"找到的文章（前 {min(5, len(r.samples))} 則）"))
            self.rv.addWidget(bullets([x["title"] for x in r.samples[:5]], secondary=True, spacing=2))

        self.rv.addWidget(caption("類型"))
        self.kind = SegmentedWidget()
        for k in kinds.KINDS.values():
            self.kind.addItem(k.key, k.label, lambda: self._kind_note())
        self.kind.setCurrentItem(r.site_type)
        self.kind.setFixedWidth(96 * len(kinds.KINDS))
        self.rv.addWidget(self.kind)
        self.kindNote = caption()
        self.rv.addWidget(self.kindNote)
        self._kind_note()

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(body("顯示名稱", wrap=False))
        self.nameEdit = LineEdit()
        self.nameEdit.setText(r.site_name)
        self.nameEdit.setAccessibleName("顯示名稱")
        self.nameEdit.returnPressed.connect(self._add)
        row.addWidget(self.nameEdit, 1)
        self.addBtn = PrimaryPushButton(FI.ADD, "加入")
        self.addBtn.clicked.connect(self._add)
        row.addWidget(self.addBtn)
        cancel = PushButton("取消")
        cancel.clicked.connect(self.reset)
        row.addWidget(cancel)
        w = QWidget()
        w.setLayout(row)
        self.rv.addWidget(w)

    def _kind_note(self) -> None:
        self.kindNote.setText(kinds.get(self.kind.currentRouteKey()).note)

    def _add(self) -> None:
        r = self.result
        if not r or not r.ok:
            return
        try:
            services.add_source(self.checked_url, self.nameEdit.text(), r.strategy, self.kind.currentRouteKey())
        except services.ServiceError as e:
            self._local(str(e), error=True)
            return
        InfoBar.success("已加入", self.nameEdit.text() or self.checked_url, duration=2500,
                        position=InfoBarPosition.TOP_RIGHT, parent=self.window())
        self.reset()
        self.added.emit()
