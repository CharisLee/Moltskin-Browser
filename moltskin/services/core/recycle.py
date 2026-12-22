"""Archive and restore stopped profiles without losing their storage or session history."""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock

from fastapi import HTTPException

from moltskin._chromium.native import chromium_owns_directory
from . import config, db, memory_governor


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


# The local self-test opens a browser outside the launcher's session table.
_busy_profiles: set[str] = set()
_busy_lock = Lock()


@contextmanager
def reserve_profile(profile_id: str):
    with _busy_lock:
        if profile_id in _busy_profiles:
            raise _error(409, "PROFILE_BUSY", "环境正在操作中，请稍后重试。")
        _busy_profiles.add(profile_id)
    try:
        yield
    finally:
        with _busy_lock:
            _busy_profiles.remove(profile_id)


def _profile_dir(profile_id: str, saved: str | None) -> Path:
    try:
        return config.stored_profile_directory(profile_id, saved)
    except (ValueError, OSError, RuntimeError) as exc:
        raise _error(409, "INVALID_PROFILE_DIRECTORY", "环境目录异常，请检查数据目录。") from exc


def _check_background_work(conn: sqlite3.Connection, profile_id: str) -> None:
    if memory_governor.has_active_lease(profile_id) or conn.execute(
        "SELECT 1 FROM ops_calendar_tasks WHERE profile_id=? AND (status='running' OR review_required=1) LIMIT 1",
        (profile_id,),
    ).fetchone():
        raise _error(409, "PROFILE_BUSY", "窗口有执行中或待核对的任务，请先处理。")


def remove_profile_record(conn: sqlite3.Connection, profile_id: str, delete_data: bool) -> str | None:
    """Persist cleanup intent with the delete. Never touch files before this transaction commits."""
    from . import default_browser

    row = conn.execute("SELECT name, status, user_data_dir FROM profiles WHERE id=?", (profile_id,)).fetchone()
    if row is None:
        raise _error(404, "PROFILE_NOT_FOUND", "环境不存在")
    if default_browser.is_protected_personal_profile(profile_id, conn=conn):
        raise _error(
            409,
            "DEFAULT_BROWSER_PROTECTED",
            "个人浏览器是常驻的本机浏览器，不可移入回收站或删除。",
        )
    if row["status"] == "running" or conn.execute(
        "SELECT 1 FROM sessions WHERE profile_id=? AND state IN ('starting','running','stopping') LIMIT 1", (profile_id,)
    ).fetchone():
        raise _error(409, "PROFILE_RUNNING", "请先关闭环境")
    _check_background_work(conn, profile_id)
    cleanup_id = None
    if delete_data:
        path = _profile_dir(profile_id, row["user_data_dir"])
        if chromium_owns_directory(path):
            raise _error(409, "PROFILE_RUNNING", "请先关闭环境")
        try:
            identity = config.profile_directory_identity(path)
        except OSError as exc:
            raise _error(409, "INVALID_PROFILE_DIRECTORY", "无法核对环境目录，未删除窗口。") from exc
        if identity:
            cleanup_id = uuid.uuid4().hex
            ticket = conn.execute(
                "INSERT INTO pending_profile_cleanups (id,profile_id,name,directory,identity,created_at) VALUES (?,?,?,?,?,?)",
                (cleanup_id, profile_id, row["name"], str(path), identity, db.now()),
            )
            if ticket.rowcount != 1:
                raise sqlite3.IntegrityError("cleanup record was not saved")
    if conn.execute("DELETE FROM profiles WHERE id=?", (profile_id,)).rowcount != 1:
        raise sqlite3.IntegrityError("profile deletion was not committed")
    return cleanup_id


def list_cleanups(allowed: frozenset[str] | None = None) -> list[dict]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT id, profile_id, name, created_at FROM pending_profile_cleanups ORDER BY created_at, id"
        ).fetchall()
    return [dict(r) for r in rows if allowed is None or r["profile_id"] in allowed]


