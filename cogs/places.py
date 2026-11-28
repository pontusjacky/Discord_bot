"""監聽「想去的地點」頻道、偵測連結、!scan。只負責 Discord 互動，邏輯在 services/。"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import discord
from discord.ext import commands

from models import Place, PlaceCandidate
from services.maps import MAPS_URL_RE, find_maps_urls

log = logging.getLogger(__name__)

SAVED = "✅"
MAPS_DETECTED = "📍"


@dataclass
class Outcome:
    saved: int = 0
    ambiguous: int = 0
    not_found: list[str] = field(default_factory=list)


class ConfirmView(discord.ui.View):
    """有多個候選結果時讓使用者選，不自己猜。"""

    def __init__(self, cog: "Places", origin: discord.Message, candidates: list[PlaceCandidate]):
        super().__init__(timeout=24 * 3600)
        self.cog = cog
        self.origin = origin
        for i, c in enumerate(candidates[:5]):
            button = discord.ui.Button(label=f"{i + 1}. {c.name}"[:80], style=discord.ButtonStyle.primary)
            button.callback = self._make_pick(c)
            self.add_item(button)
        none_btn = discord.ui.Button(label="都不是", style=discord.ButtonStyle.secondary)
        none_btn.callback = self._none
        self.add_item(none_btn)

    def _make_pick(self, c: PlaceCandidate):
        async def callback(interaction: discord.Interaction) -> None:
            new = await self.cog.save(c, self.origin)
            note = "已記錄" if new else "之前已記錄過"
            await interaction.response.edit_message(content=f"{SAVED} {note}：**{c.name}**\n{c.address}", view=None)
            self.stop()

        return callback

    async def _none(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content="好，這筆先不記錄。可以改貼 Google Maps 連結。", view=None)
        self.stop()


class Places(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @property
    def channel_id(self) -> int:
        return self.bot.config.channel_id

    async def save(self, c: PlaceCandidate, origin: discord.Message) -> bool:
        new = await self.bot.storage.add(Place.from_candidate(c, str(origin.author), origin.id))
        try:
            await origin.add_reaction(SAVED)
        except discord.HTTPException:
            pass
        return new

    async def _handle_candidates(
        self, label: str, candidates: list[PlaceCandidate], message: discord.Message, outcome: Outcome
    ) -> None:
        if len(candidates) == 1:
            await self.save(candidates[0], message)
            outcome.saved += 1
        elif candidates:
            outcome.ambiguous += 1
            lines = "\n".join(f"{i + 1}. **{c.name}** — {c.address}" for i, c in enumerate(candidates[:5]))
            await message.reply(
                f"「{label}」找到多個結果，是哪一個？\n{lines}",
                view=ConfirmView(self, message, candidates),
                mention_author=False,
            )
        else:
            outcome.not_found.append(label)

    async def process(self, message: discord.Message) -> Outcome:
        outcome = Outcome()
        text = message.content

        # 1) Google Maps 連結：不使用 AI
        urls = find_maps_urls(text)
        if urls:
            try:
                await message.add_reaction(MAPS_DETECTED)
            except discord.HTTPException:
                pass
        if not self.bot.maps:
            return outcome  # 未設定 Places API：只做偵測
        for url in urls:
            candidates = await self.bot.maps.resolve_maps_url(url)
            await self._handle_candidates(url, candidates, message, outcome)

        # 2) 其餘文字 / IG、Threads 連結：LLM 抽店名＋城市 → Places Text Search
        rest = MAPS_URL_RE.sub("", text).strip()
        if self.bot.llm and len(rest) >= 2:
            for q in await self.bot.llm.extract_places(rest):
                candidates = await self.bot.maps.text_search(q.as_text())
                await self._handle_candidates(q.as_text(), candidates, message, outcome)
        return outcome

    @staticmethod
    def _already_saved(message: discord.Message) -> bool:
        return any(str(r.emoji) == SAVED and r.me for r in message.reactions)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.channel.id != self.channel_id:
            return
        if message.content.startswith(self.bot.command_prefix):
            return
        outcome = await self.process(message)
        if outcome.not_found:
            names = "、".join(outcome.not_found)
            await message.reply(f"找不到「{names}」，可以補上城市或直接貼 Google Maps 連結嗎？", mention_author=False)

    @commands.command(name="scan")
    async def scan(self, ctx: commands.Context, limit: int = 200) -> None:
        """補抓歷史訊息：!scan [數量]"""
        if ctx.channel.id != self.channel_id:
            await ctx.reply("請在「想去的地點」頻道使用。", mention_author=False)
            return
        limit = max(1, min(limit, 1000))
        status = await ctx.reply(f"開始掃描最近 {limit} 則訊息…", mention_author=False)
        total = Outcome()
        scanned = 0
        async for message in ctx.channel.history(limit=limit, oldest_first=True):
            if message.author.bot or message.id == ctx.message.id:
                continue
            if message.content.startswith(self.bot.command_prefix) or self._already_saved(message):
                continue
            scanned += 1
            o = await self.process(message)
            total.saved += o.saved
            total.ambiguous += o.ambiguous
            total.not_found += o.not_found
        summary = f"掃描完成：檢查 {scanned} 則，記錄 {total.saved} 筆，待確認 {total.ambiguous} 筆"
        if total.not_found:
            summary += f"，查不到 {len(total.not_found)} 筆：" + "、".join(total.not_found[:10])
        await status.edit(content=summary[:2000])


async def setup(bot) -> None:
    await bot.add_cog(Places(bot))
