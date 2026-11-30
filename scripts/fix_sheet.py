"""整理 Google 試算表：補缺的格子、把欄位改成「人看的在前面」的順序。

用法（在專案資料夾）：
    .venv\\Scripts\\python scripts\\fix_sheet.py              # 試跑：只顯示會改什麼，不寫入
    .venv\\Scripts\\python scripts\\fix_sheet.py --fill       # 補缺的格子（照目前欄位位置寫，安全）
    .venv\\Scripts\\python scripts\\fix_sheet.py --reorder    # 先備份成新工作表，再依 SHEET_COLUMNS 重排欄位

補哪些：
- source_type / source_url / message_link：用 message_id 回 Discord 讀原訊息（需要 DISCORD_TOKEN；只讀，不發言）
- keywords：用 Google 的類型名稱（例如「拉麵店」），查不到就用分類
- category：依 Google types 分類

⚠️ --reorder 要等「所有正在跑的機器人」都更新到新版（依標題寫入）之後再做；
   舊版機器人重啟時會把標題列改回舊順序，資料會錯位。
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import load_config  # noqa: E402
from models import source_type_of  # noqa: E402
from services.categories import OTHER, categorize  # noqa: E402
from services.links import clean_url, find_post_urls  # noqa: E402
from services.maps import MapsService, find_maps_urls  # noqa: E402
from services.storage import SHEET_COLUMNS, SheetsStorage, merge_header  # noqa: E402

FILL = "--fill" in sys.argv
REORDER = "--reorder" in sys.argv


async def discord_info(token: str, channel_id: int, message_ids: list[int]) -> dict[int, tuple[str, str]]:
    """message_id → (原訊息連結, 訊息內容)。只讀，不發言、不加反應。"""
    import discord

    if not message_ids:
        return {}
    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)
    out: dict[int, tuple[str, str]] = {}

    @client.event
    async def on_ready():
        try:
            channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
            for mid in message_ids:
                try:
                    m = await channel.fetch_message(mid)
                    out[mid] = (m.jump_url, m.content)
                except discord.HTTPException:
                    print(f"  ⚠️ 讀不到訊息 {mid}（可能被刪了）")
        finally:
            await client.close()

    await client.start(token)
    return out


async def main() -> None:
    c = load_config()
    storage = SheetsStorage(c.service_account_file if c.google_auth == "file" else None, c.sheet_id)
    ws = storage._ws
    rows = ws.get_all_values()
    header = merge_header(rows[0] if rows else [])
    data = [dict(zip(rows[0], r)) for r in rows[1:]]
    print(f"目前欄位：{rows[0]}\n資料：{len(data)} 筆")

    # 1) 來源三欄：回 Discord 讀原訊息
    need_src = [d for d in data if d.get("place_id") and not d.get("message_link")]
    ids = [int(d["message_id"]) for d in need_src if d.get("message_id", "").isdigit() and d["message_id"] != "0"]
    info = await discord_info(c.discord_token, c.channel_id, ids)
    filled = {"來源": 0, "關鍵字": 0, "分類": 0}
    for d in need_src:
        got = info.get(int(d["message_id"])) if d.get("message_id", "").isdigit() else None
        if not got:
            continue
        link, content = got
        urls = find_maps_urls(content) or find_post_urls(content)
        d["message_link"] = link
        if urls:
            d["source_url"] = " ".join(clean_url(u) for u in urls[:3])
            d["source_type"] = source_type_of(urls[0])
        filled["來源"] += 1
        print(f"  來源｜{d['name'][:20]}｜{d.get('source_type', '')}｜{d.get('source_url', '')[:50]}")

    # 2) 關鍵字、分類：問 Google
    maps = MapsService(c.google_maps_api_key, c.places_language) if c.google_maps_api_key else None
    for d in data:
        if not d.get("place_id") or not maps:
            continue
        need_kw, need_cat = not d.get("keywords"), not d.get("category")
        if not (need_kw or need_cat):
            continue
        detail = await maps.get_details(d["place_id"])
        if need_cat:
            d["category"] = categorize(detail.primary_type, detail.types, f"{detail.category} {d['name']}") if detail \
                else OTHER
            filled["分類"] += 1
        if need_kw:
            d["keywords"] = (detail.category if detail and detail.category else "") or d.get("category", "")
            filled["關鍵字"] += 1
            print(f"  關鍵字｜{d['name'][:20]}｜{d['keywords']}")
    if maps:
        await maps.close()
    print(f"\n會補：{filled}")

    if REORDER:
        target = SHEET_COLUMNS + [h for h in header if h not in SHEET_COLUMNS]  # 不認得的手動欄位放最後、保留
        backup = f"備份_{datetime.now():%Y%m%d_%H%M}"
        # 備份放最後面：機器人讀的是「第一個工作表」，備份不能搶到第一個
        ws.spreadsheet.duplicate_sheet(ws.id, insert_sheet_index=len(ws.spreadsheet.worksheets()),
                                       new_sheet_name=backup)
        print(f"已備份到工作表「{backup}」")
        grid = [target] + [[d.get(h, "") for h in target] for d in data]
        ws.clear()
        ws.update(grid, "A1", value_input_option="RAW")
        print(f"✅ 已重排欄位並寫入 {len(data)} 筆：{target}")
    elif FILL:
        if header != rows[0]:
            ws.update([header], "A1")
        updates = []
        for i, d in enumerate(data, start=2):
            old = dict(zip(rows[0], rows[i - 1]))
            for h in header:
                if d.get(h, "") and d.get(h, "") != old.get(h, ""):
                    col = header.index(h)
                    letter = chr(ord("A") + col) if col < 26 else "A" + chr(ord("A") + col - 26)
                    updates.append({"range": f"{letter}{i}", "values": [[d[h]]]})
        if updates:
            ws.batch_update(updates, value_input_option="RAW")
        print(f"✅ 已補 {len(updates)} 格（欄位順序沒動）")
    else:
        print("（試跑，沒有寫入。--fill 補格子；--reorder 備份後重排欄位）")


if __name__ == "__main__":
    asyncio.run(main())
