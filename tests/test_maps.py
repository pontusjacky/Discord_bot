import pytest

from services.maps import MapsService, find_maps_urls, parse_maps_url


def test_find_maps_urls():
    text = "這間不錯 https://maps.app.goo.gl/AbC123xyz 還有 https://www.google.com/maps/place/Foo/@25.03,121.56,17z 。"
    assert find_maps_urls(text) == [
        "https://maps.app.goo.gl/AbC123xyz",
        "https://www.google.com/maps/place/Foo/@25.03,121.56,17z",
    ]


def test_find_maps_urls_ignores_other_links():
    assert find_maps_urls("https://www.instagram.com/p/xyz/") == []


def test_parse_place_url_with_coords():
    url = ("https://www.google.com/maps/place/%E9%BC%8E%E6%B3%B0%E8%B1%90/"
           "@25.0330,121.5300,17z/data=!3m1!4b1!4m6!3m5!1s0x0:0x0!8m2!3d25.0335!4d121.5302")
    info = parse_maps_url(url)
    assert info.query == "鼎泰豐"
    assert (info.lat, info.lng) == (25.0335, 121.5302)  # 優先用 !3d!4d
    assert info.place_id is None


def test_parse_query_place_id():
    info = parse_maps_url("https://www.google.com/maps/search/?api=1&query=Cafe&query_place_id=ChIJabc")
    assert info.place_id == "ChIJabc"
    assert info.query == "Cafe"


def test_parse_q_place_id():
    assert parse_maps_url("https://maps.google.com/?q=place_id:ChIJxyz").place_id == "ChIJxyz"


def test_parse_q_latlng_only():
    info = parse_maps_url("https://maps.google.com/?q=25.1,121.2")
    assert info.query is None and (info.lat, info.lng) == (25.1, 121.2)


class FakeMaps(MapsService):
    def __init__(self, expanded: str, search_results, details=None):
        super().__init__("test-key")
        self.expanded, self.search_results, self.details = expanded, search_results, details
        self.calls = []

    async def expand_url(self, url):
        return self.expanded

    async def get_details(self, place_id):
        self.calls.append(("details", place_id))
        return self.details

    async def text_search(self, query, lat=None, lng=None, max_results=5):
        self.calls.append(("search", query, lat, lng))
        return self.search_results


@pytest.mark.asyncio
async def test_resolve_with_coords_takes_first():
    from models import PlaceCandidate
    a = PlaceCandidate("A", "addr A", "id-a", "u")
    b = PlaceCandidate("B", "addr B", "id-b", "u")
    m = FakeMaps("https://www.google.com/maps/place/A/@1.0,2.0,17z", [a, b])
    assert await m.resolve_maps_url("https://maps.app.goo.gl/x") == [a]


@pytest.mark.asyncio
async def test_resolve_prefers_place_id():
    from models import PlaceCandidate
    d = PlaceCandidate("D", "addr", "ChIJ1", "u")
    m = FakeMaps("https://www.google.com/maps/search/?api=1&query=D&query_place_id=ChIJ1", [], details=d)
    assert await m.resolve_maps_url("x") == [d]
    assert m.calls == [("details", "ChIJ1")]
