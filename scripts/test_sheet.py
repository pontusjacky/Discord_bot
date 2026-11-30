"""測試 Google Sheets 連線：寫入一筆測試資料 → 確認去重 → 讀回 → 刪除。

用法：.venv\\Scripts\\python scripts\\test_sheet.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from models import Place  # noqa: E402
from services.storage import COLUMNS, SheetsStorage, default_credentials  # noqa: E402

TEST_ID = "TEST_PLACE_ID_DELETE_ME"


async def main() -> int:
    sheet_id = os.getenv("SHEET_ID", "").strip()
    key_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "Key/service_account.json")
    use_vm = os.getenv("GOOGLE_AUTH", "file").strip().lower() in {"vm", "cloud", "adc", "雲端"}

    print("1. 檢查設定")
    if not sheet_id:
        print("   ❌ .env 沒填 SHEET_ID")
        return 1
    if use_vm:
        try:
            creds = default_credentials()
        except RuntimeError as e:
            print(f"   ❌ {e}")
            return 1
        email = getattr(creds, "service_account_email", "?")
        print(f"   ✅ 認證：VM 綁定的服務帳號 {email}")
    else:
        if not Path(key_file).exists():
            print(f"   ❌ 找不到金鑰檔 {key_file}，請放到 Key/ 資料夾")
            return 1
        email = json.loads(Path(key_file).read_text(encoding="utf-8")).get("client_email", "?")
        print(f"   ✅ 認證：金鑰檔，服務帳號 {email}")

    print("2. 連線試算表")
    try:
        storage = SheetsStorage(None if use_vm else key_file, sheet_id)
        await storage.exists("x")  # 觸發讀取與建立標題列
    except Exception as e:  # noqa: BLE001
        name = type(e).__name__
        print(f"   ❌ {name}: {e}")
        if "PermissionError" in name or "403" in str(e):
            print(f"   → 請把試算表「共用」給 {email}，權限選「編輯者」")
        elif "SpreadsheetNotFound" in name or "404" in str(e):
            print("   → SHEET_ID 錯誤，或試算表沒有共用給服務帳號")
        elif "has not been used" in str(e) or "disabled" in str(e):
            print("   → 到 GCP 啟用 Google Sheets API")
        elif use_vm and ("scope" in str(e).lower() or "insufficient" in str(e).lower()):
            print("   → VM 的存取範圍（scopes）沒有包含 Sheets，見 README「部署」的設定步驟")
        return 1
    print(f"   ✅ 已連線，標題列：{', '.join(COLUMNS)}")

    print("3. 寫入測試資料")
    p = Place(name="測試地點（可刪）", address="測試地址", place_id=TEST_ID, url="https://example.com",
              author="test_sheet.py", message_id=0)
    first = await storage.add(p)
    second = await storage.add(p)
    print(f"   {'✅' if first else '⚠️ 已存在（上次測試沒刪乾淨）'} 第一次寫入")
    print(f"   {'✅' if not second else '❌'} 重複寫入被擋下（place_id 去重）")

    print("4. 讀回")
    found = [x for x in await storage.all() if x.place_id == TEST_ID]
    print(f"   {'✅' if found else '❌'} 讀到 {len(found)} 筆測試資料")

    print("5. 刪除測試資料")
    ws = storage._ws
    cell = ws.find(TEST_ID)
    while cell:
        ws.delete_rows(cell.row)
        cell = ws.find(TEST_ID)
    print("   ✅ 已刪除")

    ok = found and not second
    print("\n🎉 Google Sheets 測試通過" if ok else "\n❌ 測試未通過")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
