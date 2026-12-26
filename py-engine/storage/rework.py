"""一次人工驳回仅适用于裁决时的输入版本。旧任务和重复消息不推进流程。"""
from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from ir_contract import SCHEMA_VERSION
from storage import ir_store


class Superseded(Exception):
    """裁决已失效、已有结果或另一个 Worker 正在处理。"""


def review_text(payload: dict) -> str:
    lines = []
    for annotation in payload.get("annotations") or []:
        if isinstance(annotation, dict):
            annotation = next((annotation[k] for k in ("text", "reason", "message", "comment", "note")
                               if isinstance(annotation.get(k), str) and annotation[k].strip()), "")
        if isinstance(annotation, str) and annotation.strip():
            lines.append(annotation.strip())
    return "\n".join(lines)[:2000]


def _id(value: Any) -> str:
    return str(value or "").lower().replace("-", "")


@dataclass
class Rework:
    sid: str
    stage: str
    review_id: str
    input_id: str | None = field(default=None, init=False)

    @property
    def output_type(self):
        return "IR" + self.stage[1]

    def read(self, cur) -> tuple[dict, str]:
        # Java 先更新同一会话行，事务提交前先等待锁，避免读到提交前的旧裁决。
        cur.execute("""SELECT pipeline_status, current_stage FROM design_sessions
                       WHERE id=%s FOR UPDATE""", (self.sid,))
        if cur.fetchone() != ("running", self.stage):
            raise Superseded
        cur.execute("""SELECT id::text, decision, annotations FROM review_records
                       WHERE session_id=%s AND gate IN ('gate1','gate2')
                       ORDER BY decided_at DESC, id DESC LIMIT 1""", (self.sid,))
        review = cur.fetchone()
        if not review or _id(review[0]) != _id(self.review_id) or review[1] != "rejected":
            raise Superseded
        payload = review[2]
        if not isinstance(payload, dict) or payload.get("rework_stage") != self.stage:
            raise Superseded
        cur.execute("""SELECT id::text, content FROM ir_snapshots
                       WHERE session_id=%s AND ir_type=%s AND invalidated_at IS NULL
                         AND NOT EXISTS (SELECT 1 FROM ir_snapshots WHERE session_id=%s
                             AND ir_type=%s AND invalidated_at IS NULL)
                       ORDER BY version DESC LIMIT 1""",
                    (self.sid, "IR" + str(int(self.stage[1]) - 1), self.sid, self.output_type))
        data = cur.fetchone()
        if not data or _id(data[0]) != _id(payload.get("input_snapshot_id")):
            raise Superseded
        if self.input_id is not None and self.input_id != data[0]:
            raise Superseded
        self.input_id = data[0]
        return data[1], review_text(payload)

    def save(self, content: dict) -> int:
        with ir_store._connect() as conn, conn.cursor() as cur:
            # 重新确认后只在同一短事务里写入。不会跨模型调用持有行锁。
            self.read(cur)
            cur.execute("""INSERT INTO ir_snapshots
                         (session_id, ir_type, version, schema_version, content, created_by)
                         SELECT %s, %s, COALESCE(MAX(version),0)+1, %s, %s, %s
                         FROM ir_snapshots WHERE session_id=%s AND ir_type=%s RETURNING version""",
                        (self.sid, self.output_type, SCHEMA_VERSION, json.dumps(content, ensure_ascii=False),
                         self.stage, self.sid, self.output_type))
            return cur.fetchone()[0]

    def current(self) -> bool:
        try:
            with ir_store._connect() as conn, conn.cursor() as cur:
                self.read(cur)
            return True
        except Superseded:
            return False

    def fail(self) -> bool:
        if not self.current():
            raise Superseded
        return True


@contextmanager
def claim(job: Rework):
    # 独立、非池化连接，退出即关闭并释放会话级 advisory lock。计算时保持事务外。
    with ir_store._connect() as conn, conn.cursor() as cur:
        conn.autocommit = True
        cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                    ("rework/" + _id(job.review_id),))
        if not cur.fetchone()[0]:
            raise Superseded
        with conn.transaction():
            data = job.read(cur)
        yield data
