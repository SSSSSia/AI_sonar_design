"""合成长回执和局部模型窗口。无网络、无真实模型。"""

import json
from types import SimpleNamespace

import pytest

from agents import task_memory
from agents.a1_requirement.agent import A1Agent, _evidence_rows
from agents.a2_scheme.agent import A2Agent
from agents.a3_cad.prompt_context import generation_prompt
from agents.retrieval_context import BUDGET_CHARS
from ir_contract import validate_ir
from llm.context_window import fits, input_cost, require_fit

BRIEF = "  左右舷各布置一组，保留检修空间。"
DETAIL = "壳体采用可拆式端盖，便于检修。"
CAUTION = "仅适用于静水工况，不得用于拖曳。"
LATE_NUMBER = "端盖厚度为99 mm。"
LONG = "测试记录。" * 1200 + DETAIL + CAUTION + LATE_NUMBER


@pytest.fixture(autouse=True)
def local_budget(monkeypatch):
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", "32768")
    monkeypatch.delenv("SONAR_TOKENIZER_JSON", raising=False)


def _retrieved(text=LONG):
    hit = dict(doc_id="Manual", location="ch3", text=text)
    plan = dict(sub_queries=["构型", "装配", "工况", "安装"])
    return A1Agent(SimpleNamespace(chat=lambda *a, **k: json.dumps(plan)),
                   kb_batch=lambda qs: [SimpleNamespace(hits=[hit], level="vector")]).run({"raw_text": BRIEF})


def _scheme(ir1, *, reply="# 草稿", proposals="[]"):
    calls = []

    def chat(messages, max_tokens, **kwargs):
        calls.append((messages, max_tokens))
        return proposals if len(calls) == 1 else reply

    ir2 = A2Agent(SimpleNamespace(chat=chat)).run(ir1)
    for messages, max_tokens in calls:
        assert fits(messages, max_tokens)
    return ir2, [m[-1]["content"] for m, _ in calls]


def test_long_hit_preserves_reviewable_layout_and_limits_without_new_numeric_source():
    ir1 = _retrieved()
    validate_ir("IR1", ir1)
    assert len(ir1["retrieved_context"]) == 1
    assert len(ir1["retrieved_context"][0]["snippet"]) == 2000
    fake = dict(name="端盖厚度", value=99, unit="mm", source="retrieved", quote=LATE_NUMBER,
                source_ref="Manual#ch3")
    ir2, (extract, doc) = _scheme(ir1, proposals=json.dumps([fake]))
    notes = ir2["task_memory"]["notes"]
    assert {n["quote"] for n in notes} == {BRIEF.strip(), DETAIL, CAUTION}
    for note in notes:
        source = {"IR0.raw_text": BRIEF, "Manual#ch3": LONG}[note["source_ref"]]
        assert source[note["start"]:].startswith(note["quote"])
        assert note["quote"] in doc
    assert DETAIL not in extract and CAUTION not in extract
    assert LATE_NUMBER not in doc and LATE_NUMBER not in extract
    assert ir2["parameter_reviews"][0]["reason"] == "unverified"
    assert all(item["value"] is None for item in ir2["parameters"])
    assert "轴向串联系统" in doc and "选型依据" in doc
    assert len(doc) < len(LONG)


def test_graph_and_summary_cannot_masquerade_as_quoted_material():
    hit = dict(doc_id="D", location="p2", text=LONG)
    for result in [SimpleNamespace(level="graph", hits=[hit]),
                   SimpleNamespace(level="local", content=LONG, refs=[hit])]:
        rows = _evidence_rows(result)
        assert rows and all("tail_notes" not in row for row in rows)
        assert not task_memory.collect({"retrieved_context": rows})


def test_duplicate_prefix_different_contexts_do_not_collapse():
    a, b = _retrieved(LONG), _retrieved("测试记录。" * 1200 + "仅适用于拖曳工况。")
    from agents.a1_requirement.agent import _identity
    assert _identity(a["retrieved_context"][0]) != _identity(b["retrieved_context"][0])


