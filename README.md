# Discord 地點機器人

自動從「想去的地點」頻道抓出地點的名稱與地址，記錄到 Google Sheets，之後可以用 `/list`、`/random` 查詢。

> 架構與開發規則請看 [CLAUDE.md](CLAUDE.md)。

---

## 目前進度

| 功能 | 需要的設定 | 狀態 |
|---|---|---|
| 機器人上線、偵測 Maps 連結並加 📍 | `DISCORD_TOKEN`、`CHANNEL_ID` | ✅ 可以測試 |
| Maps 連結 → 查正式名稱與地址 → 加 ✅ | `GOOGLE_MAPS_API_KEY` | ⏸ 尚未設定 |
| 純文字 / IG、Threads → 抽出店名 | `LLM_API_KEY`（加上 Maps Key） | ⏸ 尚未設定 |
| 永久儲存到 Google Sheets | `SHEET_ID`、`service_account.json` | ⏸ 尚未設定，暫存在記憶體，重啟就會消失 |

沒填的設定會讓對應功能自動停用，不影響啟動。之後補上設定，重啟後功能就會啟用。

---

## 第一次設定（每個開發者各做一次）

> 一個 Token 同一時間只能跑一份程式。開發時請用**自己的測試機器人＋測試伺服器**，不要共用正式機器人。

### 1. 建立測試機器人

1. 到 <https://discord.com/developers/applications> → **New Application**。
2. 左側選 **Bot**：
   - 按 **Reset Token** → 複製 Token（只會顯示一次）。
   - 往下開啟 **Message Content Intent** → 儲存。
3. 左側選 **Installation**：
   - Installation Contexts 只勾 **Guild Install**。
   - Scopes：`bot`、`applications.commands`。
   - 權限只勾：檢視頻道、傳送訊息、新增反應、讀取訊息歷史（**不要給管理員**）。
4. 用 Install Link 把機器人加進你的測試伺服器。

> ⚠️ General Information 頁面的 **Public Key**（64 碼英數字）不是 Token。
> Token 長得像 `MTIz….GAbCdE.xxxx…`，中間有兩個 `.`。

### 2. 取得頻道 ID

Discord 設定 → 進階 → 開啟**開發者模式**，然後對「想去的地點」頻道按右鍵 → **複製頻道 ID**。

### 3. 安裝程式

需要 Python 3.10 以上。

```powershell
git clone <repo 網址>
cd Discord_bot
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

（macOS / Linux 把 `.venv\Scripts\python` 換成 `.venv/bin/python`。）

### 4. 建立 `.env`

```powershell
copy .env.example .env
```

先填這兩個就好：

```
DISCORD_TOKEN=你的機器人 Token
CHANNEL_ID=頻道 ID
```

> `.env` 已在 `.gitignore` 中，**絕不 commit**，也不要把 Token 貼到聊天室。
> Token 外流的話，到 Bot 頁面再按一次 Reset Token。

### 5. 啟動

```powershell
.venv\Scripts\python bot.py
```

看到 `登入為 xxx` 就代表成功。另外會出現三行「未設定 …」的警告，這是正常的。

### 6. 測試

在設定的頻道裡：

- 貼一個 Google Maps 連結 → 訊息應該出現 📍
- 輸入 `!status` → 機器人回覆運作狀態與各功能是否啟用

斜線指令（`/list`、`/random`）第一次同步可能要等幾分鐘才會出現。管理員可以輸入 `!sync` 強制同步。

---

## 指令一覽

| 指令 | 誰能用 | 說明 |
|---|---|---|
| 直接貼訊息 | 所有人 | 自動偵測並記錄地點 |
| `!scan [數量]` | 所有人 | 補抓頻道歷史訊息（預設 200，上限 1000），已打 ✅ 的會跳過 |
| `/list [地區]` | 所有人 | 列出已記錄的地點，可依地區篩選 |
| `/random [地區]` | 所有人 | 隨機抽一個地點 |
| `!status` | 管理員 | 運作狀態、已記錄筆數、各功能是否啟用 |
| `!reload <cog>` | 管理員 | 重新載入模組，例如 `!reload places` |
| `!sync` | 管理員 | 重新同步斜線指令 |

**反應符號**：📍 = 偵測到 Maps 連結，✅ = 已寫入。
查到多個候選結果時，機器人會跳出按鈕讓你選；查不到時會請你補上城市或直接貼 Maps 連結。

---

## 之後要補的設定

### Google Maps API Key → `GOOGLE_MAPS_API_KEY`

1. 到 GCP Console 建立專案 → 啟用 **Places API (New)**。
2. 「API 和服務 → 憑證」→ 建立 API 金鑰。
3. **限制金鑰**：API 限制只選 Places API (New)；正式環境要再限制來源 IP。

### Claude API Key → `LLM_API_KEY`

到 <https://console.anthropic.com> → API Keys 建立金鑰（開頭是 `sk-ant-`）。
預設模型是 `claude-opus-5-5`。如果想省錢，可以在 `.env` 加一行 `LLM_MODEL=claude-haiku-5-5`。

### Google Sheets → `SHEET_ID`

1. 建立一份新的 Google 試算表。網址 `docs.google.com/spreadsheets/d/<這一段>/edit` 中間那段就是 `SHEET_ID`。
2. GCP → IAM → 服務帳號 → 建立 → 金鑰 → 新增 **JSON** 金鑰。
3. 把下載的檔案改名為 `service_account.json`，放到專案根目錄（已在 `.gitignore`）。
4. 試算表按「共用」，把服務帳號的 email（`xxx@xxx.iam.gserviceaccount.com`）加為**編輯者**。只共用這一份試算表。

標題列會自動建立，不用手動填。

---

## 開發

```powershell
.venv\Scripts\python -m pytest     # 跑測試
```

- 新功能 → 在 `cogs/` 新增一個檔案，`bot.py` 會自動載入。
- 商業邏輯放 `services/`，不要在裡面 import discord，並補上 `tests/`。
- 改了 cog 不用重啟，管理員輸入 `!reload <名稱>` 就會生效。

---

## 部署（GCP e2-micro）

```bash
# 在 VM 上，以非 root 使用者 placesbot 執行
git clone <repo 網址> ~/Discord_bot && cd ~/Discord_bot
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
nano .env && chmod 600 .env            # 填正式機器人的 Token（和開發用的分開）

sudo cp deploy/places-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now places-bot
```

| 動作 | 指令 |
|---|---|
| 更新 | `git pull && sudo systemctl restart places-bot` |
| 看 log | `journalctl -u places-bot -f` |
| 狀態 | `systemctl status places-bot` |

VM 設定：區域選 us-west1 / us-central1 / us-east1，標準永久磁碟 ≤ 30GB，不要開 HTTP/HTTPS 防火牆。

---

## 常見問題

| 狀況 | 原因 / 解法 |
|---|---|
| `缺少環境變數 DISCORD_TOKEN` | `.env` 沒建立或沒填 |
| `LoginFailure: Improper token` | Token 錯誤，常見是填成 Public Key，請到 Bot 頁面 Reset Token |
| `PrivilegedIntentsRequired` | Developer Portal 沒開 Message Content Intent |
| 貼了連結沒反應 | `CHANNEL_ID` 填錯、機器人沒有該頻道的權限，或同一個 Token 有另一份程式在跑 |
| 斜線指令沒出現 | 等幾分鐘，或輸入 `!sync` |
| 重啟後資料不見 | 還沒設定 `SHEET_ID`，目前存在記憶體 |
