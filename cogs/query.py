"""查詢指令：/list <地區>、/random。"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from services.storage import filter_by_area, pick_random

MAX_LINES = 25


class Query(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """斜線指令只能在機器人頻道使用；在別處用會收到只有自己看得到的提示。"""
        bot_channel = self.bot.config.bot_channel_id
        if interaction.channel_id == bot_channel:
            return True
        await interaction.response.send_message(f"請到 <#{bot_channel}> 使用指令。", ephemeral=True)
        return False

    @app_commands.command(name="list", description="列出記錄的地點，可依地區或關鍵字篩選")
    @app_commands.rename(area="搜尋")
    @app_commands.describe(area="地區或關鍵字，例如：台北、大阪、拉麵、咖啡（留空列出全部）")
    async def list_places(self, interaction: discord.Interaction, area: str | None = None) -> None:
        await interaction.response.defer()
        places = await self.bot.storage.all()
        if area:
            places = filter_by_area(places, area)
        if not places:
            await interaction.followup.send("沒有符合的地點。")
            return
        lines = [f"• [{p.name}]({p.url}) — {p.address}" + (f"｜{p.keywords}" if p.keywords else "")
                 for p in places[:MAX_LINES]]
        title = f"{area or '全部'}：共 {len(places)} 筆"
        if len(places) > MAX_LINES:
            title += f"（顯示前 {MAX_LINES} 筆）"
        embed = discord.Embed(title=title, description="\n".join(lines)[:4000], color=discord.Color.green())
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="random", description="隨機抽一個想去的地點")
    @app_commands.rename(area="搜尋")
    @app_commands.describe(area="限定地區或關鍵字（選填），例如：台中、拉麵")
    async def random_place(self, interaction: discord.Interaction, area: str | None = None) -> None:
        await interaction.response.defer()
        p = pick_random(await self.bot.storage.all(), area)
        if not p:
            await interaction.followup.send("沒有符合的地點。")
            return
        await interaction.followup.send(f"🎲 就去這裡吧：**[{p.name}]({p.url})**\n{p.address}（{p.author} 推薦）")


async def setup(bot) -> None:
    await bot.add_cog(Query(bot))
