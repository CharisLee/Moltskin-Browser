"""FastAPI router for the ``ai_accounts`` loadable plugin."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from moltskin.services.core.cookies import CookieImportError

from . import store

router = APIRouter(prefix="/api/v1/ext/ai-accounts", tags=["plugin-ai-accounts"])


@router.get("/state")
def api_get_state(provider_id: str = "all", q: str = ""):
    return {"data": store.list_workspace_state(provider_id=provider_id, query=q)}


@router.get("/overview")
def api_get_overview():
    return {"data": store.get_overview()}


@router.post("/accounts", status_code=201)
def api_create_account(payload: dict[str, Any]):
    try:
        return {"data": store.create_account(payload or {})}
    except (ValueError, CookieImportError) as exc:
        raise HTTPException(422, detail={"code": "INVALID_INPUT", "message": str(exc)}) from exc


@router.post("/accounts/discover")
def api_discover_accounts():
    return {"data": store.discover_existing_profiles()}


@router.patch("/accounts/{account_id}")
def api_update_account(account_id: str, payload: dict[str, Any]):
    try:
        return {"data": store.update_account(account_id, payload or {})}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except (ValueError, CookieImportError) as exc:
        raise HTTPException(422, detail={"code": "INVALID_INPUT", "message": str(exc)}) from exc


@router.delete("/accounts/{account_id}")
def api_delete_account(account_id: str, trash_profile: bool = False):
    try:
        return {"data": store.remove_account(account_id, trash_profile=trash_profile)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/refresh")
def api_refresh_account(account_id: str, payload: dict[str, Any] | None = None):
    body = payload or {}
    allow_net = bool(body.get("allow_network", True))
    try:
        return {"data": store.refresh_account_quota(account_id, allow_network=allow_net)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/refresh-all")
def api_refresh_all(payload: dict[str, Any] | None = None):
    body = payload or {}
    provider_id = str(body.get("provider_id") or "all")
    allow_net = bool(body.get("allow_network", True))
    return {"data": store.refresh_all_quotas(provider_id=provider_id, allow_network=allow_net)}


@router.post("/smart-switch")
def api_smart_switch(payload: dict[str, Any]):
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
            )
        }
    except ValueError as exc:
        raise HTTPException(404, detail={"code": "NO_CANDIDATES", "message": str(exc)}) from exc


@router.post("/sort-by-quota")
def api_sort_by_quota(payload: dict[str, Any] | None = None):
    body = payload or {}
    provider_id = str(body.get("provider_id") or "all").strip().lower() or "all"
    return {"data": store.sort_by_quota(provider_id=provider_id)}


@router.post("/accounts/{account_id}/pin")
def api_pin_account(account_id: str, payload: dict[str, Any]):
    try:
        return {"data": store.set_pinned(account_id, bool((payload or {}).get("pinned", True)))}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/cooldown")
def api_cooldown_account(account_id: str, payload: dict[str, Any] | None = None):
    mins = int((payload or {}).get("minutes", 15))
    try:
        return {"data": store.set_cooldown(account_id, minutes=mins)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/accounts/{account_id}/clear-session")
def api_clear_session(account_id: str, payload: dict[str, Any] | None = None):
    relaunch = bool((payload or {}).get("relaunch", True))
    try:
        return {"data": store.clear_session_and_relogin(account_id, relaunch=relaunch)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.get("/accounts/{account_id}/cookies")
def api_export_account_cookies(account_id: str, format: str = "header"):
    try:
        return {"data": store.export_account_cookies(account_id, fmt=format)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/providers", status_code=201)
def api_create_custom_provider(payload: dict[str, Any]):
    try:
        return {"data": store.create_custom_provider(payload or {})}
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_PROVIDER", "message": str(exc)}) from exc


@router.delete("/providers/{provider_id}")
def api_delete_custom_provider(provider_id: str):
    try:
        return {"data": store.delete_custom_provider(provider_id)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "BUILTIN_PROVIDER", "message": str(exc)}) from exc


@router.get("/settings")
def api_get_settings():
    return {"data": store.get_plugin_settings()}


@router.put("/settings")
def api_update_settings(payload: dict[str, Any]):
    return {"data": store.update_plugin_settings(payload or {})}
