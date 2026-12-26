"""Write alongside the snapshot using its cursor. Workflow owns delivery and retries."""
from uuid import UUID, uuid4


def enqueue(cur, sid: str, stage: str, input_id: str) -> str:
    if stage not in {"A1", "A2", "A3", "A4", "A5"}:
        raise ValueError("未知的设计阶段")
    task = str(uuid4())
    cur.execute(
        """INSERT INTO workflow_outbox(id,session_id,stage,input_id,ir2_id)
           SELECT %s, s.session_id, %s, s.id,
             CASE WHEN %s::text = 'A4' THEN
                (SELECT id FROM ir_snapshots WHERE session_id=s.session_id AND ir_type='IR2'
                 AND invalidated_at IS NULL ORDER BY version DESC LIMIT 1)
             END
           FROM ir_snapshots s WHERE s.id=%s AND s.session_id=%s AND s.ir_type=%s
           AND s.invalidated_at IS NULL
           AND s.version=(SELECT max(version) FROM ir_snapshots WHERE session_id=s.session_id
                          AND ir_type=s.ir_type)""",
        (task, stage, stage, str(UUID(str(input_id))), str(UUID(str(sid))), f"IR{int(stage[1])-1}"),
    )
    if cur.rowcount != 1:
        raise ValueError("派发输入已更新或失效，请刷新后重试。")
    return task
