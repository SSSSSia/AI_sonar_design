"""CAD 事务与预览回归，SQLite 只模拟事务边界，不声称验证 PG 锁等待。"""
import hashlib
import json
import sqlite3
from contextlib import closing, nullcontext
from uuid import uuid4

import pytest
from fastapi import HTTPException

from api import cad
from cad_agent import service
from storage import cad_revision as revision
from storage import param_update_store

SID = str(uuid4())


class Cursor(sqlite3.Cursor):
    def execute(self, sql, args=()):
        if "SELECT pipeline_status" in sql:
            assert "FOR UPDATE" in sql
        return super().execute(sql.replace(" FOR UPDATE", "").replace("%s", "?").replace("::text", ""), args)


class Db(sqlite3.Connection):
    def cursor(self):
        return closing(super().cursor(Cursor))


@pytest.fixture()
def db(monkeypatch):
    db = sqlite3.connect(":memory:", factory=Db)
    db.create_function("uuid4", 0, lambda: str(uuid4()))

    def as_dict(cur, row):
        return {col[0]: json.loads(val) if col[0] == "content" else val
                for col, val in zip(cur.description, row)}

    db.row_factory = as_dict
    db.executescript("""
        CREATE TABLE design_sessions(id TEXT, pipeline_status TEXT, current_stage TEXT, updated_at TEXT);
        CREATE TABLE cad_tune_sessions(id TEXT DEFAULT (uuid4()), design_session_id TEXT, status TEXT DEFAULT 'active',
            baseline_ir_version INT, created_by TEXT, updated_at TEXT, note TEXT);
        CREATE TABLE cad_tune_rounds(id TEXT DEFAULT (uuid4()), tune_session_id TEXT, round_no INT, baseline_ir_version INT,
            prompt TEXT, selection TEXT, created_by TEXT, status TEXT, script TEXT, result_ir3_version INT, error TEXT);
        CREATE TABLE cad_tune_tool_calls(id INTEGER, round_id TEXT);
        CREATE TABLE cad_tune_param_proposals(id TEXT, session_id TEXT, status TEXT, ir3_version INT, param_id TEXT,
            new_value REAL, applied_ir2_version INT, decided_by TEXT, decided_at TEXT);
        CREATE TABLE cad_param_updates(session_id TEXT, param_id TEXT, old_value REAL, new_value REAL, unit TEXT,
            reason TEXT, origin TEXT, depth INT, ir2_version INT, created_by TEXT);
        CREATE TABLE ir_snapshots(id TEXT DEFAULT (uuid4()), session_id TEXT, ir_type TEXT, version INT,
            content TEXT, schema_version TEXT, created_by TEXT, invalidated_at TEXT, UNIQUE(session_id,ir_type,version));
        CREATE TABLE workflow_outbox(id TEXT, session_id TEXT, stage TEXT, input_id TEXT, ir2_id TEXT);
    """)
    db.execute("INSERT INTO design_sessions VALUES (?, 'paused','gate2',NULL)", (SID,))
    for t in ("IR2", "IR3", "IR4", "IR5"):
        db.execute("INSERT INTO ir_snapshots(session_id,ir_type,version,content) VALUES (?,?,1,?)",
                   (SID, t, json.dumps({"step_file": {"object_key": "v1"}})))
    db.commit()
    monkeypatch.setattr(param_update_store, "_connect", lambda: db)
    with closing(db):
        yield db


def change(i=1):
    return dict(id=str(uuid4()), param_id=f"P-{i}", old_value=10, new_value=11, unit="mm", ir3_version=1)


def test_independent_edits_and_stale_replay(db):
    for n in range(1, 11):
        version, invalidated = revision.commit_parameters(SID, n, n, {"revision": n}, "u", [change()])
        assert version == n + 1 and "IR3" in invalidated
        assert "IR3" not in revision.snapshots(SID, "IR3")
        # 模拟完成当前建模，下一轮人工操作恢复 gate2。
        db.execute("INSERT INTO ir_snapshots(session_id,ir_type,version,content) VALUES (?,'IR3',?,'{}')",
                   (SID, n + 1))
        db.execute("UPDATE design_sessions SET current_stage='gate2'")
        db.commit()
        for pair in ((n, n + 1), (n + 1, n)):
            with pytest.raises(revision.Conflict):
                revision.commit_parameters(SID, *pair, {}, "u", [change()])
    assert db.execute("SELECT depth FROM cad_param_updates").fetchall() == [{"depth": 1}] * 10
    assert db.execute("SELECT stage FROM workflow_outbox").fetchall() == [{"stage": "A3"}] * 10
    assert revision.snapshots(SID, "IR2")["IR2"]["version"] == 11


