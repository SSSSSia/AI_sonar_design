# -*- coding: utf-8 -*-
"""T19.6 attempt 入键测试（PHASE-019，ADR-019 决策 5）。

- codegen_cache_key：attempt=0 与旧调用逐字节一致（关闭态回滚）；attempt>0 入材料且随序号递增
- agent.run 透传：attempt → codegen_cache_key(attempt=…)（run() 级 mock 照 t164 形态）
- ir_store.count_snapshots：真库计数含已失效行（与原生 COUNT(*) 对账；PG 不可达/无数据 skip）
"""
from __future__ import annotations

import sys
import uuid as uuid_mod
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents.a3_cad.agent import A3Agent
from storage import cache, ir_store

IR2 = {"design_document": "# 侧扫拖鱼", "parameters": []}
STEP_REF = {"bucket": "step-models", "object_key": "s/a3/t/m.step", "sha256": "a" * 64}
SCRIPT_REF = {"bucket": "cad-scripts", "object_key": "s/a3/t/m.py", "sha256": "b" * 64}
INSPECTED = {"ok": True, "overall": {"bbox_mm": [10, 10, 10], "volume_mm3": 1.0,
                                     "part_count": 1}, "parts": [], "meta": {}}


class TestCacheKeyAttempt:
    def test_attempt_zero_byte_identical(self):
        """attempt=0（首派缺省）与旧形态调用逐字节一致（关闭态回滚保证）。"""
        legacy = cache.codegen_cache_key(IR2, "p", "1.0:aaa", "3", "2")
        zero = cache.codegen_cache_key(IR2, "p", "1.0:aaa", "3", "2", attempt=0)
        assert legacy == zero

    def test_positive_attempt_changes_key_monotonically(self):
        k0 = cache.codegen_cache_key(IR2, "p", "1.0:aaa", "3", "2")
        k1 = cache.codegen_cache_key(IR2, "p", "1.0:aaa", "3", "2", attempt=1)
        k2 = cache.codegen_cache_key(IR2, "p", "1.0:aaa", "3", "2", attempt=2)
        assert k1 != k0 and k2 != k0 and k1 != k2  # 每次重派换键（必 miss）

    def test_attempt_preserves_codegen_key_prefix(self):
        """外层前缀不变。跨层采样隔离见 test_cad_resampling。"""
        k = cache.codegen_cache_key(IR2, attempt=7)
        assert k.startswith("cache:codegen:")


