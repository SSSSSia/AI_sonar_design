"""A3 的离线故障注入。Celery 入口、A3Agent、IR3、存储封装、提交和补偿走实际代码。
SQLite 临时文件只替换数据库方言及 PG 专用锁；存储故障在临时目录的写入前/后分别触发。
"""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agents.a3_cad import agent
from storage import a3_delivery, ir_store, object_store
from worker import tasks


class DiskObjects:
    def __init__(self, root):
        self.root = root
        self.fault = ""
        self.writes = []
        self.removed = []

    def write(self, bucket, key, data):
        path = self.root / bucket / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.writes.append(path)

    def fput_object(self, bucket, key, path):
        self.write(bucket, key, Path(path).read_bytes())
        if self.fault == "step_ack_lost":
            raise TimeoutError(self.fault)

    def put_object(self, bucket, key, stream, **kwargs):
        if self.fault == "script_error":
            raise OSError(self.fault)
        self.write(bucket, key, stream.read())
        if self.fault == "script_ack_lost":
            raise TimeoutError(self.fault)

    def remove_object(self, bucket, key):
        path = self.root / bucket / key
        self.removed.append(path)
        if self.fault == "cleanup_error" and key.endswith(".py"):
            raise OSError("unavailable")
        path.unlink(missing_ok=True)

    def remaining(self):
        return [f for f in self.writes if f.is_file()]


class OfflineConnection:
    """SQLite 支持 JSON 路径与 RETURNING。无跨连接锁语义，不用此替身证明 PG 并发性。"""
    def __init__(self, case):
        self.case = case
        self.db = sqlite3.connect(case.path)
        self.db.create_function("hashtextextended", 2, lambda key, _: key)
        self.db.create_function("pg_try_advisory_lock", 1, lambda _: case.available)
        self.inserted = False

    def __enter__(self):
        return self

    def __exit__(self, typ, value, tb):
        try:
            if typ is not None:
                self.db.rollback()
                return
            if self.inserted and self.case.fault == "rollback":
                self.db.rollback()
                raise OSError("rollback")
            self.db.commit()
            if self.inserted and self.case.fault.startswith("commit_lost"):
                if self.case.fault == "commit_lost_old":
                    self.db.execute("UPDATE ir_snapshots SET invalidated_at=1 WHERE ir_type='IR3'")
                    self.db.commit()
                raise TimeoutError("commit_lost")
        finally:
            self.db.close()

    @contextmanager
    def cursor(self):
        yield self

    def transaction(self):
        return self.db

    def execute(self, sql, params=()):
        if sql.startswith("SET LOCAL lock_timeout"):
            return
        if self.case.fault == "commit_lost_unreadable" and "->>'object_key'" in sql:
            raise OSError("offline")
        if sql.startswith("INSERT INTO ir_snapshots"):
            self.inserted = True
        sql = sql.replace("::text", "").replace(" FOR UPDATE", "").replace("%s", "?")
        self.cur = self.db.execute(sql, params)

    def fetchone(self):
        row = self.cur.fetchone()
        if not row:
            return None
        return tuple(json.loads(v) if field[0] in ("content", "annotations") else v
                     for field, v in zip(self.cur.description, row))


