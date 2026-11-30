"""資料結構。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from services.categories import categorize


@dataclass
class PlaceCandidate:
    """Places API 回傳的一筆結果（尚未寫入）。"""

    name: str
    address: str
    place_id: str
    url: str
    category: str = ""  # Google 的主要類型名稱，例如「拉麵店」
    primary_type: str = ""  # Google 的主要類型代碼，例如 "ramen_restaurant"（分類用）
    types: list[str] = field(default_factory=list)  # Google 的所有類型代碼（分類用）


@dataclass
class Place:
    """寫入儲存的一筆地點。名稱與地址一律來自 Places API。"""

    name: str
    address: str
    place_id: str
    url: str
    author: str
    message_id: int
    added_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    # 來源（試算表的欄位順序在 services/storage.py 的 SHEET_COLUMNS；讀寫依標題名稱對位，順序可以調）
    source_type: str = ""   # maps / instagram / threads / youtube / web
    source_url: str = ""    # 當初貼的連結
    message_link: str = ""  # Discord 原訊息連結
    keywords: str = ""      # 關鍵字，以「、」分隔（Google 類型＋貼文特色）
    category: str = ""      # 分類：美食／咖啡甜點／景點／購物／住宿／其他（見 services/categories.py）

    @classmethod
    def from_candidate(cls, c: PlaceCandidate, author: str, message_id: int,
                       source_url: str = "", message_link: str = "",
                       extra_keywords: list[str] | None = None) -> "Place":
        return cls(name=c.name, address=c.address, place_id=c.place_id, url=c.url,
                   author=author, message_id=message_id, source_type=source_type_of(source_url),
                   source_url=source_url, message_link=message_link,
                   keywords=join_keywords([c.category, *(extra_keywords or [])]),
                   category=categorize(c.primary_type, c.types, f"{c.category} {c.name}"))


def join_keywords(words: list[str], limit: int = 8) -> str:
    """去空白、去重（保留順序、不分大小寫），最多 limit 個，用「、」串起來。"""
    out: list[str] = []
    for w in words:
        w = (w or "").strip()
        if w and w.lower() not in {k.lower() for k in out}:
            out.append(w)
    return "、".join(out[:limit])


def source_type_of(url: str) -> str:
    u = url.lower()
    if "instagram.com" in u:
        return "instagram"
    if "threads.net" in u or "threads.com" in u:
        return "threads"
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "goo.gl" in u or "google." in u:
        return "maps"
    return "web" if u.startswith("http") else ""


@dataclass
class PlaceQuery:
    """LLM 從文字抽出的查詢條件（只是「線索」，不是最終資料）。"""

    name: str
    city: str = ""
    keywords: list[str] = field(default_factory=list)
    reason: str = ""  # !fix 候選時，AI 說明為什麼猜這個

    def as_text(self) -> str:
        return f"{self.name} {self.city}".strip()
