# Discord 地點機器人

朋友群組的 Discord 有一個「想去的地點」頻道。這隻機器人負責從頻道訊息中抓出地點的**名稱與地址**，並記錄下來，方便日後查詢。專案由多人共同開發。

## 核心流程

1. 監聽「想去的地點」頻道的新訊息；`!scan` 指令可補抓歷史訊息（`channel.history()`）。
2. 依訊息類型抽出地點：
   - **Google Maps 連結**（`maps.app.goo.gl`、`google.com/maps`）：展開短網址 → 呼叫 Google Places API 取得正式名稱、地址、`place_id`。**這條路不使用 AI。**
   - **其他連結（IG、Threads、YouTube、部落格、新聞…）**：抓連結摘要（一律經過 `services/links.py`，只連公開網址；YouTube 用 oEmbed），連同貼連結那則訊息與前後對話（前後各 5 則、30 分鐘內）交給 LLM，判斷連結介紹的是哪個地點（和地點無關的連結回傳空、標 ❓），輸出「店名＋城市」，再拿去 Places API（Text Search）查正式資料。即時訊息會先等 60 秒，讓成員補充說明。
   - **沒有連結的純文字**：不處理，不送 LLM。
   - **例外：搜尋**：`/list`、`/random` 的搜尋字送 LLM 展開成多語寫法（固定 JSON 格式，結果有快取）；且／或 由 `services/search.py` 程式處理，不交給 AI。
   - **例外：聊天**：成員標記機器人時（`cogs/chat.py`），把那句話連同同頻道最近 20 則有用的訊息（60 分鐘內）送 LLM 回一句話（字數上限 `CHAT_MAX_CHARS`、每人冷卻）。會讀標記那則裡的連結摘要（Maps 用 Places API 查店名地址），但不會記錄地點；記錄只在「想去的地點」頻道。推薦店家時，AI 會用 function calling 先查試算表（`search_saved_places`）與 Google 地圖（`search_google_maps`，每次聊天最多 2 次、field mask 不變），推薦的店名必須來自查詢結果（`cogs/chat.py` 會刪掉查詢結果裡沒有的推薦行，並把店名換成 Google 地圖連結；對方在要推薦時強制先查）。預算用 Text Search 的 `priceLevels` 篩選（只是篩選條件，field mask 不變）。評分／價格目前不提供（Places 的評分欄位較貴；Gemini 的 Google 搜尋在免費方案沒有額度）。聊天可選擇套用人格（`.env` 的 `PERSONA_FILE`，例如 `persona/persona.md`）：只改語氣，接在 `CHAT_PROMPT` 功能規則後面（`build_chat_system`），衝突時以功能規則為準；名字仍是漢堡、被問到要承認是 AI。`persona/` 下除了範本都不 commit。人格 RAG（`services/persona_rag.py`）：素材放 `persona/corpus/*.txt`，`scripts/build_persona_index.py` 建索引到 `persona/rag/index.json`（Gemini `gemini-embedding-001`，免費方案每段算一次請求、每分鐘 100 次），聊天時找最相關 3 段接在對話前面；失敗就略過。素材裡的具體經歷要用「她」講，不能說成機器人自己的。
   - **原則：AI 只負責理解文字，名稱和地址一律以 Places API 回傳的資料為準，不採用 AI 產生的地址。**
   - 查不到或有多個候選結果時，在 Discord 回覆讓使用者確認，不要自己猜。
3. 寫入儲存（暫定 Google Sheets），以 `place_id` 去重。
4. 寫入成功就在原訊息加 ✅；偵測到 Maps 連結加 📍。
5. 機器人**不在「想去的地點」頻道發言**：確認選項、查不到的提醒、所有指令與結果都在機器人頻道（`BOT_CHANNEL_ID`），回覆時附上原訊息連結。

## 檔案架構

