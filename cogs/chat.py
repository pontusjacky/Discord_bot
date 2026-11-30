"""聊天：成員標記機器人（例如「@漢堡 你好」）時，用 AI 回一句話。

- 回覆字數上限見 services/llm.py 的 CHAT_MAX_CHARS。
- 每人有冷卻時間，避免洗版或吃光 Gemini 免費額度。
- 含地點連結的訊息交給 places cog 處理，這裡不回。
- 不在「想去的地點」頻道發言：在那裡被標記時，改到機器人頻道回覆並附原訊息連結。
- 會帶上同頻道最近幾則訊息（含機器人自己的回覆）當背景，讓 AI 接得上話題。
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta

import discord
from discord.ext import commands

from services.llm import ContextMessage, QuotaExceeded, find_social_urls
from services.maps import find_maps_urls

log = logging.getLogger(__name__)

COOLDOWN_SECONDS = 10  # 同一個人兩次聊天至少間隔幾秒
HISTORY_COUNT = 8  # 帶幾則頻道最近的訊息當背景
HISTORY_MINUTES = 30  # 只帶這麼多分鐘內的訊息


def strip_mentions(text: str, user_id: int) -> str:
    """去掉訊息裡標記機器人的 <@id> / <@!id>，回傳剩下的文字。"""
    return re.sub(rf"<@!?{user_id}>", "", text).strip()


class Chat(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._cooldown = commands.CooldownMapping.from_cooldown(1, COOLDOWN_SECONDS, commands.BucketType.user)

    async def _history(self, message: discord.Message) -> list[ContextMessage]:
        """同頻道、HISTORY_MINUTES 分鐘內、最近 HISTORY_COUNT 則訊息（由舊到新）。
        包含機器人自己的回覆（標成「漢堡」），略過其他機器人與空訊息。"""
        me = self.bot.user
        since = message.created_at - timedelta(minutes=HISTORY_MINUTES)
        out: list[ContextMessage] = []
        try:
            async for m in message.channel.history(limit=HISTORY_COUNT, before=message, after=since,
                                                    oldest_first=False):
                if m.author.bot and m.author != me:
                    continue
                text = m.clean_content.strip()
                if not text:
                    continue
                name = "漢堡" if m.author == me else m.author.display_name
                out.append(ContextMessage(name, text))
        except discord.HTTPException:
            log.info("讀不到頻道歷史，只用這一句聊天")
            return []
        out.reverse()
        return out

    def _in_places_channel(self, message: discord.Message) -> bool:
        cfg = self.bot.config
        return message.channel.id == cfg.channel_id and cfg.channel_id != cfg.bot_channel_id

    async def _reply(self, message: discord.Message, text: str) -> None:
        cfg = self.bot.config
        quiet = discord.AllowedMentions.none()
        if self._in_places_channel(message):
            channel = self.bot.get_channel(cfg.bot_channel_id)
            if channel is None:
                log.warning("找不到 BOT_CHANNEL_ID 對應的頻道，或機器人沒有權限")
                return
            await channel.send(f"{message.author.mention} 的[訊息]({message.jump_url})：{text}"[:2000],
                               allowed_mentions=quiet)
        else:
            await message.reply(text[:2000], mention_author=False, allowed_mentions=quiet)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        me = self.bot.user
        if message.author.bot or me is None or me not in message.mentions:
            return
        if message.content.startswith(self.bot.command_prefix):
            return
        if find_maps_urls(message.content) or find_social_urls(message.content):
            return  # 地點連結交給 places cog

        text = strip_mentions(message.content, me.id)
        if not text:
            await self._reply(message, "叫我嗎？想聊天就在標記後面打字，想看功能可以打 /help 🍔")
            return
        if not self.bot.llm:
            await self._reply(message, "還沒設定 AI（LLM_API_KEY），暫時不能聊天。")
            return
        if self._cooldown.update_rate_limit(message):
            return  # 冷卻中：不回，避免洗版

        # 「正在輸入…」只顯示在會回覆的頻道
        typing_in = (self.bot.get_channel(self.bot.config.bot_channel_id) if self._in_places_channel(message)
                     else message.channel)
        history = await self._history(message)
        try:
            if typing_in is None:
                reply = await self.bot.llm.chat(text, message.author.display_name, history)
            else:
                async with typing_in.typing():
                    reply = await self.bot.llm.chat(text, message.author.display_name, history)
        except QuotaExceeded:
            reply = "今天的 AI 額度用完了，明天再陪你聊 🙏"
        await self._reply(message, reply or "我現在有點忙，等一下再試試 😵")


async def setup(bot) -> None:
    await bot.add_cog(Chat(bot))
