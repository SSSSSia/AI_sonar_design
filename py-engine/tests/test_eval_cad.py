"""A3 前后请求对照，固定输入及报错，无服务、模型或 CAD 执行。"""

import json

import pytest

from agent_eval import cad


def test_same_documents_and_complete_parameter_rows_on_first_call_and_repair(monkeypatch):
    monkeypatch.setenv("SONAR_TOKENIZER_JSON", "must-not-be-opened")
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", "1")
    rows = {row["case"]: row for row in cad.run()["rows"]}
    assert len(rows) == 10
    for suffix, total in (("son", 6), ("tda", 7), ("tow", 7), ("tow-ref", 7), ("tow-ref-8k", 7)):
        gen = rows[f"gen-{suffix}"]
        fix = rows[f"fix-{suffix}"]
        for side in ("before", "after"):
            assert gen[side]["完整参数行"] == total
            assert gen[side]["正文完整"] == 1
        assert fix["before"]["完整参数行"] == fix["before"]["正文完整"] == 0
        assert fix["after"]["完整参数行"] == total
        assert fix["after"]["正文完整"] == 1
        if "ref" in suffix:
            assert gen["before"]["窗口余量"] < 0 <= gen["after"]["窗口余量"]


def test_same_error_and_failed_script_in_both_repairs():
    item, old, new = cad._pair("gen-son", 32768)
    for req in (old[1], new[1]):
        text = req.messages[1]["content"]
        assert cad._ERROR in text and cad._FAILED_SCRIPT in text
    assert item["doc"] not in old[1].messages[1]["content"]
    assert item["doc"] in new[1].messages[1]["content"]


def test_full_template_vs_excerpt_and_invalid_pair():
    old, new = cad.render_pair("gen-tow-ref")
    ref = cad._pinned(cad._TEMPLATE)
    assert ref in old[1]["content"] and ref not in new[1]["content"]
    assert ".spline(" in new[1]["content"] and ".sweep(" in new[1]["content"]
    with pytest.raises(ValueError):
        cad.render_pair("gen-son-ref")


def test_numbers_in_prose_and_wrong_units_do_not_count():
    item = cad.frozen_cases()["gen-tda"]
    table = [dict(row, unit="cm") for row in item["params"][:3]]
    text = item["doc"] + "\n```json\n" + json.dumps(table) + "\n```"
    req = cad._Request([{"role": "user", "content": text}], reserve=200, cost=901)
    assert cad._score(req, item, 1000) == {
        "完整参数行": 0, "正文完整": 1, "输入估算": 901, "窗口余量": -101,
    }
