"""建立聊天人格的 RAG 索引：persona/corpus/*.txt → persona/rag/index.json。

用法（在專案資料夾）：
    .venv\\Scripts\\python scripts\\build_persona_index.py

素材有增減就重跑一次，再重啟機器人。會用 .env 的 LLM_API_KEY 呼叫 Gemini embedding（gemini-embedding-001）。
⚠️ 真假辨識要用的測試回覆不要放進 corpus/，否則 RAG 會直接找到答案。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from google import genai  # noqa: E402

from config import load_config, persona_paths  # noqa: E402
from services.persona_rag import PersonaIndex, embed, load_corpus  # noqa: E402


async def main() -> None:
    c = load_config()
    if not c.llm_api_key:
        sys.exit("缺少 LLM_API_KEY")
    corpus_dir, index_path = persona_paths()
    if not corpus_dir.is_dir():
        sys.exit(f"找不到素材資料夾：{corpus_dir}")
    items = load_corpus(corpus_dir)
    if not items:
        sys.exit(f"{corpus_dir} 裡沒有 .txt / .md 素材")
    files = sorted({s for s, _ in items})
    print(f"素材：{len(files)} 個檔案、切成 {len(items)} 段")
    for f in files:
        print(f"  {f}：{sum(1 for s, _ in items if s == f)} 段")

    client = genai.Client(api_key=c.llm_api_key)
    vectors = await embed(client, [t for _, t in items], "RETRIEVAL_DOCUMENT", patient=True)
    index = PersonaIndex([s for s, _ in items], [t for _, t in items], vectors)
    index.save(index_path)
    print(f"✅ 已建立索引：{index_path.relative_to(ROOT)}（{len(index)} 段）。重啟機器人後生效")


if __name__ == "__main__":
    asyncio.run(main())
