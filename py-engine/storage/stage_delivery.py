"""A1、A2、A4、A5 首派的消费边界。A3 持有外部对象，单独走 a3_delivery。

读取输入和提交产物各用一个短事务。模型调用期间只持有按实际输入划分的
PG 会话级 advisory lock。连接中断可能导致重复计算，提交前仍须加行锁复核。
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass, field

from ir_contract import SCHEMA_VERSION
from storage import ir_store
from storage.rework import Superseded, _id

_INPUTS = {
    "A1": ("IR0",),
    "A2": ("IR1",),
    "A4": ("IR3", "IR2"),
    "A5": ("IR4", "IR3", "IR2", "IR1"),
}


@dataclass(frozen=True)
class Initial:
    sid: str
    stage: str
    paused: bool
    ids: dict[str, str]
    versions: dict[str, int]
    review_id: str | None
    existing_version: int | None
    inputs: dict[str, dict] = field(compare=False, repr=False)

    @property
    def input_id(self):
        return self.ids[_INPUTS[self.stage][0]]

    def _check(self, cur) -> None:
        if self.existing_version or _read(cur, self.sid, self.stage, content=False) != self:
            raise Superseded

    def save(self, content: dict) -> int:
        output = "IR" + self.stage[1]
        with ir_store._connect() as conn, conn.cursor() as cur:
            self._check(cur)
            cur.execute("""INSERT INTO ir_snapshots
                           (session_id, ir_type, version, schema_version, content, created_by)
                           SELECT %s, %s, COALESCE(MAX(version),0)+1, %s, %s, %s
                           FROM ir_snapshots WHERE session_id=%s AND ir_type=%s RETURNING version""",
                        (self.sid, output, SCHEMA_VERSION, json.dumps(content, ensure_ascii=False),
                         self.stage, self.sid, output))
            return cur.fetchone()[0]

    def fail(self) -> bool:
        """旧任务不得回退新流程。paused/A4 复验失败时交还人工处理入口。"""
        with ir_store._connect() as conn, conn.cursor() as cur:
            self._check(cur)
            if not self.paused:
                return True
            cur.execute("""UPDATE design_sessions SET current_stage='gate2', updated_at=CURRENT_TIMESTAMP
                           WHERE id=%s""", (self.sid,))
            return False


def _read(cur, sid: str, stage: str, *, content: bool) -> Initial:
    state = ir_store._lock_session(cur, sid)
    if state != ("running", stage) and not (stage == "A4" and state == ("paused", "A4")):
        raise Superseded
    needed = _INPUTS[stage]
    # 只取头版本，不能在失效时退回前一版。复核不传输大字段或 CAD 脚本。
    load = [key for key in needed if not (stage == "A5" and key == "IR3")] if content else []
    placeholders = ", ".join(["%s"] * len(load)) if load else "NULL"
    cur.execute(f"""SELECT i.ir_type, i.id::text, i.version, i.created_by, i.created_at,
                           CASE WHEN i.ir_type IN ({placeholders}) THEN i.content END AS content
                    FROM ir_snapshots i WHERE i.session_id=%s AND i.invalidated_at IS NULL
                    AND i.version=(SELECT MAX(r.version) FROM ir_snapshots r
                        WHERE r.session_id=i.session_id AND r.ir_type=i.ir_type)""", (*load, sid))
    heads = {row[0]: row[1:] for row in cur.fetchall()}
    output = "IR" + stage[1]
    if not set(needed).issubset(heads) or any("IR" + str(i) in heads for i in range(int(stage[1])+1, 6)):
        raise Superseded
    ids = {key: heads[key][0] for key in needed}
    versions = {key: heads[key][1] for key in needed}
    data = {key: heads[key][4] for key in needed}
    cur.execute("""SELECT id::text, gate, decision, annotations, metadata FROM review_records
                   WHERE session_id=%s AND gate IN ('gate1','gate2')
                   ORDER BY decided_at DESC, id DESC LIMIT 1""", (sid,))
    review = cur.fetchone()
    if stage == "A5":
        # gate2 审批针对一组具体快照，不能借旧批准把新报告带入知识沉淀。
        if not review or review[1:3] != ("gate2", "approved"):
            raise Superseded
        if not isinstance(review[4], dict):
            raise Superseded
        combo = review[4].get("snapshot_combo") or {}
        if any(_id((combo.get(key) or {}).get("snapshot_id")) != _id(ids[key])
               for key in ("IR2", "IR3", "IR4")):
            raise Superseded
    elif review and review[2] == "rejected":
        payload = review[3] if isinstance(review[3], dict) else {}
        if (payload.get("rework_stage") == stage
                and _id(payload.get("input_snapshot_id")) == _id(ids[needed[0]])):
            raise Superseded  # 只能走携带 review_id 的返工路径
    existing = None
    if output in heads:
        _, version, source, created_at, _ = heads[output]
        if source == stage and created_at >= max(heads[k][3] for k in needed):
            existing = version
        elif not (stage == "A4" and state[0] == "paused" and
                  created_at < max(heads[k][3] for k in needed)):
            raise Superseded
    return Initial(sid, stage, state[0] == "paused", ids, versions,
                   review[0] if review else None, existing, data)


@contextmanager
def claim(sid: str, stage: str, input_id: str | None, ir2_id: str | None):
    with ir_store._connect() as conn, conn.cursor() as cur:
        conn.autocommit = True
        with conn.transaction():
            job = _read(cur, sid, stage, content=True)
            if input_id is not None and _id(input_id) != _id(job.input_id):
                raise Superseded
            if ir2_id is not None and _id(ir2_id) != _id(job.ids.get("IR2")):
                raise Superseded
            key = "/".join((stage, _id(sid), *(_id(v) for v in job.ids.values())))
            cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (key,))
            if not cur.fetchone()[0]:
                raise Superseded
        yield job
