"""拖鱼配方的声明、解析面和 A4 复核。归档 STEP 存在时另做离线真件回放。"""
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from agents.a3_cad.agent import A3Agent
from agents.a4_validation.agent import A4Agent
from cad_engine import recipe

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "scripts/recipes/towfish_recipe.py"
SOURCE = SRC.read_text(encoding="utf8")
SCHEMA, _ = recipe.parse_recipe(SOURCE)
META = {"generation_source": "deterministic_recipe",
        "ref": {"ref_id": SCHEMA["ref_id"], "grade": "exact_type", "file": SRC.name,
                "sha256": hashlib.sha256(SRC.read_bytes()).hexdigest(), "kind": "recipe"}}
STEP_REF = {"bucket": "step-models", "object_key": "offline/towfish.step"}
FACES = [{"x0": 0, "x1": 1200, "radius": 100, "inner": False},
         {"x0": -95, "x1": -70.5, "radius": 40, "inner": False},
         {"x0": -95, "x1": -88, "radius": 25, "inner": True}]
PLANES = [[1350, 1350, -10, 10, -10, 10], [-100, -100, -15, 15, -15, 15],
          [520, 920, -150, -150, -5, 5], [520, 920, 150, 150, -5, 5]]
DISCS = [{"x": 1350, "radius": 10}, {"x": -100, "radius": 15}]


def _runner(ir2):
    bound, missing, ids = recipe.check_coverage_full(SCHEMA, ir2["parameters"])
    assert not missing
    return recipe.build_runner_source(SOURCE, bound, decls=recipe.emit_object_declarations(SCHEMA, ids))


@pytest.fixture
def scheme():
    return {"parameters": [{"id": f"P-{i:03d}", "name": e["name_match"], "unit": e["unit"],
                            "value": e["default"]} for i, e in enumerate(SCHEMA["required"], 1)]}


def _simulate(scheme, *, faces=FACES, planes=PLANES, discs=DISCS, meta=META, script=None):
    # 网格片段宽度碰巧与输入一致，不能据此绑定部件。
    agent = A3Agent()
    agent._inspect_step = lambda _: {
        "ok": True, "overall": {"part_count": 1, "volume_mm3": 1.0, "bbox_mm": [1450, 300, 200]},
        "parts": [{"index": 1, "bbox_mm": [15, 20, 140], "volume_mm3": 1.0, "center_mm": [0, 0, 0]}],
        "axial_cylinders": faces, "plane_bounds": planes, "axial_discs": discs,
    }
    return agent._build_ir3(script or _runner(scheme), STEP_REF, {}, scheme, "unused", 0, meta)


def _values(ir3):
    return {item["param_id"]: item["measured_mm"] for obj in ir3["param_mapping"]["objects"]
            for item in obj["params"]}


def test_preserves_declarations_and_unverified_dimensions(scheme):
    ir3 = _simulate(scheme)
    mapping = ir3["param_mapping"]
    assert mapping["identity_basis"] == "declared_objects"
    assert [o["object_id"] for o in mapping["objects"]] == [o["name"] for o in SCHEMA["objects"]]
    assert all(o["feature_id"] is None for o in mapping["objects"])
    assert ir3["features"][0]["linked_param_id"] is None
    values = _values(ir3)
    assert values == {p["id"]: p["value"] if i < 11 else None
                      for i, p in enumerate(scheme["parameters"])}


@pytest.mark.parametrize("faces", [[], FACES[:2], FACES + FACES[:1],
                                   [*FACES[:2], {**FACES[2], "radius": 40}],
                                   [*FACES[:2], {**FACES[2], "x0": -94}],
                                   [*FACES[:2], {**FACES[2], "x1": float("nan")}]])
def test_unrecognized_topology_never_falls_back_to_mesh(scheme, faces):
    ir3 = _simulate(scheme, faces=faces)
    assert set(_values(ir3).values()) == {None}
    assert all(o["status"] == "unmatched" for o in ir3["param_mapping"]["objects"])
    assert len(A4Agent._check_semantic_mapping(scheme, ir3)) == 5


