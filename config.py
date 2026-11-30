"""集中讀取 .env 設定。其他模組一律從這裡拿設定，不要自己讀環境變數。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
# override=True：以 .env 為準，避免終端機殘留的舊環境變數蓋掉設定
load_dotenv(ROOT / ".env", override=True)


def _project_path(value: str) -> str:
    """相對路徑一律以專案根目錄為基準，不受執行時所在資料夾影響。"""
    p = Path(value)
    return str(p if p.is_absolute() else ROOT / p)


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少環境變數 {name}，請檢查 .env")
    return value


def _optional(name: str) -> str | None:
    return os.getenv(name, "").strip() or None


# Google Sheets 的認證方式
AUTH_FILE = "file"  # 本機：讀服務帳號金鑰檔（GOOGLE_SERVICE_ACCOUNT_FILE）
AUTH_VM = "vm"      # 雲端：用 GCP VM 綁定的服務帳號（Application Default Credentials），不需要金鑰檔
_AUTH_ALIASES = {"file": AUTH_FILE, "local": AUTH_FILE, "本機": AUTH_FILE,
                 "vm": AUTH_VM, "cloud": AUTH_VM, "adc": AUTH_VM, "雲端": AUTH_VM}


def _auth_mode() -> str:
    raw = os.getenv("GOOGLE_AUTH", AUTH_FILE).strip().lower() or AUTH_FILE
    if raw not in _AUTH_ALIASES:
        raise RuntimeError(f"GOOGLE_AUTH 只能是 file（本機金鑰檔）或 vm（VM 綁定的服務帳號），目前是：{raw}")
    return _AUTH_ALIASES[raw]


@dataclass(frozen=True)
class Config:
    discord_token: str
    channel_id: int
    bot_channel_id: int  # 機器人回覆與指令用的頻道
    google_maps_api_key: str | None  # 選填：沒填就停用 Places 查詢
    llm_api_key: str | None          # 選填：沒填就停用文字抽取
    sheet_id: str | None             # 選填：沒填就改存記憶體（重啟會消失）
    service_account_file: str
    google_auth: str                 # AUTH_FILE 或 AUTH_VM
    llm_model: str                   # 找地點、搜尋用
    chat_model: str                  # 聊天用（額度用完會自動退回 llm_model）
    llm_fallback_models: tuple[str, ...]  # llm_model 忙碌／額度用完時依序改用
    places_language: str
    persona: str | None = None       # 選填：聊天人格（PERSONA_FILE 的內容）
    persona_index: str | None = None  # 人格 RAG 索引檔（有 PERSONA_FILE 且索引存在時才有）

    def __repr__(self) -> str:  # 避免不小心把 Token / Key 印到 log
        return f"Config(channel_id={self.channel_id}, bot_channel_id={self.bot_channel_id}, sheet_id=***, llm_model={self.llm_model})"


def load_config() -> Config:
    llm_model = os.getenv("LLM_MODEL", "").strip() or "gemini-3.1-flash-lite"
    return Config(
        discord_token=_require("DISCORD_TOKEN"),
        channel_id=int(_require("CHANNEL_ID")),
        bot_channel_id=int(_require("BOT_CHANNEL_ID")),
        google_maps_api_key=_optional("GOOGLE_MAPS_API_KEY"),
        llm_api_key=_optional("LLM_API_KEY"),
        sheet_id=_optional("SHEET_ID"),
        service_account_file=_project_path(os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "Key/service_account.json")),
        google_auth=_auth_mode(),
        llm_model=llm_model,
        chat_model=os.getenv("CHAT_MODEL", "").strip() or llm_model,  # 沒設就跟 LLM_MODEL 一樣
        llm_fallback_models=tuple(m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "gemini-3.5-flash-lite").split(",") if m.strip()),
        places_language=os.getenv("PLACES_LANGUAGE", "zh-TW"),
        persona=(persona := _load_persona()),
        persona_index=str(persona_paths()[1]) if persona and persona_paths()[1].is_file() else None,
    )


def persona_paths() -> tuple[Path, Path]:
    """人格資料夾裡的 (素材資料夾, RAG 索引檔)。跟 PERSONA_FILE 放同一個資料夾，預設 persona/。
    所以要換人格、加素材，都只要改 persona/ 底下。"""
    raw = os.getenv("PERSONA_FILE", "").strip()
    folder = Path(_project_path(raw)).parent if raw else ROOT / "persona"
    return folder / "corpus", folder / "rag" / "index.json"


def _load_persona() -> str | None:
    """PERSONA_FILE（選填）：聊天人格的 system prompt 檔，例如 persona/persona.md。沒設就用預設的聊天個性。"""
    raw = os.getenv("PERSONA_FILE", "").strip()
    if not raw:
        return None
    path = Path(_project_path(raw))
    if not path.is_file():
        raise RuntimeError(f"PERSONA_FILE 指到的檔案不存在：{raw}")
    return path.read_text(encoding="utf-8").strip() or None
