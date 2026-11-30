"""聊天：成員標記機器人（例如「@漢堡 你好」）時，用 AI 回一句話。

- 回覆字數上限見 services/llm.py 的 CHAT_MAX_CHARS。
- 每人有冷卻時間，避免洗版或吃光 Gemini 免費額度。
- 聊天只負責回話、不記錄地點；記錄地點只在「想去的地點」頻道由 places cog 處理（兩者互不影響）。
- 不在「想去的地點」頻道發言：在那裡被標記時，改到機器人頻道回覆並附原訊息連結。
- 會帶上同頻道最近幾則訊息（含機器人自己的回覆）當背景，讓 AI 接得上話題。
- 只標記沒打字時，把同一人 2 分鐘內的上一則訊息當成問題（先打字、再補 @漢堡 也可以）。
- 圖片、影片、檔案、貼圖：AI 看不到內容，改成 [圖片]、[檔案：名稱] 等標記，讓它知道對方傳了東西。
- 標記它的那則裡的連結：先抓摘要再交給 AI。
  Google Maps → [Google Maps：店名｜地址]（Places API）；IG / Threads → [IG 貼文：帳號｜內文]；
  YouTube → [YouTube：標題｜頻道]；其他網頁 → [連結：標題｜摘要]（services/links.py）。
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta

import discord
from discord.ext import commands

from services.links import LinkPreviewer, find_urls
from services.llm import (CHAT_HISTORY_COUNT, CHAT_HISTORY_MINUTES, ContextMessage, QuotaExceeded,
                          wants_recommendation)
from services.maps import BUDGET_PRICE_LEVELS, find_maps_urls, short_maps_url
from services.search import place_category
from services.storage import filter_by_area

MAX_MAPS_LINKS = 2  # 聊天時一則訊息最多查幾個 Maps 連結（每個都要呼叫 Places API）

log = logging.getLogger(__name__)

COOLDOWN_SECONDS = 10  # 同一個人兩次聊天至少間隔幾秒
HISTORY_COUNT = CHAT_HISTORY_COUNT  # 帶幾則有用的訊息當背景（在 services/llm.py 設定，提示詞會跟著變）
HISTORY_MINUTES = CHAT_HISTORY_MINUTES  # 只帶這麼多分鐘內的訊息
PREVIOUS_SECONDS = 120  # 只標記沒打字時，把同一人這麼多秒內的上一則當成問題
HISTORY_SCAN = HISTORY_COUNT * 3  # 最多往前翻幾則來湊滿 HISTORY_COUNT 則有用的訊息（指令、連結會被略過）

_URL_RE = re.compile(r"https?://\S+")
_EMOJI_RE = re.compile(r"<a?:(\w+):\d+>")  # 自訂表情 <:名稱:123> → :名稱:
_CHAT_TYPES = {discord.MessageType.default, discord.MessageType.reply, discord.MessageType.chat_input_command}

# 固定的系統回覆：不是真正的對話，不放進聊天背景
MSG_EMPTY = "叫我嗎？想聊天就在標記後面打字，想看功能可以打 /help 🍔"
MSG_NO_AI = "還沒設定 AI（LLM_API_KEY），暫時不能聊天。"
MSG_QUOTA = "今天的 AI 額度用完了，明天再陪你聊 🙏"
MSG_BUSY = "Google 的 AI 現在很忙，等一下再試試 😵"
SYSTEM_REPLIES = {MSG_EMPTY, MSG_NO_AI, MSG_QUOTA, MSG_BUSY, "我現在有點忙，等一下再試試 😵"}


def strip_mentions(text: str, user_id: int) -> str:
    """去掉訊息裡標記機器人的 <@id> / <@!id>，回傳剩下的文字。"""
    return re.sub(rf"<@!?{user_id}>", "", text).strip()


_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(<?https?://[^)\s]+>?\)")


def command_result_text(content: str, embed_title: str | None = None, embed_desc: str | None = None) -> str:
    """把 /random、/list 的結果整理成給 AI 看的精簡文字：
    markdown 連結只留店名、拿掉粗體和「-#」小字說明；清單只留標題＋店名。"""
    lines = [ln for ln in (content or "").splitlines() if not ln.lstrip().startswith("-#")]
    parts = [_MD_LINK_RE.sub(r"\1", "\n".join(lines)).replace("**", "").strip()]
    if embed_title or embed_desc:
        names = _MD_LINK_RE.findall(embed_desc or "")
        parts.append(f"{embed_title or ''}：{'、'.join(names)}" if names else (embed_title or ""))
    return _URL_RE.sub("[連結]", " ".join(p for p in parts if p)).strip()


