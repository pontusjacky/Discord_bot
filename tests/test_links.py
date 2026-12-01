import pytest

from services.links import find_urls, format_preview, is_public_ip, parse_page


def test_find_urls_strips_trailing_punctuation():
    assert find_urls("看 https://youtu.be/abc。還有(https://a.com/x)") == ["https://youtu.be/abc", "https://a.com/x"]
    assert find_urls("沒有連結") == []


def test_parse_page_prefers_og_then_title():
    og = '<meta property="og:title" content="影片標題"><meta property="og:description" content="說明 &amp; 介紹">'
    assert parse_page(og) == ("影片標題", "說明 & 介紹")
    plain = '<title> 一般網頁 </title><meta name="description" content="簡介">'
    assert parse_page(plain) == ("一般網頁", "簡介")
    assert parse_page("<html></html>") == ("", "")


def test_format_preview():
    assert format_preview("標題", "摘要") == "[連結：標題｜摘要]"
    assert format_preview("標題", "") == "[連結：標題]"
    assert format_preview("", "") == "[連結]"


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1",
                                "169.254.169.254", "::1", "fd00::1", "0.0.0.0", "::ffff:127.0.0.1"])
def test_private_ips_blocked(ip):
    assert not is_public_ip(ip)


@pytest.mark.parametrize("ip", ["8.8.8.8", "142.250.72.14", "2001:4860:4860::8888"])
def test_public_ips_allowed(ip):
    assert is_public_ip(ip)


def test_find_urls_keeps_chinese_url():
    assert find_urls("https://zh.wikipedia.org/wiki/漢堡，好吃") == ["https://zh.wikipedia.org/wiki/漢堡"]


def test_find_post_urls_excludes_maps_and_discord():
    from services.links import find_post_urls
    text = ("https://maps.app.goo.gl/abc https://www.instagram.com/p/XYZ/?igsh=1 "
            "https://youtu.be/v1 https://blog.example.com/ramen https://tenor.com/view/x "
            "https://discord.com/channels/1/2/3 https://cdn.discordapp.com/a.png")
    assert find_post_urls(text) == ["https://www.instagram.com/p/XYZ/?igsh=1", "https://youtu.be/v1",
                                    "https://blog.example.com/ramen"]


def test_clean_url_and_site_label():
    from services.links import clean_url, site_label
    assert clean_url("https://www.instagram.com/p/XYZ/?igsh=1") == "https://www.instagram.com/p/XYZ/"
    assert clean_url("https://www.youtube.com/watch?v=abc") == "https://www.youtube.com/watch?v=abc"
    assert site_label("https://www.threads.com/@a/post/1") == "Threads 貼文"
    assert site_label("https://youtu.be/abc") == "YouTube"
    assert site_label("https://foo.com") == "連結"
    assert format_preview("帳號", "內文", "IG 貼文") == "[IG 貼文：帳號｜內文]"
    assert format_preview("", "", "IG 貼文") == "[IG 貼文]"


def test_maps_link_with_share_params_is_not_a_post_link():
    # iPhone 分享的 Maps 短網址帶 ?g_st=ic：只能走 Maps（不用 AI），不能再被當成一般連結交給 AI 猜
    from services.links import find_post_urls
    for t in ["https://maps.app.goo.gl/TMJLX5W1osusuV3v7?g_st=ic",
              "https://maps.app.goo.gl/abc?g_st=iw 好吃",
              "https://goo.gl/maps/xyz?foo=1",
              "https://www.google.com/maps/place/x?entry=ttu"]:
        assert find_post_urls(t) == [], t
    assert find_post_urls("https://maps.app.goo.gl/a?g_st=ic https://www.instagram.com/p/abc/") == [
        "https://www.instagram.com/p/abc/"]
