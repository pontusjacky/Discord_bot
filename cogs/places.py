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
from services.links import clean_url, find_post_urls
from services.llm import ContextMessage, QuotaExceeded
from services.maps import find_maps_urls, parse_maps_url

log = logging.getLogger(__name__)

SAVED = "✅"
MAPS_DETECTED = "📍"
PENDING = "❓"  # 處理過但沒記錄：等大家選、查不到、或看不出地點
SCAN_DEFAULT = 10
SCAN_MAX = 50
FIX_DEFAULT = 5
FIX_MAX = 10
MAX_CANDIDATES = 10  # 選單一次最多列幾個候選（清單型貼文會用到比較多）
MESSAGE_TIMEOUT = 150  # !scan / !fix 單則訊息最多處理幾秒，超過就略過（避免整個卡住）

POST_WAIT_SECONDS = 60  # 收到 IG / Threads / YouTube / 網頁連結後等多久再判斷（讓成員補充說明）
CONTEXT_COUNT = 5      # 前、後各取幾則訊息當上下文
CONTEXT_MINUTES = 30   # 只取時間差在這範圍內的訊息


@dataclass
class Outcome:
    saved: int = 0
    ambiguous: int = 0
    not_found: list[str] = field(default_factory=list)
    post_unknown: bool = False  # 有貼文／網頁連結但判斷不出地點
    saved_names: list[str] = field(default_factory=list)


class ConfirmView(discord.ui.View):
    """有多個候選結果時讓使用者選（可多選），不自己猜。"""

    def __init__(self, cog: "Places", origin: discord.Message, candidates: list[PlaceCandidate], source_url: str,
                 keywords: list[str], per_candidate_keywords: dict[str, list[str]] | None = None):
        super().__init__(timeout=24 * 3600)
        self.cog = cog
        self.origin = origin
        self.source_url = source_url
        self.keywords = keywords
        self.per_candidate_keywords = per_candidate_keywords or {}  # !fix：每個候選各自的關鍵字
        # 依 place_id 去重，Discord 下拉選單最多 25 個選項
        self.candidates = {c.place_id: c for c in candidates[:MAX_CANDIDATES]}
        if self.candidates:
            select = discord.ui.Select(
                placeholder="選擇地點（可多選，選完點選單外面即可）",
                min_values=1,
                max_values=len(self.candidates),
                options=[
                    discord.SelectOption(label=f"{i + 1}. {c.name}"[:100], description=c.address[:100] or None,
                                         value=pid)
                    for i, (pid, c) in enumerate(self.candidates.items())
                ],
            )
            select.callback = self._picked
            self.add_item(select)
        manual_btn = discord.ui.Button(label="✏️ 自己輸入", style=discord.ButtonStyle.success)
        manual_btn.callback = self._manual
        self.add_item(manual_btn)
        none_btn = discord.ui.Button(label="都不是", style=discord.ButtonStyle.secondary)
        none_btn.callback = self._none
        self.add_item(none_btn)

    async def _manual(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ManualInput(self))

    async def _picked(self, interaction: discord.Interaction) -> None:
        chosen = [self.candidates[v] for v in interaction.data.get("values", []) if v in self.candidates]
        await interaction.response.defer()
        lines = []
        for c in chosen:
            keywords = self.per_candidate_keywords.get(c.place_id, self.keywords)
            new = await self.cog.save(c, self.origin, self.source_url, keywords)
            lines.append(f"• **{c.name}**{'' if new else '（之前已記錄過）'}\n　{c.address}")
        await interaction.message.edit(content=f"{SAVED} 已記錄 {len(chosen)} 個地點：\n" + "\n".join(lines),
                                       view=None)
        self.stop()

    async def _none(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content="好，這筆先不記錄（保留 ❓）。之後可以再用 `!fix`，或改貼 Google Maps 連結。", view=None)
        self.stop()


