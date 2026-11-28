"""集中讀取 .env 設定。其他模組一律從這裡拿設定，不要自己讀環境變數。"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少環境變數 {name}，請檢查 .env")
    return value


def _optional(name: str) -> str | None:
    return os.getenv(name, "").strip() or None


@dataclass(frozen=True)
class Config:
    discord_token: str
    channel_id: int
    google_maps_api_key: str | None  # 選填：沒填就停用 Places 查詢
    llm_api_key: str | None          # 選填：沒填就停用文字抽取
    sheet_id: str | None             # 選填：沒填就改存記憶體（重啟會消失）
    service_account_file: str
    llm_model: str
    places_language: str

    def __repr__(self) -> str:  # 避免不小心把 Token / Key 印到 log
        return f"Config(channel_id={self.channel_id}, sheet_id=***, llm_model={self.llm_model})"


def load_config() -> Config:
    return Config(
        discord_token=_require("DISCORD_TOKEN"),
        channel_id=int(_require("CHANNEL_ID")),
        google_maps_api_key=_optional("GOOGLE_MAPS_API_KEY"),
        llm_api_key=_optional("LLM_API_KEY"),
        sheet_id=_optional("SHEET_ID"),
        service_account_file=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json"),
        llm_model=os.getenv("LLM_MODEL", "claude-opus-5-5"),
        places_language=os.getenv("PLACES_LANGUAGE", "zh-TW"),
    )
