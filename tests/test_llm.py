import pytest
import json

from services.llm import ContextMessage, build_prompt, find_social_urls, parse_llm_output, parse_og_meta


def test_parse_llm_output():
    raw = json.dumps({"places": [{"name": "阿宗麵線", "city": "台北", "keywords": ["麵線", " "]}, {"name": "  ", "city": ""},
                                 {"name": "某咖啡", "city": ""}]})
    out = parse_llm_output(raw)
    assert [(q.name, q.city) for q in out] == [("阿宗麵線", "台北"), ("某咖啡", "")]
    assert out[0].as_text() == "阿宗麵線 台北"
    assert out[0].keywords == ["麵線"] and out[1].keywords == []


def test_parse_llm_output_empty():
    assert parse_llm_output('{"places": []}') == []


def test_find_social_urls_posts_and_reels_only():
    text = ("看這個 https://www.instagram.com/p/DAbc123/?igsh=xyz 還有 "
            "https://instagram.com/reel/Cxyz_9/ 和 https://www.instagram.com/someshop/ "
            "跟 https://maps.app.goo.gl/abc")
    assert find_social_urls(text) == [
        "https://www.instagram.com/p/DAbc123/?igsh=xyz",
        "https://instagram.com/reel/Cxyz_9/",
    ]


def test_find_social_urls_threads():
    text = "https://www.threads.com/@foodie.tw/post/DBx1yZ?xmt=abc 跟 https://threads.net/@a_b/post/C9 還有 https://www.threads.com/@foodie.tw"
    assert find_social_urls(text) == [
        "https://www.threads.com/@foodie.tw/post/DBx1yZ?xmt=abc",
        "https://threads.net/@a_b/post/C9",
    ]


def test_find_social_urls_none_for_plain_text():
    assert find_social_urls("下次去吃阿宗麵線") == []


def test_parse_og_meta_any_attr_order_and_entities():
    page = ('<meta property="og:title" content="小島咖啡 (@island_cafe) &#x2022; Instagram">'
            "<meta content='📍台中市西區 &amp; 好喝' property='og:description'>"
            '<meta property="og:image" content="x.jpg">')
    assert parse_og_meta(page) == {"title": "小島咖啡 (@island_cafe) • Instagram", "description": "📍台中市西區 & 好喝"}


def test_build_prompt_includes_preview_target_and_context():
    ctx = [ContextMessage("小明", "週末要去台中"),
           ContextMessage("小華", "https://www.instagram.com/p/X/ 這間", is_target=True),
           ContextMessage("小明", "第二張那間看起來不錯")]
    prompt = build_prompt({"https://www.instagram.com/p/X/": {}}, ctx)
    assert "（抓不到貼文內容）" in prompt
    assert "【貼連結的訊息】\n小華：" in prompt
    assert "週末要去台中" in prompt and "第二張那間" in prompt
    assert prompt.index("週末要去台中") < prompt.index("第二張那間")  # 由舊到新


def test_is_daily_quota():
    from services.llm import is_daily_quota
    daily = ("Quota exceeded for metric: generate_content_free_tier_requests, limit: 20, "
             "description: Generate content requests per day limit exceeded on Free Tier. Please retry in 14h9m30s.")
    assert is_daily_quota(daily)
    assert not is_daily_quota("Resource exhausted. Please retry in 21.5s.")


def test_clip_reply_limits_length():
    from services.llm import CHAT_MAX_CHARS, clip_reply
    assert clip_reply("  你好  ") == "你好"
    long = clip_reply("哈" * 500)
    assert len(long) == CHAT_MAX_CHARS and long.endswith("…")


def test_strip_mentions():
    from cogs.chat import strip_mentions
    assert strip_mentions("<@123> 你好", 123) == "你好"
    assert strip_mentions("<@!123>你好<@123>", 123) == "你好"
    assert strip_mentions("<@999> 你好", 123) == "<@999> 你好"


def test_build_chat_prompt():
    from services.llm import ContextMessage, build_chat_prompt
    assert build_chat_prompt("小明", "你好") == "[小明 說] 你好"
    out = build_chat_prompt("小明", "我叫什麼？", [ContextMessage("小明", "我叫小明"), ContextMessage("漢堡", "嗨小明！")])
    assert out.index("我叫小明") < out.index("嗨小明！") < out.index("【標記你的訊息】") < out.index("[小明 說] 我叫什麼？")


class _Resp:
    def __init__(self, text):
        self.text = text


@pytest.mark.asyncio
async def test_chat_falls_back_when_chat_model_rate_limited():
    from services.llm import LLMService, RateLimited
    svc = LLMService("fake-key", "lite", "smart")
    calls = []

    async def fake_generate(content, config, model=None, patient=True, quick=False):
        calls.append(model or "lite")
        if model == "smart":
            raise RateLimited("smart", daily=True)
        return _Resp("備用模型的回答")

    svc._generate = fake_generate
    assert await svc.chat("你好") == "備用模型的回答"
    assert calls == ["smart", "lite"]
    assert svc.chat_model_in_use == "lite"  # 每日額度用完：暫停聊天模型
    calls.clear()
    await svc.chat("再一次")
    assert calls == ["lite"]  # 暫停期間直接用備用模型，不浪費一次呼叫


