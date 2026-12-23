"""Encrypt proxy passwords, vault secrets, and 2FA seeds at rest.

Supports OS-backed master key protection while preserving 100% backward
compatibility with existing ``data/proxy.key`` installations:

- macOS: stores newly generated master keys in macOS Keychain via ``security``
  and writes only a non-secret ``proxy.key.ref`` pointer inside ``DATA_DIR``.
- Windows: protects newly generated master keys with Win32 DPAPI
  (``CryptProtectData`` / ``CryptUnprotectData``, current-user scope) inside
  ``proxy.key.dpapi`` so copying ``DATA_DIR`` to another host cannot decrypt it.
- Linux / headless / CI / ``MOLTSKIN_KEY_BACKEND=file``: falls back cleanly to
  ``data/proxy.key`` with POSIX mode ``0600``.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import RLock

from cryptography.fernet import Fernet, InvalidToken

from . import config

PREFIX = "enc:v1:"
KEY_NAME = "proxy.key"
KEYCHAIN_REF_NAME = "proxy.key.ref"
DPAPI_NAME = "proxy.key.dpapi"
LIBSECRET_REF_NAME = "proxy.key.libsecret"
KEYCHAIN_SERVICE = "org.moltskin.master-key"
DPAPI_PREFIX = "dpapi:v1:"
_PORTABLE_COOKIE_FILENAMES = (
    "moltskin-portable-cookies.enc",
    "moltskin-pending-session-cookies.enc",
)
_KEY_CACHE_LOCK = RLock()
_KEY_CACHE: dict[tuple[str, str], bytes] = {}
_OS_KEYRING_TIMEOUT = 5


def clear_master_key_cache() -> None:
    """Drop cached in-process OS keyring keys (called on key rotation/reset, health checks, or tests)."""
    with _KEY_CACHE_LOCK:
        _KEY_CACHE.clear()


class MasterKeyUnavailableError(RuntimeError):
    """Raised fail-closed when an existing master key cannot be read or encrypted data exists without a key."""

    def __init__(self, message: str, *, reason: str = "master_key_unavailable", backend: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.backend = backend


def key_path() -> Path:
    return config.DATA_DIR / KEY_NAME


def keychain_ref_path() -> Path:
    return config.DATA_DIR / KEYCHAIN_REF_NAME


def dpapi_key_path() -> Path:
    return config.DATA_DIR / DPAPI_NAME


def libsecret_ref_path() -> Path:
    return config.DATA_DIR / LIBSECRET_REF_NAME


def pending_key_path() -> Path:
    return config.DATA_DIR / f"{KEY_NAME}.pending"


def pending_keychain_ref_path() -> Path:
    return config.DATA_DIR / f"{KEYCHAIN_REF_NAME}.pending"


def pending_dpapi_key_path() -> Path:
    return config.DATA_DIR / f"{DPAPI_NAME}.pending"


def pending_libsecret_ref_path() -> Path:
    return config.DATA_DIR / f"{LIBSECRET_REF_NAME}.pending"


def _write_atomic_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` atomically with mode 0600 + fsync so crashes never truncate key files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Multiple callers in one process must never share a staging inode.
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _backend_preference() -> str:
    return os.environ.get("MOLTSKIN_KEY_BACKEND", "auto").strip().lower()


def _keychain_account_for(data_dir: Path) -> str:
    digest = hashlib.sha256(str(data_dir.resolve()).encode("utf-8")).hexdigest()[:16]
    return f"moltskin-{digest}"


def _is_temp_dir(path: Path) -> bool:
    s = str(path.resolve()).lower()
    return any(tok in s for tok in ("/tmp/", "/var/folders/", "\\temp\\", "pytest"))


def _macos_keychain_read(account: str) -> bytes | None:
    if sys.platform != "darwin":
        return None
    cache_key = ("macos-keychain", account)
    with _KEY_CACHE_LOCK:
        cached = _KEY_CACHE.get(cache_key)
        if cached is not None:
            return cached
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=_OS_KEYRING_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip().encode("ascii")
    if raw:
        with _KEY_CACHE_LOCK:
            _KEY_CACHE[cache_key] = raw
    return raw or None


def _macos_keychain_write(account: str, key: bytes) -> bool:
    if sys.platform != "darwin":
        return False
    secret_str = key.decode("ascii")
    if any(ch in account for ch in ('"', "\\", "\r", "\n")) or any(
        ch in secret_str for ch in ('"', "\\", "\r", "\n")
    ):
        return False
    # Pass the secret through `security -i` stdin so it never appears in process argv (`ps`).
    cmd_line = (
        f'add-generic-password -U -s "{KEYCHAIN_SERVICE}" '
        f'-a "{account}" -w "{secret_str}"\n'
    )
    try:
        proc = subprocess.run(
            ["security", "-i"],
            input=cmd_line,
            capture_output=True,
            text=True,
            timeout=_OS_KEYRING_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    if proc.returncode == 0:
        with _KEY_CACHE_LOCK:
            _KEY_CACHE[("macos-keychain", account)] = key
        return True
    return False


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _win_dpapi_protect(plaintext: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(plaintext)
        in_blob = _DataBlob(len(plaintext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if not crypt32.CryptProtectData(
            ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)
        ):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except (AttributeError, OSError):
        return None


def _win_dpapi_unprotect(ciphertext: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    cache_key = ("windows-dpapi", hashlib.sha256(ciphertext).hexdigest())
    with _KEY_CACHE_LOCK:
        cached = _KEY_CACHE.get(cache_key)
        if cached is not None:
            return cached
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(ciphertext)
        in_blob = _DataBlob(len(ciphertext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        if not crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)
        ):
            return None
        try:
            plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
            if plain:
                with _KEY_CACHE_LOCK:
                    _KEY_CACHE[cache_key] = plain
            return plain
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except (AttributeError, OSError):
        return None


def _linux_libsecret_read(account: str) -> bytes | None:
    if not sys.platform.startswith("linux") or not shutil.which("secret-tool"):
        return None
    cache_key = ("linux-libsecret", account)
    with _KEY_CACHE_LOCK:
        cached = _KEY_CACHE.get(cache_key)
        if cached is not None:
            return cached
    try:
        proc = subprocess.run(
            ["secret-tool", "lookup", "service", KEYCHAIN_SERVICE, "account", account],
            capture_output=True,
            text=True,
            timeout=_OS_KEYRING_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip().encode("ascii")
    if raw:
        with _KEY_CACHE_LOCK:
            _KEY_CACHE[cache_key] = raw
    return raw or None


def _linux_libsecret_write(account: str, key: bytes) -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("secret-tool"):
        return False
    try:
        proc = subprocess.run(
            ["secret-tool", "store", "--label", "Moltskin Master Key", "service", KEYCHAIN_SERVICE, "account", account],
            input=key.decode("ascii"),
            capture_output=True,
            text=True,
            timeout=_OS_KEYRING_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    if proc.returncode == 0:
        with _KEY_CACHE_LOCK:
            _KEY_CACHE[("linux-libsecret", account)] = key
        return True
    return False


def key_storage_mode() -> str:
    """Report which key protection backend is currently backing ``DATA_DIR``."""
    if keychain_ref_path().is_file():
        return "macos-keychain"
    if dpapi_key_path().is_file():
        return "windows-dpapi"
    if libsecret_ref_path().is_file():
        return "linux-libsecret"
    return "file-0600"


def _persist_master_key(key: bytes, *, prefer_existing_backend: bool = False) -> str:
    """Persist ``key`` to the active OS keyring or 0600 file backend and return backend name."""
    clear_master_key_cache()
    pref = _backend_preference()
    plain_path = key_path()
    ref_path = keychain_ref_path()
    dpapi_path = dpapi_key_path()
    ls_path = libsecret_ref_path()

    allow_os = pref in {"os", "keychain", "dpapi", "libsecret"} or (
        pref == "auto" and not _is_temp_dir(config.DATA_DIR)
    )
    if prefer_existing_backend:
        if ref_path.is_file() and sys.platform == "darwin":
            account = ref_path.read_text(encoding="ascii").strip().removeprefix("keychain:") or _keychain_account_for(config.DATA_DIR)
            if _macos_keychain_write(account, key):
                return "macos-keychain"
        if dpapi_path.is_file() and sys.platform == "win32":
            protected = _win_dpapi_protect(key)
            if protected is not None:
                _write_atomic_bytes(
                    dpapi_path,
                    (DPAPI_PREFIX + base64.b64encode(protected).decode("ascii") + "\n").encode("ascii"),
                )
                return "windows-dpapi"
        if ls_path.is_file() and sys.platform.startswith("linux"):
            account = ls_path.read_text(encoding="ascii").strip().removeprefix("libsecret:") or _keychain_account_for(config.DATA_DIR)
            if _linux_libsecret_write(account, key):
                return "linux-libsecret"

    if allow_os and sys.platform == "darwin":
        account = _keychain_account_for(config.DATA_DIR)
        if _macos_keychain_write(account, key):
            _write_atomic_bytes(ref_path, f"keychain:{account}\n".encode("ascii"))
            return "macos-keychain"

    if allow_os and sys.platform == "win32":
        protected = _win_dpapi_protect(key)
        if protected is not None:
            _write_atomic_bytes(
                dpapi_path,
                (DPAPI_PREFIX + base64.b64encode(protected).decode("ascii") + "\n").encode("ascii"),
            )
            return "windows-dpapi"

    if allow_os and sys.platform.startswith("linux"):
        account = _keychain_account_for(config.DATA_DIR)
        if _linux_libsecret_write(account, key):
            _write_atomic_bytes(ls_path, f"libsecret:{account}\n".encode("ascii"))
            return "linux-libsecret"

    _write_atomic_bytes(plain_path, key)
    return "file-0600"


def _persist_pending_key(key: bytes) -> str:
    """Stage ``key`` in a separate pending slot matching the active backend without touching the active key."""
    ref_path = keychain_ref_path()
    dpapi_path = dpapi_key_path()
    ls_path = libsecret_ref_path()

    if ref_path.is_file() and sys.platform == "darwin":
        base_account = ref_path.read_text(encoding="ascii").strip().removeprefix("keychain:") or _keychain_account_for(config.DATA_DIR)
        pending_account = f"{base_account}:pending"
        if _macos_keychain_write(pending_account, key):
            _write_atomic_bytes(pending_keychain_ref_path(), f"keychain:{pending_account}\n".encode("ascii"))
            return "macos-keychain"
    if dpapi_path.is_file() and sys.platform == "win32":
        protected = _win_dpapi_protect(key)
        if protected is not None:
            _write_atomic_bytes(
                pending_dpapi_key_path(),
                (DPAPI_PREFIX + base64.b64encode(protected).decode("ascii") + "\n").encode("ascii"),
            )
            return "windows-dpapi"
    if ls_path.is_file() and sys.platform.startswith("linux"):
        base_account = ls_path.read_text(encoding="ascii").strip().removeprefix("libsecret:") or _keychain_account_for(config.DATA_DIR)
        pending_account = f"{base_account}:pending"
        if _linux_libsecret_write(pending_account, key):
            _write_atomic_bytes(pending_libsecret_ref_path(), f"libsecret:{pending_account}\n".encode("ascii"))
            return "linux-libsecret"

    _write_atomic_bytes(pending_key_path(), key)
    return "file-0600"


def _read_pending_key() -> bytes | None:
    p_ref = pending_keychain_ref_path()
    if p_ref.is_file() and sys.platform == "darwin":
        account = p_ref.read_text(encoding="ascii").strip().removeprefix("keychain:")
        if account:
            loaded = _macos_keychain_read(account)
            if loaded:
                return loaded
    p_dpapi = pending_dpapi_key_path()
    if p_dpapi.is_file() and sys.platform == "win32":
        raw_text = p_dpapi.read_text(encoding="ascii").strip()
        if raw_text.startswith(DPAPI_PREFIX):
            blob = base64.b64decode(raw_text[len(DPAPI_PREFIX):])
            loaded = _win_dpapi_unprotect(blob)
            if loaded:
                return loaded.strip()
    p_ls = pending_libsecret_ref_path()
    if p_ls.is_file() and sys.platform.startswith("linux"):
        account = p_ls.read_text(encoding="ascii").strip().removeprefix("libsecret:")
        if account:
            loaded = _linux_libsecret_read(account)
            if loaded:
                return loaded
    p_plain = pending_key_path()
    if p_plain.is_file():
        raw = p_plain.read_bytes().strip()
        if raw:
            return raw
    return None


def _clear_pending_key() -> None:
    p_ref = pending_keychain_ref_path()
    if p_ref.is_file() and sys.platform == "darwin":
        try:
            account = p_ref.read_text(encoding="ascii").strip().removeprefix("keychain:")
            if account:
                subprocess.run(
                    ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account],
                    capture_output=True,
                    text=True,
                    check=False,
                )
        except OSError:
            pass
    for path in (
        pending_key_path(),
        pending_keychain_ref_path(),
        pending_dpapi_key_path(),
        pending_libsecret_ref_path(),
    ):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _first_encrypted_sample_in_db(conn) -> str | None:
    """Return any single ``enc:v1:...`` token stored in SQLite for crash-recovery key detection."""
    import json

    def _find_in_json(obj) -> str | None:
        if isinstance(obj, str) and is_encrypted(obj):
            return obj
        if isinstance(obj, list):
            for item in obj:
                hit = _find_in_json(item)
                if hit:
                    return hit
        elif isinstance(obj, dict):
            for v in obj.values():
                hit = _find_in_json(v)
                if hit:
                    return hit
        return None

    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    queries = [
        ("proxies", "SELECT password FROM proxies WHERE password LIKE 'enc:v1:%' LIMIT 1"),
        ("profiles", "SELECT account_password FROM profiles WHERE account_password LIKE 'enc:v1:%' LIMIT 1"),
        ("profiles", "SELECT totp_secret FROM profiles WHERE totp_secret LIKE 'enc:v1:%' LIMIT 1"),
        ("vault_items", "SELECT password_enc FROM vault_items WHERE password_enc LIKE 'enc:v1:%' LIMIT 1"),
        ("vault_items", "SELECT totp_secret_enc FROM vault_items WHERE totp_secret_enc LIKE 'enc:v1:%' LIMIT 1"),
    ]
    for table, sql in queries:
        if table not in tables:
            continue
        try:
            row = conn.execute(sql).fetchone()
        except Exception:  # noqa: BLE001
            continue
        if row and row[0] and is_encrypted(row[0]):
            return str(row[0])
    for table, col in (("profiles", "platform_credentials"), ("settings", "value"), ("trashed_profiles", "profile_json")):
        if table not in tables:
            continue
        try:
            rows = conn.execute(f"SELECT {col} FROM {table} WHERE {col} LIKE '%enc:v1:%' LIMIT 5").fetchall()
        except Exception:  # noqa: BLE001
            continue
        for row in rows:
            raw = row[0]
            if is_encrypted(raw):
                return str(raw)
            try:
                hit = _find_in_json(json.loads(raw))
                if hit:
                    return hit
            except Exception:  # noqa: BLE001
                continue
    return None


def recover_interrupted_rotation() -> bool:
    """Complete or clean up an interrupted two-phase key rotation safely.

    Returns True if a committed pending key was promoted to the active master key.
    """
    pending = _read_pending_key()
    if not pending:
        return False
    active = _master_key()
    if pending == active:
        _clear_pending_key()
        return False
    if config.DB_PATH.is_file():
        from . import db

        with db.session() as conn:
            sample = _first_encrypted_sample_in_db(conn)
        if sample is not None:
            try:
                Fernet(active).decrypt(sample[len(PREFIX):].encode("ascii"))
                # Active key still decrypts the DB -> previous rotation crashed before DB commit.
                _clear_pending_key()
                return False
            except (InvalidToken, ValueError, TypeError):
                pass
            try:
                Fernet(pending).decrypt(sample[len(PREFIX):].encode("ascii"))
                # Pending key decrypts the DB -> Phase 2 committed, crash occurred before Phase 3.
                _persist_master_key(pending, prefer_existing_backend=True)
                _clear_pending_key()
                return True
            except (InvalidToken, ValueError, TypeError):
                pass
    _clear_pending_key()
    return False


def _existing_encrypted_data_source() -> str | None:
    """Detect any persisted ``enc:v1:`` ciphertext under ``DATA_DIR`` without mutating state.

    Returns a short human-readable source label (e.g. ``sqlite`` or ``portable-cookies``)
    when encrypted secrets already exist, or ``None`` for a genuinely fresh installation.
    """
    db_candidates: list[Path] = []
    data_db = config.DATA_DIR / "moltskin.db"
    if data_db.is_file():
        db_candidates.append(data_db)
    try:
        cfg_db = config.DB_PATH
        if (
            cfg_db.is_file()
            and cfg_db.resolve().parent == config.DATA_DIR.resolve()
            and all(cfg_db.resolve() != p.resolve() for p in db_candidates)
        ):
            db_candidates.append(cfg_db)
    except OSError:
        pass

    for db_file in db_candidates:
        conn = None
        try:
            conn = sqlite3.connect(f"file:{db_file.resolve()}?mode=ro", uri=True, timeout=2.0)
            if _first_encrypted_sample_in_db(conn) is not None:
                return "sqlite"
        except sqlite3.Error:
            # Never assume an unreadable existing DB is empty — fail closed only if we confirm ciphertexts
            # or let normal DB error paths handle corrupted SQLite files.
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    profiles_dir = config.DATA_DIR / "profiles"
    if profiles_dir.is_dir():
        try:
            for entry in profiles_dir.iterdir():
                if not entry.is_dir():
                    continue
                for fname in _PORTABLE_COOKIE_FILENAMES:
                    snap = entry / fname
                    if not snap.is_file() or snap.is_symlink():
                        continue
                    try:
                        with snap.open("r", encoding="utf-8", errors="ignore") as fh:
                            head = fh.read(len(PREFIX) + 4).strip()
                        if is_encrypted(head):
                            return "portable-cookies"
                    except OSError:
                        continue
        except OSError:
            pass
    return None


def _master_key() -> bytes:
    config.ensure_dirs()
    pref = _backend_preference()
    plain_path = key_path()
    ref_path = keychain_ref_path()
    dpapi_path = dpapi_key_path()
    ls_path = libsecret_ref_path()
    os_failure: MasterKeyUnavailableError | None = None

    # 1. Existing OS-backed Keychain reference (macOS)
    if ref_path.is_file() and pref != "file":
        ref_text = ref_path.read_text(encoding="ascii").strip()
        account = ref_text.removeprefix("keychain:") or _keychain_account_for(config.DATA_DIR)
        loaded = _macos_keychain_read(account)
        if loaded:
            return loaded
        os_failure = MasterKeyUnavailableError(
            f"无法从 macOS 钥匙串读取 Moltskin 主密钥（账户：{account}）。"
            "为防止静默生成新密钥导致密码保险箱、TOTP、代理密码与便携 Cookie 快照永久无法解密，已阻止覆盖。"
            "请检查系统钥匙串是否已解锁、是否允许 Moltskin 访问，或从原机/加密备份恢复主密钥。",
            reason="keychain_missing",
            backend="macos-keychain",
        )

    # 2. Existing OS-backed DPAPI blob (Windows)
    if dpapi_path.is_file() and pref != "file":
        raw_text = dpapi_path.read_text(encoding="ascii").strip()
        if raw_text.startswith(DPAPI_PREFIX):
            try:
                blob = base64.b64decode(raw_text[len(DPAPI_PREFIX):])
            except (ValueError, TypeError):
                blob = b""
            loaded = _win_dpapi_unprotect(blob) if blob else None
            if loaded:
                return loaded.strip()
        os_failure = MasterKeyUnavailableError(
            "无法通过 Windows DPAPI 解密 Moltskin 主密钥（proxy.key.dpapi）。"
            "可能原因：数据目录迁移自其他电脑或系统账号，或密钥文件已损坏。"
            "为防止覆盖旧密钥导致已有加密数据永久失效，已阻止自动生成新密钥。",
            reason="dpapi_unreadable",
            backend="windows-dpapi",
        )

    # 3. Existing OS-backed libsecret reference (Linux desktop)
    if ls_path.is_file() and pref != "file":
        ref_text = ls_path.read_text(encoding="ascii").strip()
        account = ref_text.removeprefix("libsecret:") or _keychain_account_for(config.DATA_DIR)
        loaded = _linux_libsecret_read(account)
        if loaded:
            return loaded
        os_failure = MasterKeyUnavailableError(
            f"无法从系统密钥环（libsecret）读取 Moltskin 主密钥（账户：{account}）。"
            "为防止覆盖旧密钥导致已有密码保险箱、TOTP、代理密码与 Cookie 快照无法解密，已阻止自动生成新密钥。",
            reason="libsecret_missing",
            backend="linux-libsecret",
        )

    # 4. Existing legacy plaintext 0600 key file (backward-compatible)
    if plain_path.is_file():
        key = plain_path.read_bytes().strip()
        if not key:
            raise MasterKeyUnavailableError(
                "本地主密钥文件（proxy.key）为空，已阻止覆盖生成新密钥以保护已有加密数据。",
                reason="empty_key_file",
                backend="file-0600",
            )
        return key

    # Fail closed if an OS key reference existed but could not be read.
    if os_failure is not None:
        raise os_failure

    # Fail closed if encrypted secrets already exist in SQLite or portable cookie snapshots
    # (e.g. DATA_DIR copied across machines without its key file, or MOLTSKIN_KEY_BACKEND=file
    # set when only an OS key ref exists).
    existing_source = _existing_encrypted_data_source()
    if existing_source is not None:
        raise MasterKeyUnavailableError(
            "检测到数据目录中已存在加密数据（密码保险箱、代理密码、TOTP 或便携 Cookie 快照），但当前缺少对应主密钥。"
            "为防止新密钥覆盖导致历史密文永久无法解密，已拒绝自动生成新密钥。"
            "请恢复原有主密钥或使用加密备份迁移；若确认放弃全部历史密文，请显式执行主密钥重置。",
            reason="existing_ciphertexts_without_key",
            backend=key_storage_mode(),
        )

    # 5. Provision a new master key (only on genuinely fresh installation without existing ciphertexts)
    key = Fernet.generate_key()
    _persist_master_key(key)
    return key


def master_key_health() -> dict[str, object]:
    """Inspect master key availability non-destructively without generating or mutating keys."""
    clear_master_key_cache()
    pref = _backend_preference()
    plain_path = key_path()
    ref_path = keychain_ref_path()
    dpapi_path = dpapi_key_path()
    ls_path = libsecret_ref_path()
    has_any_ref = any(p.is_file() for p in (plain_path, ref_path, dpapi_path, ls_path))
    existing_source = _existing_encrypted_data_source()

    if not has_any_ref and existing_source is None:
        return {
            "ok": True,
            "initialized": False,
            "backend": "uninitialized",
            "has_encrypted_data": False,
            "reason": "",
            "message": "尚未初始化主密钥（首次写入敏感配置时将自动创建）",
        }
    try:
        key = _master_key()
        Fernet(key)
    except MasterKeyUnavailableError as exc:
        return {
            "ok": False,
            "initialized": has_any_ref,
            "backend": exc.backend or key_storage_mode(),
            "has_encrypted_data": existing_source is not None,
            "reason": exc.reason,
            "message": str(exc),
        }
    except (ValueError, TypeError) as exc:
        return {
            "ok": False,
            "initialized": has_any_ref,
            "backend": key_storage_mode(),
            "has_encrypted_data": existing_source is not None,
            "reason": "invalid_key_format",
            "message": f"主密钥格式损坏：{exc}",
        }
    return {
        "ok": True,
        "initialized": True,
        "backend": "file-0600" if (pref == "file" and plain_path.is_file()) else key_storage_mode(),
        "has_encrypted_data": existing_source is not None,
        "reason": "",
        "message": "主密钥状态正常",
    }


def reset_master_key(*, confirm_data_loss: bool = False) -> dict[str, object]:
    """Explicitly discard an unrecoverable master key reference and provision a new master key.

    Requires ``confirm_data_loss=True`` so callers can never trigger destructive key replacement accidentally.
    """
    if not confirm_data_loss:
        raise ValueError("重置主密钥会导致现有无法解密的密文永久失效，必须显式传入 confirm_data_loss=True 确认")
    config.ensure_dirs()
    clear_master_key_cache()
    _clear_pending_key()
    for path in (key_path(), keychain_ref_path(), dpapi_key_path(), libsecret_ref_path()):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    new_key = Fernet.generate_key()
    backend = _persist_master_key(new_key)
    return {
        "reset": True,
        "backend": backend,
        "warning": "已生成全新主密钥；此前使用旧密钥加密的保险箱密码、TOTP、代理密码与便携 Cookie 快照需重新录入。",
    }


def rotate_master_key() -> dict[str, object]:
    """Generate a fresh Fernet master key and re-encrypt all database secrets with two-phase crash safety.

    Order of operations guarantees zero unrecoverable crash window:
    1. Recover any previously interrupted rotation.
    2. Snapshot SQLite to a 0600 pre-rotate backup.
    3. Stage ``new_key`` in the separate pending slot while keeping ``old_key`` active.
    4. Re-encrypt all SQLite secrets from ``old_key`` -> ``new_key`` inside a single atomic transaction.
    5. Promote ``new_key`` into the active master key slot.
    6. Clear the pending staging slot.
    """
    from . import backup, db

    recover_interrupted_rotation()
    old_key = _master_key()
    new_key = Fernet.generate_key()

    if config.DB_PATH.is_file():
        pre_bak = config.DB_PATH.with_name(config.DB_PATH.name + ".pre-rotate.bak")
        backup._copy_database(config.DB_PATH.resolve(), pre_bak)
        try:
            os.chmod(pre_bak, 0o600)
        except OSError:
            pass

    # Phase 1: stage new_key without overwriting active old_key
    _persist_pending_key(new_key)

    # Phase 2: re-encrypt SQLite atomically using explicit new_key
    try:
        if config.DB_PATH.is_file():
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                backup._migrate_all_secrets(conn, old_key, target_key=new_key)
    except Exception:
        _clear_pending_key()
        raise

    # Phase 3: promote new_key to active key storage (pending still holds new_key if interrupted here)
    backend = _persist_master_key(new_key, prefer_existing_backend=True)

    # Phase 4: remove pending staging slot
    _clear_pending_key()
    clear_master_key_cache()
    return {"rotated": True, "backend": backend}


def _fernet() -> Fernet:
    try:
        return Fernet(_master_key())
    except (ValueError, TypeError) as exc:
        raise ValueError("代理密钥无效") from exc


def is_encrypted(value: str | None) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value: str | None, key: bytes | None = None) -> str | None:
    if not value:
        return value
    if is_encrypted(value):
        return value
    cipher = Fernet(key) if key is not None else _fernet()
    token = cipher.encrypt(value.encode("utf-8")).decode("ascii")
    return PREFIX + token


def decrypt(value: str | None, key: bytes | None = None) -> str | None:
    if not value:
        return value
    if not is_encrypted(value):
        return value
    token_bytes = value[len(PREFIX):].encode("ascii")
    cipher = Fernet(key) if key is not None else _fernet()
    try:
        return cipher.decrypt(token_bytes).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        if key is None:
            pending = _read_pending_key()
            if pending:
                try:
                    plaintext = Fernet(pending).decrypt(token_bytes).decode("utf-8")
                except (InvalidToken, ValueError, TypeError):
                    pass
                else:
                    # Previous rotation committed SQLite (Phase 2) and crashed before Phase 3 completed.
                    _persist_master_key(pending, prefer_existing_backend=True)
                    _clear_pending_key()
                    return plaintext
        raise ValueError("代理密码无法解密，请重新填写") from exc


def ensure_key_file_mode() -> None:
    for path in (key_path(), keychain_ref_path()):
        if path.exists():
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
