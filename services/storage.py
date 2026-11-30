"""地點儲存：寫入、查詢、以 place_id 去重。不 import discord。

目前實作 Google Sheets；另有 MemoryStorage 給測試與本機試跑用。
"""
from __future__ import annotations

import asyncio
import random
from dataclasses import asdict, fields
from typing import Protocol

from models import Place
from services.search import Expansion, search

COLUMNS = [f.name for f in fields(Place)]


class Storage(Protocol):
    async def add(self, place: Place) -> bool:
        """寫入；已存在（同 place_id）回傳 False。"""

    async def exists(self, place_id: str) -> bool: ...

    async def all(self) -> list[Place]: ...


def filter_by_area(places: list[Place], area: str, expansion: Expansion | None = None) -> list[Place]:
    """依地區或關鍵字篩選：比對地址、店名、關鍵字（台/臺 視為相同，不分大小寫、全半形）。

    支援 且／或（空白、&、AND、且 ／ |、OR、或），例如「大阪 拉麵 | 京都」。
    expansion 是 AI 給的多語寫法（見 services/search.py）；沒有就只比對原字。
    """
    return search(places, area, expansion)


def pick_random(places: list[Place], area: str | None = None,
                expansion: Expansion | None = None) -> Place | None:
    pool = filter_by_area(places, area, expansion) if area else places
    return random.choice(pool) if pool else None


class MemoryStorage:
    def __init__(self) -> None:
        self._places: dict[str, Place] = {}
        self._lock = asyncio.Lock()

    async def add(self, place: Place) -> bool:
        async with self._lock:
            if place.place_id in self._places:
                return False
            self._places[place.place_id] = place
            return True

    async def exists(self, place_id: str) -> bool:
        return place_id in self._places

    async def all(self) -> list[Place]:
        return list(self._places.values())


SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def default_credentials():
    """取得 VM 綁定的服務帳號憑證（Application Default Credentials）。"""
    import google.auth
    from google.auth.exceptions import DefaultCredentialsError

    try:
        creds, _ = google.auth.default(scopes=SHEETS_SCOPES)
    except DefaultCredentialsError as e:
        raise RuntimeError(
            "GOOGLE_AUTH=vm 但找不到 VM 的服務帳號。這個模式只能在 GCP VM 上用；"
            "在本機請改成 GOOGLE_AUTH=file 並放金鑰檔"
        ) from e
    return creds


class SheetsStorage:
    """Google Sheets 第一個工作表，第一列為標題。gspread 是同步 API，用 to_thread 包起來。"""

    def __init__(self, service_account_file: str | None, sheet_id: str):
        """service_account_file 有值：讀金鑰檔（本機）。
        None：用 Application Default Credentials，也就是 GCP VM 綁定的服務帳號（雲端，不需要金鑰檔）。"""
        import gspread  # 延後 import，測試不需要裝 gspread

        if service_account_file:
            gc = gspread.service_account(filename=service_account_file)
        else:
            gc = gspread.authorize(default_credentials())
        self._ws = gc.open_by_key(sheet_id).sheet1
        self._lock = asyncio.Lock()
        self._ids: set[str] | None = None

    def _ensure_header(self) -> None:
        if self._ws.row_values(1) != COLUMNS:
            self._ws.update([COLUMNS], "A1")

    async def _load_ids(self) -> set[str]:
        if self._ids is None:
            await asyncio.to_thread(self._ensure_header)
            col = COLUMNS.index("place_id") + 1
            values = await asyncio.to_thread(self._ws.col_values, col)
            self._ids = set(values[1:])
        return self._ids

    async def add(self, place: Place) -> bool:
        async with self._lock:
            ids = await self._load_ids()
            if place.place_id in ids:
                return False
            row = [str(asdict(place)[c]) for c in COLUMNS]
            await asyncio.to_thread(self._ws.append_row, row, value_input_option="RAW")
            ids.add(place.place_id)
            return True

    async def exists(self, place_id: str) -> bool:
        return place_id in await self._load_ids()

    async def all(self) -> list[Place]:
        # 用 get_all_values（全部是字串），不用 get_all_records：後者會把「819666」這種地址轉成數字
        rows = await asyncio.to_thread(self._ws.get_all_values)
        return rows_to_places(rows)


def rows_to_places(rows: list[list[str]]) -> list[Place]:
    """試算表原始資料（第一列為標題）→ Place。純函式，方便測試。"""
    if not rows:
        return []
    header = rows[0]
    out: list[Place] = []
    for row in rows[1:]:
        r = dict(zip(header, row))
        if not r.get("place_id"):
            continue  # 跳過空列或手動加的雜項
        data = {c: str(r.get(c, "")) for c in COLUMNS}
        msg = data.pop("message_id")
        out.append(Place(**data, message_id=int(msg) if msg.isdigit() else 0))
    return out