@pytest.mark.asyncio
async def test_generate_falls_back_to_backup_model():
    from services.llm import LLMService, QuotaExceeded
    svc = LLMService("fake-key", "lite", fallback_models=["lite", "backup"])
    assert svc.fallback_models == ["backup"]  # 跟主模型一樣的會被去掉
    calls = []

    async def busy_then_ok(content, config, model, patient=True):
        calls.append(model)
        return None if model == "lite" else _Resp("ok")

    svc._generate_one = busy_then_ok
    assert (await svc._generate("hi", None)).text == "ok"
    assert calls == ["lite", "backup"]

    async def all_quota(content, config, model, patient=True):
        raise QuotaExceeded(model)

    svc._generate_one = all_quota
    with pytest.raises(QuotaExceeded):
        await svc._generate("hi", None)

    async def quota_then_busy(content, config, model, patient=True):
        if model == "lite":
            raise QuotaExceeded(model)
        return None

    svc._generate_one = quota_then_busy
    assert await svc._generate("hi", None) is None  # 不是全部額度用完：回 None（顯示「很忙」）


def test_strip_speaker_tags():
    from services.llm import strip_speaker_tags
    assert strip_speaker_tags("[漢堡 說] 好喔，題目丟上來") == "好喔，題目丟上來"
    assert strip_speaker_tags("[濃厚魚介 說] 那吃什麼好\n\n「ㄌㄨㄞˋ」是什麼意思？") == "「ㄌㄨㄞˋ」是什麼意思？"
    assert strip_speaker_tags("x 等於 4") == "x 等於 4"
    assert strip_speaker_tags("我覺得 [漢堡 說] 不在開頭就不動") == "我覺得 [漢堡 說] 不在開頭就不動"


class _Call:
    def __init__(self, name, args):
        self.name, self.args = name, args


class _ToolResp:
    """第一次回傳工具呼叫，第二次回傳文字。"""
    def __init__(self, calls=None, text=""):
        from google.genai import types
        self.function_calls = calls
        self.text = text
        self.candidates = [type("C", (), {"content": types.Content(role="model", parts=[])})()]


@pytest.mark.asyncio
async def test_chat_runs_tools_then_answers():
    from services.llm import CHAT_MAX_CHARS, CHAT_RECOMMEND_MAX_CHARS, LLMService
    svc = LLMService("fake-key", "lite")
    seen = []

    class Tools:
        async def search_saved_places(self, query, category=""):
            seen.append(("saved", query))
            return "一蘭｜大阪｜拉麵"

        async def search_google_maps(self, query, budget=""):
            seen.append(("maps", query))
            return ""

    replies = [_ToolResp([_Call("search_saved_places", {"query": "大阪 拉麵"})]),
               _ToolResp(text="・一蘭：" + "好吃" * 300)]

    async def fake_generate(content, config, model=None, patient=True, quick=False):
        return replies.pop(0)

    svc._generate = fake_generate
    reply = await svc.chat("推薦大阪拉麵", "小明", [], Tools())
    assert seen == [("saved", "大阪 拉麵")]
    assert reply.startswith("・一蘭") and CHAT_MAX_CHARS < len(reply) <= CHAT_RECOMMEND_MAX_CHARS  # 有查資料：放寬字數


@pytest.mark.asyncio
async def test_run_chat_tool_handles_bad_input():
    from services.llm import run_chat_tool

    class Tools:
        async def search_saved_places(self, query, category=""):
            raise RuntimeError("boom")

        async def search_google_maps(self, query, budget=""):
            return "ok"

    assert await run_chat_tool(Tools(), "search_saved_places", {"query": "x"}) == "查詢失敗。"
    assert await run_chat_tool(Tools(), "nope", {"query": "x"}) == "沒有 nope 這個工具。"
    assert await run_chat_tool(Tools(), "search_google_maps", {}) == "沒有給查詢內容。"


def test_wants_recommendation():
    from services.llm import wants_recommendation
    for t in ["神戶三宮美食", "太少了 幫我多推薦", "我需要窮人吃得起的", "附近有什麼好吃的", "推薦印度料理"]:
        assert wants_recommendation(t), t
    for t in ["你好", "拉麵好吃嗎", "我喜歡熱騰騰的肉汁", "為什麼天空是藍的"]:
        assert not wants_recommendation(t), t


def test_chat_system_without_persona_is_default():
    from services.llm import CHAT_PROMPT, build_chat_system
    assert build_chat_system(None) == CHAT_PROMPT
    assert build_chat_system("   ") == CHAT_PROMPT


def test_chat_system_appends_persona_after_rules():
    from services.llm import CHAT_PROMPT, build_chat_system
    s = build_chat_system("被稱讚時先否認")
    assert s.startswith(CHAT_PROMPT)          # 功能規則在前、不被取代
    assert "被稱讚時先否認" in s
    assert "機器人分身" in s                  # 自動加上身分說明（分身，不是本人）
    assert s.rstrip().endswith("客服句。")      # 優先順序規則放最後


def test_chat_system_clips_long_persona():
    from services.llm import PERSONA_MAX_CHARS, build_chat_system
    s = build_chat_system("字" * (PERSONA_MAX_CHARS + 500))
    assert s.count("字") <= PERSONA_MAX_CHARS + 50