class ManualInput(discord.ui.Modal, title="自己輸入地點"):
    """使用者直接打店名 → Google 查詢 → 1 筆直接記錄，多筆再讓他選。"""

    query = discord.ui.TextInput(label="店名或景點（可加城市）", placeholder="例如：麵屋花火 台北中山",
                                 max_length=100)

    def __init__(self, parent: ConfirmView):
        super().__init__()
        self.parent = parent

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cog, origin = self.parent.cog, self.parent.origin
        text = str(self.query.value).strip()
        await interaction.response.defer()
        results = await cog.bot.maps.text_search(text)
        if not results:
            await interaction.followup.send(f"Google 查不到「{text}」，換個寫法再按一次「✏️ 自己輸入」試試。")
            return
        if len(results) == 1:
            c = results[0]
            new = await cog.save(c, origin, self.parent.source_url, self.parent.keywords)
            note = "已記錄" if new else "之前已記錄過"
            await interaction.message.edit(content=f"{SAVED} {note}：**{c.name}**\n{c.address}", view=None)
            self.parent.stop()
            return
        lines = "\n".join(f"{i + 1}. **{c.name}** — {c.address}" for i, c in enumerate(results[:5]))
        view = ConfirmView(cog, origin, results, self.parent.source_url, self.parent.keywords)
        await interaction.message.edit(content=f"「{text}」找到多個結果，是哪一個？\n{lines}", view=view)
        self.parent.stop()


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

    async def save(self, c: PlaceCandidate, origin: discord.Message, source_url: str = "",
                   keywords: list[str] | None = None) -> bool:
        place = Place.from_candidate(c, str(origin.author), origin.id, source_url=source_url,
                                     message_link=origin.jump_url, extra_keywords=keywords)
        new = await self.bot.storage.add(place)
        try:
            await origin.add_reaction(SAVED)
            await origin.remove_reaction(PENDING, self.bot.user)  # 從按鈕選定時，拿掉待確認標記
        except discord.HTTPException:
            pass
        return new

    async def _handle_candidates(
        self, label: str, candidates: list[PlaceCandidate], message: discord.Message, outcome: Outcome,
        source_url: str,
        keywords: list[str] | None = None,
    ) -> None:
        keywords = keywords or []
        if len(candidates) == 1:
            await self.save(candidates[0], message, source_url, keywords)
            outcome.saved += 1
            outcome.saved_names.append(candidates[0].name)
        elif candidates:
            outcome.ambiguous += 1
            lines = "\n".join(f"{i + 1}. **{c.name}** — {c.address}" for i, c in enumerate(candidates[:5]))
            await self.notify(
                message, f"「{label}」找到多個結果，是哪一個？\n{lines}", ConfirmView(self, message, candidates, source_url, keywords)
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
            await self._handle_candidates(url, candidates, message, outcome, source_url=url)

        # 2) 其他連結（IG、Threads、YouTube、部落格、新聞…）：LLM 綜合連結摘要＋上下文，
        #    判斷是哪個地點 → Places Text Search。沒有連結的純文字不處理
        post_urls = find_post_urls(text)
        if post_urls and self.bot.llm:
            context = await self._context(message)
            queries = await self.bot.llm.places_from_posts(post_urls, context)
            source = " ".join(clean_url(u) for u in post_urls)  # IG / Threads 去掉 ?igsh= 等追蹤參數
            if not queries:
                outcome.post_unknown = True
            for q in queries:
                candidates = await self.bot.maps.text_search(q.as_text())
                await self._handle_candidates(q.as_text(), candidates, message, outcome,
                                              source_url=source, keywords=q.keywords)

        # 有連結但沒記錄成功 → 標 ❓，之後 !scan 會跳過，避免一直重複處理同一批
        if (urls or post_urls) and outcome.saved == 0:
            try:
                await message.add_reaction(PENDING)
            except discord.HTTPException:
                pass
        return outcome

    async def _context(self, message: discord.Message) -> list[ContextMessage]:
        """取貼文連結訊息前後的對話（同頻道、前後各數則、時間相近），由舊到新。"""
        def to_ctx(m: discord.Message, target: bool = False) -> ContextMessage:
            return ContextMessage(author=m.author.display_name, text=m.content, is_target=target)

        window = timedelta(minutes=CONTEXT_MINUTES)
        before, after = [], []
        try:
            # 有給 after 時 discord.py 預設由舊到新，要明確指定由新到舊，才會拿到「最接近」的幾則
            async for m in message.channel.history(limit=CONTEXT_COUNT, before=message,
                                                   after=message.created_at - window, oldest_first=False):
                if not m.author.bot and m.content:
                    before.append(to_ctx(m))
            async for m in message.channel.history(limit=CONTEXT_COUNT, after=message,
                                                   before=message.created_at + window, oldest_first=True):
                if not m.author.bot and m.content:
                    after.append(to_ctx(m))
        except discord.HTTPException:
            log.warning("讀取上下文失敗，只用該則訊息判斷")
        # history(before=...) 是由新到舊，反轉成由舊到新
        return list(reversed(before)) + [to_ctx(message, target=True)] + after

    @staticmethod
    def _already_handled(message: discord.Message) -> bool:
        """機器人已處理過（✅ 已記錄，或 ❓ 待確認／判斷不出）。"""
        return any(str(r.emoji) in (SAVED, PENDING) and r.me for r in message.reactions)

    @staticmethod
    def has_place_link(text: str) -> bool:
        return bool(find_maps_urls(text) or find_post_urls(text))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.channel.id != self.channel_id:
            return
        if message.content.startswith(self.bot.command_prefix):
            return
        if find_post_urls(message.content) and self.bot.llm:
            # 等一下再處理，讓成員有時間補充「這間在台中」之類的說明
            await asyncio.sleep(POST_WAIT_SECONDS)
        try:
            outcome = await self.process(message)
        except QuotaExceeded:
            log.warning("Gemini 每日額度用完，訊息 %s 先不處理（不標 ❓，之後 !scan 會再處理）", message.id)
            return
        if outcome.not_found:
            names = "、".join(outcome.not_found)
            await self.notify(message, f"找不到「{names}」，可以補上城市或直接貼 Google Maps 連結嗎？")
        if outcome.post_unknown:
            await self.notify(message, "看不出這則貼文是哪個地點，可以回覆店名或貼 Google Maps 連結嗎？")

    async def cog_check(self, ctx: commands.Context) -> bool:
        # 這個 cog 的文字指令（!scan）只能在機器人頻道使用
        return require_bot_channel(ctx)

    @commands.command(name="scan")
    async def scan(self, ctx: commands.Context, count: int = SCAN_DEFAULT) -> None:
        """從最舊的開始，處理 N 則還沒處理過的地點連結（Maps / IG / Threads / YouTube / 網頁）：!scan [數量]"""
        source = self.bot.get_channel(self.channel_id)
        if source is None:
            await ctx.reply("找不到「想去的地點」頻道，請檢查 CHANNEL_ID 與權限。", mention_author=False)
            return
        count = max(1, min(count, SCAN_MAX))
        status = await ctx.reply(f"🔍 從 {source.mention} 最舊的訊息開始，找 {count} 個還沒處理的地點連結…",
                                 mention_author=False)

        lines: list[str] = []
        totals = {"saved": 0, "pending": 0}
        processed = remaining = 0
        quota_hit = False
        async for message in source.history(limit=None, oldest_first=True):
            if message.author.bot or message.content.startswith(self.bot.command_prefix):
                continue
            if self._already_handled(message) or not self.has_place_link(message.content):
                continue
            if processed >= count:
                remaining += 1  # 只計數，留給下次 !scan
                continue
            processed += 1
            link = f"[{message.created_at:%m/%d} {message.author.display_name}]({message.jump_url})"
            await status.edit(content=f"🔍 處理中 {processed}/{count}…")
            log.info("!scan %d/%d：處理訊息 %s", processed, count, message.id)
            try:
                o = await asyncio.wait_for(self.process(message), MESSAGE_TIMEOUT)
            except QuotaExceeded:
                quota_hit = True
                processed -= 1
                break
            except asyncio.TimeoutError:
                log.warning("!scan 訊息 %s 處理超過 %d 秒，略過", message.id, MESSAGE_TIMEOUT)
                lines.append(f"{processed}. {link} ⏱️ 處理逾時，下次 `!scan` 會再試")
                continue
            totals["saved"] += o.saved
            if o.saved_names:
                lines.append(f"{processed}. {link} ✅ " + "、".join(o.saved_names))
            if o.ambiguous:
                lines.append(f"{processed}. {link} ❓ 多個結果，請在上面的訊息選擇")
            if o.not_found:
                lines.append(f"{processed}. {link} ❓ Google 查不到：" + "、".join(o.not_found))
            if o.post_unknown:
                lines.append(f"{processed}. {link} ❓ 看不出是哪個地點")
            if not o.saved_names:
                totals["pending"] += 1

        if processed == 0 and not quota_hit:
            await status.edit(content="✅ 沒有還沒處理的地點連結了。")
            return
        header = (f"掃描完成：處理 {processed} 則連結，記錄 {totals['saved']} 個地點，"
                  f"{totals['pending']} 則待處理（❓）。")
        if quota_hit:
            footer = (f"\n⚠️ **Gemini 今天的免費額度用完了**（模型 `{self.bot.config.llm_model}`），先停在這裡。"
                      "沒處理到的訊息不會被標 ❓，明天再 `!scan` 即可。")
        elif remaining:
            footer = f"\n還有 {remaining} 則連結沒處理，再輸入 `!scan {count}` 繼續。"
        else:
            footer = "\n全部處理完了 🎉"
        body = "\n".join(lines)
        if len(header) + len(body) + len(footer) > 1990:
            body = body[: 1990 - len(header) - len(footer) - 5] + "\n…"
        await status.edit(content=f"{header}\n{body}{footer}")


    # ---------- !fix：處理 ❓ ----------

    @staticmethod
    def _is_pending(message: discord.Message) -> bool:
        mine = {str(r.emoji) for r in message.reactions if r.me}
        return PENDING in mine and SAVED not in mine

    async def _suggest(self, message: discord.Message) -> tuple[list[PlaceCandidate], dict[str, list[str]],
                                                                 dict[str, str], str]:
        """請 AI 列候選 → Google 查正式資料。回傳（候選, 各自關鍵字, 各自理由, 來源連結）。"""
        maps_urls = find_maps_urls(message.content)
        post_urls = find_post_urls(message.content)
        candidates: list[PlaceCandidate] = []
        kw_map: dict[str, list[str]] = {}
        reasons: dict[str, str] = {}

        def add(c: PlaceCandidate, keywords: list[str], reason: str) -> None:
            if c.place_id not in kw_map and len(candidates) < MAX_CANDIDATES:
                candidates.append(c)
                kw_map[c.place_id] = keywords
                reasons[c.place_id] = reason

        # Maps 連結：先用 Google 自己的結果；連結裡的地名交給 AI 當線索
        hints = []
        for url in maps_urls:
            for c in await self.bot.maps.resolve_maps_url(url):
                add(c, [], "Google Maps 連結的搜尋結果")
            info = parse_maps_url(await self.bot.maps.expand_url(url))
            if info.query:
                hints.append(f"Google Maps 連結裡的地名：{info.query}")

        context = await self._context(message)
        for q in await self.bot.llm.suggest_places(post_urls, context, hints):
            results = await self.bot.maps.text_search(q.as_text(), max_results=1)
            if results:
                add(results[0], q.keywords, q.reason)

        source = " ".join(clean_url(u) for u in post_urls) or (maps_urls[0] if maps_urls else "")
        return candidates, kw_map, reasons, source

    @commands.command(name="fix", aliases=["處理"])
    async def fix(self, ctx: commands.Context, count: int = FIX_DEFAULT) -> None:
        """處理 ❓ 訊息：AI 列出候選地點，讓大家選：!fix [數量]"""
        if not (self.bot.llm and self.bot.maps):
            await ctx.reply("需要先設定 LLM_API_KEY 與 GOOGLE_MAPS_API_KEY。", mention_author=False)
            return
        source = self.bot.get_channel(self.channel_id)
        if source is None:
            await ctx.reply("找不到「想去的地點」頻道，請檢查 CHANNEL_ID 與權限。", mention_author=False)
            return
        count = max(1, min(count, FIX_MAX))
        status = await ctx.reply(f"🔍 找 {source.mention} 裡有 ❓ 的訊息…", mention_author=False)

        handled = remaining = 0
        async for message in source.history(limit=None, oldest_first=True):
            if message.author.bot or not self._is_pending(message):
                continue
            if handled >= count:
                remaining += 1
                continue
            handled += 1
            await status.edit(content=f"🤔 AI 思考候選地點中 {handled}/{count}…")
            log.info("!fix %d/%d：處理訊息 %s", handled, count, message.id)
            try:
                candidates, kw_map, reasons, src = await asyncio.wait_for(self._suggest(message), MESSAGE_TIMEOUT)
            except QuotaExceeded:
                await status.edit(content=f"⚠️ Gemini 今天的免費額度用完了（模型 `{self.bot.config.llm_model}`），"
                                          f"已處理 {handled - 1} 則，明天再 `!fix`。")
                return
            except asyncio.TimeoutError:
                log.warning("!fix 訊息 %s 超過 %d 秒，略過", message.id, MESSAGE_TIMEOUT)
                continue
            if candidates:
                lines = "\n".join(f"{i + 1}. **{c.name[:40]}** — {c.address[:35]}\n　　💡 {reasons[c.place_id][:50]}"
                                  for i, c in enumerate(candidates))
                text = f"❓ 這則可能是以下哪些地點？（下拉選單可多選）\n{lines}"
            else:
                text = "❓ AI 也想不出可能是哪裡，可以按「✏️ 自己輸入」打店名。"
            await self.notify(message, text, ConfirmView(self, message, candidates, src, [], kw_map))

        if handled == 0:
            await status.edit(content="✅ 沒有 ❓ 的訊息需要處理。")
            return
        tail = f"還有 {remaining} 則 ❓，選完後再輸入 `!fix` 繼續。" if remaining else "這是最後一批了。"
        await status.edit(content=f"已列出 {handled} 則的候選地點，請在上面的訊息選擇。{tail}")


async def setup(bot) -> None:
    await bot.add_cog(Places(bot))
