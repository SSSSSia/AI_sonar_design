"""A1 检索 → A2 证据裁决 → 人工修订 IR1 → A1 重检 → A2 重算。模拟外部 I/O，不启动服务。"""

import json
import re
from types import SimpleNamespace
from unittest.mock import Mock

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from api import cad
from knowledge.service import RetrievalResult
from solver import formulas
from worker import tasks


def test_recover_two_documents_and_resolve_spacing_at_gate1(monkeypatch):
    queries = ["阵元间距", "阵列安装间距", "阵列形态", "安装材料"]
    plan = {"objectives": [{"dimension": "阵列类型", "value": "线列阵", "explicit": False}],
            "sub_queries": queries, "missing_items": []}
    graph = dict(doc_id="G", location="结构:水听器", text="阵元间距为40 mm。", kind="graph")
    hits = {
        queries[0]: RetrievalResult("", "graph", hits=[graph]),
        queries[1]: RetrievalResult("", "text"),
        queries[2]: RetrievalResult("", "vector", hits=[dict(doc_id="C", location="p3", text="线列阵")]),
        queries[3]: RetrievalResult("", "bm25", hits=[dict(doc_id="C", location="p4", text="聚合物")]),
        "阵元间距 水听器 取值依据与适用条件": RetrievalResult(
            "", "vector", hits=[dict(doc_id="A", location="p1", text="阵元间距为20 mm。")]),
        "阵列安装间距 取值依据与适用条件": RetrievalResult(
            "", "bm25", hits=[dict(doc_id="B", location="p2", text="阵元间距为30 mm。")]),
    }
    calls = []

    def retrieve(batch, scope):
        calls.append((batch[0], scope))
        return [hits[batch[0]]]

    planner = SimpleNamespace(chat=lambda *a, **kw: json.dumps(plan))
    ir1 = A1Agent(llm=planner, kb_batch=retrieve).run({"raw_text": "核对阵元间距。"}, kb_ids=["demo"])
    assert len(calls) == 6 and all(scope == ["demo"] for _, scope in calls)
    first, second = ir1["retrieval_trace"][:2]
    assert [[a["status"] for a in r["attempts"]] for r in (first, second)] == [
        ["graph_only", "document"], ["empty", "document"]]
    assert all(r["decision"] == "candidate" for r in (first, second))
    assert ir1["missing_items"] == []

    # 模拟模型从真实 A2 提示逐条抄录，包括把仅有图谱线索的 40 mm 当成原文。
    extracted = []

    def chat(messages, **kw):
        prompt = messages[-1]["content"]
        if "仅输出 JSON 数组" not in messages[0]["content"]:
            return "# 线列阵"
        rows = re.findall(r"\[([ABG]#[^\]]+)\]\n(阵元间距为(\d+) mm。)", prompt)
        extracted.append({ref for ref, _, _ in rows})
        return json.dumps([dict(name="阵元间距", source="retrieved", source_ref=ref,
                                quote=quote, value=int(v), unit="mm") for ref, quote, v in rows])

    solver = Mock(wraps=formulas.evaluate_available)
    monkeypatch.setattr(formulas, "evaluate_available", solver)
    a2 = A2Agent(SimpleNamespace(chat=chat))
    ir2 = a2.run(ir1)
    assert solver.call_args.args[0]["阵元间距"] is None
    assert not any(p["source_type"] == "formula" or p["name"] == "阵元间距" for p in ir2["parameters"])
    review, = ir2["parameter_reviews"]
    assert review["reason"] == "conflict"
    assert [(r["source_ref"], r["value"]) for r in review["candidates"]] == [("A#p1", "20"), ("B#p2", "30")]

    def commit(sid, v1, v2, objectives, missing_items):
        assert (sid, v1, v2) == ("session", 1, 1)
        revised.update(objectives=objectives, missing_items=missing_items)
        return 2, ["IR1", "IR2"]

    revised = {}
    monkeypatch.setattr(cad.ir_store, "commit_ir1_revision", commit)
    enqueue = Mock()
    monkeypatch.setattr(tasks, "a2_task", SimpleNamespace(delay=enqueue))
    req = cad.Ir1RevisionBody(expected_ir1_version=1, expected_ir2_version=1,
                              objectives=[*ir1["objectives"], dict(dimension="间距", value="25 mm", explicit=True)])
    result = cad.revise_ir1("session", req, user="designer")
    assert result["ir1_version"] == 2 and result["a1_queued"] and result["invalidated"] == ["IR1", "IR2"]
    enqueue.assert_not_called()  # 入队由存储事务完成，API 不得直接重放 A2。
    assert ir1["objectives"] == plan["objectives"]
    assert revised["objectives"][0]["explicit"] is False
    hits["间距 25 mm 阵元间距"] = RetrievalResult(
        "", "vector", hits=[dict(doc_id="A", location="p5", text="阵元间距为25 mm。")])
    fresh = A1Agent(llm=planner, kb_batch=retrieve).run(
        {"raw_text": "线列阵，间距 25 mm", "_user_revision": revised}, kb_ids=["demo"])
    assert fresh["retrieval_trace"][0]["query"] == "间距 25 mm 阵元间距"
    updated = a2.run(fresh)
    assert extracted == [{"A#p1", "B#p2", "G#结构:水听器"}, {"A#p5", "B#p2"}]
    assert "parameter_reviews" not in updated
    values = {p["name"]: p for p in updated["parameters"]}
    assert values["间距"]["source_ref"] == "IR1.objectives"
    assert (values["间距"]["value"], values["间距"]["unit"]) == (25, "mm")
    assert values["有效波束成形频率上限"]["value"] == 30000
    assert len(calls) == 11 and all(scope == ["demo"] for _, scope in calls)
