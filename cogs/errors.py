"""指令錯誤處理：被擋下時告訴使用者原因，而不是默默沒反應。"""
from __future__ import annotations

import logging

from discord.ext import commands

log = logging.getLogger(__name__)


class WrongChannel(commands.CheckFailure):
    """在機器人頻道以外下指令。"""


class NotAdmin(commands.CheckFailure):
    """需要管理員權限。"""


def require_bot_channel(ctx: commands.Context) -> bool:
    if ctx.channel.id != ctx.bot.config.bot_channel_id:
        raise WrongChannel()
    return True


class Errors(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, WrongChannel):
            # 不在別的頻道發言，避免洗版
            log.info("%s 在機器人頻道以外使用 !%s", ctx.author, ctx.command)
            return
        if isinstance(error, NotAdmin):
            await ctx.reply("這個指令需要伺服器管理員或機器人擁有者權限。", mention_author=False)
            return
        if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
            await ctx.reply(f"參數不對，用法：`!{ctx.command.qualified_name} {ctx.command.signature}`",
                            mention_author=False)
            return
        log.error("指令 !%s 發生錯誤", ctx.command, exc_info=error)
        await ctx.reply("執行時發生錯誤，請看 log。", mention_author=False)


async def setup(bot) -> None:
    await bot.add_cog(Errors(bot))
