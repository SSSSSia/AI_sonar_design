"""pgvector chunk 向量库封装（T20.2，ADR-020；原 T3.2 Milvus 版退役）。

表 `vec_store`：collection 判别列 + chunk_key(doc_id:chunk_index 主键) +
embedding(pgvector，bge-m3 1024 维) + doc_id/location/text。增量语义：按
(collection, doc_id) 先删后插；检索 top-k，score = 1 - 余弦距离（对齐原 Milvus
COSINE similarity 语义，越大越近）。不可用时如实降级（available() False → 调用方
纯词法路径，链路逐字节不变）。

零新增依赖：向量以 JSON 文本经 %s::vector 转型（不引 pgvector 包）；连接走 house
idiom（psycopg.connect(DATABASE_URL)，同 storage/kb_store 先例）。
"""

from __future__ import annotations

import logging
from typing import Any

import psycopg
from psycopg import errors as pg_errors
from psycopg.rows import dict_row

from app_config import DATABASE_URL, KB_MILVUS_COLLECTION

logger = logging.getLogger("sonarcad.kb.vector")

# 表名（ADR-020 决策 1；collection 为判别列，取代原 Milvus 三 collection）
_VEC_TABLE = "vec_store"
# 进程内已确保集合（DDL 幂等缓存：同集合多次 upsert 不重复建表/建索引）
_ENSURED: set[str] = set()


def _to_pg_vector(vec: list[float]) -> str:
    """float 列表 → pgvector 文本字面量 '[v1,v2,...]'（::vector 转型用）。"""
    return "[" + ",".join(repr(float(v)) for v in vec) + "]"


