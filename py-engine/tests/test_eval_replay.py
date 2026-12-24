"""固定输出的业务险例对照，禁止把模拟得分解释为真实模型准确率。"""
import json

import pytest

from agent_eval.replay import run


@pytest.fixture(scope="module")
def cases():
    rows = run()["rows"]
    assert len(rows) == 8
    assert all(row["criterion"] and row["after"]["ok"] for row in rows)
    assert "护套无损" not in json.dumps(rows, ensure_ascii=False)
    return {row["case"]: row for row in rows}


def test_scoped_query_and_budget(cases):
    for side in ("before", "after"):
        assert cases["direct"][side]["ok"]
        assert all(c[side]["in_scope"] and c[side]["queries"] <= 6
                   for c in cases.values() if c["stage"] == "A1")
    assert cases["graph"]["before"]["originals"] == 3
    assert cases["graph"]["after"]["originals"] == 4
    assert cases["empty"]["after"]["flagged"] == 4


def test_keep_supported_values_and_block_unsafe_calculation(cases):
    assert cases["verified"]["before"]["ok"]
    for name in ("cross_field", "conflict", "bound"):
        assert cases[name]["before"]["adopted"] > 0
        assert cases[name]["after"]["adopted"] == cases[name]["after"]["formulas"] == 0
        assert cases[name]["after"]["reviews"] == 1


def test_long_document_retains_original(cases):
    row = cases["long"]
    assert row["before"]["max_user_chars"] > 15000 >= row["after"]["max_user_chars"]
    assert row["before"]["adopted"] == row["after"]["adopted"] == 1


def test_tail_quotes_reach_document_without_unlocking_numbers():
    from agent_eval.replay import text_memory
    result = text_memory()
    assert result["chars"] == 6042
    assert result["after"] == dict(brief=True, detail=True, scope=True, number_visible=False,
                                   adopted=False, held=True)
