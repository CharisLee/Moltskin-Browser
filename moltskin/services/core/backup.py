"""备份与恢复（Moltskin Chromium）。

备份包是普通 zip：SQLite 快照 + 扩展目录 + （可选）每个环境的轻量登录态
（Chromium 的 Cookie、LocalStorage、SessionStorage、IndexedDB 与扩展本地存储，
严格剔除各类缓存与进程锁文件）。恢复会替换数据库；只要还有环境在运行就拒绝。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timezone
import base64
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
from typing import Any
import uuid
import zipfile

from cryptography.fernet import Fernet, InvalidToken

from moltskin import __version__

from . import config, cookies as cookie_store, db
from .cookies import CHROMIUM_PORTABLE_FILENAME, PENDING_SESSION_FILENAME
from .secret_store import _master_key, decrypt, encrypt, is_encrypted, key_path, key_storage_mode
from .state_sync import CHROMIUM_EXCLUDED_SUBDIRS, CHROMIUM_STORAGE_DIRS, CHROMIUM_STORAGE_FILES

MANIFEST = "manifest.json"
DB_NAME = "moltskin.db"
WRAPPED_KEY_ARC = "secrets/master.key.enc"
_PBKDF2_ITERS = 310_000
_RESTORE_LOCK = threading.Lock()
_RESTORE_ACTIVE = False
logger = logging.getLogger("moltskin.backup")


def is_restore_in_progress() -> bool:
    """Return True while a backup restore is holding ``_RESTORE_LOCK``."""
    return _RESTORE_ACTIVE


class BackupRestoreError(RuntimeError):
    """Raised when backup restore fails during staging or commit (after rollback)."""

    def __init__(
        self,
        step: str,
        message: str,
        *,
        rolled_back: bool = True,
        rollback_path: str | None = None,
        backup_path: str | None = None,
    ):
        self.step = step
        self.rolled_back = rolled_back
        self.rollback_path = rollback_path
        self.backup_path = backup_path
        super().__init__(message)


def _atomic_move_file(src: Path, dst: Path) -> None:
    """Atomically replace ``dst`` with ``src`` (same-fs ``os.replace``, cross-fs safe fallback)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != 18:  # EXDEV
            raise
        tmp = dst.with_name(f".{dst.name}.swap-{uuid.uuid4().hex[:8]}")
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        src.unlink(missing_ok=True)


def _derive_passphrase_fernet(passphrase: str, salt: bytes) -> Fernet:
    dk = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, _PBKDF2_ITERS, dklen=32)
    return Fernet(base64.urlsafe_b64encode(dk))


def _wrap_master_key_with_passphrase(master_key: bytes, passphrase: str) -> bytes:
    salt = os.urandom(16)
    token = _derive_passphrase_fernet(passphrase, salt).encrypt(master_key).decode("ascii")
    payload = {
        "v": 1,
        "kdf": "pbkdf2-sha256",
        "iter": _PBKDF2_ITERS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "token": token,
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _unwrap_master_key_with_passphrase(raw: bytes, passphrase: str | None) -> bytes:
    if not passphrase:
        raise ValueError("该便携备份已受口令保护，恢复时必须提供备份口令")
    try:
        payload = json.loads(raw.decode("utf-8"))
        salt = base64.b64decode(payload["salt"])
        token = str(payload["token"]).encode("ascii")
        return _derive_passphrase_fernet(passphrase, salt).decrypt(token)
    except (ValueError, KeyError, InvalidToken) as exc:
        raise ValueError("备份口令错误或加密密钥文件已损坏") from exc

MAX_BACKUP_MEMBERS = 100_000
MAX_BACKUP_UNCOMPRESSED = 4 * 1024**3

CHROMIUM_ROOT_STATE_FILES = (
    "Last Version",
    "Local State",
    CHROMIUM_PORTABLE_FILENAME,
    PENDING_SESSION_FILENAME,
)
CHROMIUM_DEFAULT_STATE_FILES = (
    "Cookies",
    "Cookies-journal",
    "Preferences",
    "Secure Preferences",
    *CHROMIUM_STORAGE_FILES,
    "Network/Cookies",
    "Network/Cookies-journal",
    "Network/Trust Tokens",
    "Network/Trust Tokens-journal",
)
CHROMIUM_ALLOWED_DEFAULT_DIRS = frozenset(
    (*CHROMIUM_STORAGE_DIRS, "LocalStorage", "SessionStorage", "Extension Rules", "Extension Scripts")
)


def _copy_database(source: Path, destination: Path) -> None:
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=15.0)) as src:
        with closing(sqlite3.connect(destination, timeout=15.0)) as dst:
            src.backup(dst)


