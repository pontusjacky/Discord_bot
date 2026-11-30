# Discord 地點機器人

自動從「想去的地點」頻道抓出地點的名稱與地址，記錄到 Google Sheets，之後可以用 `/list`、`/random` 查詢。

用到兩個頻道：

| 頻道 | 用途 | 機器人在這裡做什麼 |
|---|---|---|
| 想去的地點（`CHANNEL_ID`） | 大家貼地點 | 只加 📍 / ✅ 反應，**不發言** |
| 機器人頻道（`BOT_CHANNEL_ID`，例如 `#地點機器人`） | 下指令、看回覆 | 確認選項、查不到的提醒、`!scan` / `/list` / `/random` 結果 |

> 架構與開發規則請看 [CLAUDE.md](CLAUDE.md)。

---

## 目前進度

| 功能 | 需要的設定 | 狀態 |
|---|---|---|
| 機器人上線、偵測 Maps 連結並加 📍 | `DISCORD_TOKEN`、`CHANNEL_ID`、`BOT_CHANNEL_ID` | ✅ 可以測試 |
| Maps 連結 → 查正式名稱與地址 → 加 ✅ | `GOOGLE_MAPS_API_KEY` | ⏸ 尚未設定 |
| IG / Threads / YouTube / 網頁連結 → 判斷是哪個地點 | `LLM_API_KEY`（加上 Maps Key） | ✅ Gemini 已測試 |
| 沒有連結的純文字 | — | 不處理（刻意的） |
| 永久儲存到 Google Sheets | `SHEET_ID`、`Key/service_account.json` | ✅ 已測試通過（沒設定時會暫存在記憶體，重啟就消失） |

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

### 2. 建立機器人頻道、取得頻道 ID

1. 在伺服器新增一個文字頻道給機器人用，例如 `#地點機器人`。
2. Discord 設定 → 進階 → 開啟**開發者模式**。
3. 對「想去的地點」頻道按右鍵 → **複製頻道 ID** → 這是 `CHANNEL_ID`。
4. 對機器人頻道按右鍵 → **複製頻道 ID** → 這是 `BOT_CHANNEL_ID`。

機器人在「想去的地點」頻道需要：檢視頻道、讀取訊息歷史、新增反應。
在機器人頻道需要：檢視頻道、傳送訊息。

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

先填這三個就好：

```
DISCORD_TOKEN=你的機器人 Token
CHANNEL_ID=想去的地點頻道 ID
BOT_CHANNEL_ID=機器人頻道 ID
```

> `.env` 已在 `.gitignore` 中，**絕不 commit**，也不要把 Token 貼到聊天室。
> Token 外流的話，到 Bot 頁面再按一次 Reset Token。

### 5. 啟動

```powershell
.venv\Scripts\python bot.py
```

看到 `登入為 xxx` 就代表成功。另外會出現三行「未設定 …」的警告，這是正常的。

### 6. 測試

- 在**想去的地點**頻道貼一個 Google Maps 連結 → 訊息應該出現 📍
- 在**機器人頻道**輸入 `!status` → 機器人回覆運作狀態與各功能是否啟用

斜線指令（`/list`、`/random`）第一次同步可能要等幾分鐘才會出現。管理員可以輸入 `!sync` 強制同步。

---

## 指令一覽

除了「直接貼訊息」以外，所有指令都要在**機器人頻道**使用。在其他頻道輸入會被忽略（斜線指令會收到只有自己看得到的提示）。

