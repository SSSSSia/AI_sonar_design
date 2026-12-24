"""A2 的部件尺寸须同时满足当前缺项、对象范围和可回切原文。全程用本地伪模型。"""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from agents.a2_scheme.agent import A2Agent


_DEVICE = "拖曳线列阵声呐"
_REQUEST = "水听器的长度和壁厚"
_HEADER = "# 拖曳线列阵声呐 CAD 建模知识库\n#### 水听器（Hydrophone）\n"
_MANUAL = _HEADER + "- 半径：7.5 mm\n- 长度：80 mm\n"


def _doc(text=_MANUAL, doc_id="D", **extra):
    return dict(doc_id=doc_id, location="p1", snippet=text, **extra)


def _scheme(*documents, device=_DEVICE, requests=(_REQUEST,), goals=(), extraction="[]"):
    prompts = []
    answers = iter([extraction, "# 方案"])

    def chat(messages, **kwargs):
        prompts.append(messages[-1]["content"])
        return next(answers)

    ir1 = dict(
        objectives=list(goals), missing_items=list(requests), sub_queries=list(requests),
        device_type=device, retrieved_context=list(documents),
    )
    snapshot = deepcopy(ir1)
    result = A2Agent(SimpleNamespace(chat=chat)).run(ir1)
    assert ir1 == snapshot
    return result, prompts


def _adopted(ir):
    return [p for p in ir["parameters"] if p["value"] is not None]


def test_component_heading_is_preserved_and_only_requested_dimension_is_used():
    ir, prompts = _scheme(_doc())
    p, = _adopted(ir)
    assert (p["name"], float(p["value"]), p["unit"]) == ("水听器长度", 80, "mm")
    assert (p["source_type"], p["source_ref"]) == ("case", "D#p1")
    assert "长度：80 mm" in p["derivation"]
    assert len(prompts) == 2 and ir["design_document"].startswith("# 方案\n")
    assert "| 水听器长度 | 80 mm | D#p1 |" in ir["design_document"]
    assert "首锥长度" not in ir["design_document"]
    assert "不得声称已找到依据" not in prompts[1]
    assert all("长度：80 mm" in prompt for prompt in prompts)
    assert "水听器长度" in prompts[1] and "D#p1" in prompts[1]


def test_inline_towfish_example_keeps_two_distinct_cones():
    text = "以中型浅水侧扫拖鱼为例：首锥长 150mm，尾锥长 100mm，总长约 1450mm。"
    ir, _ = _scheme(_doc(text), device="中型浅水侧扫拖鱼", requests=("首锥长度", "尾锥长度"))
    rows = _adopted(ir)
    assert sorted((p["name"], float(p["value"])) for p in rows) == [("尾锥长度", 100), ("首锥长度", 150)]
    assert all(p["unit"] == "mm" and p["source_type"] == "case" and p["source_ref"] == "D#p1"
               for p in rows)


def test_conflicting_sources_require_review_regardless_of_retrieval_order():
    a, b = _doc(), _doc(_MANUAL.replace("80 mm", "90 mm"), doc_id="B")
    for documents in [(a, b), (b, a)]:
        ir, _ = _scheme(*documents)
        assert not _adopted(ir)
        assert "文献案例参考值" not in ir["design_document"]
        conflict, = [r for r in ir["parameter_reviews"] if r["name"] == "水听器长度"]
        assert conflict["reason"] == "conflict"
        assert {(r["source_ref"], float(r["value"])) for r in conflict["candidates"]} == {
            ("D#p1", 80), ("B#p1", 90)
        }


def test_user_dimension_wins_over_manual():
    goal = dict(dimension="水听器长度", value="91 mm", explicit=True)
    ir, _ = _scheme(_doc(), goals=[goal])
    p, = _adopted(ir)
    assert p["source_ref"] == "IR1.objectives" and float(p["value"]) == 91
    assert not ir.get("parameter_reviews")


@pytest.mark.parametrize("document", [
    _doc(_HEADER + "#### 姿态传感器\n- 长度：80 mm\n"),
    _doc(_HEADER + "- 长度：不超过 80 mm\n"),
    _doc(_HEADER + "- 长度：约 80 mm\n"),
    _doc(_HEADER + "- 长度：80 mm 至 90 mm\n"),
    _doc(_HEADER + "- 长度：80 mm（改装后，不适用于本设计）\n"),
    _doc(_HEADER + "- 长度：80 mm\n", snippet_truncated=True),
    _doc(kind="graph"),
    _doc(_MANUAL.replace(_DEVICE, "侧扫声呐")),
], ids=["next-section", "upper-bound", "approximate", "range", "excluded-retrofit",
        "cut-off", "graph", "other-manual"])
def test_ineligible_source_cannot_supply_design_values(document):
    ir, _ = _scheme(document)
    assert not _adopted(ir)


def test_other_target_device_does_not_inherit_example_dimensions():
    ir, _ = _scheme(_doc(), device="侧扫声呐")
    assert not _adopted(ir)


@pytest.mark.parametrize(("name", "line"), [
    ("长度", "长度：80 mm"),
    ("半径", "最大半径：80 mm"),
])
def test_unqualified_model_field_does_not_bypass_part_or_limit(name, line):
    extraction = json.dumps([dict(name=name, value="80", unit="mm", source_ref="D#p1",
                                  quote=f"{name}：80 mm")], ensure_ascii=False)
    ir, _ = _scheme(_doc(_HEADER + "- " + line + "\n"), extraction=extraction)
    assert not any(p["name"] == name for p in _adopted(ir))
    if name == "半径":
        assert not _adopted(ir)


def test_invalid_extraction_never_silently_injects_a_value_into_the_draft():
    ir, prompts = _scheme(_doc(), extraction='[{"name":"水听器长度","value":90},')
    assert not _adopted(ir)
    assert len(prompts) == 1 and "降级模式" in ir["design_document"]


def test_case_is_not_presented_as_an_approved_value_in_model_table():
    from agents.a2_scheme.agent import _case_references
    body = "```markdown\n# 预案\n## 2. 系统总体参数\n| 某尺寸 | 80 mm | 文献 |\n## 3. 部件\n正文\n```"
    doc = _case_references(body, [dict(name="某尺寸", value=80, unit="mm", source_type="case",
                                     source_ref="文献#章节")])
    assert doc.startswith("# 预案\n") and doc.endswith("## 3. 部件\n正文")
    assert "| 某尺寸 | 待确认 | 文献案例见上表 |" in doc
    assert doc.count("80 mm") == 1


def test_component_match_does_not_cross_library_scope():
    title = _doc("# 拖曳线列阵声呐 CAD 建模知识库", kb_id="A")
    part = _doc("#### 水听器\n- 长度：80 mm", kb_id="B")
    ir, _ = _scheme(title, part)
    assert not _adopted(ir)
