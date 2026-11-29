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
from ir_contract import SCHEMA_VERSION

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
            "SELECT id, pipeline_status, current_stage FROM design_sessions WHERE id = %s",
            (session_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {"id": str(row[0]), "pipeline_status": row[1], "current_stage": row[2]}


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