class ChunkVectorStore:
    """pgvector 薄封装。client 可注入（单测：传 psycopg.Connection 形对象）。"""

    def __init__(self, uri: str | None = None, collection: str | None = None, client: Any = None):
        # uri 形参保留（接口兼容；pgvector 走 DATABASE_URL，本参数忽略）
        self._collection = collection or KB_MILVUS_COLLECTION
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            dsn = DATABASE_URL.replace("+psycopg", "")
            dsn += ("&" if "?" in dsn else "?") + "connect_timeout=3"
            self._client = psycopg.connect(dsn, row_factory=dict_row)
        return self._client

    def available(self) -> bool:
        owned = self._client is None
        try:
            with self._get_client().cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
            return True
        except Exception as exc:
            logger.warning("向量库（pgvector）不可达: %s", exc)
            if owned:
                self._client = None  # 自建坏连接弃置，下次调用重连；注入 client 不动
            return False

    def ensure_collection(self, dim: int) -> None:
        """幂等建表/建索引（collection 为判别列，dim 仅记录）。"""
        if self._collection in _ENSURED:
            return
        client = self._get_client()
        with client.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {_VEC_TABLE} (
                    collection varchar(64) NOT NULL,
                    chunk_key varchar(96) NOT NULL,
                    embedding vector({int(dim)}) NOT NULL,
                    doc_id varchar(64) NOT NULL,
                    location varchar(512),
                    text text,
                    PRIMARY KEY (collection, chunk_key)
                )
            """)
            cur.execute(f"""
                CREATE INDEX IF NOT EXISTS idx_vec_store_hnsw
                ON {_VEC_TABLE} USING hnsw (embedding vector_cosine_ops)
            """)
            cur.execute(f"""
                CREATE INDEX IF NOT EXISTS idx_vec_store_doc
                ON {_VEC_TABLE} (collection, doc_id)
            """)
        client.commit()
        _ENSURED.add(self._collection)
        logger.info("pgvector 集合就绪: %s (dim=%d)", self._collection, dim)

    def upsert_chunks(self, doc_id: str, chunks: list[dict[str, Any]],
                      vectors: list[list[float]]) -> int:
        """增量写入：先按 (collection, doc_id) 删旧再插（§6 ⑥）。返回写入条数。"""
        self.ensure_collection(len(vectors[0]))
        client = self._get_client()
        rows = [
            (
                self._collection,
                f"{doc_id}:{c['chunk_index']}",
                _to_pg_vector(v),
                doc_id,
                c["location"][:512],
                c["text"][:16000],
            )
            for c, v in zip(chunks, vectors)
        ]
        with client.cursor() as cur:
            cur.execute(
                f"DELETE FROM {_VEC_TABLE} WHERE collection = %s AND doc_id = %s",
                (self._collection, doc_id),
            )
            cur.executemany(
                f"""
                INSERT INTO {_VEC_TABLE}
                    (collection, chunk_key, embedding, doc_id, location, text)
                VALUES (%s, %s, %s::vector, %s, %s, %s)
                ON CONFLICT (collection, chunk_key) DO UPDATE
                SET embedding = EXCLUDED.embedding, doc_id = EXCLUDED.doc_id,
                    location = EXCLUDED.location, text = EXCLUDED.text
                """,
                rows,
            )
        client.commit()
        return len(rows)

    def delete_doc(self, doc_id: str) -> int:
        """删除该 doc 全部向量；表/库不可用如实返回 0（对齐旧 Milvus has_collection 行为）。"""
        try:
            client = self._get_client()
            with client.cursor() as cur:
                cur.execute(
                    f"SELECT count(*) AS n FROM {_VEC_TABLE} WHERE collection = %s AND doc_id = %s",
                    (self._collection, doc_id),
                )
                n = int(cur.fetchone()["n"])
                if n == 0:
                    client.commit()
                    return 0
                cur.execute(
                    f"DELETE FROM {_VEC_TABLE} WHERE collection = %s AND doc_id = %s",
                    (self._collection, doc_id),
                )
            client.commit()
            return n
        except pg_errors.UndefinedTable:
            return 0  # 集合从未写入过=无行可删（语义同旧版 has_collection False）
        except Exception as exc:
            logger.warning("向量删除失败（如实降级）: %s", exc)
            return 0

    def search(self, query_vector: list[float], top_k: int = 5,
               doc_ids: list[str] | None = None) -> list[dict[str, Any]]:
        """top-k 检索。返回 [{chunk_key, doc_id, location, text, score}]。

        doc_ids 提供时按文档集合过滤（PHASE-006 库范围下推，D6-2）；空列表 = 不过滤（全量）。
        score = 1 - 余弦距离（对齐原 Milvus COSINE similarity 语义）。
        表缺失=集合从未写入，返回 []（对齐旧版 has_collection False，纯词法降级）。
        """
        qvec = _to_pg_vector(query_vector)
        where = "collection = %s"
        params: list[Any] = [self._collection]
        if doc_ids:
            if len(doc_ids) > 1000:
                logger.warning("向量 doc 集合过滤超 1000 项（%d），性能护栏提示", len(doc_ids))
            where += " AND doc_id = ANY(%s)"
            params.append(doc_ids)
        sql = f"""
            SELECT chunk_key, doc_id, location, text,
                   1 - (embedding <=> %s::vector) AS score
            FROM {_VEC_TABLE}
            WHERE {where}
            ORDER BY embedding <=> %s::vector
            LIMIT %s
        """
        try:
            client = self._get_client()
            with client.cursor() as cur:
                cur.execute(sql, [qvec, *params, qvec, top_k])
                rows = cur.fetchall()
        except pg_errors.UndefinedTable:
            return []
        except Exception as exc:
            logger.warning("向量检索失败（纯词法降级）: %s", exc)
            return []
        return [
            {
                "chunk_key": r["chunk_key"],
                "doc_id": r["doc_id"],
                "location": r["location"],
                "text": r["text"],
                "score": float(r["score"]),
            }
            for r in rows
        ]


# ==================== 迁移辅助（T20.3，迁毕即弃，不进生产路径） ====================

def export_collection_rows(collection: str,
                           milvus_uri: str = "http://localhost:19530") -> list[dict[str, Any]]:
    """从旧 Milvus collection 全量导出行（含向量，单查询；仅迁移脚本调用）。"""
    from pymilvus import MilvusClient

    client = MilvusClient(uri=milvus_uri)
    if not client.has_collection(collection):
        return []
    rows = client.query(collection, filter='doc_id != ""', limit=16384,
                        output_fields=["chunk_key", "doc_id", "location", "text", "vector"])
    return [
        {
            "chunk_key": r.get("chunk_key"),
            "doc_id": r.get("doc_id"),
            "location": r.get("location"),
            "text": r.get("text"),
            "vector": r.get("vector"),
        }
        for r in rows
    ]


def import_rows(collection: str, rows: list[dict[str, Any]]) -> int:
    """行集写入 vec_store（按 doc_id 分组复用 upsert 先删后插，幂等）。返回写入行数。"""
    vs = ChunkVectorStore(collection=collection)
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_doc.setdefault(str(r["doc_id"]), []).append(r)
    total = 0
    for doc_id, grp in by_doc.items():
        chunks = [{"chunk_index": int(str(r["chunk_key"]).rsplit(":", 1)[1]),
                   "location": r.get("location") or "", "text": r.get("text") or ""}
                  for r in grp]
        vs.upsert_chunks(doc_id, chunks, [list(map(float, r["vector"])) for r in grp])
        total += len(grp)
    return total
