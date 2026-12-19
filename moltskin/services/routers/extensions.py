"""浏览器扩展管理与环境挂载 API 路由。"""

from __future__ import annotations

import base64
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..core import db, extensions, extensions_loader, launcher
from .common import get_profile_basic, new_id

router = APIRouter(tags=["extensions"])


def _serialize_extension(row: sqlite3.Row) -> dict[str, Any]:
    meta = extensions.metadata(row["id"], row["filename"])
    return {
        "id": row["id"],
        "name": row["name"],
        "version": row["version"],
        "description": row["description"],
        "filename": row["filename"],
        "size": row["size"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "icon": extensions.icon_data_url(row["id"]),
        "profiles": row["profiles"] if "profiles" in row.keys() else 0,
        **meta,
    }


@router.get("/api/v1/extensions")
def list_extensions():
    with db.session() as conn:
        rows = conn.execute(
            "SELECT e.*, (SELECT COUNT(*) FROM profile_extensions pe WHERE pe.ext_id = e.id) AS profiles "
            "FROM extensions e ORDER BY e.created_at DESC"
        ).fetchall()
        pe_rows = conn.execute("SELECT ext_id, profile_id FROM profile_extensions").fetchall()
    by_ext: dict[str, list[str]] = {}
    for pr in pe_rows:
        by_ext.setdefault(pr["ext_id"], []).append(pr["profile_id"])
    return {
        "data": [
            {**_serialize_extension(row), "profile_ids": by_ext.get(row["id"], [])}
            for row in rows
        ]
    }


@router.post("/api/v1/extensions", status_code=201)
def upload_extension(payload: dict[str, Any]):
    filename = str(payload.get("filename") or "extension.zip")
    content = payload.get("content") or payload.get("content_base64")
    if not content:
        raise HTTPException(422, detail={"code": "EMPTY_FILE", "message": "没有文件内容"})
    try:
        archive = base64.b64decode(content.split(",")[-1])
    except Exception:  # noqa: BLE001
        raise HTTPException(422, detail={"code": "BAD_BASE64", "message": "文件内容无法解码"})
    ext_id = new_id("ext")
    try:
        info = extensions.install(ext_id, archive, filename)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "BAD_EXTENSION", "message": str(exc)})
    ts = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO extensions(id, name, version, description, filename, size, enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (ext_id, info["name"], info["version"], info["description"], filename,
             extensions.size_of(ext_id), ts),
        )
    db.log("extension.upload", ext_id, {"name": info["name"]})
    with db.session() as conn:
        row = conn.execute("SELECT * FROM extensions WHERE id=?", (ext_id,)).fetchone()
    return {"data": _serialize_extension(row)}


