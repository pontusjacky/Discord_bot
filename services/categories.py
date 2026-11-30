"""地點分類：用 Google 地圖回傳的類型（types）對應到 美食、景點、購物…（咖啡廳、甜點也算美食）。不用 AI、不 import discord。

Google 的類型清單：https://developers.google.com/maps/documentation/places/web-service/place-types
沒有 types 的舊資料，改用 Google 的中文類型名稱（例如「拉麵店」）或關鍵字判斷。
"""
from __future__ import annotations

FOOD = "美食"  # 含餐廳、咖啡廳、甜點、麵包店、酒吧
SIGHT = "景點"
SHOP = "購物"
STAY = "住宿"
OTHER = "其他"

CATEGORIES = [FOOD, SIGHT, SHOP, STAY, OTHER]  # 顯示順序
EMOJI = {FOOD: "🍜", SIGHT: "🏞️", SHOP: "🛍️", STAY: "🏨", OTHER: "📌"}

# Google types → 分類（完全相同的類型）
_CAFE_TYPES = {"cafe", "coffee_shop", "bakery", "dessert_shop", "dessert_restaurant", "ice_cream_shop",
           "confectionery", "candy_store", "chocolate_shop", "chocolate_factory", "donut_shop", "cake_shop",
           "tea_house", "juice_shop", "cafeteria", "cat_cafe", "dog_cafe", "acai_shop", "bagel_shop"}
_EXACT = {
    FOOD: _CAFE_TYPES | {"restaurant", "food", "meal_takeaway", "meal_delivery", "food_court", "deli", "bar", "pub",
           "wine_bar", "bar_and_grill", "diner", "fast_food_restaurant", "izakaya_restaurant"},
    SIGHT: {"tourist_attraction", "park", "museum", "art_gallery", "amusement_park", "zoo", "aquarium",
            "natural_feature", "place_of_worship", "church", "hindu_temple", "mosque", "synagogue",
            "buddhist_temple", "shinto_shrine", "historical_landmark", "historical_place", "cultural_landmark",
            "monument", "observation_deck", "beach", "hiking_area", "national_park", "state_park", "garden",
            "botanical_garden", "plaza", "castle", "campground", "ski_resort", "water_park", "wildlife_park",
            "wildlife_refuge", "scenic_spot", "landmark", "sculpture", "cultural_center", "visitor_center",
            "night_market", "performing_arts_theater", "stadium", "aquarium", "theme_park"},
    SHOP: {"store", "shopping_mall", "department_store", "supermarket", "market", "grocery_store",
           "convenience_store", "book_store", "clothing_store", "gift_shop", "outlet_mall"},
    STAY: {"lodging", "hotel", "hostel", "resort_hotel", "inn", "bed_and_breakfast", "guest_house",
           "japanese_inn", "motel", "extended_stay_hotel", "budget_japanese_inn", "farmstay", "cottage"},
}
_BY_TYPE = {t: cat for cat, types in _EXACT.items() for t in types}
_BY_TYPE.update({"locality": SIGHT, "sublocality": SIGHT, "neighborhood": SIGHT})  # 城市、地區也算想去玩的地方

# 類型代碼裡出現這些字就是吃的（用 _ 切開比對，避免 barber_shop 被 bar 誤判）
_FOOD_TOKENS = {"restaurant", "food", "bakery", "pastry", "dessert", "cafe", "coffee", "tea", "noodle",
                "sandwich", "cake", "bagel", "donut", "juice", "confectionery", "chocolate", "candy", "bar",
                "pub", "izakaya", "ramen", "sushi", "bistro", "brunch", "steak", "deli", "cafeteria", "diner",
                "acai", "snack", "brewery", "winery"}

# 沒有 types 時，用中文類型名稱／關鍵字判斷（越前面越優先；住宿放最前面，因為「飯店」裡有「飯」）
_WORDS = [
    (STAY, ("飯店", "酒店", "旅館", "民宿", "旅店", "青年旅館", "hotel", "hostel")),
    (FOOD, ("咖啡", "甜點", "蛋糕", "烘焙", "麵包", "冰淇淋", "霜淇淋", "下午茶", "茶館", "手搖", "鯛魚燒",
            "糕餅", "甜品", "布丁", "舒芙蕾", "可麗餅", "cafe", "coffee", "dessert", "bakery")),
    (FOOD, ("餐廳", "料理", "拉麵", "麵", "燒肉", "壽司", "丼", "食堂", "小吃", "火鍋", "居酒屋", "酒吧",
            "牛排", "漢堡", "披薩", "早午餐", "便當", "串燒", "烤肉", "炸", "鍋", "飯", "restaurant", "ramen")),
    (SIGHT, ("景點", "觀光", "公園", "博物館", "美術館", "神社", "寺", "廟", "教堂", "城", "展望", "觀景",
             "海灘", "步道", "山", "湖", "瀑布", "庭園", "花園", "動物園", "水族館", "樂園", "古蹟", "老街",
             "夜市", "溫泉", "隧道", "島", "村")),
    (SHOP, ("商店", "百貨", "商場", "市場", "專賣", "書店", "超市", "outlet", "store", "shop")),
]


def categorize(primary_type: str = "", types: list[str] | None = None, hint: str = "") -> str:
    """Google 主要類型與類型清單 → 分類；都對不到時用 hint（中文類型名稱、關鍵字、店名）判斷。"""
    for t in [primary_type, *(types or [])]:
        t = (t or "").strip().lower()
        if not t:
            continue
        if t in _BY_TYPE:
            return _BY_TYPE[t]
        # 先看是不是吃的（sandwich_shop、pastry_shop、noodle_shop、tea_store…），再套「_shop 結尾＝購物」
        if set(t.split("_")) & _FOOD_TOKENS or "ice_cream" in t:
            return FOOD
        if t.endswith(("_store", "_shop", "_market", "_mall")):
            return SHOP
        if t.endswith(("_hotel", "_inn", "_lodging")):
            return STAY
    return categorize_text(hint)


def categorize_text(text: str) -> str:
    """只有文字時的判斷（舊資料、或 Google 沒給 types）。"""
    low = (text or "").lower()
    for cat, words in _WORDS:
        if any(w in low for w in words):
            return cat
    return OTHER


def normalize_category(text: str) -> str | None:
    """使用者輸入（例如「美食」「吃的」「景點」「咖啡」→ 美食）→ 正式分類；對不到回傳 None。"""
    t = (text or "").strip()
    if t in CATEGORIES:
        return t
    aliases = {FOOD: ("吃", "餐", "食", "咖啡", "甜", "下午茶", "cafe"), SIGHT: ("景", "玩", "觀光"),
               SHOP: ("買", "購", "逛"), STAY: ("住", "飯店", "旅館")}
    for cat, words in aliases.items():
        if any(w in t for w in words):
            return cat
    return None
