"""IR 快照存储（T1.3，A-12）。

worker 与共享存储（PG ir_snapshots 表，V1 建表）的薄封装：
- 读最新快照（A1 读 IR0）
- 追加不可变快照（version 单调递增，UPDATE 语义不存在）
- 会话 current_stage 维护（编排层职责经 REST 回调，算力侧只更新阶段标记）

连接参数来自 app_config.DATABASE_URL（.env）。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

import psycopg

from app_config import DATABASE_URL
from ir_contract import SCHEMA_VERSION, validate_ir

logger = logging.getLogger("sonarcad.ir_store")


def _connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL.replace("+psycopg", ""))


def get_latest_snapshot(session_id: str, ir_type: str) -> Optional[dict[str, Any]]:
    """取某类型最新**未失效**版本快照内容；不存在返回 None。

    T2.2 下游失效语义：驳回标记 invalidated_at 的旧版本对算力侧读不可见
    （审阅/前端经 workflow API 仍可查全部历史——诚实展示）。
    """
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT content FROM ir_snapshots
               WHERE session_id = %s AND ir_type = %s AND invalidated_at IS NULL
               ORDER BY version DESC LIMIT 1""",
            (session_id, ir_type),
        )
        row = cur.fetchone()
    return row[0] if row else None


def get_latest_snapshot_id(session_id: str, ir_type: str) -> Optional[str]:
    """取最新快照行 id（溯源链 ir_snapshot_id 外键引用用，T2.4）。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT id::text FROM ir_snapshots
               WHERE session_id = %s AND ir_type = %s
               ORDER BY version DESC LIMIT 1""",
            (session_id, ir_type),
        )
        row = cur.fetchone()
    return row[0] if row else None


def get_latest_version(session_id: str, ir_type: str) -> int:
    """取最新**未失效**版本号；无快照返回 0（T4.3 cad 预览缓存键用）。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT version FROM ir_snapshots
               WHERE session_id = %s AND ir_type = %s AND invalidated_at IS NULL
               ORDER BY version DESC LIMIT 1""",
            (session_id, ir_type),
        )
        row = cur.fetchone()
    return row[0] if row else 0


def count_snapshots(session_id: str, ir_type: str) -> int:
    """统计某类型全部快照行数（**含已失效**）。

    T19.6（ADR-019 决策 5）rework attempt 计数专用：被驳回标记 invalidated_at 的旧版本
    同样代表一次既成采样，必须计入——否则 gate 驳回 rework 仍算首派（attempt=0），
    codegen 缓存键不变，回声回归。get_latest_version 的未失效过滤正因此不可复用。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM ir_snapshots WHERE session_id = %s AND ir_type = %s",
            (session_id, ir_type),
        )
        row = cur.fetchone()
    return int(row[0]) if row else 0


def get_snapshot(session_id: str, ir_type: str, version: int) -> Optional[dict[str, Any]]:
    """按版本号取快照内容（T8.3 微调上下文：插件拉取指定基线版本产物）；不存在返回 None。

    注意与 get_latest_snapshot 不同：不过滤 invalidated_at——历史版本本就是不可变审计
    对象（A-12），微调回退/对照正是要读它们。
    """
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT content FROM ir_snapshots
               WHERE session_id = %s AND ir_type = %s AND version = %s""",
            (session_id, ir_type, version),
        )
        row = cur.fetchone()
    return row[0] if row else None


