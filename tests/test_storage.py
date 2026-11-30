import pytest

from models import Place
from services.storage import MemoryStorage, filter_by_area, pick_random


def make(pid, name="店", address="臺北市大安區"):
    return Place(name=name, address=address, place_id=pid, url="u", author="a", message_id=1)


@pytest.mark.asyncio
async def test_dedupe_by_place_id():
    s = MemoryStorage()
    assert await s.add(make("p1")) is True
    assert await s.add(make("p1", name="另一個名字")) is False
    assert len(await s.all()) == 1
    assert await s.exists("p1")


def test_filter_by_area_handles_tai_variants():
    places = [make("1", address="台北市信義區"), make("2", address="臺中市西區")]
    assert [p.place_id for p in filter_by_area(places, "台北")] == ["1"]
    assert [p.place_id for p in filter_by_area(places, "臺中")] == ["2"]


def test_pick_random_empty():
    assert pick_random([], "台北") is None


def test_rows_to_places_keeps_numeric_text_as_str():
    from services.storage import COLUMNS, rows_to_places
    rows = [COLUMNS,
            ["Jewel", "819666", "pid1", "u", "a", "1519189110844035172", "t"],
            ["", "", "", "", "", "", ""]]
    places = rows_to_places(rows)
    assert len(places) == 1
    assert places[0].address == "819666"
    assert places[0].message_id == 1519189110844035172  # 19 位數不失真
    assert filter_by_area(places, "台北") == []  # 不再 AttributeError


def test_old_rows_without_source_columns_still_load():
    from services.storage import rows_to_places
    old_header = ["name", "address", "place_id", "url", "author", "message_id", "added_at"]
    places = rows_to_places([old_header, ["店", "台北", "pid", "u", "a", "123", "t"]])
    assert places[0].source_url == "" and places[0].message_id == 123


def test_from_candidate_records_source():
    from models import PlaceCandidate, Place
    p = Place.from_candidate(PlaceCandidate("店", "addr", "pid", "u"), "a", 1,
                             source_url="https://www.instagram.com/p/X/", message_link="https://discord.com/channels/1/2/3")
    assert (p.source_type, p.source_url, p.message_link) == ("instagram", "https://www.instagram.com/p/X/",
                                                             "https://discord.com/channels/1/2/3")


def test_keywords_join_and_search():
    from models import Place, PlaceCandidate, join_keywords
    assert join_keywords(["拉麵店", " 沾麵 ", "", "拉麵店", "豚骨"]) == "拉麵店、沾麵、豚骨"
    p = Place.from_candidate(PlaceCandidate("麵や壹", "新北市板橋區", "pid", "u", category="拉麵店"), "a", 1,
                             extra_keywords=["沾麵", "豚骨魚介"])
    assert p.keywords == "拉麵店、沾麵、豚骨魚介"
    assert filter_by_area([p], "沾麵") == [p]
    assert filter_by_area([p], "板橋") == [p]
    assert filter_by_area([p], "咖啡") == []


def test_filter_multiple_terms_all_must_match():
    a = make("a", name="一蘭拉麵", address="日本大阪府大阪市")
    b = make("b", name="一蘭拉麵", address="日本東京都")
    c = make("c", name="章魚燒", address="日本大阪府大阪市")
    places = [a, b, c]
    assert filter_by_area(places, "大阪 拉麵") == [a]
    assert filter_by_area(places, "大阪　拉麵") == [a]  # 全形空白
    assert filter_by_area(places, "  ") == places


def test_source_type_of_new_sites():
    from models import source_type_of
    assert source_type_of("https://youtu.be/abc") == "youtube"
    assert source_type_of("https://www.youtube.com/watch?v=1") == "youtube"
    assert source_type_of("https://blog.example.com/a") == "web"
    assert source_type_of("https://maps.app.goo.gl/x") == "maps"
    assert source_type_of("") == ""


def test_sheet_columns_human_first_and_header_merge():
    from services.storage import SHEET_COLUMNS, merge_header
    assert SHEET_COLUMNS[:3] == ["name", "category", "address"]
    assert SHEET_COLUMNS[-3:] == ["source_type", "place_id", "message_id"]
    assert merge_header([]) == SHEET_COLUMNS
    assert merge_header([""]) == SHEET_COLUMNS
    # 舊表少了欄位：補在最後，既有欄位不動
    old = ["name", "address", "place_id"]
    merged = merge_header(old)
    assert merged[:3] == old and set(merged) == set(SHEET_COLUMNS)


def test_place_to_row_follows_header():
    from services.storage import place_to_row
    p = make("pid", name="一蘭", address="大阪")
    assert place_to_row(p, ["address", "place_id", "手動加的欄", "name"]) == ["大阪", "pid", "", "一蘭"]


def test_rows_to_places_any_column_order():
    from services.storage import rows_to_places
    rows = [["place_id", "category", "name", "message_id"], ["pid", "美食", "一蘭", "123"]]
    p = rows_to_places(rows)[0]
    assert (p.place_id, p.category, p.name, p.message_id) == ("pid", "美食", "一蘭", 123)
