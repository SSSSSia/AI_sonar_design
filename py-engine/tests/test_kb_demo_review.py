"""Isolated KB demo checks. No database, cache or external embedding provider."""
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import kb
from kb import index_build
from storage import cache, neo4j_store


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(kb.router)
    with TestClient(app, headers={"X-User-Id": "demo", "X-User-Roles": "admin"}) as http:
        yield http


def test_status_routes_are_unique():
    routes = [route.path for route in kb.router.routes]
    assert routes.count("/kb/status") == routes.count("/kb/cache/status") == 1


def test_ref_requires_an_exact_location(monkeypatch, client):
    monkeypatch.setattr(kb.kb_store, "get_document", lambda _: {"filename": "a.pdf"})
    monkeypatch.setattr(kb.kb_store, "get_chunks", lambda _: [
        {"text": "first", "location": "page1"}, {"text": "second", "location": "page1"},
    ])
    monkeypatch.setattr(kb.kb_store, "_doc_base_tags", lambda _: [])
    assert client.get("/kb/refs?doc_id=a&location=page9").status_code == 404
    assert client.get("/kb/refs?doc_id=a&location=page1").json()["text"] == "first\n\nsecond"


def test_edit_node_admin_validation_and_revision(monkeypatch, client):
    store = MagicMock()
    monkeypatch.setattr(kb, "_graph_store", lambda: store)
    cached = MagicMock(return_value=1)
    monkeypatch.setattr(cache, "invalidate_kb", cached)
    body = {"revision": 0, "label": "Component", "name": "hydrophone", "description": "updated"}
    url = "/kb/graph/nodes/ac"
    assert client.patch(url, json=body, headers={"X-User-Roles": "designer"}).status_code == 403
    for invalid in [{"name": " "}, {"source_doc": "other"}, {"revision": -1}]:
        assert client.patch(url, json={**body, **invalid}).status_code == 422
    store.edit_entity.assert_not_called()
    store.edit_entity.return_value = None
    assert client.patch(url, json=body).status_code == 409
    cached.assert_not_called()
    edited = dict(body, revision=1, key="ac", source_doc="approved")
    store.edit_entity.return_value = edited
    store.refresh_edited_embedding.return_value = False
    assert client.patch(url, json=body).json() == {"node": edited, "embedded": False, "invalidated": True}
    store.edit_entity.assert_called_with(key="ac", actor="demo", **body)
    store.refresh_edited_embedding.assert_called_once_with(edited)
    assert cached.called and store.close.call_count == 2


def test_refresh_is_for_edited_revision_only(monkeypatch):
    from kb import embeddings
    store = neo4j_store.Neo4jStore()
    driver = MagicMock()
    monkeypatch.setattr(store, "_get_driver", lambda: driver)
    monkeypatch.setattr(embeddings, "embed_texts", lambda _: [[1.0, 0.0]])
    session = driver.session.return_value.__enter__.return_value
    session.run.return_value.data.return_value = []
    node = {"key": "ac", "label": "Component", "revision": 3, "name": "hydrophone"}
    assert not store.refresh_edited_embedding(node)
    call = session.run.call_args
    assert call.kwargs["revision"] == 3 and call.kwargs["label"] == "Component"
    assert "edit_revision" in call.args[0] and "$label IN labels(n)" in call.args[0]


def test_explicit_empty_build_never_indexes_other_libraries(monkeypatch):
    monkeypatch.setattr(index_build.kb_store, "list_documents", lambda *_: pytest.fail("unscoped build"))
    assert index_build.build_documents([])["total"] == 0
    row = {"kind": "relation", "etype": "uses", "payload": {"source": "a", "target": "b"}}
    assert 0 < len(index_build._graph_key_of(row)) <= 32
