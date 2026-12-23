"""AI 网页环境一致性工作台与五项体检 API 路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from moltskin.services.core import ai_web_ops, security

router = APIRouter(tags=["ai-web"])


@router.get("/api/v1/ai-web")
def api_list_ai_web(request: Request, platform: str = "all", grade: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    dash = ai_web_ops.list_dashboard(platform=platform, grade_filter=grade)
    if allowed is not None:
        windows = [w for w in (dash.get("windows") or []) if str(w.get("profile_id") or "") in allowed]
        counts: dict[str, int] = {}
        for w in windows:
            for p in (w.get("platforms") or [w.get("platform")]):
                if p:
                    counts[str(p)] = counts.get(str(p), 0) + 1
        catalog = [
            {**c, "count": counts.get(str(c.get("key") or ""), 0)}
            for c in (dash.get("catalog") or [])
        ]
        dash = {**dash, "catalog": catalog, "total_count": len(windows), "windows": windows}
    return {"data": dash}


@router.post("/api/v1/ai-web", status_code=201)
def api_create_ai_web(request: Request, payload: dict[str, Any]):
    body = payload or {}
    existing_pid = str(body.get("profile_id") or "").strip()
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(existing_pid,) if existing_pid else (),
        require_unscoped=not bool(existing_pid),
    )
    try:
        return {"data": ai_web_ops.create_stable_window(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ai-web/{profile_id}")
def api_update_ai_web(request: Request, profile_id: str, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    try:
        return {"data": ai_web_ops.update_guard_settings(profile_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ai-web/check-all")
def api_check_all_ai_web(request: Request, payload: dict[str, Any] | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    body = payload or {}
    platform = str(body.get("platform") or "all")
    if allowed is None:
        return {"data": ai_web_ops.check_all_ai_windows(platform=platform)}
    dash = ai_web_ops.list_dashboard(platform=platform)
    reports: list[dict[str, Any]] = []
    pass_cnt = warn_cnt = block_cnt = 0
    for w in dash.get("windows") or []:
        pid = str(w.get("profile_id") or "")
        if pid not in allowed:
            continue
        rep = ai_web_ops.check_ai_window(pid, probe_direct=True)
        reports.append(rep)
        if rep["verdict"] == "pass":
            pass_cnt += 1
        elif rep["verdict"] == "warn":
            warn_cnt += 1
        else:
            block_cnt += 1
    return {
        "data": {
            "checked_count": len(reports),
            "pass_count": pass_cnt,
            "warn_count": warn_cnt,
            "block_count": block_cnt,
            "reports": reports,
        }
    }


@router.post("/api/v1/ai-web/{profile_id}/check")
def api_check_ai_web(request: Request, profile_id: str):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    try:
        return {"data": ai_web_ops.check_ai_window(profile_id)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ai-web/{profile_id}/harden")
def api_harden_ai_web(request: Request, profile_id: str, payload: dict[str, Any] | None = None):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    try:
        return {"data": ai_web_ops.harden_window(profile_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.delete("/api/v1/ai-web/{profile_id}")
def api_delete_ai_web(request: Request, profile_id: str):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    ok = ai_web_ops.remove_from_ai_guard(profile_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "窗口不存在"}})
    return {"data": {"deleted": True, "profile_id": profile_id}}


@router.post("/api/v1/ai-web/export")
def api_export_ai_web(request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    raw_ids = body.get("profile_ids")
    ids = [str(x).strip() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else None
    include_proxy_secret = bool(body.get("include_proxy_secret", True))
    include_cookies = bool(body.get("include_cookies", True))
    req_scopes: list[str] = []
    if include_cookies:
        req_scopes.append("cookies")
    if include_proxy_secret:
        req_scopes.append("vault")
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=ids or (),
        require_scopes=req_scopes,
    )
    eff_ids = ids or (sorted(allowed) if allowed is not None else None)
    try:
        bundle = ai_web_ops.export_ai_environments(
            profile_ids=eff_ids,
            platform=str(body.get("platform") or "all"),
            include_proxy_secret=include_proxy_secret,
            include_cookies=include_cookies,
        )
        return {"data": bundle}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "EXPORT_EMPTY", "message": str(exc)}})


@router.post("/api/v1/ai-web/import")
def api_import_ai_web(request: Request, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        res = ai_web_ops.import_ai_environments(payload or {})
        return {"data": res}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "IMPORT_INVALID", "message": str(exc)}})
