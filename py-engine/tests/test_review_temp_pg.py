"""显式开启的本机 PostgreSQL 验收。只使用当前连接的临时表和合成记录。"""
import os
from contextlib import contextmanager
from uuid import uuid4

import pytest

from storage import ir_store, rework


@pytest.mark.skipif(os.environ.get("SONAR_CHECK_TEMP_PG") != "1", reason="需显式选择本机 PG 临时表验收")
def test_review_lock_and_revision_with_temporary_postgres_tables(monkeypatch):
    from urllib.parse import urlsplit
    from psycopg.types.json import Jsonb

    assert urlsplit(ir_store.DATABASE_URL).hostname in {"127.0.0.1", "localhost", "::1"}
    sid, old, review = (uuid4().hex for _ in range(3))
    job = rework.Rework(sid, "A2", review)
    ir1 = {"objectives":[{"dimension":"间距","value":"20 mm","explicit":False}],
           "sub_queries":["a","b","c","d"],"retrieved_context":[], "missing_items":[]}
    ir1["brief_notes"] = [
        {"topic": "设计需求", "quote": "间距20 mm。", "start": 0},
        {"topic": "结构与布局", "quote": "左右对称布置。", "start": 8},
    ]
    with ir_store._connect() as db:
        db.autocommit = True
        # 临时表对另一个连接不可见。去掉 public 路径，任何临时表缺失都应报错。
        db.execute("SET search_path TO pg_temp, pg_catalog")
        db.execute("""CREATE TEMP TABLE design_sessions (
            id uuid primary key, pipeline_status varchar, current_stage varchar, updated_at timestamptz)""")
        db.execute("""CREATE TEMP TABLE ir_snapshots (
            id uuid default gen_random_uuid(), session_id uuid, ir_type varchar, version int,
            content jsonb, invalidated_at timestamptz, schema_version varchar, created_by varchar,
            UNIQUE(session_id,ir_type,version))""")
        db.execute("""CREATE TEMP TABLE review_records (
            id uuid, session_id uuid, gate varchar, decision varchar, decided_at timestamptz, annotations jsonb)""")
        db.execute("INSERT INTO design_sessions VALUES (%s,'running','A2')", (sid,))
        db.execute("""INSERT INTO ir_snapshots(id,session_id,ir_type,version,content)
                      VALUES(%s,%s,'IR1',1,%s)""", (old,sid,Jsonb(ir1)))
        db.execute("INSERT INTO review_records VALUES(%s,%s,'gate1','rejected',now(),%s)",
                   (review,sid,Jsonb({"rework_stage":"A2", "input_snapshot_id":old, "annotations":["补充理由"]})))

        @contextmanager
        def session():
            with db.transaction():
                yield db

        # 真实第二条连接只竞争 advisory lock。争得锁后也绝不读取业务表。
        with ir_store._connect() as second:
            second.autocommit = True
            second.execute("SET search_path TO pg_temp, pg_catalog")
            @contextmanager
            def contender():
                yield second

            # 第一个连接绑定临时表并持锁，第二个尝试执行同一条任务。
            @contextmanager
            def holder():
                yield db

            monkeypatch.setattr(ir_store, "_connect", holder)
            with rework.claim(job) as (source, note):
                assert source == ir1 and note == "补充理由"
                monkeypatch.setattr(ir_store,"_connect",contender)
                with pytest.raises(rework.Superseded):
                    with rework.claim(job):
                        pytest.fail("重复消息进入了计算")
                monkeypatch.setattr(ir_store, "_connect", session)
                assert job.save({"parameters":[]}) == 1
                with pytest.raises(rework.Superseded):
                    job.save({"parameters":[]})
            # 生产 holder 随连接关闭自动释放，本测试复用连接，显式释放。
            assert db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                              ("rework/"+review,)).fetchone() == (True,)
            assert second.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                                  ("rework/"+review,)).fetchone() == (True,)

        assert db.execute("SELECT COUNT(*) FROM ir_snapshots WHERE ir_type='IR2'").fetchone() == (1,)
        db.execute("UPDATE design_sessions SET pipeline_status='paused',current_stage='gate1'")
        db.execute("""CREATE TEMP TABLE workflow_outbox (
            id uuid,session_id uuid,stage text,input_id uuid,ir2_id uuid)""")
        db.execute("""INSERT INTO ir_snapshots(session_id,ir_type,version,content)
                      VALUES(%s,'IR0',1,%s)""", (sid, Jsonb({"raw_text":"用户需求"})))
        new = [{"dimension":"间距","value":"25 mm","explicit":True}]
        assert ir_store.commit_ir1_revision(sid,1,1,new,[]) == (2,["IR1","IR2"])
        with pytest.raises(ir_store.RevisionConflict):
            ir_store.commit_ir1_revision(sid,1,1,new,[])
        assert db.execute("SELECT stage FROM workflow_outbox").fetchall() == [("A1",)]
        assert db.execute("SELECT pipeline_status,current_stage FROM design_sessions").fetchone() == ("running","A1")
        updated = db.execute("SELECT content FROM ir_snapshots WHERE ir_type='IR1' AND version=2").fetchone()[0]
        assert updated["objectives"] == new
        assert updated["brief_notes"] == ir1["brief_notes"][1:]
