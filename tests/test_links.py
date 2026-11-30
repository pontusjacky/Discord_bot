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
