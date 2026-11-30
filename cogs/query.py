"""查詢指令：/list <搜尋>、/random。

搜尋字會先問 AI 展開成多語寫法（大阪 → Osaka、拉麵 → ラーメン），解決地址語言不一致的問題；
且／或 由程式處理（services/search.py）。沒有 AI 或額度用完時，只比對原字。
"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services.llm import QuotaExceeded
from services.search import Expansion, describe, parse_query, query_terms
from services.storage import filter_by_area, pick_random

log = logging.getLogger(__name__)

MAX_LINES = 25
SEARCH_HELP = "例如：大阪 拉麵（且）、大阪 | 京都（或）。也可用 & AND 且 / || OR 或"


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

    async def _expand(self, query: str) -> tuple[Expansion, str]:
        """問 AI 搜尋詞的多語寫法。回傳 (展開結果, 給使用者看的「怎麼搜的」說明)。"""
        groups = parse_query(query)
        expansion: Expansion = {}
        note = ""
        if self.bot.llm and groups:
            try:
                expansion = await self.bot.llm.expand_search_terms(query_terms(groups))
            except QuotaExceeded:
                note = "（AI 額度用完，只比對原字）"
            if not expansion and not note:
                note = "（AI 沒有回應，只比對原字）"
        elif groups:
            note = "（未設定 AI，只比對原字）"
        return expansion, f"🔍 {describe(groups, expansion)}{note}" if groups else ""

    @app_commands.command(name="list", description="列出記錄的地點，可依地區或關鍵字篩選")
    @app_commands.rename(area="搜尋")
    @app_commands.describe(area="地區或關鍵字，留空列出全部。" + SEARCH_HELP)
    async def list_places(self, interaction: discord.Interaction, area: str | None = None) -> None:
        await interaction.response.defer()
        places = await self.bot.storage.all()
        how = ""
        if area:
            expansion, how = await self._expand(area)
            places = filter_by_area(places, area, expansion)
        if not places:
            await interaction.followup.send("沒有符合的地點。" + (f"\n-# {how}" if how else ""))
            return
        lines = [f"• [{p.name}]({p.url}) — {p.address}" + (f"｜{p.keywords}" if p.keywords else "")
                 for p in places[:MAX_LINES]]
        title = f"{area or '全部'}：共 {len(places)} 筆"
        if len(places) > MAX_LINES:
            title += f"（顯示前 {MAX_LINES} 筆）"
        embed = discord.Embed(title=title[:256], description="\n".join(lines)[:4000], color=discord.Color.green())
        if how:
            embed.set_footer(text=how[:2048])
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="random", description="隨機抽一個想去的地點")
    @app_commands.rename(area="搜尋")
    @app_commands.describe(area="限定地區或關鍵字（選填）。" + SEARCH_HELP)
    async def random_place(self, interaction: discord.Interaction, area: str | None = None) -> None:
        await interaction.response.defer()
        expansion, how = await self._expand(area) if area else ({}, "")
        p = pick_random(await self.bot.storage.all(), area, expansion)
        sub = f"\n-# {how}" if how else ""
        if not p:
            await interaction.followup.send("沒有符合的地點。" + sub)
            return
        await interaction.followup.send(f"🎲 就去這裡吧：**[{p.name}]({p.url})**\n{p.address}（{p.author} 推薦）{sub}")


async def setup(bot) -> None:
    await bot.add_cog(Query(bot))
