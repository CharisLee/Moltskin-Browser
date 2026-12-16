"""环境 Cookie 读写、导出、导入与跨环境复制 API 路由。"""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from ..core import cdp, config, cookies as cookie_store, db, launcher, memory_governor
from .common import checked_copy_source, get_profile_basic

router = APIRouter(tags=["cookies"])


class CookiePayload(BaseModel):
    cookies: Any = None
    mode: str = "merge"
    text: str | None = None


class PendingCookieKeysPayload(BaseModel):
    keys: list[dict[str, str]] | None = None


@contextmanager
def _cookie_write_target(profile_id: str, action: str):
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = get_profile_basic(profile_id)
        if row["status"] == "running" or launcher._active_session(conn, profile_id):
            raise HTTPException(
                409, detail={"code": "PROFILE_RUNNING", "message": f"请先关闭环境再{action} Cookie"}
            )
        directory = str(config.stored_profile_directory(row["id"], row["user_data_dir"]))
        with cookie_store.pending_lock(directory):
            yield directory, row["engine"]
        # Explicit replacement, merge, copy or clear supersedes any previous failed import.
        conn.execute("DELETE FROM pending_cookie_imports WHERE profile_id=?", (profile_id,))


def _read_profile_cookies(row: sqlite3.Row, domain: str = "") -> list[dict[str, Any]]:
    if row["status"] == "running":
        try:
            pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
            live = cdp.export_live_cookies(pdir)
            if cookie_store.has_pending_session_cookies(pdir):
                # Do not overwrite the portable snapshot or clear pending cookies on a read
                # when launch-time injection did not finish cleanly (Issue #32).
                merged: dict[tuple[str, str, str], dict[str, Any]] = {
                    (c["domain"], c.get("path") or "/", c["name"]): c
                    for c in cookie_store.read_pending_session_cookies(pdir)
                }
                for c in live:
                    merged[(c["domain"], c.get("path") or "/", c["name"])] = c
                items = list(merged.values())
            else:
                cookie_store.save_portable_chromium_cookies(pdir, live)
                items = live
            if domain:
                needle = domain.lower().lstrip(".")
                return [c for c in items if needle in c["domain"].lower()]
            return items
        except Exception:  # noqa: BLE001
            pass
    try:
        return cookie_store.read_cookies(row["user_data_dir"], domain, engine="chromium")
    except FileNotFoundError:
        return []


def _queue_summary(pdir) -> dict[str, Any]:
    # Keep explicit clear available even when encrypted storage needs repair.
    summary: dict[str, Any] = {"snapshot_blocked": cookie_store.has_pending_session_cookies(pdir)}
    for key, reader in (("pending", cookie_store.list_pending_cookie_summaries),
                        ("quarantined", cookie_store.list_quarantined_cookie_summaries)):
        try:
            items = reader(pdir)
            summary[key] = items
            summary[key + "_count"] = len(items)
        except cookie_store.CookieSnapshotError as exc:
            summary[key] = []
            summary[key + "_count"] = None
            summary[key + "_error"] = str(exc)
    return summary


@router.get("/api/v1/profiles/{profile_id}/cookies")
def list_cookies(profile_id: str, domain: str = ""):
    row = get_profile_basic(profile_id)
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    items = _read_profile_cookies(row, domain)
    summary = _queue_summary(pdir)
    summary.pop("pending")
    summary.pop("quarantined")
    return {"data": {"cookies": items, "total": len(items), **summary}}


def _parse_pending_keys(
    payload: PendingCookieKeysPayload | None,
    domain: str = "",
    path: str = "/",
    name: str = "",
) -> list[tuple[str, str, str]] | None:
    if payload is not None and payload.keys is not None:
        if not payload.keys or any(not k.get("domain") or not k.get("name") for k in payload.keys):
            raise HTTPException(422, detail={"code": "INVALID_COOKIE_KEYS", "message": "请选择有效的 Cookie"})
        return [(k["domain"], k.get("path") or "/", k["name"]) for k in payload.keys]
    if domain and name:
        return [(domain, path or "/", name)]
    if domain or name or path != "/":
        raise HTTPException(422, detail={"code": "INVALID_COOKIE_KEYS", "message": "请同时指定域名和名称"})
    return None


