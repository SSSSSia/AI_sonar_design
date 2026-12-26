"""文档清理补偿。仅处理已提交的删除清单，不接受客户端传入存储位置。"""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager

from storage import kb_store

logger = logging.getLogger("sonarcad.kb.cleanup")
STEPS = ("minio", "vectors", "graph")


class Busy(Exception):
    """同一文档正在上传、构建或清理。"""


def lock(cur, doc_id: str, *, transaction=False):
    function = "pg_try_advisory_xact_lock" if transaction else "pg_try_advisory_lock"
    cur.execute(f"SELECT {function}(hashtextextended(%s,0)) AS acquired", ("kb/doc/" + doc_id,))
    if not cur.fetchone()["acquired"]:
        raise Busy


@contextmanager
def exclusive(doc_id: str):
    # 连接退出时自动释放会话锁，跨网络调用不持有数据库行锁或未提交事务。
    with kb_store._connect() as conn, conn.cursor() as cur:
        conn.autocommit = True
        lock(cur, doc_id)
        yield cur


def actual_key(row: dict) -> str:
    """早期上传器和首样脚本曾把记录键和实际写入键分开。"""
    name = row["filename"]
    if row["object_key"] in (f"kb/{name}", f"first-sample/{name}"):
        return f"{row['doc_id']}/{name}"
    return row["object_key"]


def pending() -> list[dict]:
    with kb_store._connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT doc_id, object_key, remaining, touched_at, attempts
                       FROM kb_document_cleanup ORDER BY touched_at DESC, doc_id""")
        return [dict(doc_id=r["doc_id"], filename=r["object_key"].rsplit("/", 1)[-1],
                     remaining=r["remaining"], touched_at=r["touched_at"], attempts=r["attempts"])
                for r in cur.fetchall()]


def _cleanup(cur, row: dict, step: str):
    doc_id = row["doc_id"]
    if step == "minio":
        from storage import object_store

        cur.execute("""SELECT doc_id,filename,object_key FROM kb_documents WHERE bucket=%s
                       AND (object_key=%s OR doc_id=%s)""",
                    (row["bucket"], row["object_key"], row["object_key"].split("/", 1)[0]))
        if any(actual_key(doc) == row["object_key"] for doc in cur.fetchall()):
            return "shared"  # 最后一个引用者删除时负责清理
        object_store.remove_object(row["bucket"], row["object_key"])
        return True
    if step == "vectors":
        from kb import index_build

        return index_build.delete_doc_vectors(doc_id)
    if step == "graph":
        from storage.neo4j_store import Neo4jStore

        # 共享节点的接管方可能同时被删除。串行移交，防止后到者接回已删除的来源。
        cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", ("kb/graph/cleanup",))
        if not cur.fetchone()["acquired"]:
            return "pending"
        store = Neo4jStore()
        try:
            if not store.available():
                return "pending"
            return store.deprecate_by_source_doc(doc_id)
        finally:
            store.close()
    raise ValueError("未知清理步骤")


def retry(doc_id: str) -> dict:
    """每步立即提交进度。宕机落在外部调用与更新之间时，允许幂等重试该步。"""
    with exclusive(doc_id) as cur:
        cur.execute("""UPDATE kb_document_cleanup SET attempts=attempts+1,touched_at=CURRENT_TIMESTAMP
                       WHERE doc_id=%s RETURNING doc_id,bucket,object_key,remaining""", (doc_id,))
        row = cur.fetchone()
        if not row:
            return {"doc_id": doc_id, "cleanup": {}, "remaining": []}
        remaining = list(row["remaining"])
        results = {}
        for step in row["remaining"]:
            try:
                result = _cleanup(cur, row, step)
            except Exception as exc:
                logger.warning("清理待重试 doc_id=%s step=%s error=%s", doc_id, step, type(exc).__name__)
                result = "pending"
            if result is True or (type(result) is int and result >= 0) or result == "shared":
                remaining.remove(step)
                if remaining:
                    cur.execute("""UPDATE kb_document_cleanup SET remaining=%s,touched_at=CURRENT_TIMESTAMP
                                   WHERE doc_id=%s""", (json.dumps(remaining), doc_id))
                else:
                    cur.execute("DELETE FROM kb_document_cleanup WHERE doc_id=%s", (doc_id,))
                results[step] = result
            else:
                results[step] = "pending"
        return {"doc_id": doc_id, "cleanup": results, "remaining": remaining}
