"""A3 首派绑定输入，重派共用结果核对。短事务锁序与 workflow 审阅保持一致。"""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass

from observability import agent_trace
from ir_contract import SCHEMA_VERSION
from storage import ir_store, rework
from storage.object_store import A3Artifacts

logger = logging.getLogger("sonarcad.a3.delivery")


class CommitUnknown(RuntimeError):
    """提交回执与数据库复核均不可用。保留对象，不猜测失败或重派。"""


@dataclass(frozen=True)
class Initial:
    sid: str
    input_id: str
    approval_id: str | None  # None 仅限 gate2 的 E1 正向联动

    def check(self, cur) -> None:
        if _read(cur, self.sid)[0] != self:
            raise rework.Superseded

    def save(self, ir3: dict) -> int:
        with ir_store._connect() as conn, conn.cursor() as cur:
            self.check(cur)
            cur.execute("""INSERT INTO ir_snapshots
                           (session_id, ir_type, version, schema_version, content, created_by)
                           SELECT %s, 'IR3', COALESCE(MAX(version),0)+1, %s, %s, 'A3'
                           FROM ir_snapshots WHERE session_id=%s AND ir_type='IR3' RETURNING version""",
                        (self.sid, SCHEMA_VERSION, json.dumps(ir3, ensure_ascii=False), self.sid))
            return cur.fetchone()[0]

    def fail(self) -> bool:
        """普通首派由 workflow 处理 FAIL。E1 在 paused 下不能 FAIL，恢复原 gate2 重试入口。"""
        with ir_store._connect() as conn, conn.cursor() as cur:
            self.check(cur)
            if self.approval_id is not None:
                return True
            cur.execute("""UPDATE design_sessions SET current_stage='gate2', updated_at=CURRENT_TIMESTAMP
                           WHERE id=%s""", (self.sid,))
            return False


def _read(cur, sid: str, *, entering=False) -> tuple[Initial, dict]:
    state = ir_store._lock_session(cur, sid)
    if state not in (("running", "A3"), ("paused", "A3"), ("paused", "gate2")):
        raise rework.Superseded
    # 先取头版本，再检查失效。不能回退到较老的有效输入，也不能覆盖已产生的结果。
    cur.execute("""SELECT id::text, content, created_by, invalidated_at FROM ir_snapshots
                   WHERE session_id=%s AND ir_type='IR2' AND NOT EXISTS (
                       SELECT 1 FROM ir_snapshots WHERE session_id=%s
                       AND ir_type IN ('IR3','IR4','IR5') AND invalidated_at IS NULL)
                   ORDER BY version DESC LIMIT 1""", (sid, sid))
    row = cur.fetchone()
    if not row or row[3] is not None:
        raise rework.Superseded
    input_id, content, source, _ = row
    if state[0] == "paused":
        if source != "e1_forward" or (state[1] == "gate2" and not entering):
            raise rework.Superseded
        if state[1] == "gate2":
            cur.execute("""UPDATE design_sessions SET current_stage='A3', updated_at=CURRENT_TIMESTAMP
                           WHERE id=%s""", (sid,))
        return Initial(sid, input_id, None), content

    # 驳回后只允许带 review_id 的 rework.claim 进入，迟到的首派不能绕过退回意见。
    cur.execute("""SELECT id::text, gate, decision, ir_snapshot_id::text FROM review_records
                   WHERE session_id=%s AND gate IN ('gate1','gate2')
                   ORDER BY decided_at DESC, id DESC LIMIT 1""", (sid,))
    review = cur.fetchone()
    if not review or review[1:] != ("gate1", "approved", input_id):
        raise rework.Superseded
    return Initial(sid, input_id, review[0]), content


@contextmanager
def claim_initial(sid: str, input_id: str | None = None):
    # 与返工一样，独占连接退出时自动释放。模型、沙箱和 PUT 期间不持有数据库行锁。
    with ir_store._connect() as conn, conn.cursor() as cur:
        conn.autocommit = True
        cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                    ("a3/" + sid.replace("-", "").lower(),))
        if not cur.fetchone()[0]:
            raise rework.Superseded
        with conn.transaction():
            state = _read(cur, sid, entering=True)
            if input_id is not None and rework._id(input_id) != rework._id(state[0].input_id):
                raise rework.Superseded
        yield state


def _receipt(sid: str, step: dict) -> tuple[int, bool] | None:
    with ir_store._connect() as conn, conn.cursor() as cur:
        # 等前一个持会话行锁的提交/回滚结束，然后在 READ COMMITTED 的新语句里核对。
        cur.execute("SET LOCAL lock_timeout = '5s'")
        state = ir_store._lock_session(cur, sid)
        cur.execute("""SELECT version, invalidated_at, created_by,
                              (SELECT MAX(version) FROM ir_snapshots WHERE session_id=%s AND ir_type='IR3')
                       FROM ir_snapshots WHERE session_id=%s AND ir_type='IR3'
                       AND content->'step_file'->>'bucket'=%s AND content->'step_file'->>'object_key'=%s
                       ORDER BY version DESC LIMIT 1""",
                    (sid, sid, step["bucket"], step["object_key"]))
        row = cur.fetchone()
        if not row:
            return None
        # 失效或变为历史的快照仍拥有对象，只是不再推进当前会话。
        current = (state in (("running", "A3"), ("paused", "A3"))
                   and row[1] is None and row[2] == "A3" and row[0] == row[3])
        return row[0], current


@agent_trace.traced("cad.commit")
def commit(job: Initial | rework.Rework, ir3: dict, objects: A3Artifacts) -> int:
    objects.verify(ir3)
    # 从这里起，只有明确未写入才可以清理。中断或数据库未知时优先保护历史引用。
    objects.retained = True
    try:
        return job.save(ir3)
    except rework.Superseded:
        objects.retained = False
        raise
    except Exception:
        try:
            receipt = _receipt(job.sid, objects.step)
        except Exception as exc:
            raise CommitUnknown(f"IR3 提交结果未知，已保留产物，请核对 {objects.step['object_key']}") from exc
        if receipt is None:
            objects.retained = False
            raise
        version, current = receipt
        if not current:
            raise rework.Superseded
        logger.warning("A3 提交回执异常，核实本次产物已存入 IR3 v%s session=%s", version, job.sid)
        return version