def test_missing_or_ambiguous_discs_do_not_supply_radii(scheme):
    vals = _values(_simulate(scheme, discs=[DISCS[0], DISCS[0]]))
    assert vals["P-004"] is None and vals["P-006"] is None
    assert vals["P-003"] == 150 and vals["P-005"] == 100
    vals = _values(_simulate(scheme, planes=PLANES + PLANES[:1]))
    assert all(vals[f"P-{i:03d}"] is None for i in range(3, 7))


def test_single_wing_face_keeps_wing_dimensions_unknown(scheme):
    vals = _values(_simulate(scheme, planes=PLANES[0:3]))
    assert vals["P-003"] == 150
    assert all(vals[f"P-{i:03d}"] is None for i in (7, 8, 9))


def test_no_declared_role_can_borrow_measurements_from_another(scheme):
    script = _runner(scheme).replace("role=pressure_hull", "role=drag_ring")
    vals = _values(_simulate(scheme, script=script))
    assert vals["P-001"] is None and vals["P-002"] is None and vals["P-010"] == 40


def test_recipe_without_declarations_uses_legacy_mapping(scheme, monkeypatch):
    monkeypatch.setattr("agents.a3_cad.agent.A3_LEGACY_MAPPING", True)
    legacy_meta = {**META, "ref": {**META["ref"], "ref_id": "towfish_recipe"}}
    ir3 = _simulate(scheme, script="# old recipe", meta=legacy_meta)
    assert ir3["param_mapping"]["identity_basis"] == "geometry_candidates"
    assert _values(ir3) == _values(_simulate(scheme))
    assert _values(_simulate(scheme, faces=[], script="# old recipe")) == dict.fromkeys(_values(ir3))


@pytest.mark.parametrize("script", [None, "# old recipe"])
@pytest.mark.parametrize("loaded_from_db", [False, True])
def test_recipe_coverage_always_includes_hidden_dimensions(scheme, monkeypatch, script, loaded_from_db):
    from solver import standards

    monkeypatch.setattr("agents.a3_cad.agent.A3_LEGACY_MAPPING", True)
    rules = [standards.StandardSpec("T", "半径为正", "主体半径", "value > 0")]
    monkeypatch.setattr(standards, "REGISTRY_STANDARDS", [] if loaded_from_db else rules)
    monkeypatch.setattr(standards, "load_enabled_standards", lambda: rules if loaded_from_db else [])
    ir3 = _simulate(scheme, script=script)
    result = A4Agent().run(scheme, ir3)
    assert result["overall"] == "incomplete" and result["csr"] == 100
    assert result["coverage"] == {"checked": 12, "applicable": 14, "ratio": 85.71}
    summary, = [i for i in result["issues"] if i["constraint_id"] == "CHK-RECIPE-COVERAGE"]
    assert "11/13" in summary["message"] and "84.62%" in summary["message"]
    assert summary["related_params"] == ["P-012", "P-013"]
    monkeypatch.setattr(standards, "REGISTRY_STANDARDS", [])
    monkeypatch.setattr(standards, "load_enabled_standards", lambda: [])
    assert A4Agent().run(scheme, ir3)["coverage"] == {"checked": 11, "applicable": 13, "ratio": 84.62}
    ir3["reference_used"]["generation_source"] = "fresh_llm"
    if script:
        assert A4Agent().run(scheme, ir3)["coverage"]["applicable"] == 11


