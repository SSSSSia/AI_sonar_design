"""CAD 版本读写。所有写入均先锁设计会话，再核对快照、微调轮次和提案。"""
from __future__ import annotations

import json
from contextlib import contextmanager

from ir_contract import SCHEMA_VERSION
from storage import ir_store, param_update_store, tune_store


class Conflict(ValueError):
    """用户看到的版本或审批阶段已过期。"""


def _snapshots(cur, sid: str, types: tuple[str, ...]) -> dict[str, dict]:
    # 同一 SQL 语句中的版本与内容共享 MVCC 快照。保留最新版本，即使失效也不回退旧版。
    keys = ",".join(["%s"] * len(types))
    cur.execute(f"""SELECT id, ir_type, version, content, created_by FROM ir_snapshots s
                    WHERE session_id = %s AND ir_type IN ({keys}) AND invalidated_at IS NULL
                      AND version = (SELECT MAX(version) FROM ir_snapshots
                                      WHERE session_id = s.session_id AND ir_type = s.ir_type)""",
                (sid, *types))
    return {row["ir_type"]: row for row in cur.fetchall()}


def snapshots(sid: str, *types: str) -> dict[str, dict]:
    with param_update_store._connect() as conn, conn.cursor() as cur:
        return _snapshots(cur, sid, types)


@contextmanager
def preview_lock(sid: str, fingerprint: str):
    with param_update_store._connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (f"preview/{sid}/{fingerprint}",))
        yield


@contextmanager
def _gate(sid: str, *, tune_id: str | None = None):
    with param_update_store._connect() as conn, conn.cursor() as cur:
        session = ir_store._lock_session(cur, sid)
        if not session or (session["pipeline_status"], session["current_stage"]) != ("paused", "gate2"):
            raise Conflict("仅审阅关②暂停时可修改，请刷新后核对当前阶段。")
        cur.execute("""SELECT id FROM cad_tune_sessions WHERE design_session_id = %s
                       AND status = 'active' FOR UPDATE""", (sid,))
        active = [str(row["id"]) for row in cur.fetchall()]
        if tune_id is not None and active != [tune_id]:
            raise Conflict("微调会话已结束或发生变化，请刷新后核对。")
        if tune_id is None and active:
            raise Conflict(f"请先结束进行中的微调会话: {active[0]}")
        yield cur


def _append(cur, sid: str, kind: str, content: dict, author: str) -> dict:
    cur.execute("""INSERT INTO ir_snapshots (session_id, ir_type, version, schema_version, content, created_by)
                   SELECT %s, %s, COALESCE(MAX(version), 0)+1, %s, %s, %s FROM ir_snapshots
                   WHERE session_id = %s AND ir_type = %s RETURNING id,version""",
                (sid, kind, SCHEMA_VERSION, json.dumps(content, ensure_ascii=False, allow_nan=False), author, sid, kind))
    return cur.fetchone()


def _invalidate(cur, sid: str, *, model=False) -> list[str]:
    types = ("IR3", "IR4", "IR5") if model else ("IR4", "IR5")
    keys = ",".join(["%s"] * len(types))
    cur.execute(f"""UPDATE ir_snapshots SET invalidated_at = CURRENT_TIMESTAMP WHERE session_id = %s
                    AND invalidated_at IS NULL AND ir_type IN ({keys}) RETURNING ir_type""", (sid, *types))
    return sorted({r["ir_type"] for r in cur.fetchall()})


def _queue(cur, sid: str, stage: str, input_id) -> None:
    from storage.task_outbox import enqueue

    cur.execute("""UPDATE design_sessions SET current_stage = %s, updated_at = CURRENT_TIMESTAMP
                   WHERE id = %s""", (stage, sid))
    enqueue(cur, sid, stage, str(input_id))


def _supersede(cur, sid: str) -> None:
    cur.execute("""UPDATE cad_tune_param_proposals SET status = 'superseded',
                   decided_at = CURRENT_TIMESTAMP WHERE session_id = %s AND status = 'proposed'""", (sid,))


