"""HTTP 抓取，處理編碼。"""
from __future__ import annotations

import re

import httpx

# 老實報上自己的名字，不要假裝成 Chrome：程式的連線方式和真的 Chrome 不一樣，
# 自稱 Chrome 反而會被 Cloudflare 當成假冒的瀏覽器擋下（osu! 論壇就是這樣）。
# 網站如果連老實的程式也不讓讀，就尊重它，不要想辦法繞過。
HEADERS = {
    "User-Agent": "Newses/1.0 (personal news reader)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}

_client: httpx.Client | None = None


def client() -> httpx.Client:
    global _client
    if _client is None:
        cookies = httpx.Cookies()
        cookies.set("over18", "1", domain=".ptt.cc")  # PTT 部分看板（八卦板等）要先確認已滿 18 歲
        _client = httpx.Client(headers=HEADERS, cookies=cookies, timeout=20, follow_redirects=True)
    return _client


class FetchResult:
    def __init__(self, url: str, status: int, content_type: str, body: bytes, text: str):
        self.url = url
        self.status = status
        self.content_type = content_type
        self.body = body
        self.text = text


_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)
_XML_ENC = re.compile(rb"""<\?xml[^>]+encoding=["']([\w-]+)""", re.I)


def _decode(r: httpx.Response) -> str:
    if r.charset_encoding:
        return r.text
    head = r.content[:4096]
    m = _META_CHARSET.search(head) or _XML_ENC.search(head)
    enc = m.group(1).decode() if m else "utf-8"
    if enc.lower() in ("big5", "big-5"):
        enc = "cp950"
    try:
        return r.content.decode(enc, errors="replace")
    except LookupError:
        return r.content.decode("utf-8", errors="replace")


def get(url: str) -> FetchResult:
    r = client().get(url)
    r.raise_for_status()
    return FetchResult(
        url=str(r.url),
        status=r.status_code,
        content_type=r.headers.get("content-type", ""),
        body=r.content,
        text=_decode(r),
    )
