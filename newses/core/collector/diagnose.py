"""網址檢查失敗時，找出原因並給一般使用者看得懂的說明與建議。"""
from __future__ import annotations

import re
import ssl
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx


@dataclass
class Problem:
    code: str    # 給程式判斷用
    title: str   # 一句話說出原因
    detail: str  # 補充說明
    hint: str    # 可以怎麼做
    choices: list[dict] = field(default_factory=list)  # 可以改加的網址：[{name, url}]


def from_exception(e: Exception, url: str) -> Problem:
    """連線或 HTTP 錯誤 → 原因。"""
    host = urlparse(url).hostname or url
    if isinstance(e, httpx.HTTPStatusError):
        return from_status(e.response)
    if isinstance(e, httpx.TimeoutException):
        return Problem("timeout", "網站沒有回應",
                       f"等了 20 秒，{host} 都沒有回應。",
                       "網站可能暫時很慢或故障，稍後再試一次。")
    msg = str(e).lower()
    if isinstance(e, httpx.ConnectError):
        if any(k in msg for k in ("getaddrinfo", "name or service", "nodename", "11001", "no address")):
            return Problem("dns", "找不到這個網站",
                           f"查不到「{host}」這個網域，可能網址打錯，或網站已經關閉。",
                           "檢查網址的拼字，或先用瀏覽器打開確認網址正確。")
        if "certificate" in msg or "ssl" in msg or isinstance(e.__cause__, ssl.SSLError):
            return Problem("ssl", "網站的安全憑證有問題",
                           "網站的 HTTPS 憑證無效或過期，為了安全不會讀取。",
                           "確認網址是否正確；如果是正規網站，可能是網站暫時設定錯誤，稍後再試。")
        return Problem("connect", "連不上網站",
                       f"無法連線到 {host}。",
                       "確認電腦有連上網路；網站也可能暫時故障，稍後再試。")
    if isinstance(e, httpx.TooManyRedirects):
        return Problem("redirect", "網站一直轉址",
                       "網址不斷被轉到其他頁面，通常是網站要求先登入或接受 Cookie。",
                       "改貼不用登入就能看到的公開列表頁。")
    if isinstance(e, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
        return Problem("bad_url", "網址格式不對", "這個網址無法開啟。", "請貼上以 https:// 開頭的完整網址。")
    return Problem("error", "檢查時發生錯誤", str(e) or type(e).__name__, "稍後再試一次；如果一直失敗，換一個網址試試。")


# 真正的機器人檢查頁。注意：很多正常網頁也會載入 Cloudflare 的背景腳本（/cdn-cgi/challenge-platform/），
# 或在留言區放 reCAPTCHA，所以不能只看到這些字就判斷被擋
_BOT_MARKERS = re.compile(
    r"<title>\s*(just a moment|attention required|please wait|請稍候|access denied)|cf_chl_opt|cf-chl-widget|"
    r"verify you are human|are you a robot|需要確認您的連線是安全的|請完成安全驗證|human verification|<title>\s*checking your browser|\.stile/challenge|ddos-guard|px-captcha",
    re.I,
)
# 已經是錯誤狀態碼時，條件可以放寬
_BLOCK_MARKERS = re.compile(r"captcha|challenge-platform|access denied|request blocked|bot detection", re.I)


def from_status(r: httpx.Response) -> Problem:
    code = r.status_code
    text = r.text[:20000] if r.content else ""
    if code in (401, 403, 503) and (_BOT_MARKERS.search(text) or _BLOCK_MARKERS.search(text)):
        return Problem("bot_check", "網站擋下了自動讀取",
                       "這個網站要求通過「確認你不是機器人」的檢查（例如 Cloudflare），Newses 沒辦法自動讀取。",
                       "網站主人不想讓程式讀取，Newses 不會繞過。可以找同主題、開放讀取的網站，或有 RSS 的來源。")
    if code == 401:
        return Problem("login", "需要登入才能看",
                       "這個頁面要登入帳號才能瀏覽，Newses 不會使用你的帳號登入。",
                       "改貼不用登入就能看到的公開頁面。")
    if code == 403:
        return Problem("forbidden", "網站拒絕存取（403）",
                       "網站不允許程式自動讀取這個頁面。",
                       "試試網站的 RSS 訂閱網址，或同一個網站的其他列表頁。")
    if code == 404 or code == 410:
        return Problem("not_found", "這個網頁不存在（404）",
                       "網站上找不到這個網址，可能已經搬家或刪除。",
                       "到網站首頁重新找「即時新聞」或「最新文章」列表頁，複製那一頁的網址。")
    if code == 429:
        return Problem("rate_limit", "網站限制連線次數（429）",
                       "短時間內連太多次，或網站不歡迎程式自動讀取。",
                       "等幾分鐘再試；如果一直出現，代表這個網站不允許自動讀取。")
    if code >= 500:
        return Problem("server_error", f"網站伺服器出錯（{code}）",
                       "問題出在網站那邊，不是網址的問題。",
                       "稍後再試一次。")
    return Problem("http", f"網站回應錯誤（{code}）", "網站沒有正常回傳頁面。", "確認網址正確，或稍後再試。")


def is_bot_check(html: str) -> bool:
    """這頁是「確認你不是機器人」，不是真正的內容。"""
    return bool(_BOT_MARKERS.search(html[:20000])) and len(html) < 30000


def check_page(res) -> Problem | None:
    """頁面打得開，但內容不能用：不是網頁、機器人檢查、要求登入。"""
    ctype = (res.content_type or "").lower()
    if ctype and not any(k in ctype for k in ("html", "xml", "rss", "atom", "text/plain")):
        kind = " PDF 檔" if "pdf" in ctype else "圖片" if "image" in ctype else "影片" if "video" in ctype else "檔案"
        return Problem("not_html", f"這是{kind}，不是網頁",
                       f"這個網址打開是{kind}，裡面沒有新聞列表。",
                       "改貼網站上新聞列表那一頁的網址。")
    if is_bot_check(res.text):
        return Problem("bot_check", "網站擋下了自動讀取",
                       "這個網站要求通過「確認你不是機器人」的檢查，Newses 沒辦法自動讀取。",
                       "網站主人不想讓程式讀取，Newses 不會繞過。可以找同主題、開放讀取的網站，或有 RSS 的來源。")
    path = urlparse(res.url).path.lower()
    if re.search(r"/(login|signin|sign-in|auth|account/login|member/login)", path):
        return Problem("login", "需要登入才能看",
                       "打開這個網址會被轉到登入頁，Newses 不會使用你的帳號登入。",
                       "改貼不用登入就能看到的公開頁面。")
    return None


def no_links(n_anchors: int, script_heavy: bool) -> Problem:
    """頁面上找不到成組的文章連結。"""
    if n_anchors < 10 and script_heavy:
        return Problem("needs_js", "這個網站要用瀏覽器執行程式才會顯示內容",
                       "網頁一開始幾乎是空的，新聞是之後才用 JavaScript 載入；Newses 用內建的瀏覽器引擎再試一次，還是找不到新聞列表。",
                       "看看網站有沒有 RSS 訂閱網址（常在頁面最下方），有的話貼 RSS 網址就能抓。")
    return Problem("no_list", "這頁找不到新聞列表",
                   "頁面上有連結，但看不出哪些是新聞文章。",
                   "改貼「即時新聞」「最新文章」這種一頁列出很多則新聞的列表頁。")


def few_links(n: int, is_article: bool) -> Problem:
    if is_article:
        return Problem("single_article", "這是單篇文章的網址",
                       "這個網址是一則新聞或貼文本身，不是新聞列表，所以每天不會有新的東西。",
                       "回到這篇文章所屬的分類或「即時新聞」列表頁，貼那一頁的網址。")
    return Problem("few_links", "這頁的新聞太少",
                   f"只找到 {n} 則新聞連結，每天能蒐集的太少。",
                   "改貼「即時新聞」「最新文章」這種一頁列出很多則新聞的列表頁。")
