"""返工消息的裁决约束与副作用。模拟模型和数据库响应，使用实际 Celery 任务入口。"""
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest

from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from agents.a3_cad.agent import A3Agent
from knowledge import service
from storage import ir_store, object_store, session_meta
from worker import tasks


@pytest.fixture
def io(monkeypatch):
    fake = MagicMock()
    for name in ("_publish_log", "_record_trace", "_notify_ir_updated", "_fire_session_event", "_record_stage"):
        monkeypatch.setattr(tasks, name, getattr(fake, name))
    monkeypatch.setattr(tasks, "_kb_name", lambda k: k)
    monkeypatch.setattr(ir_store, "_connect", fake.db)
    monkeypatch.setattr(ir_store, "update_stage", fake.update, raising=False)
    monkeypatch.setattr(ir_store, "get_latest_snapshot", fake.latest)
    monkeypatch.setattr(ir_store, "effective_ir0_for_retrieval", lambda sid, data: data)
    monkeypatch.setattr(ir_store, "count_snapshots", Mock(return_value=2))
    monkeypatch.setattr(service, "get_knowledge_service", lambda: fake.kb)
    monkeypatch.setattr(session_meta, "_connect", fake.meta)
    fake.meta.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = {
        "kb_ids": ["00000000-0000-4000-8000-000000000001"]}
    fake.cur = fake.db.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    for agent in (A1Agent, A2Agent, A3Agent):
        monkeypatch.setattr(agent, "run", fake.run)
    fake.run.return_value = {"parameters": [], "sub_queries": []}
    return fake


def rows(stage="A2", *, id_="aa-bb", version="12-34", decision="rejected", source=None):
    return [("running", stage),
            (id_, decision, {"rework_stage":stage, "input_snapshot_id":"1234",
                             "annotations":[{"text":"  补查阵元间距   "}, "保留阵元数"]}),
            (version, source or {"raw_text":"核对阵元间距设计"})]


@pytest.mark.parametrize("stage,task", [("A1",tasks.a1_task), ("A2",tasks.a2_task), ("A3",tasks.a3_task)])
def test_worker_receives_revision_and_rechecks_before_saving(io, stage, task, tmp_path, monkeypatch):
    if stage == "A3":
        step = tmp_path / "model.step"
        step.write_bytes(b"ISO-10303-21;")
        monkeypatch.setattr(object_store, "_ensure_buckets", lambda: None)
        monkeypatch.setattr(object_store, "_get_client", lambda: io.objects)

        def upload(sid, *args, **kwargs):
            ref, _ = object_store.upload_a3_pair(sid, step, "result = model")
            return {"step_file": ref, "cadquery_script": "result = model", "features": []}

        io.run.side_effect = upload
    data = rows(stage)
    io.cur.fetchone.side_effect = [(True,), *data, *data, (4,)]
    result = task.run("s", review_id="aabb")
    assert result == {"session_id":"s","ir":"IR"+stage[-1],"version":4}
    assert io.run.call_args.args[-1] == data[-1][1]
    assert io.run.call_args.kwargs["revision"] == "补查阵元间距\n保留阵元数"
    if stage == "A3":
        assert io.run.call_args.kwargs["attempt"] == 2
    if stage == "A1":
        assert io.run.call_args.kwargs["kb_ids"] == ["00000000-0000-4000-8000-000000000001"]
        io.kb.route_bases.assert_not_called()
    io.latest.assert_not_called()
    io.update.assert_not_called()
    io._fire_session_event.assert_called_once_with("s", "STAGE_DONE", stage=stage, version=4)
    sql = [c.args[0] for c in io.cur.execute.call_args_list]
    assert sum("FOR UPDATE" in q for q in sql) == 2
    assert sum("NOT EXISTS" in q for q in sql) == 2
    assert sum("INSERT INTO ir_snapshots" in q for q in sql) == 1


def test_auto_scope_uses_reviewer_focus(io, monkeypatch):
    monkeypatch.setattr(session_meta, "get_kb_ids", lambda *a, **kw: None)
    io.kb.route_bases.return_value = {"bases":[{"selected":True, "kb_id":"kb2"}]}
    io.cur.fetchone.side_effect = [(True,), *rows("A1"), *rows("A1"), (4,)]
    tasks.a1_task.run("s",review_id="aa-bb")
    assert io.kb.route_bases.call_args.args[0][0] == "补查阵元间距 保留阵元数"
    assert io.run.call_args.kwargs["kb_ids"] == ["kb2"]


