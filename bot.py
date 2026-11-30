"""進入點：讀設定、建立 services、自動載入 cogs/ 下所有模組、啟動。不要在這裡放商業邏輯。"""
from __future__ import annotations

import logging
import pkgutil
from logging.handlers import RotatingFileHandler
from pathlib import Path

import discord
from discord.ext import commands

import cogs
from config import AUTH_VM, Config, load_config
from services.llm import LLMService
from services.maps import MapsService
from services.persona_rag import PersonaIndex
from services.storage import MemoryStorage, SheetsStorage, Storage

log = logging.getLogger("places-bot")


class PlacesBot(commands.Bot):
    def __init__(self, config: Config):
        intents = discord.Intents.default()
        intents.message_content = True  # Developer Portal 也要開 Message Content Intent
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.config = config
        self.maps = MapsService(config.google_maps_api_key, config.places_language) if config.google_maps_api_key else None
        persona_index = PersonaIndex.load(Path(config.persona_index)) if config.persona_index else None
        self.llm = (LLMService(config.llm_api_key, config.llm_model, config.chat_model, config.llm_fallback_models,
                               persona=config.persona, persona_index=persona_index) if config.llm_api_key else None)
        if config.sheet_id and config.google_auth == AUTH_VM:
            log.info("Google Sheets 認證：VM 綁定的服務帳號（GOOGLE_AUTH=vm）")
            self.storage: Storage = SheetsStorage(None, config.sheet_id)
        elif config.sheet_id:
            if not Path(config.service_account_file).exists():
                raise RuntimeError(
                    f"找不到服務帳號金鑰檔：{config.service_account_file}\n"
                    "請放到 Key/service_account.json，或在 .env 修改 GOOGLE_SERVICE_ACCOUNT_FILE；"
                    "在 GCP VM 上可改用 GOOGLE_AUTH=vm"
                )
            log.info("Google Sheets 認證：金鑰檔（GOOGLE_AUTH=file）")
            self.storage = SheetsStorage(config.service_account_file, config.sheet_id)
        else:
            self.storage = MemoryStorage()
        if not self.maps:
            log.warning("未設定 GOOGLE_MAPS_API_KEY：只偵測連結（📍），不查詢、不寫入")
        if not self.llm:
            log.warning("未設定 LLM_API_KEY：不處理純文字 / IG、Threads 訊息")
        if not config.sheet_id:
            log.warning("未設定 SHEET_ID：資料只存在記憶體，重啟後會消失")

    async def setup_hook(self) -> None:
        for mod in pkgutil.iter_modules(cogs.__path__):
            if not mod.name.startswith("_"):
                await self.load_extension(f"cogs.{mod.name}")
                log.info("已載入 cogs.%s", mod.name)
        synced = await self.tree.sync()
        log.info("已同步 %d 個斜線指令", len(synced))

    async def on_ready(self) -> None:
        log.info("登入為 %s（id=%s）", self.user, self.user.id if self.user else "?")

    async def close(self) -> None:
        if self.maps:
            await self.maps.close()
        await super().close()


def main() -> None:
    # 同時輸出到終端機與 logs/bot.log（單檔 1MB、保留 3 份）
    log_dir = Path(__file__).resolve().parent / "logs"
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(log_dir / "bot.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"),
        ],
    )
    config = load_config()
    bot = PlacesBot(config)
    bot.run(config.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
