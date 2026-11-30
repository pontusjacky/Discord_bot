from models import Place
from services.search import clean_expansion, describe, parse_query, query_terms, search


def make(pid, name, address, keywords=""):
    return Place(name=name, address=address, place_id=pid, url="u", author="a", message_id=1, keywords=keywords)


OSAKA_RAMEN = make("a", "一蘭", "日本大阪府大阪市", "拉麵店")
TOKYO_RAMEN = make("b", "Afuri", "Tokyo, Japan", "Ramen restaurant")
OSAKA_EN = make("c", "Takoyaki Wanaka", "Osaka, Japan", "章魚燒")
KYOTO_CAFE = make("d", "% Arabica", "日本京都府京都市", "咖啡廳")
ALL = [OSAKA_RAMEN, TOKYO_RAMEN, OSAKA_EN, KYOTO_CAFE]


def test_parse_and_or_symbols_and_words():
    assert parse_query("大阪 拉麵") == [["大阪", "拉麵"]]
    assert parse_query("大阪 & 拉麵") == [["大阪", "拉麵"]]
    assert parse_query("大阪 AND 拉麵") == [["大阪", "拉麵"]]
    assert parse_query("大阪 且 拉麵") == [["大阪", "拉麵"]]
    assert parse_query("大阪 | 京都") == [["大阪"], ["京都"]]
    assert parse_query("大阪||京都") == [["大阪"], ["京都"]]
    assert parse_query("大阪 or 京都") == [["大阪"], ["京都"]]
    assert parse_query("大阪 或 京都") == [["大阪"], ["京都"]]
    assert parse_query("大阪 拉麵 | 京都 咖啡") == [["大阪", "拉麵"], ["京都", "咖啡"]]
    assert parse_query("大阪　｜　京都") == [["大阪"], ["京都"]]  # 全形
    assert parse_query("  | ") == []


def test_place_names_containing_operator_words_are_not_split():
    assert parse_query("和歌山") == [["和歌山"]]
    assert parse_query("Oregon") == [["Oregon"]]


def test_search_without_ai_uses_raw_text():
    assert search(ALL, "大阪") == [OSAKA_RAMEN]
    assert search(ALL, "大阪 | 京都") == [OSAKA_RAMEN, KYOTO_CAFE]
    assert search(ALL, "") == ALL


def test_search_with_ai_expansion_matches_other_languages():
    exp = {"大阪": [["大阪", "Osaka"]], "拉麵": [["拉麵", "ラーメン", "Ramen"]]}
    assert search(ALL, "大阪", exp) == [OSAKA_RAMEN, OSAKA_EN]
    assert search(ALL, "拉麵", exp) == [OSAKA_RAMEN, TOKYO_RAMEN]
    assert search(ALL, "大阪 拉麵", exp) == [OSAKA_RAMEN]


def test_split_concepts_must_all_match():
    exp = {"大阪拉麵": [["大阪", "Osaka"], ["拉麵", "Ramen"]]}
    assert search(ALL, "大阪拉麵", exp) == [OSAKA_RAMEN]


def test_clean_expansion_drops_unknown_terms_and_junk():
    raw = {"terms": [
        {"term": "大阪", "concepts": [["大阪", "Osaka", "a", "", 3]]},
        {"term": "沒問的詞", "concepts": [["x"]]},
        {"term": "京都", "concepts": []},
    ]}
    assert clean_expansion(raw, ["大阪", "京都"]) == {"大阪": [["大阪", "Osaka"]]}


def test_describe_and_terms():
    groups = parse_query("大阪 拉麵 | 大阪")
    assert query_terms(groups) == ["大阪", "拉麵"]
    assert describe(groups, {"大阪": [["大阪", "Osaka"]]}) == "(大阪/Osaka) 且 (拉麵) 或 (大阪/Osaka)"


def test_kyoto_does_not_match_tokyo_to():
    tokyo = make("e", "小笠原村", "日本東京都小笠原村")
    assert search([tokyo, KYOTO_CAFE], "京都") == [KYOTO_CAFE]
    assert search([tokyo, KYOTO_CAFE], "東京都") == [tokyo]
