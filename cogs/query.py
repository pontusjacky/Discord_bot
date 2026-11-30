"""查詢指令：/list <搜尋> <分類>、/random。

搜尋字會先問 AI 展開成多語寫法（大阪 → Osaka、拉麵 → ラーメン），解決地址語言不一致的問題；
且／或 由程式處理（services/search.py）。沒有 AI 或額度用完時，只比對原字。
清單依分類（美食、景點…，見 services/categories.py）分組顯示。
"""
from __future__ import annotations

import logging
import random

import discord
from discord import app_commands
from discord.ext import commands

from models import Place
from services.categories import CATEGORIES, EMOJI
from services.llm import QuotaExceeded
from services.maps import short_maps_url
from services.search import Expansion, describe, parse_query, place_category, query_terms
from services.storage import filter_by_area

log = logging.getLogger(__name__)

MAX_LINES = 25
SEARCH_HELP = "例如：大阪 拉麵（且）、大阪 | 京都（或）。也可用 & AND 且 / || OR 或"
CATEGORY_CHOICES = [app_commands.Choice(name=f"{EMOJI[c]} {c}", value=c) for c in CATEGORIES]


def group_by_category(places: list[Place]) -> dict[str, list[Place]]:
    """依分類分組，照 CATEGORIES 的順序；沒有地點的分類不列。純函式，方便測試。"""
    groups: dict[str, list[Place]] = {c: [] for c in CATEGORIES}
    for p in places:
        groups.setdefault(place_category(p), []).append(p)
    return {c: ps for c, ps in groups.items() if ps}


def format_groups(groups: dict[str, list[Place]], max_lines: int, limit: int = 4000) -> str:
    """分組清單 → embed 內文。總共約 max_lines 筆，平均分給各分類（每類至少 3 筆），
    小分類用不完的名額留給後面的分類；放不下的顯示「還有 N 筆」。"""
    out: list[str] = []
    remaining = max_lines
    cats = list(groups.items())
    for i, (cat, places) in enumerate(cats):
        out.append(f"**{EMOJI.get(cat, '📌')} {cat}（{len(places)}）**")
        share = max(3, remaining // (len(cats) - i))  # 剩下的名額平分給剩下的分類
        take = places[:share]
        remaining = max(0, remaining - len(take))
        for p in take:
            kw = f"｜{p.keywords}" if p.keywords else ""
            out.append(f"• [{p.name[:40]}]({short_maps_url(p.url)}) — {p.address[:40]}{kw[:40]}")
        if len(take) < len(places):
            out.append(f"…還有 {len(places) - len(take)} 筆（可用「分類」只看這一類）")
    text = "\n".join(out)
    return text if len(text) <= limit else text[: limit - 2] + "\n…"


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

    async def _filtered(self, area: str | None, category: str | None) -> tuple[list[Place], str]:
        """依搜尋字與分類篩選。回傳 (地點, 給使用者看的「怎麼搜的」說明)。"""
        places = await self.bot.storage.all()
        how = ""
        if area:
            expansion, how = await self._expand(area)
            places = filter_by_area(places, area, expansion)
        if category:
            places = [p for p in places if place_category(p) == category]
        return places, how

    @app_commands.command(name="list", description="列出記錄的地點，依分類整理，可依地區或關鍵字篩選")
    @app_commands.rename(area="搜尋", category="分類")
    @app_commands.describe(area="地區或關鍵字，留空列出全部。" + SEARCH_HELP, category="只看某一類（選填）")
    @app_commands.choices(category=CATEGORY_CHOICES)
    async def list_places(self, interaction: discord.Interaction, area: str | None = None,
                          category: app_commands.Choice[str] | None = None) -> None:
        await interaction.response.defer()
        cat = category.value if category else None
        places, how = await self._filtered(area, cat)
        if not places:
            await interaction.followup.send("沒有符合的地點。" + (f"\n-# {how}" if how else ""))
            return
        groups = group_by_category(places)
        title = f"{area or '全部'}{f'・{EMOJI[cat]} {cat}' if cat else ''}：共 {len(places)} 筆"
        embed = discord.Embed(title=title[:256], description=format_groups(groups, MAX_LINES),
                              color=discord.Color.green())
        footer = []
        if not cat and len(groups) > 1:
            footer.append("｜".join(f"{EMOJI[c]} {c} {len(ps)}" for c, ps in groups.items()))
        if how:
            footer.append(how)
        if footer:
            embed.set_footer(text="\n".join(footer)[:2048])
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="random", description="隨機抽一個想去的地點")
    @app_commands.rename(area="搜尋", category="分類")
    @app_commands.describe(area="限定地區或關鍵字（選填）。" + SEARCH_HELP, category="只抽某一類（選填）")
    @app_commands.choices(category=CATEGORY_CHOICES)
    async def random_place(self, interaction: discord.Interaction, area: str | None = None,
                           category: app_commands.Choice[str] | None = None) -> None:
        await interaction.response.defer()
        places, how = await self._filtered(area, category.value if category else None)
        sub = f"\n-# {how}" if how else ""
        if not places:
            await interaction.followup.send("沒有符合的地點。" + sub)
            return
        p = random.choice(places)
        cat = place_category(p)
        await interaction.followup.send(
            f"🎲 就去這裡吧：**[{p.name}]({short_maps_url(p.url)})**（{EMOJI[cat]} {cat}）\n{p.address}（{p.author} 推薦）{sub}")


async def setup(bot) -> None:
    await bot.add_cog(Query(bot))