def _iter_chromium_state_files(base: Path) -> Iterator[tuple[Path, str]]:
    if not base.is_dir() or base.is_symlink():
        return
    root = base.resolve()
    for name in CHROMIUM_ROOT_STATE_FILES:
        candidate = base / name
        if candidate.is_file() and not candidate.is_symlink():
            yield candidate, name

    default_dir = base / "Default"
    if not default_dir.is_dir() or default_dir.is_symlink():
        return

    for rel_str in CHROMIUM_DEFAULT_STATE_FILES:
        candidate = default_dir.joinpath(*rel_str.split("/"))
        if candidate.is_file() and not candidate.is_symlink():
            if candidate.resolve().is_relative_to(root):
                yield candidate, f"Default/{rel_str}"

    for dir_name in sorted(CHROMIUM_ALLOWED_DEFAULT_DIRS):
        sub = default_dir / dir_name
        if not sub.is_dir() or sub.is_symlink():
            continue
        for item in sub.rglob("*"):
            if item.is_symlink() or not item.is_file():
                continue
            if not item.resolve().is_relative_to(root):
                continue
            rel = item.relative_to(sub)
            if any(part in CHROMIUM_EXCLUDED_SUBDIRS for part in rel.parts) or rel.name == "LOCK":
                continue
            yield item, f"Default/{dir_name}/{rel.as_posix()}"


def _is_allowed_chromium_restore_rel(rel_posix: str) -> bool:
    if rel_posix in CHROMIUM_ROOT_STATE_FILES:
        return True
    if not rel_posix.startswith("Default/"):
        return False
    inner = rel_posix[len("Default/") :]
    if inner in CHROMIUM_DEFAULT_STATE_FILES:
        return True
    top, sep, rest = inner.partition("/")
    if not sep or not rest or top not in CHROMIUM_ALLOWED_DEFAULT_DIRS:
        return False
    parts = rest.split("/")
    if any(part in CHROMIUM_EXCLUDED_SUBDIRS for part in parts) or parts[-1] == "LOCK":
        return False
    return True


def create(include_profiles: bool = False, *, passphrase: str | None = None) -> Path:
    """生成备份文件，返回临时路径（同目录会在响应结束后删除）。"""
    workdir = Path(tempfile.mkdtemp(prefix="moltskin-backup-"))
    try:
        return _write_archive(workdir, include_profiles, passphrase=passphrase)
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise


