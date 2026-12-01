"""網頁連結 → 標題與摘要。不 import discord。

AI 本身打不開連結，所以由這裡先抓網頁的 og:title / og:description（沒有就用 <title> 與 description）：
- 記錄地點：IG、Threads、YouTube、部落格、新聞等連結的摘要，交給 AI 判斷介紹的是哪間店。
- 聊天：整理成「[連結：標題｜摘要]」放進訊息裡。
YouTube 的網頁太大（標題在 850KB 之後），改用官方 oEmbed 拿標題與頻道名稱。

安全：這是機器人替使用者去抓網址，要防止有人貼內部網址（例如 GCP 的 metadata 伺服器 169.254.169.254）
來探測 VM。所以只允許 http/https、只連公開 IP、轉址逐一檢查、限制大小與時間。
"""
from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import re
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp

from services.maps import find_maps_urls

log = logging.getLogger(__name__)

# 用機器人 UA：IG / Threads 對它會回傳 og 摘要；偽裝瀏覽器反而拿不到
FETCH_UA = "Mozilla/5.0 (compatible; places-bot)"

# 遇到空白或全形標點就斷開（中文句子常把網址和「。」黏在一起），但保留中文網址本身
URL_RE = re.compile(r"https?://[^\s<>\"'`，。！？、；：（）「」『』【】]+")
MAX_LINKS = 3  # 一則訊息最多抓幾個連結
TIMEOUT_SECONDS = 8  # 每個連結最多等幾秒
MAX_BYTES = 512_000  # 最多讀多少 HTML（標題都在 <head>，不用整頁）
MAX_REDIRECTS = 3
RAW_TITLE_MAX = 200  # 抓回來先保留的長度（記錄地點時 IG 內文很重要，不要切太短）
RAW_DESC_MAX = 1000
CACHE_MAX = 300
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
YOUTUBE_OEMBED = "https://www.youtube.com/oembed"
# 不算「介紹地點的連結」：Discord 自己的連結、GIF、附件網址
IGNORED_HOSTS = ("discord.com", "discordapp.com", "discord.gg", "discordapp.net",
                 "tenor.com", "giphy.com")
# 這些網站要去掉 ?igsh= 之類的追蹤參數（參數對內容沒影響，去掉才能共用快取）
STRIP_QUERY_HOSTS = ("instagram.com", "threads.net", "threads.com")