class TestAgentPassthrough:
    def test_run_passes_attempt_to_cache_key(self, monkeypatch):
        captured: dict[str, Any] = {}

        def fake_key(*a, **k):
            captured.update(k)
            return "k"

        monkeypatch.setattr("storage.cache.codegen_cache_key", fake_key)
        monkeypatch.setattr("storage.cache.get_json", lambda layer, key: None)
        monkeypatch.setattr("storage.cache.set_json", lambda *a, **k: None)
        monkeypatch.setattr("cad_engine.validators.validate_chain",
                            lambda script, domain=None: (script, True, [], []))
        monkeypatch.setattr("cad_engine.sandbox.run_in_subprocess",
                            lambda code, time_limit_s=300: {
                                "ok": True, "error": "", "auto_exported": True,
                                "step_files": ["/tmp/fake.step"], "workdir": Path("/tmp")})
        monkeypatch.setattr("agents.a3_cad.agent.inspect_step", lambda *a, **kw: {"ok": True})
        monkeypatch.setattr("agents.a3_cad.agent._upload_artifacts",
                            lambda sid, step, script: (dict(STEP_REF), dict(SCRIPT_REF)))

        def _no_provider():
            raise RuntimeError("offline test")

        monkeypatch.setattr("llm.adapter.active_provider", _no_provider)
        agent = A3Agent(llm=SimpleNamespace(chat=lambda m, **k: "x = 1\n"))
        agent._ref_service = SimpleNamespace(
            select_reference=lambda doc, device_type=None: (None, None),
            last_reason="no_catalog")
        agent._inspect_step = lambda path: dict(INSPECTED)  # type: ignore[method-assign]
        agent.run("sess-t196", dict(IR2), attempt=2)
        assert captured.get("attempt") == 2

    def test_run_default_attempt_none_material(self, monkeypatch):
        """缺省（首派）不携带 attempt 材料——键函数收到 attempt=0。"""
        captured: dict[str, Any] = {}

        def fake_key(*a, **k):
            captured.update(k)
            return "k"

        monkeypatch.setattr("storage.cache.codegen_cache_key", fake_key)
        monkeypatch.setattr("storage.cache.get_json", lambda layer, key: None)
        monkeypatch.setattr("storage.cache.set_json", lambda *a, **k: None)
        monkeypatch.setattr("cad_engine.validators.validate_chain",
                            lambda script, domain=None: (script, True, [], []))
        monkeypatch.setattr("cad_engine.sandbox.run_in_subprocess",
                            lambda code, time_limit_s=300: {
                                "ok": True, "error": "", "auto_exported": True,
                                "step_files": ["/tmp/fake.step"], "workdir": Path("/tmp")})
        monkeypatch.setattr("agents.a3_cad.agent.inspect_step", lambda *a, **kw: {"ok": True})
        monkeypatch.setattr("agents.a3_cad.agent._upload_artifacts",
                            lambda sid, step, script: (dict(STEP_REF), dict(SCRIPT_REF)))

        def _no_provider():
            raise RuntimeError("offline test")

        monkeypatch.setattr("llm.adapter.active_provider", _no_provider)
        agent = A3Agent(llm=SimpleNamespace(chat=lambda m, **k: "x = 1\n"))
        agent._ref_service = SimpleNamespace(
            select_reference=lambda doc, device_type=None: (None, None),
            last_reason="no_catalog")
        agent._inspect_step = lambda path: dict(INSPECTED)  # type: ignore[method-assign]
        agent.run("sess-t196", dict(IR2))
        assert captured.get("attempt") == 0


class TestCountSnapshotsRealDb:
    def test_matches_raw_sql_and_counts_invalidated(self):
        """真库对账：count_snapshots == 原生 COUNT(*)（含已失效行）。"""
        try:
            conn = ir_store._connect()
        except Exception as exc:  # noqa: BLE001 - PG 不可达跳过（全量套件有 env）
            pytest.skip(f"PG 不可达: {exc}")
        with conn:
            pass
        with ir_store._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT session_id, COUNT(*) AS n FROM ir_snapshots "
                "WHERE ir_type = 'IR3' GROUP BY session_id ORDER BY n DESC LIMIT 1")
            row = cur.fetchone()
        if row is None:
            pytest.skip("库内无 IR3 快照")
        sid = str(row[0])
        assert ir_store.count_snapshots(sid, "IR3") == int(row[1])

    def test_invalidated_rows_are_counted(self):
        """存在已失效 IR3 的会话：计数必须含失效行（>未失效数）——回声修复的核心语义。"""
        try:
            conn = ir_store._connect()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"PG 不可达: {exc}")
        with conn:
            pass
        with ir_store._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT session_id, COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE invalidated_at IS NULL) AS live "
                "FROM ir_snapshots WHERE ir_type = 'IR3' "
                "GROUP BY session_id HAVING COUNT(*) > COUNT(*) FILTER (WHERE invalidated_at IS NULL) "
                "ORDER BY total DESC LIMIT 1")
            row = cur.fetchone()
        if row is None:
            pytest.skip("库内无含失效 IR3 的会话")
        sid, total, live = str(row[0]), int(row[1]), int(row[2])
        counted = ir_store.count_snapshots(sid, "IR3")
        assert counted == total and counted > live  # 含失效（get_latest_version 会漏）

    def test_unknown_session_zero(self):
        assert ir_store.count_snapshots(str(uuid_mod.uuid4()), "IR3") == 0
