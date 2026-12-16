"""End-to-end encrypted (.mskin) profile bundles, 3-way BYOS team sync engine, and safe lease locks."""

from __future__ import annotations

import base64
import datetime as dt
import functools
import hashlib
import io
import json
import os
import platform
import shutil
import socket
import struct
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from moltskin._platforms import current as host_platform

from . import backup, chromium_presets, config, cookies as cookie_store, db, sync_storage, vault as secret_vault
from .secret_store import decrypt, encrypt

BUNDLE_MAGIC = b"MSKIN1\x00\x00"
KDF_ITERATIONS = 260_000
INVITE_PREFIX = "mskin-team-v1:"
DEFAULT_LEASE_TTL = 120  # seconds
HEARTBEAT_INTERVAL = 45  # seconds
CLOSE_WAIT_SECONDS = 5
MAX_BUNDLE_BYTES = 100 * 1024 * 1024  # 100 MiB compressed
MAX_STATE_UNCOMPRESSED_BYTES = 250 * 1024 * 1024  # 250 MiB zip-bomb guard

_SYNC_CFG_KEY = "team_sync_config"
_DEVICE_ID_KEY = "team_sync_device_id"

_PROFILE_SYNC_FIELDS = (
    "name",
    "tags",
    "remark",
    "engine",
    "chromium_version",
    "chromium_user_agent",
    "preview_platform",
    "preview_platform_version",
    "preview_architecture",
    "local_fonts",
    "media_capture",
    "geolocation",
    "geolocation_latitude",
    "geolocation_longitude",
    "geolocation_accuracy",
    "webrtc_policy",
    "hardware_reporting",
    "canvas_readback",
    "webgl_debug_info",
    "chromium_js_heap_mb",
    "chromium_mute_audio",
    "chromium_renderer_limit",
    "chromium_hardware_concurrency",
    "chromium_device_memory",
    "browser_language",
    "browser_timezone",
    "locale_auto",
    "browser_window_size",
    "chromium_screen",
    "chromium_platform",
    "chromium_webgl",
    "chromium_canvas_noise",
    "chromium_audio_noise",
    "startup_page",
    "startup_urls",
    "block_images",
    "social_platform",
    "account_username",
    "sms_phone",
    "badge_text",
    "badge_color",
    "store_guard_enabled",
)

# In-process guards serialize local profile edits. Cross-client exclusion is
# provided by the storage CAS on the lease, never by these Python locks.
_guard_meta_lock = threading.Lock()
_profile_guards: dict[str, threading.RLock] = {}
_heartbeat_lock = threading.Lock()
_heartbeat_stops: dict[str, threading.Event] = {}
_active_lock_tokens: dict[str, str] = {}
_pending_closes: dict[str, threading.Thread] = {}


def _profile_guard(profile_id: str) -> threading.RLock:
    with _guard_meta_lock:
        guard = _profile_guards.get(profile_id)
        if guard is None:
            guard = threading.RLock()
            _profile_guards[profile_id] = guard
        return guard


