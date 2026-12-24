"""独立复测三套项目内置配方。需要 CadQuery，使用本地 STEP 与内置规则。"""
import hashlib
import tempfile
from pathlib import Path

import pytest

from agents.a3_cad.agent import A3Agent
from agents.a3_cad.step_feedback import inspect_step
from agents.a4_validation.agent import A4Agent
from cad_engine import recipe, sandbox

RECIPE = Path(__file__).resolve().parents[2] / "scripts/recipes/towfish_recipe.py"


@pytest.mark.parametrize("name", ["default", "min", "max"])
def test_geometry_profiles(name, tmp_path, monkeypatch):
    pytest.importorskip("cadquery")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr("solver.standards.load_enabled_standards", lambda: [])
    monkeypatch.setattr("agents.a3_cad.agent.CAD_INSPECT_TIMEOUT_S", 90)
    source, schema, samples = recipe.load_recipe(RECIPE)
    item, = (s for s in samples if s["name"] == name)
    params = [{"name": e["name_match"], "id": f"P-{i:03d}", "unit": e["unit"],
               "source_ref": "IR1.objectives", "source_type": "estimated", "value": item["params"][e["id"]]}
              for i, e in enumerate(schema["required"], 1)]
    ir2 = {"parameters": params}
    bound, missing, ids = recipe.check_coverage_full(schema, params)
    assert not missing
    script = recipe.build_runner_source(source, bound, decls=recipe.emit_object_declarations(schema, ids))
    execution = sandbox.run_in_subprocess(script, time_limit_s=90)
    assert execution["ok"], execution["error"]
    step = Path(execution["step_files"][0])
    audit = inspect_step(step, params, "侧扫声呐拖鱼")
    assert audit["ok"] and audit["solid_count"] == 1, audit
    assert audit["bbox_mm"] == pytest.approx([item["expected_bbox_mm"][i] for i in "xyz"], abs=0.001)
    meta = {"generation_source": "deterministic_recipe",
            "ref": {"file": RECIPE.name, "ref_id": schema["ref_id"], "grade": "exact_type",
                    "sha256": hashlib.sha256(RECIPE.read_bytes()).hexdigest()}}
    ir3 = A3Agent()._build_ir3(script, {"bucket": "step-models", "object_key": step.name},
                               {}, ir2, str(step), 0, meta)
    ir4 = A4Agent().run(ir2, ir3)
    bbox = ir3["geometry_summary"]["bbox_mm"]
    assert bbox == pytest.approx([item["expected_bbox_mm"][i] for i in "xyz"], abs=0.001)
    assert ir4["overall"] == "incomplete"
    assert ir4["coverage"]["checked"] == 11 and ir4["coverage"]["applicable"] == 13
    masked = [i["related_params"] for i in ir4["issues"] if i["severity"] == "unverified"]
    assert masked == [["P-012"], ["P-013"]]
    print(name, "step bytes", step.stat().st_size, "bbox", bbox, "A4", ir4["overall"], ir4["coverage"])
