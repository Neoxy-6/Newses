"""論壇頁面：認出是哪一種論壇系統，把「原 PO 的文章」和「網友留言」分開抽出來。

世界上的論壇大多用同幾套系統架的（Discourse、XenForo、phpBB…），同一套系統的頁面結構一樣，
所以認得系統就能抓得準；認不出來的，再交給一般的內文抽取（extractor）。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

# (原 PO 的文章, 留言)。留言留空表示原 PO 和留言用同一種區塊，第一個就是原 PO
_LAYOUTS: list[tuple[str, str]] = [
    ("div.crawler-post div.post", ""),                          # Discourse
    ("article.message .message-body .bbWrapper", ""),           # XenForo
    (".topic_content", ".reply_content"),                       # V2EX
    (".forum_op .content", ".commentthread_comment_text"),      # Steam
    (".forum-post-content", ""),                                # osu!
    ("div.postbody div.content", ""),                           # phpBB
    (".blockpost .postmsg", ""),                                # FluxBB（Arch Linux）
    (".post_body", ""),                                         # MyBB
    (".c-article__content", ""),                                # 巴哈姆特
    ("#postContent, .post-listing .md-div", ".comment-content"),  # Lemmy
    ("[data-role=commentContent]", ""),                         # Invision
    (".js-post__content-text", ""),                             # vBulletin 5
    ("[id^=post_message_]", ""),                                # vBulletin 3、4
    (".js-discussion .js-comment-body", ""),                    # GitHub Discussions
]
_QUOTES = "blockquote, .quote, .bbCodeBlock--quote, aside.quote, .bb_blockquote, script, style, .lightbox .meta"

_GENERATOR = re.compile(r"discourse|phpbb|mybb|vbulletin|xenforo|invision|flarum|nodebb|vanilla|smf|discuz", re.I)
_MARKERS = re.compile(r'data-app="public"|<html[^>]+id="XF"|Powered by (phpBB|MyBB|vBulletin|SMF|Discuz)'
                      r'|window\.isoData|id="phpbb"', re.I)


@dataclass
class Thread:
    body: str
    comments: list[str] = field(default_factory=list)
    replies: int = 0          # 留言總數（頁面有標示就用標示的，不然是這一頁看得到的則數）


def is_forum_page(html: str) -> bool:
    """從網頁內容看是不是論壇系統（網址看不出來的，例如 community.openai.com）。"""
    soup = BeautifulSoup(html[:60000], "lxml")
    g = soup.find("meta", attrs={"name": "generator"})
    return bool(g and _GENERATOR.search(g.get("content") or "")) or bool(_MARKERS.search(html))


def _text(el) -> str:
    for q in el.select(_QUOTES):  # 引用別人的話會重複出現
        q.decompose()
    for br in el.find_all("br"):
        br.replace_with("\n")
    lines = [re.sub(r"\s+", " ", x).strip() for x in el.get_text("\n" if el.find(["p", "li", "div"]) else "").split("\n")]
    return "\n".join(x for x in lines if x)


def _marked_replies(soup: BeautifulSoup) -> int:
    """頁面用 schema.org 標示的留言總數（CommentAction 或 commentCount）。"""
    best = 0

    def walk(x, top: bool) -> None:
        nonlocal best
        if isinstance(x, list):
            for y in x:
                walk(y, top)
        elif isinstance(x, dict):
            n = x.get("commentCount")
            if "CommentAction" in str(x.get("interactionType")):
                n = x.get("userInteractionCount")
            if str(n or "").isdigit():
                best = max(best, int(n))
            for k, v in x.items():
                if k != "comment":  # 每則留言自己的統計不算
                    walk(v, False)

    for s in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(s.get_text()), True)
        except ValueError:
            continue
    return best


def parse_thread(html: str) -> Thread | None:
    """認得的論壇系統 → 原 PO 文章、留言；認不出來回傳 None。"""
    soup = BeautifulSoup(html, "lxml")
    for op_sel, re_sel in _LAYOUTS:
        ops = soup.select(op_sel)
        replies = soup.select(re_sel) if re_sel else ops[1:]
        if not ops and not replies:
            continue
        marked = _marked_replies(soup)
        body = _text(ops[0]) if ops else ""  # 只有標題或圖片的貼文
        comments = [t for t in (_text(c) for c in replies) if t]
        return Thread(body, comments, max(marked, len(replies)))
    return None
