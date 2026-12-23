"""Windows 開機自動啟動（寫入目前使用者的 Run 機碼，啟動時直接縮到系統匣）。"""
from __future__ import annotations

import sys
from pathlib import Path

from .core import config

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE = config.APP_NAME


def _command() -> str:
    if config.FROZEN:
        return f'"{sys.executable}" --tray'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    entry = Path(__file__).resolve().parents[1] / "Newses.pyw"
    return f'"{pyw}" "{entry}" --tray'


def set_enabled(enabled: bool) -> None:
    if sys.platform != "win32":
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, VALUE, 0, winreg.REG_SZ, _command())
        else:
            try:
                winreg.DeleteValue(k, VALUE)
            except FileNotFoundError:
                pass
