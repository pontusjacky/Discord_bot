"""一般網頁連結 → 標題與摘要（給聊天用，讓 AI 知道連結在講什麼）。不 import discord。

AI 本身打不開連結，所以先抓網頁的 og:title / og:description（沒有就用 <title> 與 description），
整理成「[連結：標題｜摘要]」放進訊息裡。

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

from services.llm import FETCH_UA, parse_og_meta

log = logging.getLogger(__name__)

# 遇到空白或全形標點就斷開（中文句子常把網址和「。」黏在一起），但保留中文網址本身
URL_RE = re.compile(r"https?://[^\s<>\"'`，。！？、；：（）「」『』【】]+")
MAX_LINKS = 3  # 一則訊息最多抓幾個連結
TIMEOUT_SECONDS = 6  # 每個連結最多等幾秒
MAX_BYTES = 512_000  # 最多讀多少 HTML（標題都在 <head>，不用整頁）
MAX_REDIRECTS = 3
TITLE_MAX = 80
DESC_MAX = 120
CACHE_MAX = 300
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
YOUTUBE_OEMBED = "https://www.youtube.com/oembed"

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


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", html.unescape(text or "")).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse_page(page: str) -> tuple[str, str]:
    """HTML → (標題, 摘要)。優先 og:，沒有就用 <title> 與 meta description。純函式，方便測試。"""
    og = parse_og_meta(page)
    title = og.get("title", "")
    desc = og.get("description", "")
    if not title and (m := _TITLE_RE.search(page)):
        title = m.group(1)
    if not desc and (m := _DESC_RE.search(page)):
        desc = m.group(1) or m.group(2) or ""
    return _short(title, TITLE_MAX), _short(desc, DESC_MAX)


def format_preview(title: str, desc: str) -> str:
    """(標題, 摘要) → 「[連結：標題｜摘要]」；都沒有就是「[連結]」。"""
    body = "｜".join(x for x in (title, desc) if x)
    return f"[連結：{body}]" if body else "[連結]"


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
    """抓網頁標題與摘要，有快取。"""

    def __init__(self) -> None:
        self._cache: dict[str, str] = {}

    async def preview(self, url: str) -> str:
        """一個網址 → 「[連結：標題｜摘要]」，抓不到就是「[連結]」。不會丟例外。"""
        if url in self._cache:
            return self._cache[url]
        try:
            result = await asyncio.wait_for(self._fetch(url), TIMEOUT_SECONDS)
        except (asyncio.TimeoutError, TimeoutError):
            result = None
        except Exception:  # noqa: BLE001 — 抓不到就算了，聊天照常
            log.info("抓連結標題失敗：%s", urlsplit(url).netloc)
            result = None
        text = format_preview(*result) if result else "[連結]"
        if len(self._cache) >= CACHE_MAX:
            self._cache.clear()
        self._cache[url] = text
        return text

    async def previews(self, urls: list[str]) -> dict[str, str]:
        """多個網址同時抓（最多 MAX_LINKS 個），回傳 {網址: 摘要文字}。"""
        urls = urls[:MAX_LINKS]
        results = await asyncio.gather(*(self.preview(u) for u in urls))
        return dict(zip(urls, results))

    async def _fetch(self, url: str) -> tuple[str, str] | None:
        host = (urlsplit(url).hostname or "").lower()
        if host in YOUTUBE_HOSTS:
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
        title = _short(str(data.get("title") or ""), TITLE_MAX)
        author = _short(str(data.get("author_name") or ""), 40)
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