@router.get("/api/v1/profiles/{profile_id}/cookies/pending")
def list_pending_cookies(profile_id: str):
    row = get_profile_basic(profile_id)
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    summary = _queue_summary(pdir)
    summary["items"] = summary.pop("pending")
    summary["count"] = summary.pop("pending_count")
    return {"data": summary}


@router.delete("/api/v1/profiles/{profile_id}/cookies/pending")
def delete_pending_cookies(
    profile_id: str,
    domain: str = "",
    path: str = "/",
    name: str = "",
    payload: PendingCookieKeysPayload | None = None,
):
    row = get_profile_basic(profile_id)
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    if payload is not None and payload.keys is None:
        raise HTTPException(422, detail={"code": "INVALID_COOKIE_KEYS", "message": "请选择要删除的 Cookie"})
    keys = _parse_pending_keys(payload, domain, path, name)
    with cookie_store.pending_lock(pdir):
        res = cookie_store.remove_pending_session_cookies(pdir, keys)
    blocked = cookie_store.has_pending_session_cookies(pdir)
    db.log("profile.cookies_pending_delete", profile_id, {"removed": res["removed"], "remaining": res["remaining"]})
    return {"data": {**res, "snapshot_blocked": blocked}}


@router.post("/api/v1/profiles/{profile_id}/cookies/pending/quarantine")
def quarantine_pending_cookies(profile_id: str, payload: PendingCookieKeysPayload | None = None):
    row = get_profile_basic(profile_id)
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    keys = _parse_pending_keys(payload)
    with cookie_store.pending_lock(pdir):
        res = cookie_store.quarantine_pending_cookies(pdir, keys)
    blocked = cookie_store.has_pending_session_cookies(pdir)
    db.log(
        "profile.cookies_pending_quarantine",
        profile_id,
        {"quarantined": res["quarantined"], "remaining": res["remaining"]},
    )
    return {"data": {**res, "snapshot_blocked": blocked}}


@router.delete("/api/v1/profiles/{profile_id}/cookies/quarantined")
def clear_quarantined_cookies(profile_id: str):
    row = get_profile_basic(profile_id)
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    with cookie_store.pending_lock(pdir):
        removed = cookie_store.clear_quarantined_cookies(pdir)
    db.log("profile.cookies_quarantined_clear", profile_id, {"removed": removed})
    return {"data": {"removed": removed}}


@router.post("/api/v1/profiles/{profile_id}/cookies/pending/retry")
def retry_pending_cookies(profile_id: str):
    row = get_profile_basic(profile_id)
    if row["status"] != "running":
        raise HTTPException(409, detail={"code": "PROFILE_NOT_RUNNING", "message": "请先启动该环境再重试注入 Cookie"})
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    with memory_governor.WindowLease(profile_id, "cookies_retry"):
        return _retry_pending(profile_id, pdir)


