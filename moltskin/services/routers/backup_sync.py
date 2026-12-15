"""环境登录态同步与全量备份/恢复 API 路由。"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from ..core import backup as backup_store, chromium, config, cookies as cookie_store, db, extensions, local_profile_import, state_sync
from ..core.cookies import CookieSnapshotError
from .common import checked_copy_source, get_profile_basic

router = APIRouter(tags=["backup-sync"])


@router.get("/api/v1/profiles/{profile_id}/state-size")
def profile_state_size(profile_id: str):
    row = get_profile_basic(profile_id)
    return {"data": state_sync.size_of(row["user_data_dir"], engine="chromium")}


@router.post("/api/v1/profiles/{profile_id}/sync-from/{source_id}")
def sync_profile_state(profile_id: str, source_id: str, parts: str = "cookies,storage"):
    """把源环境的 Cookie / LocalStorage / IndexedDB 覆盖到目标环境（两个都要先关闭）。"""
    target = get_profile_basic(profile_id)
    source = get_profile_basic(source_id)
    if profile_id == source_id:
        raise HTTPException(422, detail={"code": "SAME_PROFILE", "message": "不能从自己同步"})
    for row, label in ((target, "目标"), (source, "源")):
        if row["status"] == "running":
            raise HTTPException(
                409,
                detail={"code": "PROFILE_RUNNING", "message": f"请先关闭{label}环境「{row['name']}」"},
            )
    wanted = [part.strip() for part in (parts or "").split(",") if part.strip()]
    if not wanted:
        wanted = ["cookies"]
    target_dir = str(config.stored_profile_directory(target["id"], target["user_data_dir"]))
    source_dir = checked_copy_source(source)
    result = state_sync.sync(target_dir, source_dir, wanted, engine="chromium")
    db.log("profile.sync", profile_id, {"from": source_id, **result})
    return {"data": result}


@router.post("/api/v1/profiles/{profile_id}/import-local-dir/inspect")
def inspect_local_profile_dir_route(profile_id: str, payload: dict[str, Any]):
    """只读扫描本地 AdsPower / Chrome / Chromium 配置目录，返回可导入数据摘要与兼容性诊断。"""
    target = get_profile_basic(profile_id)
    source_dir = str(payload.get("source_dir") or "").strip()
    try:
        info = local_profile_import.inspect_local_profile_dir(source_dir)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_LOCAL_PROFILE_DIR", "message": str(exc)}) from exc
    target_dir = config.stored_profile_directory(target["id"], target["user_data_dir"])
    info["target_has_cookies"] = bool(
        cookie_store.has_pending_session_cookies(target_dir)
        or (target_dir / cookie_store.CHROMIUM_PORTABLE_FILENAME).exists()
    )
    return {"data": info}


@router.post("/api/v1/profiles/{profile_id}/import-local-dir")
def import_local_profile_dir_route(profile_id: str, payload: dict[str, Any]):
    """从本地 AdsPower / Chrome / Chromium 配置目录导入白名单数据（LocalStorage / IndexedDB / 书签 / 历史等）。"""
    target = get_profile_basic(profile_id)
    if target["status"] == "running":
        raise HTTPException(
            409,
            detail={"code": "PROFILE_RUNNING", "message": f"请先关闭目标环境「{target['name']}」再导入"},
        )
    target_dir = config.stored_profile_directory(target["id"], target["user_data_dir"])
    if chromium.chromium_owns_directory(Path(target_dir)):
        raise HTTPException(
            409,
            detail={"code": "PROFILE_RUNNING", "message": f"目标环境「{target['name']}」的浏览器进程仍在运行，请先关闭"},
        )
    source_dir = str(payload.get("source_dir") or "").strip()
    raw_parts = payload.get("parts")
    if isinstance(raw_parts, str):
        parts = [p.strip() for p in raw_parts.split(",") if p.strip()]
    elif isinstance(raw_parts, list):
        parts = [str(p).strip() for p in raw_parts if str(p).strip()]
    else:
        parts = list(local_profile_import.DEFAULT_IMPORT_PARTS)
    force = bool(payload.get("force", False))
    try:
        result = local_profile_import.import_local_profile_dir(target_dir, source_dir, parts, force=force)
    except local_profile_import.SourceProfileRunningError as exc:
        raise HTTPException(409, detail={"code": "SOURCE_PROFILE_RUNNING", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_LOCAL_PROFILE_DIR", "message": str(exc)}) from exc
    except local_profile_import.LocalProfileImportError as exc:
        raise HTTPException(
            500,
            detail={
                "code": "LOCAL_DIR_IMPORT_FAILED",
                "step": exc.step,
                "rolled_back": exc.rolled_back,
                "rollback_path": exc.rollback_path,
                "message": str(exc),
            },
        ) from exc
    except OSError as exc:
        raise HTTPException(500, detail={"code": "LOCAL_DIR_IMPORT_FAILED", "message": f"读取或拷贝本地目录失败：{exc}"}) from exc
    result["state_size"] = state_sync.size_of(target_dir, engine="chromium")
    db.log(
        "profile.import_local_dir",
        profile_id,
        {
            "imported_parts": result["imported_parts"],
            "bytes": result["bytes"],
            "counts": result["counts"],
            "source_dir": result["source_dir"],
        },
    )
    return {"data": result}


def _load_local_import_history(conn) -> dict[str, dict[str, Any]]:
    history: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        "SELECT target_id, detail, created_at FROM logs "
        "WHERE action = 'profile.import_local_dir' AND target_id IS NOT NULL ORDER BY id ASC"
    ).fetchall()
    for r in rows:
        pid = str(r["target_id"] or "").strip()
        if not pid:
            continue
        parts_list: list[str] = []
        raw_detail = r["detail"]
        if isinstance(raw_detail, str) and raw_detail:
            try:
                parsed = json.loads(raw_detail)
                if isinstance(parsed, dict) and isinstance(parsed.get("imported_parts"), list):
                    parts_list = [str(x).strip() for x in parsed["imported_parts"] if str(x).strip()]
            except ValueError:
                parts_list = []
        if not parts_list:
            continue
        prev = history.get(pid)
        merged = set(prev["parts"]) if prev else set()
        merged.update(parts_list)
        history[pid] = {"at": str(r["created_at"] or ""), "parts": sorted(merged)}
    return history


@router.post("/api/v1/import-local-dir/batch-scan")
def scan_local_profile_batch_route(payload: dict[str, Any]):
    """只读扫描 AdsPower / Chromium 缓存总目录，按 external_id / 前缀 / 名称无歧义匹配已有环境（Issue #36）。"""
    root_dir = str(payload.get("root_dir") or "").strip()
    raw_ids = payload.get("profile_ids")
    profile_ids = (
        {str(x).strip() for x in raw_ids if str(x).strip()}
        if isinstance(raw_ids, list)
        else None
    )
    raw_ap = payload.get("allow_prefix_match")
    allow_prefix_match = raw_ap if isinstance(raw_ap, bool) else None
    with db.session() as conn:
        rows = conn.execute(
            "SELECT id, name, external_id, user_data_dir, status FROM profiles"
        ).fetchall()
        imported_map = _load_local_import_history(conn)
    profiles = [dict(r) for r in rows]
    try:
        result = local_profile_import.scan_local_profile_batch(
            root_dir,
            profiles,
            profile_ids=profile_ids,
            imported_map=imported_map,
            allow_prefix_match=allow_prefix_match,
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_LOCAL_PROFILE_DIR", "message": str(exc)}) from exc
    return {"data": result}


@router.post("/api/v1/import-local-dir/batch")
def batch_import_local_profile_dir_route(payload: dict[str, Any]):
    """批量逐个原子导入多个匹配好的本地浏览器目录（单环境失败不影响其余，Issue #36）。"""
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise HTTPException(422, detail={"code": "EMPTY_BATCH", "message": "请提供至少一条待导入的目录匹配项"})
    if len(raw_items) > 2000:
        raise HTTPException(422, detail={"code": "BATCH_TOO_LARGE", "message": "单次批量导入最多支持 2000 个环境"})
    raw_parts = payload.get("parts")
    if isinstance(raw_parts, str):
        parts = [p.strip() for p in raw_parts.split(",") if p.strip()]
    elif isinstance(raw_parts, list):
        parts = [str(p).strip() for p in raw_parts if str(p).strip()]
    else:
        parts = list(local_profile_import.DEFAULT_IMPORT_PARTS)
    invalid = [p for p in parts if p not in local_profile_import.VALID_IMPORT_PARTS]
    if invalid or not parts:
        raise HTTPException(422, detail={"code": "INVALID_IMPORT_PARTS", "message": "导入项参数无效"})
    force = bool(payload.get("force", False))

    results: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            failed.append({"profile_id": "", "source_dir": "", "reason": "无效的条目格式"})
            continue
        pid = str(entry.get("profile_id") or "").strip()
        src_dir = str(entry.get("source_dir") or "").strip()
        if not pid or not src_dir:
            failed.append({"profile_id": pid, "source_dir": src_dir, "reason": "缺少 profile_id 或 source_dir"})
            continue
        try:
            target = get_profile_basic(pid)
            if target["status"] == "running":
                raise HTTPException(409, detail={"message": f"目标环境「{target['name']}」正在运行，已跳过"})
            target_dir = config.stored_profile_directory(target["id"], target["user_data_dir"])
            if chromium.chromium_owns_directory(Path(target_dir)):
                raise HTTPException(409, detail={"message": f"目标环境「{target['name']}」浏览器进程仍在运行，已跳过"})
            res = local_profile_import.import_local_profile_dir(target_dir, src_dir, parts, force=force)
            db.log(
                "profile.import_local_dir",
                pid,
                {
                    "imported_parts": res["imported_parts"],
                    "bytes": res["bytes"],
                    "counts": res["counts"],
                    "source_dir": res["source_dir"],
                },
            )
            results.append({
                "profile_id": pid,
                "profile_name": target["name"],
                "imported_parts": res["imported_parts"],
                "bytes": res["bytes"],
                "warnings": res["warnings"],
            })
        except HTTPException as exc:
            msg = exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail)
            failed.append({"profile_id": pid, "source_dir": src_dir, "reason": msg or "导入失败"})
        except Exception as exc:  # noqa: BLE001
            failed.append({
                "profile_id": pid,
                "source_dir": src_dir,
                "reason": str(exc) or "导入失败",
                "rollback_path": getattr(exc, "rollback_path", None),
            })

    summary = {
        "total": len(raw_items),
        "succeeded": len(results),
        "failed_count": len(failed),
        "results": results,
        "failed": failed,
    }
    db.log(
        "profile.import_local_dir_batch",
        None,
        {"total": len(raw_items), "succeeded": len(results), "failed": len(failed), "parts": parts},
    )
    return {"data": summary}


