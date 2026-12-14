# -*- coding: utf-8 -*-
"""T20.3 一次性迁移：Milvus 三 collection → PG vec_store（ADR-020 决策 3）。

前置：旧 Milvus 容器仍在跑、pgvector 镜像的 postgres 已就绪。
用法：python scripts/migrate_vectors_to_pg.py [--verify-only]
流程：逐 collection 导出（含向量）→ import_rows 入库 → 行数对账；幂等（按 doc 先删后插）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py-engine"))

COLLECTIONS = ["kb_chunks", "ref_scripts_vec", "ref_visuals"]  # app_config 三个集合名


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify-only", action="store_true", help="只对账不写入")
    args = ap.parse_args()

    from kb.vector_store import ChunkVectorStore, export_collection_rows, import_rows

    ok = True
    for coll in COLLECTIONS:
        rows = export_collection_rows(coll)
        if args.verify_only:
            with ChunkVectorStore(collection=coll)._get_client().cursor() as cur:
                cur.execute("SELECT count(*) AS n FROM vec_store WHERE collection = %s", (coll,))
                pg_n = int(cur.fetchone()["n"])
        else:
            pg_n = import_rows(coll, rows) if rows else 0
        status = "PASS" if pg_n == len(rows) else "FAIL"
        if status == "FAIL":
            ok = False
        print(f"[{status}] {coll}: milvus={len(rows)} pg={pg_n}")
        if rows and not args.verify_only:
            sample = rows[0]
            print(f"  sample: chunk_key={sample['chunk_key']} dim={len(sample['vector'])} "
                  f"doc={sample['doc_id']}")
    print(json.dumps({"ok": ok}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
