"""Multi-version Moltskin Chromium kernel catalog, download/install & uninstall API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..core import kernel_manager

router = APIRouter()


@router.get("/api/v1/kernels")
def list_kernels():
    return {"data": kernel_manager.list_kernels()}


@router.post("/api/v1/kernels/install")
def install_kernel(payload: dict[str, Any], request: Request):
    version = str(payload.get("version") or "").strip()
    download_url = str(payload.get("download_url") or "").strip()
    sha256 = str(payload.get("sha256") or "").strip()
    auth = getattr(request.state, "auth", None)
    is_admin = bool(auth is not None and (auth.is_master or "admin" in auth.scopes))
    if (download_url or sha256) and not is_admin:
        raise HTTPException(
            403,
            detail={
                "code": "SCOPE_DENIED",
                "message": "自定义内核下载源仅允许 admin 权限执行；update 权限仅可安装官方清单中的内核版本",
                "required_scope": "admin",
            },
        )
    try:
        task = kernel_manager.start_install(
            version,
            download_url=download_url,
            sha256=sha256,
            allow_custom_source=is_admin,
        )
    except kernel_manager.KernelError as exc:
        raise HTTPException(422, detail={"code": "KERNEL_INSTALL_ERROR", "message": str(exc)}) from exc
    return {"data": task}


@router.delete("/api/v1/kernels/{version}")
def uninstall_kernel(version: str):
    try:
        res = kernel_manager.uninstall_kernel(version)
    except kernel_manager.KernelError as exc:
        raise HTTPException(409, detail={"code": "KERNEL_UNINSTALL_ERROR", "message": str(exc)}) from exc
    return {"data": res}
