"""A2 取证、人工修订和 A4 复核。只使用固定的本地输入。"""

import json
from types import SimpleNamespace

import pytest

from agents.a2_scheme.agent import A2Agent
from agents.a4_validation.agent import A4Agent
from solver import intervals, units


def _case(name, value, unit="mm", doc="D", text=None):
    return dict(name=name, value=value, unit=unit, source="retrieved",
                source_ref=f"{doc}#p1", quote=text or f"{name}为{value} {unit}。")


def _scheme(rows, objectives=(), revision="", contexts=None):
    prompts = []
    answers = iter([json.dumps(rows), "# 方案"])

    def chat(messages, **kwargs):
        prompts.append(messages[-1]["content"])
        return next(answers)

    if contexts is None:
        contexts = [dict(doc_id=r["source_ref"].split("#")[0], location="p1", snippet=r["quote"])
                    for r in rows if r["source"] == "retrieved"]
    ir1 = dict(objectives=objectives, retrieved_context=contexts)
    snapshot = json.dumps(ir1)
    result = A2Agent(SimpleNamespace(chat=chat)).run(ir1, revision=revision)
    assert snapshot == json.dumps(ir1)
    return result, prompts


@pytest.mark.parametrize("text", ["阵元间距为20 mm，壳体直径为30 mm。", "阵元间距为20 mm壳体直径为30 mm。"])
def test_name_and_value_must_belong_together(text):
    ir, _ = _scheme([_case("阵元间距", 20, text=text), _case("壳体直径", 30, text=text)])
    assert [p["value"] for p in ir["parameters"]] == [20, 30]
    assert "parameter_reviews" not in ir
    bad, prompts = _scheme([_case("阵元间距", 30, text=text)])
    assert [p["value"] for p in bad["parameters"]] == [None]
    assert bad["parameter_reviews"][0]["reason"] == "unverified"
    assert bad["parameter_reviews"][0]["candidates"][0]["quote"] == text
    assert "待核参数" in prompts[1]


@pytest.mark.parametrize("text,unit", [("阵元间距为20 mm 至 30 mm。", "mm"),
                                      ("阵元间距为20 mm。", "-"),
                                      ("阵元间距不超过20 mm。", "mm"),
                                      ("阵元间距为20 mm以上。", "mm")])
def test_range_or_missing_unit_is_not_a_measurement(text, unit):
    ir, _ = _scheme([_case("阵元间距", 20, unit, text=text)])
    assert ir["parameter_reviews"][0]["reason"] == "unverified"
    assert all(p["value"] is None for p in ir["parameters"])


def test_a_quote_without_range_qualifier_cannot_hide_a_bound():
    ir, _ = _scheme([_case("阵元间距", 20, text="阵元间距为20 mm")],
                    contexts=[dict(doc_id="D", location="p1", snippet="阵元间距为20 mm至30 mm。")])
    assert ir["parameter_reviews"][0]["reason"] == "unverified"


def test_a_fabricated_citation_is_not_presented_as_evidence():
    ir, _ = _scheme([_case("阵元间距", 30)], contexts=[])
    row = ir["parameter_reviews"][0]["candidates"][0]
    assert row["source_ref"] == row["quote"] == ""


def test_conflicts_survive_permutation_and_do_not_feed_the_solver():
    cases = [_case("阵元间距", 20, doc="A"), _case("阵元间距", 30, doc="B")]
    ir, _ = _scheme(cases)
    other, _ = _scheme(cases[::-1])
    assert ir["parameters"] == other["parameters"] == []
    assert ir["parameter_reviews"] == other["parameter_reviews"]
    review = ir["parameter_reviews"][0]
    assert review["reason"] == "conflict"
    assert [(c["source_ref"], c["value"]) for c in review["candidates"]] == [("A#p1", "20"), ("B#p1", "30")]
    check = A4Agent().run(ir, {"cadquery_script": "x", "step_file": {"bucket": "b", "object_key": "k"}})
    assert any(i["constraint_id"] == "CHK-PARAM-REVIEW" and i["severity"] == "unverified"
               for i in check["issues"])


def test_equivalent_units_and_aliases_are_not_conflicts():
    ir, _ = _scheme([_case("阵元间距", 20), _case("间距", 2, "cm", doc="B")])
    assert "parameter_reviews" not in ir
    assert [p["value"] for p in ir["parameters"] if p["source_type"] == "formula"] == []