def finish_cleanup(profile_id: str, cleanup_id: str) -> None:
    """Only the exact originally deleted directory is eligible, even after a restart."""
    with reserve_profile(profile_id):
        with db.session() as conn:
            row = conn.execute(
                "SELECT * FROM pending_profile_cleanups WHERE profile_id=? AND id=?", (profile_id, cleanup_id)
            ).fetchone()
            if row is None:
                raise _error(404, "CLEANUP_NOT_FOUND", "待清理记录不存在或已处理")
            if conn.execute(
                "SELECT 1 FROM profiles WHERE id=? UNION ALL SELECT 1 FROM trashed_profiles WHERE id=?",
                (profile_id, profile_id),
            ).fetchone():
                raise _error(409, "PROFILE_CHANGED", "该编号已有窗口，未删除任何文件")
        path = _profile_dir(profile_id, row["directory"])
        try:
            identity = config.profile_directory_identity(path)
            if identity:
                if identity != row["identity"] or chromium_owns_directory(path):
                    raise _error(409, "PROFILE_CHANGED", "原目录已变更或仍在使用，未删除任何文件")
                shutil.rmtree(path)
                if config.profile_directory_identity(path):
                    raise OSError("directory still present")
            with db.session() as conn:
                done = conn.execute(
                    "DELETE FROM pending_profile_cleanups WHERE id=? AND profile_id=?", (cleanup_id, profile_id)
                )
                if done.rowcount != 1:
                    raise sqlite3.IntegrityError("cleanup record not removed")
                _log(conn, "profile.directory_cleaned", profile_id)
        except (OSError, sqlite3.Error) as exc:
            raise _error(409, "PROFILE_CLEANUP_PENDING", "目录清理未完成，请检查权限并在回收站重试。") from exc


def delete_profiles(profile_ids: list[str], delete_data: bool) -> list[dict]:
    """Validation errors are per-window. A failed database transaction removes no directories."""
    results = []
    pending = []
    with ExitStack() as reservations, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for pid in profile_ids:
            try:
                reservations.enter_context(reserve_profile(pid))
                ticket = remove_profile_record(conn, pid, delete_data)
            except HTTPException as exc:
                results.append({"id": pid, "ok": False, "error": exc.detail, "status_code": exc.status_code})
                continue
            result = {"id": pid, "ok": True}
            results.append(result)
            if ticket:
                pending.append((result, pid, ticket))
    for result, pid, ticket in pending:
        try:
            finish_cleanup(pid, ticket)
        except HTTPException as exc:
            result.update(ok=False, status_code=409, error={
                "code": "PROFILE_CLEANUP_PENDING", "profile_deleted": True, "cleanup_id": ticket,
                "message": "已删除窗口记录，目录仍待清理。请在回收站查看。" + exc.detail["message"],
            })
    return results


def _log(conn: sqlite3.Connection, action: str, profile_id: str | None, detail: dict | None = None):
    conn.execute("INSERT INTO logs(actor, action, target_id, detail, created_at) VALUES ('local', ?, ?, ?, ?)",
                 (action, profile_id, json.dumps(detail or {}, ensure_ascii=False), db.now()))


def _record(conn: sqlite3.Connection, profile_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM trashed_profiles WHERE id=?", (profile_id,)).fetchone()
    if row is None:
        raise _error(404, "TRASH_NOT_FOUND", "回收站中没有此环境")
    if conn.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
        raise _error(409, "PROFILE_ID_CONFLICT", "已有相同 ID 的活动环境")
    return row


def _profile_data(row: sqlite3.Row) -> dict:
    try:
        profile = json.loads(row["profile_json"])
    except (TypeError, ValueError) as exc:
        raise _error(409, "INVALID_TRASH_RECORD", "回收站环境记录异常") from exc
    if (not isinstance(profile, dict) or any(profile.get(k) != row[k] for k in ("id", "name", "engine"))
            or profile.get("status") not in ("draft", "ready", "crashed", "stopped")):
        raise _error(409, "INVALID_TRASH_RECORD", "回收站环境记录异常")
    return profile


def list_profiles() -> list[dict]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT id, name, engine, trashed_at, purge_started, profile_json FROM trashed_profiles ORDER BY trashed_at DESC, id"
        ).fetchall()
    items: list[dict] = []
    for row in rows:
        extra: dict = {}
        try:
            saved = json.loads(row["profile_json"] or "{}")
            if isinstance(saved, dict):
                extra = {
                    "social_platform": str(saved.get("social_platform") or ""),
                    "account_username": str(saved.get("account_username") or ""),
                    "remark": str(saved.get("remark") or ""),
                    "badge_color": str(saved.get("badge_color") or ""),
                }
        except (TypeError, ValueError):
            extra = {}
        items.append({
            "id": row["id"],
            "name": row["name"],
            "engine": row["engine"],
            "trashed_at": row["trashed_at"],
            "purge_started": bool(row["purge_started"]),
            **extra,
        })
    return items


# Only these tables belong to the window. Other records survive with a null link.
_OWNED = (
    "profile_modules", "ai_web_guards", "agent_window_memories", "ops_calendar_tasks",
    "social_account_snapshots", "social_warmup_plans", "ecommerce_stores", "pending_cookie_imports",
)
_LINKS = {
    "profiles": "email_profile_id", "social_competitors": "scout_profile_id",
    "social_signals": "profile_id", "scraper_records": "profile_id",
    "ecommerce_listing_monitors": "scout_profile_id", "ecommerce_voc_tickets": "profile_id",
    "ecommerce_affiliate_seeds": "store_profile_id",
}