def commit_parameters(sid: str, expected_ir2: int, expected_ir3: int, content: dict, user: str,
                      changes: list[dict], *, superseded: list[dict] | None = None) -> tuple[int, list[str]]:
    """计算在锁外完成。每次写入核对基线，反向回写另逐项核对来源和待确认状态。"""
    reverse = superseded is not None
    with _gate(sid) as cur:
        rows = _snapshots(cur, sid, ("IR2", "IR3"))
        if (rows.get("IR2", {}).get("version"), rows.get("IR3", {}).get("version")) != (expected_ir2, expected_ir3):
            raise Conflict("方案或模型已变化，请刷新后重新核对。")
        new = _append(cur, sid, "IR2", content, "e1_tune" if reverse else "e1_forward")
        invalidated = _invalidate(cur, sid, model=not reverse)
        if reverse:
            for item in changes + superseded:
                applied = item in changes
                cur.execute("""UPDATE cad_tune_param_proposals SET status = %s, decided_at = CURRENT_TIMESTAMP,
                               decided_by = %s, applied_ir2_version = %s
                               WHERE session_id = %s AND id = %s AND status = 'proposed'
                                 AND ir3_version = %s AND param_id = %s AND new_value = %s""",
                            ("applied" if applied else "superseded", user, new["version"] if applied else None,
                             sid, item["id"], expected_ir3 if applied else item["ir3_version"],
                             item["param_id"], item["new_value"]))
                if cur.rowcount != 1:
                    raise Conflict("提案已处理或模型版本已变化，请刷新后重新核对。")
        else:
            _supersede(cur, sid)
        param_update_store.record_batch(cur, sid, changes, new["version"], user,
                                        "reverse_confirm" if reverse else "user_forward")
        _queue(cur, sid, "A4" if reverse else "A3", rows["IR3"]["id"] if reverse else new["id"])
        return new["version"], invalidated


def retry_model(sid: str, expected_ir2: int) -> None:
    """E1 建模失败后，只重投原 IR2，不以再次修改参数驱动重试。"""
    with _gate(sid) as cur:
        rows = _snapshots(cur, sid, ("IR2", "IR3", "IR4", "IR5"))
        row = rows.get("IR2")
        if (not row or len(rows) != 1 or row["created_by"] != "e1_forward"
                or row["version"] != expected_ir2):
            raise Conflict("当前版本无需重试建模，或方案已更新，请刷新后核对。")
        _queue(cur, sid, "A3", row["id"])


def revalidate(sid: str) -> None:
    with _gate(sid) as cur:
        rows = _snapshots(cur, sid, ("IR2", "IR3", "IR4"))
        if not {"IR2", "IR3"}.issubset(rows) or "IR4" in rows:
            raise Conflict("当前报告仍有效，或方案和模型不完整。")
        _queue(cur, sid, "A4", rows["IR3"]["id"])


def begin_tune(sid: str, user: str) -> dict:
    with _gate(sid) as cur:
        ir3 = _snapshots(cur, sid, ("IR3",)).get("IR3")
        if not ir3 or not ir3["content"].get("step_file"):
            raise Conflict("当前模型不存在或已失效。")
        cur.execute("""INSERT INTO cad_tune_sessions (design_session_id, baseline_ir_version, created_by)
                       VALUES (%s,%s,%s) RETURNING *""", (sid, ir3["version"], user))
        return tune_store._clean_row(cur.fetchone())