@pytest.mark.parametrize("responses", [
    [(False,)], [(True,), ("running","A3")], [(True,), *rows(id_="new")],
    [(True,), *rows(decision="approved")], [(True,), *rows(version="other")],
    [(True,), *rows()[:2], None],
])
def test_skipped_before_compute(io, responses):
    io.cur.fetchone.side_effect = responses
    assert tasks.a2_task.run("s",review_id="aabb")["skipped"]
    io._record_stage.assert_not_called()
    io.run.assert_not_called()
    io._fire_session_event.assert_not_called()
    io._notify_ir_updated.assert_not_called()


def test_replaced_during_computation_does_not_publish(io):
    io.cur.fetchone.side_effect = [(True,), *rows(), *rows(version="new")]
    assert tasks.a2_task.run("s",review_id="aabb")["skipped"]
    io.run.assert_called_once()
    assert not any("INSERT" in c.args[0] for c in io.cur.execute.call_args_list)
    io._fire_session_event.assert_not_called()
    io._notify_ir_updated.assert_not_called()


def test_first_delivery_keeps_legacy_signature_and_skips_conflicted_build(io):
    data = [("running", "A3"), ("input", {"parameter_reviews":[{"reason":"conflict"}]}, "A2", None),
            ("approval", "gate1", "approved", "input")]
    io.cur.fetchone.side_effect = [(True,), *data, *data]
    with pytest.raises(RuntimeError,match="冲突"):
        tasks.a3_task.run("s")
    io._fire_session_event.assert_called_once_with("s", "FAIL", stage="A3", input_id="input")
    io.run.assert_not_called()


def test_malformed_id_is_not_an_initial_run(io):
    with pytest.raises(ValueError, match="裁决号"):
        tasks.a2_task.run("s",review_id="")
    io.run.assert_not_called()
    io.update.assert_not_called()


@pytest.fixture
def initial(io, monkeypatch):
    def claim(sid, stage, *_):
        job = Mock(sid=sid, stage=stage, existing_version=None, input_id="input")
        job.inputs = {"IR" + str(int(stage[-1]) - 1): io.latest.return_value}
        job.save = io.save
        return nullcontext(job)

    io.save.return_value = 1
    monkeypatch.setattr(tasks.stage_delivery, "claim", claim)
    return io


@pytest.mark.parametrize("row", [None, {"kb_ids":"not-json"}, {"kb_ids":["not-uuid"]}])
def test_corrupt_scope_does_not_fall_back_to_auto(io, row, initial):
    io.meta.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchone.return_value = row
    io.latest.return_value = {"raw_text":"设计"}
    with pytest.raises((RuntimeError, ValueError)):
        tasks.a1_task.run("s")
    io.kb.route_bases.assert_not_called()
    io.run.assert_not_called()


def test_kb_extraction_does_not_take_debug_queue():
    route = tasks.celery_app.amqp.router.route({}, "sonarcad.kb_extract", args=(), kwargs={})
    assert route["queue"].name == "sonarcad.kb"


def test_explicit_session_memory_passes_through_worker_without_auto_adoption(io, initial):
    ref = dict(id="1" * 32, source_session_id="2" * 32, source_ir2_version=2, name="声速",
               key="speed", unit="m/s", value="1480")
    io.latest.return_value = {"raw_text":"核对线阵", "memory_refs":[ref]}
    io.run.return_value = dict(objectives=[], sub_queries=["a","b","c","d"],
                               missing_items=[], retrieved_context=[])
    tasks.a1_task.run("s")
    ir1 = io.save.call_args.args[0]
    assert ir1["memory_refs"] == [ref] and ir1["objectives"] == []
    assert ir1["kb_selection"]["mode"] == "manual"
    io.latest.return_value = ir1
    io.run.return_value = dict(design_document="待查", parameters=[])
    tasks.a2_task.run("s")
    ir2 = io.save.call_args.args[0]
    assert ir2["memory_review"] == [{**ref, "status":"pending"}]
    assert ir2["parameters"] == []
