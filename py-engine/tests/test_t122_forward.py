# -*- coding: utf-8 -*-
"""T12.2 单测：E1 正向参数更新（API 守卫/传播深度/回写语义）。存储层 monkeypatch，无真实 DB。"""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ADMIN = {"X-User-Id": "a", "X-User-Roles": "admin"}


@pytest.fixture()
def client():
    from api.main import app

    return TestClient(app)


@pytest.fixture()
def patched(monkeypatch):
    """API 依赖面全 fake：会话/IR2/派发/链深。"""
    from api import cad_agent as api_mod
    from storage import ir_store, cad_revision

    state = {
        "session": {"id": "s-1", "pipeline_status": "paused", "current_stage": "gate2"},
        "ir2": {"design_document": "# 方案", "parameters": [
            {"id": "P-001", "name": "缆长", "value": 100, "unit": "mm", "source_type": "estimated",
             "source_ref": "IR1.objectives", "derivation": "len=100 mm", "confidence": "medium", "trace_id": "t"},
        ]},
        "depth": 0,
        "dispatched": [],
        "invalidated": [],
        "saved": [],
    }
    monkeypatch.setattr(ir_store, "get_session", lambda sid: state["session"])
    monkeypatch.setattr(ir_store, "get_latest_snapshot",
                        lambda sid, t: state["ir2"] if t == "IR2" else None)
    def commit(sid, v2, v3, content, user, changes):
        assert (v2, v3) == (1, 1)
        state["invalidated"] = ["IR3", "IR4", "IR5"]
        state["dispatched"].append(("a3", sid))
        state["saved"].append(("IR2", content))
        return 2, state["invalidated"]
    monkeypatch.setattr(cad_revision, "commit_parameters", commit)
    return state


def test_update_happy_path(client, patched):
    r = client.post("/api/v1/cad-agent/sessions/s-1/parameters/P-001/update", headers=ADMIN,
                    json={"expected_ir2_version": 1, "expected_ir3_version": 1, "value": 140, "reason": "任务书修订"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ir2_version"] == 2 and body["depth"] == 1 and body["a3_redispatched"] is True
    assert patched["invalidated"] == ["IR3", "IR4", "IR5"]  # 定向失效含 IR3（正向特有）
    assert patched["dispatched"] == [("a3", "s-1")]
    new_ir2 = patched["saved"][-1][1]
    param = new_ir2["parameters"][0]
    assert param["value"] == 140
    assert "len=140" in param["derivation"] and "len=100" not in param["derivation"]
    assert "修订记录（E1 正向参数更新）" in new_ir2["design_document"]


def test_update_requires_gate2_pause(client, patched, monkeypatch):
    patched["session"] = {"id": "s-1", "pipeline_status": "completed", "current_stage": "A5"}
    r = client.post("/api/v1/cad-agent/sessions/s-1/parameters/P-001/update", headers=ADMIN,
                    json={"expected_ir2_version": 1, "expected_ir3_version": 1, "value": 140})
    assert r.status_code == 409 and "审阅关②" in r.json()["detail"]
    patched["session"] = {"id": "s-1", "pipeline_status": "paused", "current_stage": "gate1"}
    r = client.post("/api/v1/cad-agent/sessions/s-1/parameters/P-001/update", headers=ADMIN,
                    json={"expected_ir2_version": 1, "expected_ir3_version": 1, "value": 140})
    assert r.status_code == 409


def test_update_param_missing_and_bad_value(client, patched):
    r = client.post("/api/v1/cad-agent/sessions/s-1/parameters/P-999/update", headers=ADMIN,
                    json={"expected_ir2_version": 1, "expected_ir3_version": 1, "value": 140})
    assert r.status_code == 404
    r = client.post("/api/v1/cad-agent/sessions/s-1/parameters/P-001/update", headers=ADMIN,
                    json={"expected_ir2_version": 1, "expected_ir3_version": 1, "value": -5})
    assert r.status_code == 400


def test_depth_cap_distinguishes_manual_roots_and_recursive_steps():
    from storage.param_update_store import next_depth_or_raise

    assert [next_depth_or_raise() for _ in range(5)] == [1] * 5
    assert next_depth_or_raise(parent_depth=2) == 3
    with pytest.raises(ValueError, match="最大传播深度"):
        next_depth_or_raise(parent_depth=3)
