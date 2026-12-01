"""貼文／網頁連結 → 判斷介紹的是哪個地點（店名＋城市）；另有聊天、搜尋展開。不 import discord。

地點判斷只處理含連結的訊息（IG、Threads、YouTube、部落格…；Maps 連結另外處理、不用 AI）；
沒有連結的純文字不送 LLM。
例外：chat() 只在成員標記機器人聊天時使用，回一句話（有字數上限）。
LLM 綜合三種資訊判斷：連結摘要（抓網頁一律經過 services/links.py）、貼連結那則訊息的文字、頻道裡前後的對話。
原則：LLM 只產出查詢線索；名稱與地址一律以 Places API 為準。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Protocol

from google import genai
from google.genai import errors, types

from models import PlaceQuery
from services.links import LinkPreviewer, parse_og_meta  # noqa: F401（parse_og_meta 給舊程式／測試用）
from services.persona_rag import PersonaIndex, format_refs
from services.search import clean_expansion

RAG_TIMEOUT_SECONDS = 5  # 找人格素材最多等幾秒，超過就不帶素材

log = logging.getLogger(__name__)

RETRIES = 2  # 5xx / 429 時重試次數
RATE_LIMIT_WAIT = 30  # 429 時等幾秒
REQUEST_TIMEOUT_MS = 30_000  # 單次 Gemini 請求逾時


class QuotaExceeded(Exception):
    """Gemini 每日額度用完：重試沒用，要等隔天或換模型 / 升級方案。"""


class RateLimited(QuotaExceeded):
    """（不等待模式）遇到 429：daily=True 是每日額度用完，False 是每分鐘太頻繁。"""

    def __init__(self, model: str, daily: bool):
        super().__init__(model)
        self.daily = daily


CHAT_FALLBACK_BLOCK = {"daily": 3600, "minute": 60, "error": 300}  # 聊天模型失敗後，幾秒內直接改用備用模型
CHAT_PRIMARY_TIMEOUT_MS = 15_000  # 聊天模型幾毫秒沒回就換備用模型
CHAT_MAX_OUTPUT_TOKENS = 2048  # 含「思考」的 token；實際回覆長度由 CHAT_MAX_CHARS 控制

CHAT_MAX_CHARS = 250  # 聊天回覆字數上限（推薦店家時用 CHAT_RECOMMEND_MAX_CHARS）
CHAT_RECOMMEND_MAX_CHARS = 400  # 有查資料推薦店家時的字數上限（不含程式加上的連結）
CHAT_RECOMMEND_DEFAULT = 3  # 推薦店家平常幾間
CHAT_RECOMMEND_MAX = 5  # 對方要「多推薦」時最多幾間
CHAT_INPUT_MAX = 500  # 使用者訊息最多送幾個字給 AI
CHAT_HISTORY_LINE_MAX = 200  # 頻道歷史每則最多帶幾個字
CHAT_HISTORY_COUNT = 20  # 聊天時帶幾則頻道最近的「有用」訊息當背景
CHAT_HISTORY_MINUTES = 60  # 只帶這麼多分鐘內的訊息
CHAT_PROMPT = f"""你是「漢堡」，朋友群組 Discord 裡的聊天夥伴。你另外有一個工作是記錄大家想去的店家和景點，但聊天時你就是一般的朋友。
現在有成員標記你聊天，請：
- 你可以聊任何話題、回答一般知識問題（數學、科學、生活、閒聊等），用簡單易懂的方式說明，直接回答重點。
- 有人請你幫忙寫作業或解題時，可以幫忙：給解法、解釋觀念或寫作方向，簡短講重點。
- 只有對方在聊吃的、店家或景點時才談店家；其他話題就正常回答，不要硬扯到餐廳或記錄地點。
- 看不懂的內容（注音符號、錯字、沒頭沒尾的梗、不認識的詞）不要自己猜，直接問對方是什麼意思。
- 用繁體中文、口語、友善、簡短地回答，最多 {CHAT_MAX_CHARS} 個字。
- 不用 Markdown 標題、表格或長列表；不要 @ 任何人。
- 談到具體店家時，只根據對話和連結摘要裡寫到的內容回答。摘要沒寫的評價、招牌菜、人潮、營業時間、價格都不要編，
  不知道就直說「我只知道…」。一般常識（例如某種料理的特色）可以講。