class TeamSyncError(RuntimeError):
    """Domain error mapped cleanly to HTTP status codes by the router."""

    def __init__(self, code: str, message: str, status: int = 400, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail or {}


# ---------------------------------------------------------------------------
# E2EE Envelope (PBKDF2-HMAC-SHA256 + Fernet, LRU-cached key derivation)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def _derive_fernet_direct(pass_bytes: bytes, salt: bytes, iterations: int) -> Fernet:
    derived = hashlib.pbkdf2_hmac("sha256", pass_bytes, salt, iterations, dklen=32)
    return Fernet(base64.urlsafe_b64encode(derived))


def _derive_fernet(passphrase: str, salt: bytes, iterations: int = KDF_ITERATIONS) -> Fernet:
    if not passphrase or len(passphrase) < 4:
        raise TeamSyncError("INVALID_PASSPHRASE", "团队/迁移包加密口令至少需要 4 位字符", 422)
    return _derive_fernet_direct(passphrase.encode("utf-8"), salt, iterations)


def encrypt_envelope(plaintext: bytes, passphrase: str) -> bytes:
    salt = os.urandom(16)
    token = _derive_fernet(passphrase, salt, KDF_ITERATIONS).encrypt(plaintext)
    return BUNDLE_MAGIC + struct.pack("!I", KDF_ITERATIONS) + salt + token


def decrypt_envelope(blob: bytes, passphrase: str) -> bytes:
    header_len = len(BUNDLE_MAGIC) + 4 + 16
    if not blob or len(blob) <= header_len or not blob.startswith(BUNDLE_MAGIC):
        raise TeamSyncError("INVALID_BUNDLE", "文件或云端数据不是有效的 Moltskin 加密同步格式", 422)
    iters = struct.unpack("!I", blob[len(BUNDLE_MAGIC) : len(BUNDLE_MAGIC) + 4])[0]
    if not (10_000 <= iters <= 2_000_000):
        raise TeamSyncError("INVALID_BUNDLE", "加密参数超出安全范围", 422)
    salt = blob[len(BUNDLE_MAGIC) + 4 : header_len]
    token = blob[header_len:]
    try:
        return _derive_fernet(passphrase, salt, iters).decrypt(token)
    except InvalidToken as exc:
        raise TeamSyncError("WRONG_PASSPHRASE", "加密口令错误或数据已损坏，请核对团队口令", 422) from exc


# ---------------------------------------------------------------------------
# Local sync state table & device identity
# ---------------------------------------------------------------------------


def _ensure_sync_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS profile_sync_state (
            profile_id     TEXT PRIMARY KEY,
            remote_rev     INTEGER NOT NULL DEFAULT 0,
            origin_os      TEXT NOT NULL DEFAULT '',
            last_synced_at TEXT,
            last_synced_by TEXT NOT NULL DEFAULT '',
            synced_hash    TEXT NOT NULL DEFAULT '',
            last_error     TEXT NOT NULL DEFAULT '',
            needs_review   INTEGER NOT NULL DEFAULT 0,
            had_cookie_db  INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(profile_sync_state)").fetchall()}
    if "synced_hash" not in cols:
        conn.execute("ALTER TABLE profile_sync_state ADD COLUMN synced_hash TEXT NOT NULL DEFAULT ''")
    if "last_error" not in cols:
        conn.execute("ALTER TABLE profile_sync_state ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
    if "needs_review" not in cols:
        conn.execute("ALTER TABLE profile_sync_state ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0")
    if "had_cookie_db" not in cols:
        conn.execute("ALTER TABLE profile_sync_state ADD COLUMN had_cookie_db INTEGER NOT NULL DEFAULT 0")


def _save_baseline(conn, profile_id: str, directory: Path, revision: int, origin: str,
                   timestamp: str, member: str, content_hash: str) -> None:
    conn.execute(
        """
        INSERT INTO profile_sync_state(profile_id, remote_rev, origin_os, last_synced_at, last_synced_by,
                                       synced_hash, last_error, had_cookie_db)
        VALUES (?, ?, ?, ?, ?, ?, '', ?)
        ON CONFLICT(profile_id) DO UPDATE SET
            remote_rev=excluded.remote_rev,
            origin_os=excluded.origin_os,
            last_synced_at=excluded.last_synced_at,
            last_synced_by=excluded.last_synced_by,
            synced_hash=excluded.synced_hash,
            last_error='', needs_review=0, had_cookie_db=excluded.had_cookie_db
        """,
        (profile_id, revision, origin, timestamp, member, content_hash,
         int(cookie_store.chromium_cookies_path(directory).is_file())),
    )


def _record_sync_error(profile_id: str, message: str, *, needs_review: bool = False) -> None:
    try:
        with db.session() as conn:
            _ensure_sync_table(conn)
            conn.execute(
                """
                INSERT INTO profile_sync_state(profile_id, remote_rev, origin_os, last_error, needs_review)
                VALUES (?, 0, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET last_error=excluded.last_error,
                    needs_review=MAX(needs_review, excluded.needs_review)
                """,
                (profile_id, host_platform.family, (message or "")[:400], int(needs_review)),
            )
    except Exception:  # noqa: BLE001
        pass


def get_device_id() -> str:
    val = str(db.get_setting(_DEVICE_ID_KEY, "") or "").strip()
    if val:
        return val
    # Two first launches of different windows can race on a fresh database.
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        val = db.get_settings({_DEVICE_ID_KEY: ""}, conn=conn)[_DEVICE_ID_KEY]
        if not val:
            val = f"dev_{uuid.uuid4().hex[:12]}"
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (_DEVICE_ID_KEY, json.dumps(val)))
        return val


def default_member_name() -> str:
    host = (socket.gethostname() or platform.node() or "device").split(".")[0][:24]
    os_tag = {"macos": "Mac", "windows": "Win", "linux": "Linux"}.get(host_platform.family, host_platform.family)
    return f"{host}-{os_tag}"


def _default_raw_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "provider": "s3",  # s3 | webdav | local
        "member_name": default_member_name(),
        "prefix": "moltskin-team",
        # S3-compatible
        "s3_endpoint": "",
        "s3_bucket": "",
        "s3_region": "auto",
        "s3_access_key": "",
        "s3_secret_key_enc": "",
        "s3_path_style": True,
        # WebDAV
        "webdav_url": "",
        "webdav_user": "",
        "webdav_password_enc": "",
        # Shared folder
        "local_dir": "",
        # Team E2EE passphrase
        "passphrase_enc": "",
        # Automation toggles
        "auto_lock_pull": True,
        "auto_push_on_close": True,
        "warn_cross_os": True,
        "lease_ttl_sec": DEFAULT_LEASE_TTL,
    }


def _load_raw_config() -> dict[str, Any]:
    base = _default_raw_config()
    saved = db.get_setting(_SYNC_CFG_KEY, None)
    if isinstance(saved, dict):
        base.update(saved)
    return base


def _decrypt_optional(val: str, *, required_if_set: bool = False) -> str:
    if not val:
        return ""
    try:
        return decrypt(val) or ""
    except Exception as exc:
        if required_if_set:
            raise TeamSyncError("SYNC_STATE_INCOMPLETE", "本地加密字段无法读取，已保留上一个版本", 409) from exc
        return ""


def get_decrypted_config(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = _load_raw_config()
    cfg = {
        "enabled": bool(raw.get("enabled", False)),
        "provider": str(raw.get("provider") or "s3").strip().lower(),
        "member_name": str(raw.get("member_name") or "").strip() or default_member_name(),
        "prefix": str(raw.get("prefix") or "moltskin-team").strip(),
        "s3_endpoint": str(raw.get("s3_endpoint") or "").strip(),
        "s3_bucket": str(raw.get("s3_bucket") or "").strip(),
        "s3_region": str(raw.get("s3_region") or "auto").strip() or "auto",
        "s3_access_key": str(raw.get("s3_access_key") or "").strip(),
        "s3_secret_key": _decrypt_optional(str(raw.get("s3_secret_key_enc") or "")),
        "s3_path_style": bool(raw.get("s3_path_style", True)),
        "webdav_url": str(raw.get("webdav_url") or "").strip(),
        "webdav_user": str(raw.get("webdav_user") or "").strip(),
        "webdav_password": _decrypt_optional(str(raw.get("webdav_password_enc") or "")),
        "local_dir": str(raw.get("local_dir") or "").strip(),
        "passphrase": _decrypt_optional(str(raw.get("passphrase_enc") or "")),
        "auto_lock_pull": bool(raw.get("auto_lock_pull", True)),
        "auto_push_on_close": bool(raw.get("auto_push_on_close", True)),
        "warn_cross_os": bool(raw.get("warn_cross_os", True)),
        "lease_ttl_sec": max(30, min(600, int(raw.get("lease_ttl_sec") or DEFAULT_LEASE_TTL))),
    }
    if isinstance(overrides, dict):
        for k in (
            "enabled", "provider", "member_name", "prefix",
            "s3_endpoint", "s3_bucket", "s3_region", "s3_access_key", "s3_path_style",
            "webdav_url", "webdav_user", "local_dir",
            "auto_lock_pull", "auto_push_on_close", "warn_cross_os", "lease_ttl_sec",
        ):
            if k in overrides and overrides[k] is not None:
                cfg[k] = overrides[k]
        for secret_k in ("s3_secret_key", "webdav_password", "passphrase"):
            v = overrides.get(secret_k)
            if isinstance(v, str) and v.strip():
                cfg[secret_k] = v.strip()
    return cfg


def get_public_config() -> dict[str, Any]:
    cfg = get_decrypted_config()
    return {
        "enabled": cfg["enabled"],
        "provider": cfg["provider"],
        "member_name": cfg["member_name"],
        "device_id": get_device_id(),
        "current_os": host_platform.family,
        "prefix": cfg["prefix"],
        "s3_endpoint": cfg["s3_endpoint"],
        "s3_bucket": cfg["s3_bucket"],
        "s3_region": cfg["s3_region"],
        "s3_access_key": cfg["s3_access_key"],
        "has_s3_secret_key": bool(cfg["s3_secret_key"]),
        "s3_path_style": cfg["s3_path_style"],
        "webdav_url": cfg["webdav_url"],
        "webdav_user": cfg["webdav_user"],
        "has_webdav_password": bool(cfg["webdav_password"]),
        "local_dir": cfg["local_dir"],
        "has_passphrase": bool(cfg["passphrase"]),
        "auto_lock_pull": cfg["auto_lock_pull"],
        "auto_push_on_close": cfg["auto_push_on_close"],
        "warn_cross_os": cfg["warn_cross_os"],
        "lease_ttl_sec": cfg["lease_ttl_sec"],
    }


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    raw = _load_raw_config()
    if "provider" in updates and updates["provider"] is not None:
        prov = str(updates["provider"]).strip().lower()
        if prov not in ("s3", "webdav", "local"):
            raise TeamSyncError("INVALID_PROVIDER", "存储类型仅支持 s3、webdav 或 local", 422)
        raw["provider"] = prov
    for key in ("enabled", "s3_path_style", "auto_lock_pull", "auto_push_on_close", "warn_cross_os"):
        if key in updates and updates[key] is not None:
            raw[key] = bool(updates[key])
    for key in (
        "member_name", "prefix", "s3_endpoint", "s3_bucket", "s3_region", "s3_access_key",
        "webdav_url", "webdav_user", "local_dir",
    ):
        if key in updates and updates[key] is not None:
            raw[key] = str(updates[key]).strip()
    if "lease_ttl_sec" in updates and updates["lease_ttl_sec"] is not None:
        try:
            raw["lease_ttl_sec"] = max(30, min(600, int(updates["lease_ttl_sec"])))
        except (TypeError, ValueError) as exc:
            raise TeamSyncError("INVALID_TTL", "租约超时必须是整数秒数", 422) from exc

    for plain_k, enc_k in (
        ("s3_secret_key", "s3_secret_key_enc"),
        ("webdav_password", "webdav_password_enc"),
        ("passphrase", "passphrase_enc"),
    ):
        if updates.get(f"clear_{plain_k}"):
            raw[enc_k] = ""
        elif plain_k in updates and isinstance(updates[plain_k], str) and updates[plain_k].strip():
            val = updates[plain_k].strip()
            if plain_k == "passphrase" and len(val) < 4:
                raise TeamSyncError("INVALID_PASSPHRASE", "团队加密口令至少需要 4 位字符", 422)
            raw[enc_k] = encrypt(val) or ""

    if raw["enabled"]:
        if not _decrypt_optional(str(raw.get("passphrase_enc") or "")):
            raise TeamSyncError("MISSING_PASSPHRASE", "开启团队协作前请先设置团队加密口令（用于端到端加密）", 422)
        dec = {
            "provider": raw["provider"],
            "prefix": raw["prefix"],
            "s3_endpoint": raw["s3_endpoint"],
            "s3_bucket": raw["s3_bucket"],
            "s3_region": raw["s3_region"],
            "s3_access_key": raw["s3_access_key"],
            "s3_secret_key": _decrypt_optional(str(raw.get("s3_secret_key_enc") or "")),
            "s3_path_style": raw["s3_path_style"],
            "webdav_url": raw["webdav_url"],
            "webdav_user": raw["webdav_user"],
            "webdav_password": _decrypt_optional(str(raw.get("webdav_password_enc") or "")),
            "local_dir": raw["local_dir"],
        }
        try:
            with sync_storage.build_storage(dec):
                pass
        except sync_storage.SyncStorageError as exc:
            raise TeamSyncError("INVALID_STORAGE_CONFIG", str(exc), 422) from exc

    db.set_setting(_SYNC_CFG_KEY, raw)
    db.log("sync.config_update", None, {"enabled": raw["enabled"], "provider": raw["provider"]})
    return get_public_config()


def test_storage_connection(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = get_decrypted_config(overrides)
    try:
        with sync_storage.build_storage(cfg) as storage:
            t0 = time.monotonic()
            storage.test_connection()
            storage.check_conditions(refresh=True)
            latency_ms = int((time.monotonic() - t0) * 1000)
    except sync_storage.SyncStorageError as exc:
        raise TeamSyncError("STORAGE_CONNECT_FAILED", str(exc), 502) from exc
    return {"ok": True, "provider": cfg["provider"], "latency_ms": latency_ms}


# ---------------------------------------------------------------------------
# Team Invite Code (share connection settings E2EE-encrypted with teammates)
# ---------------------------------------------------------------------------


def export_invite_code() -> dict[str, Any]:
    cfg = get_decrypted_config()
    passphrase = cfg["passphrase"]
    if not passphrase:
        raise TeamSyncError("MISSING_PASSPHRASE", "请先设置团队加密口令再生成邀请配置码", 422)
    try:
        with sync_storage.build_storage(cfg):
            pass
    except sync_storage.SyncStorageError as exc:
        raise TeamSyncError("INVALID_STORAGE_CONFIG", str(exc), 422) from exc

    payload = {
        "v": 1,
        "provider": cfg["provider"],
        "prefix": cfg["prefix"],
        "s3_endpoint": cfg["s3_endpoint"],
        "s3_bucket": cfg["s3_bucket"],
        "s3_region": cfg["s3_region"],
        "s3_access_key": cfg["s3_access_key"],
        "s3_secret_key": cfg["s3_secret_key"],
        "s3_path_style": cfg["s3_path_style"],
        "webdav_url": cfg["webdav_url"],
        "webdav_user": cfg["webdav_user"],
        "webdav_password": cfg["webdav_password"],
        "local_dir": cfg["local_dir"],
        "auto_lock_pull": cfg["auto_lock_pull"],
        "auto_push_on_close": cfg["auto_push_on_close"],
        "warn_cross_os": cfg["warn_cross_os"],
        "lease_ttl_sec": cfg["lease_ttl_sec"],
    }
    sealed = encrypt_envelope(json.dumps(payload, ensure_ascii=False).encode("utf-8"), passphrase)
    code = INVITE_PREFIX + base64.urlsafe_b64encode(sealed).decode("ascii")
    return {"invite_code": code, "provider": cfg["provider"]}


def import_invite_code(invite_code: str, passphrase: str, member_name: str = "") -> dict[str, Any]:
    text = (invite_code or "").strip()
    if not text.startswith(INVITE_PREFIX):
        raise TeamSyncError("INVALID_INVITE", "邀请配置码格式无效（应以 mskin-team-v1: 开头）", 422)
    try:
        sealed = base64.urlsafe_b64decode(text[len(INVITE_PREFIX) :].encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise TeamSyncError("INVALID_INVITE", "邀请配置码编码损坏", 422) from exc
    raw_bytes = decrypt_envelope(sealed, passphrase)
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TeamSyncError("INVALID_INVITE", "邀请配置内容损坏", 422) from exc
    if not isinstance(payload, dict) or payload.get("provider") not in ("s3", "webdav", "local"):
        raise TeamSyncError("INVALID_INVITE", "邀请配置缺少有效的存储配置", 422)

    updates = {
        **payload,
        "enabled": True,
        "passphrase": passphrase,
        "member_name": (member_name or "").strip() or default_member_name(),
    }
    return save_config(updates)


# ---------------------------------------------------------------------------
# Single-profile manifest, deterministic content hash, and atomic state I/O
# ---------------------------------------------------------------------------


def _build_profile_manifest(
    profile_id: str, *, revision: int = 1, updated_by: str = "", conn=None, validate_source: bool = True,
) -> tuple[dict[str, Any], Path]:
    with (db.session() if conn is None else nullcontext(conn)) as conn:
        _ensure_sync_table(conn)
        row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if row is None:
            raise TeamSyncError("PROFILE_NOT_FOUND", "环境不存在", 404)
        if row["status"] == "running":
            raise TeamSyncError("PROFILE_RUNNING", "请先关闭该窗口再导出或推送同步", 409)

        sync_row = conn.execute("SELECT * FROM profile_sync_state WHERE profile_id=?", (profile_id,)).fetchone()
        directory = config.stored_profile_directory(profile_id, row["user_data_dir"])
        if validate_source:
            try:
                cookie_store.check_snapshot_source(directory, dict(sync_row) if sync_row else {})
            except cookie_store.CookieSnapshotError as exc:
                raise TeamSyncError(exc.code, str(exc), 409) from exc
        origin_os = (sync_row["origin_os"] if sync_row and sync_row["origin_os"] else "") or host_platform.family

        group_name = ""
        if row["group_id"]:
            g = conn.execute("SELECT name FROM groups WHERE id=?", (row["group_id"],)).fetchone()
            if g:
                group_name = str(g["name"] or "")

        mod_row = conn.execute("SELECT module FROM profile_modules WHERE profile_id=?", (profile_id,)).fetchone()
        modules_str = str(mod_row["module"] or "") if mod_row else ""

        proxy_obj: dict[str, Any] | None = None
        if row["proxy_id"]:
            px = conn.execute("SELECT * FROM proxies WHERE id=?", (row["proxy_id"],)).fetchone()
            if px:
                proxy_obj = {
                    "name": px["name"],
                    "protocol": px["protocol"],
                    "host": px["host"],
                    "port": int(px["port"]),
                    "username": px["username"] or "",
                    "password": _decrypt_optional(str(px["password"] or ""), required_if_set=True),
                    "country": px["country"] or "",
                    "timezone": px["timezone"] or "",
                }

        profile_fields: dict[str, Any] = {}
        row_keys = set(row.keys())
        for k in _PROFILE_SYNC_FIELDS:
            if k in row_keys:
                profile_fields[k] = row[k]
        for field in ("account_password", "totp_secret"):
            profile_fields[field] = _decrypt_optional(str(row[field] or ""), required_if_set=True)

        manifest = {
            "bundle_version": 1,
            "profile_id": profile_id,
            "revision": revision,
            "origin_os": origin_os,
            "updated_by": updated_by or default_member_name(),
            "updated_at": db.now(),
            "group_name": group_name,
            "modules": modules_str,
            "proxy": proxy_obj,
            "profile": profile_fields,
        }
        return manifest, directory


def _pack_profile_state_zip(user_data_dir: Path, *, hash_only: bool = False) -> tuple[bytes, str]:
    """A read failure is never a deletion. Hash checks need no compression."""
    if not user_data_dir.is_dir() or user_data_dir.is_symlink():
        raise TeamSyncError("SYNC_STATE_INCOMPLETE", "窗口数据目录缺失或异常，未发布本地状态", 409)
    buf = io.BytesIO()
    digest = hashlib.sha256()
    try:
        items = cookie_store.read_cookies(user_data_dir, engine="chromium", strict=True)
        if not isinstance(items, list):
            raise ValueError("invalid snapshot")
        cookies_bytes = json.dumps(items, ensure_ascii=False, sort_keys=True).encode("utf-8")
        digest.update(b"cookies:")
        digest.update(cookies_bytes)
        with (nullcontext() if hash_only else zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED)) as zf:
            if zf:
                zf.writestr("cookies.json", cookies_bytes)
                # Older writers silently encoded read failures as []. Only a
                # verified writer may authorize deletion on another device.
                zf.writestr("cookies.complete", b"1")
            entries = sorted(backup._iter_chromium_state_files(user_data_dir), key=lambda pair: pair[1])
            for src, rel in entries:
                if rel in cookie_store.CHROMIUM_COOKIE_FILES:
                    continue
                payload = src.read_bytes()
                if zf:
                    zf.writestr(f"state/{rel}", payload)
                digest.update(rel.encode("utf-8"))
                digest.update(hashlib.sha256(payload).digest())
    except cookie_store.CookieSnapshotError as exc:
        raise TeamSyncError("SYNC_STATE_INCOMPLETE", str(exc), 409) from exc
    except Exception as exc:
        raise TeamSyncError("SYNC_STATE_INCOMPLETE", "窗口数据读取失败，未发布本地状态，请检查后重试", 409) from exc
    return buf.getvalue(), digest.hexdigest()


def _compute_content_hash(manifest: dict[str, Any], state_hash: str) -> str:
    """Deterministic digest of a profile's config + credentials + proxy + state for 3-way sync."""
    stable = {
        "group_name": manifest.get("group_name") or "",
        "modules": manifest.get("modules") or "",
        "proxy": manifest.get("proxy"),
        "profile": manifest.get("profile"),
        "state_hash": state_hash,
    }
    raw = json.dumps(stable, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _current_local_hash(profile_id: str, *, conn=None) -> str:
    # During restore, the transaction still owns the pre-restore files and flags.
    manifest, user_data_dir = _build_profile_manifest(profile_id, conn=conn, validate_source=conn is None)
    _, state_hash = _pack_profile_state_zip(user_data_dir, hash_only=True)
    return _compute_content_hash(manifest, state_hash)


def _stage_state(zf: zipfile.ZipFile, staged: Path, root: Path) -> tuple[list[str], list[dict]]:
    infos = zf.infolist()
    if sum(info.file_size for info in infos) > MAX_STATE_UNCOMPRESSED_BYTES:
        raise TeamSyncError("STATE_TOO_LARGE", "同步状态解压体积超过安全上限（250 MB）", 422)
    if len(set(zf.namelist())) != len(infos):
        raise ValueError("duplicate archive entry")
    items = json.loads(zf.read("cookies.json").decode("utf-8"))
    if not isinstance(items, list):
        raise ValueError("invalid cookie list")
    if "cookies.complete" in zf.namelist():
        if zf.read("cookies.complete") != b"1":
            raise ValueError("invalid snapshot marker")
    elif not items and cookie_store.read_cookies(root, strict=True):
        raise TeamSyncError("SYNC_EMPTY_UNCONFIRMED", "旧版空快照无法确认是否主动清空，已保留本机数据，请用新版重新发布", 409)

    # Stage in an isolated directory with the recipient's key. A legacy
    # pending-session file is encrypted for the sender and must not replace it.
    result = cookie_store.write_cookies(staged, items, mode="replace", engine="chromium")
    expected = cookie_store.normalize_snapshot(items)
    if result.get("applied") != len(items) or cookie_store.read_cookies(staged, strict=True) != expected:
        raise TeamSyncError("SYNC_STATE_MISMATCH", "恢复的 Cookie 与收到的快照不一致，已取消本次同步", 409)
    changes = list(cookie_store.CHROMIUM_COOKIE_FILES)
    for info in infos:
        if info.is_dir() or not info.filename.startswith("state/"):
            continue
        rel = info.filename[len("state/"):]
        if rel in cookie_store.CHROMIUM_COOKIE_FILES or not backup._is_allowed_chromium_restore_rel(rel):
            continue
        if any(part in ("", ".", "..") for part in rel.split("/")) or "\\" in rel or ":" in rel:
            raise ValueError("unsafe archive path")
        target = staged / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            output.write(zf.read(info))
        changes.append(rel)
    return changes, expected


@contextmanager
def _install_profile_state(root: Path, data: bytes):
    """Keep prior files until the enclosing profile + sync baseline transaction commits."""
    work = Path(tempfile.mkdtemp(prefix=".sync-", dir=root))
    staged = work / "new"
    previous = work / "previous"
    rollback = ExitStack()
    try:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                changes, expected = _stage_state(zf, staged, root)
        except TeamSyncError:
            raise
        except Exception as exc:
            raise TeamSyncError("INVALID_STATE_ARCHIVE", "无法验证同步快照，原有数据未变更", 422) from exc

        # No untrusted archive path may traverse a link into another profile.
        for rel in changes:
            target = root / rel
            if target.resolve() != target or target.is_symlink():
                raise ValueError("unsafe profile path")
            source = staged / rel
            if target.exists():
                if not target.is_file():
                    raise ValueError("expected a file")
                saved = previous / rel
                saved.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, saved)
                rollback.callback(saved.replace, target)
            elif source.is_file():
                rollback.callback(target.unlink, missing_ok=True)
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
        if cookie_store.read_cookies(root, strict=True) != expected:
            raise TeamSyncError("SYNC_STATE_MISMATCH", "落盘状态与同步快照不一致，已回滚", 409)
        yield len(expected)
    except BaseException as exc:
        try:
            rollback.close()
        except OSError as rollback_error:
            raise TeamSyncError("SYNC_ROLLBACK_FAILED", f"恢复中断，原件保留在窗口目录 {work.name}/previous，请检查后重试", 500) from rollback_error
        shutil.rmtree(work, ignore_errors=True)
        if isinstance(exc, TeamSyncError) or not isinstance(exc, Exception):
            raise
        raise TeamSyncError("SYNC_RESTORE_FAILED", "恢复窗口数据失败，本次同步未完成", 409) from exc
    else:
        shutil.rmtree(work, ignore_errors=True)


def _upsert_single_profile_vault(
    conn,
    profile_id: str,
    title: str,
    platform_name: str,
    username: str,
    enc_password: str,
    enc_totp: str,
    notes: str,
    ts: str,
) -> None:
    """Keep Vault entry for this single profile up to date without touching other profiles."""
    if not (username or enc_password or enc_totp):
        return
    secret_vault._ensure_table(conn)
    existing = conn.execute(
        "SELECT id FROM vault_items WHERE profile_id=? ORDER BY updated_at DESC LIMIT 1",
        (profile_id,),
    ).fetchone()
    if existing is not None:
        conn.execute(
            """
            UPDATE vault_items
            SET title=?, platform=?, username=?, password_enc=?, totp_secret_enc=?, notes=?, updated_at=?
            WHERE id=?
            """,
            (title, platform_name, username, enc_password, enc_totp, notes, ts, existing["id"]),
        )
    else:
        conn.execute(
            """
            INSERT INTO vault_items
                (id, title, platform, site_url, username, password_enc, totp_secret_enc,
                 profile_id, notes, created_at, updated_at)
            VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"vt_{uuid.uuid4().hex[:12]}",
                title,
                platform_name,
                username,
                enc_password,
                enc_totp,
                profile_id,
                notes,
                ts,
                ts,
            ),
        )


def _upsert_profile_from_manifest(
    manifest: dict[str, Any],
    state_zip_bytes: bytes | None,
    *,
    mode: str = "auto",
    allow_cross_os: bool = False,
    expected_updated_at: str | None = None,
) -> dict[str, Any]:
    if not isinstance(manifest, dict) or not isinstance(manifest.get("profile"), dict):
        raise TeamSyncError("INVALID_MANIFEST", "环境配置清单格式无效", 422)

    origin_os = str(manifest.get("origin_os") or "").strip().lower()
    current_os = host_platform.family
    cross_os = bool(origin_os and origin_os != current_os)
    if cross_os and not allow_cross_os:
        raise TeamSyncError(
            "CROSS_OS_MISMATCH",
            f"该环境原始系统为 {origin_os}，当前设备为 {current_os}，跨系统打开可能导致字体与渲染指纹差异。确认继续吗？",
            409,
            {"origin_os": origin_os, "current_os": current_os, "profile_name": manifest["profile"].get("name", "")},
        )

    pfields = manifest["profile"]
    if error := chromium_presets.compatibility_error(
        str(pfields.get("chromium_platform") or ""),
        str(pfields.get("chromium_webgl") or ""),
        hardware_concurrency=int(pfields.get("chromium_hardware_concurrency") or 0),
        user_agent=str(pfields.get("chromium_user_agent") or ""),
    ):
        raise TeamSyncError("INCOMPATIBLE_PRESET", error, 422)
    orig_id = str(manifest.get("profile_id") or "").strip()
    ts = db.now()

    # Exit order is important. A failed SQLite commit must also restore files.
    with ExitStack() as files, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_sync_table(conn)
        existing = conn.execute("SELECT * FROM profiles WHERE id=?", (orig_id,)).fetchone() if orig_id else None
        if expected_updated_at is not None and (existing["updated_at"] if existing else "") != expected_updated_at:
            raise TeamSyncError("SYNC_CONFLICT", "下载期间本地窗口发生变化，已保留本地内容，请重新同步", 409)
        if existing is not None and mode != "new":
            if existing["status"] == "running":
                raise TeamSyncError("PROFILE_RUNNING", f"本地窗口「{existing['name']}」正在运行，请先关闭后再同步", 409)
            target_id = existing["id"]
            is_update = True
        else:
            target_id = orig_id if (orig_id and existing is None and mode != "new") else f"pf_{uuid.uuid4().hex[:12]}"
            is_update = False

        group_id: str | None = None
        gname = str(manifest.get("group_name") or "").strip()
        if gname:
            g_row = conn.execute("SELECT id FROM groups WHERE lower(name)=lower(?)", (gname,)).fetchone()
            if g_row:
                group_id = g_row["id"]
            else:
                group_id = f"gp_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO groups(id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (group_id, gname, ts, ts),
                )

        proxy_id: str | None = None
        px = manifest.get("proxy")
        if isinstance(px, dict) and px.get("host") and px.get("port"):
            proto = str(px.get("protocol") or "http").lower()
            host = str(px["host"]).strip()
            port = int(px["port"])
            puser = str(px.get("username") or "").strip()
            ppass = str(px.get("password") or "")
            px_row = conn.execute(
                "SELECT id FROM proxies WHERE lower(protocol)=? AND lower(host)=? AND port=? AND COALESCE(username,'')=?",
                (proto, host.lower(), port, puser),
            ).fetchone()
            if px_row:
                proxy_id = px_row["id"]
                if ppass:
                    conn.execute(
                        "UPDATE proxies SET password=?, updated_at=? WHERE id=?",
                        (encrypt(ppass), ts, proxy_id),
                    )
            else:
                proxy_id = f"px_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO proxies(id, name, protocol, host, port, username, password, country, timezone, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        proxy_id,
                        str(px.get("name") or f"{host}:{port}"),
                        proto,
                        host,
                        port,
                        puser or None,
                        encrypt(ppass) if ppass else None,
                        str(px.get("country") or "") or None,
                        str(px.get("timezone") or "") or None,
                        ts,
                        ts,
                    ),
                )

        enc_acc_pwd = encrypt(str(pfields.get("account_password") or "")) or "" if pfields.get("account_password") else ""
        enc_totp = encrypt(str(pfields.get("totp_secret") or "")) or "" if pfields.get("totp_secret") else ""
        desired_name = str(pfields.get("name") or "同步窗口").strip()[:120] or "同步窗口"

        try:
            user_data_dir = (config.stored_profile_directory(target_id, existing["user_data_dir"])
                             if is_update else config.profile_directory(target_id))
        except ValueError as exc:
            raise TeamSyncError("INVALID_PROFILE_DIRECTORY", "窗口存储路径无效", 422) from exc
        user_data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        if is_update:
            final_name = existing["name"] if existing["name"] == desired_name else db.available_profile_name(conn, desired_name)
            conn.execute(
                """
                UPDATE profiles SET
                    name=?, group_id=?, proxy_id=?, tags=?, remark=?,
                    chromium_version=?, chromium_user_agent=?, preview_platform=?, preview_platform_version=?,
                    preview_architecture=?, local_fonts=?, media_capture=?, geolocation=?,
                    geolocation_latitude=?, geolocation_longitude=?, geolocation_accuracy=?,
                    webrtc_policy=?, hardware_reporting=?, canvas_readback=?, webgl_debug_info=?,
                    chromium_js_heap_mb=?, chromium_mute_audio=?, chromium_renderer_limit=?,
                    chromium_hardware_concurrency=?, chromium_device_memory=?,
                    browser_language=?, browser_timezone=?, locale_auto=?, browser_window_size=?,
                    chromium_screen=?, chromium_platform=?, chromium_webgl=?,
                    chromium_canvas_noise=?, chromium_audio_noise=?,
                    startup_page=?, startup_urls=?, block_images=?,
                    social_platform=?, account_username=?, account_password=?, totp_secret=?,
                    sms_phone=?, badge_text=?, badge_color=?, store_guard_enabled=?, updated_at=?
                WHERE id=?
                """,
                (
                    final_name, group_id, proxy_id,
                    pfields.get("tags", "[]"), pfields.get("remark", ""),
                    pfields.get("chromium_version", ""), pfields.get("chromium_user_agent", ""),
                    pfields.get("preview_platform", ""), pfields.get("preview_platform_version", ""),
                    pfields.get("preview_architecture", ""),
                    pfields.get("local_fonts", "standard"), pfields.get("media_capture", "standard"),
                    pfields.get("geolocation", "standard"),
                    pfields.get("geolocation_latitude"), pfields.get("geolocation_longitude"),
                    float(pfields.get("geolocation_accuracy") or 0),
                    pfields.get("webrtc_policy", "standard"), pfields.get("hardware_reporting", "standard"),
                    pfields.get("canvas_readback", "standard"), pfields.get("webgl_debug_info", "standard"),
                    int(pfields.get("chromium_js_heap_mb") or 0), int(pfields.get("chromium_mute_audio") or 0),
                    int(pfields.get("chromium_renderer_limit") or 0),
                    int(pfields.get("chromium_hardware_concurrency") or 0), int(pfields.get("chromium_device_memory") or 0),
                    pfields.get("browser_language", ""), pfields.get("browser_timezone", ""),
                    int(pfields.get("locale_auto", 1)), pfields.get("browser_window_size", ""),
                    pfields.get("chromium_screen", ""), pfields.get("chromium_platform", ""),
                    pfields.get("chromium_webgl", ""),
                    int(pfields.get("chromium_canvas_noise") or 0), int(pfields.get("chromium_audio_noise") or 0),
                    pfields.get("startup_page", "default"), pfields.get("startup_urls", "[]"),
                    int(pfields.get("block_images") or 0),
                    pfields.get("social_platform", ""), pfields.get("account_username", ""),
                    enc_acc_pwd, enc_totp, pfields.get("sms_phone", ""),
                    pfields.get("badge_text", ""), pfields.get("badge_color", ""),
                    int(pfields.get("store_guard_enabled") or 0), ts, target_id,
                ),
            )
        else:
            limit = int(db.get_setting("profile_limit", 200) or 0)
            if limit > 0 and conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] >= limit:
                raise TeamSyncError("PROFILE_LIMIT", f"本地环境数量已达上限（{limit}），可在设置中调高", 409)
            final_name = db.available_profile_name(conn, desired_name)
            conn.execute(
                """
                INSERT INTO profiles(
                    id, name, group_id, proxy_id, tags, remark, os, fingerprint, user_data_dir,
                    headless, status, created_at, updated_at, engine,
                    chromium_version, chromium_user_agent, preview_platform, preview_platform_version,
                    preview_architecture, local_fonts, media_capture, geolocation,
                    geolocation_latitude, geolocation_longitude, geolocation_accuracy,
                    webrtc_policy, hardware_reporting, canvas_readback, webgl_debug_info,
                    chromium_js_heap_mb, chromium_mute_audio, chromium_renderer_limit,
                    chromium_hardware_concurrency, chromium_device_memory,
                    browser_language, browser_timezone, locale_auto, browser_window_size,
                    chromium_screen, chromium_platform, chromium_webgl,
                    chromium_canvas_noise, chromium_audio_noise,
                    startup_page, startup_urls, block_images,
                    social_platform, account_username, account_password, totp_secret,
                    sms_phone, badge_text, badge_color, store_guard_enabled
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, 'native', '{}', ?, 0, 'ready', ?, ?, 'chromium',
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    target_id, final_name, group_id, proxy_id,
                    pfields.get("tags", "[]"), pfields.get("remark", ""), str(user_data_dir), ts, ts,
                    pfields.get("chromium_version", ""), pfields.get("chromium_user_agent", ""),
                    pfields.get("preview_platform", ""), pfields.get("preview_platform_version", ""),
                    pfields.get("preview_architecture", ""),
                    pfields.get("local_fonts", "standard"), pfields.get("media_capture", "standard"),
                    pfields.get("geolocation", "standard"),
                    pfields.get("geolocation_latitude"), pfields.get("geolocation_longitude"),
                    float(pfields.get("geolocation_accuracy") or 0),
                    pfields.get("webrtc_policy", "standard"), pfields.get("hardware_reporting", "standard"),
                    pfields.get("canvas_readback", "standard"), pfields.get("webgl_debug_info", "standard"),
                    int(pfields.get("chromium_js_heap_mb") or 0), int(pfields.get("chromium_mute_audio") or 0),
                    int(pfields.get("chromium_renderer_limit") or 0),
                    int(pfields.get("chromium_hardware_concurrency") or 0), int(pfields.get("chromium_device_memory") or 0),
                    pfields.get("browser_language", ""), pfields.get("browser_timezone", ""),
                    int(pfields.get("locale_auto", 1)), pfields.get("browser_window_size", ""),
                    pfields.get("chromium_screen", ""), pfields.get("chromium_platform", ""),
                    pfields.get("chromium_webgl", ""),
                    int(pfields.get("chromium_canvas_noise") or 0), int(pfields.get("chromium_audio_noise") or 0),
                    pfields.get("startup_page", "default"), pfields.get("startup_urls", "[]"),
                    int(pfields.get("block_images") or 0),
                    pfields.get("social_platform", ""), pfields.get("account_username", ""),
                    enc_acc_pwd, enc_totp, pfields.get("sms_phone", ""),
                    pfields.get("badge_text", ""), pfields.get("badge_color", ""),
                    int(pfields.get("store_guard_enabled") or 0),
                ),
            )

        modules_str = str(manifest.get("modules") or "").strip()
        if modules_str:
            try:
                clean_mods = db.format_profile_modules(modules_str)
                conn.execute(
                    "INSERT INTO profile_modules(profile_id, module) VALUES (?, ?) "
                    "ON CONFLICT(profile_id) DO UPDATE SET module=excluded.module",
                    (target_id, clean_mods),
                )
            except ValueError:
                pass

        _upsert_single_profile_vault(
            conn,
            target_id,
            final_name,
            str(pfields.get("social_platform") or ""),
            str(pfields.get("account_username") or ""),
            enc_acc_pwd,
            enc_totp,
            str(pfields.get("remark") or ""),
            ts,
        )

        cookies_applied = 0
        if state_zip_bytes is not None:
            cookies_applied = files.enter_context(_install_profile_state(user_data_dir, state_zip_bytes))
        # A settings-only import cannot confirm an existing window's data.
        if state_zip_bytes is not None or not is_update:
            _save_baseline(
                conn, target_id, user_data_dir, int(manifest.get("revision") or 1), origin_os or current_os,
                ts, str(manifest.get("updated_by") or ""), _current_local_hash(target_id, conn=conn),
            )

    return {
        "profile_id": target_id,
        "name": final_name,
        "updated": is_update,
        "revision": int(manifest.get("revision") or 1),
        "origin_os": origin_os or current_os,
        "cross_os": cross_os,
        "cookies_applied": cookies_applied,
        "proxy_bound": bool(proxy_id),
    }


def export_profile_bundle(profile_id: str, passphrase: str, *, include_state: bool = True) -> tuple[bytes, str]:
    """Export a single profile + bound proxy + credentials + portable cookies into an E2EE .mskin file."""
    with _profile_guard(profile_id):
        cfg = get_decrypted_config()
        manifest, user_data_dir = _build_profile_manifest(profile_id, revision=1, updated_by=cfg["member_name"], validate_source=include_state)
        outer = io.BytesIO()
        with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
            if include_state:
                state_zip, _ = _pack_profile_state_zip(user_data_dir)
                zf.writestr("state.zip", state_zip)
        sealed = encrypt_envelope(outer.getvalue(), passphrase)
        safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in manifest["profile"]["name"])[:60] or profile_id
        db.log("sync.bundle_export", profile_id, {"include_state": include_state})
        return sealed, f"{safe_name}.mskin"


def import_profile_bundle(
    raw_bytes: bytes,
    passphrase: str,
    *,
    mode: str = "new",
    allow_cross_os: bool = False,
) -> dict[str, Any]:
    if len(raw_bytes) > MAX_BUNDLE_BYTES:
        raise TeamSyncError("BUNDLE_TOO_LARGE", "迁移包体积超过 100 MB 上限", 413)
    inner_bytes = decrypt_envelope(raw_bytes, passphrase)
    try:
        zf = zipfile.ZipFile(io.BytesIO(inner_bytes))
    except zipfile.BadZipFile as exc:
        raise TeamSyncError("INVALID_BUNDLE", "迁移包内部压缩结构损坏", 422) from exc

    with zf:
        if "manifest.json" not in zf.namelist():
            raise TeamSyncError("INVALID_BUNDLE", "迁移包缺少 manifest.json", 422)
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        state_zip = zf.read("state.zip") if "state.zip" in zf.namelist() else None

    result = _upsert_profile_from_manifest(manifest, state_zip, mode=mode, allow_cross_os=allow_cross_os)
    db.log("sync.bundle_import", result["profile_id"], {"cookies_applied": result["cookies_applied"], "cross_os": result["cross_os"]})
    return result


# ---------------------------------------------------------------------------
# Cloud Team Sync & Token-Guarded Lease Locks
# ---------------------------------------------------------------------------


def _require_enabled_config() -> dict[str, Any]:
    cfg = get_decrypted_config()
    if not cfg["enabled"]:
        raise TeamSyncError("SYNC_DISABLED", "团队协作同步尚未开启，请先在「设置 → 团队协作」中配置并启用", 400)
    if not cfg["passphrase"]:
        raise TeamSyncError("MISSING_PASSPHRASE", "团队加密口令未配置", 422)
    return cfg


@contextmanager
def _open_storage(cfg: dict[str, Any]):
    try:
        with sync_storage.build_storage(cfg) as storage:
            yield storage
    except sync_storage.SyncStorageError as exc:
        raise TeamSyncError("STORAGE_ERROR", str(exc), 502) from exc


def _parse_iso_ts(val: str | None) -> float:
    if not val:
        return 0.0
    try:
        parsed = dt.datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return 0.0


def _lock_key(profile_id: str) -> str:
    return f"locks/{profile_id}.lock"


def _manifest_key(profile_id: str) -> str:
    return f"profiles/{profile_id}/manifest.enc"


def _state_key(profile_id: str) -> str:
    return f"profiles/{profile_id}/state.enc"


def _lease_timestamp(snapshot: sync_storage.Snapshot) -> str:
    return snapshot.server_date.isoformat() if snapshot.server_date else db.now()


def _lock_identity(snapshot: sync_storage.Snapshot, info: dict[str, Any] | None) -> str:
    # Legacy clients had no token. Bind an explicit force-unlock to the
    # exact bytes the operator saw, even when a broken lock cannot be parsed.
    return (info or {}).get("lock_token") or "sha256:" + hashlib.sha256(snapshot.data or b"").hexdigest()


def _inspect_lock_blob(snapshot: sync_storage.Snapshot, my_device: str, default_ttl: int) -> dict[str, Any] | None:
    raw = snapshot.data
    if not raw:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    hb_ts = _parse_iso_ts(obj.get("heartbeat_at") or obj.get("acquired_at"))
    try:
        ttl = max(30, min(600, int(obj.get("lease_ttl") or default_ttl)))
    except (ValueError, TypeError, OverflowError):
        return None
    if hb_ts <= 0:
        return None
    now = snapshot.server_date.timestamp() if snapshot.server_date else time.time()
    age_sec = max(0, int(now - hb_ts))
    active = age_sec < ttl
    held_by_me = str(obj.get("device_id") or "") == my_device
    return {
        "profile_id": str(obj.get("profile_id") or ""),
        "holder": str(obj.get("holder") or "未知成员"),
        "device_id": str(obj.get("device_id") or ""),
        "lock_token": str(obj.get("lock_token") or ""),
        "host_os": str(obj.get("host_os") or ""),
        "acquired_at": str(obj.get("acquired_at") or ""),
        "heartbeat_at": str(obj.get("heartbeat_at") or ""),
        "lease_ttl": ttl,
        "age_sec": age_sec,
        "active": active,
        "held_by_me": held_by_me,
    }


def list_locks(storage: sync_storage.SyncStorageBackend | None = None, cfg: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    if cfg is None:
        cfg = _require_enabled_config()
    if storage is None:
        with _open_storage(cfg) as owned:
            return list_locks(owned, cfg)
    my_device = get_device_id()
    keys = [k for k in storage.list_keys("locks") if k.endswith(".lock")]

    def fetch(key: str) -> dict[str, Any] | None:
        snapshot = storage.read_versioned(key)
        if snapshot.lease_is_absent_or_released():
            return None
        pid = key.removeprefix("locks/").removesuffix(".lock")
        info = _inspect_lock_blob(snapshot, my_device, cfg["lease_ttl_sec"])
        if not info or info["profile_id"] != pid:
            info = {"active": True, "profile_id": pid, "holder": "占用记录异常，请核实后释放", "held_by_me": False}
        info["lock_token"] = _lock_identity(snapshot, info)
        return info

    if len(keys) <= 1:
        infos = [fetch(k) for k in keys]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(keys))) as pool:
            infos = list(pool.map(fetch, keys))
    return {info["profile_id"]: info for info in infos if info and info["profile_id"] and info["active"]}


def _current_token(profile_id: str) -> str | None:
    with _heartbeat_lock:
        return _active_lock_tokens.get(profile_id)


def _lease_lost() -> TeamSyncError:
    return TeamSyncError("TEAM_LEASE_LOST", "窗口占用锁已失效或已被接管，已暂停自动推送。请核对团队同步状态。", 409)


def session_lease_hash(session_id: str, token: str | None) -> str:
    return hashlib.sha256(f"{session_id}:{token}".encode()).hexdigest() if token else ""


def resume_session_lease(profile_id: str, session_id: str, lease_hash: str) -> None:
    """Only renew the original, still-live remote lease. Never claim a new one."""
    with _profile_guard(profile_id):
        cfg = _require_enabled_config()
        if not lease_hash or not cfg["auto_lock_pull"] or _current_token(profile_id):
            raise _lease_lost()
        with _open_storage(cfg) as storage:
            record = storage.read_versioned(_lock_key(profile_id))
            info = _inspect_lock_blob(record, get_device_id(), cfg["lease_ttl_sec"])
            token = info["lock_token"] if info else ""
            if not token or session_lease_hash(session_id, token) != lease_hash:
                raise _lease_lost()
            # Recheck owner, profile and expiry under the same storage CAS
            # protocol used by a running session, including server time.
            _renew_lease(storage, cfg, profile_id, token)
            _start_heartbeat(profile_id, token, cfg["lease_ttl_sec"])


def _owned_lease(storage, cfg, profile_id: str, token: str) -> sync_storage.Snapshot:
    current = storage.read_versioned(_lock_key(profile_id))
    info = _inspect_lock_blob(current, get_device_id(), cfg["lease_ttl_sec"])
    if not (info and info["profile_id"] == profile_id and info["active"]
            and info["held_by_me"] and token and info["lock_token"] == token):
        raise _lease_lost()
    return current


def _commit_unique(storage, key: str, previous: sync_storage.Snapshot, data: bytes, **kwargs) -> bool:
    """Resolve an ambiguous retry with the exact new token or encrypted manifest."""
    try:
        if storage.compare_and_swap(key, previous, data, **kwargs):
            return True
    except sync_storage.SyncStorageError:
        if storage.get_bytes(key) == data:
            return True
        raise
    return storage.get_bytes(key) == data


def _renew_lease(storage, cfg, profile_id: str, token: str) -> None:
    previous = _owned_lease(storage, cfg, profile_id, token)
    doc = json.loads(previous.data)
    doc.update(heartbeat_at=_lease_timestamp(previous), lease_ttl=cfg["lease_ttl_sec"])
    payload = json.dumps(doc, ensure_ascii=False).encode()
    if not _commit_unique(storage, _lock_key(profile_id), previous, payload, content_type="application/json"):
        raise _lease_lost()


def _heartbeat_interval(ttl: int) -> float:
    return min(HEARTBEAT_INTERVAL, ttl / 3)


def _start_heartbeat(profile_id: str, lock_token: str, ttl: int) -> None:
    stop_ev = threading.Event()
    with _heartbeat_lock:
        old = _heartbeat_stops.pop(profile_id, None)
        if old:
            old.set()
        _heartbeat_stops[profile_id] = stop_ev
        _active_lock_tokens[profile_id] = lock_token

    def _loop() -> None:
        interval = _heartbeat_interval(ttl)
        deadline = time.monotonic() + ttl
        while not stop_ev.wait(interval):
            try:
                cfg = get_decrypted_config()
                if not cfg["enabled"] or not cfg["passphrase"]:
                    _stop_heartbeat(profile_id, lock_token)
                    return
                with _open_storage(cfg) as storage:
                    _renew_lease(storage, cfg, profile_id, lock_token)
                interval = _heartbeat_interval(cfg["lease_ttl_sec"])
                deadline = time.monotonic() + cfg["lease_ttl_sec"]
            except Exception as exc:  # Storage and local database outages may be transient.
                if stop_ev.is_set():
                    return
                lost = isinstance(exc, TeamSyncError) and exc.code == "TEAM_LEASE_LOST"
                if lost or time.monotonic() >= deadline:
                    if _stop_heartbeat(profile_id, lock_token) == lock_token:
                        _record_sync_error(profile_id, _lease_lost().message, needs_review=True)
                    return
                interval = min(5, interval)

    threading.Thread(target=_loop, name=f"moltskin-sync-hb-{profile_id[:8]}", daemon=True).start()


def _stop_heartbeat(profile_id: str, expected_token: str | None = None) -> str | None:
    with _heartbeat_lock:
        cur_tok = _active_lock_tokens.get(profile_id)
        if expected_token and cur_tok != expected_token:
            return None
        ev = _heartbeat_stops.pop(profile_id, None)
        if ev:
            ev.set()
        return _active_lock_tokens.pop(profile_id, None)


def _claim_lease(storage, cfg, profile_id: str, *, force: bool = False) -> dict[str, Any]:
    my_device = get_device_id()
    key = _lock_key(profile_id)
    # Probe outside the read -> CAS interval. The server may need several
    # round trips to demonstrate that it enforces both preconditions.
    storage.check_conditions()
    previous = storage.read_versioned(key)
    info = _inspect_lock_blob(previous, my_device, cfg["lease_ttl_sec"])
    if not previous.lease_is_absent_or_released() and (not info or info["profile_id"] != profile_id) and not force:
        raise TeamSyncError("INVALID_TEAM_LOCK", "团队占用锁损坏，请确认无人使用后手动释放", 409)
    if info and info["active"] and not force:
        raise TeamSyncError(
            "TEAM_PROFILE_LOCKED",
            f"该窗口正由「{info['holder']}」使用中（{info['age_sec']} 秒前活跃），请等待对方关闭后再打开。",
            409, {"lock": info},
        )
    now_iso = _lease_timestamp(previous)
    doc = {
        "profile_id": profile_id,
        "holder": cfg["member_name"],
        "device_id": my_device,
        "lock_token": uuid.uuid4().hex,
        "host_os": host_platform.family,
        "acquired_at": now_iso,
        "heartbeat_at": now_iso,
        "lease_ttl": cfg["lease_ttl_sec"],
    }
    payload = json.dumps(doc, ensure_ascii=False).encode()
    if not _commit_unique(storage, key, previous, payload, content_type="application/json"):
        raise TeamSyncError("TEAM_PROFILE_LOCKED", "其他成员已抢先占用此窗口，请刷新团队同步状态", 409)
    _start_heartbeat(profile_id, doc["lock_token"], cfg["lease_ttl_sec"])
    return doc


def acquire_lock(profile_id: str, *, force: bool = False) -> dict[str, Any]:
    with _profile_guard(profile_id):
        cfg = _require_enabled_config()
        with _open_storage(cfg) as storage:
            return _claim_lease(storage, cfg, profile_id, force=force)


def _release_lease(storage, cfg, profile_id: str, expected_token: str | None, *, force: bool = False) -> dict[str, Any]:
    key = _lock_key(profile_id)
    my_device = get_device_id()
    # A final in-flight heartbeat might win the first CAS. Re-read once, but
    # never redirect a release (including a forced one) to a successor.
    for attempt in range(2):
        previous = storage.read_versioned(key)
        if previous.lease_is_absent_or_released():
            return {"released": True, "profile_id": profile_id}
        info = _inspect_lock_blob(previous, my_device, cfg["lease_ttl_sec"])
        if info and info["profile_id"] != profile_id:
            info = None
        if expected_token and _lock_identity(previous, info) != expected_token:
            return {"released": False, "reason": "token_mismatch"}
        if not force:
            if not info or not info["held_by_me"]:
                return {"released": False, "reason": "held_by_other", "holder": (info or {}).get("holder", "")}
            if info["lock_token"] and not expected_token:
                return {"released": False, "reason": "token_mismatch"}
        if storage.compare_and_swap(key, previous, None):
            return {"released": True, "profile_id": profile_id}
        if attempt or not info or not info["lock_token"]:
            break
        expected_token = info["lock_token"]
    return {"released": False, "reason": "lock_changed"}


def release_lock(profile_id: str, *, force: bool = False, expected_token: str | None = None) -> dict[str, Any]:
    with _profile_guard(profile_id):
        current = _current_token(profile_id)
        # A confirmed force release targets the displayed remote token. The
        # local heartbeat can still remember a lease that was already revoked.
        if not force and expected_token and current and current != expected_token:
            return {"released": False, "reason": "superseded_by_new_session"}
        if not force and not expected_token:
            expected_token = current
        cfg = _require_enabled_config()
        with _open_storage(cfg) as storage:
            result = _release_lease(storage, cfg, profile_id, expected_token, force=force)
        if result["released"]:
            _stop_heartbeat(profile_id, current)
            db.log("sync.unlock", profile_id, {"force": force})
        return result


def release_all_my_locks() -> int:
    """Release idle leases on shutdown after the last close uploads finish."""
    # A stop schedules its final upload after the browser's last SQLite flush.
    # Releasing its lease in that delay would let the next device read stale data.
    with _heartbeat_lock:
        pending = list(_pending_closes.values())
    deadline = time.monotonic() + CLOSE_WAIT_SECONDS
    for job in pending:
        job.join(timeout=max(0, deadline - time.monotonic()))
    with _heartbeat_lock:
        # A slow upload owns its lease until its own finally block or expiry.
        # Do not wait indefinitely or unlock it while quitting.
        held = [(pid, tok) for pid, tok in _active_lock_tokens.items() if pid not in _pending_closes]
    if not held:
        return 0
    with db.session() as conn:
        running = {row["id"] for row in conn.execute("SELECT id FROM profiles WHERE status='running'")}
    released = 0
    for pid, tok in held:
        if pid in running:
            # A failed browser stop must not grant the same window elsewhere.
            continue
        try:
            res = release_lock(pid, force=False, expected_token=tok)
            if res.get("released"):
                released += 1
        except Exception:  # An unavailable storage backend will expire the lease.
            pass
        finally:
            _stop_heartbeat(pid, tok)
    return released


def _read_remote_manifest(
    storage: sync_storage.SyncStorageBackend,
    passphrase: str,
    profile_id: str,
) -> dict[str, Any] | None:
    return _decode_manifest(storage.get_bytes(_manifest_key(profile_id)), passphrase, profile_id)


def _decode_manifest(raw: bytes | None, passphrase: str, profile_id: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    plain = decrypt_envelope(raw, passphrase)
    try:
        obj = json.loads(plain)
        if (not isinstance(obj, dict) or not isinstance(obj.get("profile"), dict)
                or obj.get("profile_id") != profile_id or int(obj.get("revision", 0)) < 1):
            raise ValueError
        if obj.get("state_sha256"):
            _snapshot_key(profile_id, str(obj["state_sha256"]))
    except (ValueError, TypeError, OverflowError) as exc:
        raise TeamSyncError("INVALID_MANIFEST", "同步清单的环境或版本与请求不符", 422) from exc
    return obj


def _snapshot_key(profile_id: str, digest: str) -> str:
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise TeamSyncError("INVALID_MANIFEST", "同步清单的状态摘要无效", 422)
    return f"profiles/{profile_id}/state-{digest}.enc"


def _read_state(storage, cfg, manifest: dict[str, Any]) -> bytes:
    pid = manifest["profile_id"]
    digest = str(manifest.get("state_sha256") or "")
    # Old clients published only state.enc. New manifests bind an immutable
    # encrypted object, so a reader can never mix two concurrent revisions.
    key = _snapshot_key(pid, digest) if digest else _state_key(pid)
    encrypted = storage.get_bytes(key)
    if encrypted is None or (digest and hashlib.sha256(encrypted).hexdigest() != digest):
        raise TeamSyncError("SYNC_STATE_CHANGED", "该版本的同步状态缺失或不匹配，请刷新后重新同步", 409)
    return decrypt_envelope(encrypted, cfg["passphrase"])


@contextmanager
def _writer_lease(storage, cfg, pid: str, token: str | None):
    # Manual and bulk uploads compete with launches for the same lease.
    # A closing session is never allowed to reacquire a lost lease.
    if token:
        _owned_lease(storage, cfg, pid, token)
        yield token
        return
    temporary = _claim_lease(storage, cfg, pid)["lock_token"]
    try:
        yield temporary
    finally:
        _stop_heartbeat(pid, temporary)
        try:
            _release_lease(storage, cfg, pid, temporary)
        except sync_storage.SyncStorageError as exc:
            _record_sync_error(pid, f"同步完成后释放临时锁失败：{exc}")


def _push_profile_with_storage(
    storage: sync_storage.SyncStorageBackend,
    cfg: dict[str, Any],
    profile_id: str,
    *,
    force: bool = False,
    expected_token: str | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    with _writer_lease(storage, cfg, profile_id, expected_token) as token:
        return _publish_profile(storage, cfg, profile_id, force, token, expected_revision)


def _publish_profile(storage, cfg, profile_id: str, force: bool, token: str, expected_revision: int | None) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_sync_table(conn)
        srow = conn.execute("SELECT remote_rev FROM profile_sync_state WHERE profile_id=?", (profile_id,)).fetchone()
        local_known_rev = int(srow["remote_rev"]) if srow else 0

    key = _manifest_key(profile_id)
    previous = storage.read_versioned(key)
    remote_manifest = _decode_manifest(previous.data, cfg["passphrase"], profile_id)
    remote_rev = int(remote_manifest.get("revision") or 0) if remote_manifest else 0
    if expected_revision is not None and expected_revision != remote_rev:
        raise TeamSyncError("SYNC_CONFLICT", f"确认期间云端版本已变为 v{remote_rev}，请重新核对后再覆盖", 409,
                            {"remote_rev": remote_rev, "local_rev": local_known_rev})
    if remote_rev and remote_rev < local_known_rev and not force:
        raise TeamSyncError("SYNC_CONFLICT", f"云端版本 v{remote_rev} 低于本地记录 v{local_known_rev}，请核对后再同步", 409)
    if remote_rev > local_known_rev and not force:
        msg = (
            f"云端版本（v{remote_rev}，由 {remote_manifest.get('updated_by', '成员')} 更新）"
            f"比本地记录（v{local_known_rev}）更新，请先拉取或选择强制覆盖"
        )
        _record_sync_error(profile_id, msg)
        raise TeamSyncError("SYNC_CONFLICT", msg, 409, {"remote_rev": remote_rev, "local_rev": local_known_rev})

    new_rev = max(remote_rev, local_known_rev) + 1
    manifest, user_data_dir = _build_profile_manifest(profile_id, revision=new_rev, updated_by=cfg["member_name"])
    state_zip, state_hash = _pack_profile_state_zip(user_data_dir)
    content_hash = _compute_content_hash(manifest, state_hash)

    old_digest = str((remote_manifest or {}).get("state_sha256") or "")
    if not force and old_digest and remote_manifest.get("cookies_complete") is True and remote_manifest.get("state_hash") == state_hash:
        # Config-only edits do not need another upload of the browser state.
        digest = old_digest
        enc_state = None
    else:
        enc_state = encrypt_envelope(state_zip, cfg["passphrase"])
        digest = hashlib.sha256(enc_state).hexdigest()
        storage.put_bytes(_snapshot_key(profile_id, digest), enc_state)
    manifest.update(state_sha256=digest, state_hash=state_hash, cookies_complete=True)
    enc_manifest = encrypt_envelope(json.dumps(manifest, ensure_ascii=False).encode(), cfg["passphrase"])
    try:
        _owned_lease(storage, cfg, profile_id, token)
        if not _commit_unique(storage, key, previous, enc_manifest):
            raise TeamSyncError("SYNC_CONFLICT", "同步期间云端版本发生变化，请先刷新后再处理", 409)
    except TeamSyncError:
        # A definite conflict may leave an unreferenced staged upload. Do
        # not delete anything on an ambiguous transport failure.
        if enc_state is not None:
            try:
                latest = _read_remote_manifest(storage, cfg["passphrase"], profile_id)
                if not latest or latest.get("state_sha256") != digest:
                    storage.delete(_snapshot_key(profile_id, digest))
            except (TeamSyncError, sync_storage.SyncStorageError):
                pass
        raise

    # The manifest swap is the only commit point. A failed compatibility copy
    # or garbage collection must not roll back a successful publication.
    if enc_state is not None:
        try:
            storage.put_bytes(_state_key(profile_id), enc_state)
            if old_digest and old_digest != digest:
                storage.delete(_snapshot_key(profile_id, old_digest))
        except sync_storage.SyncStorageError as exc:
            db.log("sync.snapshot_cleanup_error", profile_id, {"message": str(exc)[:250]})
    uploaded = len(enc_state) if enc_state else 0

    with db.session() as conn:
        _ensure_sync_table(conn)
        _save_baseline(conn, profile_id, user_data_dir, new_rev, manifest["origin_os"],
                       manifest["updated_at"], cfg["member_name"], content_hash)

    db.log("sync.push", profile_id, {"revision": new_rev, "state_bytes": uploaded})
    return {
        "profile_id": profile_id,
        "name": manifest["profile"]["name"],
        "revision": new_rev,
        "state_bytes": uploaded,
        "updated_at": manifest["updated_at"],
    }


def remote_revision(profile_id: str) -> dict[str, Any]:
    """Read only the metadata needed to confirm a destructive conflict resolution."""
    cfg = _require_enabled_config()
    with _open_storage(cfg) as storage:
        manifest = _read_remote_manifest(storage, cfg["passphrase"], profile_id) or {}
    return {"revision": int(manifest.get("revision", 0)), "updated_by": manifest.get("updated_by", "")}


def push_profile(profile_id: str, *, force: bool = False, expected_revision: int | None = None) -> dict[str, Any]:
    with _profile_guard(profile_id):
        cfg = _require_enabled_config()
        local = _local_sync_info(profile_id)
        if local and local["status"] == "running":
            raise TeamSyncError("PROFILE_RUNNING", "本机窗口正在运行，请关闭后再推送", 409)
        with _open_storage(cfg) as storage:
            return _push_profile_with_storage(storage, cfg, profile_id, force=force, expected_revision=expected_revision)


def _local_sync_info(profile_id: str) -> dict[str, Any] | None:
    with db.session() as conn:
        _ensure_sync_table(conn)
        row = conn.execute(
            """SELECT p.name, p.status, p.updated_at, COALESCE(s.remote_rev, 0) AS remote_rev,
                      COALESCE(s.synced_hash, '') AS synced_hash, COALESCE(s.needs_review, 0) AS needs_review
               FROM profiles p LEFT JOIN profile_sync_state s ON s.profile_id = p.id WHERE p.id=?""",
            (profile_id,),
        ).fetchone()
        return dict(row) if row else None


def _cross_os_allowed(cfg: dict[str, Any], allow_cross_os: bool) -> bool:
    """Single decision point for cross-OS profile pulls: allow when explicitly confirmed or warning is disabled."""
    return bool(allow_cross_os) or (not bool(cfg.get("warn_cross_os", True)))


def pull_profile(profile_id: str, *, allow_cross_os: bool = False) -> dict[str, Any]:
    with _profile_guard(profile_id):
        cfg = _require_enabled_config()
        local = _local_sync_info(profile_id)
        if _current_token(profile_id) or (local and local["status"] == "running"):
            raise TeamSyncError("PROFILE_RUNNING", "本机窗口正在运行或同步，请稍后再拉取", 409)
        with _open_storage(cfg) as storage:
            manifest = _read_remote_manifest(storage, cfg["passphrase"], profile_id)
            if manifest is None:
                raise TeamSyncError("REMOTE_NOT_FOUND", "云端同步存储中未找到该窗口", 404)
            state_zip = _read_state(storage, cfg, manifest)
        result = _upsert_profile_from_manifest(
            manifest,
            state_zip,
            mode="auto",
            allow_cross_os=_cross_os_allowed(cfg, allow_cross_os),
            expected_updated_at=local["updated_at"] if local else "",
        )
        db.log("sync.pull", profile_id, {"revision": result["revision"], "cookies_applied": result["cookies_applied"]})
        return result


def get_sync_status() -> dict[str, Any]:
    pub = get_public_config()
    with db.session() as conn:
        _ensure_sync_table(conn)
        local_states = {
            r["profile_id"]: {
                "remote_rev": int(r["remote_rev"] or 0),
                "origin_os": str(r["origin_os"] or ""),
                "last_synced_at": r["last_synced_at"],
                "last_synced_by": str(r["last_synced_by"] or ""),
                "last_error": str(r["last_error"] or ""),
                "needs_review": bool(r["needs_review"]),
            }
            for r in conn.execute("SELECT * FROM profile_sync_state").fetchall()
        }

    locks: dict[str, dict[str, Any]] = {}
    remote_error = ""
    if pub["enabled"]:
        try:
            cfg = _require_enabled_config()
            with _open_storage(cfg) as storage:
                locks = list_locks(storage, cfg)
        except TeamSyncError as exc:
            remote_error = exc.message

    conflicts = [
        {"profile_id": pid, "message": info["last_error"]}
        for pid, info in local_states.items()
        if info["last_error"]
    ]
    return {
        "enabled": pub["enabled"],
        "provider": pub["provider"],
        "member_name": pub["member_name"],
        "device_id": pub["device_id"],
        "current_os": pub["current_os"],
        "locks": locks,
        "profiles": local_states,
        "conflicts": conflicts,
        "synced_count": sum(1 for info in local_states.values() if info["remote_rev"] > 0),
        "remote_error": remote_error,
    }


def sync_all(
    *,
    allow_cross_os: bool = False,
    approved_cross_os: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """True 3-way team sync with pooled connections & concurrent manifest reads:
    - Pulls new or newer remote profiles (when local has not diverged)
    - Pushes new local profiles AND locally modified profiles whose remote_rev hasn't advanced
    - Detects and records true conflicts (both local and remote changed) without silent overwrite
    """
    cfg = _require_enabled_config()
    with _open_storage(cfg) as storage:
        locks = list_locks(storage, cfg)
        try:
            keys = storage.list_keys("profiles")
        except sync_storage.SyncStorageError as exc:
            raise TeamSyncError("STORAGE_ERROR", str(exc), 502) from exc

        remote_ids = sorted(
            {
                k.split("/")[1]
                for k in keys
                if k.startswith("profiles/") and k.endswith("/manifest.enc") and len(k.split("/")) == 3
            }
        )

        with db.session() as conn:
            local_ids = {row["id"] for row in conn.execute("SELECT id FROM profiles")}

        # Fetch remote manifests concurrently for fast sync on large workspaces
        remote_manifests: dict[str, dict[str, Any]] = {}
        manifest_errors: dict[str, str] = {}

        def _fetch_manifest(pid: str) -> tuple[str, dict[str, Any] | None, str]:
            try:
                return pid, _read_remote_manifest(storage, cfg["passphrase"], pid), ""
            except (TeamSyncError, sync_storage.SyncStorageError) as exc:
                return pid, None, str(exc)

        if remote_ids:
            workers = min(4, len(remote_ids))
            if workers <= 1:
                fetched = [_fetch_manifest(pid) for pid in remote_ids]
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    fetched = list(pool.map(_fetch_manifest, remote_ids))
            for pid, mf, err in fetched:
                if err:
                    manifest_errors[pid] = err
                elif mf:
                    remote_manifests[pid] = mf

        approved_set = {
            (str(item["profile_id"]), int(item["remote_rev"]))
            for item in (approved_cross_os or [])
            if item.get("profile_id")
        }
        pulled: list[dict[str, Any]] = []
        pushed: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        cross_os_pending: list[dict[str, Any]] = []
        skipped_locked: list[dict[str, Any]] = []
        unchanged = 0
        errors: list[dict[str, Any]] = [
            {"profile_id": pid, "action": "pull", "message": msg}
            for pid, msg in manifest_errors.items()
        ]

        # The listing is only a work queue. Another local operation may have
        # finished while we were fetching manifests. Recheck inside each guard.
        for pid in remote_ids + sorted(local_ids.difference(remote_ids)):
            if pid in manifest_errors:
                continue
            lk = locks.get(pid)
            if lk and lk["active"]:
                skipped_locked.append({"profile_id": pid, "holder": lk["holder"]})
                continue
            with _profile_guard(pid):
                manifest = remote_manifests.get(pid)
                local = _local_sync_info(pid)
                if _current_token(pid) or (local and local["status"] == "running"):
                    skipped_locked.append({"profile_id": pid, "holder": "本机运行中"})
                    continue
                if pid in local_ids and not local:
                    # The user just deleted the profile during this sync.
                    continue
                l_rev = int(local["remote_rev"]) if local else 0
                r_rev = int(manifest["revision"]) if manifest else 0
                if local and local["needs_review"]:
                    errors.append({"profile_id": pid, "action": "sync", "message": "上次退出未能确认，请检查窗口并从面板关闭，或手动拉取云端版本。"})
                    continue
                try:
                    if l_rev > r_rev:
                        # A concurrent pull or publish can make the prefetch stale.
                        manifest = _read_remote_manifest(storage, cfg["passphrase"], pid)
                        r_rev = int(manifest["revision"]) if manifest else 0
                    if not manifest:
                        if local:
                            pushed.append(_push_profile_with_storage(storage, cfg, pid, expected_revision=0))
                        continue
                    if local and r_rev < l_rev:
                        raise TeamSyncError("SYNC_CONFLICT", f"云端版本 v{r_rev} 低于本地记录 v{l_rev}，请核对后再同步", 409)
                    if local:
                        saved_hash = local["synced_hash"]
                        local_dirty = bool(saved_hash and _current_local_hash(pid) != saved_hash)
                        if r_rev == l_rev:
                            if local_dirty:
                                pushed.append(_push_profile_with_storage(storage, cfg, pid, expected_revision=r_rev))
                            else:
                                unchanged += 1
                            continue
                        if local_dirty or not l_rev:
                            msg = f"同步冲突：本地有未同步的内容，云端为 v{r_rev}（由 {manifest.get('updated_by', '成员')} 提交）"
                            raise TeamSyncError("SYNC_CONFLICT", msg, 409)
                    state_zip = _read_state(storage, cfg, manifest)
                    item_allow_cross_os = _cross_os_allowed(cfg, allow_cross_os) or (pid, r_rev) in approved_set
                    pulled.append(_upsert_profile_from_manifest(
                        manifest, state_zip, mode="auto", allow_cross_os=item_allow_cross_os,
                        expected_updated_at=local["updated_at"] if local else "",
                    ))
                except TeamSyncError as exc:
                    if exc.code == "TEAM_PROFILE_LOCKED":
                        holder = exc.detail.get("lock", {}).get("holder", "其他成员")
                        skipped_locked.append({"profile_id": pid, "holder": holder})
                    elif exc.code == "CROSS_OS_MISMATCH":
                        cross_os_pending.append({
                            "profile_id": pid,
                            "name": exc.detail.get("profile_name") or (local["name"] if local else pid),
                            "origin_os": exc.detail.get("origin_os", ""),
                            "current_os": exc.detail.get("current_os", host_platform.family),
                            "remote_rev": r_rev,
                            "local_rev": l_rev,
                            "message": exc.message,
                        })
                    elif exc.code == "SYNC_CONFLICT":
                        _record_sync_error(pid, exc.message)
                        conflicts.append({
                            "profile_id": pid, "name": local["name"] if local else pid,
                            "remote_rev": exc.detail.get("remote_rev", r_rev), "local_rev": l_rev, "message": exc.message,
                        })
                    else:
                        errors.append({"profile_id": pid, "action": "sync" if manifest else "push", "message": exc.message})
                except Exception as exc:  # One unavailable profile should not abort the batch.
                    errors.append({"profile_id": pid, "action": "sync" if manifest else "push", "message": str(exc)})

    db.log(
        "sync.all",
        None,
        {
            "pulled": len(pulled),
            "pushed": len(pushed),
            "unchanged": unchanged,
            "conflicts": len(conflicts),
            "cross_os_pending": len(cross_os_pending),
            "skipped": len(skipped_locked),
            "errors": len(errors),
        },
    )
    return {
        "pulled": len(pulled),
        "pushed": len(pushed),
        "unchanged": unchanged,
        "conflicts": conflicts,
        "cross_os_pending": cross_os_pending,
        "skipped_locked": len(skipped_locked),
        "errors": errors,
        "pulled_items": pulled,
        "pushed_items": pushed,
        "locked_items": skipped_locked,
    }


# ---------------------------------------------------------------------------
# Launcher lifecycle hooks (serialized, token-safe, zero-cost when disabled)
# ---------------------------------------------------------------------------


def on_before_launch(profile_id: str) -> str | None:
    """Acquire one lease and reconcile remote changes before allowing this launch."""
    cfg = get_decrypted_config()
    if not cfg["enabled"]:
        return None
    # A quick reopen must not discard the previous session's delayed final save.
    with _heartbeat_lock:
        pending = _pending_closes.get(profile_id)
    if pending:
        pending.join(timeout=CLOSE_WAIT_SECONDS)
        if pending.is_alive():
            raise TeamSyncError("TEAM_SYNC_BUSY", "上次关窗仍在同步，请稍后再试", 409)
    if not cfg["auto_lock_pull"]:
        return None
    if not cfg["passphrase"]:
        raise TeamSyncError("MISSING_PASSPHRASE", "无法读取团队加密口令，请检查同步设置", 422)
    with _profile_guard(profile_id), _open_storage(cfg) as storage:
        token = _claim_lease(storage, cfg, profile_id)["lock_token"]
        try:
            manifest = _read_remote_manifest(storage, cfg["passphrase"], profile_id)
            if manifest:
                row = _local_sync_info(profile_id)
                if int(manifest["revision"]) > (int(row["remote_rev"]) if row else 0):
                    if row and (row["needs_review"] or not row["remote_rev"] or (row["synced_hash"] and _current_local_hash(profile_id) != row["synced_hash"])):
                        msg = "本机与云端均有修改，已保留本机内容。请在团队同步中处理冲突后再打开。"
                        _record_sync_error(profile_id, msg)
                        raise TeamSyncError("SYNC_CONFLICT", msg, 409)
                    state_zip = _read_state(storage, cfg, manifest)
                    _owned_lease(storage, cfg, profile_id, token)
                    _upsert_profile_from_manifest(
                        manifest, state_zip, mode="auto", allow_cross_os=_cross_os_allowed(cfg, False),
                        expected_updated_at=row["updated_at"] if row else "",
                    )
            _owned_lease(storage, cfg, profile_id, token)
            return token
        except BaseException:
            # Never launch the unverified local copy after a failed remote read.
            _stop_heartbeat(profile_id, token)
            try:
                _release_lease(storage, cfg, profile_id, token)
            except sync_storage.SyncStorageError:
                pass
            raise


def validate_launch_lease(profile_id: str, lock_token: str) -> None:
    """Recheck a lease after potentially slow preparation, before spawning."""
    if _current_token(profile_id) != lock_token:
        raise _lease_lost()
    cfg = _require_enabled_config()
    with _open_storage(cfg) as storage:
        _owned_lease(storage, cfg, profile_id, lock_token)


def _finish_lease(profile_id: str, lock_token: str | None) -> None:
    if not lock_token:
        return
    try:
        release_lock(profile_id, force=False, expected_token=lock_token)
    except TeamSyncError as exc:
        _record_sync_error(profile_id, exc.message)
    finally:
        _stop_heartbeat(profile_id, expected_token=lock_token)


def on_launch_aborted(profile_id: str, lock_token: str | None = None) -> None:
    """Release lock immediately if launch failed before Chromium started."""
    _finish_lease(profile_id, lock_token)


def on_after_close(
    profile_id: str, session_id: str = "", *, lease_hash: str | None = None, blocked_reason: str = "",
    confirmed: bool = False,
) -> None:
    """Finish only the session that actually closed, never a later lease."""
    expected_token = _current_token(profile_id)
    cfg = get_decrypted_config()
    if ((session_id and lease_hash is None)
            or (lease_hash is not None and session_lease_hash(session_id, expected_token) != lease_hash)):
        if cfg["enabled"]:
            _record_sync_error(profile_id, _lease_lost().message, needs_review=True)
        return
    # Backup and bundle export use the same local state even with team
    # storage disabled. Only a verified close of the current window clears it.
    if blocked_reason:
        _record_sync_error(profile_id, blocked_reason, needs_review=True)
    elif confirmed and session_id:
        with db.session() as conn:
            if conn.execute("PRAGMA table_info(profile_sync_state)").fetchone():
                _ensure_sync_table(conn)
                conn.execute(
                    "UPDATE profile_sync_state SET needs_review=0, last_error='' "
                    "WHERE profile_id=? AND needs_review=1 AND EXISTS "
                    "(SELECT 1 FROM profiles WHERE id=? AND last_session_id=? AND status='ready')",
                    (profile_id, profile_id, session_id),
                )
    if not cfg["enabled"] or not cfg["passphrase"]:
        if expected_token:
            _stop_heartbeat(profile_id, expected_token)
        return
    if cfg["auto_lock_pull"] and not expected_token:
        # The heartbeat already reported a lost lease. Do not silently retry
        # this close as a fresh standalone push after the other client leaves.
        return
    def _finish() -> None:
        try:
            if not blocked_reason:
                time.sleep(0.35)  # Allow the browser's final SQLite WAL flush.
            with _profile_guard(profile_id):
                if _current_token(profile_id) != expected_token:
                    return
                with db.session() as conn:
                    row = conn.execute("SELECT status, last_session_id FROM profiles WHERE id=?", (profile_id,)).fetchone()
                if row and (row["status"] == "running" or (session_id and row["last_session_id"] != session_id)):
                    return
                try:
                    if blocked_reason:
                        return
                    if row and cfg["auto_push_on_close"]:
                        with _open_storage(cfg) as storage:
                            _push_profile_with_storage(storage, cfg, profile_id, expected_token=expected_token)
                finally:
                    if expected_token:
                        _finish_lease(profile_id, expected_token)
        except Exception as exc:
            unresolved = isinstance(exc, TeamSyncError) and exc.code in {
                "SYNC_STATE_INCOMPLETE", "SYNC_REVIEW_REQUIRED", "TEAM_LEASE_LOST",
            }
            _record_sync_error(profile_id, f"关窗自动推送失败：{exc}", needs_review=unresolved)
        finally:
            with _heartbeat_lock:
                if _pending_closes.get(profile_id) is threading.current_thread():
                    _pending_closes.pop(profile_id, None)

    job = threading.Thread(target=_finish, name=f"moltskin-sync-close-{profile_id[:8]}", daemon=True)
    with _heartbeat_lock:
        if profile_id not in _pending_closes:
            _pending_closes[profile_id] = job
            job.start()