```
bot.py              # 進入點：讀設定、自動載入 cogs/ 下所有模組、啟動
config.py           # 集中讀取 .env
models.py           # 資料結構，例如 Place(name, address, place_id, url, author, message_id)
cogs/               # 只負責 Discord 互動：收訊息 → 呼叫 service → 回覆
  places.py         #   監聽頻道、偵測連結、!scan
  query.py          #   /list <搜尋>、/random 等查詢指令
  admin.py          #   重新載入 cog、狀態檢查（限管理員）
services/           # 外部服務邏輯，不 import discord，要能單獨測試
  maps.py           #   展開短網址、Places API
  llm.py            #   從文字抽店名＋城市
  storage.py        #   寫入／查詢／去重
  search.py         #   搜尋語法（且／或）與多語比對
  categories.py     #   地點分類（美食、景點…），依 Google types
  links.py          #   聊天用：一般連結 → 標題與摘要（只連公開網址）
  persona_rag.py    #   聊天人格的 RAG：素材切段、embedding、找相關段落
tests/              # 測 services
deploy/places-bot.service   # systemd 設定
```

規則：
- 商業邏輯放 `services/`，`cogs/` 保持精簡。
- 新增功能時，在 `cogs/` 新增一個檔案，不要在 `bot.py` 塞邏輯。
- 一個 Token 同一時間只能跑一份程式，否則會重複處理訊息。開發時各自用**自己的測試機器人＋測試伺服器**。

## 技術選擇

- Python 3、discord.py、python-dotenv
- LLM：Google Gemini（`google-genai`），只用來從文字抽店名＋城市
- Developer Portal 需開啟 **Message Content Intent**
- 機器人權限只給：檢視頻道、傳送訊息、新增反應、讀取訊息歷史（不給管理員）
- 安裝方式：只用「公會安裝」，Scopes 為 `bot` + `applications.commands`
- Places API（New）：呼叫時一定要設 **field mask**，只拿 `displayName`、`formattedAddress`、`id` 等必要欄位，避免落入較貴的計價等級（分類用的 `primaryType`、`types` 屬同一等級；評分、價位屬較貴等級，不要加）
- 分類（美食、景點、購物、住宿、其他）由 `services/categories.py` 依 Google `types` 用規則對應，不用 AI；寫在試算表的 `category` 欄

## 安全規則（重要）

- Token、API Key 只放 `.env`，`.env` 必須在 `.gitignore` 中，**絕不 commit**。
- 不要把 Token 或 Key 印到 log。
- Places API Key 在 GCP 限制為只能呼叫 Places API，並限制來源 IP。
- Google Sheets 服務帳號只共享那一份試算表。
- 試算表欄位順序由 `services/storage.py` 的 `SHEET_COLUMNS` 決定（人看的在前、程式用的在後）；讀寫一律依標題名稱對位，新欄位補在最後。整理試算表用 `scripts/fix_sheet.py`（補缺格、`--reorder` 會先備份再重排）。
- Sheets 認證由 `GOOGLE_AUTH` 決定：本機 `file`（讀 `Key/` 下的金鑰檔）；VM 上 `vm`（用 VM 綁定的服務帳號，存取範圍只開 spreadsheets，不放金鑰檔、不給 IAM 角色）。
- 開發用與正式用機器人分開，各自一組 Token。

## 部署（預計）

- GCP Compute Engine **e2-micro**（免費額度）：區域 us-west1 / us-central1 / us-east1，標準永久磁碟 ≤30GB，不開 HTTP/HTTPS 防火牆。
- 用 systemd 常駐（`Restart=always`），以非 root 使用者執行，`.env` 權限設為 600。
- 更新：在 VM 上執行 `./restart_bot.sh`（git pull → 需要時裝套件 → 檢查語法 → 重啟）；log：`journalctl -u places-bot -f`。

## 環境變數（.env）

```
DISCORD_TOKEN=
CHANNEL_ID=
BOT_CHANNEL_ID=
GOOGLE_MAPS_API_KEY=
LLM_API_KEY=
SHEET_ID=
GOOGLE_AUTH=file   # 選填：file（本機金鑰檔，預設）或 vm（GCP VM 綁定的服務帳號）
PERSONA_FILE=      # 選填：聊天人格檔，例如 persona/persona.md
```
