"""浏览器会话历史与操作日志 API 路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ..core import db, launcher, security
from ..core.profile_helpers import raise_launch_error

router = APIRouter(tags=["sessions-logs"])


@router.get("/api/v1/sessions")
def list_sessions(request: Request, profile_id: str = "", page: int = 1, page_size: int = 50):
    allowed = security.allowed_profile_ids_for_auth(getattr(request.state, "auth", None))
    where_parts: list[str] = []
    params: list[object] = []
    if profile_id:
        where_parts.append("profile_id=?")
        params.append(profile_id)
    if allowed is not None:
        allowed_sorted = sorted(allowed)
        where_parts.append(f"profile_id IN ({','.join('?' for _ in allowed_sorted)})")
        params.extend(allowed_sorted)
    where = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
    offset = max(page - 1, 0) * page_size
    with db.session() as conn:
        rows = conn.execute(
            f"SELECT * FROM sessions{where} ORDER BY started_at DESC LIMIT ? OFFSET ?",
            (*params, page_size, offset),
        ).fetchall()
    return {"data": [dict(row) for row in rows]}


@router.get("/api/v1/sessions/{session_id}")
def get_session(session_id: str, request: Request):
    with db.session() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "SESSION_NOT_FOUND", "message": "会话不存在"})
    ok_acl, acl_code, acl_msg = security.check_profile_acl(getattr(request.state, "auth", None), [str(row["profile_id"])])
    if not ok_acl:
        raise HTTPException(403, detail={"code": acl_code, "message": acl_msg, "required_scope": "profile-acl"})
    return {"data": dict(row)}


@router.post("/api/v1/sessions/{session_id}/stop")
def stop_session(session_id: str, request: Request):
    with db.session() as conn:
        row = conn.execute("SELECT profile_id FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is not None:
        ok_acl, acl_code, acl_msg = security.check_profile_acl(getattr(request.state, "auth", None), [str(row["profile_id"])])
        if not ok_acl:
            raise HTTPException(403, detail={"code": acl_code, "message": acl_msg, "required_scope": "profile-acl"})
    try:
        return {"data": launcher.stop(session_id)}
    except launcher.LaunchError as exc:
        raise_launch_error(exc)


@router.get("/api/v1/logs")
def list_logs(response: Response, page: int = 1, page_size: int = 50, action: str = ""):
    where, params = "", []
    if action:
        where = " WHERE action LIKE ?"
        params.append(f"%{action}%")
    offset = max(page - 1, 0) * page_size
    with db.session() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM logs{where}", params).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM logs{where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, page_size, offset),
        ).fetchall()
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Page"] = str(page)
    response.headers["X-Page-Size"] = str(page_size)
    return {"data": [dict(row) for row in rows]}