| 指令 | 誰能用 | 說明 |
|---|---|---|
| 在想去的地點頻道貼訊息 | 所有人 | 自動偵測並記錄地點 |
| `!scan [數量]` | 所有人 | 從最舊的開始，處理 N 則**還沒處理過的地點連結**（Maps / IG / Threads / YouTube / 網頁；預設 10，上限 50）。沒有連結的訊息不算數，已有 ✅ / ❓ 的會跳過。完成後列出每則結果，並告訴你還剩幾則 |
| `!fix [數量]`（或 `!處理`） | 所有人 | 處理有 ❓ 的訊息：AI 列出可能的地點（附理由；清單型貼文最多 10 個），大家在下拉選單**勾選一個或多個**；都不對可按「✏️ 自己輸入」打店名。預設一次 5 則，上限 10 |
| `/help`（或 `!help`、`!說明`） | 所有人 | 列出所有功能與指令。`/help` 在任何頻道都能用，只有自己看得到 |
| `@漢堡 <一句話>` | 所有人 | 跟機器人聊天，AI 會參考頻道最近 20 則訊息（60 分鐘內），簡短回覆（最多 250 字，每人每 10 秒一次）。請它推薦店家時，會先查試算表和 Google 地圖，只推薦查得到的店，店名會附 Google 地圖連結（平常 3 間，說「多推薦」最多 5 間；提到便宜、學生預算會只找便宜的店）。分享的 YouTube 和一般網頁連結會先抓標題給 AI 看；圖片、影片、檔案 AI 看不到內容，只知道你傳了東西。在「想去的地點」頻道標記時，會改到機器人頻道回覆 |
| `/list [搜尋] [分類]` | 所有人 | 列出已記錄的地點，依分類（🍜 美食〔含咖啡甜點〕、🏞️ 景點、🛍️ 購物、🏨 住宿、📌 其他）分組顯示；「分類」選項可只看某一類。可用地區或關鍵字篩選。AI 會把搜尋字展開成其他語言寫法（大阪＝Osaka、拉麵＝ラーメン），結果下方會顯示實際怎麼搜。**且**：空白、`&`、`AND`、`且`（`/list 大阪 拉麵`）；**或**：`\|`、`\|\|`、`OR`、`或`（`/list 大阪 \| 京都`）。「且」優先於「或」，不支援括號 |
| `/random [搜尋] [分類]` | 所有人 | 隨機抽一個地點，也可限定地區、關鍵字或分類 |
| `!status` | 管理員 | 運作狀態、已記錄筆數、各功能是否啟用 |
| `!reload <cog>` | 管理員 | 重新載入模組，例如 `!reload places` |
| `!sync` | 管理員 | 重新同步斜線指令 |

**IG / Threads / YouTube / 網頁連結怎麼判斷地點**：機器人收到連結後會**等 60 秒**，讓你有時間補一句「這間在台中」「我想去第二張那間」。
接著 Gemini 會綜合三種資訊判斷：貼文摘要（帳號、內文），貼連結時寫的文字，以及前後各 5 則、30 分鐘內的對話。
私人帳號抓不到貼文內容，這時只能靠你們的文字；如果還是看不出來，機器人會請你補店名。

**反應符號**：📍 = 偵測到 Maps 連結，✅ = 已寫入，❓ = 處理過但沒記錄（等大家選、查不到、或看不出地點）。
從按鈕選定後，❓ 會換成 ✅。所有選單都有「✏️ 自己輸入」，可以直接打店名查詢。想重新處理某則 ❓ 訊息：請有「管理訊息」權限的人移除機器人的 ❓，再 `!scan` 即可。
查到多個候選結果時，機器人會在機器人頻道附上原訊息連結並跳出下拉選單，可以**一次勾選多個**（適合「必吃 10 間」這類清單貼文）；查不到時也會在那裡提醒你補上城市或直接貼 Maps 連結。

---

## 之後要補的設定

### Google Maps API Key → `GOOGLE_MAPS_API_KEY`

1. 到 GCP Console 建立專案 → 啟用 **Places API (New)**。
2. 「API 和服務 → 憑證」→ 建立 API 金鑰。
3. **限制金鑰**：API 限制只選 Places API (New)；正式環境要再限制來源 IP。

### Gemini API Key → `LLM_API_KEY`

到 <https://aistudio.google.com/apikey> → **Create API key**（開頭通常是 `AIza`）。
預設模型是 `gemini-3.1-flash-lite`。Google 停用舊模型時，在 `.env` 加 `LLM_MODEL=新名稱` 即可，不用改程式。

聊天想用比較聰明的模型，可以另外設 `CHAT_MODEL`（例如 `gemini-3.5-flash`），找地點和搜尋仍用 `LLM_MODEL`。聊天模型 15 秒沒回、額度用完或出錯時，會自動改用 `LLM_MODEL` 回答，並暫停聊天模型一段時間（出錯 5 分鐘、太頻繁 1 分鐘、每日額度用完 1 小時）。`!status` 和 `/help` 會顯示聊天目前實際用的模型。