def _retry_pending(profile_id: str, pdir):
    pending = cookie_store.read_pending_session_cookies(pdir, strict=True)
    if not pending:
        cookie_store.confirm_pending_result(pdir, pending, {"applied": 0, "failed": []})
        return {"data": {"applied": 0, "failed": 0, "remaining": 0, "snapshot_blocked": False, "warnings": []}}
    try:
        inject_res = cdp.apply_session_cookies_and_open(pdir, pending, [], timeout=15.0)
    except Exception as exc:  # noqa: BLE001
        cookie_store.record_pending_cookie_errors(
            pdir, [{"cookie": c, "reason": str(exc)[:160]} for c in pending]
        )
        raise HTTPException(502, detail={"code": "COOKIE_RETRY_FAILED", "message": f"重试注入失败：{exc}"}) from exc
    applied_cnt, failed_entries = cookie_store.confirm_pending_result(pdir, pending, inject_res)
    warnings: list[str] = []
    remaining = len(failed_entries)
    if not remaining:
        if not launcher._save_portable_snapshot(pdir, retry=False):
            warnings.append("注入已完成，但当前未能刷新便携快照")
    else:
        warnings.append(f"仍有 {remaining} 条 Cookie 注入失败，可移入隔离区或删除以恢复快照保存")
    blocked = cookie_store.has_pending_session_cookies(pdir)
    db.log("profile.cookies_pending_retry", profile_id, {"applied": applied_cnt, "failed": len(failed_entries)})
    return {
        "data": {
            "applied": applied_cnt,
            "failed": len(failed_entries),
            "remaining": remaining,
            "snapshot_blocked": blocked,
            "warnings": warnings,
        }
    }


@router.get("/api/v1/profiles/{profile_id}/cookies/export")
def export_cookies(profile_id: str, format: str = "json"):
    row = get_profile_basic(profile_id)
    items = _read_profile_cookies(row)
    safe_name = re.sub(r"[^\w\-.]+", "_", row["name"])[:40] or profile_id
    if format == "netscape":
        try:
            body = cookie_store.to_netscape(items)
        except cookie_store.CookieScopeExportError as exc:
            raise HTTPException(422, detail={"code": "UNSUPPORTED_COOKIE_SCOPE", "message": str(exc)}) from exc
        media, suffix = "text/plain", "txt"
    else:
        body = json.dumps({"cookies": items, "exported_at": db.now()}, ensure_ascii=False, indent=2)
        media, suffix = "application/json", "json"
    filename = f"cookies-{safe_name}.{suffix}"
    fallback = filename if filename.isascii() else f"cookies-{row['id']}.{suffix}"
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": f"""attachment; filename="{fallback}"; filename*=UTF-8''{quote(filename)}"""
        },
    )


@router.put("/api/v1/profiles/{profile_id}/cookies")
def import_cookies(profile_id: str, payload: CookiePayload):
    with _cookie_write_target(profile_id, "导入") as (directory, engine):
        raw = payload.cookies if payload.cookies is not None else payload.text
        if raw is None:
            raise HTTPException(422, detail={"code": "EMPTY_PAYLOAD", "message": "没有 Cookie 内容"})
        items, source = cookie_store.parse_payload(raw)
        if not items:
            raise HTTPException(422, detail={"code": "NO_COOKIES", "message": "文件中没有 Cookie。如需清空，请使用清除操作"})
        mode = "replace" if payload.mode == "replace" else "merge"
        result = cookie_store.write_cookies(directory, items, mode, engine=engine)
    db.log("profile.cookies_import", profile_id, {"count": result["applied"], "mode": mode, "source": source})
    return {"data": {**result, "parsed": len(items), "source": source}}


@router.post("/api/v1/profiles/{profile_id}/cookies/copy-from/{source_id}")
def copy_cookies(profile_id: str, source_id: str, mode: str = "merge"):
    with _cookie_write_target(profile_id, "导入") as (directory, target_engine):
        source = get_profile_basic(source_id)
        items = cookie_store.read_cookies(checked_copy_source(source), engine="chromium", strict=True)
        if not items:
            raise HTTPException(422, detail={"code": "NO_COOKIES", "message": "源环境没有 Cookie"})
        result = cookie_store.write_cookies(directory, items, mode, engine=target_engine)
    db.log("profile.cookies_copy", profile_id, {"from": source_id, "count": result["applied"]})
    return {"data": result}


@router.delete("/api/v1/profiles/{profile_id}/cookies")
def clear_cookies(profile_id: str):
    with _cookie_write_target(profile_id, "清除") as (directory, engine):
        result = cookie_store.write_cookies(directory, [], mode="replace", engine=engine)
    db.log("profile.cookies_clear", profile_id, {})
    return {"data": result}
