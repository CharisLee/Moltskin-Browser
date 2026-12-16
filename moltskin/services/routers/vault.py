"""Secret vault credential management routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from ..core import security, vault as secret_vault

router = APIRouter()


@router.get("/api/v1/vault")
def list_vault_items(q: str = "", profile_id: str = "", platform: str = ""):
    return {"data": secret_vault.list_items(q=q, profile_id=profile_id, platform=platform)}


@router.post("/api/v1/vault", status_code=201)
def create_vault_item(payload: dict[str, Any]):
    try:
        item = secret_vault.create_item(
            title=str(payload.get("title") or ""),
            platform=str(payload.get("platform") or ""),
            site_url=str(payload.get("site_url") or ""),
            username=str(payload.get("username") or ""),
            password=str(payload.get("password") or ""),
            totp_secret=str(payload.get("totp_secret") or ""),
            profile_id=str(payload.get("profile_id") or ""),
            notes=str(payload.get("notes") or ""),
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_VAULT_ITEM", "message": str(exc)}) from exc
    return {"data": item}


@router.patch("/api/v1/vault/{item_id}")
def update_vault_item(item_id: str, payload: dict[str, Any]):
    try:
        item = secret_vault.update_item(item_id, payload)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_VAULT_ITEM", "message": str(exc)}) from exc
    return {"data": item}


@router.delete("/api/v1/vault/{item_id}")
def delete_vault_item(item_id: str):
    try:
        secret_vault.delete_item(item_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    return {"data": {"deleted": item_id}}


@router.post("/api/v1/vault/{item_id}/reveal")
def reveal_vault_item(item_id: str):
    try:
        return {"data": secret_vault.reveal_secret(item_id)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.post("/api/v1/vault/{item_id}/autofill")
def autofill_vault_item(item_id: str, payload: dict[str, Any] | None = None):
    body = payload or {}
    try:
        res = secret_vault.autofill_item(
            item_id,
            profile_id=str(body.get("profile_id") or ""),
            submit=bool(body.get("submit", False)),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "VAULT_AUTOFILL_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "VAULT_AUTOFILL_FAILED", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/vault/import-from-profiles")
def import_vault_from_profiles():
    return {"data": secret_vault.import_from_profiles()}


@router.post("/api/v1/vault/import-csv")
def import_vault_from_csv(
    request: Request,
    file: UploadFile = File(...),
    profile_id: str = Form(""),
    dry_run: bool = Form(False),
    match_revision: str = Form(""),
):
    pid = (profile_id or "").strip()
    auth = getattr(request.state, "auth", None)
    allowed_ids: set[str] | frozenset[str] | None = None
    if pid and auth is not None:
        ok_acl, acl_code, acl_msg = security.check_profile_acl(auth, [pid])
        if not ok_acl:
            raise HTTPException(403, detail={"code": acl_code or "PROFILE_ACL_DENIED", "message": acl_msg})
    elif auth is not None:
        scoped = security.allowed_profile_ids_for_auth(auth)
        if scoped:
            allowed_ids = scoped
    raw = file.file.read(5 * 1024 * 1024 + 1)
    try:
        res = secret_vault.import_password_csv(
            raw,
            profile_id=pid,
            dry_run=bool(dry_run),
            match_revision=match_revision,
            allowed_profile_ids=allowed_ids,
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_PASSWORD_CSV", "message": str(exc)}) from exc
    return {"data": res}


@router.get("/api/v1/vault/generate-password")
def generate_vault_password(length: int = 18):
    return {"data": {"password": secret_vault.generate_password(length)}}