def test_failed_model_retry_reuses_ir2(db):
    revision.commit_parameters(SID, 1, 1, {"revision": 2}, "u", [change()])
    db.execute("UPDATE design_sessions SET current_stage='gate2'")
    db.commit()
    with pytest.raises(revision.Conflict):
        revision.retry_model(SID, 1)
    revision.retry_model(SID, 2)
    with pytest.raises(revision.Conflict):
        revision.retry_model(SID, 2)
    head = revision.snapshots(SID, "IR2")["IR2"]
    assert head["version"] == 2
    assert db.execute("SELECT input_id FROM workflow_outbox").fetchall() == [{"input_id": head["id"]}] * 2
    assert len(db.execute("SELECT * FROM cad_param_updates").fetchall()) == 1


def test_batch_atomicity_and_delivery_rollback(db):
    changes = [change(i) for i in range(1, 5)]
    for row in changes:
        db.execute("INSERT INTO cad_tune_param_proposals VALUES (?,?,'proposed',1,?,11,NULL,NULL,NULL)",
                   (row["id"], SID, row["param_id"]))
    db.commit()
    db.executescript("""CREATE TRIGGER stop BEFORE INSERT ON workflow_outbox
                        BEGIN SELECT RAISE(ABORT,'outbox unavailable'); END;""")

    def confirm():
        return revision.commit_parameters(SID, 1, 1, {"revision": 2}, "u", changes, superseded=[])

    with pytest.raises(sqlite3.IntegrityError):
        confirm()
    assert db.execute("SELECT * FROM cad_param_updates").fetchall() == []
    assert revision.snapshots(SID, "IR2")["IR2"]["version"] == 1
    assert db.execute("SELECT status FROM cad_tune_param_proposals").fetchall() == [{"status": "proposed"}] * 4
    db.execute("DROP TRIGGER stop")
    assert confirm() == (2, ["IR4", "IR5"])
    with pytest.raises(revision.Conflict):
        confirm()
    assert db.execute("SELECT depth,ir2_version FROM cad_param_updates").fetchall() == [
        {"depth": 1, "ir2_version": 2}] * 4
    inputs = revision.snapshots(SID, "IR2", "IR3")
    assert db.execute("SELECT stage,input_id,ir2_id FROM workflow_outbox").fetchall() == [
        {"stage": "A4", "input_id": inputs["IR3"]["id"], "ir2_id": inputs["IR2"]["id"]}]


def test_no_write_after_concurrent_ignore(db):
    a, b = change(), change(2)
    db.execute("INSERT INTO cad_tune_param_proposals VALUES (?,?,'proposed',1,?,11,NULL,NULL,NULL)",
               (a["id"], SID, a["param_id"]))
    db.commit()
    with pytest.raises(revision.Conflict):
        revision.commit_parameters(SID, 1, 1, {}, "u", [a, b], superseded=[])
    assert db.execute("SELECT status FROM cad_tune_param_proposals").fetchone()["status"] == "proposed"
    assert "IR4" in revision.snapshots(SID, "IR4")


def test_tune_rejects_competing_writer_and_late_upload(db):
    tune = revision.begin_tune(SID, "u")
    with pytest.raises(revision.Conflict):
        revision.begin_tune(SID, "other")
    with pytest.raises(revision.Conflict):
        revision.commit_parameters(SID, 1, 1, {}, "u", [change()])
    rnd = revision.create_round(tune, 1, "上传", "u", script="#manual")
    with pytest.raises(revision.Conflict):
        revision.finish_tune(tune, "finalized")
    assert revision.publish(tune, rnd, {"step_file": {"object_key": "v2"}}) == (2, ["IR4", "IR5"])
    with pytest.raises(revision.Conflict):
        revision.publish(tune, rnd, {})
    with pytest.raises(revision.Conflict):
        revision.create_round(tune, 1, "旧窗口", "other")
    revision.finish_tune(tune, "finalized")
    revision.revalidate(SID)
    with pytest.raises(revision.Conflict):
        revision.revalidate(SID)
    assert db.execute("SELECT stage FROM workflow_outbox").fetchall() == [{"stage": "A4"}]


def test_tool_call_is_scoped_to_active_tune(db):
    tune = revision.begin_tune(SID, "u")
    rnd = revision.create_round(tune, 1, "修订", "u")
    db.execute("INSERT INTO cad_tune_tool_calls VALUES (7,?)", (rnd["id"],))
    db.commit()
    assert revision.tool_in_tune(tune["id"], 7)
    assert not revision.tool_in_tune(str(uuid4()), 7)
    revision.finish_tune(tune, "abandoned")
    assert not revision.tool_in_tune(tune["id"], 7)