@router.post("/api/v1/extensions/from-store", status_code=201)
def install_extension_from_store(payload: dict[str, Any]):
    """通过 Chrome 应用商店链接或 32 位扩展 ID 一键下载并解压安装扩展。"""
    source = str(payload.get("source") or payload.get("url") or payload.get("store_id") or "").strip()
    raw_profile_ids = [str(x).strip() for x in (payload.get("profile_ids") or []) if str(x).strip()]
    replace = bool(payload.get("replace", False))

    try:
        store_id = extensions.parse_store_extension_id(source)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_STORE_ID", "message": str(exc)}) from exc

    # Check if this Chrome Web Store extension is already installed (dedup by chrome_id)
    existing_row = None
    with db.session() as conn:
        all_rows = conn.execute("SELECT * FROM extensions ORDER BY created_at DESC").fetchall()
    for candidate in all_rows:
        if extensions.chrome_id(candidate["id"]) == store_id:
            existing_row = candidate
            break

    if existing_row is not None and not replace:
        ext_id = existing_row["id"]
        bound_ids: list[str] = []
        if raw_profile_ids:
            with db.session() as conn:
                valid_pids = [
                    r["id"]
                    for r in conn.execute(
                        f"SELECT id FROM profiles WHERE id IN ({','.join('?' for _ in raw_profile_ids)})",
                        raw_profile_ids,
                    ).fetchall()
                ]
                for pid in valid_pids:
                    conn.execute(
                        "INSERT OR IGNORE INTO profile_extensions(profile_id, ext_id) VALUES (?, ?)",
                        (pid, ext_id),
                    )
                bound_ids = [
                    r["profile_id"]
                    for r in conn.execute("SELECT profile_id FROM profile_extensions WHERE ext_id=?", (ext_id,)).fetchall()
                ]
        with db.session() as conn:
            row = conn.execute(
                "SELECT e.*, (SELECT COUNT(*) FROM profile_extensions pe WHERE pe.ext_id = e.id) AS profiles "
                "FROM extensions e WHERE e.id=?",
                (ext_id,),
            ).fetchone()
            if not bound_ids:
                bound_ids = [
                    r["profile_id"]
                    for r in conn.execute("SELECT profile_id FROM profile_extensions WHERE ext_id=?", (ext_id,)).fetchall()
                ]
        return {
            "data": {
                **_serialize_extension(row),
                "profile_ids": bound_ids,
                "store_id": store_id,
                "already_installed": True,
            }
        }

    try:
        archive = extensions.download_store_crx(store_id)
    except ValueError as exc:
        raise HTTPException(502, detail={"code": "STORE_DOWNLOAD_FAILED", "message": str(exc)}) from exc

    ext_id = existing_row["id"] if existing_row is not None else new_id("ext")
    filename = f"{store_id}.crx"
    try:
        info = extensions.install(ext_id, archive, filename)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "BAD_EXTENSION", "message": str(exc)}) from exc

    ts = db.now()
    bound_ids: list[str] = []
    with db.session() as conn:
        if existing_row is not None:
            conn.execute(
                "UPDATE extensions SET name=?, version=?, description=?, filename=?, size=?, enabled=1 WHERE id=?",
                (info["name"], info["version"], info["description"], filename, extensions.size_of(ext_id), ext_id),
            )
        else:
            conn.execute(
                "INSERT INTO extensions(id, name, version, description, filename, size, enabled, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                (ext_id, info["name"], info["version"], info["description"], filename, extensions.size_of(ext_id), ts),
            )
        if raw_profile_ids:
            valid_pids = [
                r["id"]
                for r in conn.execute(
                    f"SELECT id FROM profiles WHERE id IN ({','.join('?' for _ in raw_profile_ids)})",
                    raw_profile_ids,
                ).fetchall()
            ]
            for pid in valid_pids:
                conn.execute(
                    "INSERT OR IGNORE INTO profile_extensions(profile_id, ext_id) VALUES (?, ?)",
                    (pid, ext_id),
                )
        row = conn.execute(
            "SELECT e.*, (SELECT COUNT(*) FROM profile_extensions pe WHERE pe.ext_id = e.id) AS profiles "
            "FROM extensions e WHERE e.id=?",
            (ext_id,),
        ).fetchone()
        bound_ids = [
            r["profile_id"]
            for r in conn.execute("SELECT profile_id FROM profile_extensions WHERE ext_id=?", (ext_id,)).fetchall()
        ]

    db.log("extension.install_store", ext_id, {"name": info["name"], "store_id": store_id})
    return {
        "data": {
            **_serialize_extension(row),
            "profile_ids": bound_ids,
            "store_id": store_id,
            "already_installed": False,
        }
    }


def _require_safe_ext_id(ext_id: str) -> str:
    try:
        return extensions.validate_ext_id(ext_id)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_EXTENSION_ID", "message": str(exc)}) from exc


@router.patch("/api/v1/extensions/{ext_id}")
def update_extension(ext_id: str, payload: dict[str, Any]):
    safe_id = _require_safe_ext_id(ext_id)
    if "enabled" in payload:
        with db.session() as conn:
            conn.execute(
                "UPDATE extensions SET enabled=? WHERE id=?",
                (1 if payload["enabled"] else 0, safe_id),
            )
    return {"data": {"id": safe_id}}


@router.delete("/api/v1/extensions/{ext_id}")
def delete_extension(ext_id: str):
    safe_id = _require_safe_ext_id(ext_id)
    try:
        extensions.remove(safe_id)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_EXTENSION_ID", "message": str(exc)}) from exc
    with db.session() as conn:
        conn.execute("DELETE FROM profile_extensions WHERE ext_id=?", (safe_id,))
        conn.execute("DELETE FROM extensions WHERE id=?", (safe_id,))
    db.log("extension.delete", safe_id, {})
    return {"data": {"id": safe_id, "deleted": True}}


@router.put("/api/v1/extensions/{ext_id}/profiles")
def assign_extension_profiles(ext_id: str, payload: dict[str, Any]):
    """Non-destructively set which browser profiles mount `ext_id`, preserving other extensions."""
    ext_id = _require_safe_ext_id(ext_id)
    raw_ids = [str(x).strip() for x in (payload.get("profile_ids") or []) if str(x).strip()]
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ext_row = conn.execute("SELECT id, name FROM extensions WHERE id=?", (ext_id,)).fetchone()
        if ext_row is None:
            raise HTTPException(404, detail={"code": "EXTENSION_NOT_FOUND", "message": "扩展不存在"})
        prev_ids = {
            r["profile_id"]
            for r in conn.execute("SELECT profile_id FROM profile_extensions WHERE ext_id=?", (ext_id,)).fetchall()
        }
        valid_rows = (
            conn.execute(
                f"SELECT id, status FROM profiles WHERE id IN ({','.join('?' for _ in raw_ids)})", raw_ids
            ).fetchall()
            if raw_ids
            else []
        )
        valid_ids = {r["id"] for r in valid_rows}
        changed_ids = prev_ids ^ valid_ids
        running_affected = 0
        if changed_ids:
            running_affected = conn.execute(
                f"SELECT COUNT(*) FROM profiles WHERE status='running' AND id IN ({','.join('?' for _ in changed_ids)})",
                tuple(changed_ids),
            ).fetchone()[0]
        conn.execute("DELETE FROM profile_extensions WHERE ext_id=?", (ext_id,))
        for pid in sorted(valid_ids):
            conn.execute(
                "INSERT INTO profile_extensions(profile_id, ext_id) VALUES (?, ?)",
                (pid, ext_id),
            )
    db.log("extension.assign", ext_id, {"count": len(valid_ids)})
    return {
        "data": {
            "ext_id": ext_id,
            "profile_ids": sorted(valid_ids),
            "running_affected": int(running_affected),
        }
    }