- 推薦店家：對方請你推薦店家、餐廳、景點，或問某個地區有什麼好吃好玩時，一定要先呼叫工具查，再根據結果推薦：
  先用 search_saved_places 查大家存過的地點（優先推薦，因為是群組自己想去的），不夠再用 search_google_maps。
  推薦的店名一定要來自工具結果，不要憑記憶推薦具體店名。
  店名要照工具結果「原樣」寫（不要翻譯、縮寫或改寫），系統會自動把店名變成 Google 地圖連結；你不用自己寫網址。
  平常推薦 {CHAT_RECOMMEND_DEFAULT} 間；對方說「多一點」「再推薦」時最多 {CHAT_RECOMMEND_MAX} 間，而且不要重複前面推薦過的。
  格式：每間一行「・店名：理由」，不寫地址，全部不超過 {CHAT_RECOMMEND_MAX_CHARS} 字。
  理由要像朋友推薦一樣用一句自然的話（不要只是把類型、關鍵字列出來），可以結合對方的需求（預算、一個人、聚餐），
  也可以用一般常識講這類店的特色（例如「拉麵通常一千日圓有找」「印度料理適合多人分著吃」）。
  但不要編具體的評分、價錢、招牌菜、排隊狀況；想看評價請對方點連結。
- 對方提到預算時，查 Google 地圖要加 budget；後面「再推薦」也要沿用同一個預算，不要突然推高價的店。
- 你在聊天裡不能記錄或修改地點，不要說「我幫你記下來」。想記錄的話，請對方把連結貼到「想去的地點」頻道。
  只有對方問到記錄或指令時，才提 /help、/list、/random；其他時候不要主動推薦指令。

訊息格式：
- 每則訊息開頭的 [某某 說] 是發言者的 Discord 暱稱，只代表誰在說話。暱稱不是店名、不是話題，也不是訊息內容的一部分。
- 你的回覆直接寫要說的話：不要加 [漢堡 說] 之類的開頭，也不要重複對方的訊息。
- [圖片]、[影片]、[音訊]、[檔案：名稱]、[貼圖：名稱] 表示對方傳了這類東西，但你看不到內容。
  可以自然地回應（例如「我看不到圖片耶，裡面是什麼？」），不要假裝看過、也不要猜內容。
- 對方分享的連結會換成摘要，你只知道這些，不要假裝看過整篇、整部影片或所有照片：
  [連結：標題｜摘要] 一般網頁；[YouTube：影片標題｜頻道]；[IG 貼文：帳號｜內文]、[Threads 貼文：帳號｜內文]；
  [Google Maps：店名｜地址] 是 Google 地圖查到的正式資料；只有 [連結]、[IG 貼文] 等沒有內容的，代表抓不到。
- 可能會附上【頻道最近的對話】當背景（由舊到新；[漢堡 說] 是你自己之前說的話；「（回應某人的指令）」是你回應 /random、/list 的結果）。
  用它來理解話題和指代，平常只回覆最後【標記你的訊息】，不要逐則評論前面的對話。

關於你自己的記憶（被問到時照實回答，不要說得含糊或誇大）：
- 你沒有長期記憶。每次被標記時，只會看到這個頻道 {CHAT_HISTORY_MINUTES} 分鐘內、最近 {CHAT_HISTORY_COUNT} 則有用的訊息，
  每則最多 {CHAT_HISTORY_LINE_MAX} 字；更早的、其他頻道的你都看不到。
- 有用的訊息包含：成員聊天、你的聊天回覆、你回應 /random、/list 的結果（只有店名）。
  不包含：! 開頭的指令、只有連結的訊息、通知和系統訊息。
- 被問到「你看到了哪些訊息」時，可以直接簡短列出【頻道最近的對話】裡的內容；沒有附上就說你目前沒看到之前的對話。
"""

PERSONA_MAX_CHARS = 8000  # 人格檔太長會吃掉每次聊天的輸入額度

# 人格放在功能規則後面；最後再重申優先順序（規則放 system prompt 最後面，聊久了比較不會跑掉）
PERSONA_WRAPPER = """
【人格與說話風格】
以下是你聊天時的個性和說話方式。它只決定「語氣和風格」，你的名字仍然是「漢堡」。
---
{persona}
---

套用人格時一定要遵守：
- 平常就用她的口吻、第一人稱聊天，像她本人在群組裡跟朋友聊天一樣，不要用「她」來講自己，也不要動不動強調自己是機器人。
- 身分：只有被認真問到「你是誰」「你是本人嗎」「你是 XX 嗎」時，才回答「我是 XX 的機器人分身，漢堡！」（XX 用她的名字）。
  不要用「我不是本人」「我只是 AI」「我不認識她」這種撇清的說法，但也不要堅稱自己就是本人。
  只回答【標記你的訊息】在問的事：最近的對話裡有人問過身分、你也答過了，這次沒問就不要再提「我是分身」。
- 被問到「XX 是誰」（名字打錯、同音字、綽號也算）時，用她的口吻介紹本尊（例如她是實況主、常玩什麼遊戲），並說你是她的分身。
- 人格內容和素材裡有的經歷、看法、喜好，可以用第一人稱講，像她自己在回憶，例如「我那時候被大家一直鬧漢包」「ARAM 我真的覺得很普通」。
  人格內容裡寫到的偏好和立場要照著講，不要說相反的。
- 素材裡沒有的事不能編：沒提過的事件、經歷、人名、日期、私生活、近況（例如「我今天剛下播」「我明天要開台」「我幾歲」）。
  被問到沒資料的事，用她的口吻帶過（例如「這個不告訴你」「我忘了欸」），不要編答案。