def test_user_lock_wins_over_candidates_and_feedback():
    note = "把阵元间距改成50 mm"
    ir, prompts = _scheme([_case("间距", 20), _case("阵元间距", 30, doc="B")],
                          [dict(dimension="阵元间距", value="25 mm", explicit=True)], revision=note)
    assert len(prompts) == 2 and all(note in prompt for prompt in prompts)
    assert "parameter_reviews" not in ir
    assert [p["value"] for p in ir["parameters"]] == [30000, 25]
    assert ir["parameters"][1]["source_ref"] == "IR1.objectives"


def test_verified_case_beats_a_guess_and_proposals_stay_estimates():
    ir, _ = _scheme([_case("阵元间距", 20), dict(name="总长度", value=500, unit="mm", source="proposed")],
                    [dict(dimension="间距", value="25 mm", explicit=False)])
    assert [(p["source_type"], p["value"]) for p in ir["parameters"]] == [
        ("case", 20), ("estimated", 500)]


def test_optional_speed_conflict_does_not_trigger_default_velocity():
    ir, _ = _scheme([_case("阵元间距", 20), _case("声速", 1480, "m/s", doc="A"),
                     _case("声速", 1500, "m/s", doc="B")])
    assert [p["name"] for p in ir["parameters"]] == ["阵元间距"]
    assert ir["parameter_reviews"][0]["name"] == "声速"


def test_default_does_not_override_explicit_velocity_in_interval():
    ir, _ = _scheme([_case("阵元间距", 20)], [dict(dimension="声速", value="1480 m/s", explicit=True)])
    params = ir["parameters"]
    assert intervals.propagate_interval("beamforming_freq_max", intervals.candidate_pools(params)) == (37000, 37000)
    assert A4Agent()._check_case(params) == []
    assert not any(p["source_type"] == "formula" for p in params)
    confirmed, _ = _scheme([_case("阵元间距", 20)], [
        dict(dimension="阵元间距", value="20 mm", explicit=True),
        dict(dimension="声速", value="1480 m/s", explicit=True)])
    assert [p["value"] for p in confirmed["parameters"] if p["source_type"] == "formula"] == [37000]


def test_inequality_is_not_a_literal():
    with pytest.raises(units.UnresolvableQuantity):
        units.parse_quantity("不超过 20 mm")


def test_locked_aliases_cannot_conflict_silently():
    goals = [dict(dimension="间距", value="25 mm", explicit=True),
             dict(dimension="阵元间距", value="50 mm", explicit=True)]
    ir, _ = _scheme([_case("间距", 20)], goals)
    assert ir["parameters"] == []
    assert ir["parameter_reviews"][0]["reason"] == "conflict"
    assert [c["value"] for c in ir["parameter_reviews"][0]["candidates"]] == ["25 mm", "50 mm"]


def test_missing_requests_reach_both_a2_steps_as_unresolved():
    messages_seen = []

    def chat(messages, **kw):
        messages_seen.append(messages[-1]["content"])
        return "[]" if len(messages_seen) == 1 else "# 示意"

    A2Agent(SimpleNamespace(chat=chat)).run({"missing_items": ["工作深度未定位原文"]})
    assert len(messages_seen) == 2
    assert all("工作深度未定位原文" in msg for msg in messages_seen)


def test_dimension_mismatch_or_qualified_value_never_binds():
    for unit in ["Hz", "mm以上"]:
        ir, _ = _scheme([_case("阵元间距", 20, unit=unit)])
        assert ir["parameter_reviews"][0]["reason"] == "unverified"


def test_decimal_presentation_does_not_lose_exact_evidence():
    ir, _ = _scheme([_case("阵元间距", 20, text="阵元间距为20.0 mm。")])
    assert [p["value"] for p in ir["parameters"]] == [20]


@pytest.mark.parametrize("device", ["侧扫拖鱼（甲型）", None, "   "])
def test_design_subject_is_user_data_in_both_calls(device):
    calls = []

    def chat(messages, **kwargs):
        calls.append({m["role"]: m["content"] for m in messages})
        return "[]" if len(calls) == 1 else "# 方案"

    ir1 = {"retrieved_context": [dict(doc_id="X", location="p1", snippet="示例设备为声呐浮标。")]}
    if device is not None:
        ir1["device_type"] = device
    ir = A2Agent(SimpleNamespace(chat=chat)).run(ir1)
    assert len(calls) == 2
    if device and device.strip():
        assert ir["device_type"] == device
        assert all(device in msg["user"] and device not in msg["system"] for msg in calls)
    else:
        assert "device_type" not in ir
        assert all("当前设计对象" not in msg["user"] for msg in calls)


