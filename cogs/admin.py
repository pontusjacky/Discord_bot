"""管理指令（限機器人擁有者或伺服器管理員）：重新載入 cog、狀態檢查。"""
from __future__ import annotations

import time

from discord.ext import commands

from cogs.errors import NotAdmin, require_bot_channel


async def _is_admin(ctx: commands.Context) -> bool:
    if await ctx.bot.is_owner(ctx.author):
        return True
    perms = getattr(ctx.author, "guild_permissions", None)
    return bool(perms and perms.administrator)


class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.started = time.monotonic()

    async def cog_check(self, ctx: commands.Context) -> bool:
        require_bot_channel(ctx)
        if not await _is_admin(ctx):
            raise NotAdmin()
        return True

    @commands.command(name="reload")
    async def reload(self, ctx: commands.Context, name: str) -> None:
        """!reload places"""
        ext = name if name.startswith("cogs.") else f"cogs.{name}"
        try:
            await self.bot.reload_extension(ext)
        except commands.ExtensionError as e:
            await ctx.reply(f"重新載入失敗：{type(e).__name__}", mention_author=False)
            return
        await ctx.reply(f"已重新載入 {ext}", mention_author=False)

    @commands.command(name="status")
    async def status(self, ctx: commands.Context) -> None:
        uptime = int(time.monotonic() - self.started)
        count = len(await self.bot.storage.all())
        await ctx.reply(
            f"運作中 {uptime // 3600}h{uptime % 3600 // 60}m｜延遲 {self.bot.latency * 1000:.0f} ms｜"
            f"已載入：{', '.join(self.bot.extensions)}｜已記錄 {count} 筆\n"
            f"Places API：{'✅' if self.bot.maps else '❌ 未設定'}｜"
            f"LLM：{'✅ ' + self.bot.config.llm_model if self.bot.llm else '❌ 未設定'}｜"
            f"聊天：{self.bot.llm.chat_model_in_use if self.bot.llm else '❌'}"
            f"（人格：{'有' if self.bot.llm and self.bot.llm.has_persona else '預設'}"
            f"{f'，素材 {len(self.bot.llm.persona_index)} 段' if self.bot.llm and self.bot.llm.persona_index else ''}）｜"
            f"備用：{', '.join(self.bot.llm.fallback_models) if self.bot.llm and self.bot.llm.fallback_models else '無'}｜"
            f"儲存：{'Google Sheets' if self.bot.config.sheet_id else '記憶體（暫存）'}",
            mention_author=False,
        )

    @commands.command(name="sync")
    async def sync(self, ctx: commands.Context) -> None:
        synced = await self.bot.tree.sync()
        await ctx.reply(f"已同步 {len(synced)} 個斜線指令", mention_author=False)


async def setup(bot) -> None:
    await bot.add_cog(Admin(bot))