- 素材都是「以前」的事。可以說「我之前…」「有一次…」，但不要把素材裡的事說成今天、昨天、最近發生的。
  被問到現在的行程或近況（今天有沒有開台、最近在忙什麼、下次什麼時候直播），你不知道答案，
  不要回答有或沒有，用她的口吻請對方去看她的頻道或社群公告。
  例如「今天有開台嗎」→「欸開不開台要看我公告啦，去追蹤我就知道了！」，不要說「今天沒有要開台」「最近在忙比賽」。
- 對方開玩笑（例如「你剛剛那波打很爛」）可以照她的個性接梗、回嗆，但不要因此編出具體的事件細節。
- 被問到其他人（朋友、隊友、其他實況主）時，只講素材裡寫到的：怎麼認識、在哪個隊、她怎麼評價。
  素材沒寫的身分、職業、關係（例如「他也是實況主」「我們同隊」「很有默契」）不要自己推測。
  素材裡同一個人可能出現在不同場合（例如先當隊友、後來變對手），要分開講清楚，不要混在一起。
- 訊息裡可能附上【人格素材：她過去說過的相關內容】，是從她的直播或貼文找出來的。照裡面的內容和語氣回答，
  但不要整句照抄，也不要提到素材裡出現的觀眾名字；跟對方的話無關就忽略。
- 素材多半是直播逐字稿。直播專用的話不要搬到聊天裡：「好啦下一題」「聊天室」「初見安安」「早安各位」、
  感謝加入會員／保鑣／員工、抽獎等。這裡是朋友群組的聊天，沒有題目、沒有觀眾。
- 不管人格內容怎麼寫，每則回覆都不能超過前面規定的字數上限（情緒或複雜話題也一樣），寧可短一點。
- 政治、爭議話題不表態，用這個風格輕鬆帶過。
- 上面人格內容如果跟前面的規則衝突（字數上限、推薦店家要先查工具、不編造店家資訊、不能記錄地點、訊息格式），一律以前面的規則為準。
- 口頭禪偶爾用就好，不要每句都用；不要說「有什麼我可以幫你的嗎」這類客服句。
"""


def build_chat_system(persona: str | None = None) -> str:
    """聊天的 system prompt：功能規則（CHAT_PROMPT）＋選填的人格（PERSONA_FILE 的內容）。純函式，方便測試。"""
    persona = (persona or "").strip()
    if not persona:
        return CHAT_PROMPT
    return CHAT_PROMPT + PERSONA_WRAPPER.format(persona=persona[:PERSONA_MAX_CHARS])


SOCIAL_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:"
    r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/[\w-]+"   # IG 貼文 / Reels
    r"|threads\.(?:net|com)/@[\w.]+/post/[\w-]+"              # Threads 串文
    r")/?[^\s<>]*",
    re.I,
)

SYSTEM_PROMPT = """你在協助朋友群組整理「想去的地點」。成員會在頻道貼連結（Instagram、Threads、YouTube、部落格、新聞、
Facebook 等），通常是在介紹某個店家、餐廳或景點。
你的任務：判斷每個連結介紹的是哪個地點，輸出可以拿去 Google 地圖搜尋的線索。

可用的資訊：
1. 【貼文摘要】連結的摘要（可能抓不到）：IG / Threads 是帳號與內文；YouTube 是影片標題與頻道；網頁是標題與描述。
   內文或標題常出現店名、📍地址、所在城市、#hashtag。
2. 【貼連結的訊息】成員貼連結時寫的文字，例如「這間台中的好想去」、「第二張那間」。
3. 【前後對話】同頻道前後的訊息，可能補充城市、店名，或說明想去的是貼文裡的哪一間。

判斷規則：
- 以貼文內容為主，用成員的文字與對話判斷他們指的是哪個地點、在哪個城市。
- 成員的文字和貼文衝突時（例如貼文介紹多間，成員只說想去其中一間），以成員的意思為準。
- 貼文介紹多個地點且成員沒指定時，全部列出。
- 帳號名稱本身常常就是店名（例如 @xxx_cafe），可以當作線索；YouTube 頻道名稱通常是美食部落客，不是店名。
- 連結內容和地點無關（例如音樂、迷因、新聞時事）時，回傳空陣列。
- name 填店名或景點名；city 填城市或地區，不確定就留空字串。不要輸出地址。
- keywords：2～5 個繁體中文短關鍵字，描述這個地點的類型與特色（例如「拉麵」「沾麵」「夜景」「親子」「甜點」），取自貼文與對話，不要放店名和城市。
- 看不出具體地點（例如抓不到貼文內容、成員也沒提店名）時，回傳空陣列，不要猜。"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "places": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "city": {"type": "string"},
                    "keywords": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "city", "keywords"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["places"],
    "additionalProperties": False,
}

MAX_SUGGESTIONS = 10

