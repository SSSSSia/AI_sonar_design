"""A1 → A2 两阶段的检索预算与取证隔离。纯本地，不调用模型或知识库。"""

import json
from types import SimpleNamespace

import pytest

from agents.a1_requirement.agent import A1Agent, _evidence_rows
from agents.a2_scheme.agent import A2Agent
from agents.retrieval_context import BUDGET_CHARS, pack_context
from ir_contract import validate_ir


def _doc(name, text, **fields):
    return dict(doc_id=name, location="p1", snippet=text, **fields)


def _run(ir1, *, ref="D#p1", quote="阵元间距为20 mm"):
    prompts = []
    proposals = [dict(name="阵元间距", source="retrieved", source_ref=ref,
                      quote=quote, value=20, unit="mm")]

    def chat(messages, **kwargs):
        prompts.append(messages[-1]["content"])
        return json.dumps(proposals) if len(prompts) == 1 else "# 设计文档"

    result = A2Agent(SimpleNamespace(chat=chat)).run(ir1)
    assert len(prompts) == 2
    validate_ir("IR2", result)
    return result, prompts


def test_sixteen_long_hits_share_one_pack_across_both_calls(monkeypatch):
    # 本例隔离检索包字符预算；小窗按完整提示收缩另有回归。
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", "65536")
    qs = [f"任务{i}" for i in range(8)]
    plan = SimpleNamespace(chat=lambda *a, **k: json.dumps(dict(sub_queries=qs)))

    def lookup(batch, scope):
        assert scope == ["chosen"]
        q = batch[0]
        hits = [dict(doc_id=q + str(i), location="p1", kind="doc",
                     text="设计示例。" * 390 + "阵元间距为20 mm。") for i in range(2)]
        return [SimpleNamespace(level="vector", hits=hits)]

    ir1 = A1Agent(llm=plan, kb_batch=lookup).run({"raw_text": "核查结构"}, kb_ids=["chosen"])
    assert len(ir1["retrieved_context"]) == 16
    old = json.dumps(ir1)
    packed = pack_context(ir1)
    result, prompts = _run(ir1, ref="任务00#p1")
    assert json.dumps(ir1) == old
    assert result["context_usage"] == packed.usage
    assert len(packed.text) == packed.usage["used_chars"] <= BUDGET_CHARS
    assert all(packed.text in prompt and "阵元间距为20 mm" not in prompt for prompt in prompts)
    assert packed.text in A2Agent().run(ir1)["design_document"]
    for step in ir1["retrieval_trace"]:
        a, b = step["evidence_indices"]
        row = packed.usage["entries"][a]
        assert 1400 < row["sent_chars"] < row["source_chars"]
        assert packed.usage["entries"][b]["sent_chars"] == 0
        assert f"[{step['query']}0#p1]" in packed.text
    # 命中原片段尾部，但两次提示都没有送达这一句。
    assert result["parameter_reviews"][0]["reason"] == "unverified"
    assert result["parameter_reviews"][0]["candidates"][0]["quote"] == ""
    assert all(p["value"] is None for p in result["parameters"])


def test_round_robin_uses_trace_and_charges_shared_sources_once():
    rows = [_doc(name, "原文。" * 200) for name in ("A", "B", "C", "D")]
    trace = [dict(evidence_indices=i) for i in ([0, 1], [0, 2], [3])]
    pack = pack_context(dict(retrieved_context=rows, retrieval_trace=trace), 250)
    assert [d["doc_id"] for d in pack.documents] == ["A", "D"]
    assert pack.text.count("[A#p1]") == 1
    assert len(pack.text) <= 250
    assert pack == pack_context(dict(retrieved_context=rows, retrieval_trace=trace), 250)


@pytest.mark.parametrize("legacy", [True, False])
def test_a1_cut_between_interval_endpoints_never_turns_into_single_value(legacy):
    tail = "阵元间距为20 mm"
    body = "已核实。" + tail.rjust(2000 - len("已核实。"), "壳") + " 至 30 mm。"
    source = SimpleNamespace(level="text", hits=[dict(doc_id="D", location="p1", text=body)])
    row, = _evidence_rows(source)
    assert row["snippet"] == body[:2000] and row["snippet_truncated"] is True
    if legacy:
        del row["snippet_truncated"]
    result, prompts = _run({"retrieved_context": [row]})
    assert all("已核实。" in p and tail not in p for p in prompts)
    entry, = result["context_usage"]["entries"]
    assert entry["truncated_at_source"] and entry["sent_chars"] == len("已核实。")
    assert result["parameter_reviews"][0]["reason"] == "unverified"


def test_exactly_2000_complete_characters_survive_and_can_support_a_parameter():
    text = "阵元间距为20 mm".rjust(2000, "壳")
    row, = _evidence_rows(SimpleNamespace(level="text", hits=[dict(doc_id="D", location="p1", text=text)]))
    assert row["snippet_truncated"] is False
    result, _ = _run({"retrieved_context": [row]})
    assert result["parameters"][0]["source_ref"] == "D#p1"
    assert result["parameters"][0]["source_type"] == "case"


@pytest.mark.parametrize("ref", ["G#p1", "knowledge-base#unknown"])
def test_hints_may_help_navigation_but_cannot_support_a_value(ref):
    rows = [dict(doc_id="knowledge-base", location="unknown", snippet="阵元间距为20 mm。"),
            _doc("G", "阵元间距为20 mm。", kind="graph"), _doc("A", "壳体。")]
    ir1 = dict(retrieved_context=rows)
    small = pack_context(ir1, 18)
    assert small.text == "原文 [A#p1]\n壳体。"
    result, prompts = _run(ir1, ref=ref)
    assert all(s.index("原文 [A#") < s.index("图谱线索（不可取值）") < s.index("摘要（不可取值）") for s in prompts)
    assert result["parameter_reviews"][0]["reason"] == "unverified"
    entries = result["context_usage"]["entries"]
    assert [e["kind"] for e in entries] == ["summary", "graph", "document"]


def test_legacy_oversize_and_unaffordable_labels_cannot_fabricate_a_citation():
    huge = _doc("x" * BUDGET_CHARS, "阵元间距为20 mm。")
    rows = [_doc("D", "例。" + "甲" * 5100 + "阵元间距为20 mm。"), huge]
    ir1 = dict(retrieved_context=rows)
    result, prompts = _run(ir1)
    assert all("阵元间距为20 mm" not in s for s in prompts)
    assert result["parameter_reviews"][0]["reason"] == "unverified"
    assert [e["sent_chars"] for e in result["context_usage"]["entries"]] == [2, 0]
    assert pack_context(ir1, 0).text == ""


def test_matching_value_in_another_clause_cannot_validate_a_shortened_quote():
    ir1 = {"retrieved_context": [_doc("D", "甲型阵元间距为20 mm。乙型阵元间距为20 mm至30 mm。")]}
    bad, _ = _run(ir1, quote="乙型阵元间距为20 mm")
    assert bad["parameter_reviews"][0]["reason"] == "unverified"
    good, _ = _run(ir1, quote="甲型阵元间距为20 mm")
    assert good["parameters"][0]["source_ref"] == "D#p1"


@pytest.mark.parametrize("level", ["local", "basic"])
def test_sdk_answer_with_a_bibliographic_ref_is_still_a_summary(level):
    source = SimpleNamespace(level=level, content="阵元间距为20 mm。", refs=[dict(doc_id="D", location="p1")])
    result, _ = _run(dict(retrieved_context=_evidence_rows(source)))
    assert result["context_usage"]["entries"][0]["kind"] == "summary"
    assert result["parameter_reviews"][0]["reason"] == "unverified"
