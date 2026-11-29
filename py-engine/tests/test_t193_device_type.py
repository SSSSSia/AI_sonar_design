# -*- coding: utf-8 -*-
"""T19.3 device_type 契约与透传测试（PHASE-019，ADR-019 决策 2）。

- A1 初判抽取：LLM 输出带 device_type → IR1 带；不带→省略（A-16）；降级路径省略
- A2 权威继承：IR1 带 → IR2 带；IR1 不带 → IR2 省略（纯透传不重判）
- recipe-coverage 端点三态：命中+覆盖 / 命中+缺参 / 无命中（storage 全 mock 照 t161 形态）
- 契约形态（schema 合法/非法）详见 test_ir_contracts.py（同 commit）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from api.ref_scripts import RecipeCoverageRequest, preview_recipe_coverage
from storage import object_store, ref_store

_REPO = Path(__file__).resolve().parents[2]
RECIPE_SRC = (_REPO / "scripts" / "recipes" / "towfish_recipe.py").read_text(encoding="utf-8")

PLAN_WITH_DT = {
    "objectives": [{"dimension": "类型", "value": "侧扫拖鱼", "explicit": True}],
    "missing_items": ["频段未明确"],
    "sub_queries": ["拖鱼总体结构", "拖鱼尺寸参数", "拖鱼材料", "拖鱼部署方式"],
    "device_type": "侧扫声呐拖鱼",
}
PLAN_NO_DT = {k: v for k, v in PLAN_WITH_DT.items() if k != "device_type"}


def _llm(payload: dict | Exception):
    class L:
        def chat(self, messages, **kwargs):
            if isinstance(payload, Exception):
                raise payload
            return json.dumps(payload, ensure_ascii=False)

    return L()


def _kb_ok():
    def _fn(queries):
        return [SimpleNamespace(content=f"知识 {q}", refs=[{"doc_id": "D-1", "location": "p1"}])
                for q in queries]

    return _fn


IR1_WITH_DT = {
    "objectives": [{"dimension": "类型", "value": "侧扫拖鱼", "explicit": True}],
    "missing_items": [],
    "sub_queries": ["q1", "q2", "q3", "q4"],
    "retrieved_context": [],
    "device_type": "侧扫声呐拖鱼",
}
IR1_NO_DT = {k: v for k, v in IR1_WITH_DT.items() if k != "device_type"}


class TestA1DeviceType:
    def test_llm_reports_type_ir1_carries(self):
        agent = A1Agent(llm=_llm(PLAN_WITH_DT), kb_batch=_kb_ok())
        ir1 = agent.run({"raw_text": "设计一个侧扫声呐拖鱼"})
        assert ir1["device_type"] == "侧扫声呐拖鱼"

    def test_llm_no_type_omitted_a16(self):
        agent = A1Agent(llm=_llm(PLAN_NO_DT), kb_batch=_kb_ok())
        ir1 = agent.run({"raw_text": "设计一个水下设备"})
        assert "device_type" not in ir1  # 未判出省略（A-16 旧快照形态）

    def test_fallback_omits_device_type(self):
        agent = A1Agent(llm=_llm(RuntimeError("llm down")), kb_batch=_kb_ok())
        ir1 = agent.run({"raw_text": "需求"})
        assert "device_type" not in ir1  # 降级路径无 LLM 判定——省略


class TestA2Inheritance:
    def test_ir1_type_inherited_to_ir2(self):
        ir2 = A2Agent(llm=SimpleNamespace(chat=lambda m, **k: "# 文档\n正文")).run(IR1_WITH_DT)
        assert ir2["device_type"] == "侧扫声呐拖鱼"  # 权威继承

    def test_ir1_without_type_ir2_omits(self):
        ir2 = A2Agent(llm=SimpleNamespace(chat=lambda m, **k: "# 文档\n正文")).run(IR1_NO_DT)
        assert "device_type" not in ir2  # A-16 不造值


def _row(version: int = 1, kind: str = "recipe", content: str = RECIPE_SRC) -> dict:
    import hashlib
    import uuid as uuid_mod

    return {
        "id": str(uuid_mod.uuid4()), "ref_id": "towfish-recipe", "version": version,
        "file_name": "towfish_recipe.py", "title": "侧扫声呐拖鱼参数化配方",
        "description": "t193 端点测试", "domain": "", "domain_rules": None,
        "kind": kind, "sonar_types": ["侧扫声呐", "side scan sonar", "拖鱼"],
        "keywords": ["拖鱼"], "bucket": "ref-scripts",
        "object_key": f"towfish-recipe/v{version}/towfish_recipe.py",
        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "status": "active", "source_type": "manual_upload", "source_note": None,
        "created_by": "t193", "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }


PARAMS_COVERED = [
    {"id": f"P-{i:02d}", "name": n, "value": v}
    for i, (n, v) in enumerate([
        ("主体半径", 100.0), ("主体耐压段长度", 1200.0), ("首锥长度", 150.0),
        ("首端小端半径", 10.0), ("尾锥长度", 100.0), ("尾端小端半径", 15.0),
        ("翼弦长", 400.0), ("单侧翼展", 150.0), ("翼厚", 10.0),
        ("拖曳环外半径", 40.0), ("拖曳环内半径", 25.0), ("拖曳环宽度", 15.0),
        ("拖曳环嵌入段长", 20.0),
    ], start=1)
]


@pytest.fixture()
def _storage(monkeypatch):
    rows: list[dict] = []

    def fake_download(bucket: str, object_key: str) -> str:
        for r in rows:
            if r["bucket"] == bucket and r["object_key"] == object_key:
                return r["_content"]
        raise RuntimeError(f"object not found: {object_key}")

    monkeypatch.setattr(ref_store, "get_active_rows", lambda: list(rows))
    monkeypatch.setattr(object_store, "download_text", fake_download)
    return rows  # 测试内就地追加行


class TestRecipeCoverageEndpoint:
    def test_matched_and_covered(self, _storage):
        r = _row()
        r["_content"] = RECIPE_SRC
        _storage.append(r)
        out = preview_recipe_coverage(
            RecipeCoverageRequest(device_type="拖鱼", ir2_parameters=PARAMS_COVERED))
        assert out["matched"] is True and out["covered"] is True
        assert out["ref_id"] == "towfish-recipe"
        assert len(out["required"]) == 13 and out["missing"] == []

    def test_matched_but_missing_params(self, _storage):
        r = _row()
        r["_content"] = RECIPE_SRC
        _storage.append(r)
        out = preview_recipe_coverage(
            RecipeCoverageRequest(device_type="拖鱼", ir2_parameters=PARAMS_COVERED[:3]))
        assert out["matched"] is True and out["covered"] is False
        assert len(out["missing"]) == 10  # 13 required - 3 provided
        assert any("尾锥长度" in m for m in out["missing"])  # 未提供者进缺失清单

    def test_no_recipe_match(self, _storage):
        r = _row()
        r["_content"] = RECIPE_SRC
        r["sonar_types"] = ["声呐浮标"]
        _storage.append(r)
        out = preview_recipe_coverage(RecipeCoverageRequest(device_type="拖鱼"))
        assert out["matched"] is False and "如实" in out["reason"]
