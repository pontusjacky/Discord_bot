"""IG / Threads 連結 → 判斷貼文介紹的是哪個地點（店名＋城市）。不 import discord。

只處理含 IG / Threads 連結的訊息；沒有這類連結的純文字不送 LLM。
LLM 綜合三種資訊判斷：貼文摘要（帳號、內文）、貼連結那則訊息的文字、頻道裡前後的對話。
原則：LLM 只產出查詢線索；名稱與地址一律以 Places API 為準。
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from dataclasses import dataclass

import aiohttp
from google import genai
from google.genai import errors, types

from models import PlaceQuery

log = logging.getLogger(__name__)

RETRIES = 2  # 5xx 時重試次數

SOCIAL_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:"
    r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/[\w-]+"   # IG 貼文 / Reels
    r"|threads\.(?:net|com)/@[\w.]+/post/[\w-]+"              # Threads 串文
    r")/?[^\s<>]*",
    re.I,
)
# 用機器人 UA：IG / Threads 對它會回傳 og 摘要；偽裝瀏覽器反而拿不到
FETCH_UA = "Mozilla/5.0 (compatible; places-bot)"

SYSTEM_PROMPT = """你在協助朋友群組整理「想去的地點」。成員會在頻道貼 Instagram 或 Threads 貼文連結，通常是在介紹某個店家、餐廳或景點。
你的任務：判斷每個連結介紹的是哪個地點，輸出可以拿去 Google 地圖搜尋的線索。

可用的資訊：
1. 【貼文摘要】貼文帳號與內文（可能抓不到）。內文常出現店名、📍地址、所在城市、#hashtag。
2. 【貼連結的訊息】成員貼連結時寫的文字，例如「這間台中的好想去」、「第二張那間」。
3. 【前後對話】同頻道前後的訊息，可能補充城市、店名，或說明想去的是貼文裡的哪一間。

判斷規則：
- 以貼文內容為主，用成員的文字與對話判斷他們指的是哪個地點、在哪個城市。
- 成員的文字和貼文衝突時（例如貼文介紹多間，成員只說想去其中一間），以成員的意思為準。
- 貼文介紹多個地點且成員沒指定時，全部列出。
- 帳號名稱本身常常就是店名（例如 @xxx_cafe），可以當作線索。
- name 填店名或景點名；city 填城市或地區，不確定就留空字串。不要輸出地址。
- 看不出具體地點（例如抓不到貼文內容、成員也沒提店名）時，回傳空陣列，不要猜。"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "places": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "city": {"type": "string"}},
                "required": ["name", "city"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["places"],
    "additionalProperties": False,
}

_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR_RE = re.compile(r'(property|name|content)\s*=\s*"([^"]*)"|(property|name|content)\s*=\s*\'([^\']*)\'', re.I)


@dataclass
class ContextMessage:
    author: str
    text: str
    is_target: bool = False  # 是否就是貼 IG 連結的那則


def find_social_urls(text: str) -> list[str]:
    """找出 IG 貼文 / Reels、Threads 串文連結（保持順序、去重）。"""
    seen: dict[str, None] = {}
    for m in SOCIAL_URL_RE.finditer(text):
        seen.setdefault(m.group(0).rstrip(").,>"), None)
    return list(seen)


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


def build_prompt(previews: dict[str, dict[str, str]], context: list[ContextMessage]) -> str:
    """組出送給 LLM 的內容。純函式，方便測試。"""
    parts = []
    for i, (url, meta) in enumerate(previews.items(), 1):
        if meta:
            body = "\n".join(f"{k}: {v}" for k, v in meta.items())
        else:
            body = "（抓不到貼文內容）"
        parts.append(f"【貼文摘要 {i}】{url}\n{body}")
    target = [c for c in context if c.is_target]
    others = [c for c in context if not c.is_target]
    if target:
        parts.append("【貼連結的訊息】\n" + "\n".join(f"{c.author}：{c.text}" for c in target))
    if others:
        parts.append("【前後對話】（由舊到新）\n" + "\n".join(
            f"{'→ ' if c.is_target else ''}{c.author}：{c.text}" for c in context))
    return "\n\n".join(parts)


def parse_llm_output(text: str) -> list[PlaceQuery]:
    """解析 LLM 回傳的 JSON。純函式，方便測試。"""
    data = json.loads(text)
    out: list[PlaceQuery] = []
    for item in data.get("places", []):
        name = (item.get("name") or "").strip()
        if name:
            out.append(PlaceQuery(name=name, city=(item.get("city") or "").strip()))
    return out


class LLMService:
    """使用 Google Gemini。"""

    def __init__(self, api_key: str, model: str = "gemini-3.1-flash-lite"):
        self._client = genai.Client(api_key=api_key)
        self._model = model

    async def fetch_preview(self, url: str) -> dict[str, str]:
        """抓 IG / Threads 貼文的 og 摘要（帳號、內文）。私人帳號或被擋時回傳空 dict。"""
        clean = url.split("?", 1)[0]  # 去掉 ?igsh= 等追蹤參數
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                async with http.get(clean, headers={"User-Agent": FETCH_UA, "Accept-Language": "zh-TW,zh;q=0.9"}) as resp:
                    if resp.status != 200:
                        return {}
                    page = await resp.text(errors="ignore")
        except (aiohttp.ClientError, TimeoutError):
            return {}
        return parse_og_meta(page)

    async def places_from_posts(self, urls: list[str], context: list[ContextMessage]) -> list[PlaceQuery]:
        """IG / Threads 連結＋上下文 → 地點查詢線索。"""
        previews = {url: await self.fetch_preview(url) for url in urls[:3]}
        if not any(previews.values()):
            log.info("抓不到貼文內容，只用文字判斷")
        return await self._ask(build_prompt(previews, context))

    async def _ask(self, content: str) -> list[PlaceQuery]:
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_json_schema=OUTPUT_SCHEMA,
            temperature=0,
        )
        response = None
        for attempt in range(1, RETRIES + 2):
            try:
                response = await self._client.aio.models.generate_content(
                    model=self._model, contents=content, config=config
                )
                break
            except errors.ServerError as e:  # 5xx（常見 503 忙碌）：等一下再試
                if attempt > RETRIES:
                    log.warning("Gemini 伺服器錯誤 code=%s，重試 %d 次仍失敗", e.code, RETRIES)
                    return []
                await asyncio.sleep(2 * attempt)
            except errors.ClientError as e:  # 4xx：Key 錯誤、模型名稱錯誤、額度用完 → 重試沒用
                log.warning("Gemini 請求被拒 code=%s：%s", e.code, e.message)
                return []
            except errors.APIError as e:
                log.warning("Gemini 呼叫失敗 code=%s", e.code)
                return []

        try:
            return parse_llm_output(response.text or "")
        except (json.JSONDecodeError, AttributeError):
            log.warning("Gemini 回傳格式錯誤")
            return []
