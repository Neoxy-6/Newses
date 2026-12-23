"""更新 Newses。

安裝版：到「更新來源」看 latest.json，有新版就下載安裝檔、核對 SHA-256，再讓它在背景換掉程式並重新開啟。
更新來源在打包時寫進 build.json，可以是 https 網址（例如 GitHub Releases）或這台電腦上的資料夾。
原始碼版：程式檔改過，重新啟動就是更新。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config

MANIFEST = "latest.json"
_DETACHED = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


class UpdateError(Exception):
    pass


def _feed() -> str:
    env = os.environ.get("NEWSES_UPDATE_FEED")
    if env:
        return env
    try:
        return json.loads((config.RESOURCE_DIR / "build.json").read_text(encoding="utf-8")).get("feed", "")
    except (OSError, ValueError):
        return ""


def _version(v: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+(\.\d+){1,3}", v or ""):
        raise UpdateError("更新資訊看不懂")
    return tuple(int(x) for x in v.split("."))


# ---------------- 原始碼版 ----------------

def _code_stamp() -> float:
    root = Path(__file__).resolve().parents[1]
    return max((f.stat().st_mtime for ext in ("*.py", "*.j2") for f in root.rglob(ext)), default=0.0)


_started = 0.0 if config.FROZEN else _code_stamp()


def _code_changed() -> bool:
    """程式檔在 Newses 開著時改過；剛改完的先等一下，避免只改到一半就重新啟動。"""
    try:
        now = _code_stamp()
    except OSError:      # 正在換檔案
        return False
    return now > _started and time.time() - now > 20


# ---------------- 檢查 ----------------

def check() -> dict | None:
    """有更新就回傳 {"version", …}，沒有回傳 None；查不到丟 UpdateError。"""
    if not config.FROZEN:
        return {"version": "", "key": str(_code_stamp()), "restart": True} if _code_changed() else None
    feed = _feed()
    if not feed:
        raise UpdateError("這個版本沒有設定更新來源")
    try:
        if feed.startswith("https://"):
            import httpx

            r = httpx.get(f"{feed.rstrip('/')}/{MANIFEST}", timeout=15, follow_redirects=True)
            r.raise_for_status()
            info = r.json()
        elif "://" in feed:
            raise UpdateError("更新來源必須是 https")
        else:
            info = json.loads((Path(feed) / MANIFEST).read_text(encoding="utf-8"))
    except UpdateError:
        raise
    except Exception as e:  # noqa: BLE001
        raise UpdateError("連不上更新來源") from e
    if not isinstance(info, dict) or not re.fullmatch(r"[\w.-]+\.exe", str(info.get("file"))) \
            or not re.fullmatch(r"[0-9a-f]{64}", str(info.get("sha256"))):
        raise UpdateError("更新資訊看不懂")
    if _version(str(info.get("version"))) <= _version(config.APP_VERSION):
        return None
    return {"version": info["version"], "key": info["version"], "file": info["file"], "sha256": info["sha256"], "feed": feed}


# ---------------- 下載、安裝 ----------------

def download(info: dict, on_progress=lambda done, total: None) -> Path:
    """下載安裝檔並核對內容；對不上就刪掉。"""
    folder = config.DATA_DIR / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.exe"):
        old.unlink(missing_ok=True)
    to = folder / info["file"]
    try:
        with open(to, "wb") as out:
            if info["feed"].startswith("https://"):
                import httpx

                with httpx.stream("GET", f"{info['feed'].rstrip('/')}/{info['file']}", timeout=60,
                                  follow_redirects=True) as r:
                    r.raise_for_status()
                    total, done = int(r.headers.get("content-length") or 0), 0
                    for part in r.iter_bytes(1 << 20):
                        out.write(part)
                        done += len(part)
                        on_progress(done, total)
            else:
                with open(Path(info["feed"]) / info["file"], "rb") as src:
                    shutil.copyfileobj(src, out, 1 << 20)
        h = hashlib.sha256()
        with open(to, "rb") as f:
            while part := f.read(1 << 20):
                h.update(part)
    except Exception as e:  # noqa: BLE001
        to.unlink(missing_ok=True)
        raise UpdateError("下載更新失敗") from e
    if h.hexdigest() != info["sha256"]:
        to.unlink(missing_ok=True)
        raise UpdateError("下載的檔案不完整或被改過，沒有安裝")
    return to


def launch(setup: Path | None) -> None:
    """啟動安裝檔（原始碼版是啟動新的 Newses）；它會等這個 Newses 結束。呼叫後要馬上結束程式。"""
    if setup is None:
        pyw = Path(sys.executable).with_name("pythonw.exe")
        args = [str(pyw), str(Path(__file__).resolve().parents[2] / "Newses.pyw"), f"--after={os.getpid()}"]
    else:
        args = [str(setup), "/S", "/RUN", f"/PID={os.getpid()}", f"/DIR={Path(sys.executable).parent}"]
    subprocess.Popen(args, creationflags=_DETACHED, close_fds=True, cwd=str(config.DATA_DIR))


def wait_for(pid: int, seconds: float = 25) -> None:
    """等舊的 Newses 結束。"""
    import psutil

    try:
        psutil.Process(pid).wait(seconds)
    except (psutil.NoSuchProcess, psutil.TimeoutExpired):
        pass
