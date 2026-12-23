"""路徑與預設設定。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Newses"
APP_VERSION = "0.2.0"

FROZEN = getattr(sys, "frozen", False)


def _data_dir() -> Path:
    env = os.environ.get("NEWSES_DATA_DIR")
    if env:
        return Path(env)
    if FROZEN:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / APP_NAME
    # 從原始碼執行時，資料放在專案根目錄的 data/
    return Path(__file__).resolve().parents[2] / "data"


def _resource_dir() -> Path:
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parents[2]


DATA_DIR = _data_dir()
DB_PATH = DATA_DIR / "newses.db"
REPORT_DIR = DATA_DIR / "reports"
RESOURCE_DIR = _resource_dir()
TEMPLATE_DIR = Path(__file__).resolve().parent / "report" / "templates"

# 固定分類（先定好一組）
CATEGORIES = [
    "政治",
    "國際",
    "財經",
    "科技",
    "社會",
    "健康醫療",
    "環境能源",
    "教育",
    "文化娛樂",
    "體育",
    "生活",
    "其他",
]

DEFAULT_SETTINGS: dict = {
    "schedule_enabled": True,
    "schedule_time": "08:00",          # 每天幾點自動蒐集（本地時間）
    "autostart": False,                # 開機自動啟動（縮到系統匣）
    "ollama_url": "http://127.0.0.1:11434",
    "model": "",                       # 空字串 = 尚未設定，首次啟動精靈會推薦
    "max_articles_per_source": 15,     # 每個來源每次最多抓幾篇新文章
    "content_char_limit": 3000,        # 送進模型的內文長度上限
    "report_hot_threshold": 4,         # 熱門程度 >= 此值列入「今日焦點」
    "setup_done": False,
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