def _validate_batch_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise HTTPException(422, detail={"code": "INVALID_ITEMS", "message": "items 必须为数组"})
    if len(raw_items) > 2000:
        raise HTTPException(422, detail={"code": "BATCH_TOO_LARGE", "message": "单次最多支持 2000 个环境"})
    return [x for x in raw_items if isinstance(x, dict)]


@router.post("/api/v1/import-local-dir/passwords/scan")
def scan_local_passwords_batch_route(payload: dict[str, Any]):
    """只读扫描匹配目录的 Login Data 与 Local State 加密方式，不返回明文密码（Issue #36）。"""
    items = _validate_batch_items(payload)
    if not items:
        return {
            "data": {
                "summary": {
                    "profiles_scanned": 0,
                    "profiles_with_passwords": 0,
                    "total_entries": 0,
                    "decryptable_entries": 0,
                    "undecryptable_entries": 0,
                    "encryption_kinds": {},
                    "local_state_sample": None,
                    "inventory_truncated": False,
                },
                "profiles": [],
                "inventory": [],
            }
        }
    return {"data": local_profile_import.scan_local_login_data_batch(items)}


@router.post("/api/v1/import-local-dir/passwords/import")
def import_local_passwords_batch_route(payload: dict[str, Any]):
    """将可离线解密（标准 Chromium peanuts mock keychain v10）的密码批量去重导入密码保险箱（Issue #36）。"""
    items = _validate_batch_items(payload)
    if not items:
        return {"data": {"created": 0, "updated": 0, "skipped": 0, "undecryptable_skipped": 0, "profiles_imported": 0, "failed": []}}
    result = local_profile_import.import_local_login_data_batch_to_vault(items)
    db.log(
        "profile.import_local_dir_passwords",
        None,
        {
            "profiles_imported": result["profiles_imported"],
            "created": result["created"],
            "updated": result["updated"],
            "skipped": result["skipped"],
            "undecryptable_skipped": result["undecryptable_skipped"],
        },
    )
    return {"data": result}