def create_round(tune: dict, expected: int, prompt: str, user: str, selection=None, *, script=None) -> dict:
    sid, tid = str(tune["design_session_id"]), str(tune["id"])
    with _gate(sid, tune_id=tid) as cur:
        if _snapshots(cur, sid, ("IR3",)).get("IR3", {}).get("version") != expected:
            raise Conflict("模型版本已变化，请重新拉取再微调。")
        cur.execute("""SELECT round_no, status FROM cad_tune_rounds WHERE tune_session_id = %s
                       ORDER BY round_no DESC LIMIT 1 FOR UPDATE""", (tid,))
        last = cur.fetchone()
        if last and last["status"] in ("running", "awaiting_upload"):
            raise Conflict(f"上一轮 r{last['round_no']} 尚未结束，请先完成上传或结束微调。")
        cur.execute("""INSERT INTO cad_tune_rounds
                       (tune_session_id,round_no,baseline_ir_version,prompt,selection,created_by,status,script)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (tid, last["round_no"] + 1 if last else 1, expected, prompt,
                     tune_store._dump(selection), user, "awaiting_upload" if script else "running", script))
        return tune_store._clean_row(cur.fetchone())


def publish(tune: dict, rnd: dict, content: dict) -> tuple[int, list[str]]:
    """上传和实体验收在事务外；并发提交只有当前有效轮次能发布。"""
    sid, tid = str(tune["design_session_id"]), str(tune["id"])
    with _gate(sid, tune_id=tid) as cur:
        if _snapshots(cur, sid, ("IR3",)).get("IR3", {}).get("version") != rnd["baseline_ir_version"]:
            raise Conflict("模型版本已变化，请重新拉取并微调。")
        version = _append(cur, sid, "IR3", content, "cad_tune")["version"]
        cur.execute("""UPDATE cad_tune_rounds SET status = 'done', result_ir3_version = %s
                       WHERE id = %s AND tune_session_id = %s AND status = 'awaiting_upload'
                         AND baseline_ir_version = %s""", (version, rnd["id"], tid, rnd["baseline_ir_version"]))
        if cur.rowcount != 1:
            raise Conflict("微调轮次已结束或已上传。")
        _supersede(cur, sid)
        return version, _invalidate(cur, sid)


def fail_manual(round_id: str) -> None:
    """不回退成功提交的轮次，仅释放确实仍挂起的手动上传。"""
    with param_update_store._connect() as conn, conn.cursor() as cur:
        cur.execute("""UPDATE cad_tune_rounds SET status='failed', error='上传或实体验收失败，请核对后重试'
                       WHERE id = %s AND status='awaiting_upload'""", (round_id,))


def tool_in_tune(tid: str, call_id: int) -> bool:
    with param_update_store._connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT 1 FROM cad_tune_tool_calls c JOIN cad_tune_rounds r ON r.id=c.round_id
                       JOIN cad_tune_sessions t ON t.id=r.tune_session_id
                       WHERE c.id=%s AND t.id=%s AND t.status='active'""", (call_id, tid))
        return cur.fetchone() is not None


def finish_tune(tune: dict, status: str, note: str | None = None) -> dict:
    # 已经离开 gate2 的遗留会话仍允许放弃以释放锁定。
    with param_update_store._connect() as conn, conn.cursor() as cur:
        session = ir_store._lock_session(cur, str(tune["design_session_id"]))
        if status == "finalized" and (not session or session["pipeline_status"] != "paused"
                                      or session["current_stage"] != "gate2"):
            raise Conflict("当前状态不允许微调定稿。")
        cur.execute("""UPDATE cad_tune_sessions SET status = %s, updated_at = CURRENT_TIMESTAMP,
                       note = COALESCE(%s, note) WHERE id = %s AND status = 'active' RETURNING *""",
                    (status, note, tune["id"]))
        row = cur.fetchone()
        if not row:
            raise Conflict("本次微调已结束。")
        if status == "finalized":
            cur.execute("""SELECT 1 FROM cad_tune_rounds WHERE tune_session_id = %s
                           AND status IN ('running', 'awaiting_upload') LIMIT 1""", (tune["id"],))
            if cur.fetchone():
                raise Conflict("仍有正在进行或等待上传的轮次，请上传完成后再定稿。")
        return tune_store._clean_row(row)
