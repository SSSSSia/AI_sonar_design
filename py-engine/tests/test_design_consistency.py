"""需求、检索出处、设计参数、计算与审阅使用同一份采用值。全部离线。"""

import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from agents.a1_requirement.agent import _evidence_rows
from agents.a2_scheme.agent import A2Agent
from agents.a4_validation.agent import A4Agent
from api import cad_agent
from cad_agent.param_proposals import apply_forward_update, cascade_dependents
from cad_engine.recipe import check_coverage_full


def _scheme(*, ref="A#p2", value=20, objectives=None):
    row = {"name": "阵元间距", "value": value, "unit": "mm", "source": "retrieved",
           "source_ref": ref, "quote": "阵元间距为20 mm"}
    answers = iter([json.dumps([row]), "# 方案"])
    llm = SimpleNamespace(chat=lambda *a, **kw: next(answers))
    return A2Agent(llm).run({"objectives": objectives or [], "retrieved_context": [
        {"doc_id": "A", "location": "p2", "snippet": "阵元间距为20 mm。"}]})


def test_evidence_separates_sources_and_skips_failed_searches():
    hits = [{"doc_id": "D", "location": str(i), "text": str(i)} for i in range(2)]
    result = SimpleNamespace(ok=True, hits=hits, refs=[])
    assert [(r["location"], r["snippet"]) for r in _evidence_rows(result)] == [("0", "0"), ("1", "1")]
    result.ok = False
    assert _evidence_rows(result) == []


@pytest.mark.parametrize("ref,value", [("A#p3", 20), ("A#p2", 2), ("A#p2", 120)])
def test_unverified_case_is_only_a_proposal(ref, value):
    item = _scheme(ref=ref, value=value)["parameters"][0]
    assert item["source_type"] == "estimated" and item["source_ref"] == "A2/llm-proposal"


def test_case_to_calculation_and_review_preserves_units():
    params = _scheme()["parameters"]
    assert params[0]["source_ref"] == "A#p2" and params[0]["source_type"] == "case"
    assert len(params) == 1 and params[0]["usage_state"] == "reference"
    params = _scheme(objectives=[{"dimension":"阵元间距", "value":"20 mm", "explicit":True}])["parameters"]
    assert params[0]["value"] == pytest.approx(37500)
    stats = {"pass": 0, "violation": 0}
    assert A4Agent()._check_formula(params, stats, {"applicable": 0, "checked": 0}) == []
    assert stats["pass"] == 1


def test_user_supersedes_case_and_manual_edit_recomputes_default_velocity():
    ir2 = _scheme(objectives=[{"dimension": "间距", "value": "25 mm", "explicit": True}])
    calculation, spacing = ir2["parameters"]
    assert (spacing["value"], spacing["unit"]) == (25, "mm")
    assert calculation["value"] == pytest.approx(30000)
    revised = apply_forward_update(ir2, spacing["id"], 50, "换阵")
    assert revised["parameters"][1]["source_ref"] == "E1/manual"
    assert "geometry_inspect" not in revised["parameters"][1]["derivation"]
    assert cascade_dependents(revised, [spacing["id"]], "测试")[0]["new_value"] == pytest.approx(15000)
    assert ir2["parameters"][1]["value"] == 25
    with pytest.raises(ValueError, match="输入参数"):
        apply_forward_update(ir2, calculation["id"], 123, None)


def test_recipe_preflight_checks_converted_value():
    schema = {"required": [{"name_match": "长度", "id": "length", "unit": "mm", "min": 5, "max": 200}]}
    params = [{"name": "长度", "id": "p1", "unit": "m", "value": 0.1}]
    assert check_coverage_full(schema, params) == ({"length": 100}, [], {"length": "p1"})
    params[0]["value"] = 0.5
    assert "超出范围" in check_coverage_full(schema, params)[1][0]
    params[0]["unit"] = "Hz"
    assert "量纲冲突" in check_coverage_full(schema, params)[1][0]


def test_revalidation_guards_and_one_dispatch(monkeypatch):
    state = {"pipeline_status": "paused", "current_stage": "gate2"}
    calls = []
    monkeypatch.setattr(cad_agent.ir_store, "get_session", lambda sid: state)
    monkeypatch.setattr(cad_agent.ir_store, "get_latest_snapshot", lambda sid, t: None)
    monkeypatch.setattr(cad_agent.tune_store, "get_active_tune_session", lambda sid: {"id": "t"})
    def enqueue(sid):
        if calls:
            raise cad_agent.cad_revision.Conflict("已派发")
        calls.append(sid)
    monkeypatch.setattr(cad_agent.cad_revision, "revalidate", enqueue)
    with pytest.raises(HTTPException) as error:
        cad_agent.revalidate("s", user="u")
    assert error.value.status_code == 409 and calls == []
    monkeypatch.setattr(cad_agent.tune_store, "get_active_tune_session", lambda sid: None)
    assert cad_agent._after_tune({"design_session_id": "s"}, {})["redispatched"] is True
    with pytest.raises(HTTPException) as error:
        cad_agent.revalidate("s", user="u")
    assert error.value.status_code == 409 and calls == ["s"]
