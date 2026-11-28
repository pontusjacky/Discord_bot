import json

from services.llm import parse_llm_output


def test_parse_llm_output():
    raw = json.dumps({"places": [{"name": "阿宗麵線", "city": "台北"}, {"name": "  ", "city": ""},
                                 {"name": "某咖啡", "city": ""}]})
    out = parse_llm_output(raw)
    assert [(q.name, q.city) for q in out] == [("阿宗麵線", "台北"), ("某咖啡", "")]
    assert out[0].as_text() == "阿宗麵線 台北"


def test_parse_llm_output_empty():
    assert parse_llm_output('{"places": []}') == []
