"""日報「今日重點」的新聞照片：用文章網頁自己提供的分享圖（og:image），存在 data/images/日期/。

只抓要登上重點的幾則，不是每篇都抓。網站的標誌、預設圖不算照片。讀不到就沒有圖，不影響日報。
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .. import config
from . import fetch

MAX_BYTES = 6_000_000
_EXT = {"image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
# 網址看得出是標誌或預設分享圖
_NOT_PHOTO = re.compile(r"logo|icon|default|placeholder|no[-_]?(image|pic|photo)|blank|avatar|(fb|og|share|social)[-_]?(img|image|share|card)?\.",
                        re.I)


def find(url: str) -> str:
    """文章網頁的分享圖網址；沒有就回傳空字串。"""
    page = fetch.get(url)
    soup = BeautifulSoup(page.text, "lxml")
    for key in ("og:image", "og:image:url", "twitter:image"):
        m = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
        src = (m.get("content") or "").strip() if m else ""
        if src:
            src = urljoin(page.url, src)
            name = src.split("?")[0].rsplit("/", 1)[-1]
            return src if src.startswith(("http://", "https://")) and not _NOT_PHOTO.search(name) else ""
    return ""


def _download(src: str, to: Path) -> Path | None:
    with fetch.client().stream("GET", src) as r:
        r.raise_for_status()
        ext = _EXT.get(r.headers.get("content-type", "").split(";")[0].strip().lower())
        if not ext:
            return None
        data = b""
        for part in r.iter_bytes():
            data += part
            if len(data) > MAX_BYTES:
                return None
    if len(data) < 5000:      # 太小的多半是標誌或 1 像素圖
        return None
    path = to.with_suffix(ext)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def attach(points: list[dict], articles: dict[int, list[dict]], news_date: str, parallel) -> None:
    """替重點加上 image（相對於資料夾的路徑）和 image_source。articles：{事件 id: 各家報導}。"""
    folder = config.DATA_DIR / "images" / news_date

    def look(p: dict) -> tuple | None:
        if p.get("kind") in ("forum", "research"):
            return None
        for a in articles.get(p["id"], [])[:3]:
            old = next(iter(folder.glob(f"{a['id']}.*")), None)
            if old:
                return str(old), old, a
            try:
                src = find(a["url"])
            except Exception:  # noqa: BLE001  網站不讓讀、連不上：換下一家
                continue
            if src:
                return src, None, a
        return None

    found = [None if isinstance(r, Exception) else r for r in parallel(look, points)]
    used = Counter(f[0] for f in found if f)

    def save(job) -> None:
        p, f = job
        if not f or used[f[0]] > 1:   # 好幾則用同一張：網站的預設圖
            return
        src, path, a = f
        path = path or _download(src, folder / str(a["id"]))
        if path:
            p["image"] = path.relative_to(config.DATA_DIR).as_posix()
            p["image_source"] = a["source_name"]

    parallel(save, list(zip(points, found)))
