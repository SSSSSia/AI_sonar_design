"""A1 只读检索闭环回归。内存替身覆盖库、缓存与规划器，不连接外部服务。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agents.a1_requirement.agent import A1Agent, _evidence_rows
from ir_contract import validate_ir
from knowledge.service import GraphRAGService, RetrievalResult

QUERIES = ["阵元间距", "工作深度", "壳体强度", "功耗"]
OTHER_QUERIES = ["安装方式", "线缆连接", "壳体强度"]
DOC = {"doc_id": "d", "location": "p1", "text": "阵元间距为 20 mm。"}
GRAPH = {"doc_id": "d", "location": "Component:耐压壳", "text": "额定工作深度", "kind": "graph"}


def plan(batch, queries=QUERIES, *, scope=None, revision=""):
    ir0 = {"raw_text": "阵元数量 32"}
    response = {"objectives": [{"dimension": "阵元数量", "value": 32, "explicit": True}],
                "missing_items": ["材料待定"], "sub_queries": queries}

    def chat(messages, **kwargs):
        if revision:
            assert revision not in messages[-1]["content"]
        return json.dumps(response)

    agent = A1Agent(llm=SimpleNamespace(chat=chat), kb_batch=batch)
    ir1 = agent.run(ir0, kb_ids=scope, revision=revision)
    assert ir0 == {"raw_text": "阵元数量 32"}
    assert ir1["objectives"] == [{"dimension": "阵元数量", "value": 32, "explicit": True}]
    assert ir1["missing_items"][0] == "材料待定"
    return ir1


def test_partial_failure_keeps_per_query_ledger_and_limits_cost():
    calls = []

    def batch(queries, scope):
        q = queries[0]
        calls.append((q, scope))
        if q == QUERIES[0]:
            return [RetrievalResult("", "vector", hits=[DOC])]
        if q == QUERIES[1]:
            raise TimeoutError("secret-error-text")
        return [RetrievalResult("", "text")]

    ir1 = plan(batch, scope=["kb-x"])
    ledger = ir1["retrieval_trace"]
    assert [e["status"] for e in ledger] == ["document", "error", "empty", "empty"]
    assert [e["decision"] for e in ledger] == ["candidate", "review", "review", "review"]
    assert [e["stop_reason"] for e in ledger] == [
        "document_found", "budget_limit", "no_new_evidence", "no_new_evidence"]
    assert ledger[0]["evidence_indices"] == [0]
    assert all(e["evidence_indices"] == [] for e in ledger[1:])
    assert len(calls) == 6 and all(scope == ["kb-x"] for _, scope in calls)
    assert all(any(q in note for note in ir1["missing_items"]) for q in QUERIES[1:])
    assert "secret-error-text" not in json.dumps(ir1)
    assert all(a["elapsed_ms"] >= 0 for e in ledger for a in e["attempts"])


@pytest.mark.parametrize("scope", [None, [], ["kb-x"]])
def test_graph_cue_recovers_original_text_without_expanding_scope(scope):
    calls = []

    def batch(queries, kb_ids=None):
        q = queries[0]
        calls.append((q, kb_ids))
        if q == "工作深度":
            return [RetrievalResult("", "graph", hits=[GRAPH])]
        if q.startswith("工作深度 "):
            return [RetrievalResult("", "vector", hits=[dict(DOC, text="工作深度为 100 m。", location=q)])]
        return [RetrievalResult("", "vector", hits=[dict(DOC, location=q)])]

    ir1 = plan(batch, scope=scope)
    entry = ir1["retrieval_trace"][1]
    assert [a["status"] for a in entry["attempts"]] == ["graph_only", "document"]
    assert entry["attempts"][1]["query"] == "工作深度 耐压壳 取值依据与适用条件"
    assert entry["decision"] == "candidate" and entry["stop_reason"] == "document_found"
    assert len(calls) == 5 and all(kb_ids == scope for _, kb_ids in calls)
    assert ir1["missing_items"] == ["材料待定"]
    pair = [ir1["retrieved_context"][i] for i in entry["evidence_indices"]]
    assert pair[0]["doc_id"] == "d" and pair[1]["kind"] == "graph"


def test_graph_or_unlocated_summary_never_treated_as_document():
    def batch(queries):
        q = queries[0]
        if q.startswith("阵元间距"):
            return [RetrievalResult("摘要", "local")]
        if q.startswith("工作深度"):
            return [RetrievalResult("深度", "graph", refs=[{"doc_id": "d", "location": "参数:工作深度"}])]
        return [RetrievalResult("", "unavailable")]

    ir1 = plan(batch)
    assert [e["status"] for e in ir1["retrieval_trace"]] == [
        "summary_only", "graph_only", "error", "error"]
    assert all(e["decision"] == "review" for e in ir1["retrieval_trace"])
    assert ir1["retrieved_context"][1]["kind"] == "graph"
    assert ir1["retrieval_trace"][2]["stop_reason"] == "unavailable"
    assert len(ir1["missing_items"]) == 5
    assert len(ir1["retrieval_trace"][0]["attempts"]) == 1


def test_per_query_cap_retry_and_nonretryable_error():
    attempts = []

    def batch(queries):
        q = queries[0]
        attempts.append(q)
        if q == QUERIES[1] and attempts.count(q) == 1:
            raise TimeoutError("slow")
        if q == QUERIES[2]:
            raise ValueError("not transient")
        if q.startswith(QUERIES[3]):
            return [RetrievalResult("", "graph", hits=[dict(GRAPH, text=q)])]
        return [RetrievalResult("", "vector", hits=[DOC])]

    ir1 = plan(batch)
    traces = ir1["retrieval_trace"]
    assert [a["status"] for a in traces[1]["attempts"]] == ["error", "document"]
    assert traces[0]["evidence_indices"] == traces[1]["evidence_indices"]
    assert len(traces[2]["attempts"]) == 1 and traces[2]["stop_reason"] == "unavailable"
    assert traces[3]["stop_reason"] == "round_limit"
    assert len(attempts) == 6


@pytest.mark.parametrize("n", [4, 8])
def test_revision_adds_only_query_and_full_pool_retains_doc_and_graph(n):
    def batch(queries):
        q = queries[0]
        hits = [dict(DOC, location=f"{q}/{i}") for i in range(10)]
        return [RetrievalResult("", "vector+graph", hits=[*hits, dict(GRAPH, location=f"G:{q}")])]

    plan_queries = [f"分项-{i}" for i in range(n)]
    ir1 = plan(batch, plan_queries, revision="重新核对耐压壳")
    assert len(ir1["sub_queries"]) == min(n + 1, 8)
    assert ir1["sub_queries"][-1].endswith("重新核对耐压壳")
    assert len(ir1["retrieved_context"]) == 16
    for trace in ir1["retrieval_trace"]:
        assert len(trace["attempts"]) == 1
        links = [ir1["retrieved_context"][i] for i in trace["evidence_indices"]]
        assert links[0].get("kind") != "graph" and links[1]["kind"] == "graph"


def test_no_retrieval_backend_and_legacy_contract():
    ir1 = plan(None)
    assert all(e["attempts"] == [] and e["decision"] == "review" for e in ir1["retrieval_trace"])
    ir1.pop("retrieval_trace")
    assert validate_ir("IR1", ir1)


@pytest.mark.parametrize("source", ["bm25", "vector"])
def test_graph_reaches_batch_and_agent_on_cold_and_warm_cache_without_changing_query_contract(monkeypatch, source):
    from storage import cache
    import kb.bm25

    mem = {}
    calls = []

    def triplet(row):
        ref = {k: v for k, v in row.items() if k != "text"}
        return row["text"], [ref], [row]

    def graph(*a, **kw):
        calls.append(kw)
        return triplet(GRAPH)

    svc = GraphRAGService.__new__(GraphRAGService)
    svc.sdk = None
    svc.bm25_enabled = True
    svc.enable_kb_levels = True
    svc._scope_doc_ids = lambda ids: ["d"]
    svc._ensure_corpus = lambda: None
    svc._try_neo4j = graph
    svc._try_vector = lambda *a, **kw: triplet(DOC) if source == "vector" else None
    svc._try_bm25 = lambda *a, **kw: triplet(DOC) if source == "bm25" else None
    monkeypatch.setattr(kb.bm25, "get_bm25_retriever", lambda: SimpleNamespace(fingerprint="offline"))
    monkeypatch.setattr(cache, "get_json", lambda layer, key: mem.get(key))
    monkeypatch.setattr(cache, "set_json", lambda key, value, ttl: mem.update({key: value}))
    q = "换能器"
    single = svc.query(q, kb_ids=["kb-x"])
    assert single.hits == [DOC] and single.level == source + "+graph"
    assert set(single.to_dict()) == {"content", "level", "degraded_from", "refs", "hits"}
    assert [r.get("kind") for r in _evidence_rows(single)] == [None, "graph"]
    for _ in range(2):
        result = svc.query_batch([q], kb_ids=["kb-x"])[0]
        assert result.hits == [DOC, GRAPH]
        assert [r.get("kind") for r in _evidence_rows(result)] == [None, "graph"]
    assert len(calls) == 1
    next(iter(mem.values())).pop("graph_hints")
    assert svc.query_batch([q], kb_ids=["kb-x"])[0].hits == [DOC, GRAPH]
    assert len(calls) == 2


def test_partial_dimensions_promote_the_document_but_name_the_gap():
    calls = []
    query = "水听器的外径和长度参数"

    def batch(queries, kb_ids):
        q = queries[0]
        calls.append((q, kb_ids))
        if q == query:
            return [RetrievalResult("", "bm25", hits=[dict(DOC, text="#### 外壳\n- 长度：120 mm，内置水听器。")])]
        if q == "水听器 外径 长度":
            return [RetrievalResult("", "bm25", hits=[
                dict(DOC, text="只适用于另一工况"), dict(DOC, location="p2",
                    text="#### 水听器\n- 长度：80 mm\n- 禁止直接用于其他型号。")])]
        return [RetrievalResult("", "bm25", hits=[DOC])]

    ir1 = plan(batch, queries=[query, *OTHER_QUERIES], scope=["kb-x"])
    entry = ir1["retrieval_trace"][0]
    assert entry["decision"] == "review" and entry["status"] == "document"
    assert entry["stop_reason"] == "round_limit" and len(entry["attempts"]) == 2
    assert len(calls) == 5 and all(scope == ["kb-x"] for _, scope in calls)
    first = ir1["retrieved_context"][entry["evidence_indices"][0]]
    assert first["location"] == "p2" and "禁止直接用于其他型号" in first["snippet"]
    assert len(ir1["missing_items"]) == 2
    note = ir1["missing_items"][-1]
    assert "水听器" in note and "外径" in note and "长度" not in note


@pytest.mark.parametrize("field", ["外径", "内径", "直径", "半径", "长度", "宽度", "高度", "厚度", "壁厚"])
def test_single_named_dimension_requires_the_requested_component_and_field(field):
    query = f"水听器的{field}参数"

    def batch(queries):
        hits = [dict(DOC, text=f"外壳{field}为 70 mm。")]
        if queries[0] != query:
            hits.append(dict(DOC, location="p2", text=f"水听器{field}为 30 mm。"))
        return [RetrievalResult("", "bm25", hits=hits)]

    ir1 = plan(batch, queries=[query, *OTHER_QUERIES])
    entry = ir1["retrieval_trace"][0]
    assert [a["query"] for a in entry["attempts"]] == [query, f"水听器 {field}"]
    assert entry["decision"] == "candidate" and ir1["missing_items"] == ["材料待定"]
    assert ir1["retrieved_context"][entry["evidence_indices"][0]]["location"] == "p2"


@pytest.mark.parametrize("text", [
    "水听器的外径为15 mm，长度为80 mm。",
    "#### 水听器\n- 外径：15 mm\n- 长度：80 mm",
    "水听器外径：15 mm。水听器长度：80 mm。",
])
def test_all_explicit_dimensions_in_one_document_need_no_followup(text):
    def batch(queries):
        return [RetrievalResult("", "bm25", hits=[dict(DOC, text=text)])]

    ir1 = plan(batch, queries=["水听器外径、长度", *OTHER_QUERIES])
    entry = ir1["retrieval_trace"][0]
    assert entry["decision"] == "candidate" and len(entry["attempts"]) == 1
    assert ir1["missing_items"] == ["材料待定"]


@pytest.mark.parametrize("additional,complete", [
    ("水听器的外径为 15 mm。", True),
    ("外壳外径为 15 mm。", False),
    ("水听器半径为 7.5 mm。", False),
    ("水听器长度为 80 mm。", False),
])
def test_followup_only_asks_for_missing_dimensions_and_combines_both_rounds(additional, complete):
    query = "水听器的外径和长度参数"

    def batch(queries):
        q = queries[0]
        if q == query:
            hits = [dict(DOC, text="水听器长度为 80 mm。"), dict(GRAPH, text="水听器外径为 15 mm。")]
        elif q == "水听器 外径":
            hits = [dict(DOC, location="p2", text=additional)]
        else:
            hits = [dict(DOC, location=q), dict(GRAPH, location=f"G:{q}")]
        return [RetrievalResult("", "vector+graph", hits=hits)]

    ir1 = plan(batch, queries=[query, *[f"分项-{i}" for i in range(7)]])
    entry = ir1["retrieval_trace"][0]
    assert [a["query"] for a in entry["attempts"]] == [query, "水听器 外径"]
    assert len(ir1["retrieved_context"]) == 16
    linked = [ir1["retrieved_context"][i] for i in entry["evidence_indices"]]
    assert linked[0]["snippet"] == "水听器长度为 80 mm。"
    if complete:
        assert entry["decision"] == "candidate" and entry["stop_reason"] == "document_found"
        assert linked[1]["snippet"] == additional
        assert ir1["missing_items"] == ["材料待定"]
    else:
        assert entry["decision"] == "review" and entry["stop_reason"] == "round_limit"
        assert "外径" in ir1["missing_items"][-1] and "长度" not in ir1["missing_items"][-1]


def test_candidate_cannot_rely_on_dimensions_outside_the_evidence_cap():
    query = "水听器外径、长度、壁厚"

    def batch(queries):
        q = queries[0]
        hits = ([dict(DOC, location=field, text=f"水听器{field}为 10 mm。")
                 for field in ("外径", "长度", "壁厚")] if q == query else
                [dict(DOC, location=q), dict(GRAPH, location=f"G:{q}")])
        return [RetrievalResult("", "vector+graph", hits=hits)]

    ir1 = plan(batch, queries=[query, *[f"分项-{i}" for i in range(7)]])
    entry = ir1["retrieval_trace"][0]
    assert len(entry["attempts"]) == 1 and len(entry["evidence_indices"]) == 2
    assert entry["decision"] == "review" and entry["stop_reason"] == "budget_limit"
    assert "壁厚" in ir1["missing_items"][-1]


@pytest.mark.parametrize("text", [
    "水听器半径：7.5 mm", "水听器长度不得超过 80 mm", "禁止采用水听器长度为 80 mm",
    "水听器长度为 80", "水听器长度为 80 mm/s", "水听器长度为 80 m²",
    "#### 水听器\n- 半径：7.5 mm\n#### 其他设备\n- 长度：80 mm",
])
def test_dimensions_incomplete_candidates_are_not_automatic_matches(text):
    def batch(queries):
        return [RetrievalResult("", "bm25", hits=[dict(DOC, text=text)])]

    ir1 = plan(batch, queries=["水听器外径、长度", *OTHER_QUERIES])
    entry = ir1["retrieval_trace"][0]
    assert entry["decision"] == "review" and entry["status"] == "document"
    assert entry["stop_reason"] == "no_new_evidence"
    assert "缺少对应部件" in ir1["missing_items"][-1]


def test_dimension_followups_share_the_original_task_budget():
    def batch(queries):
        return [RetrievalResult("", "bm25", hits=[DOC])]

    ir1 = plan(batch, queries=["样件甲尺寸", "样件乙尺寸", "样件丙尺寸", "各部件尺寸"])
    trace = ir1["retrieval_trace"]
    assert [len(e["attempts"]) for e in trace] == [2, 2, 1, 1]
    assert trace[2]["decision"] == "review" and trace[2]["stop_reason"] == "budget_limit"
    assert trace[3]["decision"] == "candidate"


@pytest.mark.parametrize("fields", [{}, {"explicit":"false"}, {"explicit":1}, {"explicit":False}])
def test_model_must_explicitly_mark_user_values(fields):
    response = {"objectives":[dict(dimension="声速",value=1500,**fields)],"sub_queries":QUERIES}
    ir1 = A1Agent(llm=SimpleNamespace(chat=lambda *a, **kw:json.dumps(response))).run({"raw_text":"请设计阵列"})
    assert ir1["objectives"][0]["explicit"] is False
