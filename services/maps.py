"""Google Maps 連結處理與 Places API（New）。不 import discord。

Maps 連結這條路完全不用 AI：展開短網址 → 從 URL 取出地點線索 → Places API 查正式資料。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote_plus, urlparse

import aiohttp

from models import PlaceCandidate

log = logging.getLogger(__name__)

PLACES_BASE = "https://places.googleapis.com/v1"
# 一定要設 field mask，只拿必要欄位，避免落入較貴的計價等級
# primaryType / types 用來分類（美食、景點…），和 displayName 同屬一般等級，不會變貴
DETAILS_FIELD_MASK = "id,displayName,formattedAddress,googleMapsUri,primaryTypeDisplayName,primaryType,types"
SEARCH_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.googleMapsUri,places.primaryTypeDisplayName,"
    "places.primaryType,places.types"
)
TYPES_ONLY_FIELD_MASK = "id,types"  # 補舊資料分類用：只拿 types，Place Details 最便宜的等級

MAPS_URL_RE = re.compile(
    r"https?://(?:maps\.app\.goo\.gl/[\w-]+|goo\.gl/maps/[\w-]+|"
    r"(?:www\.)?google\.[a-z.]+/maps[^\s<>]*|maps\.google\.[a-z.]+[^\s<>]*)",
    re.IGNORECASE,
)
SHORT_HOSTS = {"maps.app.goo.gl", "goo.gl"}

_COORD_AT_RE = re.compile(r"@(-?\d+\.\d+),(-?\d+\.\d+)")
_COORD_DATA_RE = re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)")
_LATLNG_TEXT_RE = re.compile(r"^\s*-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?\s*$")


def find_maps_urls(text: str) -> list[str]:
    """找出訊息中所有 Google Maps 連結（保持順序、去重）。"""
    seen: dict[str, None] = {}
    for m in MAPS_URL_RE.finditer(text):
        seen.setdefault(m.group(0).rstrip(").,>"), None)
    return list(seen)


@dataclass
class MapsLinkInfo:
    """從（展開後的）Maps URL 解析出的線索。"""

    place_id: str | None = None
    query: str | None = None
    lat: float | None = None
    lng: float | None = None


def parse_maps_url(url: str) -> MapsLinkInfo:
    """從長網址取出 place_id、地點名稱、座標。純函式，方便測試。"""
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    info = MapsLinkInfo()

    if "query_place_id" in qs:
        info.place_id = qs["query_place_id"][0]
    for key in ("q", "query"):
        if key in qs:
            value = qs[key][0]
            if value.startswith("place_id:"):
                info.place_id = value.split(":", 1)[1]
            elif not _LATLNG_TEXT_RE.match(value):
                info.query = value
            else:
                lat, lng = value.split(",")
                info.lat, info.lng = float(lat), float(lng)
            break

    # /maps/place/<名稱>/@lat,lng,...
    path = parsed.path
    m = re.search(r"/maps/place/([^/]+)", path)
    if m and not info.query:
        name = unquote_plus(m.group(1))
        if not _LATLNG_TEXT_RE.match(name):
            info.query = name

    # 地點本身的座標（!3d!4d）比畫面中心（@）準
    full = unquote_plus(url)
    cm = _COORD_DATA_RE.search(full) or _COORD_AT_RE.search(full)
    if cm and info.lat is None:
        info.lat, info.lng = float(cm.group(1)), float(cm.group(2))
    return info


class MapsService:
    def __init__(self, api_key: str, language: str = "zh-TW", session: aiohttp.ClientSession | None = None):
        self._api_key = api_key
        self._language = language
        self._session = session

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _headers(self, field_mask: str) -> dict[str, str]:
        return {"X-Goog-Api-Key": self._api_key, "X-Goog-FieldMask": field_mask}

    async def expand_url(self, url: str) -> str:
        """展開 maps.app.goo.gl 等短網址；不是短網址就原樣回傳。"""
        if urlparse(url).netloc.lower() not in SHORT_HOSTS:
            return url
        http = await self._http()
        async with http.get(url, allow_redirects=True) as resp:
            return str(resp.url)

    async def get_details(self, place_id: str) -> PlaceCandidate | None:
        http = await self._http()
        async with http.get(
            f"{PLACES_BASE}/places/{place_id}",
            headers=self._headers(DETAILS_FIELD_MASK),
            params={"languageCode": self._language},
        ) as resp:
            if resp.status == 404:
                return None
            if resp.status != 200:
                log.warning("Place Details 失敗 status=%s", resp.status)
                return None
            return _to_candidate(await resp.json())

    async def get_types(self, place_id: str) -> list[str] | None:
        """只查類型（補舊資料的分類用）。查不到回傳 None。"""
        http = await self._http()
        async with http.get(f"{PLACES_BASE}/places/{place_id}", headers=self._headers(TYPES_ONLY_FIELD_MASK)) as resp:
            if resp.status != 200:
                log.warning("查類型失敗 status=%s", resp.status)
                return None
            return list((await resp.json()).get("types") or [])

    async def text_search(
        self, query: str, lat: float | None = None, lng: float | None = None, max_results: int = 5,
        price_levels: list[str] | None = None,
    ) -> list[PlaceCandidate]:
        """price_levels：只找某些價位，例如 ["PRICE_LEVEL_INEXPENSIVE"]。
        這只是「篩選條件」，沒有把價格加進 field mask，所以計費等級不變（計費看 field mask）。
        注意：Google 沒有價位資料的店會被濾掉。"""
        body: dict = {"textQuery": query, "languageCode": self._language, "pageSize": max_results}
        if price_levels:
            body["priceLevels"] = price_levels
        if lat is not None and lng is not None:
            body["locationBias"] = {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": 500.0}}
        http = await self._http()
        async with http.post(
            f"{PLACES_BASE}/places:searchText", headers=self._headers(SEARCH_FIELD_MASK), json=body
        ) as resp:
            if resp.status != 200:
                log.warning("Text Search 失敗 status=%s", resp.status)
                return []
            data = await resp.json()
        return [c for c in (_to_candidate(p) for p in data.get("places", [])) if c]

    async def resolve_maps_url(self, url: str) -> list[PlaceCandidate]:
        """Maps 連結 → 候選地點。回傳 1 筆代表確定；多筆需讓使用者確認；0 筆代表查不到。"""
        full = await self.expand_url(url)
        info = parse_maps_url(full)
        if info.place_id:
            c = await self.get_details(info.place_id)
            if c:
                return [c]
        if info.query:
            results = await self.text_search(info.query, info.lat, info.lng)
            # 有座標＋名稱時，第一筆幾乎就是那個點，直接採用
            if results and info.lat is not None:
                return results[:1]
            return results
        return []


BUDGET_PRICE_LEVELS = {  # 聊天推薦用的預算 → Google 價位篩選
    "便宜": ["PRICE_LEVEL_INEXPENSIVE"],
    "中等": ["PRICE_LEVEL_MODERATE"],
    "高價": ["PRICE_LEVEL_EXPENSIVE", "PRICE_LEVEL_VERY_EXPENSIVE"],
}


def short_maps_url(url: str) -> str:
    """Google 地圖連結去掉 &g_mp=… 追蹤參數（只留 ?cid= 也能開），訊息才不會太長。"""
    return url.split("&g_mp=", 1)[0]


def _to_candidate(p: dict) -> PlaceCandidate | None:
    pid = p.get("id")
    if not pid:
        return None
    return PlaceCandidate(
        name=(p.get("displayName") or {}).get("text", ""),
        address=p.get("formattedAddress", ""),
        place_id=pid,
        url=p.get("googleMapsUri") or f"https://www.google.com/maps/place/?q=place_id:{pid}",
        category=(p.get("primaryTypeDisplayName") or {}).get("text", ""),
        primary_type=p.get("primaryType", ""),
        types=list(p.get("types") or []),
    )
