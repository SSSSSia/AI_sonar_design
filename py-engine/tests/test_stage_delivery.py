"""用 SQLite 验证首派读写、重复派发、回调丢失。替换 PG 锁，不模拟真实锁调度。"""
import json
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from agents.a4_validation.agent import A4Agent
from agents.a5_knowledge.agent import A5Agent
from storage import ir_store
from worker import tasks


class Connection:
    def __init__(self, db):
        self.db = db

    def transaction(self):
        return self.db

    @contextmanager
    def cursor(self):
        yield self

    def execute(self, sql, args):
        self.cur = self.db.execute(sql.replace("::text", "").replace(" FOR UPDATE", "").replace("%s", "?"), args)

    def fetchone(self):
        row = self.cur.fetchone()
        if not row:
            return None
        return tuple(json.loads(v) if v and key[0] in ("content", "annotations", "metadata") else v
                     for key, v in zip(self.cur.description, row))

    def fetchall(self):
        return list(iter(self.fetchone, None))


@pytest.fixture
def case(monkeypatch, tmp_path):
    path = tmp_path / "worker.db"
    c = SimpleNamespace(available=True)
    db = c.db = sqlite3.connect(path, isolation_level=None)
    db.executescript("""
        CREATE TABLE design_sessions(id TEXT, pipeline_status TEXT, current_stage TEXT, updated_at TEXT);
        CREATE TABLE ir_snapshots(id TEXT DEFAULT (hex(randomblob(16))), session_id TEXT, ir_type TEXT,
            version INT, schema_version TEXT, content TEXT, created_by TEXT, invalidated_at TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(session_id,ir_type,version));
        CREATE TABLE review_records(id TEXT, session_id TEXT, gate TEXT, decision TEXT,
            decided_at INT, annotations TEXT, metadata TEXT);
        INSERT INTO design_sessions VALUES ('s','running','A1',null);
    """)

    @contextmanager
    def connect():
        conn = sqlite3.connect(path)
        conn.create_function("hashtextextended", 2, lambda key, _: key)
        conn.create_function("pg_try_advisory_lock", 1, lambda _: c.available)
        try:
            with conn:
                yield Connection(conn)
        finally:
            conn.close()

    def start(n, status="running"):
        db.execute("UPDATE design_sessions SET pipeline_status=?, current_stage=?", (status, f"A{n}"))
        for i in range(n):
            db.execute("""INSERT INTO ir_snapshots VALUES (?,?,?,?,?,?,?,?,?)""",
                       (f"i{i}", "s", f"IR{i}", i+1, "v1", '{"raw_text":"initial"}',
                        f"A{i}", None, "2000-01-01"))
        if n == 5:
            combo = {f"IR{i}": {"snapshot_id": f"i{i}"} for i in (2, 3, 4)}
            db.execute("INSERT INTO review_records VALUES ('ok','s','gate2','approved',1,'{}',?)",
                       (json.dumps({"snapshot_combo": combo}),))
        c.count = lambda: db.execute("SELECT COUNT(*) FROM ir_snapshots WHERE ir_type=?", (f"IR{n}",)).fetchone()[0]

    c.start = start
    monkeypatch.setattr(ir_store, "_connect", connect)
    monkeypatch.setattr("storage.session_meta.get_kb_ids", lambda sid, **kw: None)
    c.kb = Mock()
    c.kb.route_bases.return_value = {"bases": []}
    monkeypatch.setattr("knowledge.service.get_knowledge_service", lambda: c.kb)
    monkeypatch.setattr("storage.neo4j_store.Neo4jStore", Mock())
    for attr in ("_record_stage", "_record_trace", "_notify_ir_updated", "_publish_log", "_fire_session_event"):
        monkeypatch.setattr(tasks, attr, Mock())
    c.event = tasks._fire_session_event
    c.run = Mock(return_value={"parameters": [], "candidates": [], "sub_queries": []})
    for agent in (A1Agent, A2Agent, A4Agent, A5Agent):
        monkeypatch.setattr(agent, "run", c.run)
    try:
        yield c
    finally:
        db.close()