Gemini 尖峰時段常回 503（忙碌）。`LLM_MODEL` 重試後仍失敗、逾時或每日額度用完時，會依序改用 `LLM_FALLBACK_MODELS`（逗號分隔，預設 `gemini-3.5-flash-lite`）。找地點、`!scan`、搜尋、聊天都適用。全部模型都失敗時，聊天會回「Google 的 AI 現在很忙」。
Gemini 有免費額度，這個機器人的用量通常不會超過。

### Google Sheets → `SHEET_ID`

1. 建立一份新的 Google 試算表。網址 `docs.google.com/spreadsheets/d/<這一段>/edit` 中間那段就是 `SHEET_ID`。
2. GCP → IAM → 服務帳號 → 建立 → 金鑰 → 新增 **JSON** 金鑰。
3. 把下載的檔案改名為 `service_account.json`，放到專案的 `Key/` 資料夾（`Key/service_account.json`，已在 `.gitignore`）。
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
| 更新 | `./restart_bot.sh`（git pull → 需要時裝套件 → 檢查語法 → 重啟 → 顯示 log；加 `-f` 會持續看 log） |
| 更新（手動） | `git pull && sudo systemctl restart places-bot` |
| 看 log | `journalctl -u places-bot -f` |
| 狀態 | `systemctl status places-bot` |

VM 設定：區域選 us-west1 / us-central1 / us-east1，標準永久磁碟 ≤ 30GB，不要開 HTTP/HTTPS 防火牆。

### Google Sheets 改用 VM 綁定的服務帳號（不放金鑰檔）

在 VM 上不需要把 `service_account.json` 複製過去，直接把服務帳號「綁」在 VM 上，比較安全：金鑰不會外流，也不用定期換。

1. **啟用 Google Sheets API**：在 VM 所在的 GCP 專案啟用（本機用的若是同一個專案，應該已經啟用）。
2. **把服務帳號綁到 VM，並開放 Sheets 存取範圍**。這一步要先把 VM 停機：
   ```bash
   gcloud compute instances stop <VM名稱> --zone <區域>
   gcloud compute instances set-service-account <VM名稱> --zone <區域> \
     --service-account <服務帳號email> \
     --scopes https://www.googleapis.com/auth/spreadsheets
   gcloud compute instances start <VM名稱> --zone <區域>
   ```
   - 可以沿用本機那個服務帳號，試算表就不用重新共用。
   - **不要**用 VM 預設的 Compute Engine 服務帳號（權限太大），也不用給服務帳號任何 IAM 角色：能不能寫入只看試算表有沒有共用給它。
   - 預設的存取範圍**不包含** Sheets，沒加 `--scopes` 會出現權限不足的錯誤。
3. **試算表共用**給這個服務帳號 email（編輯者）。
4. **VM 上的 `.env`** 設 `GOOGLE_AUTH=vm`，`GOOGLE_SERVICE_ACCOUNT_FILE` 可以拿掉。
5. 測試：`.venv/bin/python scripts/test_sheet.py`，第一步會顯示 VM 綁定的服務帳號 email。

本機開發維持 `GOOGLE_AUTH=file`（或不寫，預設就是 file），照舊讀 `Key/service_account.json`。

---

## 常見問題

| 狀況 | 原因 / 解法 |
|---|---|
| `缺少環境變數 …` | `.env` 沒建立或沒填（`DISCORD_TOKEN`、`CHANNEL_ID`、`BOT_CHANNEL_ID` 必填） |
| 指令沒反應 | 要在機器人頻道下指令 |
| `LoginFailure: Improper token` | Token 錯誤，常見是填成 Public Key，請到 Bot 頁面 Reset Token |
| `PrivilegedIntentsRequired` | Developer Portal 沒開 Message Content Intent |
| 貼了連結沒反應 | `CHANNEL_ID` 填錯、機器人沒有該頻道的權限，或同一個 Token 有另一份程式在跑 |
| 斜線指令沒出現 | 等幾分鐘，或輸入 `!sync` |
| 重啟後資料不見 | 還沒設定 `SHEET_ID`，目前存在記憶體 |