@pytest.fixture
def case(tmp_path, monkeypatch):
    c = SimpleNamespace(path=tmp_path / "a3.db", available=True, fault="", files=DiskObjects(tmp_path / "objects"))
    db = c.db = sqlite3.connect(c.path, isolation_level=None)
    db.executescript("""
        CREATE TABLE design_sessions(id TEXT, pipeline_status TEXT, current_stage TEXT, updated_at TEXT);
        CREATE TABLE ir_snapshots(id TEXT DEFAULT (hex(randomblob(16))), session_id TEXT, ir_type TEXT,
            version INT, schema_version TEXT, content TEXT, created_by TEXT, invalidated_at TEXT,
            UNIQUE(session_id, ir_type, version));
        CREATE TABLE review_records(id TEXT, session_id TEXT, gate TEXT, decision TEXT,
            ir_snapshot_id TEXT, decided_at INT, annotations TEXT);
        INSERT INTO design_sessions VALUES ('s','running','A3',null);
        INSERT INTO ir_snapshots VALUES ('input','s','IR2',1,'v1','{"design_document":"demo","parameters":[]}','A2',null);
        INSERT INTO review_records VALUES ('approval','s','gate1','approved','input',1,'{}');
    """)
    c.outputs = lambda: db.execute("SELECT version,content FROM ir_snapshots WHERE ir_type='IR3'").fetchall()
    c.stage = lambda: db.execute("SELECT current_stage FROM design_sessions").fetchone()[0]
    monkeypatch.setattr(ir_store, "_connect", lambda: OfflineConnection(c))
    monkeypatch.setattr(object_store, "_ensure_buckets", lambda: None)
    monkeypatch.setattr(object_store, "_get_client", lambda: c.files)
    for name in ("_record_stage", "_record_trace", "_notify_ir_updated", "_publish_log", "_fire_session_event"):
        monkeypatch.setattr(tasks, name, Mock())
    c.event = tasks._fire_session_event

    # 命中固定的本地脚本；不访问供应商、Redis、范例库或真实沙箱。
    monkeypatch.setattr("app_config.CAD_VISION_CHECK", False)
    monkeypatch.setattr("llm.adapter.active_provider", lambda: SimpleNamespace(model="test", base_url="offline"))
    monkeypatch.setattr(agent, "CodeSearchService", lambda *_: SimpleNamespace(
        select_reference=lambda *a, **kw: ("", None), last_reason="no_catalog"))
    monkeypatch.setattr("storage.cache.get_json", lambda *a: {"script": "result = model"})
    monkeypatch.setattr("cad_engine.validators.validate_chain", lambda s, **kw: (s, True, [], []))
    step = tmp_path / "input.step"
    step.write_bytes(b"ISO-10303-21;")
    c.sandbox = Mock(return_value={"ok": True, "step_files": [step]})
    monkeypatch.setattr("cad_engine.sandbox.run_in_subprocess", c.sandbox)
    monkeypatch.setattr(agent, "inspect_step", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(agent.A3Agent, "_inspect_step", lambda *a: None)

    build = agent.A3Agent._build_ir3

    def after_upload(self, *args, **kwargs):
        if c.fault in ("ir3_error", "cleanup_error"):
            raise RuntimeError("ir3_error")
        if c.fault == "review_changed":
            db.execute("UPDATE review_records SET id='replaced'")
        if c.fault == "stage_changed":
            db.execute("UPDATE design_sessions SET current_stage='A4'")
        if c.fault == "source_changed":
            db.execute("UPDATE ir_snapshots SET id='new' WHERE ir_type='IR2'")
        ir3 = build(self, *args, **kwargs)
        if c.fault == "wrong_step":
            ir3["step_file"]["object_key"] = "s/a3/history/model.step"
        if c.fault == "wrong_script":
            ir3["cadquery_script"] += " # not the uploaded file"
        return ir3

    monkeypatch.setattr(agent.A3Agent, "_build_ir3", after_upload)
    try:
        yield c
    finally:
        db.close()


@pytest.mark.parametrize("fault,puts", [
    ("step_ack_lost", 1), ("script_error", 1), ("script_ack_lost", 2), ("ir3_error", 2),
    ("rollback", 2), ("wrong_step", 2), ("wrong_script", 2),
])
def test_compensates_only_this_pair_before_retry(case, fault, puts):
    step = case.files.root / object_store.BUCKET_STEP_MODELS / "s/a3/history/model.step"
    step.parent.mkdir(parents=True)
    step.write_bytes(b"approved")
    case.fault = case.files.fault = fault
    with pytest.raises((OSError, RuntimeError)):
        tasks.a3_task.run("s")
    assert len(case.files.writes) == puts
    assert step.read_bytes() == b"approved"
    assert not case.files.remaining() and not case.outputs()
    case.event.assert_called_once_with("s", "FAIL", stage="A3", input_id="input")
    tasks._notify_ir_updated.assert_not_called()

    # 模拟 workflow 的显式 RETRY 已将会话置回 running@A3。
    case.fault = case.files.fault = ""
    case.event.reset_mock()
    assert tasks.a3_task.run("s")["version"] == 1
    assert len(case.files.remaining()) == 2 and len(case.outputs()) == 1
    assert not set(case.files.remaining()).intersection(case.files.removed)
    case.event.assert_called_once_with("s", "STAGE_DONE", stage="A3", version=1)


@pytest.mark.parametrize("fault", ["", "commit_lost"])
def test_confirmed_result_is_published_once_even_if_ack_is_lost_and_message_repeats(case, fault):
    case.fault = fault
    assert tasks.a3_task.run("s")["version"] == 1
    assert tasks.a3_task.run("s")["skipped"]
    assert len(case.outputs()) == 1 and not case.files.removed
    ref = json.loads(case.outputs()[0][1])
    step, script = case.files.remaining()
    assert hashlib.sha256(step.read_bytes()).hexdigest() == ref["step_file"]["sha256"]
    assert script.read_text(encoding="utf-8") == ref["cadquery_script"]
    case.sandbox.assert_called_once()
    case.event.assert_called_once_with("s", "STAGE_DONE", stage="A3", version=1)


def test_expired_dispatch_cannot_start_a3_or_advance_e1(case):
    case.db.execute("UPDATE design_sessions SET pipeline_status='paused', current_stage='gate2'")
    case.db.execute("UPDATE ir_snapshots SET created_by='e1_forward'")
    assert tasks.a3_task.run("s", input_id="expired")["skipped"]
    assert case.stage() == "gate2"
    case.sandbox.assert_not_called()
    case.event.assert_not_called()


@pytest.mark.parametrize("fault", ["stage_changed", "source_changed", "review_changed"])
def test_stale_after_upload_skips_without_failure_event(case, fault):
    case.fault = fault
    assert tasks.a3_task.run("s")["skipped"]
    assert len(case.files.writes) == 2 and not case.files.remaining() and not case.outputs()
    case.event.assert_not_called()
    tasks._notify_ir_updated.assert_not_called()


@pytest.mark.parametrize("fault", ["commit_lost_old", "commit_lost_unreadable"])
def test_uncertain_or_historical_receipt_never_deletes_or_advances(case, fault):
    case.fault = fault
    if fault == "commit_lost_unreadable":
        with pytest.raises(a3_delivery.CommitUnknown):
            tasks.a3_task.run("s")
    else:
        assert tasks.a3_task.run("s")["skipped"]
    assert len(case.files.remaining()) == 2 and not case.files.removed and len(case.outputs()) == 1
    case.event.assert_not_called()


def test_cleanup_failure_preserves_original_error_and_attempts_second_key(case, caplog):
    case.fault = case.files.fault = "cleanup_error"
    with pytest.raises(RuntimeError, match="ir3_error"):
        tasks.a3_task.run("s")
    assert len(case.files.removed) == 2
    assert [f.name for f in case.files.remaining()] == ["generated_script.py"]
    assert "generated_script.py" in caplog.text and "补偿未确认" in caplog.text
    case.event.assert_called_once_with("s", "FAIL", stage="A3", input_id="input")


@pytest.mark.parametrize("fault", ["busy", "next_stage", "stale_input", "rework_only", "paused"])
def test_stale_initial_delivery_never_enters_tool(case, fault):
    case.available = fault != "busy"
    if fault == "next_stage":
        case.db.execute("UPDATE design_sessions SET current_stage='A4'")
    if fault == "paused":
        case.db.execute("UPDATE design_sessions SET pipeline_status='paused',current_stage='gate2'")
    if fault == "stale_input":
        case.db.execute("UPDATE review_records SET ir_snapshot_id='older'")
    if fault == "rework_only":
        case.db.execute("UPDATE review_records SET gate='gate2',decision='rejected'")
    stage = case.stage()
    assert tasks.a3_task.run("s")["skipped"]
    assert case.stage() == stage and not case.files.writes and not case.outputs()
    case.sandbox.assert_not_called()
    case.event.assert_not_called()


def test_forward_failure_returns_to_gate2_and_can_retry(case):
    case.db.execute("UPDATE design_sessions SET pipeline_status='paused',current_stage='gate2'")
    case.db.execute("UPDATE ir_snapshots SET created_by='e1_forward'")
    case.files.fault = "script_error"
    with pytest.raises(OSError, match="script_error"):
        tasks.a3_task.run("s")
    assert case.stage() == "gate2" and not case.outputs() and not case.files.remaining()
    case.event.assert_not_called()  # paused 不接受 FAIL
    case.files.fault = ""
    assert tasks.a3_task.run("s")["version"] == 1
    assert case.stage() == "A3"
    case.event.assert_called_once_with("s", "STAGE_DONE", stage="A3", version=1)


def test_rework_replaced_during_upload_does_not_leak_objects(case):
    payload = json.dumps({"input_snapshot_id": "input", "rework_stage": "A3"})
    case.db.execute("UPDATE review_records SET decision='rejected',gate='gate2',annotations=?", (payload,))
    case.fault = "review_changed"
    assert tasks.a3_task.run("s", review_id="approval")["skipped"]
    assert len(case.files.writes) == 2 and not case.files.remaining() and not case.outputs()
    case.event.assert_not_called()


def test_callback_failure_after_commit_is_never_a_model_failure(case):
    case.event.side_effect = TimeoutError("callback")
    with pytest.raises(TimeoutError, match="callback"):
        tasks.a3_task.run("s")
    assert len(case.outputs()) == 1 and len(case.files.remaining()) == 2 and not case.files.removed
    case.event.assert_called_once_with("s", "STAGE_DONE", stage="A3", version=1)
