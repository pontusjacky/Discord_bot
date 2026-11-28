"""資料結構。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class PlaceCandidate:
    """Places API 回傳的一筆結果（尚未寫入）。"""

    name: str
    address: str
    place_id: str
    url: str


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

    @classmethod
    def from_candidate(cls, c: PlaceCandidate, author: str, message_id: int) -> "Place":
        return cls(name=c.name, address=c.address, place_id=c.place_id, url=c.url,
                   author=author, message_id=message_id)


@dataclass
class PlaceQuery:
    """LLM 從文字抽出的查詢條件（只是「線索」，不是最終資料）。"""

    name: str
    city: str = ""

    def as_text(self) -> str:
        return f"{self.name} {self.city}".strip()
