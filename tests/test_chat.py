from cogs.chat import command_result_text, context_text


def test_context_text_skips_commands_and_link_only():
    assert context_text("!list 大阪") == ""
    assert context_text("https://maps.app.goo.gl/abc") == ""
    assert context_text("  ") == ""
    assert context_text("這間好吃 https://maps.app.goo.gl/abc") == "這間好吃 [連結]"
    assert context_text("我想吃拉麵") == "我想吃拉麵"


def test_random_result_keeps_name_and_address():
    content = ("🎲 就去這裡吧：**[一蘭 道頓堀店](https://maps.google.com/?cid=1)**\n"
               "日本大阪府大阪市中央區（pontus 推薦）\n-# 🔍 (大阪/Osaka) 且 (拉麵/ラーメン)")
    out = command_result_text(content)
    assert out.startswith("🎲 就去這裡吧：一蘭 道頓堀店")
    assert "日本大阪府大阪市中央區（pontus 推薦）" in out
    assert "http" not in out and "**" not in out and "🔍" not in out


def test_list_result_keeps_title_and_names():
    desc = ("• [一蘭](https://maps.google.com/?cid=1) — 大阪市｜拉麵店\n"
            "• [Afuri](https://maps.google.com/?cid=2) — Tokyo｜Ramen")
    assert command_result_text("", "拉麵：共 2 筆", desc) == "拉麵：共 2 筆：一蘭、Afuri"
    assert command_result_text("沒有符合的地點。\n-# 🔍 (火星)") == "沒有符合的地點。"


def test_attachment_tags():
    from cogs.chat import attachment_tags
    files = [("a.png", "image/png"), ("b.jpg", "image/jpeg"), ("c.mp4", "video/mp4"),
             ("報告.pdf", "application/pdf"), ("x", None)]
    assert attachment_tags(files, ["讚"]) == ["[圖片 ×2]", "[影片]", "[檔案：報告.pdf]", "[檔案：x]", "[貼圖：讚]"]
    assert attachment_tags([]) == []


def test_context_text_with_attachments_and_emoji():
    assert context_text("", tags=["[圖片]"]) == "[圖片]"
    assert context_text("看這個", tags=["[圖片]"]) == "看這個 [圖片]"
    assert context_text("https://x.com/a", tags=["[影片]"]) == "[影片]"
    assert context_text("笑死 <:kekw:123456789>") == "笑死 :kekw:"
    assert context_text("<a:dance:42>好") == ":dance:好"
