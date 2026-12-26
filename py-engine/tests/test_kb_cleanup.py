"""清理故障注入。SQL 由 SQLite 执行，外部服务及 PG 锁由测试替代。"""
from contextlib import contextmanager
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import kb
from kb import index_build
from kb.vector_store import ChunkVectorStore
from storage import kb_cleanup, kb_store, neo4j_store


class Cursor:
    def __init__(self, db):
        self.db = db

    def execute(self, sql, values=()):
        self.rows = self.db.execute(sql.replace("%s", "?"), values)

    def fetchone(self):
        r = self.rows.fetchone()
        if r and "remaining" in r.keys():
            return {**r, "remaining": json.loads(r["remaining"])}
        return r

    def fetchall(self):
        return list(iter(self.fetchone, None))


@pytest.fixture
def case(tmp_path, monkeypatch):
    path = tmp_path / "docs.db"
    db = sqlite3.connect(path, isolation_level=None)
    db.executescript("""
        CREATE TABLE kb_documents(doc_id TEXT PRIMARY KEY, filename TEXT, bucket TEXT, object_key TEXT);
        CREATE TABLE kb_document_cleanup(doc_id TEXT PRIMARY KEY, bucket TEXT, object_key TEXT,
            remaining TEXT, touched_at TEXT DEFAULT CURRENT_TIMESTAMP, attempts INT DEFAULT 0);
        INSERT INTO kb_documents VALUES ('d','file.txt','kb-docs','kb/file.txt');
    """)
    c = SimpleNamespace(db=db, busy=False)

    class Conn:
        autocommit = False

        @contextmanager
        def cursor(self):
            connection = sqlite3.connect(path, isolation_level=None if self.autocommit else "")
            connection.row_factory = sqlite3.Row
            connection.create_function("hashtextextended", 2, lambda name, _: name)
            for lock in ("pg_try_advisory_lock", "pg_try_advisory_xact_lock"):
                connection.create_function(lock, 1, lambda key: not c.busy)
            try:
                with connection:
                    yield Cursor(connection)
            finally:
                connection.close()

    @contextmanager
    def connect():
        yield Conn()

    monkeypatch.setattr(kb_store, "_connect", connect)
    monkeypatch.setattr(kb_store, "_invalidate_kb_cache", Mock())
    c.remove = Mock()
    c.vectors = Mock(return_value=0)
    c.graph = Mock()
    c.graph.deprecate_by_source_doc.return_value = 2
    monkeypatch.setattr("storage.object_store.remove_object", c.remove)
    monkeypatch.setattr(index_build, "delete_doc_vectors", c.vectors)
    monkeypatch.setattr(neo4j_store, "Neo4jStore", lambda: c.graph)
    app = FastAPI()
    app.include_router(kb.router)
    try:
        with TestClient(app, headers={"X-User-Id": "demo", "X-User-Roles": "admin"}) as client:
            c.client = client
            yield c
    finally:
        db.close()


def test_failure_then_retry_only_unconfirmed_steps(case):
    case.vectors.side_effect = ["skipped: unavailable", 0]
    case.graph.available.side_effect = [False, True]
    result = case.client.delete("/kb/documents/d")
    assert result.status_code == 200 and result.json()["remaining"] == ["vectors", "graph"]
    case.remove.assert_called_once_with("kb-docs", "d/file.txt")
    assert not case.db.execute("SELECT * FROM kb_documents").fetchall()
    pending = case.client.get("/kb/document-cleanups").json()["pending"]
    assert len(pending) == 1 and pending[0]["filename"] == "file.txt" and pending[0]["attempts"] == 1
    assert "bucket" not in pending[0] and "object_key" not in pending[0]
    url = "/kb/document-cleanups/d/retry"
    for _ in range(2):
        assert case.client.post(url).json()["remaining"] == []
    case.remove.assert_called_once()
    assert case.vectors.call_count == 2
    case.graph.deprecate_by_source_doc.assert_called_once_with("d")
    assert kb_cleanup.pending() == []


def test_busy_or_uncommitted_inventory_cannot_destroy_source(case):
    case.busy = True
    assert case.client.delete("/kb/documents/d").status_code == 409
    assert index_build.build_one("d")["error"]
    case.busy = False
    case.db.execute("DROP TABLE kb_document_cleanup")
    with pytest.raises(sqlite3.OperationalError):
        kb_store.delete_document("d")
    assert case.db.execute("SELECT doc_id FROM kb_documents").fetchone() == ("d",)
    case.remove.assert_not_called()


def test_crash_after_commit_and_shared_object(case):
    case.db.execute("INSERT INTO kb_documents VALUES ('other','file.txt','kb-docs','d/file.txt')")
    assert kb_store.delete_document("d")
    assert kb_cleanup.pending()[0]["attempts"] == 0
    assert kb_cleanup.retry("d")["cleanup"]["minio"] == "shared"
    case.remove.assert_not_called()
    case.remove.side_effect = [TimeoutError("private detail"), None]
    result = case.client.delete("/kb/documents/other")
    assert result.json()["remaining"] == ["minio"] and "private detail" not in result.text
    assert not kb_cleanup.retry("other")["remaining"]
    assert case.remove.call_count == 2
    assert case.graph.deprecate_by_source_doc.call_count == 2


def test_admin_only(case):
    role = {"X-User-Roles": "designer"}
    assert case.client.post("/kb/document-cleanups/d/retry", headers=role).status_code == 403
    assert case.client.get("/kb/document-cleanups", headers=role).status_code == 403
    assert case.client.delete("/kb/documents/d", headers=role).status_code == 403
    case.remove.assert_not_called()


def test_vector_outage_does_not_look_like_zero_rows():
    client = Mock()
    client.cursor.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        ChunkVectorStore(client=client).delete_doc("d")


def test_shared_graph_owner_requires_confirmed_indexed_extraction():
    base = {"kind": "entity", "etype": "Component", "graph_key": "K", "payload": {"description": "other"}}
    entities, rels = neo4j_store._surviving_sources([
        {**base, "doc_id": "deleted"},
        {**base, "doc_id": "not-indexed", "graph_key": None},
        {**base, "doc_id": "other"},
        {**base, "kind": "relation", "doc_id": "other", "payload": {"source": "A", "target": "B"}},
    ], "deleted")
    assert entities == {"Component:K": {"doc": "other", "description": "other"}}
    assert len(rels) == 1 and next(iter(rels.values()))["doc"] == "other"
