"""來源類型：新聞、論壇、部落格、官方公告、研究論文。

只有「新聞」會歸併同一件事、參加當天排名、寫進今日統整；其他類型各自成篇，在日報裡各有一區。
要再加一種類型：在 KINDS 加一筆，並在 processor/analyze.py 的 KIND_PROMPTS 寫好 AI 要怎麼讀它。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(frozen=True)
class Kind:
    key: str
    label: str           # 選單、標籤上的名稱
    note: str            # 加入來源時的一句說明
    unit: str = ""       # 「另有 3 則論壇貼文」
    section: str = ""    # 日報裡的區塊標題
    why: str = "為什麼重要"   # 詳細頁這一欄的標題


KINDS: dict[str, Kind] = {k.key: k for k in (
    Kind("news", "新聞", "同一件事的報導會合併成一則"),
    Kind("official", "官方公告", "整理公告內容、對象和生效時間", "則官方公告", "官方公告", "影響與時程"),
    Kind("forum", "論壇", "整理貼文重點和網友看法", "則論壇貼文", "論壇熱議", "網友怎麼看"),
    Kind("blog", "部落格", "整理作者的看法和經驗", "篇部落格文章", "部落格"),
    Kind("research", "研究論文", "整理研究發現和限制", "篇研究論文", "研究論文", "應用與限制"),
)}
OTHERS = [k for k in KINDS.values() if k.key != "news"]  # 日報裡各自一區的類型，依顯示順序


def get(key: str | None) -> Kind:
    return KINDS.get(key or "news", KINDS["news"])


def is_news(item: dict) -> bool:
    return get(item.get("site_type")).key == "news"


def others_text(items: list[dict]) -> str:
    """「3 則官方公告、58 則論壇貼文」；沒有就是空字串。"""
    return "、".join(f"{n} {k.unit}" for k in OTHERS
                    if (n := sum(1 for s in items if s.get("site_type") == k.key)))


# ---------------- 從網址猜類型 ----------------

_FORUM_HOSTS = ("ptt.cc", "forum.gamer.com.tw", "dcard.tw", "mobile01.com", "reddit.com", "news.ycombinator.com",
                "v2ex.com", "lihkg.com", "steamcommunity.com")
_FORUM_PATH = re.compile(r"/(bbs|forum|forums|board|boards|thread|threads|discuss|discussion)s?[/.]", re.I)
_RESEARCH_HOSTS = ("arxiv.org", "biorxiv.org", "medrxiv.org", "chemrxiv.org", "ssrn.com", "openreview.net",
                   "aclanthology.org", "pubmed.ncbi.nlm.nih.gov", "journals.plos.org", "ieeexplore.ieee.org",
                   "sciencedirect.com", "mdpi.com", "frontiersin.org", "jmlr.org")
_BLOG_HOSTS = ("medium.com", "substack.com", "wordpress.com", "blogspot.com", "pixnet.net", "vocus.cc", "matters.town",
               "dev.to", "hashnode.dev", "ghost.io", "tumblr.com", "hackernoon.com")
_OFFICIAL_HOSTS = ("europa.eu", "who.int", "un.org")
_GOV = re.compile(r"(^|\.)(gov|gob|gouv|go|mil)(\.[a-z]{2})?$")
_OFFICIAL_PATH = re.compile(r"/(newsroom|press|press-?releases?|announcements?|changelog|release-?notes|releases)(/|$)", re.I)


def guess(url: str) -> str:
    """從網址猜是哪一種來源（使用者加入時可以改）。"""
    p = urlparse(url)
    host, path = (p.hostname or "").lower(), p.path + "/"

    def on(hosts) -> bool:
        return any(host == h or host.endswith("." + h) for h in hosts)

    if on(_FORUM_HOSTS) or re.match(r"(forums?|discuss|bbs)\.", host) or _FORUM_PATH.search(path):
        return "forum"
    if on(_RESEARCH_HOSTS) or host == "huggingface.co" and path.startswith("/papers/"):
        return "research"
    if on(_BLOG_HOSTS) or re.match(r"blogs?\.", host) or re.search(r"/blogs?/", path, re.I):
        return "blog"
    if on(_OFFICIAL_HOSTS) or _GOV.search(host) or _OFFICIAL_PATH.search(path):
        return "official"
    return "news"