def _write_archive(workdir: Path, include_profiles: bool, *, passphrase: str | None = None) -> Path:
    tmp = workdir / "moltskin-backup.zip"
    db_copy = tmp.parent / DB_NAME
    _copy_database(config.DB_PATH.resolve(), db_copy)

    with closing(sqlite3.connect(db_copy)) as conn, conn:
        conn.execute("DROP TABLE IF EXISTS profile_preset_drafts")
        conn.execute("DROP TABLE IF EXISTS session_runtime")
        conn.row_factory = sqlite3.Row
        sync_state = {}
        if include_profiles and conn.execute("PRAGMA table_info(profile_sync_state)").fetchone():
            sync_state = {r["profile_id"]: dict(r) for r in conn.execute("SELECT * FROM profile_sync_state")}
        cols = {row[1] for row in conn.execute("PRAGMA table_info(profiles)")}
        sel_cols = "id, name, engine, last_opened_at" if "last_opened_at" in cols else "id, name, engine, NULL AS last_opened_at"
        profiles = [
            dict(row)
            for row in conn.execute(f"SELECT {sel_cols} FROM profiles ORDER BY created_at")
        ]
        trashed = [
            dict(row)
            for row in conn.execute(
                "SELECT id, name, engine, purge_started FROM trashed_profiles ORDER BY trashed_at"
            )
        ]
    all_profiles = profiles + trashed
    cookie_profiles = set()
    missing_profile_dirs: list[str] = []

    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_copy, DB_NAME)
        ext_dir = config.DATA_DIR / "extensions"
        if ext_dir.exists():
            for path in ext_dir.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    zf.write(path, str(Path("extensions") / path.relative_to(ext_dir)))
        secret_key = key_path()
        if passphrase and passphrase.strip():
            zf.writestr(WRAPPED_KEY_ARC, _wrap_master_key_with_passphrase(_master_key(), passphrase.strip()))
        elif secret_key.exists():
            zf.write(secret_key, "secrets/proxy.key")
        if include_profiles:
            for profile in all_profiles:
                if profile.get("purge_started"):
                    continue
                base = config.profile_directory(profile["id"])
                if not base.is_dir() and profile.get("last_opened_at"):
                    missing_profile_dirs.append(str(profile["id"]))
                    logger.warning(
                        "Backup warning: profile %s (%s) was previously launched but directory %s is missing",
                        profile["id"],
                        profile.get("name", ""),
                        base,
                    )
                try:
                    cookie_store.check_snapshot_source(base, sync_state.get(profile["id"], {}))
                    if base.is_dir():
                        cookie_store.read_cookies(base, strict=True)
                except cookie_store.CookieSnapshotError as exc:
                    raise cookie_store.CookieSnapshotError(f"窗口「{profile['name']}」无法生成完整备份。{exc}", exc.code) from exc
                extracted_plaintext: list[dict[str, Any]] = []
                deferred_enc_files: dict[str, Path] = {}
                for file_path, rel_arc in _iter_chromium_state_files(base):
                    if rel_arc in (
                        cookie_store.CHROMIUM_PORTABLE_FILENAME,
                        cookie_store.PENDING_SESSION_FILENAME,
                    ):
                        deferred_enc_files[rel_arc] = file_path
                        continue
                    if rel_arc in cookie_store.CHROMIUM_COOKIE_DATABASES:
                        # A byte copy can miss committed WAL frames. Use the
                        # SQLite backup API, then scrub any legacy plaintext rows
                        # and VACUUM so the backup archive never carries plaintext
                        # cookie values.
                        file_copy = workdir / "cookies.sqlite"
                        _copy_database(file_path, file_copy)
                        plain_rows, _ = cookie_store.scrub_cookie_db_copy(file_copy)
                        extracted_plaintext.extend(plain_rows)
                        zf.write(file_copy, f"profiles/{profile['id']}/{rel_arc}")
                        file_copy.unlink()
                        cookie_profiles.add(profile["id"])
                        continue
                    if rel_arc in cookie_store.CHROMIUM_COOKIE_FILES and rel_arc.endswith("-journal"):
                        continue
                    zf.write(file_path, f"profiles/{profile['id']}/{rel_arc}")

                if extracted_plaintext:
                    portable_by_key = {
                        (c["domain"], c["path"], c["name"]): c
                        for c in cookie_store._read_portable_chromium_cookies(base)
                    }
                    pending_by_key = {
                        (c["domain"], c["path"], c["name"]): c
                        for c in cookie_store.read_pending_session_cookies(base)
                    }
                    for item in extracted_plaintext:
                        ckey = (item["domain"], item["path"], item["name"])
                        portable_by_key[ckey] = item
                        pending_by_key[ckey] = item
                    enc_portable = encrypt(json.dumps(list(portable_by_key.values()), ensure_ascii=False))
                    enc_pending = encrypt(json.dumps(list(pending_by_key.values()), ensure_ascii=False))
                    assert enc_portable is not None and enc_pending is not None
                    zf.writestr(
                        f"profiles/{profile['id']}/{cookie_store.CHROMIUM_PORTABLE_FILENAME}",
                        enc_portable.encode("utf-8"),
                    )
                    zf.writestr(
                        f"profiles/{profile['id']}/{cookie_store.PENDING_SESSION_FILENAME}",
                        enc_pending.encode("utf-8"),
                    )
                else:
                    for rel_arc, file_path in deferred_enc_files.items():
                        zf.write(file_path, f"profiles/{profile['id']}/{rel_arc}")

        zf.writestr(
            MANIFEST,
            json.dumps(
                {
                    "app": "moltskin",
                    "version": __version__,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "include_profiles": include_profiles,
                    "cookie_profiles": sorted(cookie_profiles),
                    "cookie_storage": "encrypted-only",
                    "plaintext_cookies_scrubbed": True,
                    "key_mode": "passphrase" if (passphrase and passphrase.strip()) else key_storage_mode(),
                    "profiles": profiles,
                    "trashed_profiles": trashed,
                    "profile_data_excluded": [
                        p["id"]
                        for p in all_profiles
                        if include_profiles and p.get("purge_started")
                    ],
                    "missing_profile_dirs": missing_profile_dirs,
                    "extensions": sum(1 for _ in (config.DATA_DIR / "extensions").rglob("*"))
                    if (config.DATA_DIR / "extensions").exists()
                    else 0,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
    db_copy.unlink(missing_ok=True)
    return tmp


def _checked_member(name: str) -> None:
    """Reject zip names that could escape the extraction directory."""
    if not isinstance(name, str) or not name or "\x00" in name or "\\" in name:
        raise ValueError("备份包包含非法文件路径")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":" and name[0].isalpha()):
        raise ValueError("备份包包含绝对路径")
    trimmed = name[:-1] if name.endswith("/") else name
    if not trimmed or any(part in ("", ".", "..") for part in trimmed.split("/")):
        raise ValueError("备份包包含目录穿越路径")


def _safe_extract(zf: zipfile.ZipFile, destination: Path) -> None:
    """Extract a backup after validating every member, with size limits."""
    infos = zf.infolist()
    if len(infos) > MAX_BACKUP_MEMBERS:
        raise ValueError("备份包文件条目过多")
    total = 0
    for info in infos:
        _checked_member(info.filename)
        if info.flag_bits & 0x1:
            raise ValueError("备份包包含加密文件")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError("备份包包含非法符号链接")
        total += info.file_size
        if total > MAX_BACKUP_UNCOMPRESSED:
            raise ValueError("备份包解压后超过大小限制")

    written = 0
    for info in infos:
        target = destination.joinpath(*info.filename.rstrip("/").split("/"))
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as source, target.open("wb") as output:
            while chunk := source.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_BACKUP_UNCOMPRESSED:
                    raise ValueError("备份包解压后超过大小限制")
                output.write(chunk)


def _migrate_cipher_string(
    value: str,
    backup_key: bytes | None,
    *,
    target_key: bytes | None = None,
) -> tuple[str, bool]:
    """Migrate one `enc:v1:...` string to ``target_key`` (or host's active master key)."""
    if not isinstance(value, str) or not is_encrypted(value):
        return value, False
    if backup_key is not None:
        try:
            plain = decrypt(value, backup_key)
        except ValueError as exc:
            raise ValueError("备份中的加密凭据无法用备份密钥解密，文件可能已损坏") from exc
        return encrypt(plain, target_key) or "", True
    # No key file inside archive (typical for macOS Keychain / Windows DPAPI same-machine backups):
    # verify that the host's active OS master key can decrypt it cleanly.
    try:
        decrypt(value)
    except ValueError as exc:
        raise ValueError("备份包含加密凭据，但缺少 proxy.key 且无法使用本机密钥解密（跨机迁移请使用带口令的便携备份）") from exc
    return value, False


def _migrate_json_secrets(
    obj: Any,
    backup_key: bytes | None,
    *,
    target_key: bytes | None = None,
) -> tuple[Any, bool]:
    """Recursively migrate every `enc:v1:...` string inside a JSON value."""
    if isinstance(obj, str):
        return _migrate_cipher_string(obj, backup_key, target_key=target_key)
    if isinstance(obj, list):
        changed = False
        out = []
        for item in obj:
            new_item, item_changed = _migrate_json_secrets(item, backup_key, target_key=target_key)
            out.append(new_item)
            changed = changed or item_changed
        return out, changed
    if isinstance(obj, dict):
        changed = False
        out_d: dict[str, Any] = {}
        for k, v in obj.items():
            new_v, v_changed = _migrate_json_secrets(v, backup_key, target_key=target_key)
            out_d[k] = new_v
            changed = changed or v_changed
        return out_d, changed
    return obj, False


def _migrate_all_secrets(
    conn: sqlite3.Connection,
    backup_key: bytes | None,
    *,
    target_key: bytes | None = None,
) -> None:
    """Re-encrypt or verify all encrypted fields across proxies, profiles, vault, settings, and trash."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    if "proxies" in tables:
        for proxy_id, password in conn.execute(
            "SELECT id, password FROM proxies WHERE password IS NOT NULL AND password != ''"
        ):
            new_val, changed = _migrate_cipher_string(password, backup_key, target_key=target_key)
            if changed:
                conn.execute("UPDATE proxies SET password=? WHERE id=?", (new_val, proxy_id))

    if "profiles" in tables:
        pcols = {row[1] for row in conn.execute("PRAGMA table_info(profiles)")}
        for col in ("account_password", "totp_secret"):
            if col not in pcols:
                continue
            for pid, raw_val in conn.execute(
                f"SELECT id, {col} FROM profiles WHERE {col} IS NOT NULL AND {col} != ''"
            ):
                new_val, changed = _migrate_cipher_string(raw_val, backup_key, target_key=target_key)
                if changed:
                    conn.execute(f"UPDATE profiles SET {col}=? WHERE id=?", (new_val, pid))
        if "platform_credentials" in pcols:
            for pid, raw_json in conn.execute(
                "SELECT id, platform_credentials FROM profiles WHERE platform_credentials IS NOT NULL AND platform_credentials != ''"
            ):
                if "enc:v1:" not in str(raw_json):
                    continue
                try:
                    parsed = json.loads(raw_json)
                except json.JSONDecodeError:
                    continue
                migrated, changed = _migrate_json_secrets(parsed, backup_key, target_key=target_key)
                if changed:
                    conn.execute(
                        "UPDATE profiles SET platform_credentials=? WHERE id=?",
                        (json.dumps(migrated, ensure_ascii=False), pid),
                    )

    if "vault_items" in tables:
        vcols = {row[1] for row in conn.execute("PRAGMA table_info(vault_items)")}
        for col in ("password_enc", "totp_secret_enc"):
            if col not in vcols:
                continue
            for vid, raw_val in conn.execute(
                f"SELECT id, {col} FROM vault_items WHERE {col} IS NOT NULL AND {col} != ''"
            ):
                new_val, changed = _migrate_cipher_string(raw_val, backup_key, target_key=target_key)
                if changed:
                    conn.execute(f"UPDATE vault_items SET {col}=? WHERE id=?", (new_val, vid))

    if "settings" in tables:
        for skey, raw_val in conn.execute("SELECT key, value FROM settings WHERE value LIKE '%enc:v1:%'"):
            try:
                parsed = json.loads(raw_val)
            except json.JSONDecodeError:
                new_val, changed = _migrate_cipher_string(raw_val, backup_key, target_key=target_key)
                if changed:
                    conn.execute("UPDATE settings SET value=? WHERE key=?", (new_val, skey))
                continue
            migrated, changed = _migrate_json_secrets(parsed, backup_key, target_key=target_key)
            if changed:
                conn.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(migrated, ensure_ascii=False), skey))

    if "trashed_profiles" in tables:
        for tid, raw_json in conn.execute(
            "SELECT id, profile_json FROM trashed_profiles WHERE profile_json LIKE '%enc:v1:%'"
        ):
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError:
                continue
            migrated, changed = _migrate_json_secrets(parsed, backup_key, target_key=target_key)
            if changed:
                conn.execute(
                    "UPDATE trashed_profiles SET profile_json=? WHERE id=?",
                    (json.dumps(migrated, ensure_ascii=False), tid),
                )


def _prepare_incoming(incoming: Path, backup_key: bytes | None = None) -> set[str]:
    """Rebase a private backup copy before changing the live database."""
    restorable: set[str] = set()
    with closing(sqlite3.connect(incoming)) as conn, conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(profiles)")}
        has_engine = "engine" in columns
        engine_expr = "engine" if has_engine else "'chromium'"
        profiles = conn.execute(f"SELECT id, {engine_expr} FROM profiles").fetchall()
        for profile_id, engine_name in profiles:
            dest = config.profile_directory(profile_id)
            conn.execute("UPDATE profiles SET user_data_dir=? WHERE id=?", (str(dest), profile_id))
            if engine_name in ("chromium", "camoufox"):
                restorable.add(profile_id)

        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trashed_profiles'").fetchone():
            active_ids = {profile_id for profile_id, _ in profiles}
            for ident, name, engine_name, payload, history, extensions, purge_started in conn.execute(
                "SELECT id, name, engine, profile_json, sessions_json, extensions_json, purge_started FROM trashed_profiles"
            ):
                dest = config.profile_directory(ident)
                if not all(isinstance(value, str) for value in (payload, history, extensions)):
                    raise ValueError("备份中回收站环境的配置无效")
                try:
                    profile = json.loads(payload)
                    sessions = json.loads(history)
                    ext_ids = json.loads(extensions)
                except json.JSONDecodeError as exc:
                    raise ValueError("备份中回收站环境的配置无效") from exc
                if (
                    ident in active_ids
                    or not isinstance(profile, dict)
                    or profile.get("id") != ident
                    or profile.get("name") != name
                    or profile.get("engine") != engine_name
                    or engine_name not in ("chromium", "camoufox")
                ):
                    raise ValueError("备份中回收站环境的信息不一致")
                if (
                    not db.valid_archived_sessions(sessions, ident)
                    or not isinstance(ext_ids, list)
                    or any(not isinstance(e, str) for e in ext_ids)
                ):
                    raise ValueError("备份中的回收站会话或扩展记录无效")
                profile["user_data_dir"] = str(dest)
                profile["engine"] = "chromium"
                profile["os"] = "native"
                profile["fingerprint"] = "{}"
                conn.execute(
                    "UPDATE trashed_profiles SET engine='chromium', profile_json=? WHERE id=?",
                    (json.dumps(profile, ensure_ascii=False), ident),
                )
                if not purge_started:
                    restorable.add(ident)

        _migrate_all_secrets(conn, backup_key)

        conn.execute("UPDATE profiles SET status='ready' WHERE status='running'")
        conn.execute("UPDATE profiles SET last_session_id=NULL")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_runtime'").fetchone():
            conn.execute("DELETE FROM session_runtime")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
            conn.execute(
                "UPDATE sessions SET state='stopped', pid=NULL, ended_at=COALESCE(ended_at, ?) "
                "WHERE state IN ('starting', 'running', 'stopping')",
                (datetime.now(timezone.utc).isoformat(),),
            )
    return restorable


def _assert_no_active_sessions_for_restore() -> None:
    if not config.DB_PATH.exists():
        return
    with db.session() as conn:
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'"
        ).fetchone():
            active = conn.execute(
                "SELECT COUNT(*) AS n FROM sessions WHERE state IN ('starting', 'running', 'stopping')"
            ).fetchone()["n"]
            if active:
                raise ValueError(f"还有 {active} 个环境正在运行或启动中，请先关闭后再恢复备份")


def restore(archive: bytes, *, passphrase: str | None = None) -> dict[str, Any]:
    """从备份包恢复。会先校验、再把当前数据库备份成 .bak。"""
    global _RESTORE_ACTIVE
    if not _RESTORE_LOCK.acquire(blocking=False):
        raise ValueError("当前已有备份恢复任务正在进行，请等待完成后重试")
    _RESTORE_ACTIVE = True
    try:
        return _restore_locked(archive, passphrase=passphrase)
    finally:
        _RESTORE_ACTIVE = False
        _RESTORE_LOCK.release()


def _restore_locked(archive: bytes, *, passphrase: str | None = None) -> dict[str, Any]:
    _assert_no_active_sessions_for_restore()
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile:
        raise ValueError("不是有效的 zip 备份文件")
    names = set(zf.namelist())
    if DB_NAME not in names:
        raise ValueError("备份包缺少 moltskin.db")
    manifest = {}
    if MANIFEST in names:
        try:
            manifest = json.loads(zf.read(MANIFEST).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            manifest = {}

    workdir = Path(tempfile.mkdtemp(prefix="moltskin-restore-"))
    try:
        try:
            _safe_extract(zf, workdir)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError) as exc:
            raise ValueError(f"备份包无法解压：{exc}") from exc
        incoming = workdir / DB_NAME

        backup_key = None
        wrapped_key_path = workdir / WRAPPED_KEY_ARC
        backup_key_path = workdir / "secrets" / "proxy.key"
        if wrapped_key_path.is_file():
            backup_key = _unwrap_master_key_with_passphrase(wrapped_key_path.read_bytes(), passphrase)
        elif backup_key_path.is_file():
            backup_key = backup_key_path.read_bytes().strip()
        try:
            restorable = _prepare_incoming(incoming, backup_key)
        except sqlite3.Error as exc:
            raise ValueError(f"备份中的数据库不可用：{exc}") from exc

        # Validate and re-key on the private copy before changing the live
        # database. An old destination snapshot is never part of the archive.
        profiles_in = workdir / "profiles"
        cookie_profiles = manifest.get("cookie_profiles", []) if isinstance(manifest, dict) else []
        if not isinstance(cookie_profiles, list) or any(
            not isinstance(pid, str) or pid not in restorable
            or not cookie_store.chromium_cookies_path(profiles_in / pid).is_file() for pid in cookie_profiles
        ):
            raise ValueError("备份中的窗口 Cookie 数据库缺失或与清单不符")
        cookie_profiles = set(cookie_profiles)
        is_full_profile_backup = bool(isinstance(manifest, dict) and manifest.get("include_profiles") is True)
        raw_excluded = manifest.get("profile_data_excluded") if isinstance(manifest, dict) else []
        excluded_profile_ids = (
            {str(pid) for pid in raw_excluded if isinstance(pid, str)}
            if isinstance(raw_excluded, list)
            else set()
        )
        if profiles_in.is_dir():
            for profile_dir in profiles_in.iterdir():
                if profile_dir.is_dir() and profile_dir.name in restorable:
                    cookie_store.hydrate_portable_chromium_cookies(profile_dir, backup_key=backup_key)
                    if profile_dir.name in cookie_profiles or is_full_profile_backup:
                        if profile_dir.name in cookie_profiles:
                            cookie_store.read_cookies(profile_dir, strict=True)
                        dest = config.profile_directory(profile_dir.name)
                        for rel in cookie_store.CHROMIUM_COOKIE_FILES:
                            target = dest / rel
                            if target.is_symlink() or target.resolve() != target or (target.exists() and not target.is_file()):
                                raise ValueError("恢复目标 Cookie 路径异常，已取消恢复")

        config.ensure_dirs()
        token = uuid.uuid4().hex[:10]
        stage_root = config.DATA_DIR / f".restore-stage-{token}"
        rollback_root = config.DATA_DIR / f".restore-rollback-{token}"
        stage_root.mkdir(mode=0o700, parents=False, exist_ok=False)
        rollback_root.mkdir(mode=0o700, parents=False, exist_ok=False)

        backup_path = config.DB_PATH.with_suffix(".db.bak")
        step = "stage_db"
        keep_rollback = False
        try:
            # Phase 1: Stage & verify every artifact on the same filesystem without mutating live data.
            staged_db = stage_root / "db" / config.DB_PATH.name
            staged_db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _copy_database(incoming.resolve(), staged_db)
            db_ok, db_detail = db.check_db_integrity(staged_db, quick=True, allow_empty=False)
            if not db_ok:
                raise ValueError(f"备份数据库完整性校验失败，已中止恢复：{db_detail}")

            ops: list[tuple[str, Path, Path]] = []
            removals: list[tuple[str, Path]] = []

            step = "stage_extensions"
            ext_in = workdir / "extensions"
            target_ext = config.DATA_DIR / "extensions"
            incoming_ext_rels: set[str] = set()
            if ext_in.exists():
                for path in ext_in.rglob("*"):
                    if path.is_file():
                        rel = path.relative_to(ext_in)
                        incoming_ext_rels.add(rel.as_posix())
                        staged_ext = stage_root / "extensions" / rel
                        staged_ext.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(path, staged_ext)
                        ops.append(("commit_extensions", staged_ext, target_ext / rel))
            # Replace extensions cleanly when restoring a backup that declares extensions state
            # (or ships an extensions/ tree), removing stale files that were not in the archive (Issue #73).
            if target_ext.is_dir() and (
                ext_in.exists() or (isinstance(manifest, dict) and isinstance(manifest.get("extensions"), int))
            ):
                for existing_ext in target_ext.rglob("*"):
                    if existing_ext.is_symlink() or not existing_ext.is_file():
                        continue
                    rel_posix = existing_ext.relative_to(target_ext).as_posix()
                    if rel_posix not in incoming_ext_rels:
                        removals.append(("commit_extensions", existing_ext))

            step = "stage_profiles"
            restored_profiles = 0
            restored_profile_ids: set[str] = set()
            staged_rels_by_profile: dict[str, set[str]] = {}
            if profiles_in.exists():
                for profile_dir in profiles_in.iterdir():
                    if not profile_dir.is_dir() or profile_dir.name not in restorable:
                        continue
                    step = f"stage_profile:{profile_dir.name}"
                    dest = config.profile_directory(profile_dir.name)
                    for sqlite_rel in (
                        "Default/Network/Cookies",
                        "Default/Cookies",
                        "Default/LocalStorage",
                        "Default/SessionStorage",
                    ):
                        if is_full_profile_backup or (profile_dir / sqlite_rel).is_file():
                            for suffix in ("-wal", "-shm", "-journal"):
                                removals.append((f"commit_profile:{profile_dir.name}", Path(str(dest / sqlite_rel) + suffix)))
                    copied_any = False
                    incoming_rels: set[str] = set()
                    for item in profile_dir.rglob("*"):
                        if not item.is_file():
                            continue
                        rel = item.relative_to(profile_dir)
                        rel_posix = rel.as_posix()
                        if not _is_allowed_chromium_restore_rel(rel_posix):
                            continue
                        incoming_rels.add(rel_posix)
                        staged_item = stage_root / "profiles" / profile_dir.name / rel
                        staged_item.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(item, staged_item)
                        ops.append((f"commit_profile:{profile_dir.name}", staged_item, dest / rel))
                        copied_any = True
                    staged_rels_by_profile[profile_dir.name] = incoming_rels
                    # Only a verified full backup may remove absent companions.
                    # Keep config-only and older, partial archives non-destructive.
                    if profile_dir.name in cookie_profiles or is_full_profile_backup:
                        for rel in cookie_store.CHROMIUM_COOKIE_FILES:
                            if rel not in incoming_rels:
                                removals.append((f"commit_profile:{profile_dir.name}", dest / rel))
                    if copied_any:
                        restored_profiles += 1
                        restored_profile_ids.add(profile_dir.name)

            # For full profile backups (`include_profiles=True`), replace each non-excluded
            # profile's Chromium state cleanly rather than merging over stale storage/cookies (Issue #73).
            if is_full_profile_backup:
                for pid in sorted(restorable - excluded_profile_ids):
                    dest = config.profile_directory(pid)
                    if not dest.is_dir() or dest.is_symlink():
                        continue
                    incoming_rels = staged_rels_by_profile.get(pid, set())
                    for existing_file, rel_arc in _iter_chromium_state_files(dest):
                        if rel_arc not in incoming_rels:
                            removals.append((f"commit_profile:{pid}", existing_file))
                    for rel in cookie_store.CHROMIUM_COOKIE_FILES:
                        if rel not in incoming_rels:
                            removals.append((f"commit_profile:{pid}", dest / rel))
                    for sqlite_rel in (
                        "Default/Network/Cookies",
                        "Default/Cookies",
                        "Default/LocalStorage",
                        "Default/SessionStorage",
                    ):
                        for suffix in ("-wal", "-shm", "-journal"):
                            removals.append((f"commit_profile:{pid}", Path(str(dest / sqlite_rel) + suffix)))

            # Re-verify zero sessions started while staging before mutating live DB/files (Issue #76).
            _assert_no_active_sessions_for_restore()

            # Take an atomic safety copy of the live DB only after all staging succeeded.
            step = "backup_current_db"
            rollback_db: Path | None = None
            had_live_db = config.DB_PATH.exists()
            if had_live_db:
                bak_tmp = stage_root / "live-db.bak.tmp"
                _copy_database(config.DB_PATH.resolve(), bak_tmp)
                _atomic_move_file(bak_tmp, backup_path)
                rollback_db = rollback_root / "live-db.rollback.db"
                shutil.copy2(backup_path, rollback_db)

            # Phase 2: Transactional swap with automatic full rollback on any failure.
            # Commit extensions & profiles via same-fs atomic rename, and DB via SQLite's
            # transactional backup API so any open SQLite connections observe the update cleanly
            # while remaining 100% rollbackable from ``rollback_db``.
            undo: list[tuple[Path, Path | None]] = []
            rb_seq = 0
            db_touched = False
            try:
                step = "commit_db"
                # Mark db_touched BEFORE writing so any mid-copy failure still triggers
                # rollback + integrity check from ``rollback_db`` (Issue #34).
                db_touched = True
                _copy_database(staged_db.resolve(), config.DB_PATH)
                live_ok, live_detail = db.check_db_integrity(config.DB_PATH, quick=True, allow_empty=False)
                if not live_ok:
                    raise sqlite3.DatabaseError(f"写入后数据库完整性校验失败：{live_detail}")

                for op_step, staged_src, live_dst in ops:
                    step = op_step
                    if live_dst.exists() or live_dst.is_symlink():
                        rb_seq += 1
                        rb_slot = rollback_root / f"rb-{rb_seq:06d}"
                        _atomic_move_file(live_dst, rb_slot)
                        undo.append((live_dst, rb_slot))
                    else:
                        undo.append((live_dst, None))
                    _atomic_move_file(staged_src, live_dst)

                restored_targets = {live_dst for _, _, live_dst in ops}
                for rem_step, rem_path in removals:
                    if rem_path in restored_targets:
                        continue
                    step = rem_step
                    if rem_path.exists() or rem_path.is_symlink():
                        rb_seq += 1
                        rb_slot = rollback_root / f"rem-{rb_seq:06d}"
                        _atomic_move_file(rem_path, rb_slot)
                        undo.append((rem_path, rb_slot))

                step = "refresh_trash_identities"
                with db.session() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trashed_profiles'"
                    ).fetchone():
                        for ident, raw_json in conn.execute(
                            "SELECT id, profile_json FROM trashed_profiles"
                        ).fetchall():
                            try:
                                prof = json.loads(raw_json)
                            except (TypeError, ValueError):
                                continue
                            if not isinstance(prof, dict):
                                continue
                            dest = config.profile_directory(ident)
                            changed = False
                            if ident in restored_profile_ids and dest.is_dir():
                                new_id = config.profile_directory_identity(dest)
                                cleared_flag = bool(prof.pop("_directory_missing_from_backup", None))
                                if prof.get("_directory_id") != new_id or cleared_flag:
                                    prof["_directory_id"] = new_id
                                    changed = True
                            elif not dest.exists() and prof.get("_directory_id"):
                                # Keep `_directory_id` intact so any foreign directory later placed
                                # at `dest` is still rejected as PROFILE_CHANGED, while marking the
                                # record so recycle.restore() fails closed with TRASH_DIRECTORY_MISSING
                                # unless the user explicitly confirms creating an empty directory.
                                if not prof.get("_directory_missing_from_backup"):
                                    prof["_directory_missing_from_backup"] = True
                                    changed = True
                            if changed:
                                conn.execute(
                                    "UPDATE trashed_profiles SET profile_json=? WHERE id=?",
                                    (json.dumps(prof, ensure_ascii=False), ident),
                                )
                    # Never auto-execute local Python plugin directories imported from a backup
                    # archive: strip `moltskin_plugin_dirs` so untrusted backups cannot achieve RCE.
                    if conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'"
                    ).fetchone():
                        conn.execute("DELETE FROM settings WHERE key = 'moltskin_plugin_dirs'")
            except Exception as exc:
                rollback_ok = True
                for live_dst, rb_slot in reversed(undo):
                    try:
                        if rb_slot is None:
                            live_dst.unlink(missing_ok=True)
                        elif rb_slot.exists() or rb_slot.is_symlink():
                            _atomic_move_file(rb_slot, live_dst)
                    except OSError:
                        rollback_ok = False
                if db_touched:
                    try:
                        if rollback_db is not None and rollback_db.is_file():
                            _copy_database(rollback_db.resolve(), config.DB_PATH)
                            rb_ok, _ = db.check_db_integrity(config.DB_PATH, quick=True)
                            if not rb_ok:
                                rollback_ok = False
                        elif not had_live_db:
                            config.DB_PATH.unlink(missing_ok=True)
                    except (OSError, sqlite3.Error):
                        rollback_ok = False
                preserved_rb: str | None = None
                preserved_bak = str(backup_path) if backup_path.exists() else None
                if rollback_ok:
                    suffix_msg = "已自动回滚保留原数据"
                else:
                    # Preserve rollback_root when rollback itself failed so the last original copy
                    # is never deleted by `finally` (Issue #33).
                    keep_rollback = True
                    preserved_rb = str(rollback_root)
                    suffix_msg = f"回滚过程中出现部分异常，已保留原副本目录 {rollback_root}"
                    if preserved_bak:
                        suffix_msg += f" 与数据库备份 {preserved_bak}"
                raise BackupRestoreError(
                    step,
                    f"恢复在「{step}」阶段失败（{suffix_msg}）：{exc}",
                    rolled_back=rollback_ok,
                    rollback_path=preserved_rb,
                    backup_path=preserved_bak,
                ) from exc

            return {
                "profiles": restored_profiles,
                "extensions": sum(1 for p in (config.DATA_DIR / "extensions").rglob("*") if p.is_file())
                if (config.DATA_DIR / "extensions").exists()
                else 0,
                "manifest": manifest,
                "backup_path": str(backup_path) if backup_path.exists() else None,
            }
        except (ValueError, BackupRestoreError):
            raise
        except Exception as exc:
            raise BackupRestoreError(
                step,
                f"恢复在「{step}」阶段失败，原数据未被修改：{exc}",
                rolled_back=True,
            ) from exc
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)
            if not keep_rollback:
                shutil.rmtree(rollback_root, ignore_errors=True)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