def test_truncated_observations_and_contradictory_restrictions():
    rows = [{"doc_id": "A", "location": "p1", "snippet": "仅适用于浅水。不得用于", "snippet_truncated": True},
            {"doc_id": "B", "location": "p2", "snippet": "不适用于浅水。"},
            {"doc_id": "C", "location": "p3", "snippet": "Mounted on the frame for maintenance."}]
    notes = task_memory.collect(dict(retrieved_context=rows))
    assert [n["quote"] for n in notes] == ["仅适用于浅水。", "不适用于浅水。", rows[-1]["snippet"]]


def test_legacy_and_topic_caps():
    assert "task_memory" not in A2Agent().run({"retrieved_context": []})
    rows = [{"doc_id": str(i), "location": "p2", "snippet": "壳体安装在" + "甲" * (170+i) + "。"}
            for i in range(16)]
    notes = task_memory.collect({"retrieved_context": rows})
    assert 1 < len(notes) <= task_memory.MAX_NOTES
    assert sum(len(n["quote"])+len(n["source_ref"]) for n in notes) <= task_memory.MAX_CHARS


def test_8k_both_calls_fit_and_keep_conditions(monkeypatch):
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", "8192")
    ir1 = _retrieved()
    ir1["retrieved_context"] *= 8
    ir2, calls = _scheme(ir1)
    assert len(calls) == 2 and CAUTION in calls[1] and BRIEF.strip() in calls[1]
    assert 0 < ir2["context_usage"]["used_chars"] < BUDGET_CHARS
    assert all("测试记录。" in prompt for prompt in calls)


def test_fallback_keeps_wording_and_warns_when_document_output_empty():
    ir2, calls = _scheme(_retrieved(), reply=" ")
    assert len(calls) == 2
    assert all(s in ir2["design_document"] for s in ["降级模式", DETAIL, CAUTION, BRIEF.strip(), "Manual#ch3"])


def test_unfit_objective_never_sends_a_partial_value(monkeypatch):
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", "8192")
    ir1 = _retrieved()
    ir1["objectives"] = [dict(dimension="构型", value="甲" * 4000, explicit=True)]
    ir2, calls = _scheme(ir1)
    assert calls == [] and "降级模式" in ir2["design_document"]
    assert ir2["parameters"][0]["value"] == "甲" * 4000


def test_no_raw_retrieval_or_memory_in_cad():
    ir1 = _retrieved()
    ir1["memory_refs"] = [{"value": "历史偏好中的特殊值"}]
    ir2, calls = _scheme(ir1, reply="# 本次装配\n左右两侧安装，保留检修空间。")
    request = generation_prompt(ir2["design_document"], ir2["parameters"], "", None, "")
    cad = request.messages[-1]["content"]
    assert ir2["design_document"] in cad and CAUTION not in cad and "测试记录。" not in cad
    assert all("历史偏好中的特殊值" not in text for text in [*calls, cad])


def test_budget_boundary_and_non_text_rejection(monkeypatch):
    msgs = [dict(role="user", content="测试。")]
    used = input_cost(msgs)
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", str(used + 128))
    require_fit(msgs, 128)
    with pytest.raises(ValueError, match="预算不足"):
        require_fit(msgs, 129)
    with pytest.raises(ValueError, match="纯文本"):
        require_fit([dict(role="user", content=[{"type": "image"}])], 1)


