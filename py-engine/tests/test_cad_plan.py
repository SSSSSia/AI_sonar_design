"""建模策略离线回归。临时目录、伪游标与沙箱替身，不访问实际服务。"""

import json
from unittest.mock import MagicMock

import pytest
import yaml

import app_config
from agents.a3_cad.agent import A3Agent
from agents.a3_cad.geometry_link import length_params_mm
from api import ref_scripts
from cad_engine.reference import CodeSearchService
from fastapi import HTTPException
from ir_contract import IrContractError, validate_ir
from storage import ir_store


RECIPE = (
    "PARAM_SCHEMA={'required':[{'id':'len','name_match':'长度','unit':'mm','min':10,'max':200}]}\n"
    "def build(params): return None\n"
)
IR2 = {"design_document": "# 拖鱼", "device_type": "拖鱼", "parameters": []}


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(app_config, "REF_SOURCE", "file")
    rows = [{"id": "test", "file": "example.py", "kind": "recipe", "sonar_types": ["拖鱼"]},
            {"id": "hint", "file": "hint.py", "kind": "script", "sonar_types": ["拖鱼"]}]
    (tmp_path / "catalog.yaml").write_text(
        yaml.safe_dump({"version": "v1", "reference_files": rows}), encoding="utf-8")
    (tmp_path / "example.py").write_text(RECIPE, encoding="utf-8")
    (tmp_path / "hint.py").write_text("# 范例", encoding="utf-8")
    return CodeSearchService(tmp_path)


def _plan(catalog, idx=0):
    choice = catalog.plan_options("拖鱼")[idx]
    return {"mode": "manual", **{k: choice[k] for k in ("ref_id", "kind", "sha256", "catalog_version")}}


def test_auto_manual_and_no_template(catalog):
    assert catalog.resolve_plan(IR2)[1]["grade"] == "exact_type"
    manual = validate_ir("IR2", {**IR2, "cad_plan": _plan(catalog, 1)})
    code, match = catalog.resolve_plan(manual)
    assert code == "# 范例" and match["grade"] == "manual" and match["ref_id"] == "hint"
    disabled = validate_ir("IR2", {**IR2, "cad_plan": {"mode": "none"}})
    assert catalog.resolve_plan(disabled) == ("", None)
    assert catalog.last_reason == "manual_none"
    with pytest.raises(IrContractError):
        validate_ir("IR2", {**IR2, "cad_plan": {"mode": "manual"}})


def test_changed_disabled_and_wrong_device_never_fall_back_to_auto(catalog, tmp_path):
    manual = {**IR2, "cad_plan": _plan(catalog)}
    with pytest.raises(ValueError):
        catalog.resolve_plan({**manual, "device_type": "线列阵"})
    with pytest.raises(ValueError):
        catalog.resolve_plan({**IR2, "cad_plan": {**manual["cad_plan"], "catalog_version": "v2"}})
    (tmp_path / "example.py").write_text(RECIPE + "# v2", encoding="utf-8")
    with pytest.raises(ValueError):
        catalog.resolve_plan(manual)
    second = {**IR2, "cad_plan": _plan(catalog)}
    (tmp_path / "example.py").unlink()
    with pytest.raises(ValueError):
        catalog.resolve_plan(second)


def test_preflight_and_geometry_use_same_units(catalog):
    ir2 = {**IR2, "cad_plan": _plan(catalog)}
    assert ref_scripts._preview_plan(ir2, catalog)["missing"]
    ir2["parameters"] = [{"id": "P-001", "name": "长度", "value": "0.1 m", "unit": "-"}]
    detail = ref_scripts._preview_plan(ir2, catalog)
    assert detail["bound"] == {"len": 100} and detail["missing"] == []
    assert length_params_mm(ir2["parameters"])[0][1] == 100
    ir2["parameters"][0]["unit"] = "mm"
    assert ref_scripts._preview_plan(ir2, catalog)["missing"] and not length_params_mm(ir2["parameters"])
    ir2["parameters"][0]["value"] = 250
    assert ref_scripts._preview_plan(ir2, catalog)["missing"]


def test_a3_manual_recipe_no_provider_and_disabled_no_injection(catalog, monkeypatch):
    from test_t192_a3_recipe import _make_agent, _patch_chain, _sb

    calls = {"set": [], "chat": 0, "sandbox_seq": []}
    _patch_chain(monkeypatch, [_sb(True), _sb(True)], calls)
    agent = _make_agent(calls)
    agent._ref_service = catalog
    agent._llm = None
    p = {"id": "P-001", "name": "长度", "value": 50, "unit": "mm"}
    ir3 = agent.run("s", {**IR2, "cad_plan": _plan(catalog), "parameters": [p]})
    assert ir3["reference_used"]["match_grade"] == "manual"
    assert ir3["reference_used"]["generation_source"] == "deterministic_recipe"
    assert calls["chat"] == 0
    disabled = {**IR2, "cad_plan": {"mode": "none"}}
    with pytest.raises(RuntimeError):
        agent.run("s", disabled)
    agent = _make_agent(calls)
    agent._ref_service = catalog
    ir3 = agent.run("s", disabled)
    assert ir3["reference_used"] == {"used": False, "reason": "manual_none"}
    assert calls["chat"] == 1


def test_gate1_snapshot_append_idempotence_and_outdated_version(catalog, monkeypatch):
    db = MagicMock()
    cur = db.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    monkeypatch.setattr(ir_store, "_connect", db)
    monkeypatch.setattr(ref_scripts, "CodeSearchService", lambda: catalog)
    req = ref_scripts.PlanRequest(version=2, **_plan(catalog, 1))
    cur.fetchone.side_effect = [("paused", "gate1"), (2, dict(IR2), None)]
    assert ref_scripts.save_session_plan("s", req, user="u"*32)["version"] == 3
    sql, args = cur.execute.call_args.args
    assert "INSERT" in sql and args[1] == 3 and args[4] == "user"
    data = json.loads(args[3])
    assert data["cad_plan"] == _plan(catalog, 1)
    cur.reset_mock()
    cur.fetchone.side_effect = [("paused", "gate1"), (3, data, None)] * 2 + [("paused", "gate2")]
    same = ref_scripts.PlanRequest(version=3, **data["cad_plan"])
    assert ref_scripts.save_session_plan("s", same, user="u")["version"] == 3
    for attempt in (req, same):
        with pytest.raises(HTTPException) as exc:
            ref_scripts.save_session_plan("s", attempt, user="u")
        assert exc.value.status_code == 409
    assert all("INSERT" not in c.args[0] for c in cur.execute.call_args_list)
