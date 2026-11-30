"""/help、!help：列出機器人功能。在任何頻道都能用；/help 只有自己看得到。"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands


def build_help_embed(bot) -> discord.Embed:
    cfg = bot.config
    places = f"<#{cfg.channel_id}>"
    bot_ch = f"<#{cfg.bot_channel_id}>"
    e = discord.Embed(
        title="🍔 地點機器人使用說明",
        description=f"在 {places} 貼地點連結，機器人會自動記錄店名與地址到試算表。\n指令請在 {bot_ch} 使用。",
        color=discord.Color.orange(),
    )
    e.add_field(
        name="📌 自動記錄（直接貼連結）",
        value=(
            "• **Google Maps 連結** → 直接查正式店名、地址\n"
            "• **IG / Threads / YouTube / 網頁連結** → 等 60 秒讓你補充說明，AI 再看內容＋前後對話判斷是哪裡\n"
            "• 只有在「想去的地點」頻道才會記錄；沒有連結的純文字不會處理\n"
            "• 有多個可能時會跳出選單，可**多選**；都不對可按「✏️ 自己輸入」"
        ),
        inline=False,
    )
    e.add_field(
        name="🔎 查詢",
        value=(
            "`/list [搜尋] [分類]` 依 🍜 美食、🏞️ 景點、🛍️ 購物、🏨 住宿、📌 其他 分組列出；"
            "搜尋可用地區或關鍵字，AI 會自動加上其他語言寫法（大阪＝Osaka、拉麵＝ラーメン）\n"
            "　• **且**（都要符合）：空白、`&`、`AND`、`且`，例如 `/list 大阪 拉麵`\n"
            "　• **或**（符合一個就好）：`|`、`||`、`OR`、`或`，例如 `/list 大阪 | 京都`\n"
            "`/random [搜尋] [分類]` 隨機抽一個，例如 `/random 京都` 分類選 🏞️ 景點"
        ),
        inline=False,
    )
    e.add_field(
        name="💬 聊天",
        value=("標記我＋一句話，例如 `@漢堡 你好`，我會參考頻道最近的對話，用 AI 簡短回覆（每人每 10 秒一次）\n"
               "• 請我推薦店家（例如 `@漢堡 推薦三宮便宜的午餐`），我會先查大家存的地點和 Google 地圖再推薦，"
               "附地圖連結；說「多推薦」會再給新的，提到便宜／預算會只找便宜的\n"
               "• 貼連結問我也可以，我會先看連結內容；聊天不會記錄地點，要記錄請貼到想去的地點頻道"),
        inline=False,
    )
    e.add_field(
        name="🧹 整理舊訊息",
        value=(
            "`!scan [數量]` 從最舊的開始處理 N 則還沒處理的連結（預設 10，上限 50）\n"
            "`!fix [數量]`（或 `!處理`）處理 ❓ 訊息：AI 列候選讓大家勾選（預設 5，上限 10）"
        ),
        inline=False,
    )
    e.add_field(
        name="🏷️ 反應符號",
        value="📍 偵測到 Maps 連結　✅ 已記錄　❓ 處理過但還沒記錄（可用 `!fix`）",
        inline=False,
    )
    e.add_field(
        name="🛠️ 管理員",
        value="`!status` 運作狀態　`!reload <模組>` 重新載入　`!sync` 同步斜線指令",
        inline=False,
    )
    status = [
        f"Places API {'✅' if bot.maps else '❌'}",
        f"AI {'✅ ' + cfg.llm_model if bot.llm else '❌'}",
        f"聊天 {bot.llm.chat_model_in_use if bot.llm else '❌'}",
        f"儲存 {'Google Sheets' if cfg.sheet_id else '記憶體（暫存）'}",
    ]
    e.set_footer(text="目前狀態：" + "｜".join(status))
    return e


class Help(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="help", description="列出機器人的功能與指令")
    async def help_slash(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_help_embed(self.bot), ephemeral=True)

    @commands.command(name="help", aliases=["說明"])
    async def help_text(self, ctx: commands.Context) -> None:
        """列出機器人的功能與指令"""
        await ctx.reply(embed=build_help_embed(self.bot), mention_author=False)


async def setup(bot) -> None:
    await bot.add_cog(Help(bot))