def test_local_tokenizer_never_truncates_while_counting(monkeypatch, tmp_path):
    tokenizers = pytest.importorskip("tokenizers")
    path = tmp_path / "tokenizer.json"
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel({"?": 0, "user": 1, "hello": 2}, unk_token="?"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.enable_truncation(max_length=2)
    tokenizer.enable_padding(length=5)
    tokenizer.save(str(path))
    monkeypatch.setenv("SONAR_TOKENIZER_JSON", str(path))
    assert input_cost([dict(role="user", content="hello " * 8)]) == 512 + 8 + 1 + 8


def test_tail_conditions_keep_units_and_negation_without_enlarging_validation_material():
    from agents.retrieval_context import pack_context

    condition = "仅适用于水深不超过50 m的工况，不得据此确定安装尺寸。"
    ir1 = _retrieved("已核对。" * 1100 + condition)
    ir2, (extract, doc) = _scheme(ir1)
    assert condition not in extract and doc.count(condition) == 1
    assert any(n["quote"] == condition for n in ir2["task_memory"]["notes"])
    assert all("tail_notes" not in entry for entry in pack_context(ir1).documents)


def test_in_pack_words_are_not_pasted_twice():
    ir2, (extract, doc) = _scheme(_retrieved(DETAIL))
    assert extract.count(DETAIL) == doc.count(DETAIL) == 1
    assert any(n["quote"] == DETAIL for n in ir2["task_memory"]["notes"])


def test_planning_overflow_does_not_fan_out_the_original_text(monkeypatch):
    monkeypatch.setenv("SONAR_CONTEXT_TOKENS", "8192")
    calls = []
    raw = BRIEF * 400
    ir1 = A1Agent(SimpleNamespace(chat=lambda *a, **k: calls.append(a))).run({"raw_text": raw})
    assert not calls and ir1["objectives"][0]["value"] == raw.strip()
    assert len(ir1["sub_queries"]) == 4 and all(len(q) < 300 for q in ir1["sub_queries"])


def test_unexpectedly_long_candidate_table_stops_before_second_request():
    fake = dict(name="安装方式", source="proposed", value="布局" * 6000, unit="-")
    ir2, calls = _scheme(_retrieved(), proposals=json.dumps([fake]))
    assert len(calls) == 1 and "降级模式" in ir2["design_document"]
    assert ir2["parameters"][0]["value"] == fake["value"]


def _crowded_request():
    rows = [dict(doc_id=f"D{i}", location="p1", snippet=("水听器外径为 32 mm。" if i == 0 else "")
                 + "原文记录。" * 342 + ("水听器长度为 73 mm。" if i == 0 else "")) for i in range(8)]
    return {"retrieved_context": rows, "retrieval_trace": [
        {"query": "水听器外径和长度" if i == 0 else "构型", "evidence_indices": [i]} for i in range(8)]}


def test_context_redistribution_recovers_clipped_dimension_without_evicting_documents():
    from agents.retrieval_context import pack_context

    ir1 = _crowded_request()
    old = pack_context(ir1)
    assert "32 mm" in old.text and "73 mm" not in old.text
    assert task_memory.context_losses(ir1, old.usage)[0] == [{"component": "水听器", "fields": ["长度"]}]
    result, prompts = _scheme(ir1)
    assert len(prompts) == 2 and all("73 mm" in p and "32 mm" in p for p in prompts)
    assert not result.get("task_memory", {}).get("context_gaps")
    entries = result["context_usage"]["entries"]
    assert len(entries) == 8 and all(e["sent_chars"] for e in entries)
    assert result["context_usage"]["used_chars"] <= BUDGET_CHARS


def test_unrecoverable_context_loss_is_visible_in_review_and_both_prompts(monkeypatch):
    monkeypatch.setattr("agents.a2_scheme.agent.BUDGET_CHARS", 900)
    result, prompts = _scheme(_crowded_request())
    assert result["task_memory"]["context_gaps"] == [{"component": "水听器", "fields": ["长度"]}]
    assert len(prompts) == 2 and all("73 mm" not in p and "水听器的长度" in p for p in prompts)


def test_existing_missing_fields_and_graph_hints_do_not_count_as_clipping():
    from agents.retrieval_context import pack_context

    ir1 = _crowded_request()
    ir1["retrieved_context"][0]["kind"] = "graph"
    assert task_memory.context_losses(ir1, pack_context(ir1, 0).usage) == ([], ())
    ir1["retrieved_context"][0].update(kind="doc", snippet="水听器外径为 32 mm。")
    assert task_memory.context_losses(ir1, pack_context(ir1, 0).usage)[0] == [
        {"component": "水听器", "fields": ["外径"]}]
