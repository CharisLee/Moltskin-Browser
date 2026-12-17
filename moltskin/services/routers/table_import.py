"""表格批量导入（Excel .xlsx / CSV / 复制粘贴）与表格导出 API 路由。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from typing import Any
from urllib.parse import quote
import weakref

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..core import table_import

router = APIRouter(tags=["table-import"])
_MAX_CONCURRENT_COMMITS = 2
_COMMIT_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()


def _commit_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _COMMIT_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_MAX_CONCURRENT_COMMITS)
        _COMMIT_SEMAPHORES[loop] = sem
    return sem


def _parse_bool(val: Any, default: bool = False) -> bool:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _parse_json_field(val: Any, default: Any = None) -> Any:
    if val is None or val == "":
        return default
    if isinstance(val, (dict, list)):
        return val
    try:
        return json.loads(str(val))
    except (TypeError, ValueError):
        return default


async def _extract_table_payload(request: Request) -> dict[str, Any]:
    ctype = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in ctype:
        form = await request.form()
        upload = form.get("file")
        filename = ""
        file_bytes: bytes | None = None
        if upload is not None and hasattr(upload, "read"):
            filename = str(getattr(upload, "filename", "") or "")
            raw = await upload.read(table_import.MAX_FILE_BYTES + 1)
            if len(raw) > table_import.MAX_FILE_BYTES:
                raise HTTPException(
                    413,
                    detail={
                        "code": "FILE_TOO_LARGE",
                        "message": f"文件体积超过上限（最大 {table_import.MAX_FILE_BYTES // (1024 * 1024)} MB）",
                    },
                )
            file_bytes = raw
        return {
            "filename": filename or str(form.get("filename") or ""),
            "file_bytes": file_bytes,
            "pasted_text": str(form.get("pasted_text") or ""),
            "mapping": _parse_json_field(form.get("mapping"), None),
            "excluded_rows": _parse_json_field(form.get("excluded_rows"), []),
            "reuse_proxy": _parse_bool(form.get("reuse_proxy"), True),
            "default_platform": str(form.get("default_platform") or "").strip()[:60],
            "default_modules": _parse_json_field(form.get("default_modules"), None),
            "default_group_id": str(form.get("default_group_id") or "").strip() or None,
            "sync_vault": _parse_bool(form.get("sync_vault"), True),
            "randomize_fingerprint": _parse_bool(form.get("randomize_fingerprint"), True),
            "os_family": str(form.get("os_family") or "auto").strip() or "auto",
            "backfill_missing_cookies": _parse_bool(form.get("backfill_missing_cookies"), False) or "retry_cookie_rows" in form,
            "retry_cookie_rows": _parse_json_field(form.get("retry_cookie_rows"), None),
        }

    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, detail={"code": "INVALID_BODY", "message": "请求体格式无效"}) from exc
    if not isinstance(body, dict):
        raise HTTPException(422, detail={"code": "INVALID_BODY", "message": "请求体必须为 JSON 对象"})

    file_bytes = None
    b64 = body.get("file_base64")
    if isinstance(b64, str) and b64.strip():
        if len(b64) > (table_import.MAX_FILE_BYTES * 4 // 3) + 64:
            raise HTTPException(
                413,
                detail={
                    "code": "FILE_TOO_LARGE",
                    "message": f"文件体积超过上限（最大 {table_import.MAX_FILE_BYTES // (1024 * 1024)} MB）",
                },
            )
        try:
            file_bytes = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(422, detail={"code": "INVALID_BASE64", "message": "文件内容编码无效"}) from exc

    return {
        "filename": str(body.get("filename") or ""),
        "file_bytes": file_bytes,
        "pasted_text": str(body.get("pasted_text") or ""),
        "mapping": body.get("mapping") if isinstance(body.get("mapping"), dict) else None,
        "excluded_rows": body.get("excluded_rows") if isinstance(body.get("excluded_rows"), list) else [],
        "reuse_proxy": _parse_bool(body.get("reuse_proxy"), True),
        "default_platform": str(body.get("default_platform") or "").strip()[:60],
        "default_modules": body.get("default_modules") if isinstance(body.get("default_modules"), list) else None,
        "default_group_id": str(body.get("default_group_id") or "").strip() or None,
        "sync_vault": _parse_bool(body.get("sync_vault"), True),
        "randomize_fingerprint": _parse_bool(body.get("randomize_fingerprint"), True),
        "os_family": str(body.get("os_family") or "auto").strip() or "auto",
        "backfill_missing_cookies": _parse_bool(body.get("backfill_missing_cookies"), False) or "retry_cookie_rows" in body,
        "retry_cookie_rows": body.get("retry_cookie_rows"),
    }


@router.get("/api/v1/import/table/template")
def download_table_import_template(format: str = Query(default="xlsx")):
    """下载标准批量导入表格模板（支持 .xlsx 与 .csv）。"""
    fmt = (format or "xlsx").strip().lower()
    if fmt not in ("xlsx", "csv"):
        raise HTTPException(422, detail={"code": "INVALID_FORMAT", "message": "模板格式仅支持 xlsx 或 csv"})
    content, media_type, filename = table_import.generate_template(fmt)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"""attachment; filename="{filename}"; filename*=UTF-8''{quote(filename)}""",
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/v1/import/table/preview")
async def preview_table_import(request: Request):
    """解析上传的 Excel/CSV 或粘贴表格并返回列映射与逐行校验预览（不落库）。"""
    payload = await _extract_table_payload(request)
    try:
        result = await run_in_threadpool(
            table_import.preview_table,
            filename=payload["filename"],
            file_bytes=payload["file_bytes"],
            pasted_text=payload["pasted_text"],
            raw_mapping=payload["mapping"],
            reuse_proxy=payload["reuse_proxy"],
            default_platform=payload["default_platform"],
            default_modules=payload["default_modules"],
            default_group_id=payload["default_group_id"],
        )
    except table_import.TableImportError as exc:
        raise HTTPException(422, detail={"code": "TABLE_PARSE_ERROR", "message": str(exc)}) from exc
    return {"data": result}


@router.post("/api/v1/import/table/commit")
async def commit_table_import(request: Request):
    """批量创建窗口、去重复用代理、自动建组并同步密码保险箱与 Cookie。"""
    payload = await _extract_table_payload(request)
    try:
        async with _commit_semaphore():
            result = await run_in_threadpool(
                table_import.commit_table,
                filename=payload["filename"],
                file_bytes=payload["file_bytes"],
                pasted_text=payload["pasted_text"],
                raw_mapping=payload["mapping"],
                excluded_rows=payload["excluded_rows"],
                reuse_proxy=payload["reuse_proxy"],
                default_platform=payload["default_platform"],
                default_modules=payload["default_modules"],
                default_group_id=payload["default_group_id"],
                sync_vault=payload["sync_vault"],
                randomize_fingerprint=payload["randomize_fingerprint"],
                os_family=payload["os_family"],
                backfill_missing_cookies=payload["backfill_missing_cookies"],
                retry_cookie_rows=payload["retry_cookie_rows"],
            )
    except table_import.TableImportError as exc:
        raise HTTPException(422, detail={"code": "TABLE_IMPORT_ERROR", "message": str(exc)}) from exc
    return {"data": result}


@router.get("/api/v1/export/table")
def export_profiles_as_table(
    format: str = Query(default="xlsx"),
    ids: str = Query(default=""),
    include_secrets: bool = Query(default=False),
):
    """导出浏览器窗口与对应代理 IP 为 Excel (.xlsx) 或 CSV 表格。"""
    fmt = (format or "xlsx").strip().lower()
    if fmt not in ("xlsx", "csv"):
        raise HTTPException(422, detail={"code": "INVALID_FORMAT", "message": "导出格式仅支持 xlsx 或 csv"})
    id_list = [x.strip() for x in (ids or "").split(",") if x.strip()] or None
    content, media_type, filename = table_import.export_profiles_table(
        fmt=fmt,
        profile_ids=id_list,
        include_secrets=bool(include_secrets),
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"""attachment; filename="{filename}"; filename*=UTF-8''{quote(filename)}""",
            "Cache-Control": "no-store",
        },
    )
