"""Regression for the difference between textual evidence and permission to use a value."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agents.a2_scheme.agent import A2Agent
from agents.a3_cad.agent import A3Agent
from agents.a5_knowledge.agent import A5Agent
from cad_engine.recipe import check_coverage_full
from solver import formulas
from solver.parameter_policy import cad_input, execution_rows, state, states, with_usage


def item(name="阵元间距", value=20, unit="mm", kind="case", ref="paper#2", pid="P-001"):
    return dict(
        id=pid,
        name=name,
        value=value,
        unit=unit,
        source_type=kind,
        source_ref=ref,
        trace_id="trace",
        confidence="high",
        derivation="source",
    )


@pytest.mark.parametrize(
    "kind,ref,flag",
    [
        ("case", "paper#2", "reference"),
        ("estimated", "IR1.inferred", "inferred"),
        ("estimated", "A2/llm-proposal", "estimate"),
        ("estimated", "other", "estimate"),
    ],
)
def test_pending_does_not_feed_solver_or_use_default(kind, ref, flag):
    p = dict(item(kind=kind, ref=ref), usage_state="confirmed")
    assert state(p) == flag
    assert not formulas.evaluate_available({"间距": p})
    c = item("声速", 1480, "m/s", kind, ref)
    assert not formulas.evaluate_available({"间距": "20 mm", "声速": c})
    assert not execution_rows([c])
    assert not A5Agent().run(None, {"parameters": [c]})["candidates"]


def test_legacy_snapshots_exclude_derived_output_but_allow_manual_recomputation():
    confirmed = item(kind="estimated", ref="IR1.objectives")
    (f,) = formulas.evaluate_available({"间距": confirmed})
    f["id"] = "P-002"
    assert f["value"] == 37500
    assert states([item(), f]) == ["reference", "blocked"]
    assert execution_rows([item(), f]) == []
    assert execution_rows([confirmed, f]) == [confirmed, f]
    assert state(dict(confirmed, source_ref="E1/manual")) == "confirmed"


def test_projection_cleans_text_and_recipe_but_keeps_original_for_display():
    pending = item("首锥长度", 197)
    ready = item("主体半径", 100, kind="estimated", ref="IR1.objectives", pid="P-002")
    old = dict(
        parameters=[pending, ready],
        design_document="按文献取 197 mm\n左右舷阵面平行安装。",
        device_type="拖鱼",
        task_memory={"notes": ["197"]},
        parameter_reviews=[{"reason": "unverified", "quote": "197"}],
    )
    snapshot = deepcopy(old)
    new = cad_input(old)
    assert not (set(new) & {"task_memory", "context_usage", "memory_review"})
    assert "左右舷阵面平行安装" in new["design_document"]
    assert "197" not in str(new) and new["parameters"] == [ready] and old == snapshot
    schema = {"required": [{"id": "nose", "name_match": "首锥长度", "unit": "mm"}]}
    assert check_coverage_full(schema, old["parameters"])[1]
    assert check_coverage_full(
        schema, [dict(pending, source_type="estimated", source_ref="IR1.objectives")]
    )[0] == {"nose": 197}
    with pytest.raises(ValueError, match="暂无可用于建模"):
        A3Agent(llm=None).run("test", dict(old, parameters=[pending]))
    with pytest.raises(ValueError, match="冲突"):
        cad_input(dict(old, parameter_reviews=[{"reason": "conflict"}]))


def test_confirmation_rebuilds_a2_trace_and_does_not_mutate_ir1():
    ir1 = dict(
        objectives=[dict(dimension="阵元间距", value="25 mm", explicit=True)],
        retrieved_context=[],
        parameter_confirmations=[
            dict(
                dimension="阵元间距",
                version=2,
                param_id="P-003",
                source_ref="paper#2",
                value="20",
                unit="mm",
            )
        ],
    )
    snapshot = deepcopy(ir1)
    ir2 = A2Agent().run(ir1)
    assert ir1 == snapshot
    by_name = {p["name"]: p for p in ir2["parameters"]}
    p = by_name["阵元间距"]
    assert p["usage_state"] == "confirmed" and p["value"] == 25
    assert all(s in p["derivation"] for s in ("v2", "P-003", "paper#2", "20 mm"))
    assert [p["value"] for p in ir2["parameters"] if p["usage_state"] == "formula"] == [
        30000
    ]


def test_a5_only_sees_authorized_inputs_and_rejects_unapproved_relation():
    prompts = []

    def chat(messages, **kw):
        prompts.append(str(messages))
        return '{"candidates":[{"type":"relation","payload":{"from":{"name":"阵元间距"},"to":{"name":"声速"},"relation":"REF"}}]}'

    ir2 = with_usage(
        {
            "parameters": [
                item(),
                item("声速", 1480, "m/s", "estimated", "IR1.objectives", "P-002"),
            ]
        }
    )
    result = A5Agent(llm=SimpleNamespace(chat=chat)).run(None, ir2)
    assert "阵元间距 = 20" not in prompts[0]
    assert "阵元间距" not in str(result)
    assert "声速" in str(result)


def test_gate2_api_cannot_promote_candidate(monkeypatch):
    from api import cad_agent
    from fastapi import HTTPException

    monkeypatch.setattr(
        cad_agent,
        "_session_or_404",
        lambda s: dict(pipeline_status="paused", current_stage="gate2"),
    )
    monkeypatch.setattr(
        cad_agent.ir_store, "get_latest_snapshot", lambda *a: {"parameters": [item()]}
    )
    with pytest.raises(HTTPException) as blocked:
        cad_agent.update_parameter(
            "session", "P-001", cad_agent.ParamUpdateBody(value=12, expected_ir2_version=1,
                                                           expected_ir3_version=1), user="admin"
        )
    assert blocked.value.status_code == 409


def test_revised_cad_never_reintroduces_old_values_or_treats_placeholder_as_input():
    p = dict(
        item(kind="estimated", ref="IR1.objectives", value=25),
        derivation="设计人员确认当前取值。原方案参考值 20 mm。",
    )
    ir2 = dict(parameters=[p], design_document="原始值 20 mm\n左右对称安装")
    projected = cad_input(ir2)
    assert "20 mm" not in str(projected) and "20 mm" in str(ir2)
    assert (
        "左右对称安装" in projected["design_document"]
        and projected["parameters"][0]["value"] == 25
    )
    assert not execution_rows([dict(p, value="未明确")])


@pytest.mark.parametrize("branch", ["current", "mixed", "confirmed"])
def test_cad_excludes_memory_reviews_in_every_projection(branch):
    ref = "E1/manual" if branch == "confirmed" else "IR1.objectives"
    rows = [item("主体半径", 100, kind="estimated", ref=ref)]
    if branch == "mixed":
        rows.append(item("壁厚", 8, pid="P-002"))
    old = dict(
        parameters=rows,
        design_document="耐压舱采用圆柱形结构。",
        memory_review=[dict(key="hull_radius", value="197", unit="mm")],
    )
    snapshot = deepcopy(old)
    new = cad_input(old)
    assert old == snapshot
    assert "memory_review" not in new and "197" not in str(new)
    assert new["parameters"][0]["value"] == 100


def test_cad_retains_layout_before_a_pending_dimension_statement():
    layout = "耐压舱采用圆柱形结构，内部安装电子设备，需满足静水压力要求"
    old = dict(
        parameters=[item("主体半径", 100, kind="estimated", ref="IR1.objectives"),
                    item("壁厚", 8, pid="P-002")],
        design_document=layout + "，壁厚暂定为 8 mm。",
    )
    snapshot = deepcopy(old)
    new = cad_input(old)
    assert old == snapshot
    assert layout + "。" in new["design_document"]
    assert "8 mm" not in str(new) and "壁厚" not in new["design_document"]


@pytest.mark.parametrize("unsafe", [
    "若耐压舱采用圆柱形结构，壁厚暂定为 8 mm。",
    "耐压舱不得采用圆柱形结构，壁厚暂定为 8 mm。",
    "文献中耐压舱采用圆柱形结构，壁厚暂定为 8 mm。",
    "耐压舱采用圆柱形结构，除非壁厚小于 8 mm。",
    "耐压舱采用圆柱形结构，壁厚暂定为 8 mm 时除外。",
    "耐压舱采用圆柱形结构，壁厚暂定为 8 mm，以上仅为示例。",
    "耐压舱采用圆柱形结构（待确认，壁厚暂定为 8 mm。",
    "耐压舱采用圆柱形结构，直径为 197 mm，壁厚暂定为 8 mm。",
    "壁厚暂定为 8 mm，耐压舱采用圆柱形结构。",
    "## 检索摘录\r\n耐压舱采用圆柱形结构，壁厚暂定为 8 mm。",
])
def test_cad_will_not_promote_conditional_or_quoted_layout(unsafe):
    old = dict(
        parameters=[item("主体半径", 100, kind="estimated", ref="IR1.objectives"),
                    item("壁厚", 8, pid="P-002")],
        design_document="左右舷阵面平行安装。\n\n" + unsafe,
    )
    doc = cad_input(old)["design_document"]
    assert "左右舷阵面平行安装" in doc
    assert "圆柱形" not in doc and "8 mm" not in doc and "197 mm" not in doc


@pytest.mark.parametrize("length_ref", ["E1/manual", "IR1.objectives"])
def test_cad_only_recovers_confirmed_numeric_layout(length_ref):
    layout = "阵列采用 2 排交错布置。"
    length = item("长度", 600, "mm", "estimated", length_ref)
    count = item("阵列排数", 2, "排", "estimated", "IR1.objectives", "P-002")
    for row, keep in [(count, True), (dict(count, value=3), False),
                      (dict(count, name="水听器排数"), False),
                      (dict(count, name="列数"), False), (dict(count, source_type="case"), False)]:
        doc = cad_input(dict(parameters=[length, row], design_document=layout + "\n文献采用 2 排，旧长度 120 mm。"))
        assert (layout in doc["design_document"]) == keep
        assert "120 mm" not in doc["design_document"]


def test_cad_checks_both_axes_of_numeric_layout():
    layout = "矩形基座板上按 4 行×6 列网格布置圆柱阵元，间距均匀。"
    rows = [item(axis, value, "-", "estimated", "IR1.objectives", pid)
            for axis, value, pid in (("行数", 4, "R"), ("列数", 6, "C"))]
    for r, c, keep in [(4, 6, True), (6, 4, False), (4, 5, False)]:
        data = [dict(p, value=n) for p, n in zip(rows, (r, c))]
        assert (layout in cad_input(dict(parameters=data, design_document=layout))["design_document"]) == keep
