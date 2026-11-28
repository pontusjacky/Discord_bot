"""從純文字（含 IG / Threads 連結）抽出「店名＋城市」。不 import discord。

原則：LLM 只負責理解文字，產出的是查詢線索；名稱與地址一律以 Places API 為準。
"""
from __future__ import annotations

import json
import logging
import re

import aiohttp
import anthropic

from models import PlaceQuery

log = logging.getLogger(__name__)

SOCIAL_URL_RE = re.compile(r"https?://(?:www\.)?(?:instagram\.com|threads\.net|threads\.com)/[^\s<>]+", re.I)

SYSTEM_PROMPT = """你負責從朋友群組「想去的地點」頻道的訊息中，找出提到的具體地點（店家、餐廳、景點等）。
只輸出可以拿去 Google 地圖搜尋的線索：店名（name）與所在城市或地區（city，不知道就留空字串）。
不要輸出地址，也不要猜測訊息裡沒有的店名。訊息若沒有提到具體地點，回傳空陣列。"""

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

_META_RE = re.compile(
    r'<meta[^>]+property=["\']og:(title|description)["\'][^>]+content=["\']([^"\']*)["\']', re.I
)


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
    def __init__(self, api_key: str, model: str = "claude-opus-5-5"):
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self._model = model

    async def fetch_social_preview(self, url: str) -> str:
        """盡力抓 IG / Threads 頁面的 og:title / og:description（常被擋，抓不到就算了）。"""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                async with http.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; places-bot)"}) as resp:
                    if resp.status != 200:
                        return ""
                    html = await resp.text(errors="ignore")
        except (aiohttp.ClientError, TimeoutError):
            return ""
        return "\n".join(f"{k}: {v}" for k, v in _META_RE.findall(html))

    async def extract_places(self, text: str) -> list[PlaceQuery]:
        previews = []
        for url in SOCIAL_URL_RE.findall(text)[:3]:
            preview = await self.fetch_social_preview(url)
            if preview:
                previews.append(f"[{url} 的頁面摘要]\n{preview}")
        content = f"訊息：\n{text}"
        if previews:
            content += "\n\n" + "\n\n".join(previews)

        try:
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=2048,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError:
            log.warning("LLM 速率限制，略過這則訊息")
            return []
        except anthropic.APIStatusError as e:
            log.warning("LLM 呼叫失敗 status=%s", e.status_code)
            return []
        except anthropic.APIConnectionError:
            log.warning("LLM 連線失敗")
            return []

        if response.stop_reason in ("refusal", "max_tokens"):
            log.info("LLM 未完成回應 stop_reason=%s", response.stop_reason)
            return []
        text_out = next((b.text for b in response.content if b.type == "text"), "")
        try:
            return parse_llm_output(text_out)
        except (json.JSONDecodeError, AttributeError):
            log.warning("LLM 回傳格式錯誤")
            return []