def get_snapshot_full(session_id: str, ir_type: str, version: int) -> Optional[dict[str, Any]]:
    """按版本取快照全量行（T15.6/C-1 正式导出按批准组合读取）：content、content::text、
    invalidated_at、created_by；不存在返回 None。

    - content::text = PG jsonb 规范文本，与 Java pgjdbc getString 同源字节——
      sha256(content::text) 即批准组合 content_sha256 口径（ADR-014 §5 修订 1），
      导出侧据此校验「内容与批准时一致」。
    - 不过滤 invalidated_at——失效与否由调用方按组合政策裁决并显性报因（历史版本
      本就是不可变审计对象，A-12）。
    """
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT id::text, version, content, content::text, invalidated_at, created_by
               FROM ir_snapshots WHERE session_id = %s AND ir_type = %s AND version = %s""",
            (session_id, ir_type, version),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "version": row[1],
        "content": row[2],
        "content_text": row[3],
        "invalidated_at": row[4].isoformat() if row[4] else None,
        "created_by": row[5],
    }


def save_snapshot(session_id: str, ir_type: str, content: dict[str, Any], created_by: str) -> int:
    """追加不可变快照，返回版本号（同 (session, type) 内 max+1）。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT COALESCE(MAX(version), 0) FROM ir_snapshots WHERE session_id = %s AND ir_type = %s",
            (session_id, ir_type),
        )
        version = cur.fetchone()[0] + 1
        cur.execute(
            """INSERT INTO ir_snapshots (session_id, ir_type, version, schema_version, content, created_by)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (session_id, ir_type, version, SCHEMA_VERSION, json.dumps(content, ensure_ascii=False), created_by),
        )
    logger.info("IR 快照已追加 session=%s %s v%s by=%s", session_id, ir_type, version, created_by)
    return version


def claim_revalidation(session_id: str) -> bool:
    """仅最新的 IR4 过期或缺失时抢占复验，避免重复点击触发两次 A4。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """WITH latest AS (
                   SELECT DISTINCT ON (ir_type) ir_type, created_at, invalidated_at
                   FROM ir_snapshots WHERE session_id = %s AND ir_type IN ('IR2','IR3','IR4')
                   ORDER BY ir_type, version DESC
               )
               UPDATE design_sessions SET current_stage = 'A4', updated_at = now()
               WHERE id = %s AND pipeline_status = 'paused' AND current_stage = 'gate2'
                 AND (SELECT count(*) FROM latest WHERE ir_type IN ('IR2','IR3')
                      AND invalidated_at IS NULL) = 2
                 AND NOT EXISTS (SELECT 1 FROM latest WHERE ir_type = 'IR4'
                      AND invalidated_at IS NULL AND created_at >=
                      (SELECT max(created_at) FROM latest WHERE ir_type IN ('IR2','IR3')))""",
            (session_id, session_id),
        )
        return cur.rowcount == 1


