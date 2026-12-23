"""AI 模型：Ollama 安裝／啟動、依硬體推薦模型（Qwen、Gemma）、下載、選擇與測試。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (ComboBox, IndeterminateProgressBar, IndeterminateProgressRing, InfoBar, InfoBarPosition, MessageBox,
                            PrimaryPushButton, ProgressBar, PushButton, SimpleCardWidget, SwitchButton)

from ...core import services
from ...core.llm import hardware
from ..tasks import run_bg
from .common import Chip, MessageBar, body, caption, clear_layout, loading, short


def gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def _bar(severity: str, title: str, text: str = "") -> MessageBar:
    return MessageBar(severity, title, text)


class ModelPanel(QWidget):
    ready_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hw: dict = {}
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(10)
        self.v.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.v.addWidget(loading())
        self.st: dict | None = None
        self.test_result: tuple[bool, str] | None = None
        self.speed_busy = False
        self.auto_install = False   # 第一次設定：沒有 AI 引擎就自動開始下載
        self._auto_tried = False
        self.poll = QTimer(self, interval=1000)
        self.poll.timeout.connect(self.reload)

    def reload(self) -> None:
        run_bg(services.model_status, self._show, owner=self)

    def _act(self, fn) -> None:
        try:
            fn()
        except services.ServiceError as e:
            InfoBar.warning("", str(e), duration=3000, position=InfoBarPosition.TOP_RIGHT, parent=self.window())
        self.reload()

    def _progress(self, task: dict) -> None:
        what = "下載模型" if task["kind"] == "pull" else "準備 AI 引擎"
        size = f"　{gb(task['completed'])} / {gb(task['total'])}" if task["total"] else ""
        if task["status"] or size:
            self.v.addWidget(caption(f"{task['status']}{size}" if task["kind"] == "install" else f"{what}：{task['status']}{size}"))
        if task["running"]:
            pb = ProgressBar() if task["total"] else IndeterminateProgressBar()
            if task["total"]:
                pb.setRange(0, 1000)
                pb.setValue(int(task["completed"] / task["total"] * 1000))
            self.v.addWidget(pb)
        if task["error"]:
            self.v.addWidget(_bar("error", f"{what}失敗", task["error"]))

    def _show(self, st: dict) -> None:
        self.st = st
        ol, hw, task, model = st["ollama"], st["hardware"], st["task"], st["model"]
        self.hw = hw
        installed = {m["name"] for m in ol["models"]}
        self.ready_changed.emit(bool(ol["running"] and model and model in installed))
        (self.poll.start if task["running"] else self.poll.stop)()
        clear_layout(self.v)
        V = self.v

        if not ol["running"]:
            if st["ollama_installed"]:
                bar = _bar("warning", "AI 引擎還沒啟動")
                b = PrimaryPushButton("啟動")

                def start():
                    b.setEnabled(False)
                    b.setText("啟動中…")
                    run_bg(services.start_ollama, lambda _ok: self.reload(), lambda _e: self.reload(), owner=self)

                b.clicked.connect(start)
                bar.addWidget(b)
            elif task["running"] and task["kind"] == "install":
                bar = _bar("info", "正在準備 AI 引擎",
                           "約 1.7 GB")
            else:
                if self.auto_install and not self._auto_tried and not task["running"]:
                    self._auto_tried = True
                    QTimer.singleShot(0, lambda: self._act(services.install_ollama))
                bar = _bar("info", "需要下載 AI 引擎",
                           "Ollama，約 1.7 GB")
                b = PrimaryPushButton("再試一次" if task["error"] else "下載")
                b.setEnabled(not task["running"])
                b.clicked.connect(lambda: self._act(services.install_ollama))
                bar.addWidget(b)
            V.addWidget(bar)
            if task["kind"] == "install" and (task["running"] or task["error"]):
                self._progress(task)

        gpu = f"{hw['gpu_name']}（{hw['vram_gb']} GB）" if hw.get("gpu_name") else "沒有 NVIDIA 顯示卡，會用 CPU 執行（較慢）"
        engine = ""
        if ol["running"]:
            engine = f"，AI 引擎 Ollama {ol['version']}" + ("（Newses 內建）" if st.get("engine") == "bundled" else "")
        V.addWidget(caption(f"記憶體 {hw['ram_gb']} GB，{gpu}{engine}"))

        families = hw.get("families") or [{"id": None, "name": "", "note": ""}]
        for fam in families:
            tiers = [t for t in hw["tiers"] if fam["id"] is None or t.get("family") == fam["id"]]
            if fam["name"]:
                head = QHBoxLayout()
                head.setContentsMargins(2, 8, 0, 0)
                head.setSpacing(10)
                head.addWidget(body(fam["name"], wrap=False, bold=True))
                head.addWidget(caption(fam["note"], wrap=False), 0, Qt.AlignmentFlag.AlignBottom)
                head.addStretch(1)
                V.addLayout(head)
            for t in tiers:
                V.addWidget(self._tier_card(t, hw, model, installed, ol, task))

        if ol["models"]:
            row = QHBoxLayout()
            row.addWidget(body("其他已安裝的模型", wrap=False))
            box = ComboBox()
            box.addItem("選擇…", userData="")
            for m in ol["models"]:
                box.addItem(f"{short(m['name'], 36)}（{gb(m['size'])}，約需顯存 {hardware.estimate_vram_gb(m['size'])} GB）",
                            userData=m["name"])
            tier_models = {t["model"] for t in hw["tiers"]}
            if model and model not in tier_models:
                box.setCurrentIndex(next((i + 1 for i, m in enumerate(ol["models"]) if m["name"] == model), 0))
            sizes = {m["name"]: m["size"] for m in ol["models"]}
            prev = box.currentIndex()

            def pick(i: int) -> None:
                name = box.itemData(i)
                if not name:
                    return
                need = hardware.estimate_vram_gb(sizes[name])
                if self._enough(name, need, need * 2, "使用"):
                    self._choose(name)
                else:
                    box.blockSignals(True)
                    box.setCurrentIndex(prev)
                    box.blockSignals(False)

            box.currentIndexChanged.connect(pick)
            row.addWidget(box)
            row.addStretch(1)
            V.addLayout(row)

        if (task["running"] or task["error"]) and not (task["kind"] == "install" and not ol["running"]):
            self._progress(task)

        if model and ol["running"]:
            row = QHBoxLayout()
            row.setSpacing(10)
            row.addWidget(body(f"目前使用 <b>{short(model, 36)}</b>", wrap=False))
            tb = PushButton("測試")
            row.addWidget(tb)
            res = caption()
            if self.test_result:
                res.setText(self.test_result[1])
            row.addWidget(res, 1)

            def run_test():
                tb.setEnabled(False)
                tb.setText("測試中…")
                self.test_result = None

                def done(r):
                    self.test_result = r
                    self.reload()

                run_bg(services.test_model, done, lambda e: done((False, str(e))), owner=self)

            tb.clicked.connect(run_test)
            V.addLayout(row)

        sp = st.get("speed")
        if ol["running"] and sp and (sp["supported"] or sp["on"]):
            V.addWidget(self._speed_card(sp))

    def _enough(self, model: str, need_vram: int, need_ram: int, action: str) -> bool:
        """顯存（或沒有顯卡時的記憶體）不夠時先警告，使用者確定才繼續。"""
        hw = self.hw
        if not hw:  # 還沒偵測到硬體資訊，不擋
            return True
        vram, ram = hw.get("vram_gb") or 0, hw.get("ram_gb") or 0
        if vram:
            if vram >= need_vram:
                return True
            text = (f"{model} 需要顯存約 {need_vram} GB，你的顯卡只有 {vram:g} GB，分析會慢很多。")
        else:
            if ram >= need_ram:
                return True
            text = f"{model} 需要記憶體約 {need_ram} GB，你的電腦只有 {ram:g} GB，可能非常慢或失敗。"
        box = MessageBox("這台電腦可能跑不動", text + f"\n\n還是要{action}嗎？", self.window())
        box.yesButton.setText(action)
        box.cancelButton.setText("取消")
        return bool(box.exec())

    def _tier_card(self, t: dict, hw: dict, model: str, installed: set, ol: dict, task: dict) -> QWidget:
        card = SimpleCardWidget()
        h = QHBoxLayout(card)
        h.setContentsMargins(14, 10, 12, 10)
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(0)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(body(t["model"], wrap=False, bold=model == t["model"]))
        if t["model"] in (hw["recommended"], *hw.get("recommended_by_family", {}).values()):
            top.addWidget(Chip("建議", "accent"))
        top.addStretch(1)
        col.addLayout(top)
        col.addWidget(caption(f"{t['label']}　下載約 {t['size_gb']} GB　需要顯存 {t['needs_vram']} GB 以上"))
        h.addLayout(col, 1)
        have = t["model"] in installed
        if model == t["model"] and have:
            h.addWidget(caption("✓ 使用中", wrap=False))
        elif have:
            b = PushButton("使用")
            b.clicked.connect(lambda _=False, t=t: self._enough(t["model"], t["needs_vram"], t["needs_ram"], "使用")
                              and self._choose(t["model"]))
            h.addWidget(b)
        else:
            b = (PrimaryPushButton if hw["recommended"] == t["model"] else PushButton)("下載")
            b.setEnabled(ol["running"] and not task["running"])
            b.clicked.connect(lambda _=False, t=t: self._enough(t["model"], t["needs_vram"], t["needs_ram"], "下載")
                              and self._act(lambda: services.pull_model(t["model"])))
            h.addWidget(b)
        return card

    def _speed_card(self, sp: dict) -> QWidget:
        card = SimpleCardWidget()
        h = QHBoxLayout(card)
        h.setContentsMargins(14, 10, 12, 10)
        h.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(body("加速分析", wrap=False, bold=True))
        n = sp["parallel"] if sp["on"] else sp["recommended"]
        if self.speed_busy:
            text = "正在重新啟動 AI 引擎…"
        elif sp["on"]:
            text = f"一次分析 {n} 則，多用約 {round(1.2 * (n - 1))} GB 顯存"
        else:
            text = f"大約快 3 倍，多用約 {round(1.2 * (n - 1))} GB 顯存"
        col.addWidget(caption(text))
        h.addLayout(col, 1)
        if self.speed_busy:
            ring = IndeterminateProgressRing()
            ring.setFixedSize(22, 22)
            ring.setStrokeWidth(3)
            h.addWidget(ring)
            return card
        sw = SwitchButton()
        sw.setOnText("開啟")
        sw.setOffText("關閉")
        sw.setChecked(sp["on"])
        sw.checkedChanged.connect(lambda on: self._toggle_speed(on, sw))
        h.addWidget(sw)
        return card

    def _toggle_speed(self, on: bool, sw: SwitchButton) -> None:
        box = MessageBox("重新啟動 AI 引擎",
                         "大約需要 10 秒，正在使用 AI 引擎的程式會中斷。", self.window())
        box.yesButton.setText("重新啟動")
        box.cancelButton.setText("取消")
        if not box.exec():
            sw.blockSignals(True)
            sw.setChecked(not on)
            sw.blockSignals(False)
            return
        self.speed_busy = True
        self._show(self.st)   # 用目前的狀態重畫，開關換成轉圈；重新啟動期間不去查 Ollama

        def done(_r=None):
            self.speed_busy = False
            InfoBar.success("", "已開啟加速分析" if on else "已關閉加速分析",
                            duration=3000, position=InfoBarPosition.TOP_RIGHT, parent=self.window())
            self.reload()

        def fail(e):
            self.speed_busy = False
            InfoBar.warning("", str(e), duration=5000, position=InfoBarPosition.TOP_RIGHT, parent=self.window())
            self.reload()

        run_bg(lambda: services.set_speed(on), done, fail, owner=self)

    def _choose(self, model: str) -> None:
        services.save_settings({"model": model})
        self.test_result = None
        self.reload()
