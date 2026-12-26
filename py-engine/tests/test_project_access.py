from unittest.mock import MagicMock
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import psycopg
import pytest

from api.project_access import require_project

app = FastAPI(dependencies=[Depends(require_project)])
for method, path in [("GET","/sessions/{sid}"), ("POST","/tune/{tune_id}"),
                     ("POST","/proposals/{proposal_id}"), ("DELETE","/sessions/{sid}/artifacts"),
                     ("POST","/sessions/{sid}/gltf/convert"), ("GET","/search")]:
    app.add_api_route(path, lambda: {"ok": True}, methods=[method])
client = TestClient(app)
sid, user = str(uuid4()), str(uuid4())
headers = {"X-User-Id":user,"X-User-Roles":"designer"}


@pytest.mark.parametrize("verb,route,owned_by", [
    ("GET", "/sessions/", "%s::uuid::text"),
    ("POST","/tune/","cad_tune_sessions"),
    ("POST","/proposals/","cad_tune_param_proposals"),
])
def test_project_membership_is_checked_on_each_request(monkeypatch, verb, route, owned_by):
    connect = MagicMock()
    monkeypatch.setattr("api.project_access.ir_store._connect", connect)
    cur = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cur.fetchone.side_effect = [(True,), (False,), psycopg.OperationalError("down")]
    for code in (200, 404, 503):
        assert client.request(verb, route+sid, headers=headers).status_code == code
    sql, args = cur.execute.call_args.args
    assert owned_by in sql and "can_read_design" in sql
    assert list(map(str, args)) == [user, sid]


def test_read_only_preview_still_needs_membership(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr("api.project_access.ir_store._connect", connect)
    cur = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cur.fetchone.side_effect = [(False,), (True,)]
    for code in (404, 200):
        res = client.post(f"/sessions/{sid}/gltf/convert", headers={**headers,"X-User-Roles":"viewer"})
        assert res.status_code == code


def test_role_and_cleanup_boundary():
    admin = {**headers,"X-User-Roles":"admin"}
    assert client.get("/sessions/"+sid).status_code == 401
    assert client.post("/tune/"+sid, headers={**headers,"X-User-Roles":"viewer"}).status_code == 403
    assert client.get("/search",headers=headers).status_code == 403
    assert client.get("/search",headers=admin).status_code == 200
    route = f"/sessions/{sid}/artifacts"
    assert client.delete(route,headers=admin).status_code == 403
    assert client.delete(route,headers={"X-User-Id":"system-cleanup"}).status_code == 200
