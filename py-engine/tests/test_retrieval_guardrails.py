"""Offline regressions for the A1 / A2 handoff, with no service or model calls."""

from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from agents.a2_scheme.evidence import candidate
from knowledge.service import GraphRAGService, RetrievalResult
from services import design_memory
from solver import formulas
from solver.parameter_policy import state
from storage import ir_store, kb_store


def planner(goals):
    return SimpleNamespace(chat=Mock(return_value=json.dumps({
        "objectives": goals, "sub_queries": ["安装", "水密", "材料", "连接"], "missing_items": [],
    })))


@pytest.mark.parametrize(("source", "value"), [
    ("禁止使用阵元间距 25 mm", "25 mm"),
    ("不要采用阵元间距 25 mm", "25 mm"),
    ("阵元间距 25 mm 不适用", "25 mm"),
    ("阵元间距 25 mm 至 30 mm", "25 mm"),
    ("阵元间距 25 mm", 25),
    ("阵元间距 25 mm", "25 m"),
    ("阵元间距 25 mm", "25 Hz"),
    ("阵元间距 25 mm", "28 mm"),
    ("阵元间距 25 mm", "禁止使用25 mm"),
    ("壳体厚度 25 mm", "25 mm"),
])
def test_model_explicit_flag_does_not_override_source_or_unit(source, value):
    objective = dict(dimension="阵元间距", value=value, explicit=True)
    ir1 = A1Agent(planner([objective])).run({"raw_text": source})
    assert ir1["objectives"][0]["explicit"] is False
    assert any("阵元间距待核对" in m for m in ir1["missing_items"])
    ir2 = A2Agent().run(ir1)
    assert all(state(p) == "inferred" and p["source_ref"] == "IR1.inferred" for p in ir2["parameters"])
    assert len(ir2["parameters"]) == 1


def test_explicit_units_arrive_as_formula_inputs_only_with_a_matching_source():
    objective = dict(dimension="阵元间距", value=25, unit="mm", explicit=True)
    ir1 = A1Agent(planner([objective])).run({"raw_text": "阵元间距为25mm。"})
    assert ir1["objectives"][0]["explicit"]
    ir2 = A2Agent().run(ir1)
    assert [p["value"] for p in ir2["parameters"] if p["source_type"] == "formula"] == [30000]
    for val in (25, "禁止使用25 mm"):
        synthetic = {"dimension": "阵元间距", "value": val, "explicit": True}
        assert not formulas.evaluate_available({"间距": synthetic})
        assert not formulas.evaluate_available({"间距": {"value": val}})
        result = A2Agent().run({"objectives": [synthetic]})
        assert [state(p) for p in result["parameters"]] == ["inferred"]


def test_negation_outside_quote_is_checked_on_the_original_text():
    item = dict(name="阵元间距", value=25, unit="mm", source="retrieved", source_ref="D#p",
                quote="阵元间距为25 mm")
    evidence = dict(doc_id="D", location="p", snippet="禁止采用阵元间距为25 mm。")
    assert candidate(item, [evidence])["unverified"]


@pytest.mark.parametrize(("question", "value"), [
    ("阵元间距", "25 mm"), ("工作频率", "300 kHz"), ("中心频率", "10 kHz"),
    ("工作深度", "100 m"), ("设计深度", "120 米"), ("声速", "1500 m/s"),
])
def test_unrelated_text_triggers_one_retry_and_numeric_evidence_is_checked(question, value):
    def fake(queries):
        text = (f"{question}为{value}。" if "具体取值" in queries[0]
                else f"禁止采用{question}为{value}。组件拆装前断电。")
        return [RetrievalResult("", "vector", hits=[dict(doc_id="a", location="p", text=text)])]

    _, steps = A1Agent(kb_batch=fake)._retrieve([question], None)
    assert steps[0]["decision"] == "candidate" and len(steps[0]["attempts"]) == 2
    _, steps = A1Agent(kb_batch=lambda _: fake([question]))._retrieve([question], None)
    assert steps[0]["decision"] == "review" and steps[0]["stop_reason"] == "no_new_evidence"