def attachment_tags(files: list[tuple[str, str | None]], stickers: list[str] = ()) -> list[str]:
    """附件與貼圖 → 給 AI 看的標記。files 是 (檔名, content_type)。
    例如 [圖片]、[圖片 ×3]、[影片]、[檔案：報告.pdf]、[貼圖：讚]。"""
    kinds: dict[str, int] = {}
    named: list[str] = []
    for filename, ctype in files:
        ctype = (ctype or "").lower()
        if ctype.startswith("image/"):
            kinds["圖片"] = kinds.get("圖片", 0) + 1
        elif ctype.startswith("video/"):
            kinds["影片"] = kinds.get("影片", 0) + 1
        elif ctype.startswith("audio/"):
            kinds["音訊"] = kinds.get("音訊", 0) + 1
        else:
            named.append(f"[檔案：{filename[:40]}]")
    tags = [f"[{k}]" if n == 1 else f"[{k} ×{n}]" for k, n in kinds.items()]
    return tags + named + [f"[貼圖：{s[:20]}]" for s in stickers]


def tidy(text: str) -> str:
    """自訂表情 <:名稱:123> 換成 :名稱:，去頭尾空白。"""
    return _EMOJI_RE.sub(r":\1:", text or "").strip()


def context_text(text: str, prefix: str = "!", tags: list[str] = ()) -> str:
    """聊天背景用的文字：指令回傳空字串；網址換成「[連結]」；附件／貼圖加上標記。
    沒有文字也沒有附件（例如只有連結）的訊息回傳空字串。"""
    text = tidy(text)
    if text.startswith(prefix):
        return ""
    text = _MD_LINK_RE.sub(r"\1", text)  # [店名](<網址>) → 店名（機器人推薦時加的連結）
    words = _URL_RE.sub("[連結]", text) if _URL_RE.sub("", text).strip() else ""
    return " ".join(x for x in [words, *tags] if x)