def test_preview_uses_one_snapshot_and_rejects_old_client(db):
    ir3, version = cad._ir3_or_404(SID, 1)
    assert ir3["step_file"]["object_key"] == "v1" and version == 1
    with pytest.raises(HTTPException) as error:
        cad._ir3_or_404(SID, 2)
    assert error.value.status_code == 409


def test_preview_cache_checks_digest_and_deduplicates(monkeypatch):
    import convert_worker as worker
    from minio.error import S3Error
    from storage import object_store
    from unittest.mock import Mock

    files = {}
    cli = Mock()
    cli.stat_object.side_effect = S3Error(None, "NoSuchKey", "missing", "", "", "")
    cli.put_object.side_effect = lambda bucket, key, body, **kw: files.update({key: body.read()})
    digest = hashlib.sha256(b"intended bytes").hexdigest()
    step = {"bucket": "model", "object_key": "same-path.step", "sha256": digest}
    cache = worker.preview_version(2, step)
    assert cache != worker.preview_version(2, {**step, "sha256": "a" * 64})
    monkeypatch.setattr(cad, "_ir3_or_404", lambda *a: ({"step_file": step}, 2))
    monkeypatch.setattr(cad, "_minio", lambda: cli)
    monkeypatch.setattr(cad, "_read_status", lambda sid, key: json.loads(files.get(worker.status_key(sid, key), "null")))
    monkeypatch.setattr(revision, "preview_lock", lambda *a: nullcontext())
    spawn = Mock()
    monkeypatch.setattr(cad.subprocess, "Popen", spawn)
    for _ in range(2):
        assert cad.start_convert(SID, 2, user="u")["state"] == "converting"
    spawn.assert_called_once()
    argv = spawn.call_args.args[0][1:]
    assert argv[-1] == digest
    monkeypatch.setattr(object_store, "_get_client", lambda: cli)
    monkeypatch.setattr(object_store, "download_bytes", lambda *a: b"different")
    assert worker.main(argv) == 1
    assert json.loads(files[worker.status_key(SID, cache)])["state"] == "failed"
    assert worker.glb_key(SID, cache) not in files


def test_bad_step_never_uploaded_or_published(monkeypatch):
    monkeypatch.setattr(service.tune_store, "get_round", lambda *a: {"status": "awaiting_upload", "script": "edit()"})
    monkeypatch.setattr(service, "inspect_step", lambda *a, **kw: {"ok": False, "error": "坏 STEP"})
    monkeypatch.setattr("storage.object_store.upload_bytes", lambda *a, **kw: pytest.fail("上传了无效文件"))
    with pytest.raises(ValueError, match="坏 STEP"):
        service.finalize_version({"id": "t", "design_session_id": SID}, 1, b"invalid", None, None)


def test_cleanup_typed_keys_filters_prefix_and_counts_partial_failure(monkeypatch):
    from minio.deleteobjects import DeleteObject
    from types import SimpleNamespace
    from unittest.mock import Mock

    cli = Mock()
    cli.bucket_exists.side_effect = lambda b: b == cad.PREVIEW_BUCKET
    keys = {f"{SID}/1.glb", SID.replace("-", "") + "/2.status"}
    cli.list_objects.side_effect = lambda *a, **kw: [SimpleNamespace(object_name=k) for k in (*keys, "another/1.glb")]

    def remove(bucket, entries):
        items = list(entries)
        assert all(isinstance(item, DeleteObject) for item in items)
        assert {item.name for item in items} == keys
        yield SimpleNamespace(code="denied")

    cli.remove_objects.side_effect = remove
    monkeypatch.setattr(cad, "_minio", lambda: cli)
    result = cad.delete_session_artifacts(SID, user="system-cleanup")
    assert result["minio_objects_removed"] == 1 and result["complete"] is False
    assert result["failed_objects"] == {cad.PREVIEW_BUCKET: 1}
    cli.remove_objects.assert_called_once()


def test_uploads_share_one_budget_before_revision(monkeypatch):
    from io import BytesIO
    from fastapi import UploadFile
    from api.cad_agent import _read_model_files
    from cad_engine import execution

    monkeypatch.setattr(execution, "MAX_RESULT", 8)
    assert _read_model_files(UploadFile(BytesIO(b"step")), UploadFile(BytesIO(b"data"))) == (b"step", b"data")
    for file in (UploadFile(BytesIO(b"large")), UploadFile(BytesIO(b""), size=9)):
        with pytest.raises(HTTPException) as e:
            _read_model_files(UploadFile(BytesIO(b"step")), file)
        assert e.value.status_code == 413
    with pytest.raises(HTTPException) as e:
        _read_model_files(UploadFile(BytesIO(b"")), None)
    assert e.value.status_code == 400
