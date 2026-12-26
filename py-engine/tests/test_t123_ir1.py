# -*- coding: utf-8 -*-
"""T12.3 单测：IR1 人工核对修订（编辑窗口守卫/追加版本/事务内重派 A1）。本地内存库验证事务；不模拟 PG 的锁等待。"""

import json
import sqlite3
import sys
from contextlib import closing
from unittest.mock import Mock
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ADMIN = {"X-User-Id": "a", "X-User-Roles": "admin"}
URL = "/api/v1/cad/sessions/s-1/irs/IR1/revisions"
BODY = {
    "expected_ir1_version": 1,
    "expected_ir2_version": 1,
    "objectives": [{"dimension": "声阵规模", "value": 24, "explicit": True},
                   {"dimension": "工作深度", "value": "300 m", "explicit": True}],
    "missing_items": ["频段未明确"],
    "reason": "用户核对修订",
}


@pytest.fixture()
def client():
    from api.main import app

    return TestClient(app)


class _Cursor(sqlite3.Cursor):
    """保留生产 SQL，适配 psycopg 参数、jsonb 读取及 SQLite 缺失的行锁语法。"""

    def execute(self, sql, args=()):
        if "SELECT pipeline_status" in sql:
            assert "FOR UPDATE" in sql
            self.connection.execute("BEGIN IMMEDIATE")
        return super().execute(sql.replace("%s", "?").replace("FOR UPDATE", ""), args)

    def fetchone(self):
        row = super().fetchone()
        if row and self.description[-1][0] == "content":
            return row[0], json.loads(row[1])
        return row


class _Connection(sqlite3.Connection):
    def cursor(self):
        return closing(super().cursor(_Cursor))


@pytest.fixture()
def db(monkeypatch):
    from storage import ir_store
    from storage import task_outbox

    db = sqlite3.connect(":memory:", factory=_Connection, check_same_thread=False)
    db.executescript("""
        CREATE TABLE design_sessions (id TEXT PRIMARY KEY, pipeline_status TEXT, current_stage TEXT, updated_at TEXT);
        CREATE TABLE ir_snapshots (session_id TEXT, ir_type TEXT, version INTEGER, schema_version TEXT, content TEXT,
                                   created_by TEXT, invalidated_at TEXT, id TEXT DEFAULT (lower(hex(randomblob(16)))), UNIQUE(session_id, ir_type, version));
        INSERT INTO design_sessions VALUES ('s-1','paused','gate1',NULL);
        """)
    old = {"objectives": [{"dimension": "声阵规模", "value": 16, "explicit": False}],
           "missing_items": ["口径未给出"], "sub_queries": ["q1", "q2", "q3", "q4"], "retrieved_context": []}
    db.executemany("INSERT INTO ir_snapshots (session_id,ir_type,version,schema_version,content,created_by,invalidated_at) VALUES ('s-1',?,1,'v1',?,'worker',NULL)",
                   [(t, json.dumps(old) if t == "IR1" else json.dumps({"raw_text":"原始需求"}) if t=="IR0" else "{}") for t in ("IR0","IR1","IR2","IR3","IR4","IR5")])
    db.commit()
    monkeypatch.setattr(ir_store, "_connect", lambda: db)

    def observe_committed(cur, sid, stage, input_id):
        assert sid == "s-1" and db.in_transaction and stage == "A1"
        assert db.execute("SELECT id FROM ir_snapshots WHERE ir_type='IR0' AND invalidated_at IS NULL").fetchone() == (input_id,)
        assert _state(db) == ("running", "A1")
        assert not db.execute("SELECT 1 FROM ir_snapshots WHERE ir_type='IR2' AND invalidated_at IS NULL").fetchone()

    db.enqueue = Mock(side_effect=observe_committed)
    monkeypatch.setattr(task_outbox, "enqueue", db.enqueue)
    with closing(db):
        yield db


def _state(db):
    return db.execute("SELECT pipeline_status, current_stage FROM design_sessions").fetchone()


def _check_unchanged(db):
    db.enqueue.assert_not_called()
    assert db.execute("SELECT COUNT(*) FROM ir_snapshots WHERE invalidated_at IS NULL").fetchone()[0] == 6
    assert db.execute("SELECT COUNT(*) FROM ir_snapshots").fetchone()[0] == 6


def test_revise_once_after_commit(client, db):
    r = client.post(URL, headers=ADMIN, json=BODY)
    assert r.status_code == 200, r.text
    assert r.json() == dict(ir1_version=2, a1_queued=True, objectives=2,
                            invalidated=["IR1", "IR2", "IR3", "IR4", "IR5"])
    rows = db.execute("SELECT content, created_by FROM ir_snapshots WHERE ir_type='IR1' ORDER BY version").fetchall()
    assert json.loads(rows[0][0])["objectives"][0]["value"] == 16
    assert rows[1][1] == "user"
    assert json.loads(rows[1][0]) == {**json.loads(rows[0][0]), "objectives": BODY["objectives"],
                                      "missing_items": BODY["missing_items"]}
    assert client.post(URL, headers=ADMIN, json=BODY).status_code == 409
    db.enqueue.assert_called_once()


