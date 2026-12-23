"""偵測硬體並推薦適合的模型，讓一般使用者不用自己判斷。"""
from __future__ import annotations

import shutil
import subprocess
import sys

import psutil

# 各家模型，同一家由大到小；needs_vram = 建議的獨立顯卡記憶體 (GB)，needs_ram = 只用 CPU 時建議的系統記憶體 (GB)
FAMILIES = [
    {"id": "qwen", "name": "Qwen（阿里巴巴）", "note": "中文能力強，速度快"},
    {"id": "gemma", "name": "Gemma（Google）", "note": "多語言能力強，外文新聞翻譯較好"},
]
DEFAULT_FAMILY = "qwen"   # 推薦時優先考慮的系列

MODEL_TIERS = [
    {"model": "qwen3:14b", "family": "qwen", "size_gb": 9.3, "needs_vram": 14, "needs_ram": 32, "label": "高品質"},
    {"model": "qwen3:8b", "family": "qwen", "size_gb": 5.2, "needs_vram": 8, "needs_ram": 16, "label": "標準"},
    {"model": "qwen3:4b", "family": "qwen", "size_gb": 2.5, "needs_vram": 4, "needs_ram": 12, "label": "輕量"},
    {"model": "qwen3:1.7b", "family": "qwen", "size_gb": 1.4, "needs_vram": 2, "needs_ram": 6, "label": "極輕量"},
    {"model": "gemma4:12b", "family": "gemma", "size_gb": 8.0, "needs_vram": 11, "needs_ram": 24, "label": "標準"},
    {"model": "gemma4:e4b", "family": "gemma", "size_gb": 6.6, "needs_vram": 8, "needs_ram": 16, "label": "輕量"},
]

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _nvidia_vram_gb() -> tuple[str, float] | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=_NO_WINDOW,
        ).stdout.strip().splitlines()
        if not out:
            return None
        name, mem = out[0].rsplit(",", 1)
        return name.strip(), round(float(mem) / 1024, 1)
    except Exception:
        return None


def detect() -> dict:
    ram_gb = round(psutil.virtual_memory().total / 1024**3, 1)
    gpu = _nvidia_vram_gb()
    info = {
        "ram_gb": ram_gb,
        "gpu_name": gpu[0] if gpu else "",
        "vram_gb": gpu[1] if gpu else 0.0,
        "cpu_cores": psutil.cpu_count(logical=False) or 0,
    }
    info["recommended"] = recommend(info)
    info["recommended_by_family"] = {f["id"]: m for f in FAMILIES if (m := best_fit(info, f["id"]))}
    info["tiers"] = MODEL_TIERS
    info["families"] = FAMILIES
    return info


def estimate_vram_gb(size_bytes: int) -> int:
    """從模型檔案大小估計執行時需要的顯存（實測 qwen3:8b 5.2→7.4 GB、gemma4:12b 7.4→10.4 GB）。"""
    import math

    return math.ceil(size_bytes / 1e9 * 1.35 + 0.5)


def best_fit(info: dict, family: str) -> str | None:
    """這個系列裡，這台電腦跑得動的最大模型；都跑不動就是 None。"""
    vram, ram = info["vram_gb"], info["ram_gb"]
    for t in MODEL_TIERS:
        if t["family"] == family and (vram >= t["needs_vram"] or (vram == 0 and ram >= t["needs_ram"])):
            return t["model"]
    return None


def recommend(info: dict, family: str = DEFAULT_FAMILY) -> str:
    return best_fit(info, family) or [t for t in MODEL_TIERS if t["family"] == family][-1]["model"]