@router.post("/api/v1/import-local-dir/extensions/scan")
def scan_local_extensions_batch_route(payload: dict[str, Any]):
    """只读扫描匹配目录的已安装 Chrome 扩展 ID 清单并去重汇总（Issue #36）。"""
    items = _validate_batch_items(payload)
    if not items:
        return {
            "data": {
                "extensions": [],
                "summary": {
                    "profiles_scanned": 0,
                    "unique_extensions": 0,
                    "already_installed_count": 0,
                    "to_install_count": 0,
                },
            }
        }
    installed: dict[str, dict[str, Any]] = {}
    with db.session() as conn:
        for r in conn.execute("SELECT id, name FROM extensions ORDER BY created_at DESC").fetchall():
            cid = extensions.chrome_id(r["id"])
            if cid and cid not in installed:
                installed[cid.lower()] = {"id": r["id"], "name": r["name"]}
    return {"data": local_profile_import.scan_local_extensions_batch(items, installed_chrome_ids=installed)}


@router.post("/api/v1/system/pick-directory")
def pick_local_directory(payload: dict[str, Any] | None = None):
    """呼出系统原生文件夹选择器（仅桌面端 admin 使用），返回选中的本地路径。"""
    body = payload or {}
    prompt = str(body.get("prompt") or "选择 AdsPower / Chrome 浏览器本地配置目录").replace('"', "").replace("\n", " ")[:120]
    try:
        if sys.platform == "darwin":
            script = f'POSIX path of (choose folder with prompt "{prompt}")'
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                if "-128" in (proc.stderr or ""):
                    return {"data": {"path": "", "cancelled": True, "supported": True}}
                return {"data": {"path": "", "cancelled": False, "supported": False}}
            return {"data": {"path": proc.stdout.strip().rstrip("/"), "cancelled": False, "supported": True}}
        if os.name == "nt":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$d.Description = '{prompt.replace(chr(39), '')}'; "
                "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=120,
            )
            picked = proc.stdout.strip()
            return {"data": {"path": picked, "cancelled": not bool(picked), "supported": True}}
        for cmd in (
            ["zenity", "--file-selection", "--directory", f"--title={prompt}"],
            ["kdialog", "--getexistingdirectory", str(Path.home())],
        ):
            if shutil.which(cmd[0]):
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                picked = proc.stdout.strip()
                return {"data": {"path": picked, "cancelled": proc.returncode != 0, "supported": True}}
        return {"data": {"path": "", "cancelled": False, "supported": False}}
    except subprocess.TimeoutExpired:
        return {"data": {"path": "", "cancelled": True, "supported": True}}