class ChatToolbox:
    """聊天時給 AI 查資料用（實作 services.llm.ChatTools）。每次聊天建立一個，用來限制 Google 地圖查詢次數。"""

    MAX_SAVED = 10  # 試算表最多回傳幾筆
    MAX_MAPS_RESULTS = 10  # 一次查詢就是一次計費，多拿幾筆讓「再推薦」有得選（不會變貴）
    MAX_MAPS_CALLS = 2  # 每次聊天最多查幾次 Google 地圖（每次都是一次 Places API 計費）

    def __init__(self, bot):
        self.bot = bot
        self.maps_calls = 0
        self.links: dict[str, str] = {}  # 查到的店名 → Google 地圖連結（回覆後幫店名加連結）
        self.found: dict[str, str] = {}  # 查到的店名 → 簡短說明（依查詢順序；AI 沒回好時，程式自己列出來）

    async def search_saved_places(self, query: str, category: str = "") -> str:
        places = filter_by_area(await self.bot.storage.all(), query)
        if category:
            places = [p for p in places if place_category(p) == category]
        if not places:
            return f"試算表裡沒有符合「{query}」{f'（{category}）' if category else ''}的地點。"
        shown = places[:self.MAX_SAVED]
        self.links.update({p.name: p.url for p in shown if p.url})
        for p in shown:
            self.found.setdefault(p.name, f"大家存過的{(p.keywords or place_category(p)).split('、')[0]}")
        lines = [f"{p.name}｜{place_category(p)}｜{p.address}｜{p.keywords or '無關鍵字'}｜{p.author} 存的"
                 for p in shown]
        more = f"\n（共 {len(places)} 筆，只列前 {self.MAX_SAVED} 筆）" if len(places) > self.MAX_SAVED else ""
        return "\n".join(lines) + more

    async def search_google_maps(self, query: str, budget: str = "") -> str:
        if not self.bot.maps:
            return "沒有設定 Google 地圖，無法查詢。"
        if self.maps_calls >= self.MAX_MAPS_CALLS:
            return "這次已經查太多次 Google 地圖了，請用目前的結果回答。"
        self.maps_calls += 1
        levels = BUDGET_PRICE_LEVELS.get(budget)
        results = await self.bot.maps.text_search(query, max_results=self.MAX_MAPS_RESULTS, price_levels=levels)
        if not results:
            hint = "（價位篩選會濾掉 Google 沒有價位資料的店，可以不加 budget 再查一次）" if levels else ""
            return f"Google 地圖找不到「{query}」{f'（{budget}）' if levels else ''}。{hint}"
        self.links.update({c.name: c.url for c in results if c.url})
        for c in results:
            self.found.setdefault(c.name, (f"Google 標示{budget}價位的" if levels else "") + (c.category or "店家"))
        head = f"（以下都是 Google 標示為「{budget}」價位的店）\n" if levels else ""
        return head + "\n".join(f"{c.name}｜{c.address}｜{c.category or '未分類'}" for c in results)


def _bullet_name(line: str) -> str | None:
    """「・店名：理由」→ 店名；不是推薦行就回傳 None。"""
    s = line.strip()
    if not s.startswith(("・", "•", "*", "-")):
        return None
    return re.split(r"[：:]", s.lstrip("・•*- ").strip(), maxsplit=1)[0].strip() or None


def keep_found_places(reply: str, found: dict[str, str] | set[str]) -> tuple[str, int, int]:
    """刪掉推薦了「查詢結果裡沒有的店」的行（AI 憑記憶亂推的）。回傳 (回覆, 保留的推薦數, 刪掉的推薦數)。
    店名允許些微差異：互相包含就算同一間（例如「一蘭」與「一蘭 道頓堀店」）。純函式，方便測試。"""
    kept_lines, kept, removed = [], 0, 0
    for line in reply.splitlines():
        name = _bullet_name(line)
        if name is not None:
            if any(name in f or f in name for f in found):
                kept += 1
            else:
                removed += 1
                continue
        kept_lines.append(line)
    return "\n".join(kept_lines).strip(), kept, removed


def fallback_list(found: dict[str, str], n: int = 3) -> str:
    """AI 沒回好時，程式直接用查詢結果列出前 n 間。"""
    lines = [f"・{name}：{desc}" for name, desc in list(found.items())[:n]]
    return "我查到這幾間，給你參考：\n" + "\n".join(lines)


def linkify(reply: str, links: dict[str, str]) -> str:
    """把回覆裡的店名換成 Google 地圖連結 [店名](<網址>)。每個店名只換第一次出現的地方；
    網址用 <> 包起來，Discord 才不會展開一堆地圖預覽卡片。長的店名先換，避免短店名是長店名的一部分。"""
    done: list[tuple[int, int]] = []  # 已經換過的範圍，避免在連結裡面再換
    out = reply
    for name in sorted(links, key=len, reverse=True):
        start = out.find(name)
        while start != -1 and any(s <= start < e for s, e in done):
            start = out.find(name, start + 1)
        if start == -1:
            continue
        link = f"[{name}](<{short_maps_url(links[name])}>)"
        out = out[:start] + link + out[start + len(name):]
        shift = len(link) - len(name)
        done = [(s + shift if s > start else s, e + shift if s > start else e) for s, e in done]
        done.append((start, start + len(link)))
    return out