def test_auto_route_has_one_probe_per_query_and_does_not_rank_by_distance_alone(monkeypatch):
    svc = GraphRAGService.__new__(GraphRAGService)
    ids = [f"b{i}" for i in range(12)]
    monkeypatch.setattr(kb_store, "list_bases", lambda: [{"name": k, "id": k} for k in ids])
    refs = [{"kb_id": k, "doc_id": k, "location": "p"} for k in ids]
    hits = [{**r, "text": "拖鱼阵列" if r["kb_id"] == "b11" else "无关资料", "score": 0.001}
            for r in refs]
    svc.query = Mock(return_value=RetrievalResult("", "vector", refs=refs, hits=hits))
    selection = svc.route_bases([f"拖鱼结构{i}" for i in range(9)])
    assert svc.query.call_count == 5
    assert all(c.kwargs["kb_ids"] == ids for c in svc.query.call_args_list)
    assert [r["kb_id"] for r in selection["bases"] if r["selected"]] == ["b11"]
    svc.query.return_value = RetrievalResult("", "bm25", refs=refs)
    selection = svc.route_bases(["拖鱼结构"])
    assert sum(int(r["selected"]) for r in selection["bases"]) == 3


def test_speed_memory_never_prepopulates_even_at_the_same_depth():
    ref = dict(key="speed", name="声速", value="1500", unit="m/s",
               conditions={"device_type": "拖鱼", "depth_m": "100"})
    current = dict(device_type="拖鱼", parameters=[
        dict(name="工作深度", value=100, unit="m", source_ref="IR1.objectives", source_type="estimated")])
    result = design_memory._review(ref, current)
    assert result["scope_check"]["state"] == "matched"
    assert result["status"] == "pending"
    result = design_memory._review(ref, {"device_type": "拖鱼", "parameters": []})
    assert result["scope_check"]["state"] == "unknown" and result["status"] == "pending"


def test_return_to_a1_keeps_user_inputs_and_replaces_superseded_material(monkeypatch):
    ir0 = {"raw_text": "设计拖鱼，工作深度100 m。"}
    revised = dict(dimension="工作深度", value="200 m", explicit=True)
    draft = dict(objectives=[revised], device_type="拖鱼", missing_items=[],
                 retrieved_context=[{"snippet": "工作深度100 m。"}], sub_queries=["100 m"])
    conn, cur = Mock(), Mock()
    conn.cursor.return_value = nullcontext(cur)
    cur.fetchone.return_value = (2, draft)
    monkeypatch.setattr(ir_store, "_connect", lambda: nullcontext(conn))
    working = ir_store.effective_ir0_for_retrieval("s", ir0)
    assert "100 m" not in str(working) and "200 m" in working["raw_text"]
    assert ir0["raw_text"].endswith("100 m。")
    kb = Mock(return_value=[RetrievalResult("", "bm25", hits=[
        dict(doc_id="new", location="2", text="工作深度200 m。")])])
    model = planner([dict(revised, value="100 m")])
    result = A1Agent(model, kb_batch=kb).run(working, kb_ids=["selected"], revision="请重新查证")
    assert result["objectives"] == [revised]
    assert "100 m" not in str(result) and "100 m" not in str(model.chat.call_args)
    assert any("200 m" in c.args[0][0] for c in kb.call_args_list)
    assert all(c.args[1] == ["selected"] for c in kb.call_args_list)
    assert all(doc["doc_id"] == "new" for doc in result["retrieved_context"])


def test_explicit_global_length_unit_including_shared_object_name():
    from solver.requirements import checked_objectives
    raw = "按样例尺寸建模，全部以 mm 为单位。主体半径 100，翼弦长 400。拖曳环外半径 40、内半径 25、宽度 15、嵌入段长 20。"
    rows = [dict(dimension=k, value=v, explicit=True) for k,v in (
        ("主体半径", 100), ("翼弦长", "400 mm"), ("拖曳环外半径", 40),
        ("拖曳环内半径", "25 mm"), ("拖曳环宽度", 15), ("拖曳环嵌入段长", 20))]
    goals, pending = checked_objectives(rows, raw)
    assert not pending and [g["value"] for g in goals] == ["100 mm", "400 mm", "40 mm", "25 mm", "15 mm", "20 mm"]


@pytest.mark.parametrize("source", [
    "主体半径 100。", "全部以米为单位。主体半径 100。", "尺寸均以 mm 为单位。主体半径 100 cm。",
    "统一以 mm 为单位。主体半径 100 至 120。", "全部以 mm 为单位。不要采用主体半径 100。",
    "主体半径 100，全部以 mm 为单位。", "全部以 mm 为单位。主体半径 100。全部以 cm 为单位。",
    "全部以 mm 为单位。拖曳环外半径 40、半径 100。"])
def test_shared_units_do_not_erase_conflicts_or_infer_a_different_object(source):
    from solver.requirements import checked_objectives
    row = dict(dimension="主体半径", value="100 mm", explicit=True)
    assert not checked_objectives([row], source)[0][0]["explicit"]