@router.get("/api/v1/backup")
def download_backup(
    include_profiles: bool = False,
    x_backup_passphrase: str | None = Header(default=None, alias="X-Backup-Passphrase"),
):
    if include_profiles:
        with db.session() as conn:
            running = conn.execute(
                "SELECT COUNT(*) AS n FROM profiles WHERE status='running'"
            ).fetchone()["n"]
        if running:
            raise HTTPException(
                409,
                detail={
                    "code": "PROFILES_RUNNING",
                    "message": f"还有 {running} 个环境在运行，请先关闭再导出登录态",
                },
            )
    try:
        path = backup_store.create(
            include_profiles=include_profiles,
            passphrase=x_backup_passphrase,
        )
    except CookieSnapshotError as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(409, detail={"code": "INVALID_PROFILE_DIRECTORY", "message": str(exc)}) from exc
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    db.log(
        "backup.create",
        None,
        {"include_profiles": include_profiles, "passphrase_protected": bool(x_backup_passphrase and x_backup_passphrase.strip())},
    )
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"moltskin-backup-{stamp}.zip",
        background=BackgroundTask(lambda: shutil.rmtree(path.parent, ignore_errors=True)),
    )


@router.post("/api/v1/backup/restore")
def restore_backup(
    file: UploadFile = File(...),
    passphrase: str | None = Form(default=None),
    x_backup_passphrase: str | None = Header(default=None, alias="X-Backup-Passphrase"),
):
    with db.session() as conn:
        running = conn.execute("SELECT COUNT(*) AS n FROM profiles WHERE status='running'").fetchone()["n"]
    if running:
        raise HTTPException(
            409, detail={"code": "PROFILES_RUNNING", "message": f"还有 {running} 个环境在运行，请先关闭"}
        )
    archive = file.file.read()
    if len(archive) > 2 * 1024 * 1024 * 1024:
        raise HTTPException(413, detail={"code": "TOO_LARGE", "message": "备份文件过大"})
    effective_passphrase = passphrase if (passphrase is not None and passphrase != "") else x_backup_passphrase
    try:
        result = backup_store.restore(archive, passphrase=effective_passphrase)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "BAD_BACKUP", "message": str(exc)})
    except backup_store.BackupRestoreError as exc:
        raise HTTPException(
            500,
            detail={
                "code": "BACKUP_RESTORE_FAILED",
                "step": exc.step,
                "rolled_back": exc.rolled_back,
                "rollback_path": exc.rollback_path,
                "backup_path": exc.backup_path,
                "message": str(exc),
            },
        ) from exc
    db.init_db()
    db.log("backup.restore", None, {"profiles": result["profiles"]})
    return {"data": result}