_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR_RE = re.compile(r'(property|name|content)\s*=\s*"([^"]*)"|(property|name|content)\s*=\s*\'([^\']*)\'', re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_DESC_RE = re.compile(
    r'<meta\b[^>]*name\s*=\s*["\']description["\'][^>]*content\s*=\s*["\']([^"\']*)["\']'
    r'|<meta\b[^>]*content\s*=\s*["\']([^"\']*)["\'][^>]*name\s*=\s*["\']description["\']',
    re.I,
)


def find_urls(text: str) -> list[str]:
    """找出訊息裡的網址（保持順序、去重），去掉黏在後面的標點。"""
    seen: dict[str, None] = {}
    for m in URL_RE.finditer(text or ""):
        seen.setdefault(m.group(0).rstrip(").,;:!?>]}，。！？、）」』"), None)
    return list(seen)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _host_in(host: str, domains: tuple[str, ...] | set[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def find_post_urls(text: str) -> list[str]:
    """可能在介紹地點的連結：IG、Threads、YouTube、部落格、新聞…（Google Maps 連結另外處理，不算在內）。"""
    # 不能用字串完全相等來排除：手機分享的 Maps 短網址常帶 ?g_st=ic，find_maps_urls 只取到 ? 前面，
    # 字串不同就會被當成一般連結丟給 AI 亂猜地點。所以逐一檢查「這個網址本身是不是 Maps」
    return [u for u in find_urls(text) if not find_maps_urls(u) and not _host_in(_host(u), IGNORED_HOSTS)]


def clean_url(url: str) -> str:
    """IG / Threads 去掉追蹤參數；其他網址不動（例如 YouTube 的 ?v= 是必要的）。"""
    return url.split("?", 1)[0] if _host_in(_host(url), STRIP_QUERY_HOSTS) else url


def site_label(url: str) -> str:
    """給 AI 看的來源名稱。"""
    host = _host(url)
    if _host_in(host, ("instagram.com",)):
        return "IG 貼文"
    if _host_in(host, ("threads.net", "threads.com")):
        return "Threads 貼文"
    if host in YOUTUBE_HOSTS:
        return "YouTube"
    return "連結"


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", html.unescape(text or "")).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_og_meta(page: str) -> dict[str, str]:
    """從 HTML 取 og:title / og:description（屬性順序不拘），並還原 HTML 實體。"""
    out: dict[str, str] = {}
    for tag in _META_TAG_RE.findall(page):
        attrs = {}
        for m in _ATTR_RE.finditer(tag):
            key = (m.group(1) or m.group(3)).lower()
            attrs[key] = m.group(2) if m.group(2) is not None else m.group(4)
        prop = attrs.get("property") or attrs.get("name") or ""
        if prop in ("og:title", "og:description") and attrs.get("content"):
            out[prop[3:]] = html.unescape(attrs["content"])
    return out


def parse_page(page: str) -> tuple[str, str]:
    """HTML → (標題, 摘要)。優先 og:，沒有就用 <title> 與 meta description。純函式，方便測試。"""
    og = parse_og_meta(page)
    title = og.get("title", "")
    desc = og.get("description", "")
    if not title and (m := _TITLE_RE.search(page)):
        title = m.group(1)
    if not desc and (m := _DESC_RE.search(page)):
        desc = m.group(1) or m.group(2) or ""
    return _short(title, RAW_TITLE_MAX), _short(desc, RAW_DESC_MAX)


def format_preview(title: str, desc: str, label: str = "連結", title_max: int = 80, desc_max: int = 120) -> str:
    """(標題, 摘要) → 「[連結：標題｜摘要]」；都沒有就是「[連結]」。label 例如「IG 貼文」「YouTube」。"""
    body = "｜".join(x for x in (_short(title, title_max), _short(desc, desc_max)) if x)
    return f"[{label}：{body}]" if body else f"[{label}]"


def is_public_ip(ip: str) -> bool:
    """只允許公開網路位址：擋掉內網、本機、link-local（metadata 伺服器）、保留位址等。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def _host_is_public(host: str, port: int) -> bool:
    if not host or host.lower() in {"localhost", "metadata", "metadata.google.internal"}:
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    # 每個解析出來的 IP 都要是公開的（避免一個網域同時指向公開與內部 IP）
    return bool(infos) and all(is_public_ip(info[4][0]) for info in infos)


async def _read_head(resp: aiohttp.ClientResponse) -> bytes:
    """一段一段讀，讀到 </head>（標題都在裡面）或 MAX_BYTES 就停。
    注意 read(n) 只回傳「目前收到的那一段」，不一定有 n 個 bytes，所以要用迴圈。"""
    buf = bytearray()
    while len(buf) < MAX_BYTES:
        chunk = await resp.content.read(min(65_536, MAX_BYTES - len(buf)))
        if not chunk:
            break
        buf += chunk
        if b"</head>" in buf[-len(chunk) - 7:].lower():
            break
    return bytes(buf)


class LinkPreviewer:
    """抓網頁標題與摘要，有快取。所有對外抓網頁都經過這裡（有安全檢查）。"""

    def __init__(self) -> None:
        self._cache: dict[str, dict[str, str]] = {}

    async def fetch_meta(self, url: str) -> dict[str, str]:
        """網址 → {"title": …, "description": …}；抓不到回傳空 dict。不會丟例外。"""
        url = clean_url(url)
        if url in self._cache:
            return self._cache[url]
        try:
            result = await asyncio.wait_for(self._fetch(url), TIMEOUT_SECONDS)
        except (asyncio.TimeoutError, TimeoutError):
            result = None
        except Exception:  # noqa: BLE001 — 抓不到就算了，照常進行
            log.info("抓連結標題失敗：%s", _host(url))
            result = None
        meta = {k: v for k, v in zip(("title", "description"), result or ()) if v}
        if len(self._cache) >= CACHE_MAX:
            self._cache.clear()
        self._cache[url] = meta
        return meta

    async def fetch_many(self, urls: list[str]) -> dict[str, dict[str, str]]:
        """多個網址同時抓（最多 MAX_LINKS 個），回傳 {原網址: meta}。"""
        urls = urls[:MAX_LINKS]
        results = await asyncio.gather(*(self.fetch_meta(u) for u in urls))
        return dict(zip(urls, results))

    async def preview(self, url: str) -> str:
        """一個網址 → 「[連結：標題｜摘要]」（IG 會標成「IG 貼文」等），抓不到就是「[連結]」。"""
        meta = await self.fetch_meta(url)
        social = site_label(url) in ("IG 貼文", "Threads 貼文")
        return format_preview(meta.get("title", ""), meta.get("description", ""), site_label(url),
                              desc_max=300 if social else 120)  # IG 內文常寫店名和地址，多留一點

    async def previews(self, urls: list[str]) -> dict[str, str]:
        """多個網址同時抓（最多 MAX_LINKS 個），回傳 {網址: 摘要文字}。"""
        urls = urls[:MAX_LINKS]
        results = await asyncio.gather(*(self.preview(u) for u in urls))
        return dict(zip(urls, results))

    async def _fetch(self, url: str) -> tuple[str, str] | None:
        if _host(url) in YOUTUBE_HOSTS:
            return await self._fetch_youtube(url)
        return await self._fetch_html(url)

    async def _fetch_youtube(self, url: str) -> tuple[str, str] | None:
        """YouTube 的網頁有 1.5MB，標題在很後面；改用官方 oEmbed，只回傳標題與頻道名稱。"""
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as http:
            async with http.get(YOUTUBE_OEMBED, params={"url": url, "format": "json"},
                                headers={"User-Agent": FETCH_UA}) as resp:
                if resp.status != 200:
                    return None  # 私人、已刪除或不是影片網址
                data = await resp.json(content_type=None)
        title = _short(str(data.get("title") or ""), RAW_TITLE_MAX)
        author = _short(str(data.get("author_name") or ""), 60)
        return (title, f"YouTube 影片，頻道：{author}" if author else "YouTube 影片") if title else None

    async def _fetch_html(self, url: str) -> tuple[str, str] | None:
        headers = {"User-Agent": FETCH_UA, "Accept": "text/html,application/xhtml+xml",
                   "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as http:
            for _ in range(MAX_REDIRECTS + 1):
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https"):
                    return None
                port = parts.port or (443 if parts.scheme == "https" else 80)
                if not await _host_is_public(parts.hostname or "", port):
                    log.info("略過非公開網址：%s", parts.hostname)
                    return None
                # 自己處理轉址，每一站都檢查是不是公開網址
                async with http.get(url, headers=headers, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308) and "Location" in resp.headers:
                        url = urljoin(url, resp.headers["Location"])
                        continue
                    if resp.status != 200 or "html" not in resp.headers.get("Content-Type", "").lower():
                        return None
                    raw = await _read_head(resp)
                    try:
                        page = raw.decode(resp.charset or "utf-8", errors="ignore")
                    except LookupError:  # 網站給了不認識的編碼
                        page = raw.decode("utf-8", errors="ignore")
                    title, desc = parse_page(page)
                    return (title, desc) if title or desc else None
        return None
