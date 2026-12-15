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

from ..core import cdp, config, cookies as cookie_store, db, launcher
from .common import checked_copy_source, get_profile_basic

router = APIRouter(tags=["cookies"])


class CookiePayload(BaseModel):
    cookies: Any = None
    mode: str = "merge"
    text: str | None = None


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
        yield directory, row["engine"]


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
                cookie_store.clear_pending_session_cookies(pdir)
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


@router.get("/api/v1/profiles/{profile_id}/cookies")
def list_cookies(profile_id: str, domain: str = ""):
    row = get_profile_basic(profile_id)
    items = _read_profile_cookies(row, domain)
    return {"data": {"cookies": items, "total": len(items)}}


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
