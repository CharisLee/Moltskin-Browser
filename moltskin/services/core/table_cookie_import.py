"""Durable, row-specific receipts for the file step of a table import."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from moltskin._chromium.native import chromium_owns_directory

from . import config, cookies, db, memory_governor

if TYPE_CHECKING:
    from .table_import import ParsedImportRow

_log = logging.getLogger(__name__)


class ImportConflict(ValueError):
    """An existing target no longer belongs to this import."""


def _digest(batch: str, row: ParsedImportRow, profile_id: str) -> str:
    # Do not persist or log any raw cookie, password, or proxy value.
    directory_id = config.profile_directory_identity(config.profile_directory(profile_id))
    if not directory_id:
        raise ImportConflict("原窗口目录已缺失，未补写")
    fields = [batch, profile_id, directory_id, row.row_num, row.external_id, row.name, row.account_username,
              row.social_platform, cookies.normalize_snapshot(row.cookies)]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def remember(conn: sqlite3.Connection, batch: str, row: ParsedImportRow, profile_id: str) -> None:
    """Create the receipt in the transaction creating the window. Consume it only after verification."""
    receipt = conn.execute(
        "INSERT INTO pending_cookie_imports (profile_id,batch_id,row_num,external_id,source_hash,created_at) "
        "VALUES (?,?,?,?,?,?)",
        (profile_id, batch, row.row_num, row.external_id, _digest(batch, row, profile_id), db.now()),
    )
    if receipt.rowcount != 1:
        raise sqlite3.IntegrityError("Cookie 补写记录未保存，未创建该窗口")


def _target(conn: sqlite3.Connection, batch: str, row: ParsedImportRow, profile_id: str):
    receipt = conn.execute(
        "SELECT i.source_hash, i.external_id AS original, p.external_id, p.status, p.user_data_dir, p.last_session_id, "
        "p.social_platform, p.account_username "
        "FROM pending_cookie_imports i JOIN profiles p ON i.profile_id=p.id "
        "WHERE i.profile_id=? AND i.batch_id=? AND i.row_num=?",
        (profile_id, batch, row.row_num),
    ).fetchone()
    if not receipt:
        raise ImportConflict("该行已处理或原窗口已删除，未补写")
    if (receipt["original"] != row.external_id or receipt["external_id"] != row.external_id
            or receipt["social_platform"] != row.social_platform or receipt["account_username"] != row.account_username
            or receipt["source_hash"] != _digest(batch, row, profile_id)):
        raise ImportConflict("原始行、窗口目录或账号已变化，未补写")
    if row.external_id and conn.execute(
        "SELECT 1 FROM profiles WHERE external_id=? AND id<>? LIMIT 1", (row.external_id, profile_id)
    ).fetchone():
        raise ImportConflict("外部编号对应多个窗口，未补写")
    if receipt["status"] in ("running", "starting") or conn.execute(
        "SELECT 1 FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1", (profile_id,)
    ).fetchone():
        raise ImportConflict("窗口正在运行，未补写")
    if receipt["last_session_id"]:
        raise ImportConflict("窗口已被使用，请先核对当前登录状态")
    path = config.stored_profile_directory(profile_id, receipt["user_data_dir"])
    if not path.is_dir() or chromium_owns_directory(path):
        raise ImportConflict("窗口目录缺失或正被浏览器使用，未补写")
    return path


def _apply(batch: str, row: ParsedImportRow, profile_id: str) -> int:
    with memory_governor.WindowLease(profile_id, "table_cookie_import"), db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        directory = _target(conn, batch, row, profile_id)
        unique = {(c["domain"], c.get("path") or "/", c["name"]): c for c in row.cookies}
        expected = list(unique.values())
        if not expected:
            raise ImportConflict("原始行缺少可补写的 Cookie")
        with cookies.pending_lock(directory):
            state = cookies.cookie_import_state(directory, expected)
            if state == "occupied":
                raise ImportConflict("窗口已有其他 Cookie，未覆盖现有数据")
            if state == "empty":
                result = cookies.write_cookies(directory, expected, mode="merge", engine="chromium")
                if result.get("applied") != len(expected):
                    raise ImportConflict("Cookie 写入数量不一致，已保留补写记录")
            elif state == "missing_pending":
                cookies.save_pending_session_cookies(directory, expected)
            elif state == "missing_portable":
                cookies.save_portable_chromium_cookies(directory, expected)
            if cookies.cookie_import_state(directory, expected) != "complete":
                raise ImportConflict("未能验证完整写入，已保留补写记录")
            removed = conn.execute(
                "DELETE FROM pending_cookie_imports WHERE profile_id=? AND batch_id=? AND row_num=?",
                (profile_id, batch, row.row_num),
            )
            if removed.rowcount != 1:
                raise ImportConflict("保存补写结果失败，请核对窗口状态")
    return len(expected)


def apply(batch: str, row: ParsedImportRow, profile_id: str, *, retry: bool) -> dict[str, Any]:
    entry = {"row_num": row.row_num, "profile_id": profile_id, "batch_id": batch,
             "external_id": row.external_id, "name": row.name}
    try:
        entry["cookies_applied"] = _apply(batch, row, profile_id)
        if not retry:
            return entry
        action = "profile.table_import_cookie_backfilled"
    except Exception as exc:
        action = "profile.table_import_cookie_failed"
        reason = (str(exc) if isinstance(exc, (ImportConflict, cookies.CookieSnapshotError, memory_governor.ProfileBusy))
                  else "Cookie 写入未完成，请检查本机密钥、磁盘空间和文件权限后重试")
        entry.update(code="COOKIE_WRITE_FAILED", reason=reason)
    try:
        db.log(action, profile_id, {"row_num": row.row_num, "batch_id": batch,
                                   "applied": entry.get("cookies_applied", 0)})
    except Exception:
        _log.warning("Could not log table import result for %s", profile_id)
    return entry