def _archive_details(conn, pid: str) -> dict:
    return {
        "rows": {table: db.rows_to_dicts(conn.execute(f"SELECT * FROM {table} WHERE profile_id=?", (pid,)))
                 for table in _OWNED},
        "links": {table: [r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE {col}=?", (pid,))]
                  for table, col in _LINKS.items()},
    }


def _restore_details(conn, pid: str, details: dict) -> None:
    for table in _OWNED:
        rows = details.get("rows", {}).get(table, [])
        if not rows:
            continue
        columns = [c["name"] for c in conn.execute(f"PRAGMA table_info({table})")]
        for row in rows:
            if row.get("profile_id") != pid:
                raise _error(409, "INVALID_TRASH_RECORD", "回收站关联记录与窗口不匹配")
            if table == "ops_calendar_tasks":
                # A stale calendar action from before archiving must not claim a restored task.
                row["version"] = int(row.get("version", 1)) + 1
                row["run_owner"] = 0
                if row["status"] == "scheduled":
                    row.update(status="draft", result_summary="已从回收站恢复，请重新确认排期")
            _insert_saved(conn, table, row, columns)
    for table, col in _LINKS.items():
        ids = details.get("links", {}).get(table, [])
        if ids:
            conn.execute(
                f"UPDATE {table} SET {col}=? WHERE {col} IS NULL AND id IN (SELECT value FROM json_each(?))",
                (pid, json.dumps(ids)),
            )


def archive(profile_id: str) -> dict:
    from . import default_browser

    with reserve_profile(profile_id), db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if row is None:
            raise _error(404, "PROFILE_NOT_FOUND", "环境不存在")
        if default_browser.is_protected_personal_profile(profile_id, conn=conn):
            raise _error(
                409,
                "DEFAULT_BROWSER_PROTECTED",
                "个人浏览器是常驻的本机浏览器，不可移入回收站或删除。",
            )
        _check_background_work(conn, profile_id)
        path = _profile_dir(profile_id, row["user_data_dir"])
        sessions = db.rows_to_dicts(conn.execute("SELECT * FROM sessions WHERE profile_id=?", (profile_id,)))
        if (row["status"] == "running" or any(s["state"] in ("starting", "running", "stopping") for s in sessions)
                or chromium_owns_directory(path)):
            raise _error(409, "PROFILE_RUNNING", "请先关闭环境")
        extensions = [r[0] for r in conn.execute("SELECT ext_id FROM profile_extensions WHERE profile_id=?", (profile_id,))]
        ts = db.now()
        saved = dict(row)
        saved["_related"] = _archive_details(conn, profile_id)
        saved["_directory_id"] = config.profile_directory_identity(path)
        conn.execute(
            "INSERT INTO trashed_profiles(id,name,engine,trashed_at,profile_json,sessions_json,extensions_json) "
            "VALUES (?,?,?,?,?,?,?)",
            (profile_id, row["name"], row["engine"], ts, json.dumps(saved, ensure_ascii=False),
             json.dumps(sessions, ensure_ascii=False), json.dumps(extensions)),
        )
        if conn.execute("DELETE FROM profiles WHERE id=?", (profile_id,)).rowcount != 1:
            raise _error(409, "PROFILE_CHANGED", "移入回收站失败，请刷新后重试")
        _log(conn, "profile.trash", profile_id)
    return {"id": profile_id, "name": row["name"], "engine": row["engine"], "trashed_at": ts, "purge_started": False}


def _insert_saved(conn: sqlite3.Connection, table: str, saved: dict, columns: list[str]):
    # Only local schema column names reach SQL. Newly added columns keep their defaults.
    names = [name for name in columns if name in saved]
    identifiers = ",".join('"' + name.replace('"', '""') + '"' for name in names)
    placeholders = ",".join("?" for _ in names)
    conn.execute(f"INSERT INTO {table} ({identifiers}) VALUES ({placeholders})", [saved[name] for name in names])


def restore(
    profile_id: str,
    *,
    allow_empty_dir: bool = False,
    allow_unverified_legacy: bool = False,
) -> dict:
    limit = int(db.get_setting("profile_limit", 200) or 0)
    restore_meta: dict[str, object] = {
        "empty_directory_created": False,
        "unverified_legacy": False,
        "warning": None,
    }
    with ExitStack() as cleanup:
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = _record(conn, profile_id)
            with reserve_profile(profile_id):
                from . import default_browser

                if row["purge_started"]:
                    raise _error(409, "PURGE_STARTED", "永久删除已开始，请重试永久删除。")
                if limit > 0 and default_browser.count_user_profiles(conn) >= limit:
                    raise _error(409, "PROFILE_LIMIT", f"环境数量已达上限（{limit}），可在设置中调整")
                profile = _profile_data(row)
                path = _profile_dir(profile_id, profile.get("user_data_dir"))
                identity = config.profile_directory_identity(path)
                if "_directory_id" in profile:
                    expected_id = str(profile.get("_directory_id") or "")
                    if expected_id:
                        if not identity:
                            if not allow_empty_dir:
                                if profile.get("_directory_missing_from_backup"):
                                    msg = (
                                        "该回收站环境来自仅配置备份，原数据目录不存在；默认已拒绝恢复以防误建空目录（无原登录态）。"
                                        "如确认仅恢复环境配置，请确认后重试。"
                                    )
                                else:
                                    msg = (
                                        "回收站原目录已缺失，默认已拒绝恢复以防误建空目录（无原登录态）；回收站记录已保留。"
                                        "如确认仅恢复环境配置，请确认后重试。"
                                    )
                                raise _error(409, "TRASH_DIRECTORY_MISSING", msg)
                            restore_meta["empty_directory_created"] = True
                            restore_meta["warning"] = "原数据目录缺失，已新建空白目录（不含原登录态）"
                        elif expected_id != identity:
                            raise _error(
                                409,
                                "PROFILE_CHANGED",
                                "回收站原目录已被替换，已拒绝恢复以防串登录态；回收站记录已保留。",
                            )
                    elif identity:
                        raise _error(
                            409,
                            "PROFILE_CHANGED",
                            "回收站原目录已被新建目录占用，已拒绝恢复以防串登录态；回收站记录已保留。",
                        )
                else:
                    # Legacy pre-v1.0.13 trash record without `_directory_id`: fail closed by default.
                    if not identity:
                        if not allow_empty_dir:
                            raise _error(
                                409,
                                "TRASH_DIRECTORY_MISSING",
                                "该回收站记录为旧版本且原数据目录不存在，默认已拒绝恢复以防误建空目录（无原登录态）；"
                                "如确认仅恢复环境配置，请确认后重试。",
                            )
                        restore_meta["empty_directory_created"] = True
                        restore_meta["unverified_legacy"] = True
                        restore_meta["warning"] = "旧版回收站记录且原目录缺失，已新建空白目录（不含原登录态）"
                    else:
                        if not allow_unverified_legacy:
                            raise _error(
                                409,
                                "TRASH_LEGACY_UNVERIFIED",
                                "该回收站记录为旧版本，缺少目录身份标识，无法自动核验磁盘目录归属；"
                                "为防止串登录态默认已拒绝恢复，请人工核对目录无误后再确认恢复。",
                            )
                        restore_meta["unverified_legacy"] = True
                        restore_meta["warning"] = "旧版回收站记录缺少目录身份校验，已按用户确认恢复"
                if chromium_owns_directory(path):
                    raise _error(409, "PROFILE_RUNNING", "请先关闭环境")
                profile["name"] = db.available_profile_name(conn, row["name"])
                profile["engine"] = "chromium"
                profile["os"] = "native"
                if profile.get("group_id") and not conn.execute("SELECT 1 FROM groups WHERE id=?", (profile["group_id"],)).fetchone():
                    profile["group_id"] = None
                if profile.get("proxy_id") and not conn.execute("SELECT 1 FROM proxies WHERE id=?", (profile["proxy_id"],)).fetchone():
                    profile["proxy_id"] = None
                try:
                    sessions = json.loads(row["sessions_json"])
                except (TypeError, ValueError) as exc:
                    raise _error(409, "INVALID_TRASH_RECORD", "回收站中的会话记录异常") from exc
                if not db.valid_archived_sessions(sessions, profile_id):
                    raise _error(409, "INVALID_TRASH_RECORD", "回收站中的会话记录异常")
                if profile.get("email_profile_id") and not conn.execute(
                    "SELECT 1 FROM profiles WHERE id=?", (profile["email_profile_id"],)
                ).fetchone():
                    profile["email_profile_id"] = None
                if profile.get("external_id") and conn.execute(
                    "SELECT 1 FROM profiles WHERE external_id=?", (profile["external_id"],)
                ).fetchone():
                    raise _error(409, "EXTERNAL_ID_CONFLICT", "外部编号已被使用，请先修改占用该编号的窗口")
                profile_columns = [c["name"] for c in conn.execute("PRAGMA table_info(profiles)")]
                session_columns = [c["name"] for c in conn.execute("PRAGMA table_info(sessions)")]
                try:
                    _insert_saved(conn, "profiles", profile, profile_columns)
                    _restore_details(conn, profile_id, profile.get("_related", {}))
                except sqlite3.IntegrityError as exc:
                    raise _error(409, "RESTORE_CONFLICT", "关联记录存在冲突，已保留回收站原件") from exc
                for session in sessions:
                    _insert_saved(conn, "sessions", session, session_columns)
                conn.execute(
                    "INSERT INTO profile_extensions(profile_id, ext_id) "
                    "SELECT ?, id FROM extensions WHERE id IN (SELECT value FROM json_each(?))",
                    (profile_id, row["extensions_json"]),
                )
                if not path.exists():
                    path.mkdir(mode=0o700)
                    cleanup.callback(path.rmdir)
                conn.execute("DELETE FROM trashed_profiles WHERE id=?", (profile_id,))
                log_detail: dict[str, object] = {"name": profile["name"]}
                if restore_meta["empty_directory_created"]:
                    log_detail["empty_directory_created"] = True
                if restore_meta["unverified_legacy"]:
                    log_detail["unverified_legacy"] = True
                _log(conn, "profile.restore", profile_id, log_detail)
        cleanup.pop_all()
    return restore_meta


def _purge_path(profile_id: str, row: sqlite3.Row) -> Path:
    profile = _profile_data(row)
    path = _profile_dir(profile_id, profile.get("user_data_dir"))
    identity = config.profile_directory_identity(path)
    if identity and profile.get("_directory_id", identity) != identity:
        raise _error(409, "PROFILE_CHANGED", "回收站原目录已被替换，未删除文件")
    if chromium_owns_directory(path):
        raise _error(409, "PROFILE_RUNNING", "请先关闭环境")
    return path


def purge(profile_id: str) -> None:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _record(conn, profile_id)
        _purge_path(profile_id, row)
        conn.execute("UPDATE trashed_profiles SET purge_started=1 WHERE id=?", (profile_id,))

    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _record(conn, profile_id)
        path = _purge_path(profile_id, row)
        if not row["purge_started"]:
            raise _error(409, "PROFILE_CHANGED", "回收站环境已更新，请刷新后重试。")
        if path.exists():
            try:
                shutil.rmtree(path)
                if path.exists():
                    raise OSError("directory still present")
            except OSError as exc:
                raise _error(500, "PURGE_FAILED", "环境文件未完全删除，请检查目录权限后重试。") from exc
        conn.execute("DELETE FROM trashed_profiles WHERE id=?", (profile_id,))
        _log(conn, "profile.purge", profile_id)


def purge_many(profile_ids: list[str] | None = None) -> dict:
    """Permanently purge either the requested trashed profile IDs or the entire recycle bin."""
    if profile_ids is None:
        with db.session() as conn:
            target_ids = [r["id"] for r in conn.execute("SELECT id FROM trashed_profiles ORDER BY trashed_at DESC, id").fetchall()]
    else:
        seen: set[str] = set()
        target_ids = []
        for raw in profile_ids:
            pid = str(raw or "").strip()
            if pid and pid not in seen:
                seen.add(pid)
                target_ids.append(pid)
    purged: list[str] = []
    failed: list[dict] = []
    for pid in target_ids:
        try:
            purge(pid)
            purged.append(pid)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "PURGE_FAILED", "message": str(exc.detail)}
            failed.append({"id": pid, "code": detail.get("code", "PURGE_FAILED"), "message": detail.get("message", "永久删除失败")})
    if purged:
        with db.session() as conn:
            _log(conn, "trash.purge_batch", None, {"count": len(purged), "failed": len(failed), "all": profile_ids is None})
    return {"purged": purged, "failed": failed, "count": len(purged)}


def restore_many(profile_ids: list[str]) -> dict:
    """Restore multiple trashed profiles in order, collecting per-item errors."""
    seen: set[str] = set()
    target_ids: list[str] = []
    for raw in profile_ids:
        pid = str(raw or "").strip()
        if pid and pid not in seen:
            seen.add(pid)
            target_ids.append(pid)
    restored: list[str] = []
    failed: list[dict] = []
    for pid in target_ids:
        try:
            restore(pid)
            restored.append(pid)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "RESTORE_FAILED", "message": str(exc.detail)}
            failed.append({"id": pid, "code": detail.get("code", "RESTORE_FAILED"), "message": detail.get("message", "恢复失败")})
    return {"restored": restored, "failed": failed, "count": len(restored)}