def update_stage(session_id: str, stage: str) -> None:
    """更新会话当前阶段标记（A1..A5/gate）。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE design_sessions SET current_stage = %s, updated_at = now() WHERE id = %s",
            (stage, session_id),
        )


def get_session(session_id: str) -> Optional[dict[str, Any]]:
    """会话状态行（E1 提案回写校验 pipeline_status 用）。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.id, s.pipeline_status, s.current_stage, p.name
                 FROM design_sessions s LEFT JOIN projects p ON p.id = s.project_id
                WHERE s.id = %s""",
            (session_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {"id": str(row[0]), "pipeline_status": row[1], "current_stage": row[2], "project_name": row[3]}


def get_session_title(session_id: str) -> Optional[str]:
    """会话标题（docgen 封面等展示用）。"""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT title FROM design_sessions WHERE id = %s", (session_id,))
        row = cur.fetchone()
    return row[0] if row else None


def mark_invalidated(session_id: str, ir_types: list[str]) -> list[str]:
    """定向失效（T11.3 E1）：只标 invalidated_at 生命周期元数据，内容不可变（A-12）。

    与 Java IrSnapshotMapper.markInvalidated 同语义的 py 侧入口（E1 确认回写在 py 发起，
    只失效 IR4/IR5 下游，不动 IR2/IR3 本体——区别于审阅关驳回的整批失效）。返回实际失效的类型。
    """
    if not ir_types:
        return []
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE ir_snapshots SET invalidated_at = now() "
            "WHERE session_id = %s AND invalidated_at IS NULL AND ir_type = ANY(%s) "
            "RETURNING ir_type",
            (session_id, ir_types),
        )
        rows = cur.fetchall()
    invalidated = sorted({r[0] for r in rows})
    if invalidated:
        logger.info("IR 定向失效 session=%s types=%s（E1 回写）", session_id, invalidated)
    return invalidated


class RevisionConflict(Exception):
    """当前会话或审批版本与用户看到的状态不再匹配。"""


def _lock_session(cur: psycopg.Cursor, session_id: str):
    # 与审阅事务使用相同顺序，先锁会话，再读快照，避免旧窗口覆盖新一轮结果。
    cur.execute("""SELECT pipeline_status, current_stage FROM design_sessions
                   WHERE id = %s FOR UPDATE""", (session_id,))
    return cur.fetchone()


def commit_ir1_revision(session_id: str, expected_ir1_version: int | None,
                        expected_ir2_version: int | None, objectives: list[dict], missing_items: list[str]
                        ) -> tuple[int, list[str]] | None:
    """仅在 gate1 修订一次。返回新版本和实际失效的类型，事务外再派发 A2。"""
    with _connect() as conn, conn.cursor() as cur:
        state = _lock_session(cur, session_id)
        if state is None:
            return None
        if state != ("paused", "gate1"):
            raise RevisionConflict("仅在方案审阅暂停时可修订需求，请刷新后核对当前阶段。")
        cur.execute("""SELECT version, content FROM ir_snapshots
                       WHERE session_id = %s AND ir_type = 'IR1' AND invalidated_at IS NULL
                       ORDER BY version DESC LIMIT 1""", (session_id,))
        ir1 = cur.fetchone()
        cur.execute("""SELECT version, content FROM ir_snapshots
                       WHERE session_id = %s AND ir_type = 'IR2' AND invalidated_at IS NULL
                       ORDER BY version DESC LIMIT 1""", (session_id,))
        ir2 = cur.fetchone()
        # 无版本号的旧客户端只能修订首轮。即使下一次又停在 gate1，也不能重放旧提交。
        expected = (expected_ir1_version, expected_ir2_version)
        if expected == (None, None):
            expected = (1, 1)
        if not ir1 or not ir2 or (ir1[0], ir2[0]) != expected:
            raise RevisionConflict("需求或方案的版本已变化或失效，请刷新后重新核对。")

        from solver.parameter_policy import state
        resolved = {o["dimension"] for o in objectives if o.get("explicit") is True and state(o) == "explicit"}
        revised = {**ir1[1], "objectives": objectives,
                   "missing_items": [m for m in missing_items if m not in resolved]}
        # Derive provenance only from the locked server snapshot. It never authorizes a value.
        previous_notes = revised.pop("parameter_confirmations", [])
        confirmations = []
        for o in objectives:
            if o.get("explicit") is not True:
                continue
            name = o["dimension"]
            if o in ir1[1].get("objectives", []):
                confirmations.extend(c for c in previous_notes if c["dimension"] == name)
                continue
            for p in ir2[1].get("parameters", []):
                if p.get("name") == name and state(p) in ("reference", "estimate", "inferred"):
                    confirmations.append({"dimension": name, "version": ir2[0], "param_id": p["id"],
                                          "source_ref": p.get("source_ref") or "",
                                          "value": str(p["value"]), "unit": p.get("unit") or ""})
                    break
        if confirmations:
            revised["parameter_confirmations"] = confirmations
        if objectives != ir1[1].get("objectives") and revised.get("brief_notes"):
            # 修订目标后，旧的数字描述不能以背景材料进入新任务。
            previous = {str(o.get("value")) for o in ir1[1].get("objectives", [])
                        if o.get("value") and o not in objectives}
            revised["brief_notes"] = [
                n for n in revised["brief_notes"] if not any(c.isdigit() for c in n["quote"])
                and not any(v in n["quote"] for v in previous)
            ]
        content = validate_ir("IR1", revised)
        cur.execute("""INSERT INTO ir_snapshots
                       (session_id, ir_type, version, schema_version, content, created_by)
                       SELECT %s, 'IR1', COALESCE(MAX(version), 0) + 1, %s, %s, 'user'
                       FROM ir_snapshots WHERE session_id = %s AND ir_type = 'IR1'
                       RETURNING version""",
                    (session_id, SCHEMA_VERSION, json.dumps(content, ensure_ascii=False), session_id))
        version = cur.fetchone()[0]
        cur.execute("""UPDATE ir_snapshots SET invalidated_at = CURRENT_TIMESTAMP
                       WHERE session_id = %s AND invalidated_at IS NULL
                         AND ir_type IN ('IR2','IR3','IR4','IR5') RETURNING ir_type""", (session_id,))
        invalidated = sorted({row[0] for row in cur.fetchall()})
        cur.execute("""UPDATE design_sessions SET pipeline_status = 'running', current_stage = 'A2',
                       updated_at = CURRENT_TIMESTAMP WHERE id = %s""", (session_id,))
    return version, invalidated


def fail_ir1_dispatch(session_id: str, version: int) -> bool:
    """仅标记当前未产出 IR2 的这一轮，保留已提交的用户修订供 RETRY 使用。"""
    with _connect() as conn, conn.cursor() as cur:
        if _lock_session(cur, session_id) != ("running", "A2"):
            return False
        cur.execute("""UPDATE design_sessions SET pipeline_status = 'failed', updated_at = CURRENT_TIMESTAMP
                       WHERE id = %s
                         AND (SELECT MAX(version) FROM ir_snapshots WHERE session_id = %s
                              AND ir_type = 'IR1' AND invalidated_at IS NULL) = %s
                         AND NOT EXISTS (SELECT 1 FROM ir_snapshots WHERE session_id = %s
                                         AND ir_type = 'IR2' AND invalidated_at IS NULL)""",
                    (session_id, session_id, version, session_id))
        return cur.rowcount == 1