@router.get("/api/v1/profiles/{profile_id}/extensions")
def profile_extensions(profile_id: str):
    get_profile_basic(profile_id)
    with db.session() as conn:
        ids = [
            row["ext_id"]
            for row in conn.execute(
                "SELECT ext_id FROM profile_extensions WHERE profile_id=?", (profile_id,)
            ).fetchall()
        ]
    return {"data": {"ids": ids}}


@router.put("/api/v1/profiles/{profile_id}/extensions")
def set_profile_extensions(profile_id: str, payload: dict[str, Any]):
    row = get_profile_basic(profile_id)
    if row["status"] == "running":
        raise HTTPException(
            409, detail={"code": "PROFILE_RUNNING", "message": "请先关闭环境再修改扩展"}
        )
    ids = [str(x) for x in (payload.get("ids") or [])]
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if launcher._active_session(conn, profile_id):
            raise HTTPException(
                409, detail={"code": "PROFILE_RUNNING", "message": "请先关闭环境再修改扩展"}
            )
        valid = {
            item["id"]
            for item in conn.execute(
                f"SELECT id FROM extensions WHERE id IN ({','.join('?' for _ in ids)})", ids
            ).fetchall()
        } if ids else set()
        conn.execute("DELETE FROM profile_extensions WHERE profile_id=?", (profile_id,))
        for ext_id in valid:
            conn.execute(
                "INSERT INTO profile_extensions(profile_id, ext_id) VALUES (?, ?)",
                (profile_id, ext_id),
            )
    db.log("profile.extensions", profile_id, {"ids": sorted(valid)})
    return {"data": {"ids": sorted(valid)}}


# ---------------------------------------------------------------------------
# Moltskin 可加载应用插件管理（Open-Core Plugin Manager）
# ---------------------------------------------------------------------------


@router.get("/api/v1/plugins")
def list_app_plugins():
    """List all discovered Moltskin plugins (built-in, bundled, user dirs, entry points)."""
    return {"data": extensions_loader.list_extensions_status()}


@router.patch("/api/v1/plugins/{plugin_id}")
def toggle_app_plugin(plugin_id: str, payload: dict[str, Any], request: Request):
    """Enable or disable a Moltskin plugin at runtime (persisted across restarts)."""
    if "enabled" not in payload:
        raise HTTPException(422, detail={"code": "MISSING_ENABLED", "message": "缺少 enabled 参数"})
    try:
        item = extensions_loader.set_extension_enabled(request.app, plugin_id, bool(payload["enabled"]))
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "PLUGIN_NOT_FOUND", "message": str(exc)}) from exc
    except RuntimeError as exc:
        raise HTTPException(409, detail={"code": "EXTENSIONS_DISABLED", "message": str(exc)}) from exc
    db.log("plugin.toggle", plugin_id, {"enabled": bool(payload["enabled"])})
    return {"data": item}


@router.post("/api/v1/plugins/load", status_code=201)
def load_local_app_plugin(payload: dict[str, Any], request: Request):
    """Load and register a local plugin directory containing ``moltskin_extension.py``."""
    raw_path = str(payload.get("path") or "").strip()
    try:
        item = extensions_loader.load_user_extension_dir(request.app, raw_path)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_PLUGIN_DIR", "message": str(exc)}) from exc
    except RuntimeError as exc:
        raise HTTPException(409, detail={"code": "EXTENSIONS_DISABLED", "message": str(exc)}) from exc
    db.log("plugin.load_dir", item["id"], {"name": item["name"]})
    return {"data": item}


@router.delete("/api/v1/plugins/{plugin_id}")
def unload_local_app_plugin(plugin_id: str, request: Request):
    """Unregister a user-loaded local plugin directory."""
    try:
        result = extensions_loader.unload_user_extension_dir(request.app, plugin_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "PLUGIN_NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "PLUGIN_NOT_REMOVABLE", "message": str(exc)}) from exc
    except RuntimeError as exc:
        raise HTTPException(409, detail={"code": "EXTENSIONS_DISABLED", "message": str(exc)}) from exc
    db.log("plugin.unload_dir", plugin_id, {})
    return {"data": result}
