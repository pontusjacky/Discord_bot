"""聊天人格的 RAG：從素材（直播逐字稿、貼文）找出跟這句話最相關的幾段，給 AI 參考語氣和觀點。不 import discord。

素材放 persona/corpus/*.txt（或 .md），用 scripts/build_persona_index.py 建索引 → persona/rag/index.json。
聊天時把對方的話轉成向量，找最相近的 RAG_TOP_K 段。向量都存在本機，找相近段落不花 token。
不用 numpy：素材幾百段，純 Python 算就夠快，VM 也不用多裝套件。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass
from pathlib import Path

from google import genai
from google.genai import errors, types

log = logging.getLogger(__name__)

EMBED_MODEL = "gemini-embedding-001"  # 建索引和查詢一定要同一個模型；換模型要重建索引
EMBED_DIM = 768                        # 向量長度：768 就夠用，索引檔比預設 3072 小四倍
EMBED_BATCH = 50                       # 一次送幾段（免費方案每段算一次請求，每分鐘上限 100）
EMBED_RETRIES = 5                      # 建索引時遇到每分鐘額度用完，最多重試幾次
EMBED_WAIT_SECONDS = 62                # 每分鐘額度用完時等多久
CHUNK_SIZE, CHUNK_OVERLAP = 250, 50    # 每段 250 字，前後重疊 50 字
RAG_TOP_K = 3                          # 每次聊天帶幾段
RAG_MIN_SCORE = 0.6                    # 相似度太低的不帶（跟話題無關的段落只會干擾）
RAG_CHUNK_MAX = 300                    # 每段送給 AI 最多幾字
CORPUS_SUFFIXES = (".txt", ".md")

_TIMESTAMP = re.compile(r"^\s*\[\d{1,3}:\d{2}(?::\d{2})?\]\s*")   # [05:02]、[1:02:03]
_SPEAKER = re.compile(r"^\s*主\s*[：:]\s*")                        # 逐字稿的「主：」
_NOISE = re.compile(r"^（[^）]*）$")                                # （無語音，僅背景音樂）


def clean_text(text: str) -> str:
    """去掉時間戳記、「主：」、純註記行和空行，留下她說的話。純函式，方便測試。"""
    out = []
    for line in text.splitlines():
        line = _SPEAKER.sub("", _TIMESTAMP.sub("", line)).strip()
        if line and not _NOISE.match(line):
            out.append(line)
    return "\n".join(out)


def split_chunks(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """固定字數切段、前後重疊（一句話被切兩半時，至少有一段是完整的）。純函式，方便測試。"""
    text = text.strip()
    if not text:
        return []
    step = max(1, size - overlap)
    chunks = []
    for i in range(0, len(text), step):
        piece = text[i:i + size].strip()
        if piece:
            chunks.append(piece)
        if i + size >= len(text):
            break
    return chunks


def load_corpus(corpus_dir: Path) -> list[tuple[str, str]]:
    """persona/corpus/ 下所有素材 → [(檔名, 段落)]。"""
    out = []
    for f in sorted(corpus_dir.iterdir()):
        if f.is_file() and f.suffix.lower() in CORPUS_SUFFIXES:
            for piece in split_chunks(clean_text(f.read_text(encoding="utf-8", errors="replace"))):
                out.append((f.name, piece))
    return out


def _normalize(vec: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


def top_k(query: list[float], vectors: list[list[float]], k: int = RAG_TOP_K,
          min_score: float = RAG_MIN_SCORE) -> list[tuple[int, float]]:
    """找最相近的 k 段 → [(索引, 相似度)]，相似度高的在前。向量都已正規化，所以內積就是 cosine。純函式。"""
    q = _normalize(query)
    scores = [(i, sum(a * b for a, b in zip(q, v))) for i, v in enumerate(vectors)]
    scores.sort(key=lambda s: s[1], reverse=True)
    return [(i, s) for i, s in scores[:k] if s >= min_score]


def format_refs(chunks: list[str]) -> str:
    """組成放進聊天內容的參考段落。純函式，方便測試。"""
    if not chunks:
        return ""
    lines = "\n".join(f"{i}. {c[:RAG_CHUNK_MAX]}" for i, c in enumerate(chunks, 1))
    return f"【人格素材：她過去說過的相關內容】（只參考語氣和觀點，不要照抄，也不要說成是你自己的經歷）\n{lines}"


async def embed(client: genai.Client, texts: list[str], task: str, patient: bool = False) -> list[list[float]]:
    """文字 → 正規化過的向量。task：RETRIEVAL_DOCUMENT（建索引）或 RETRIEVAL_QUERY（聊天查詢）。
    patient：建索引用。免費方案每段算一次請求（每分鐘 100 次），超過就等一分鐘再繼續。"""
    out: list[list[float]] = []
    for i in range(0, len(texts), EMBED_BATCH):
        for attempt in range(EMBED_RETRIES + 1):
            try:
                resp = await client.aio.models.embed_content(
                    model=EMBED_MODEL,
                    contents=texts[i:i + EMBED_BATCH],
                    config=types.EmbedContentConfig(task_type=task, output_dimensionality=EMBED_DIM),
                )
                break
            except errors.ClientError as e:
                if not patient or e.code != 429 or attempt == EMBED_RETRIES:
                    raise
                log.warning("embedding 每分鐘額度用完，等 %d 秒再繼續（%d/%d 段）", EMBED_WAIT_SECONDS, i, len(texts))
                print(f"  每分鐘額度用完，等 {EMBED_WAIT_SECONDS} 秒再繼續…（已完成 {i}/{len(texts)} 段）")
                await asyncio.sleep(EMBED_WAIT_SECONDS)
        out += [_normalize(list(e.values)) for e in resp.embeddings]
    return out


@dataclass
class PersonaIndex:
    sources: list[str]
    chunks: list[str]
    vectors: list[list[float]]

    def __len__(self) -> int:
        return len(self.chunks)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"model": EMBED_MODEL, "dim": EMBED_DIM,
                "items": [{"src": s, "text": c, "vec": [round(x, 5) for x in v]}
                          for s, c, v in zip(self.sources, self.chunks, self.vectors)]}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> PersonaIndex | None:
        """讀索引；檔案不存在、格式不對或用了不同的 embedding 模型就回 None（RAG 停用，聊天照常）。"""
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("人格索引讀取失敗，RAG 停用：%s", path)
            return None
        if data.get("model") != EMBED_MODEL or data.get("dim") != EMBED_DIM:
            log.warning("人格索引的 embedding 模型不同，請重跑 scripts/build_persona_index.py；RAG 先停用")
            return None
        items = data.get("items") or []
        return cls([i["src"] for i in items], [i["text"] for i in items], [i["vec"] for i in items])

    async def search(self, client: genai.Client, text: str, k: int = RAG_TOP_K) -> list[str]:
        """這句話 → 最相關的 k 段素材。"""
        if not self.chunks or not text.strip():
            return []
        [q] = await embed(client, [text], "RETRIEVAL_QUERY")
        return [self.chunks[i] for i, _ in top_k(q, self.vectors, k)]