def test_missing_inputs_are_not_estimates_or_literature_values(scheme, monkeypatch):
    monkeypatch.setattr("solver.standards.load_enabled_standards", lambda: [])
    ir3 = _simulate(scheme)
    scheme["parameters"].extend([
        {"id": "P-014", "name": "供电方式", "value": None, "source_type": "estimated",
         "source_ref": "A2/llm-proposal", "usage_state": "missing"},
        {"id": "P-015", "name": "连接方式", "value": None, "source_type": "estimated",
         "source_ref": "A2/llm-proposal", "usage_state": "missing"},
        {"id": "P-016", "name": "估算重量", "value": 10, "source_type": "estimated",
         "source_ref": "A2/llm-proposal"},
    ])
    scheme["parameter_reviews"] = [
        {"name": "供电方式", "reason": "unverified", "candidates": [{"value": "未明确"}]},
        {"name": "连接方式", "reason": "unverified",
         "candidates": [{"value": "卸扣", "source_ref": "资料#4", "quote": "经卸扣连接"}]},
    ]
    issues = A4Agent().run(scheme, ir3)["issues"]
    reviews = [i["message"] for i in issues if i["constraint_id"] == "CHK-PARAM-REVIEW"]
    assert "缺少设计条件" in reviews[0] and "文献" not in reviews[0]
    assert "文献候选值" in reviews[1]
    summary, = [i for i in issues if i["constraint_id"] == "CHK-EST-UNVERIFIED"]
    assert summary["related_params"] == ["P-016"] and "估算参数 1 项" in summary["message"]


def test_unrelated_recipe_and_generated_scripts_keep_normal_mapping(scheme):
    other = {**META, "ref": {**META["ref"], "file": "other.py"}}
    normal = _simulate(scheme, meta=other)
    assert normal["param_mapping"] == _simulate(scheme, meta={**META, "generation_source": "fresh_llm"})["param_mapping"]
    assert _values(normal)["P-001"] != 100


def test_saved_towfish_step_to_a4(tmp_path, monkeypatch):
    """历史快照只读。实际 STEP 测量经独立进程，A4 不访问业务库。"""
    folder = ROOT / "output/agent-graphrag/cad-replay"
    if not (folder / "check.json").is_file():
        pytest.skip("未安装本地拖鱼回放材料")
    archive = json.loads((folder / "check.json").read_text(encoding="utf8"))
    step, scheme = folder / "towfish.step", folder.parent / "towfish-scoped-delivery.json"
    for file, field in ((step, "step_sha256"), (scheme, "input_sha256")):
        assert hashlib.sha256(file.read_bytes()).hexdigest() == archive[field]
    assert hashlib.sha256(SRC.read_bytes()).hexdigest() == archive["recipe_sha256"]
    ir2 = json.loads(scheme.read_text(encoding="utf8"))["ir2"]
    temp = tmp_path / "copy.step"
    temp.write_bytes(step.read_bytes())
    monkeypatch.setattr("solver.standards.load_enabled_standards", lambda: [])
    monkeypatch.setattr("agents.a3_cad.agent.CAD_INSPECT_TIMEOUT_S", 90)
    ir3 = A3Agent()._build_ir3(_runner(ir2), STEP_REF, {}, ir2, str(temp), 0, META)
    assert ir3["geometry_summary"]["bbox_mm"] == pytest.approx([1450, 300, 200], abs=0.001)
    result = A4Agent().run(ir2, ir3)
    assert result["overall"] == "incomplete"
    assert result["coverage"]["checked"] == 11 and result["coverage"]["applicable"] == 13
    pending = {pid for item in result["issues"] if item["severity"] == "unverified"
               and item["constraint_id"].startswith("CHK-SEM-") for pid in item["related_params"]}
    assert pending == {p["id"] for p in ir2["parameters"] if p["name"] in ("拖曳环宽度", "拖曳环嵌入段长")}
    assert sum("熔合" in i["message"] and "人工复核" in i["message"] for i in result["issues"]) == 2
    assert sum(i["constraint_id"] == "CHK-PARAM-REVIEW" for i in result["issues"]) == len(ir2["parameter_reviews"])
    changed = deepcopy(ir2)
    for p in changed["parameters"]:
        if p["name"] in ("主体半径", "尾锥长度"):
            p["value"] = 110.0 if p["name"] == "主体半径" else 115.0
    negative = A4Agent().run(changed, ir3)
    violations = [i for i in negative["issues"] if i["severity"] == "error"]
    assert negative["overall"] == "fail" and len(violations) == 2
    assert {pid for i in violations for pid in i["related_params"]} == {
        p["id"] for p in ir2["parameters"] if p["name"] in ("主体半径", "尾锥长度")}
    print("STEP", ir3["geometry_summary"]["bbox_mm"], "A4", result["overall"], result["coverage"],
          "unverified", sorted(pending), "injected violations", len(violations))
