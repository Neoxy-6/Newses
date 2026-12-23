"""跟著 Windows 的深淺色與強調色。"""
from __future__ import annotations

import sys

from PySide6.QtGui import QColor
from qfluentwidgets import Theme, isDarkTheme, qconfig, setTheme, setThemeColor

DEFAULT = {"light": "#005FB8", "dark": "#60CDFF"}  # Windows 11 預設藍


def _accent_palette() -> dict:
    """Windows 設定裡選的強調色：淺色模式用較深的、深色模式用較亮的（和 Windows 內建 App 一樣）。"""
    if sys.platform != "win32":
        return DEFAULT
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as k:
            raw = winreg.QueryValueEx(k, "AccentPalette")[0]
    except OSError:
        return DEFAULT
    if not raw or len(raw) < 28:
        return DEFAULT
    hexes = ["#{:02X}{:02X}{:02X}".format(*raw[i * 4:i * 4 + 3]) for i in range(7)]
    # 順序：light3 light2 light1 base dark1 dark2 dark3
    return {"light": hexes[4], "dark": hexes[1]}


def apply_accent() -> None:
    pal = _accent_palette()
    setThemeColor(QColor(pal["dark" if isDarkTheme() else "light"]))


def init_theme() -> None:
    setTheme(Theme.AUTO)
    apply_accent()
    qconfig.themeChanged.connect(lambda _t: apply_accent())
