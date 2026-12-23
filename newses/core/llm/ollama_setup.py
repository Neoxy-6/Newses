"""幫一般使用者處理 Ollama（AI 引擎）：找執行檔、啟動服務。

電腦上已經裝了 Ollama 就用那個；沒有的話，第一次啟動時下載官方的免安裝版，放在 Newses 資料夾的 engine/ollama，
只在 Newses 開著時執行，結束 Newses 就一起關掉。不會有安裝畫面、系統匣圖示，也不會開機自動啟動。
模型存在 Ollama 預設的位置（使用者資料夾的 .ollama），之後改裝正式版 Ollama 也不用重新下載。"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

import httpx
import psutil

from .. import config
from . import client

INSTALLER_URL = "https://ollama.com/download/OllamaSetup.exe"
RUNTIME_URL = "https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip"
NEED_FREE_GB = 5          # 下載檔約 1.8 GB，解壓後約 2.5 GB，過程中兩者同時存在
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def engine_dir() -> Path:
    return config.DATA_DIR / "engine"


def bundled_exe() -> str | None:
    exe = engine_dir() / "ollama" / "ollama.exe"
    return str(exe) if exe.exists() else None


def system_exe() -> str | None:
    """使用者自己裝的 Ollama。"""
    exe = shutil.which("ollama")
    if exe:
        return exe
    if sys.platform == "win32":
        cand = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        if cand.exists():
            return str(cand)
    return None


def find_exe() -> str | None:
    return system_exe() or bundled_exe()


def engine_kind() -> str | None:
    """"system"：使用者自己裝的 Ollama；"bundled"：Newses 下載的；None：都沒有。"""
    return "system" if system_exe() else ("bundled" if bundled_exe() else None)


# ---------------- 加速分析：讓 Ollama 同時處理多則 ----------------
# 每多處理一則要多約 1.2 GB 顯示卡記憶體（8B 模型、8K 上下文），所以依顯示卡大小決定同時幾則。
PARALLEL_KEY, FLASH_KEY = "OLLAMA_NUM_PARALLEL", "OLLAMA_FLASH_ATTENTION"


def recommended_parallel(vram_gb: float) -> int:
    """依顯示卡記憶體決定同時處理幾則；1 代表不建議開（記憶體不夠反而會變慢）。"""
    if vram_gb >= 11:
        return 4
    if vram_gb >= 8:
        return 2
    return 1


def speed_env(parallel: int) -> dict[str, str]:
    return {PARALLEL_KEY: str(parallel), FLASH_KEY: "1"}


def _is_local(url: str) -> bool:
    host = re.sub(r"^\w+://", "", url).split("/")[0].rsplit(":", 1)[0].strip("[]").lower()
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _ollama_procs() -> tuple[psutil.Process | None, psutil.Process | None]:
    """（Ollama 桌面程式, ollama serve 服務）。"""
    app = serve = None
    for p in psutil.process_iter(["name", "cmdline"]):
        name = (p.info["name"] or "").lower()
        if name == "ollama app.exe":
            app = p
        elif name in ("ollama.exe", "ollama") and "serve" in (p.info["cmdline"] or []):
            serve = p
    return app, serve


def _parallel_from_log(pid: int) -> int | None:
    """Ollama 桌面程式會把服務的設定寫在 server.log 第一行。"""
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Ollama"
    try:
        if int((base / "ollama.pid").read_text().strip()) != pid:
            return None
        with open(base / "server.log", encoding="utf-8", errors="replace") as f:
            for _ in range(20):
                m = re.search(r"OLLAMA_NUM_PARALLEL:(\d+)", f.readline())
                if m:
                    return int(m.group(1))
    except (OSError, ValueError):
        pass
    return None


def speed_status(vram_gb: float) -> dict:
    """目前執行中的 Ollama 一次能處理幾則。

    parallel：目前值（0 = Ollama 預設，一次 1 則；None = 看不出來）
    recommended：建議值；supported：這台電腦能不能由 Newses 幫忙設定
    """
    rec = recommended_parallel(vram_gb)
    out = {"parallel": None, "recommended": rec, "on": False,
           "supported": sys.platform == "win32" and rec > 1 and _is_local(client.base_url())}
    _app, serve = _ollama_procs()
    if serve is None:
        return out
    val: int | None
    try:
        raw = serve.environ().get(PARALLEL_KEY)   # 同一個使用者的程式可以直接讀環境變數
        val = int(raw) if raw else 0
    except (psutil.Error, OSError, ValueError):
        val = _parallel_from_log(serve.pid)
    out["parallel"] = val
    out["on"] = bool(val and val > 1)
    return out


def _set_user_env(values: dict[str, str | None]) -> None:
    """寫入 Windows 使用者環境變數（None = 刪除），並通知其他程式重新讀取。"""
    import ctypes
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        for name, val in values.items():
            if val is None:
                try:
                    winreg.DeleteValue(k, name)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
    for name, val in values.items():
        if val is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = val
    # WM_SETTINGCHANGE，讓檔案總管之後開的程式（包含下次開機自動啟動的 Ollama）拿到新值
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 3000, None)


def _wait_running(wait: float) -> bool:
    deadline = time.time() + wait
    while time.time() < deadline:
        if client.status()["running"]:
            return True
        time.sleep(0.5)
    return False


def restart_server(wait: float = 40) -> bool:
    """關掉 Ollama 再用目前的環境變數重新開啟（原本是桌面程式就重開桌面程式）。"""
    app, serve = _ollama_procs()
    relaunch = None
    if app is not None:
        try:
            relaunch = app.cmdline()          # 通常是 "ollama app.exe --hide --fast-startup"，不會跳出視窗
        except psutil.Error:
            relaunch = None
    victims = [p for p in (app, serve) if p is not None]
    for p in victims:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(victims, timeout=10)
    if relaunch:
        subprocess.Popen(relaunch, env={**os.environ}, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=0x00000008 | 0x00000200)   # DETACHED_PROCESS | NEW_PROCESS_GROUP
        return _wait_running(wait)
    return start_server(wait)


def _speed_file() -> Path:
    return engine_dir() / "speed.json"


def _bundled_speed_env() -> dict[str, str]:
    import json

    try:
        n = int(json.loads(_speed_file().read_text(encoding="utf-8")).get("parallel", 1))
    except FileNotFoundError:
        # 內建引擎沒設定過：直接依顯示卡開加速（只影響 Newses 自己的引擎，不用改系統設定）。
        # 同時處理 4 則時，每則平均從約 8.5 秒變成 3.7 秒
        from . import hardware

        try:
            n = recommended_parallel(hardware.detect()["vram_gb"])
        except Exception:  # noqa: BLE001
            n = 1
    except (OSError, ValueError, AttributeError):
        return {}
    return speed_env(n) if n > 1 else {}


def set_speed(parallel: int) -> bool:
    """parallel > 1 開啟加速，1 關閉，然後重新啟動 Ollama。
    內建的 Ollama 把設定存在 engine/speed.json，啟動時帶入；使用者自己裝的寫入 Windows 使用者環境變數。"""
    if engine_kind() == "bundled":
        import json

        engine_dir().mkdir(parents=True, exist_ok=True)
        _speed_file().write_text(json.dumps({"parallel": parallel}), encoding="utf-8")
        return restart_server()
    if parallel > 1:
        _set_user_env(speed_env(parallel))
    else:
        _set_user_env({PARALLEL_KEY: None, FLASH_KEY: None})
    return restart_server()


_child: subprocess.Popen | None = None   # Newses 自己啟動的內建 Ollama
_owned = False                           # 這個程式負責關掉內建 Ollama（自己啟動的，或接手上次留下的）
_start_lock = threading.Lock()


def _host_env() -> dict[str, str]:
    """內建 Ollama 聽設定裡的位址（預設 127.0.0.1:11434）。"""
    url = client.base_url()
    if not _is_local(url):
        return {}
    hostport = re.sub(r"^\w+://", "", url).split("/")[0]
    return {"OLLAMA_HOST": hostport}


def start_server(wait: float = 15) -> bool:
    """若已安裝但未執行，背景啟動 `ollama serve`。"""
    global _child, _owned
    with _start_lock:
        if client.status()["running"]:
            if not _owned and _bundled_procs():   # 上次 Newses 沒正常結束留下的內建 Ollama：接手，結束時一起關
                _owned = True
            return True
        exe = find_exe()
        if not exe:
            return False
        bundled = exe == bundled_exe()
        env = {**os.environ, **({**_host_env(), **_bundled_speed_env()} if bundled else {})}
        proc = subprocess.Popen(
            [exe, "serve"],
            env=env,
            cwd=str(Path(exe).parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )
        if bundled:
            _child, _owned = proc, True
        return _wait_running(max(wait, 30) if bundled else wait)


def _bundled_procs() -> list[psutil.Process]:
    """執行檔在 Newses 的 engine 資料夾裡的程式（內建 Ollama 和它開的模型程式）。"""
    root = str(engine_dir().resolve()).lower()
    out = []
    for p in psutil.process_iter(["name", "exe"]):
        try:
            if (p.info["exe"] or "").lower().startswith(root):
                out.append(p)
        except psutil.Error:
            pass
    return out


def stop_bundled() -> None:
    """結束 Newses 時關掉內建 Ollama：包含這次啟動的，以及上次 Newses 沒正常結束時留下來的。
    使用者自己裝的 Ollama 不動；別的 Newses 程式（例如重複開啟時那個馬上結束的）也不會去關。"""
    global _child, _owned
    if not _owned:
        return
    _child, _owned = None, False
    procs = _bundled_procs()
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _gone, alive = psutil.wait_procs(procs, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass


atexit.register(stop_bundled)


def install_runtime(on_progress: Callable[[dict], None]) -> None:
    """下載官方免安裝版 Ollama 並解壓到 engine/ollama；中斷的話下次會接著下載。完成後啟動。"""
    base = engine_dir()
    base.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(base).free / 1024 ** 3
    part = base / "ollama-windows-amd64.zip.part"
    have = part.stat().st_size if part.exists() else 0
    if free + have / 1024 ** 3 < NEED_FREE_GB:
        raise RuntimeError(f"磁碟空間不夠：需要約 {NEED_FREE_GB} GB，{base.anchor} 只剩 {free:.1f} GB")

    headers = {"Range": f"bytes={have}-"} if have else {}
    with httpx.Client(timeout=httpx.Timeout(60, read=120), follow_redirects=True) as c:
        with c.stream("GET", RUNTIME_URL, headers=headers) as r:
            if r.status_code == 416:          # 已經下載完了
                total = have
            else:
                r.raise_for_status()
                if r.status_code != 206:      # 伺服器不支援續傳：從頭來
                    have = 0
                total = have + int(r.headers.get("content-length", 0))
                with open(part, "ab" if have else "wb") as f:
                    done = have
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        on_progress({"status": "下載 AI 引擎", "total": total, "completed": done})

    on_progress({"status": "解壓縮 AI 引擎", "total": 0, "completed": 0})
    tmp, dest = base / "ollama.new", base / "ollama"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        with zipfile.ZipFile(part) as z:
            infos = z.infolist()
            size = sum(i.file_size for i in infos) or 1
            done = 0
            for i in infos:
                z.extract(i, tmp)
                done += i.file_size
                on_progress({"status": "解壓縮 AI 引擎", "total": size, "completed": done})
    except zipfile.BadZipFile:
        part.unlink(missing_ok=True)       # 下載的檔案壞了，下次重新下載
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("下載的檔案不完整，請再試一次")
    if not (tmp / "ollama.exe").exists():
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("下載的檔案裡找不到 AI 引擎，請再試一次")
    stop_bundled()
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    part.unlink(missing_ok=True)
    on_progress({"status": "啟動 AI 引擎", "total": 0, "completed": 0})
    if not start_server():
        raise RuntimeError("AI 引擎下載好了，但沒有啟動成功")


def download_and_run_installer(on_progress: Callable[[dict], None]) -> None:
    """下載官方 Ollama 安裝程式並開啟（使用者在安裝畫面按下一步即可）。"""
    target = Path(tempfile.gettempdir()) / "OllamaSetup.exe"
    with httpx.Client(timeout=None, follow_redirects=True) as c:
        with c.stream("GET", INSTALLER_URL) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length", 0))
            done = 0
            with open(target, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    on_progress({"status": "下載 Ollama 安裝程式", "total": total, "completed": done})
    on_progress({"status": "開啟安裝程式，請依畫面完成安裝"})
    os.startfile(str(target)) if sys.platform == "win32" else subprocess.Popen([str(target)])
