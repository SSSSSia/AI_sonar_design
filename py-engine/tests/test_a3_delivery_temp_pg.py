"""仅显式启用时使用本机 PG。两连接均限定 pg_temp，所有临时表与合成行最终回滚。"""
import os
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from storage import a3_delivery, ir_store, rework


def _local():
    return psycopg.connect(
        host="localhost", hostaddr="127.0.0.1", port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.getenv("POSTGRES_DB", "sonarcad"), user=os.getenv("POSTGRES_USER", "sonarcad"),
        password=os.getenv("POSTGRES_PASSWORD"), connect_timeout=3,
        options="-c search_path=pg_temp,pg_catalog -c statement_timeout=5000",
    )


def _session(db):
    # 用嵌套事务将每次真实 SQL 操作限制在同一连接的临时表内。外层始终回滚。
    @contextmanager
    def connect():
        with db.transaction():
            yield SimpleNamespace(cursor=db.cursor, transaction=db.transaction)
    return connect


@pytest.mark.skipif(os.getenv("SONAR_CHECK_TEMP_PG") != "1", reason="仅显式选择本机 PG 临时表验收")
def test_a3_pg_lock_input_binding_and_commit_receipt(monkeypatch):
    sid, input_id, approval_id = (str(uuid4()) for _ in range(3))
    step = {"bucket": "step-models", "object_key": f"{sid}/a3/fixture/sonar_model.step"}
    ir2 = {"design_document": "demo", "parameters": []}
    ir3 = {"cadquery_script": "example", "step_file": step, "features": []}
    with _local() as db, _local() as rival:
        try:
            for session in (db, rival):
                assert session.execute("SHOW search_path").fetchone() == ("pg_temp,pg_catalog",)
            db.execute("""CREATE TEMP TABLE design_sessions (
                            id uuid PRIMARY KEY, pipeline_status text, current_stage text, updated_at timestamptz)""")
            db.execute("""CREATE TEMP TABLE ir_snapshots (
                            id uuid DEFAULT gen_random_uuid(), session_id uuid, ir_type text, version int,
                            schema_version text, content jsonb, created_by text, invalidated_at timestamptz,
                            UNIQUE(session_id,ir_type,version))""")
            db.execute("""CREATE TEMP TABLE review_records (
                            id uuid, session_id uuid, gate text, decision text, ir_snapshot_id uuid,
                            decided_at timestamptz DEFAULT now())""")
            db.execute("INSERT INTO design_sessions VALUES (%s, 'running', 'A3', now())", (sid,))
            db.execute("""INSERT INTO ir_snapshots(id,session_id,ir_type,version,content,created_by)
                          VALUES (%s,%s,'IR2',1,%s,'A2')""", (input_id, sid, Jsonb(ir2)))
            db.execute("""INSERT INTO review_records(id,session_id,gate,decision,ir_snapshot_id)
                          VALUES (%s,%s,'gate1','approved',%s)""", (approval_id, sid, input_id))

            monkeypatch.setattr(ir_store, "_connect", _session(db))
            with a3_delivery.claim_initial(sid) as (job, data):
                assert data == ir2 and job.input_id == input_id
                # 第二条连接看不到第一条的临时表。锁失效会触发未定义表错误，无法误报通过。
                monkeypatch.setattr(ir_store, "_connect", _session(rival))
                with pytest.raises(rework.Superseded):
                    with a3_delivery.claim_initial(sid.replace("-", "")):
                        pytest.fail("重复消息不应进入计算")
                monkeypatch.setattr(ir_store, "_connect", _session(db))
                assert a3_delivery._receipt(sid, step) is None
                assert job.save(ir3) == 1
                assert a3_delivery._receipt(sid, step) == (1, True)
                with pytest.raises(rework.Superseded):
                    job.save(ir3)
                db.execute("UPDATE ir_snapshots SET invalidated_at=now() WHERE ir_type='IR3'")
                assert a3_delivery._receipt(sid, step) == (1, False)
                db.execute("UPDATE review_records SET id=gen_random_uuid()")
                with pytest.raises(rework.Superseded):
                    job.save(ir3)
                assert db.execute("SELECT count(*) FROM ir_snapshots WHERE ir_type='IR3'").fetchone() == (1,)

            # 此处复用连接，显式释放生产中由 close 释放的会话级锁。
            key = "a3/" + sid.replace("-", "")
            assert db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (key,)).fetchone() == (True,)
            assert rival.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (key,)).fetchone() == (True,)
        finally:
            db.rollback()
            rival.rollback()
