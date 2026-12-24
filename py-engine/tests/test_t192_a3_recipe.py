# -*- coding: utf-8 -*-
"""T19.2 A3 配方分支测试（PHASE-019，契约=ADR-019 决策 1）。

run() 级全链 mock 照 test_t164_codegen_cache 形态：recipe 命中→零 LLM 确定性拼接、
缺参如实 raise（A-08/A-16）、缓存/fix 语义照旧（t164 教训语义不区分来源）；
kind=script 回归保护（分支不误入）。真链冒烟（db 种子+真实沙箱）在任务验证阶段执行。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agents.a3_cad.agent import A3Agent

_REPO = Path(__file__).resolve().parents[2]
RECIPE_SRC = (_REPO / "scripts" / "recipes" / "towfish_recipe.py").read_text(encoding="utf-8")

RECIPE_MATCH = {
    "ref_id": "towfish-recipe", "file": "towfish_recipe.py", "sha256": "c" * 64,
    "catalog_version": "ref-scripts@v1", "grade": "type_matched", "score": 0.9,
    "domain": "", "kind": "recipe",
}
STEP_REF = {"bucket": "step-models", "object_key": "s/a3/t/m.step", "sha256": "a" * 64}
SCRIPT_REF = {"bucket": "cad-scripts", "object_key": "s/a3/t/m.py", "sha256": "b" * 64}
INSPECTED = {"ok": True, "overall": {"bbox_mm": [10, 10, 10], "volume_mm3": 1.0,
                                     "part_count": 1}, "parts": [], "meta": {}}

# 覆盖配方 13 required 参数的 IR2 快照（name 按 name_match 精确——check_coverage 主路径）
IR2_PARAMS = [
    {"id": "P-01", "name": "主体半径", "value": 100.0},
    {"id": "P-02", "name": "主体耐压段长度", "value": 1200.0},
    {"id": "P-03", "name": "首锥长度", "value": 150.0},
    {"id": "P-04", "name": "首端小端半径", "value": 10.0},
    {"id": "P-05", "name": "尾锥长度", "value": 100.0},
    {"id": "P-06", "name": "尾端小端半径", "value": 15.0},
    {"id": "P-07", "name": "翼弦长", "value": 400.0},
    {"id": "P-08", "name": "单侧翼展", "value": 150.0},
    {"id": "P-09", "name": "翼厚", "value": 10.0},
    {"id": "P-10", "name": "拖曳环外半径", "value": 40.0},
    {"id": "P-11", "name": "拖曳环内半径", "value": 25.0},
    {"id": "P-12", "name": "拖曳环宽度", "value": 15.0},
    {"id": "P-13", "name": "拖曳环嵌入段长", "value": 20.0},
]


def _sb(ok: bool, error: str = "") -> dict[str, Any]:
    return {"ok": ok, "error": error, "step_files": ["/tmp/fake.step"] if ok else [],
            "workdir": Path("/tmp"), "auto_exported": ok}


def _patch_chain(monkeypatch, sandbox_results: list[dict], calls: dict) -> None:
    """缓存读写记录器 + sandbox 结果序列 + 其余全链 mock（照 t164 形态）。"""

    def _no_provider():
        raise RuntimeError("offline test：无供应商")

    monkeypatch.setattr("llm.adapter.active_provider", _no_provider)
    monkeypatch.setattr("cad_engine.validators.validate_chain",
                        lambda script, domain=None: (script, True, [], []))

    def fake_sandbox(code, time_limit_s=300):
        calls["sandbox_seq"].append(ok := sandbox_results.pop(0)["ok"] if sandbox_results else True)
        return _sb(ok, "" if ok else "gp_VectorWithNullMagnitude")

    monkeypatch.setattr("cad_engine.sandbox.run_in_subprocess", fake_sandbox)
    monkeypatch.setattr("agents.a3_cad.agent.inspect_step", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr("agents.a3_cad.agent._upload_artifacts",
                        lambda sid, step, script: (dict(STEP_REF), dict(SCRIPT_REF)))
    monkeypatch.setattr("storage.cache.codegen_cache_key", lambda *a, **k: "k")
    monkeypatch.setattr("storage.cache.get_json", lambda layer, key: None)
    monkeypatch.setattr("storage.cache.set_json",
                        lambda key, value, ttl_s: calls["set"].append(dict(value)) or True)


def _make_agent(calls: dict) -> A3Agent:
    agent = A3Agent(llm=SimpleNamespace(
        chat=lambda messages, **k: (calls.__setitem__("chat", calls["chat"] + 1) or "GEN")))
    agent._ref_service = SimpleNamespace(
        select_reference=lambda doc, device_type=None: (RECIPE_SRC, dict(RECIPE_MATCH)),
        last_reason="type_matched")
    agent._inspect_step = lambda path: dict(INSPECTED)  # type: ignore[method-assign]
    return agent


class TestA3RecipeBranch:
    def test_recipe_hit_no_llm_and_meta(self, monkeypatch):
        """命中 recipe：零 LLM、script=拼接产物、reference_used 契约、一次通过照缓存。"""
        calls = {"set": [], "chat": 0, "sandbox_seq": []}
        _patch_chain(monkeypatch, [_sb(True)], calls)
        agent = _make_agent(calls)
        ir3 = agent.run("s", {"parameters": IR2_PARAMS, "design_document": "侧扫拖鱼"})
        assert calls["chat"] == 0  # 配方分支零 LLM（ADR-019 核心）
        assert "result = build(_params)" in ir3["cadquery_script"]
        assert "PARAM_SCHEMA" in ir3["cadquery_script"]  # 配方源在前、runner 尾段在后
        ru = ir3["reference_used"]
        assert ru["used"] is True
        assert ru["generation_source"] == "deterministic_recipe"
        assert ru["ref_id"] == "towfish-recipe"
        assert ru["match_grade"] == "type_matched"
        assert ru["catalog_version"] == "ref-scripts@v1"
        assert "prompt_version" not in ru  # 无 prompt 参与，A-16 不造值
        assert len(calls["set"]) == 1  # 首轮一次通过照写缓存（T16.4 语义不区分来源）
        assert calls["set"][0]["gen_meta"]["generation_source"] == "deterministic_recipe"

    def test_missing_param_raises_honest(self, monkeypatch):
        """缺参 → RuntimeError 带缺失清单（绝不猜值），不进沙箱、不写缓存、不调 LLM。"""
        calls = {"set": [], "chat": 0, "sandbox_seq": []}
        _patch_chain(monkeypatch, [], calls)
        agent = _make_agent(calls)
        short = [p for p in IR2_PARAMS if p["name"] != "主体半径"]
        with pytest.raises(RuntimeError, match="主体半径"):
            agent.run("s", {"parameters": short, "design_document": "侧扫拖鱼"})
        assert calls["sandbox_seq"] == []
        assert calls["set"] == []
        assert calls["chat"] == 0

    def test_recipe_failure_never_uses_llm_or_cache(self, monkeypatch):
        """确定性配方失败即停，不能擅自用模型重写人工选定的配方。"""
        calls = {"set": [], "chat": 0, "sandbox_seq": []}
        _patch_chain(monkeypatch, [_sb(False), _sb(True)], calls)
        agent = _make_agent(calls)
        with pytest.raises(RuntimeError, match="gp_VectorWithNullMagnitude"):
            agent.run("s", {"parameters": IR2_PARAMS, "design_document": "侧扫拖鱼"})
        assert calls["chat"] == 0
        assert calls["sandbox_seq"] == [False]
        assert calls["set"] == []

    def test_script_kind_goes_llm(self, monkeypatch):
        """kind=script 不进配方分支——回归保护（script 注入路径行为不变）。"""
        calls = {"set": [], "chat": 0, "sandbox_seq": []}
        _patch_chain(monkeypatch, [_sb(True)], calls)
        agent = _make_agent(calls)
        agent._ref_service = SimpleNamespace(
            select_reference=lambda doc, device_type=None: ("SCRIPT_SRC", {**RECIPE_MATCH, "kind": "script"}),
            last_reason="type_matched")
        ir3 = agent.run("s", {"parameters": [], "design_document": "d"})
        assert calls["chat"] == 1  # 走 LLM 生成
        assert ir3["cadquery_script"] == "GEN"
        assert ir3["reference_used"]["generation_source"] == "fresh_llm"
