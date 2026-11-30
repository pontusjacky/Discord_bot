from services.persona_rag import PersonaIndex, clean_text, format_refs, split_chunks, top_k


def test_clean_text_strips_timestamps_speaker_and_notes():
    raw = "[00:00] （無語音，僅背景音樂）\n\n[04:26]\n主：早安各位\n[1:02:03] 主：好啦拜拜"
    assert clean_text(raw) == "早安各位\n好啦拜拜"


def test_split_chunks_overlap_and_covers_end():
    text = "".join(str(i % 10) for i in range(600))
    chunks = split_chunks(text, size=250, overlap=50)
    assert [len(c) for c in chunks] == [250, 250, 200]
    assert chunks[0][-50:] == chunks[1][:50]          # 前後重疊
    assert chunks[-1].endswith(text[-10:])            # 最後一段有包含結尾
    assert split_chunks("   ") == []


def test_top_k_orders_by_similarity_and_drops_unrelated():
    vectors = [[1, 0], [0.8, 0.6], [0, 1]]
    assert top_k([1, 0], vectors, k=3, min_score=0.5) == [(0, 1.0), (1, 0.8)]


def test_format_refs():
    assert format_refs([]) == ""
    s = format_refs(["喜歡排位", "字" * 500])
    assert s.startswith("【人格素材") and "1. 喜歡排位" in s and "字" * 301 not in s


def test_index_roundtrip(tmp_path):
    p = tmp_path / "rag" / "index.json"
    PersonaIndex(["a.txt"], ["早安"], [[0.6, 0.8]]).save(p)
    idx = PersonaIndex.load(p)
    assert idx and idx.chunks == ["早安"] and len(idx) == 1
    assert PersonaIndex.load(tmp_path / "missing.json") is None
