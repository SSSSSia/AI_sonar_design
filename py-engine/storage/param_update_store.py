# -*- coding: utf-8 -*-
"""E1 正向参数更新存储（T12.2）：cad_param_updates 表（biz V16）。

每次人工操作都是新链。一次确认内的多项共用 IR2 版本和深度。
后续出现自动联动时，只能从其明确的父操作获取深度。
"""

from __future__ import annotations

import uuid as _uuid
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app_config import DATABASE_URL

MAX_PROPAGATION_DEPTH = 3


def _connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL.replace("+psycopg", ""), row_factory=dict_row)


def _clean(value: Any) -> Any:
    if isinstance(value, _uuid.UUID):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _clean_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    return {k: _clean(v) for k, v in row.items()} if row else None


def record_batch(cur, session_id: str, changes: list[dict], ir2_version: int,
                 created_by: str, origin: str) -> None:
    """调用方持有会话锁，与 IR2 和派发记录同时提交。"""
    depth = next_depth_or_raise()
    for change in changes:
        cur.execute(
            """INSERT INTO cad_param_updates
               (session_id, param_id, old_value, new_value, unit, reason, origin, depth,
                ir2_version, created_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (session_id, change["param_id"], change["old_value"], change["new_value"],
             change["unit"], change.get("reason"), origin, depth,
             ir2_version, created_by),
        )


def list_for_session(session_id: str, limit: int = 50) -> list[dict[str, Any]]:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM cad_param_updates WHERE session_id = %s "
            "ORDER BY created_at DESC LIMIT %s",
            (session_id, limit),
        )
        return [_clean_row(r) for r in cur.fetchall()]


def next_depth_or_raise(*, parent_depth: int = 0) -> int:
    depth = parent_depth + 1
    if depth > MAX_PROPAGATION_DEPTH:
        raise ValueError(
            f"已达最大传播深度（{MAX_PROPAGATION_DEPTH}）：连锁参数变更过长，"
            "请走审阅关驳回返工或人工重新建模（Origin Lock 抑制语义）")
    return depth
