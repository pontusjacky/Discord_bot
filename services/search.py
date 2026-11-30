"""/list、/random 的搜尋：解析 且／或，並用 AI 給的同義詞（多語寫法）比對。不 import discord。

語法（AND 優先於 OR，不支援括號）：
- 空白、&、&&、AND、且、和  → 且（都要符合）
- |、||、OR、或            → 或（符合一組就好）
例如「大阪 拉麵 | 京都 甜點」＝（大阪 且 拉麵）或（京都 且 甜點）。

AI 只負責把每個搜尋詞展開成「概念 → 各種寫法」（固定 JSON 格式，見 services/llm.py 的 EXPAND_SCHEMA），
且／或 的邏輯由這裡的程式處理，結果才穩定、可預測。
"""
from __future__ import annotations

import re
import unicodedata

from models import Place
from services.categories import categorize_text

AND_WORDS = {"&", "&&", "and", "且", "和"}
OR_WORDS = {"|", "||", "or", "或"}

# 一個搜尋詞的展開結果：概念清單，每個概念是幾種寫法。例如「大阪拉麵」→ [["大阪","osaka"], ["拉麵","ラーメン","ramen"]]
Expansion = dict[str, list[list[str]]]

_OP_RE = re.compile(r"(\|\||&&|\||&)")


def normalize(text: str) -> str:
    """全形轉半形、不分大小寫、台／臺 視為相同。
    「東京都」改成「東京」，避免搜「京都」時誤中東京的地址（東京都 裡剛好有 京都 兩個字）。"""
    return unicodedata.normalize("NFKC", text or "").replace("台", "臺").replace("東京都", "東京").lower()


def parse_query(query: str) -> list[list[str]]:
    """「大阪 拉麵 | 京都」→ [["大阪","拉麵"], ["京都"]]（外層是「或」，內層是「且」）。"""
    text = _OP_RE.sub(r" \1 ", unicodedata.normalize("NFKC", query or ""))  # 「大阪|京都」也能拆
    groups: list[list[str]] = [[]]
    for token in text.split():
        low = token.lower()
        if low in OR_WORDS:
            groups.append([])
        elif low in AND_WORDS:
            continue  # 空白本來就是「且」
        elif token not in groups[-1]:
            groups[-1].append(token)
    return [g for g in groups if g]


def query_terms(groups: list[list[str]]) -> list[str]:
    """所有不重複的搜尋詞（保留順序），拿去給 AI 展開。"""
    seen: list[str] = []
    for g in groups:
        for t in g:
            if t not in seen:
                seen.append(t)
    return seen


def _usable(variant: str) -> bool:
    """太短的英數字（例如 "a"）幾乎什麼都會中，丟掉。"""
    v = normalize(variant).strip()
    return bool(v) and not (v.isascii() and len(v) < 2)


def clean_expansion(raw: dict, terms: list[str], max_concepts: int = 4, max_variants: int = 8) -> Expansion:
    """整理 AI 回傳的 JSON：只留我們問的詞、去掉空的與太短的寫法。純函式，方便測試。"""
    out: Expansion = {}
    for item in raw.get("terms") or []:
        term = item.get("term") if isinstance(item, dict) else None
        if term not in terms:
            continue
        concepts = []
        for concept in (item.get("concepts") or [])[:max_concepts]:
            variants = [v.strip() for v in concept if isinstance(v, str) and _usable(v)] if isinstance(concept, list) else []
            if variants:
                concepts.append(variants[:max_variants])
        if concepts:
            out[term] = concepts
    return out


def _haystack(p: Place) -> str:
    return normalize(f"{p.address} {p.name} {p.keywords} {place_category(p)}")


def place_category(p: Place) -> str:
    """地點的分類；還沒補分類的舊資料，用關鍵字與店名當場判斷。"""
    return p.category or categorize_text(f"{p.keywords} {p.name}")


def _term_matches(hay: str, term: str, expansion: Expansion) -> bool:
    """原字直接出現就算中；否則每個概念都要有任一種寫法出現。"""
    if normalize(term) in hay:
        return True
    concepts = expansion.get(term)
    return bool(concepts) and all(any(normalize(v) in hay for v in c) for c in concepts)


def search(places: list[Place], query: str, expansion: Expansion | None = None) -> list[Place]:
    groups = parse_query(query)
    if not groups:
        return list(places)
    expansion = expansion or {}
    return [p for p in places
            if any(all(_term_matches(h, t, expansion) for t in g) for h in [_haystack(p)] for g in groups)]


def describe(groups: list[list[str]], expansion: Expansion | None = None, max_shown: int = 4) -> str:
    """把 AI 怎麼理解搜尋字顯示給使用者看，例如「(大阪/Osaka) 且 (拉麵/ラーメン) 或 (京都/Kyoto)」。"""
    expansion = expansion or {}

    def term_text(t: str) -> str:
        concepts = expansion.get(t) or [[t]]
        return " 且 ".join("(" + "/".join(c[:max_shown]) + ")" for c in concepts)

    return " 或 ".join(" 且 ".join(term_text(t) for t in g) for g in groups)
