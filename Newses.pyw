"""Newses 每日新聞整理：雙擊啟動（或用桌面捷徑）。

  Newses.pyw          開啟視窗
  Newses.pyw --tray   只啟動到系統匣（開機自動啟動用）
"""
import os
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# urllib3 在沒有 PySocks 時會提示 SOCKS 代理不可用；Newses 不用 SOCKS 代理
warnings.filterwarnings("ignore", message="SOCKS support in urllib3")

# 用 pythonw.exe 執行時沒有主控台，輸出改寫到記錄檔
if sys.stdout is None or sys.stderr is None:
    log_dir = Path(os.environ.get("NEWSES_DATA_DIR") or ROOT / "data")
    log_dir.mkdir(parents=True, exist_ok=True)
    log = open(log_dir / "newses.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log
    sys.stdlib = sys.stdlib_module_names 
    sys.stdout = sys.stdout

from newses.ui.app import main  # noqa: E402

main()