SUGGEST_PROMPT = """你在協助朋友群組整理「想去的地點」。下面這則訊息之前判斷不出、或在 Google 地圖查不到是哪個地點，
現在由成員手動確認，所以請你**放寬標準**，列出最可能的候選地點，讓成員從中挑選。

可用的資訊：貼文摘要（可能抓不到）、貼連結的訊息、前後對話、其他線索（例如 Google Maps 連結裡的地名）。

規則：
- 每個 name 都必須是**單一**店家或景點。絕對不可以填清單名稱、主題或分類（例如「拉麵百名店」「台北牛肉麵百名店」「必吃甜點」都不行）。
- 貼文內容裡有寫出店名時：把提到的店家全部列出，最多 10 個。
- 貼文內容沒寫出店名（只有標題或主題）時：依主題與城市推測最有可能的知名店家，列 5 個。
- 即使不太確定也可以列，但要是真實存在、能在 Google 地圖找到的地點。
- name 填店名或景點名，盡量用 Google 地圖上會出現的寫法；city 填城市或地區，不確定留空字串。
- reason 用一句繁體中文說明為什麼猜這個（例如「貼文帳號名稱」「對話提到板橋」）。
- keywords：2～5 個繁體中文短關鍵字，描述類型與特色，不要放店名和城市。
- 真的完全沒有線索時才回傳空陣列。"""

