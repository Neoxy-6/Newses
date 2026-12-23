"""點新聞上的標籤：關注、不感興趣、看同一個標籤的新聞。"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from qfluentwidgets import Action, FluentIcon as FI, InfoBar, InfoBarPosition, PushButton, RoundMenu

from ...core import services, tags as core_tags
from ..tasks import run_bg


class _Bus(QObject):
    changed = Signal()                 # 偏好改了：列表要重新篩選
    filter = Signal(str, str)          # 看這個標籤的新聞（kind, tag）
    manage = Signal()                  # 打開「標籤」頁


bus = _Bus()


def chip_kind(kind: str, tag: str, base: str = "neutral") -> str:
    """依使用者偏好決定標籤外觀。"""
    pref = core_tags.pref_of(kind, tag)
    return "follow" if pref == core_tags.FOLLOW else "mute" if pref == core_tags.MUTE else base


def describe(kind: str, tag: str) -> str:
    return f"{core_tags.KINDS.get(kind, '')}「{tag}」"


def set_pref(kind: str, tag: str, pref: str | None, parent, undo: bool = True) -> None:
    """存起來、通知列表、跳提示（可以復原）。"""
    old = core_tags.pref_of(kind, tag)

    def done(_r):
        bus.changed.emit()
        win = parent.window() if parent is not None else None
        if win is None:
            return
        name = describe(kind, tag)
        if pref == core_tags.FOLLOW:
            title, text = f"已關注{name}", ""
        elif pref == core_tags.MUTE:
            title, text = f"不再顯示{name}的新聞", ""
        else:
            title, text = f"已取消{name}的設定", ""
        bar = InfoBar.success(title, text, duration=5000, position=InfoBarPosition.TOP_RIGHT, parent=win)
        if undo and old != pref:
            btn = PushButton("復原")
            btn.clicked.connect(lambda: (bar.close(), set_pref(kind, tag, old, parent, undo=False)))
            bar.addWidget(btn)

    def fail(e):
        if parent is not None:
            InfoBar.error("沒有存起來", str(e), duration=5000, position=InfoBarPosition.TOP_RIGHT,
                          parent=parent.window())

    run_bg(lambda: services.set_tag_pref(kind, tag, pref), done, fail)


def show_tag_menu(kind: str, tag: str, widget, global_pos) -> None:
    pref = core_tags.pref_of(kind, tag)
    menu = RoundMenu(parent=widget)
    head = Action(FI.TAG, describe(kind, tag))
    head.setEnabled(False)
    menu.addAction(head)
    menu.addSeparator()
    if pref == core_tags.FOLLOW:
        menu.addAction(Action(FI.HEART, "取消關注", triggered=lambda: set_pref(kind, tag, None, widget)))
    else:
        menu.addAction(Action(FI.HEART, "關注", triggered=lambda: set_pref(kind, tag, core_tags.FOLLOW, widget)))
    if pref == core_tags.MUTE:
        menu.addAction(Action(FI.VIEW, "取消不感興趣", triggered=lambda: set_pref(kind, tag, None, widget)))
    else:
        menu.addAction(Action(FI.HIDE, "不感興趣", triggered=lambda: set_pref(kind, tag, core_tags.MUTE, widget)))
    menu.addSeparator()
    menu.addAction(Action(FI.FILTER, f"看所有「{tag}」的新聞", triggered=lambda: bus.filter.emit(kind, tag)))
    menu.addAction(Action(FI.SETTING, "管理標籤", triggered=bus.manage.emit))
    menu.exec(global_pos)