@pytest.mark.parametrize("n", [1, 2, 4, 5])
def test_expired_busy_and_replayed_deliveries(case, n):
    case.start(n)
    task = getattr(tasks, f"a{n}_task")
    kwargs = dict(input_id=f"i{n-1}")
    if n == 4:
        assert task.run("s", ir2_id="other", **kwargs)["skipped"]
        kwargs["ir2_id"] = "i2"
    task.__header__("s", **kwargs)  # Celery 的派发签名必须接受版本参数。
    assert task.run("s", input_id="expired")["skipped"]
    case.available = False
    assert task.run("s", **kwargs)["skipped"]
    case.run.assert_not_called()
    case.event.assert_not_called()
    case.available = True
    assert task.run("s", **kwargs)["version"] == 1
    assert task.run("s", **kwargs)["reconciled"]
    case.db.execute("UPDATE design_sessions SET current_stage='gate2'")
    assert task.run("s", **kwargs)["skipped"]
    case.run.assert_called_once()
    assert case.count() == 1
    tasks._notify_ir_updated.assert_called_once_with("s", f"IR{n}", 1)
    assert case.event.call_args_list == [call("s", "STAGE_DONE", stage=f"A{n}", version=1)] * 2


@pytest.mark.parametrize("n,sql", [
    (1, "UPDATE ir_snapshots SET id='replacement' WHERE ir_type='IR0'"),
    (2, "UPDATE ir_snapshots SET invalidated_at='now' WHERE ir_type='IR1'"),
    (4, "UPDATE ir_snapshots SET id='replacement' WHERE ir_type='IR2'"),
    (5, "UPDATE review_records SET id='new'"),
    (5, "UPDATE review_records SET metadata='{}'"),
    (5, "UPDATE design_sessions SET current_stage='A1'"),
])
def test_superseded_during_compute_cannot_commit_or_fire_fail(case, n, sql):
    case.start(n)

    def replace(*a, **kw):
        case.db.execute(sql)
        return case.run.return_value

    case.run.side_effect = replace
    assert getattr(tasks, f"a{n}_task").run("s", input_id=f"i{n-1}")["skipped"]
    assert case.count() == 0
    case.run.assert_called_once()
    case.event.assert_not_called()
    tasks._notify_ir_updated.assert_not_called()


def test_a5_lost_callback_reconciles_without_duplicate_candidates(case):
    case.start(5)
    case.event.side_effect = [False, True]
    with pytest.raises(tasks.CallbackUnconfirmed):
        tasks.a5_task.run("s", input_id="i4")
    assert tasks._record_stage.call_args.args[-1] is False
    assert tasks.a5_task.run("s", input_id="i4")["reconciled"]
    assert case.count() == 1
    assert case.run.call_args.kwargs["source_refs"] == {"ir2_version": 3, "ir4_version": 5}
    case.run.assert_called_once()
    tasks._record_trace.assert_called_once()
    assert case.event.call_args_list == [call("s", "STAGE_DONE", stage="A5", version=1)] * 2


def test_a4_revalidation_error_is_recoverable(case):
    case.start(4, status="paused")
    case.run.side_effect = RuntimeError("validation failed")
    with pytest.raises(RuntimeError, match="validation failed"):
        tasks.a4_task.run("s", input_id="i3", ir2_id="i2")
    assert case.db.execute("SELECT pipeline_status,current_stage FROM design_sessions").fetchone() == ("paused", "gate2")
    case.event.assert_not_called()


def test_a1_revision_used_for_routing_and_compute(case):
    case.start(1)
    case.db.execute("""INSERT INTO ir_snapshots VALUES
        ('old','s','IR1',1,'v1',?,'user','invalid','2000-01-01')""",
                    (json.dumps({"objectives": [{"dimension": "复核阵元间距", "value": "4 mm", "explicit": True}]}),))
    assert tasks.a1_task.run("s", input_id="i0")["version"] == 2
    assert case.kb.route_bases.call_args.args[0] == ["复核阵元间距 4 mm"]
    assert case.run.call_args.args[0]["raw_text"] == "复核阵元间距 4 mm"


def test_a2_rejected_input_requires_review_id(case):
    case.start(2)
    case.db.execute("INSERT INTO review_records VALUES ('reject','s','gate1','rejected',1,?,null)",
                    (json.dumps({"rework_stage": "A2", "input_snapshot_id": "i1"}),))
    assert tasks.a2_task.run("s", input_id="i1")["skipped"]
    case.run.assert_not_called()
    case.run.side_effect = RuntimeError("retry")
    with pytest.raises(RuntimeError, match="retry"):
        tasks.a2_task.run("s", review_id="reject")
    case.event.assert_called_once_with("s", "FAIL", stage="A2", input_id="i1")
