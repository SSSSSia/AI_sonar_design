# -*- coding: utf-8 -*-
"""T19.7b 配方 @obj 会话绑定声明测试（PHASE-019，ADR-019 决策 1×T15.2 集成）。

- check_coverage_full：id_map 会话参数 id 绑定（name 命中/id 兜底/optional default 不入 map）
- emit_object_declarations：全绑定对象生成声明行（会话 id+dim）；部分绑定对象如实省略；
  无 OBJECTS → None（A-16）
- agent 配方分支：runner 含会话 id 的 @obj 行（声明制身份映射取代 legacy 近似）
- 真沙箱：带声明 runner 可执行 + parse_object_declarations 解析出全部对象
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agents.a3_cad.agent import A3Agent
from agents.a3_cad.identity import parse_object_declarations
from cad_engine import recipe

_REPO = Path(__file__).resolve().parents[2]
RECIPE_SRC = (_REPO / "scripts" / "recipes" / "towfish_recipe.py").read_text(encoding="utf-8")

RECIPE_MATCH = {
    "ref_id": "towfish-recipe", "file": "towfish_recipe.py", "sha256": "c" * 64,
    "catalog_version": "ref-scripts@v1", "grade": "exact_type", "score": 0.9,
    "domain": "", "kind": "recipe",
}
STEP_REF = {"bucket": "step-models", "object_key": "s/a3/t/m.step", "sha256": "a" * 64}
SCRIPT_REF = {"bucket": "cad-scripts", "object_key": "s/a3/t/m.py", "sha256": "b" * 64}
INSPECTED = {"ok": True, "overall": {"bbox_mm": [10, 10, 10], "volume_mm3": 1.0,
                                     "part_count": 1}, "parts": [], "meta": {}}


def _ir2_params(ids: dict[str, str]) -> list[dict]:
    """ids: name→(pid, value) 形态展开为 IR2 参数快照。"""
    return [{"id": pid, "name": name, "value": value} for name, (pid, value) in ids.items()]


FULL_BINDING = {
    "主体半径": ("P-001", 100.0), "主体耐压段长度": ("P-002", 1200.0),
    "首锥长度": ("P-003", 150.0), "首端小端半径": ("P-004", 10.0),
    "尾锥长度": ("P-005", 100.0), "尾端小端半径": ("P-006", 15.0),
    "翼弦长": ("P-007", 400.0), "单侧翼展": ("P-008", 150.0), "翼厚": ("P-009", 10.0),
    "拖曳环外半径": ("P-010", 40.0), "拖曳环内半径": ("P-011", 25.0),
    "拖曳环宽度": ("P-012", 15.0), "拖曳环嵌入段长": ("P-013", 20.0),
}


class TestCheckCoverageFull:
    def test_id_map_binds_session_ids(self):
        schema, _samples = recipe.parse_recipe(RECIPE_SRC)
        params = [{"id": pid, "name": name, "value": v} for name, (pid, v) in FULL_BINDING.items()]
        bound, missing, id_map = recipe.check_coverage_full(schema, params)
        assert missing == []
        assert id_map["body_radius"] == "P-001"
        assert id_map["ring_embed_length"] == "P-013"
        assert len(id_map) == 13

    def test_optional_default_not_in_id_map(self):
        """optional 走声明 default（无会话参数）→ 不入 id_map（如实：无会话绑定）。"""
        schema, _s = recipe.parse_recipe(RECIPE_SRC)
        one = [e for e in schema["required"] if e["id"] == "body_radius"]
        slim = {**schema, "required": one, "optional": [
            {**e, "default": 9.0} for e in schema["required"] if e["id"] != "body_radius"]}
        bound, missing, id_map = recipe.check_coverage_full(slim, [
            {"id": "P-01", "name": "主体半径", "value": 100.0}])
        assert bound["body_radius"] == 100.0
        assert "body_length" in bound and "body_length" not in id_map  # default 无会话绑定


class TestEmitObjectDeclarations:
    def test_full_binding_emits_session_ids(self):
        schema, _s = recipe.parse_recipe(RECIPE_SRC)
        params = [{"id": pid, "name": name, "value": v} for name, (pid, v) in FULL_BINDING.items()]
        _b, _m, id_map = recipe.check_coverage_full(schema, params)
        decls = recipe.emit_object_declarations(schema, id_map)
        assert decls is not None
        assert "# @obj drag_ring role=drag_ring params=P-010:diameter," in decls
        assert "P-013:other" in decls
        objs = parse_object_declarations(decls)
        assert len(objs) == 5  # T15.2 解析器往返

    def test_partial_binding_omits_object(self):
        schema, _s = recipe.parse_recipe(RECIPE_SRC)
        id_map = {"ring_outer_radius": "P-010"}  # drag_ring 仅 1/4 绑定
        decls = recipe.emit_object_declarations(schema, id_map)
        assert decls is None or "drag_ring" not in decls  # 部分绑定整对象省略

    def test_no_objects_none(self):
        mini = ("PARAM_SCHEMA = {'required': [{'id': 'a', 'name_match': 'A'}]}\n"
                "def build(params):\n    return params\n")
        schema, _s = recipe.parse_recipe(mini)
        assert recipe.emit_object_declarations(schema, {"a": "P-1"}) is None


class TestAgentRecipeObjBinding:
    def test_runner_contains_session_bound_obj(self, monkeypatch):
        calls = {"set": []}
        monkeypatch.setattr("llm.adapter.active_provider",
                            lambda: (_ for _ in ()).throw(RuntimeError("offline")))
        monkeypatch.setattr("cad_engine.validators.validate_chain",
                            lambda script, domain=None: (script, True, [], []))
        monkeypatch.setattr("cad_engine.sandbox.run_in_subprocess",
                            lambda code, time_limit_s=300: {
                                "ok": True, "error": "", "auto_exported": True,
                                "step_files": ["/tmp/f.step"], "workdir": Path("/tmp")})
        monkeypatch.setattr("agents.a3_cad.agent.inspect_step", lambda *a, **kw: {"ok": True})
        monkeypatch.setattr("agents.a3_cad.agent._upload_artifacts",
                            lambda sid, step, script: (dict(STEP_REF), dict(SCRIPT_REF)))
        monkeypatch.setattr("storage.cache.codegen_cache_key", lambda *a, **k: "k")
        monkeypatch.setattr("storage.cache.get_json", lambda *a, **k: None)
        monkeypatch.setattr("storage.cache.set_json",
                            lambda k, v, t: calls["set"].append(dict(v)) or True)
        params = [{"id": pid, "name": name, "value": v} for name, (pid, v) in FULL_BINDING.items()]
        agent = A3Agent(llm=SimpleNamespace(chat=lambda m, **k: "x"))
        agent._ref_service = SimpleNamespace(
            select_reference=lambda doc, device_type=None: (RECIPE_SRC, dict(RECIPE_MATCH)),
            last_reason="type_matched")
        agent._inspect_step = lambda path: dict(INSPECTED)  # type: ignore[method-assign]
        ir3 = agent.run("sess-t197b", {"parameters": params, "design_document": "拖鱼"})
        script = ir3["cadquery_script"]
        assert "# @obj drag_ring role=drag_ring params=P-010:diameter" in script
        assert "# @obj hull role=pressure_hull params=P-001:diameter,P-002:length" in script
        objs = parse_object_declarations(script)
        assert {o["object_id"] for o in objs} >= {"hull", "drag_ring"}


class TestRealSandboxWithDecls:
    def test_declared_runner_runs(self):
        """真沙箱：带声明 runner 可执行（注释不参与 OCCT 构造）+ T15.2 解析往返。"""
        source, schema, _samples = recipe.load_recipe_from_src(None) if False else (None, None, None)
        source = RECIPE_SRC
        schema, _s = recipe.parse_recipe(source)
        bound, missing, id_map = recipe.check_coverage_full(schema, [
            {"id": pid, "name": name, "value": v} for name, (pid, v) in FULL_BINDING.items()])
        assert missing == []
        decls = recipe.emit_object_declarations(schema, id_map)
        src = recipe.build_runner_source(source, bound, decls=decls)
        from cad_engine.sandbox import run_in_subprocess

        r = run_in_subprocess(src, time_limit_s=180)
        assert r["ok"], r["error"]
        objs = parse_object_declarations(src)
        assert len(objs) == 5