@pytest.mark.parametrize("status,stage", [("running", "A1"), ("paused", "gate2"), ("completed", "A5"),
                                          ("running", "A2"), ("running", "A3"), ("failed", "A2")])
def test_revise_window_guards(client, db, status, stage):
    with db:
        db.execute("UPDATE design_sessions SET pipeline_status=?, current_stage=?", (status, stage))
    assert client.post(URL, headers=ADMIN, json=BODY).status_code == 409
    _check_unchanged(db)


@pytest.mark.parametrize("field", ["expected_ir1_version", "expected_ir2_version"])
def test_revise_checks_both_versions(client, db, field):
    for value, code in [(2, 409), (None, 409), (True, 422), (0, 422), ("1", 422)]:
        assert client.post(URL, headers=ADMIN, json={**BODY, field: value}).status_code == code
    _check_unchanged(db)


def test_legacy_revision_cannot_be_replayed_after_new_gate(client, db):
    legacy = {k: v for k, v in BODY.items() if not k.startswith("expected_")}
    assert client.post(URL, headers=ADMIN, json=legacy).status_code == 200
    with db:
        db.execute("INSERT INTO ir_snapshots (session_id,ir_type,version,schema_version,content,created_by,invalidated_at) VALUES ('s-1','IR2',2,'v1','{}','A2',NULL)")
        db.execute("INSERT INTO ir_snapshots(session_id,ir_type,version,schema_version,content,created_by) "
                   "SELECT session_id,ir_type,3,schema_version,content,'A1' FROM ir_snapshots WHERE ir_type='IR1' AND version=2")
        db.execute("UPDATE design_sessions SET pipeline_status='paused', current_stage='gate1'")
    for stale in [legacy, BODY, {**BODY, "expected_ir1_version": 2}, {**BODY, "expected_ir2_version": 2}]:
        assert client.post(URL, headers=ADMIN, json=stale).status_code == 409
    db.enqueue.assert_called_once()
    fresh = {**BODY, "expected_ir1_version": 3, "expected_ir2_version": 2}
    assert client.post(URL, headers=ADMIN, json=fresh).json()["ir1_version"] == 4


@pytest.mark.parametrize("ir_type", ["IR1", "IR2"])
def test_invalidated_version_is_not_a_valid_input(client, db, ir_type):
    with db:
        db.execute("UPDATE ir_snapshots SET invalidated_at=CURRENT_TIMESTAMP WHERE ir_type=?", (ir_type,))
    assert client.post(URL, headers=ADMIN, json=BODY).status_code == 409
    db.enqueue.assert_not_called()


def test_revise_empty_objectives_rejected(client, db):
    for items in ([], [{"dimension": " ", "value": "x"}]):
        assert client.post(URL, headers=ADMIN, json={**BODY, "objectives": items}).status_code == 400
    _check_unchanged(db)


def test_final_write_failure_rolls_back_revision_and_invalidations(client, db):
    db.executescript("""CREATE TRIGGER abort_stage BEFORE UPDATE ON design_sessions
                        BEGIN SELECT RAISE(ABORT,'stop'); END;""")
    with pytest.raises(sqlite3.IntegrityError, match="stop"):
        client.post(URL, headers=ADMIN, json=BODY)
    assert _state(db) == ("paused", "gate1")
    _check_unchanged(db)


def test_failed_enqueue_rolls_back_and_can_retry(client, db):
    db.enqueue.side_effect = RuntimeError("outbox failure")
    with pytest.raises(RuntimeError, match="outbox failure"):
        client.post(URL, headers=ADMIN, json=BODY)
    assert _state(db) == ("paused", "gate1")
    assert db.execute("SELECT MAX(version) FROM ir_snapshots WHERE ir_type='IR1'").fetchone()[0] == 1
    db.enqueue.side_effect = None
    assert client.post(URL, headers=ADMIN, json=BODY).status_code == 200
    assert _state(db) == ("running", "A1")


def test_revision_preserves_server_candidate_even_when_value_edited(client, db):
    previous = {"parameters": [{"id": "P-009", "name": "工作深度", "source_type": "case",
                                "source_ref": "DOC01", "value": 280, "unit": "m"}]}
    db.execute("UPDATE ir_snapshots SET content=? WHERE ir_type='IR2'", (json.dumps(previous),))
    db.commit()
    r = client.post(URL, headers=ADMIN, json={**BODY, "missing_items":["工作深度","工作深度的试验依据"]})
    assert r.status_code == 200, r.text
    row = db.execute("SELECT content FROM ir_snapshots WHERE ir_type='IR1' AND version=2").fetchone()
    ir1 = json.loads(row[0])
    assert ir1["parameter_confirmations"] == [
        dict(dimension="工作深度", version=1, param_id="P-009", source_ref="DOC01", value="280", unit="m")]
    assert ir1["objectives"][1]["value"] == "300 m"
    assert ir1["missing_items"] == ["工作深度的试验依据"]
