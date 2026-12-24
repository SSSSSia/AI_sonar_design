from copy import deepcopy

import pytest

from agent_eval.metrics import fields, phrases, quantity, regression, score


@pytest.mark.parametrize("value,unit,ok", [
    ("1.5 米", "-", True), (1500, "mm", True), ("150 cm", "厘米", True),
    ("1.5米", "mm", False), ("1500", "-", False), (None, "mm", False),
    ("至多1500", "mm", False), ("1500–1600", "mm", False), (True, "mm", False),
])
def test_length(value, unit, ok):
    assert (quantity({"value":value, "unit":unit}, "mm") == 1500) is ok


def test_never_match_by_value_or_conflicting_repetition():
    expected = {"阵元数": [16, "个"]}
    row = dict(name="阵元数量", value="16 个", unit="-")
    aliases = {"阵元数":["阵元数量"]}
    assert fields([row], expected, {})["阵元数"] == "missing"
    assert fields([row], expected, aliases)["阵元数"] == "ok"
    assert fields([row, dict(row, name="阵元数", value=32)], expected, aliases)["阵元数"] == "conflict"


def test_document_coverage_and_failed_geometry_are_separate():
    assert phrases("保留布线与检修空间", ["走线|布线", "湿端"]) == ["布线", None]
    output = dict(geometry=dict(ok=False, within_tolerance=None), calls=[])
    assert not score(dict(stage="A3", bbox=[4,4,5]), output)["bounds"]
    assert "bounds" not in score(dict(stage="A3", bbox=None), output)


def test_detect_per_case_regression_even_if_another_case_improves():
    spec = dict(stage="A3", bbox=None)
    yes = dict(geometry=dict(ok=True), calls=[])
    no = dict(geometry=dict(ok=False), calls=[])
    ref = {"spec":{"a":spec,"b":spec}, "outputs":{"after":{"a":yes, "b":no}}}
    new = deepcopy(ref)
    new["outputs"]["after"] = {"a":no, "b":yes}
    assert regression(ref, new) == ["a/step"]
    new["spec"]["a"]["bbox"] = [1,2,3]
    with pytest.raises(ValueError):
        regression(ref, new)
