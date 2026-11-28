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
