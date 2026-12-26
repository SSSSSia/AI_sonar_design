"""Project visibility for CAD, tuning and log replay. Only the gateway is public."""
from uuid import UUID

import psycopg
from fastapi import Depends, Header, HTTPException, Request

from api.authz import _roles, require_user, require_writer, require_admin
from storage import ir_store

_TARGET = {
    "sid": "%s::uuid::text",
    "tune_id": "(SELECT design_session_id::text FROM cad_tune_sessions WHERE id=%s::uuid)",
    "proposal_id": "(SELECT session_id::text FROM cad_tune_param_proposals WHERE id=%s::uuid)",
}


def require_project(request: Request, user: str = Depends(require_user),
                    x_user_roles: str | None = Header(default=None)) -> None:
    params = request.path_params
    if request.method == "DELETE" and request.url.path.endswith("/artifacts"):
        # Workflow calls after the session was removed. A gateway user ID is a UUID.
        if user != "system-cleanup":
            raise HTTPException(403, "仅允许会话清理服务调用")
        try:
            UUID(params["sid"])
        except (ValueError, KeyError):
            raise HTTPException(404, "会话不存在") from None
        return
    # Read-only reviewers can request a derived preview for an existing model.
    preview = request.method == "POST" and request.url.path.endswith("/gltf/convert")
    if request.method not in {"GET", "HEAD"} and not preview:
        require_writer(user, x_user_roles)
    key = next((k for k in _TARGET if k in params), None)
    if key is None:
        require_admin(user, x_user_roles)
        return
    if "admin" in _roles(x_user_roles):
        return
    try:
        uid, target = UUID(user), UUID(params[key])
    except ValueError:
        raise HTTPException(404, "会话不存在或无权访问") from None
    try:
        with ir_store._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT can_read_design(%s::uuid, " + _TARGET[key] + ")", (uid, target))
            row = cur.fetchone()
    except psycopg.Error:
        raise HTTPException(503, "暂时无法核实项目权限，请稍后重试") from None
    if not row or row[0] is not True:
        raise HTTPException(404, "会话不存在或无权访问")
