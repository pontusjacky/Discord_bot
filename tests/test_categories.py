from models import Place, PlaceCandidate
from services.categories import CATEGORIES, categorize, categorize_text, normalize_category


def test_categories_merged_food():
    assert CATEGORIES == ["美食", "景點", "購物", "住宿", "其他"]


def test_categorize_by_google_types():
    assert categorize("ramen_restaurant") == "美食"
    assert categorize("cafe") == "美食"            # 咖啡甜點併入美食
    assert categorize("", ["bakery", "store"]) == "美食"
    assert categorize("", ["tourist_attraction", "point_of_interest"]) == "景點"
    assert categorize("shinto_shrine") == "景點"
    assert categorize("", ["clothing_store"]) == "購物"
    assert categorize("hotel") == "住宿"
    assert categorize("", ["point_of_interest", "establishment"]) == "其他"


def test_categorize_falls_back_to_text():
    assert categorize("", [], "拉麵店 一蘭") == "美食"
    assert categorize_text("鯛魚燒 甜點") == "美食"
    assert categorize_text("飯店") == "住宿"   # 「飯店」不能被「飯」當成美食
    assert categorize_text("觀景台") == "景點"
    assert categorize_text("百貨公司") == "購物"
    assert categorize_text("") == "其他"


def test_normalize_category():
    assert normalize_category("美食") == "美食"
    assert normalize_category("咖啡") == "美食"
    assert normalize_category("好玩的") == "景點"
    assert normalize_category("xyz") is None


def test_place_from_candidate_sets_category():
    c = PlaceCandidate("清水寺", "京都", "pid", "u", "佛寺", primary_type="buddhist_temple", types=["buddhist_temple"])
    assert Place.from_candidate(c, "a", 1).category == "景點"


def test_group_and_format():
    from cogs.query import format_groups, group_by_category
    mk = lambda pid, name, kw, cat="": Place(name, "地址", pid, "u", "a", 1, keywords=kw, category=cat)
    places = [mk(str(i), f"拉麵{i}", "拉麵店", "美食") for i in range(30)] + \
             [mk("s", "清水寺", "佛寺", "景點"), mk("old", "某咖啡", "咖啡廳")]  # 舊資料沒有 category
    groups = group_by_category(places)
    assert list(groups) == ["美食", "景點"] and len(groups["美食"]) == 31
    text = format_groups(groups, 25)
    assert "**🍜 美食（31）**" in text and "**🏞️ 景點（1）**" in text and "清水寺" in text
    assert "…還有" in text


def test_food_shops_are_food_not_shopping():
    # 真實資料：Google 給的第一個類型是 xxx_shop / xxx_store，但其實是吃的
    assert categorize("", ["sandwich_shop", "restaurant", "food"]) == "美食"
    assert categorize("", ["pastry_shop", "dessert_shop", "gift_shop", "bakery"]) == "美食"
    assert categorize("", ["noodle_shop", "taiwanese_restaurant"]) == "美食"
    assert categorize("", ["tea_store", "food_store", "food", "store"]) == "美食"
    assert categorize("", ["gift_shop", "point_of_interest", "store"]) == "購物"
    assert categorize("", ["barber_shop"]) == "購物"       # bar 不能誤判
    assert categorize("", ["locality", "political"]) == "景點"