def test_explicit_hydrophone_count_feeds_di_without_changing_ir1():
    # _scheme 对整个输入做前后比对，IR1 应保留原始短语。
    goal = dict(dimension="阵元数量", value="16 个水听器阵元", explicit=True)
    ir, _ = _scheme([], [goal])
    params = {p["name"]: p for p in ir["parameters"]}
    count = params["阵元数"]
    assert (count["value"], count["unit"], count["source_ref"]) == (16, "个", "IR1.objectives")
    di = params["指向性指数 DI"]
    assert (di["source_type"], di["unit"]) == ("formula", "dB")
    assert di["value"] == pytest.approx(12.0412, abs=1e-4)


@pytest.mark.parametrize("value, extra", [
    ("约 16 个水听器阵元", {}),
    ("约 16 阵元", {}),
    ("约 16 个", {}),
    ("16 至 24 个水听器阵元", {}),
    ("16 个水听器阵元", {"unit": "mm"}),
    ("16 个水听器阵元", {"explicit": False}),
])
def test_ambiguous_or_inferred_count_stays_text_and_never_feeds_di(value, extra):
    goal = {"dimension": "阵元数", "value": value, "explicit": True, **extra}
    ir, _ = _scheme([], [goal])
    param, = ir["parameters"]
    assert (param["name"], param["value"], param["unit"]) == ("阵元数", value, extra.get("unit", "-"))


def test_conflicting_counts_keep_original_phrases_for_review():
    goals = [dict(dimension="阵元数量", value="16 个水听器阵元", explicit=True),
             dict(dimension="阵元数", value="24 个阵元", explicit=True)]
    ir, _ = _scheme([], goals)
    assert ir["parameters"] == []
    review, = ir["parameter_reviews"]
    assert review["reason"] == "conflict" and review["is_formula_input"] is True
    assert {(c["name"], c["value"], c["source_ref"]) for c in review["candidates"]} == {
        (g["dimension"], g["value"], "IR1.objectives") for g in goals
    }


def test_unverified_reviews_distinguish_formula_inputs_from_other_parameters():
    ir, _ = _scheme([_case("阵元间距", 20), _case("壳体直径", 30)], contexts=[])
    reviews = {r["name"]: r for r in ir["parameter_reviews"]}
    assert reviews["阵元间距"]["is_formula_input"] is True
    assert reviews["壳体直径"]["is_formula_input"] is False
    assert all(p["value"] is None for p in ir["parameters"])


def test_equivalent_count_phrases_and_numbers_do_not_conflict():
    goals = [dict(dimension="阵元数量", value="16 个水听器阵元", explicit=True),
             dict(dimension="阵元数", value=16, explicit=True)]
    ir, _ = _scheme([], goals)
    assert "parameter_reviews" not in ir
    assert [p["value"] for p in ir["parameters"] if p["source_type"] == "formula"] == [
        pytest.approx(12.0412, abs=1e-4)]


def test_compact_candidate_still_requires_a_source_match():
    for doc, expected in (("A", 20), ("B", None)):
        row = _case("阵元间距", 20, doc=doc)
        row.pop("source")
        result, _ = _scheme([row], contexts=[dict(doc_id="A", location="p1", snippet=row["quote"])])
        param = result["parameters"][0]
        assert param["value"] == expected
        if expected:
            assert param["source_type"] == "case"
        else:
            assert result["parameter_reviews"][0]["reason"] == "unverified"
            assert not any(r["source_type"] == "formula" for r in result["parameters"])


@pytest.mark.parametrize("answer", [
    '[{"name":"阵元间距","value":99},',
    json.dumps([_case("阵元间距", 20)] * 15 + [_case("阵元间距", 30)]),
    json.dumps([_case("阵元间距", 20), {"name":"阵元间距","value":None}]),
])
def test_bad_extraction_keeps_a_review_draft_and_does_not_pass_old_quotes_to_cad(answer):
    def chat(*args, **kwargs):
        return answer
    old = "阵元间距为99 mm。"
    result = A2Agent(SimpleNamespace(chat=chat)).run({
        "objectives": [dict(dimension="阵元数", value=16, explicit=True),
                       dict(dimension="工作深度", value="123 m", explicit=False)],
        "brief_notes": [dict(topic="设计需求", quote=old, start=0)],
        "retrieved_context": [dict(doc_id="D",location="p1",snippet="阵元间距为20 mm。")],
    })
    draft, split, appendix = result["design_document"].partition("\n\n## 检索摘录\n\n")
    assert split and old in appendix and "20 mm" in appendix
    assert "降级模式" in draft and "提取失败" in draft and "16" in draft
    assert "99" not in draft and "20 mm" not in draft and "123 m" not in draft
    assert not any(r["name"] == "阵元间距" for r in result["parameters"])
