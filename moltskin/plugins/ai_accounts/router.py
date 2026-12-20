"""FastAPI router for the ``ai_accounts`` loadable plugin."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from moltskin.services.core import security, window_manager
from moltskin.services.core.cookies import CookieImportError

from . import store

router = APIRouter(prefix="/api/v1/ext/ai-accounts", tags=["plugin-ai-accounts"])


def _enforce_auth(
    request: Request,
    *,
    profile_id: str | None = None,
    account_id: str | None = None,
    require_cookies_scope: bool = False,
    require_unscoped: bool = False,
) -> frozenset[str] | None:
    """Enforce per-profile ACL and explicit ``cookies`` scope across plugin routes."""
    auth = getattr(request.state, "auth", None)
    allowed = security.allowed_profile_ids_for_auth(auth)

    if require_cookies_scope and auth is not None:
        if "cookies" not in auth.scopes and "admin" not in auth.scopes:
            raise HTTPException(
                403,
                detail={"code": "SCOPE_DENIED", "message": "当前 token 缺少所需权限 scope: cookies"},
            )

    if require_unscoped and allowed is not None:
        raise HTTPException(
            403,
            detail={"code": "PROFILE_ACL_DENIED", "message": "当前受限环境白名单 token 不允许执行此全局操作"},
        )

    if profile_id is not None and allowed is not None and profile_id not in allowed:
        raise HTTPException(
            403,
            detail={"code": "PROFILE_ACL_DENIED", "message": f"当前 token 无权访问环境 {profile_id}"},
        )

    if account_id is not None and allowed is not None:
        bound_pid = store.get_account_profile_id(account_id)
        if bound_pid is not None and bound_pid not in allowed:
            raise HTTPException(
                403,
                detail={"code": "PROFILE_ACL_DENIED", "message": f"当前 token 无权访问环境 {bound_pid}"},
            )

    return allowed


@router.get("/state")
def api_get_state(request: Request, provider_id: str = "all", q: str = ""):
    allowed = _enforce_auth(request)
    return {"data": store.list_workspace_state(provider_id=provider_id, query=q, allowed_profile_ids=allowed)}


@router.get("/overview")
def api_get_overview(request: Request):
    allowed = _enforce_auth(request)
    return {"data": store.get_overview(allowed_profile_ids=allowed)}


@router.post("/accounts", status_code=201)
def api_create_account(payload: dict[str, Any], request: Request):
    body = payload or {}
    existing_pid = str(body.get("profile_id") or "").strip()
    has_cookies = body.get("cookies") not in (None, "")
    _enforce_auth(
        request,
        profile_id=existing_pid or None,
        require_unscoped=not bool(existing_pid),
        require_cookies_scope=has_cookies,
    )
    try:
        return {"data": store.create_account(body)}
    except (ValueError, CookieImportError) as exc:
        raise HTTPException(422, detail={"code": "INVALID_INPUT", "message": str(exc)}) from exc


@router.post("/accounts/discover")
def api_discover_accounts(request: Request):
    allowed = _enforce_auth(request)
    return {"data": store.discover_existing_profiles(allowed_profile_ids=allowed)}


@router.patch("/accounts/{account_id}")
def api_update_account(account_id: str, payload: dict[str, Any], request: Request):
    body = payload or {}
    has_cookies = body.get("cookies") not in (None, "")
    _enforce_auth(request, account_id=account_id, require_cookies_scope=has_cookies)
    try:
        return {"data": store.update_account(account_id, body)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except (ValueError, CookieImportError) as exc:
        raise HTTPException(422, detail={"code": "INVALID_INPUT", "message": str(exc)}) from exc


@router.delete("/accounts/{account_id}")
def api_delete_account(account_id: str, request: Request, trash_profile: bool = False):
    _enforce_auth(request, account_id=account_id)
    try:
        return {"data": store.remove_account(account_id, trash_profile=trash_profile)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/refresh")
def api_refresh_account(account_id: str, request: Request, payload: dict[str, Any] | None = None):
    _enforce_auth(request, account_id=account_id)
    body = payload or {}
    allow_net = bool(body.get("allow_network", True))
    try:
        return {"data": store.refresh_account_quota(account_id, allow_network=allow_net)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/refresh-all")
def api_refresh_all(request: Request, payload: dict[str, Any] | None = None):
    allowed = _enforce_auth(request)
    body = payload or {}
    provider_id = str(body.get("provider_id") or "all")
    allow_net = bool(body.get("allow_network", True))
    return {"data": store.refresh_all_quotas(provider_id=provider_id, allow_network=allow_net, allowed_profile_ids=allowed)}


@router.post("/smart-switch")
def api_smart_switch(payload: dict[str, Any], request: Request):
    allowed = _enforce_auth(request)
    body = payload or {}
    provider_id = str(body.get("provider_id") or "").strip().lower()
    if not provider_id:
        raise HTTPException(422, detail={"code": "MISSING_PROVIDER", "message": "请指定需要切号的 AI 平台"})
    try:
        return {
            "data": store.smart_switch(
                provider_id,
                exclude_account_id=str(body.get("exclude_account_id") or ""),
                open_browser=bool(body.get("open_browser", False)),
                allowed_profile_ids=allowed,
            )
        }
    except ValueError as exc:
        raise HTTPException(404, detail={"code": "NO_CANDIDATES", "message": str(exc)}) from exc


@router.post("/sort-by-quota")
def api_sort_by_quota(request: Request, payload: dict[str, Any] | None = None):
    allowed = _enforce_auth(request)
    body = payload or {}
    provider_id = str(body.get("provider_id") or "all").strip().lower() or "all"
    return {"data": store.sort_by_quota(provider_id=provider_id, allowed_profile_ids=allowed)}


@router.post("/accounts/{account_id}/pin")
def api_pin_account(account_id: str, payload: dict[str, Any], request: Request):
    _enforce_auth(request, account_id=account_id)
    try:
        return {"data": store.set_pinned(account_id, bool((payload or {}).get("pinned", True)))}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/cooldown")
def api_cooldown_account(account_id: str, request: Request, payload: dict[str, Any] | None = None):
    _enforce_auth(request, account_id=account_id)
    mins = int((payload or {}).get("minutes", 15))
    try:
        return {"data": store.set_cooldown(account_id, minutes=mins)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/activate")
def api_activate_embed_session(account_id: str, request: Request):
    allowed = _enforce_auth(request, account_id=account_id)
    try:
        return {"data": store.activate_embed_session(account_id, allowed_profile_ids=allowed)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except PermissionError as exc:
        raise HTTPException(403, detail={"code": "FORBIDDEN", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, detail={"code": "LAUNCH_FAILED", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/dock")
async def api_dock_account_window(account_id: str, request: Request, payload: dict[str, Any] | None = None):
    allowed = _enforce_auth(request, account_id=account_id)
    body = payload or {}
    bounds = body.get("bounds")
    force_bounds = bool(body.get("force_bounds", False))
    t0 = time.monotonic()
    try:
        # Fast main-thread warm switch (<5ms on macOS; avoids AppKit's 1000ms off-main-thread stall).
        fast = store.try_fast_dock_focus(
            account_id,
            bounds=bounds,
            force_bounds=force_bounds,
            allowed_profile_ids=allowed,
        )
        if fast is not None:
            return {"data": fast}
        res = await run_in_threadpool(
            store.dock_account_window,
            account_id,
            bounds=bounds,
            force_bounds=force_bounds,
            defer_focus=True,
            allowed_profile_ids=allowed,
        )
        pdir = store.get_account_profile_dir(account_id)
        if pdir is not None and not res.get("focused"):
            res["focused"] = window_manager.bring_profile_to_front(pdir)
            res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"data": res}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except PermissionError as exc:
        raise HTTPException(403, detail={"code": "FORBIDDEN", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, detail={"code": "DOCK_FAILED", "message": str(exc)}) from exc


@router.post("/dock/panel")
def api_dock_panel_bounds(request: Request, payload: dict[str, Any] | None = None):
    _enforce_auth(request)
    body = payload or {}
    bounds = body.get("bounds")
    if not isinstance(bounds, dict):
        raise HTTPException(422, detail={"code": "INVALID_BOUNDS", "message": "缺少面板窗口坐标参数"})
    return {"data": window_manager.set_panel_window_bounds(bounds)}


@router.post("/warm-pool/release")
def api_release_warm_pool(request: Request, payload: dict[str, Any] | None = None):
    allowed = _enforce_auth(request)
    keep_id = str((payload or {}).get("keep_account_id") or "").strip()
    return {"data": store.release_warm_pool(keep_account_id=keep_id, allowed_profile_ids=allowed)}


@router.post("/accounts/{account_id}/clear-session")
def api_clear_session(account_id: str, request: Request, payload: dict[str, Any] | None = None):
    _enforce_auth(request, account_id=account_id, require_cookies_scope=True)
    relaunch = bool((payload or {}).get("relaunch", True))
    try:
        return {"data": store.clear_session_and_relogin(account_id, relaunch=relaunch)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.get("/accounts/{account_id}/cookies")
def api_export_account_cookies(account_id: str, request: Request, format: str = "header"):
    _enforce_auth(request, account_id=account_id, require_cookies_scope=True)
    try:
        return {"data": store.export_account_cookies(account_id, fmt=format)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/providers", status_code=201)
def api_create_custom_provider(payload: dict[str, Any], request: Request):
    _enforce_auth(request, require_unscoped=True)
    try:
        return {"data": store.create_custom_provider(payload or {})}
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_PROVIDER", "message": str(exc)}) from exc


@router.delete("/providers/{provider_id}")
def api_delete_custom_provider(provider_id: str, request: Request):
    _enforce_auth(request, require_unscoped=True)
    try:
        return {"data": store.delete_custom_provider(provider_id)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "BUILTIN_PROVIDER", "message": str(exc)}) from exc


@router.get("/settings")
def api_get_settings(request: Request):
    _enforce_auth(request)
    return {"data": store.get_plugin_settings()}


@router.put("/settings")
def api_update_settings(payload: dict[str, Any], request: Request):
    _enforce_auth(request, require_unscoped=True)
    return {"data": store.update_plugin_settings(payload or {})}
