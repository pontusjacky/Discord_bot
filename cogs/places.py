"""監聽「想去的地點」頻道、偵測連結、!scan。只負責 Discord 互動，邏輯在 services/。"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta

import discord
from discord.ext import commands

from cogs.errors import require_bot_channel
from models import Place, PlaceCandidate
from services.llm import ContextMessage, find_social_urls
from services.maps import find_maps_urls

log = logging.getLogger(__name__)

SAVED = "✅"
MAPS_DETECTED = "📍"

POST_WAIT_SECONDS = 60  # 收到 IG / Threads 連結後等多久再判斷（讓成員補充說明）
CONTEXT_COUNT = 5      # 前、後各取幾則訊息當上下文
CONTEXT_MINUTES = 30   # 只取時間差在這範圍內的訊息


@dataclass
class Outcome:
    saved: int = 0
    ambiguous: int = 0
    not_found: list[str] = field(default_factory=list)
    post_unknown: bool = False  # 有 IG / Threads 連結但判斷不出地點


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

    async def notify(self, origin: discord.Message, content: str, view: discord.ui.View | None = None) -> None:
        """回覆一律發到機器人頻道，附上原訊息連結；不在「想去的地點」頻道發言。"""
        channel = self.bot.get_channel(self.bot.config.bot_channel_id)
        if channel is None:
            log.warning("找不到 BOT_CHANNEL_ID 對應的頻道，或機器人沒有權限")
            return
        text = f"{origin.author.mention} 的[訊息]({origin.jump_url})：{content}"
        kwargs = {"view": view} if view else {}
        await channel.send(text[:2000], allowed_mentions=discord.AllowedMentions.none(), **kwargs)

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
            await self.notify(
                message, f"「{label}」找到多個結果，是哪一個？\n{lines}", ConfirmView(self, message, candidates)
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

        # 2) IG / Threads 連結：LLM 綜合貼文摘要＋上下文，判斷是哪個地點 → Places Text Search
        #    沒有這類連結的純文字不處理
        post_urls = find_social_urls(text)
        if post_urls and self.bot.llm:
            context = await self._context(message)
            queries = await self.bot.llm.places_from_posts(post_urls, context)
            if not queries:
                outcome.post_unknown = True
            for q in queries:
                candidates = await self.bot.maps.text_search(q.as_text())
                await self._handle_candidates(q.as_text(), candidates, message, outcome)
        return outcome

    async def _context(self, message: discord.Message) -> list[ContextMessage]:
        """取貼文連結訊息前後的對話（同頻道、前後各數則、時間相近），由舊到新。"""
        def to_ctx(m: discord.Message, target: bool = False) -> ContextMessage:
            return ContextMessage(author=m.author.display_name, text=m.content, is_target=target)

        window = timedelta(minutes=CONTEXT_MINUTES)
        before, after = [], []
        try:
            async for m in message.channel.history(limit=CONTEXT_COUNT, before=message,
                                                   after=message.created_at - window):
                if not m.author.bot and m.content:
                    before.append(to_ctx(m))
            async for m in message.channel.history(limit=CONTEXT_COUNT, after=message,
                                                   before=message.created_at + window, oldest_first=True):
                if not m.author.bot and m.content:
                    after.append(to_ctx(m))
        except discord.HTTPException:
            log.warning("讀取上下文失敗，只用該則訊息判斷")
        return list(reversed(before))  # history(before=...) 是由新到舊，反轉成由舊到新 + [to_ctx(message, target=True)] + after

    @staticmethod
    def _already_saved(message: discord.Message) -> bool:
        return any(str(r.emoji) == SAVED and r.me for r in message.reactions)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.channel.id != self.channel_id:
            return
        if message.content.startswith(self.bot.command_prefix):
            return
        if find_social_urls(message.content) and self.bot.llm:
            # 等一下再處理，讓成員有時間補充「這間在台中」之類的說明
            await asyncio.sleep(POST_WAIT_SECONDS)
        outcome = await self.process(message)
        if outcome.not_found:
            names = "、".join(outcome.not_found)
            await self.notify(message, f"找不到「{names}」，可以補上城市或直接貼 Google Maps 連結嗎？")
        if outcome.post_unknown:
            await self.notify(message, "看不出這則貼文是哪個地點，可以回覆店名或貼 Google Maps 連結嗎？")

    async def cog_check(self, ctx: commands.Context) -> bool:
        # 這個 cog 的文字指令（!scan）只能在機器人頻道使用
        return require_bot_channel(ctx)

    @commands.command(name="scan")
    async def scan(self, ctx: commands.Context, limit: int = 200) -> None:
        """補抓歷史訊息：!scan [數量]"""
        source = self.bot.get_channel(self.channel_id)
        if source is None:
            await ctx.reply("找不到「想去的地點」頻道，請檢查 CHANNEL_ID 與權限。", mention_author=False)
            return
        limit = max(1, min(limit, 1000))
        status = await ctx.reply(f"開始掃描 {source.mention} 最近 {limit} 則訊息…", mention_author=False)
        total = Outcome()
        scanned = 0
        post_unknown = 0
        recent = [m async for m in source.history(limit=limit)]  # 新→舊
        for message in reversed(recent):  # 由舊到新處理
            if message.author.bot:
                continue
            if message.content.startswith(self.bot.command_prefix) or self._already_saved(message):
                continue
            scanned += 1
            o = await self.process(message)
            total.saved += o.saved
            total.ambiguous += o.ambiguous
            total.not_found += o.not_found
            post_unknown += o.post_unknown
        summary = f"掃描完成：檢查 {scanned} 則，記錄 {total.saved} 筆，待確認 {total.ambiguous} 筆"
        if total.not_found:
            summary += f"，查不到 {len(total.not_found)} 筆：" + "、".join(total.not_found[:10])
        if post_unknown:
            summary += f"，{post_unknown} 則貼文看不出是哪個地點"
        await status.edit(content=summary[:2000])


async def setup(bot) -> None:
    await bot.add_cog(Places(bot))
