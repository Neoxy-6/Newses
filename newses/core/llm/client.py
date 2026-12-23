"""Ollama 用戶端：狀態檢查、模型清單、下載模型、結構化 JSON 輸出。"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterator

import httpx

from .. import db

try:
    import opencc  # 模型偶爾輸出簡體字，偵測到才轉繁體

    _s2tw = opencc.OpenCC("s2tw")
except Exception:  # pragma: no cover
    _s2tw = None

_CJK = re.compile(r"[一-鿿]")


class LLMError(RuntimeError):
    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw  # 模型的原始輸出（輸出被截斷、不是合法 JSON 時，呼叫端可以從中救回部分結果）


# 這些字本身也是正確的繁體字（人名、地名常見），簡轉繁時保留原字，例如「余」不能變「餘」
_KEEP = set("余干范于后台里么才松谷丑系面准斗只冲咸游周云几回")


def to_traditional(text: str) -> str:
    """把模型偶爾混入的簡體字轉成繁體，保留本來就是繁體也成立的字。"""
    if not _s2tw or not text or not _CJK.search(text):
        return text
    conv = _s2tw.convert(text)
    if len(conv) != len(text):
        return text
    return "".join(o if o in _KEEP else c for o, c in zip(text, conv))


def _deep_traditional(obj: Any) -> Any:
    if isinstance(obj, str):
        return to_traditional(obj)
    if isinstance(obj, list):
        return [_deep_traditional(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _deep_traditional(v) for k, v in obj.items()}
    return obj


def base_url() -> str:
    return db.get_settings()["ollama_url"].rstrip("/")


def current_model() -> str:
    return db.get_settings()["model"]


def status() -> dict:
    """Ollama 是否在執行、版本、已安裝模型。"""
    try:
        with httpx.Client(timeout=3) as c:
            ver = c.get(f"{base_url()}/api/version").json().get("version", "")
            tags = c.get(f"{base_url()}/api/tags").json().get("models", [])
        models = [
            {"name": m["name"], "size": m.get("size", 0), "family": m.get("details", {}).get("family", "")}
            for m in tags
        ]
        return {"running": True, "version": ver, "models": models}
    except Exception as e:
        return {"running": False, "version": "", "models": [], "error": str(e)}


def pull(model: str, on_progress: Callable[[dict], None]) -> None:
    """下載模型（串流進度）。"""
    with httpx.Client(timeout=None) as c:
        with c.stream("POST", f"{base_url()}/api/pull", json={"model": model, "stream": True}) as r:
            if r.status_code != 200:
                raise LLMError(f"下載失敗：HTTP {r.status_code}")
            for line in r.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise LLMError(data["error"])
                on_progress(data)


_think_cache: dict[str, bool] = {}


def _supports_think_flag(model: str) -> bool:
    """會「思考」的模型（qwen3、gemma4、deepseek-r1…）在結構化任務關掉思考以加速。
    問 Ollama 這個模型有沒有 thinking 能力；查不到時依名稱判斷。"""
    if model not in _think_cache:
        try:
            caps = httpx.post(f"{base_url()}/api/show", json={"model": model}, timeout=5).json().get("capabilities")
        except Exception:  # noqa: BLE001
            caps = None
        if isinstance(caps, list):
            _think_cache[model] = "thinking" in caps
        else:
            return bool(re.match(r"qwen3|gemma4|deepseek-r1|gpt-oss", model))
    return _think_cache[model]


def chat_json(
    system: str,
    user: str,
    schema: dict,
    *,
    model: str | None = None,
    temperature: float = 0.2,
    num_ctx: int = 8192,
    timeout: float = 300,
    num_predict: int | None = 3000,
) -> dict:
    """要求模型依 JSON Schema 輸出，回傳已解析並轉為繁體的 dict。
    num_predict：最多產生幾個 token（預設 3000，正常輸出遠低於此），避免模型一直重複輸出、卡到逾時。"""
    model = model or current_model()
    if not model:
        raise LLMError("尚未選擇模型，請先到「設定」完成模型設定")
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "format": schema,
        "stream": False,
        "options": {"temperature": temperature, "num_ctx": num_ctx},
    }
    if num_predict:
        payload["options"]["num_predict"] = num_predict
    if _supports_think_flag(model):
        payload["think"] = False
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.post(f"{base_url()}/api/chat", json=payload)
            if r.status_code == 400 and "think" in payload:
                payload.pop("think")
                r = c.post(f"{base_url()}/api/chat", json=payload)
    except httpx.ConnectError as e:
        raise LLMError("無法連線到 Ollama，請確認 Ollama 已啟動") from e
    except httpx.TimeoutException as e:
        raise LLMError("模型回應逾時") from e
    if r.status_code != 200:
        raise LLMError(f"模型呼叫失敗：HTTP {r.status_code} {r.text[:200]}")
    content = r.json().get("message", {}).get("content", "")
    data = _parse_json(content)
    return _deep_traditional(data)


def _parse_json(text: str) -> dict:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    raise LLMError(f"模型輸出不是合法 JSON：{text[:200]}", raw=text)


def iter_chunks(items: list, size: int) -> Iterator[list]:
    for i in range(0, len(items), size):
        yield items[i : i + size]