class Chat(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._cooldown = commands.CooldownMapping.from_cooldown(1, COOLDOWN_SECONDS, commands.BucketType.user)
        self._own_links = LinkPreviewer()  # 沒有 AI 時才會用到；有 AI 就跟記錄地點共用快取

    @property
    def _links(self) -> LinkPreviewer:
        return self.bot.llm.links if self.bot.llm else self._own_links

    @staticmethod
    def _tags(m: discord.Message) -> list[str]:
        return attachment_tags([(a.filename, a.content_type) for a in m.attachments], [s.name for s in m.stickers])

    def _words(self, m: discord.Message) -> str:
        """訊息的文字：拿掉標記機器人的部分；其他人的標記顯示成 @名字（不是 <@123> 代碼）。"""
        text = m.clean_content
        me = self.bot.user
        names = {me.name, me.display_name}
        if m.guild and m.guild.me:
            names.add(m.guild.me.display_name)
        for name in sorted(names, key=len, reverse=True):
            text = text.replace(f"@{name}", "")
        return tidy(text)

    async def _maps_preview(self, url: str) -> str:
        """Google Maps 連結 → [Google Maps：店名｜地址]（用 Places API，名稱地址以 Google 為準）。"""
        if not self.bot.maps:
            return "[Google Maps 連結]"
        try:
            found = await self.bot.maps.resolve_maps_url(url)
        except Exception:  # noqa: BLE001 — 查不到就只說是 Maps 連結
            log.info("聊天：Maps 連結查詢失敗")
            found = []
        if not found:
            return "[Google Maps 連結]"
        if len(found) == 1:
            return f"[Google Maps：{found[0].name}｜{found[0].address}]"
        return "[Google Maps：可能是 " + "、".join(c.name for c in found[:3]) + "]"

    async def _with_link_previews(self, text: str) -> str:
        """把連結換成摘要：Maps 查 Places API，其他（IG、Threads、YouTube、網頁）抓標題與內文。"""
        urls = find_urls(text)
        if not urls:
            return text
        maps = [u for u in find_maps_urls(text) if u in urls][:MAX_MAPS_LINKS]
        others = [u for u in urls if u not in find_maps_urls(text)]
        previews = await self._links.previews(others)
        for url in maps:
            previews[url] = await self._maps_preview(url)
        for url in sorted(urls, key=len, reverse=True):  # 長的先換，避免短網址是長網址的開頭
            text = text.replace(url, previews.get(url, "[連結]"))
        return text

    def _is_chat_reply(self, m: discord.Message) -> bool:
        """機器人自己的訊息是不是「聊天回覆」：回覆某則一般訊息、純文字、不是固定的系統回覆。
        通知、!scan 摘要、選單、說明卡都不算。"""
        if m.interaction_metadata or m.embeds or m.components or m.content in SYSTEM_REPLIES:
            return False
        ref = m.reference.resolved if m.reference else None
        if not isinstance(ref, discord.Message):
            return False
        return not ref.content.startswith(self.bot.command_prefix)

    def _useful_text(self, m: discord.Message) -> str:
        """這則訊息能不能當聊天背景；能就回傳整理過的文字，不能回傳空字串。
        - 成員的一般訊息：帶（! 指令、只有連結的不帶）
        - 機器人的聊天回覆：帶
        - 機器人回應 /random、/list 的結果：帶精簡版（店名＋地址），讓 AI 知道剛剛推薦了什麼
        - 其他（通知、!scan 摘要、選單、固定的系統回覆、系統訊息）：不帶"""
        me = self.bot.user
        if m.type not in _CHAT_TYPES:
            return ""  # 系統訊息：釘選、加入伺服器…
        if not m.author.bot:
            return context_text(m.clean_content, self.bot.command_prefix, self._tags(m))
        if m.author != me:
            return ""
        if m.interaction_metadata:  # 斜線指令的結果
            embed = m.embeds[0] if m.embeds else None
            text = command_result_text(m.content, embed.title if embed else None, embed.description if embed else None)
            who = m.interaction_metadata.user.display_name
            return f"（回應 {who} 的指令）{text}" if text else ""
        if self._is_chat_reply(m):
            return context_text(m.clean_content, self.bot.command_prefix)
        return ""

    async def _history(self, message: discord.Message) -> list[ContextMessage]:
        """同頻道、HISTORY_MINUTES 分鐘內、最近 HISTORY_COUNT 則「有用的」訊息（由舊到新），規則見 _useful_text。
        機器人自己的訊息標成「漢堡」。"""
        me = self.bot.user
        since = message.created_at - timedelta(minutes=HISTORY_MINUTES)
        out: list[ContextMessage] = []
        try:
            async for m in message.channel.history(limit=HISTORY_SCAN, before=message, after=since,
                                                    oldest_first=False):
                text = self._useful_text(m)
                if not text:
                    continue
                name = "漢堡" if m.author == me else m.author.display_name
                out.append(ContextMessage(name, text))
                if len(out) >= HISTORY_COUNT:
                    break
        except discord.HTTPException:
            log.info("讀不到頻道歷史，只用這一句聊天")
            return []
        out.reverse()
        return out

    async def _previous_from_author(self, message: discord.Message) -> discord.Message | None:
        """「先打字、再補一則 @漢堡」：找同一人 PREVIOUS_SECONDS 秒內的上一則訊息。
        中間若有別人插話也沒關係，只看這個人自己的上一則（可以是只有連結的訊息）。"""
        since = message.created_at - timedelta(seconds=PREVIOUS_SECONDS)
        try:
            async for m in message.channel.history(limit=10, before=message, after=since, oldest_first=False):
                if m.author != message.author:
                    continue
                if m.content.startswith(self.bot.command_prefix):
                    return None  # 指令（!list…）不算問題
                return m if (self._words(m) or self._tags(m)) else None
        except discord.HTTPException:
            pass
        return None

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
        # 有地點連結也照樣聊天；在「想去的地點」頻道的話，places cog 會另外記錄

        words, tags = self._words(message), self._tags(message)
        anchor = message  # 問題所在的那則訊息；頻道歷史從它之前開始抓
        if not words:
            # 只標記沒打字（可能附了圖）：把同一人剛剛的上一則當成問題
            prev = await self._previous_from_author(message)
            if prev is not None:
                words, tags, anchor = self._words(prev), self._tags(prev) + tags, prev
            elif not tags:
                await self._reply(message, MSG_EMPTY)
                return
        if not self.bot.llm:
            await self._reply(message, MSG_NO_AI)
            return
        if self._cooldown.update_rate_limit(message):
            return  # 冷卻中：不回，避免洗版

        # 「正在輸入…」只顯示在會回覆的頻道
        typing_in = (self.bot.get_channel(self.bot.config.bot_channel_id) if self._in_places_channel(message)
                     else message.channel)
        try:
            if typing_in is None:
                reply = await self._answer(message, words, tags, anchor)
            else:
                async with typing_in.typing():
                    reply = await self._answer(message, words, tags, anchor)
        except QuotaExceeded:
            reply = MSG_QUOTA
        await self._reply(message, reply or MSG_BUSY)

    async def _answer(self, message: discord.Message, words: str, tags: list[str],
                      anchor: discord.Message) -> str | None:
        text = " ".join(x for x in [await self._with_link_previews(words), *tags] if x)
        history = await self._history(anchor)
        toolbox = ChatToolbox(self.bot)
        reply = await self.bot.llm.chat(text, message.author.display_name, history, toolbox,
                                        force_search=wants_recommendation(words))
        if toolbox.found:
            # 有查資料：只留查詢結果裡真的有的店；AI 沒回、或推薦的全是編的，就由程式列出查到的店
            kept = 0
            if reply:
                reply, kept, removed = keep_found_places(reply, toolbox.found)
                if removed:
                    log.info("聊天：刪掉 %d 個查詢結果裡沒有的推薦", removed)
            if not reply or (kept == 0 and wants_recommendation(words)):
                reply = fallback_list(toolbox.found)
        return linkify(reply, toolbox.links) if reply else reply


async def setup(bot) -> None:
    await bot.add_cog(Chat(bot))