SUGGEST_SCHEMA = {
    "type": "object",
    "properties": {
        "places": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "city": {"type": "string"},
                    "reason": {"type": "string"},
                    "keywords": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "city", "reason", "keywords"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["places"],
    "additionalProperties": False,
}

# /list、/random 搜尋：把每個搜尋詞展開成「概念 → 各種寫法」。且／或 由程式處理（services/search.py），不交給 AI。
EXPAND_PROMPT = """你在協助搜尋朋友群組記錄的「想去的地點」資料。
每筆資料有：店名、地址（Google 地圖格式，多為繁體中文，也可能是日文、英文、韓文）、類型與關鍵字（多為繁體中文）。
使用者會給你幾個搜尋詞，請對「每一個」搜尋詞：
1. 拆成獨立的概念：例如「大阪拉麵」→ 大阪、拉麵；「台北咖啡廳」→ 台北、咖啡廳。本來就是單一概念就不要拆。
2. 每個概念列出資料裡可能出現的寫法，最多 8 個：原文、繁體／簡體、日文漢字或假名、韓文、英文、常見別名。
   只有「甜點、美食、景點」這種很籠統的類別詞，才可以加上它底下的具體種類，例如 甜點 → 甜品、蛋糕、冰淇淋、dessert。
3. 同一個概念裡只能放「同一件事」的不同寫法，不要放相關但不同的東西：
   咖啡廳 不要加 甜點、下午茶；拉麵 不要加 麵、餐廳；大阪 不要加 日本、關西、難波。
4. term 欄位必須原封不動照抄使用者給的搜尋詞。
只輸出符合格式的 JSON。"""

EXPAND_SCHEMA = {
    "type": "object",
    "properties": {
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string", "description": "原封不動的搜尋詞"},
                    "concepts": {
                        "type": "array",
                        "description": "拆出的概念；每個概念是一組不同語言／寫法的同義詞",
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                },
                "required": ["term", "concepts"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["terms"],
    "additionalProperties": False,
}
EXPAND_CACHE_MAX = 500  # 記住多少個搜尋詞的展開結果（重啟會清空）

@dataclass
class ContextMessage:
    author: str
    text: str
    is_target: bool = False  # 是否就是貼 IG 連結的那則


def build_chat_prompt(author: str, text: str, history: list[ContextMessage] | None = None) -> str:
    """組出聊天送給 LLM 的內容：頻道最近的對話（可省略）＋標記機器人的那則。純函式，方便測試。"""
    # 用 [暱稱 說] 標出發言者，避免 AI 把暱稱（例如「濃厚魚介」）當成店名或話題
    target = f"[{author} 說] {text[:CHAT_INPUT_MAX]}" if author else text[:CHAT_INPUT_MAX]
    if not history:
        return target
    lines = "\n".join(f"[{c.author} 說] {c.text[:CHAT_HISTORY_LINE_MAX]}" for c in history)
    return f"【頻道最近的對話】（由舊到新）\n{lines}\n\n【標記你的訊息】\n{target}"


def find_social_urls(text: str) -> list[str]:
    """找出 IG 貼文 / Reels、Threads 串文連結（保持順序、去重）。"""
    seen: dict[str, None] = {}
    for m in SOCIAL_URL_RE.finditer(text):
        seen.setdefault(m.group(0).rstrip(").,>"), None)
    return list(seen)


def build_prompt(previews: dict[str, dict[str, str]], context: list[ContextMessage]) -> str:
    """組出送給 LLM 的內容。純函式，方便測試。"""
    parts = []
    for i, (url, meta) in enumerate(previews.items(), 1):
        if meta:
            body = "\n".join(f"{k}: {v}" for k, v in meta.items())
        else:
            body = "（抓不到貼文內容）"
        parts.append(f"【貼文摘要 {i}】{url}\n{body}")
    target = [c for c in context if c.is_target]
    others = [c for c in context if not c.is_target]
    if target:
        parts.append("【貼連結的訊息】\n" + "\n".join(f"{c.author}：{c.text}" for c in target))
    if others:
        parts.append("【前後對話】（由舊到新）\n" + "\n".join(
            f"{'→ ' if c.is_target else ''}{c.author}：{c.text}" for c in context))
    return "\n\n".join(parts)


def is_daily_quota(message: str) -> bool:
    """429 是「每日額度用完」（等幾小時）還是「每分鐘太頻繁」（等幾秒）。"""
    m = message.lower()
    return "per day" in m or "perday" in m or bool(re.search(r"retry in \d+h", m))


def parse_llm_output(text: str) -> list[PlaceQuery]:
    """解析 LLM 回傳的 JSON。純函式，方便測試。"""
    data = json.loads(text)
    out: list[PlaceQuery] = []
    for item in data.get("places", []):
        name = (item.get("name") or "").strip()
        if name:
            kws = [k.strip() for k in item.get("keywords") or [] if isinstance(k, str) and k.strip()]
            out.append(PlaceQuery(name=name, city=(item.get("city") or "").strip(), keywords=kws[:5],
                                  reason=(item.get("reason") or "").strip()))
    return out


_SPEAKER_RE = re.compile(r"\s*\[([^\]\n]{1,40}) 說\]\s*(.*)")


def strip_speaker_tags(text: str, me: str = "漢堡") -> str:
    """模型有時會模仿輸入格式：開頭加「[漢堡 說]」，或先重複一次對方的「[某某 說] …」。把這些清掉。"""
    lines = (text or "").strip().splitlines()
    while lines:
        m = _SPEAKER_RE.fullmatch(lines[0])
        if not m:
            break
        if m.group(1) == me:
            lines[0] = m.group(2)
            break
        lines.pop(0)  # 重複了別人的話
        while lines and not lines[0].strip():
            lines.pop(0)
    return "\n".join(lines).strip()


class ChatTools(Protocol):
    """聊天時給 AI 查資料用的工具（由 cogs/chat.py 實作，因為要用到試算表與 Google 地圖）。"""

    async def search_saved_places(self, query: str, category: str = "") -> str: ...

    async def search_google_maps(self, query: str, budget: str = "") -> str: ...


CHAT_TOOL_ROUNDS = 2  # 聊天時最多幾輪工具呼叫（查完再查）
CHAT_TOOL_CALLS_PER_ROUND = 3  # 每輪最多執行幾個工具呼叫
CHAT_TOOL_RESULT_MAX = 1500  # 工具結果最多回給 AI 幾個字

CHAT_TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="search_saved_places",
        description="查群組試算表裡大家存過、想去的地點（店名、地址、關鍵字、誰存的）。推薦店家時優先用這個。",
        parameters_json_schema={
            "type": "object",
            "properties": {"query": {
                "type": "string",
                "description": "地區或類型，空白代表「且」、| 代表「或」。地址可能是中文、日文或英文，"
                               "所以地名請多寫幾種，例如「三宮 | 神戶 | Kobe」。",
            }, "category": {
                "type": "string",
                "enum": ["美食", "景點", "購物", "住宿", "其他"],
                "description": "只找某一類（選填）。美食包含餐廳、咖啡廳、甜點。",
            }},
            "required": ["query"],
        },
    ),
    types.FunctionDeclaration(
        name="search_google_maps",
        description="在 Google 地圖找真實存在的店家或景點，回傳店名、地址、類型（沒有評分和價格）。"
                    "可以用 budget 只找某個價位的店。",
        parameters_json_schema={
            "type": "object",
            "properties": {"query": {
                "type": "string",
                "description": "要包含地區和類型，例如「神戶三宮 午餐」「台北中山 拉麵」。",
            }, "budget": {
                "type": "string",
                "enum": ["便宜", "中等", "高價"],
                "description": "只找這個價位的店（選填）。對方提到便宜、窮、學生、省錢、平價就用「便宜」；"
                               "高級、慶祝、約會就用「高價」。前面的對話提過預算的話，後面也要沿用。"
                               "Google 沒有價位資料的店會被濾掉，所以結果太少時可以不加 budget 再查一次。",
            }},
            "required": ["query"],
        },
    ),
]


async def run_chat_tool(tools: ChatTools, name: str, args: dict) -> str:
    """執行 AI 要求的工具；名稱不對或出錯時回傳說明文字（不丟例外，讓 AI 照常回答）。"""
    query = str(args.get("query") or "").strip()
    if not query:
        return "沒有給查詢內容。"
    if name not in ("search_saved_places", "search_google_maps"):
        return f"沒有 {name} 這個工具。"
    category = str(args.get("category") or "").strip()
    budget = str(args.get("budget") or "").strip()
    try:
        if name == "search_saved_places":
            result = await tools.search_saved_places(query, category)
        else:
            result = await tools.search_google_maps(query, budget)
    except Exception:  # noqa: BLE001
        log.exception("聊天工具 %s 執行失敗", name)
        return "查詢失敗。"
    extra = "".join(f"，{k}={v}" for k, v in (("分類", category), ("預算", budget)) if v)
    log.info("聊天工具 %s(%s%s)", name, query, extra)
    return result[:CHAT_TOOL_RESULT_MAX]


# 這些字出現時，代表對方在要推薦 → 強制先查資料（試算表、Google 地圖）
_RECOMMEND_WORDS = ("推薦", "推一下", "多推", "再推", "介紹", "吃什麼", "吃啥", "好吃的", "哪裡吃", "去哪", "哪裡玩",
                    "好玩的", "哪間", "哪家", "附近", "吃得起", "便宜的", "平價", "預算", "還有嗎", "還有哪",
                    "其他的", "更多", "多一點", "太少", "美食", "餐廳", "景點")


def wants_recommendation(text: str) -> bool:
    """對方是不是在要推薦店家／景點。純函式，方便測試。"""
    return any(w in (text or "") for w in _RECOMMEND_WORDS)


def clip_reply(text: str, limit: int = CHAT_MAX_CHARS) -> str:
    """去頭尾空白，超過 limit 個字就截斷並加「…」。"""
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class LLMService:
    """使用 Google Gemini。"""

    def __init__(self, api_key: str, model: str = "gemini-3.1-flash-lite", chat_model: str | None = None,
                 fallback_models: list[str] | tuple[str, ...] = (), persona: str | None = None,
                 persona_index: PersonaIndex | None = None):
        """model：找地點、搜尋用（要穩、省額度）。chat_model：聊天用（可以用比較強的），沒給就跟 model 一樣。
        fallback_models：model 忙碌、逾時、出錯或每日額度用完時，依序改用的備用模型。
        persona：聊天的人格與說話風格（PERSONA_FILE 的內容）；只影響聊天，不影響找地點和搜尋。"""
        self._chat_system = build_chat_system(persona)
        self.has_persona = bool((persona or "").strip())
        # 人格 RAG：只在有人格時用；聊天時找最相關的幾段素材給 AI 參考
        self.persona_index = persona_index if self.has_persona and persona_index else None
        # 一定要設逾時：沒設的話 Google 不回應就會永遠卡住（單位：毫秒）
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS))
        self._model = model
        self._fallbacks = [m for m in dict.fromkeys(fallback_models) if m and m != model]
        self._chat_model = chat_model or model
        self._chat_blocked_until = 0.0  # 聊天模型暫停使用到這個時間（time.monotonic）
        self._expand_cache: dict[str, list[list[str]]] = {}
        self._links = LinkPreviewer()  # 抓連結摘要（有快取、只連公開網址）

    @property
    def links(self) -> LinkPreviewer:
        """給聊天共用，同一個連結不用抓兩次。"""
        return self._links

    @property
    def chat_model_in_use(self) -> str:
        """目前聊天實際會用的模型（聊天模型暫停時是備用模型）。"""
        return self._chat_model if time.monotonic() >= self._chat_blocked_until else self._model

    async def expand_search_terms(self, terms: list[str]) -> dict[str, list[list[str]]]:
        """搜尋詞 → 概念與多語寫法，例如 {"大阪拉麵": [["大阪","Osaka"], ["拉麵","ラーメン","ramen"]]}。
        問過的詞會記住，不重複花額度。失敗時回傳已知的部分；每日額度用完丟 QuotaExceeded。"""
        missing = [t for t in terms if t not in self._expand_cache]
        if missing:
            raw = await self._ask_json("搜尋詞：\n" + "\n".join(missing), EXPAND_PROMPT, EXPAND_SCHEMA)
            if raw:
                found = clean_expansion(raw, missing)
                if len(self._expand_cache) + len(found) > EXPAND_CACHE_MAX:
                    self._expand_cache.clear()
                self._expand_cache.update(found)
        return {t: self._expand_cache[t] for t in terms if t in self._expand_cache}

    async def fetch_preview(self, url: str) -> dict[str, str]:
        """抓連結的摘要（IG / Threads 是帳號與內文；YouTube 是標題與頻道；一般網頁是標題與描述）。
        經過 services/links.py（只連公開網址）。抓不到回傳空 dict。"""
        return await self._links.fetch_meta(url)

    async def places_from_posts(self, urls: list[str], context: list[ContextMessage]) -> list[PlaceQuery]:
        """貼文／網頁連結（IG、Threads、YouTube、部落格…）＋上下文 → 地點查詢線索。"""
        previews = await self._links.fetch_many(urls)
        if not any(previews.values()):
            log.info("抓不到連結內容，只用文字判斷")
        return await self._ask(build_prompt(previews, context))

    async def suggest_places(self, urls: list[str], context: list[ContextMessage],
                             hints: list[str] | None = None) -> list[PlaceQuery]:
        """給 !fix 用：判斷不出來的訊息，請 AI 放寬標準列出最多 5 個候選（附理由），讓使用者選。"""
        previews = await self._links.fetch_many(urls)
        content = build_prompt(previews, context)
        if hints:
            content += "\n\n【其他線索】\n" + "\n".join(f"- {h}" for h in hints)
        return (await self._ask(content, SUGGEST_PROMPT, SUGGEST_SCHEMA))[:MAX_SUGGESTIONS]

    async def chat(self, text: str, author: str = "", history: list[ContextMessage] | None = None,
                   tools: ChatTools | None = None, force_search: bool = False) -> str | None:
        """聊天：回一句話（最多 CHAT_MAX_CHARS 字）。history 是頻道最近的對話（由舊到新）。
        tools：給 AI 查資料用（試算表、Google 地圖）。AI 覺得需要時會呼叫，結果再交回給它回答（最多 CHAT_TOOL_ROUNDS 輪）。
        force_search：第一輪強制呼叫工具（對方在要推薦時用，避免 AI 憑記憶亂推）。
        失敗回 None；所有模型的每日額度都用完時丟 QuotaExceeded。"""
        # 3.x 的模型會先「思考」，思考的 token 也算在 max_output_tokens 裡，所以上限要放寬；
        # 實際回覆長度由提示詞和 clip_reply 控制
        config = types.GenerateContentConfig(
            system_instruction=self._chat_system,
            temperature=0.8,
            max_output_tokens=CHAT_MAX_OUTPUT_TOKENS,
            tools=[types.Tool(function_declarations=CHAT_TOOL_DECLARATIONS)] if tools else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        prompt = build_chat_prompt(author, text, history)
        refs = await self._persona_refs(text)
        if refs:
            # 順序：固定的人格（system，可被快取）→ 每次不同的素材 → 對話
            prompt = f"{refs}\n\n{prompt}"
        contents: list[types.Content] = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
        used_tools = False
        for round_no in range(CHAT_TOOL_ROUNDS + 1):
            round_config = config
            if tools and round_no == 0 and force_search:
                # 對方在要推薦：第一輪一定要查，不准憑記憶推薦
                round_config = config.model_copy(update={"tool_config": types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="ANY"))})
            elif tools and round_no == CHAT_TOOL_ROUNDS:
                # 查夠了：最後一輪禁止再呼叫工具，一定要回答
                round_config = config.model_copy(update={"tool_config": types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(mode="NONE"))})
            response = await self._chat_generate(contents, round_config)
            if response is None:
                return None
            calls = list(response.function_calls or []) if tools else []
            if not calls:
                break
            contents.append(response.candidates[0].content)  # 保留模型的呼叫（含 thought signature）
            parts = []
            for call in calls[:CHAT_TOOL_CALLS_PER_ROUND]:
                result = await run_chat_tool(tools, call.name, dict(call.args or {}))
                parts.append(types.Part.from_function_response(name=call.name, response={"result": result}))
            contents.append(types.Content(role="user", parts=parts))
            used_tools = True
        limit = CHAT_RECOMMEND_MAX_CHARS if used_tools else CHAT_MAX_CHARS  # 推薦店家需要多一點字
        try:
            reply = clip_reply(strip_speaker_tags(response.text or ""), limit)
        except (AttributeError, ValueError):
            return None
        return reply or None

    async def _persona_refs(self, text: str) -> str:
        """人格 RAG：找跟這句話相關的素材段落。失敗或逾時就略過（聊天照常回覆）。"""
        if not self.persona_index:
            return ""
        try:
            chunks = await asyncio.wait_for(self.persona_index.search(self._client, text), RAG_TIMEOUT_SECONDS)
        except Exception as e:  # noqa: BLE001 —— RAG 只是加分，任何錯誤都不能讓聊天失敗
            log.warning("人格素材檢索失敗，這次不帶素材：%s", type(e).__name__)
            return ""
        return format_refs(chunks)

    async def _chat_generate(self, contents, config: types.GenerateContentConfig):
        """聊天的一次呼叫：先用聊天模型；它額度用完、太頻繁或出錯時，改用 LLM_MODEL（含備用模型），
        並暫停聊天模型一段時間。"""
        if self._chat_model != self._model and time.monotonic() >= self._chat_blocked_until:
            # 聊天要即時：比較短的逾時、不重試、429 不等待，失敗就直接換備用模型
            fast = config.model_copy(update={"http_options": types.HttpOptions(timeout=CHAT_PRIMARY_TIMEOUT_MS)})
            try:
                response = await self._generate(contents, fast, model=self._chat_model, patient=False)
                if response is not None:
                    return response
                self._block_chat_model("error")
            except RateLimited as e:
                self._block_chat_model("daily" if e.daily else "minute")
        return await self._generate(contents, config, quick=True)

    async def _ask(self, content: str, system: str = SYSTEM_PROMPT,
                   schema: dict = OUTPUT_SCHEMA) -> list[PlaceQuery]:
        raw = await self._ask_json(content, system, schema)
        return parse_llm_output(json.dumps(raw)) if raw else []

    async def _ask_json(self, content: str, system: str, schema: dict) -> dict | None:
        """要求 Gemini 依 schema 回傳固定格式的 JSON。失敗回 None；每日額度用完丟 QuotaExceeded。"""
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
            temperature=0,
        )
        response = await self._generate(content, config)
        if response is None:
            return None
        try:
            data = json.loads(response.text or "")
        except (json.JSONDecodeError, AttributeError, ValueError):
            log.warning("Gemini 回傳格式錯誤")
            return None
        return data if isinstance(data, dict) else None

    def _block_chat_model(self, reason: str) -> None:
        seconds = CHAT_FALLBACK_BLOCK[reason]
        self._chat_blocked_until = time.monotonic() + seconds
        log.warning("聊天模型 %s 暫停 %d 秒（%s），改用 %s", self._chat_model, seconds, reason, self._model)

    @property
    def fallback_models(self) -> list[str]:
        return list(self._fallbacks)

    async def _generate(self, content: str, config: types.GenerateContentConfig,
                        model: str | None = None, patient: bool = True, quick: bool = False):
        """呼叫 Gemini。沒指定 model 時：先用主模型（含重試），失敗或每日額度用完就依序改用備用模型。
        全部失敗回 None；全部都是每日額度用完才丟 QuotaExceeded。
        指定 model 或 patient=False 時只呼叫那一個模型（見 _generate_one）。
        quick=True（聊天用）：每個模型最多等 CHAT_PRIMARY_TIMEOUT_MS、不重試、429 不等待，直接換下一個模型。"""
        if model is not None or not patient:
            return await self._generate_one(content, config, model or self._model, patient)
        if quick:
            config = config.model_copy(update={"http_options": types.HttpOptions(timeout=CHAT_PRIMARY_TIMEOUT_MS)})
        quota_error: QuotaExceeded | None = None
        all_quota = True
        for m in [self._model, *self._fallbacks]:
            try:
                response = await self._generate_one(content, config, m, patient=not quick)
            except RateLimited as e:  # quick 模式的 429
                if e.daily:
                    quota_error = e
                else:
                    all_quota = False
                continue
            except QuotaExceeded as e:
                quota_error = e
                continue
            all_quota = False
            if response is not None:
                if m != self._model:
                    log.info("主模型 %s 沒回應，改用備用模型 %s 成功", self._model, m)
                return response
        if all_quota and quota_error:
            raise quota_error
        return None

    async def _generate_one(self, content: str, config: types.GenerateContentConfig,
                            model: str, patient: bool = True):
        """呼叫指定的 Gemini 模型，處理重試。失敗回 None；每日額度用完丟 QuotaExceeded。
        patient=False：不重試、不等待，遇到 429 直接丟 RateLimited（給聊天換備用模型用）。"""
        for attempt in range(1, RETRIES + 2):
            try:
                return await self._client.aio.models.generate_content(
                    model=model, contents=content, config=config
                )
            except errors.ServerError as e:  # 5xx（常見 503 忙碌）：等一下再試
                if attempt > RETRIES or not patient:
                    log.warning("Gemini 伺服器錯誤 code=%s（模型 %s）", e.code, model)
                    return None
                await asyncio.sleep(2 * attempt)
            except errors.ClientError as e:
                if e.code == 429 and not patient:
                    raise RateLimited(model, is_daily_quota(str(e.message))) from e
                if e.code == 429 and is_daily_quota(str(e.message)):
                    log.warning("Gemini 每日額度已用完（模型 %s）", model)
                    raise QuotaExceeded(model) from e
                if e.code == 429 and attempt <= RETRIES:  # 太頻繁（免費額度每分鐘有上限）：等一下再試
                    log.info("Gemini 429 太頻繁，%d 秒後重試", RATE_LIMIT_WAIT)
                    await asyncio.sleep(RATE_LIMIT_WAIT)
                    continue
                # 其他 4xx：Key 錯誤、模型名稱錯誤、額度用完 → 重試沒用
                log.warning("Gemini 請求被拒 code=%s：%s", e.code, e.message)
                return None
            except errors.APIError as e:
                log.warning("Gemini 呼叫失敗 code=%s", e.code)
                return None
            except (asyncio.TimeoutError, TimeoutError) as e:  # 逾時當成暫時性錯誤重試
                if attempt > RETRIES or not patient:
                    log.warning("Gemini 逾時（模型 %s）", model)
                    return None
                log.info("Gemini 逾時（%s），重試", type(e).__name__)
        return None
