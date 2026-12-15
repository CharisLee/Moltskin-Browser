"""Import browser state from a local Chromium / AdsPower / Chrome profile directory.

Read-only on the source directory: never writes to or mutates the source folder.
Strictly whitelists Chromium storage artifacts so AdsPower/Chrome ``Preferences``,
``Local State``, extensions, and caches cannot pollute Moltskin's fingerprint config.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any
import uuid

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import cookies as cookie_store, db, state_sync


class SourceProfileRunningError(ValueError):
    """Raised when the source browser directory holds an active lock and force=False."""


class LocalProfileImportError(OSError):
    """Raised when local profile import fails during staging or commit (with rollback status)."""

    def __init__(
        self,
        step: str,
        message: str,
        *,
        rolled_back: bool = True,
        rollback_path: str | None = None,
    ):
        self.step = step
        self.rolled_back = rolled_back
        self.rollback_path = rollback_path
        super().__init__(message)

VALID_IMPORT_PARTS = frozenset(
    {"storage", "bookmarks", "history", "extensions_data", "login_data", "cookies"}
)
DEFAULT_IMPORT_PARTS = ("storage", "bookmarks", "history")

_PROFILE_MARKERS = (
    "Local Storage",
    "LocalStorage",
    "Session Storage",
    "SessionStorage",
    "IndexedDB",
    "WebStorage",
    "Bookmarks",
    "History",
    "Login Data",
    "Login Data For Account",
    "Cookies",
    "Preferences",
    "Local Extension Settings",
)
_EXTENSION_DATA_DIRS = (
    "Local Extension Settings",
    "Sync Extension Settings",
    "Managed Extension Settings",
    # Intentionally exclude `Extension State` (Chromium's internal ExtensionService
    # StateStore LevelDB): copying it across browser versions/engines (e.g. AdsPower
    # SunBrowser -> Moltskin Chromium 159) can leave stale keep-alive/background-page
    # state for extensions that are not installed (Issue #35).
)
_EXCLUDED_INTERNAL_EXTENSION_DIRS = ("Extension State",)
_LOCK_MARKER_NAMES = ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile", "Lockfile")
_MOCK_KEYCHAIN_KEY_MAC = hashlib.pbkdf2_hmac("sha1", b"peanuts", b"saltysalt", 1003, dklen=16)
_MOCK_KEYCHAIN_KEY_LINUX = hashlib.pbkdf2_hmac("sha1", b"peanuts", b"saltysalt", 1, dklen=16)


def _is_safe_child(path: Path, root: Path) -> bool:
    if path.is_symlink():
        return False
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return False
    return resolved == root or resolved.is_relative_to(root)


def _has_profile_markers(profile_dir: Path) -> bool:
    for name in _PROFILE_MARKERS:
        if (profile_dir / name).exists():
            return True
    if (profile_dir / "Network" / "Cookies").exists():
        return True
    return False


def resolve_chromium_profile_dir(raw_path: str) -> tuple[Path, Path]:
    """Resolve a user-provided path into ``(user_data_root, profile_subdir)``.

    Accepts either a Chromium/AdsPower User Data Dir containing ``Default/``
    or a direct ``Default/`` / ``Profile N/`` directory. Rejects symlinks and
    arbitrary non-Chromium directories.
    """
    text = (raw_path or "").strip()
    if not text:
        raise ValueError("请输入本地浏览器配置目录路径")
    candidate = Path(text).expanduser()
    if candidate.is_symlink():
        raise ValueError("不支持符号链接目录，请选择真实的本地配置目录")
    if not candidate.exists() or not candidate.is_dir():
        raise ValueError("指定的本地目录不存在或不是文件夹")

    root = candidate.resolve(strict=True)
    default_sub = root / "Default"
    if default_sub.is_dir() and not default_sub.is_symlink() and _has_profile_markers(default_sub):
        return root, default_sub

    if _has_profile_markers(root):
        # User pointed directly at Default/ or Profile 1/
        parent = root.parent if (root.parent / "Local State").is_file() else root
        return parent, root

    # Some AdsPower caches nest one level under user_data / cache_dir
    for sub_name in ("Default", "Profile 1"):
        sub = root / sub_name
        if sub.is_dir() and not sub.is_symlink() and _has_profile_markers(sub):
            return root, sub

    raise ValueError(
        "该目录不是有效的 Chromium / AdsPower 浏览器配置目录（未找到 Default/、Local Storage、Bookmarks 或 History）"
    )


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _detect_source_running(user_data_root: Path, profile_dir: Path) -> bool:
    for base in {user_data_root, profile_dir}:
        singleton_lock = base / "SingletonLock"
        stale_singleton = False
        if os.path.lexists(singleton_lock):
            if os.path.islink(singleton_lock):
                try:
                    target = os.readlink(singleton_lock)
                except OSError:
                    return True
                tail = target.rsplit("-", 1)[-1]
                if tail.isdigit():
                    if _pid_is_alive(int(tail)):
                        return True
                    # Symlink points to a dead PID left behind by an abruptly stopped Chromium.
                    stale_singleton = True
                else:
                    return True
            else:
                return True

        for name in _LOCK_MARKER_NAMES:
            if name == "SingletonLock":
                continue
            if stale_singleton and name in ("SingletonSocket", "SingletonCookie"):
                continue
            p = base / name
            # Chromium creates Singleton* as symlinks/sockets on POSIX, so use lexists().
            if os.path.lexists(p):
                return True
    return False


def _dir_size(path: Path, root: Path, *, excluded: frozenset[str] = state_sync.CHROMIUM_EXCLUDED_SUBDIRS) -> int:
    if not path.is_dir() or not _is_safe_child(path, root):
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_symlink() or not item.is_file():
            continue
        if not _is_safe_child(item, root):
            continue
        rel = item.relative_to(path)
        if any(part in excluded for part in rel.parts) or rel.name == "LOCK":
            continue
        try:
            total += item.stat().st_size
        except OSError:
            pass
    return total


def _sqlite_bundle_size(db_path: Path, root: Path) -> int:
    if not db_path.is_file() or not _is_safe_child(db_path, root):
        return 0
    total = 0
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(db_path) + suffix)
        if p.is_file() and _is_safe_child(p, root):
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _stage_sqlite_readonly(src: Path, root: Path, tmp_dir: Path) -> Path | None:
    """Copy a SQLite file and its WAL/SHM/journal companions into ``tmp_dir`` read-only."""
    if not src.is_file() or not _is_safe_child(src, root):
        return None
    staged = tmp_dir / src.name
    shutil.copy2(src, staged)
    for suffix in ("-wal", "-shm", "-journal"):
        comp = Path(str(src) + suffix)
        if comp.is_file() and _is_safe_child(comp, root):
            shutil.copy2(comp, Path(str(staged) + suffix))
    return staged


def copy_sqlite_wal_safe(src: Path, dst: Path, *, source_root: Path | None = None) -> int:
    """Copy a SQLite database into ``dst`` via a read-only staged ``sqlite3.backup``.

    Never writes to the source directory (even for WAL ``-shm`` creation) and
    produces a clean, self-contained SQLite file at ``dst`` with no stale WAL files.
    """
    root = source_root.resolve() if source_root is not None else src.parent.resolve()
    if not src.is_file() or not _is_safe_child(src, root):
        return 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm", "-journal"):
        Path(str(dst) + suffix).unlink(missing_ok=True)
    tmp_out = dst.parent / f".{dst.name}.tmp-{os.getpid()}"
    try:
        with tempfile.TemporaryDirectory(prefix="moltskin-sqlite-stage-") as td:
            staged = _stage_sqlite_readonly(src, root, Path(td))
            if staged is None:
                return 0
            try:
                with closing(sqlite3.connect(str(staged))) as src_conn:
                    with closing(sqlite3.connect(str(tmp_out))) as dst_conn:
                        src_conn.backup(dst_conn)
            except sqlite3.DatabaseError:
                # Non-SQLite or corrupt file: fall back to byte copy of main file only
                tmp_out.unlink(missing_ok=True)
                shutil.copy2(staged, tmp_out)
        os.replace(tmp_out, dst)
        return dst.stat().st_size
    finally:
        tmp_out.unlink(missing_ok=True)


def _count_bookmarks_nodes(node: Any) -> int:
    if not isinstance(node, dict):
        return 0
    if node.get("type") == "url" and node.get("url"):
        return 1
    children = node.get("children")
    if isinstance(children, list):
        return sum(_count_bookmarks_nodes(child) for child in children)
    return 0


def _inspect_bookmarks(profile_dir: Path, root: Path) -> dict[str, Any]:
    bm = profile_dir / "Bookmarks"
    if not bm.is_file() or not _is_safe_child(bm, root):
        return {"available": False, "count": 0, "bytes": 0}
    try:
        raw = bm.read_text(encoding="utf-8")
        data = json.loads(raw)
        roots = data.get("roots") if isinstance(data, dict) else None
        if not isinstance(roots, dict):
            return {"available": False, "count": 0, "bytes": 0}
        count = sum(_count_bookmarks_nodes(v) for v in roots.values())
        return {"available": True, "count": count, "bytes": bm.stat().st_size}
    except (OSError, ValueError, json.JSONDecodeError):
        return {"available": False, "count": 0, "bytes": 0}


def _inspect_history(profile_dir: Path, root: Path) -> dict[str, Any]:
    hist = profile_dir / "History"
    size = _sqlite_bundle_size(hist, root)
    if size == 0:
        return {"available": False, "count": 0, "bytes": 0}
    count = 0
    try:
        with tempfile.TemporaryDirectory(prefix="moltskin-hist-scan-") as td:
            staged = _stage_sqlite_readonly(hist, root, Path(td))
            if staged is not None:
                with closing(sqlite3.connect(str(staged))) as conn:
                    row = conn.execute("SELECT COUNT(*) FROM urls").fetchone()
                    count = int(row[0]) if row else 0
    except (sqlite3.DatabaseError, OSError):
        count = 0
    return {"available": True, "count": count, "bytes": size}


def _try_decrypt_v10_with_key(blob: bytes, key: bytes) -> bool:
    """Test whether a Chromium v10 AES-128-CBC blob decrypts cleanly with ``key`` (e.g. peanuts)."""
    if not blob.startswith(b"v10") or len(blob) < 19:
        return False
    ct = blob[3:]
    if len(ct) % 16 != 0:
        return False
    try:
        cipher = Cipher(algorithms.AES(key), modes.CBC(b" " * 16))
        dec = cipher.decryptor()
        padded = dec.update(ct) + dec.finalize()
        pad_len = padded[-1]
        if not 1 <= pad_len <= 16 or padded[-pad_len:] != bytes([pad_len]) * pad_len:
            return False
        plain = padded[:-pad_len]
        plain.decode("utf-8")
        return True
    except Exception:  # noqa: BLE001
        return False


def _classify_os_crypt_blobs(blobs: list[bytes], host_platform: str | None = None) -> dict[str, Any]:
    plat = host_platform or (
        "macos" if sys.platform == "darwin" else ("windows" if os.name == "nt" else "linux")
    )
    non_empty = [b for b in blobs if b]
    if not non_empty:
        return {"encryption_kind": "none", "compatibility": "compatible", "warning": ""}

    prefixes = set()
    for b in non_empty[:30]:
        if b.startswith(b"v20"):
            prefixes.add("v20")
        elif b.startswith(b"v11"):
            prefixes.add("v11")
        elif b.startswith(b"v10"):
            prefixes.add("v10")
        else:
            prefixes.add("plaintext")

    if prefixes == {"plaintext"}:
        return {"encryption_kind": "plaintext", "compatibility": "compatible", "warning": ""}

    if "v20" in prefixes:
        return {
            "encryption_kind": "app_bound_v20",
            "compatibility": "incompatible",
            "warning": "检测到 Windows App-Bound (v20) 加密，密钥与原浏览器程序绑定，跨内核无法直接解密；建议在原浏览器导出密码 CSV 导入 Moltskin 密码保险箱。",
        }

    if plat == "macos":
        v10_samples = [b for b in non_empty[:20] if b.startswith(b"v10")]
        if v10_samples and all(_try_decrypt_v10_with_key(b, _MOCK_KEYCHAIN_KEY_MAC) for b in v10_samples):
            return {
                "encryption_kind": "mock_keychain_v10",
                "compatibility": "likely_incompatible",
                "warning": "检测到源数据使用 Chromium mock keychain（peanuts）加密，而 Moltskin macOS 持久窗口使用系统钥匙串 Chromium Safe Storage，直接拷贝可能无法解密；建议在原浏览器导出密码 CSV 导入密码保险箱。",
            }
        return {
            "encryption_kind": "keychain_v10",
            "compatibility": "same_keychain_only",
            "warning": "检测到 macOS Keychain (v10) 加密：AdsPower / SunBrowser、Chrome、Edge 与 Moltskin 各自使用独立钥匙串条目，跨浏览器直接拷贝通常无法解密（仅同机且共用 Chromium Safe Storage 条目时可用）。建议 Cookie 通过表格/TXT 导入，密码导出 CSV 导入密码保险箱。",
        }

    if plat == "windows":
        return {
            "encryption_kind": "dpapi_v10",
            "compatibility": "likely_incompatible",
            "warning": "检测到 Windows DPAPI (v10) 加密，依赖原目录 Local State 密钥，直接拷贝通常无法在目标窗口解密；建议在原浏览器导出密码 CSV 导入密码保险箱。",
        }

    # Linux: Moltskin uses --password-store=basic ("peanuts" with 1 PBKDF2 iteration -> v10)
    if "v11" in prefixes:
        return {
            "encryption_kind": "secret_service_v11",
            "compatibility": "likely_incompatible",
            "warning": "检测到 Linux 系统密钥环 (v11) 加密，Moltskin Linux 默认使用 --password-store=basic，直接拷贝可能无法解密；建议导出密码 CSV 导入密码保险箱。",
        }
    v10_samples = [b for b in non_empty[:20] if b.startswith(b"v10")]
    if v10_samples and all(_try_decrypt_v10_with_key(b, _MOCK_KEYCHAIN_KEY_LINUX) for b in v10_samples):
        return {"encryption_kind": "basic_v10", "compatibility": "compatible", "warning": ""}
    return {
        "encryption_kind": "unknown_v10",
        "compatibility": "same_keychain_only",
        "warning": "密码采用加密存储，跨浏览器可能无法直接解密；如未生效请导出密码 CSV 导入密码保险箱。",
    }


def _inspect_login_data(profile_dir: Path, root: Path, *, host_platform: str | None = None) -> dict[str, Any]:
    candidates = [profile_dir / "Login Data", profile_dir / "Login Data For Account"]
    existing = [p for p in candidates if _sqlite_bundle_size(p, root) > 0]
    if not existing:
        return {
            "available": False,
            "count": 0,
            "bytes": 0,
            "encryption_kind": "none",
            "compatibility": "compatible",
            "warning": "",
        }
    total_bytes = sum(_sqlite_bundle_size(p, root) for p in existing)
    total_count = 0
    sample_blobs: list[bytes] = []
    with tempfile.TemporaryDirectory(prefix="moltskin-login-scan-") as td:
        for idx, src in enumerate(existing):
            sub = Path(td) / str(idx)
            sub.mkdir()
            staged = _stage_sqlite_readonly(src, root, sub)
            if staged is None:
                continue
            try:
                with closing(sqlite3.connect(str(staged))) as conn:
                    row = conn.execute("SELECT COUNT(*) FROM logins").fetchone()
                    total_count += int(row[0]) if row else 0
                    for (blob,) in conn.execute("SELECT password_value FROM logins LIMIT 20"):
                        if isinstance(blob, (bytes, bytearray)) and blob:
                            sample_blobs.append(bytes(blob))
            except sqlite3.DatabaseError:
                pass
    diag = _classify_os_crypt_blobs(sample_blobs, host_platform=host_platform)
    return {
        "available": True,
        "count": total_count,
        "bytes": total_bytes,
        **diag,
    }


def _inspect_cookies_db(profile_dir: Path, root: Path, *, host_platform: str | None = None) -> dict[str, Any]:
    src = profile_dir / "Network" / "Cookies"
    if _sqlite_bundle_size(src, root) == 0:
        src = profile_dir / "Cookies"
    size = _sqlite_bundle_size(src, root)
    if size == 0:
        return {
            "available": False,
            "count": 0,
            "bytes": 0,
            "encryption_kind": "none",
            "compatibility": "compatible",
            "warning": "",
        }
    count = 0
    sample_blobs: list[bytes] = []
    try:
        with tempfile.TemporaryDirectory(prefix="moltskin-cookie-scan-") as td:
            staged = _stage_sqlite_readonly(src, root, Path(td))
            if staged is not None:
                with closing(sqlite3.connect(str(staged))) as conn:
                    row = conn.execute("SELECT COUNT(*) FROM cookies").fetchone()
                    count = int(row[0]) if row else 0
                    for (val, enc) in conn.execute("SELECT value, encrypted_value FROM cookies LIMIT 20"):
                        if isinstance(enc, (bytes, bytearray)) and enc:
                            sample_blobs.append(bytes(enc))
                        elif isinstance(val, str) and val:
                            sample_blobs.append(val.encode("utf-8"))
    except (sqlite3.DatabaseError, OSError):
        pass
    diag = _classify_os_crypt_blobs(sample_blobs, host_platform=host_platform)
    warn = diag["warning"] or "勾选后会覆盖当前窗口已有的 Cookie；若已通过表格/TXT 导入 Cookie，建议保持不勾选。"
    return {
        "available": True,
        "count": count,
        "bytes": size,
        "encryption_kind": diag["encryption_kind"],
        "compatibility": diag["compatibility"],
        "warning": warn,
    }


def _inspect_storage(profile_dir: Path, root: Path) -> dict[str, Any]:
    ls_ldb_dir = profile_dir / "Local Storage"
    ls_ldb_bytes = _dir_size(ls_ldb_dir, root)
    ls_sqlite_bytes = _sqlite_bundle_size(profile_dir / "LocalStorage", root)

    ss_ldb_bytes = _dir_size(profile_dir / "Session Storage", root)
    ss_sqlite_bytes = _sqlite_bundle_size(profile_dir / "SessionStorage", root)

    idb_bytes = _dir_size(profile_dir / "IndexedDB", root)
    ws_bytes = _dir_size(profile_dir / "WebStorage", root)

    if ls_ldb_bytes > 0 and ls_sqlite_bytes > 0:
        ls_fmt = "both"
    elif ls_ldb_bytes > 0:
        ls_fmt = "leveldb"
    elif ls_sqlite_bytes > 0:
        ls_fmt = "sqlite"
    else:
        ls_fmt = "none"

    total = ls_ldb_bytes + ls_sqlite_bytes + ss_ldb_bytes + ss_sqlite_bytes + idb_bytes + ws_bytes
    return {
        "available": total > 0,
        "bytes": total,
        "local_storage_format": ls_fmt,
        "local_storage_bytes": ls_ldb_bytes + ls_sqlite_bytes,
        "session_storage_bytes": ss_ldb_bytes + ss_sqlite_bytes,
        "indexeddb_bytes": idb_bytes,
        "webstorage_bytes": ws_bytes,
    }


def inspect_local_profile_dir(raw_path: str, *, host_platform: str | None = None) -> dict[str, Any]:
    """Scan a local Chromium / AdsPower profile directory read-only and summarize importable items."""
    user_data_root, profile_dir = resolve_chromium_profile_dir(raw_path)
    root = profile_dir.resolve(strict=True)

    storage = _inspect_storage(profile_dir, root)
    bookmarks = _inspect_bookmarks(profile_dir, root)
    history = _inspect_history(profile_dir, root)
    ext_bytes = sum(_dir_size(profile_dir / d, root) for d in _EXTENSION_DATA_DIRS)
    ext_dirs = [d for d in _EXTENSION_DATA_DIRS if _dir_size(profile_dir / d, root) > 0]
    skipped_ext_dirs = [d for d in _EXCLUDED_INTERNAL_EXTENSION_DIRS if (profile_dir / d).exists()]
    login_data = _inspect_login_data(profile_dir, root, host_platform=host_platform)
    cookies_db = _inspect_cookies_db(profile_dir, root, host_platform=host_platform)
    source_running = _detect_source_running(user_data_root, profile_dir)

    warnings: list[str] = []
    if source_running:
        warnings.append("检测到源浏览器目录存在进程锁（SingletonLock），建议先关闭对应的 AdsPower / Chrome 窗口再导入，避免 LevelDB 或 SQLite 写入未落盘。")
    src_low = str(user_data_root).lower()
    if any(tok in src_low for tok in ("adspower", "sunbrowser")):
        if login_data.get("available"):
            login_data = {**login_data, "warning": "检测到 AdsPower / SunBrowser 源目录：直接拷贝密码库通常无法解密或存在内核 schema 差异，建议导出密码 CSV 导入密码保险箱。"}
        if cookies_db.get("available"):
            cookies_db = {**cookies_db, "warning": "检测到 AdsPower / SunBrowser 源目录：直接拷贝 Cookies 库会覆盖/删除已有 TXT 导入 Cookie，且跨内核通常无法解密；建议保持不勾选，仅通过 TXT/表格导入 Cookie。"}

    return {
        "source_root": str(user_data_root),
        "profile_dir": str(profile_dir),
        "source_running": source_running,
        "warnings": warnings,
        "storage": storage,
        "bookmarks": bookmarks,
        "history": history,
        "extensions_data": {
            "available": ext_bytes > 0,
            "bytes": ext_bytes,
            "dirs": ext_dirs,
            "skipped_internal_dirs": skipped_ext_dirs,
        },
        "login_data": login_data,
        "cookies": cookies_db,
        "recommended_parts": [
            part
            for part, item in (
                ("storage", storage),
                ("bookmarks", bookmarks),
                ("history", history),
            )
            if item["available"]
        ],
    }


def _copy_safe_tree(src: Path, dst: Path, root: Path) -> int:
    if not src.is_dir() or not _is_safe_child(src, root):
        return 0
    total = 0
    for item in src.rglob("*"):
        if item.is_symlink() or not item.is_file():
            continue
        if not _is_safe_child(item, root):
            continue
        rel = item.relative_to(src)
        if any(part in state_sync.CHROMIUM_EXCLUDED_SUBDIRS for part in rel.parts) or rel.name == "LOCK":
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, out)
        total += out.stat().st_size
    return total


def _verify_staged_sqlite(path: Path, part_label: str) -> None:
    ok, detail = db.check_db_integrity(path, quick=True)
    if not ok:
        raise LocalProfileImportError(
            part_label,
            f"「{part_label}」暂存数据库完整性校验失败，原环境未被修改：{detail}",
            rolled_back=True,
        )


def _remove_path_any(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _sqlite_companion_paths(base: Path) -> list[Path]:
    return [Path(str(base) + suffix) for suffix in ("-wal", "-shm", "-journal")]


def _sqlite_bundle_paths(base: Path) -> list[Path]:
    return [Path(str(base) + suffix) for suffix in ("", "-wal", "-shm", "-journal")]


def _swap_entry(src: Path, dst: Path) -> None:
    """Atomically move a file or directory ``src`` onto non-existent ``dst`` on the same filesystem."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)


def import_local_profile_dir(
    target_user_data_dir: str | Path,
    raw_path: str,
    parts: Iterable[str] = DEFAULT_IMPORT_PARTS,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Copy whitelisted browser state from a local Chromium/AdsPower profile into ``target_user_data_dir``.

    Uses same-filesystem staging + integrity verification + transactional swap with automatic rollback,
    so failures never destroy the target profile's existing login state.
    """
    user_data_root, src_profile = resolve_chromium_profile_dir(raw_path)
    src_root = src_profile.resolve(strict=True)
    target_path = Path(target_user_data_dir)
    target_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    target_root = target_path.resolve()
    if src_root == target_root or src_root == (target_root / "Default"):
        raise ValueError("源目录不能与目标环境目录相同")

    wanted = [p.strip() for p in parts if isinstance(p, str) and p.strip()]
    invalid = [p for p in wanted if p not in VALID_IMPORT_PARTS]
    if invalid:
        raise ValueError(f"不支持的导入项：{', '.join(invalid)}")
    if not wanted:
        raise ValueError("请至少勾选一项要导入的数据")
    wanted_set = set(wanted)

    warnings: list[str] = []
    if _detect_source_running(user_data_root, src_profile):
        if not force:
            raise SourceProfileRunningError(
                "检测到源浏览器目录存在进程运行锁（原浏览器可能仍在运行），直接拷贝可能导致数据残缺。"
                "请先关闭原 AdsPower / Chrome 窗口，或勾选「忽略运行锁强制导入」后重试。"
            )
        warnings.append("已按强制导入模式跳过源目录运行锁检查；如登录后状态异常，请关闭原浏览器窗口再重新导入一次。")

    dst_default = target_path / "Default"
    token = uuid.uuid4().hex[:10]
    stage_root = target_path / f".import-stage-{token}"
    rollback_root = target_path / f".import-rollback-{token}"
    stage_default = stage_root / "Default"
    stage_default.mkdir(mode=0o700, parents=True, exist_ok=True)
    rollback_root.mkdir(mode=0o700, parents=False, exist_ok=False)

    imported_parts: list[str] = []
    bytes_by_part: dict[str, int] = {}
    counts: dict[str, int] = {}
    swaps: list[tuple[str, Path, Path]] = []
    removals: list[tuple[str, Path]] = []
    step = "stage_init"
    keep_rollback = False

    try:
        # Phase 1: Stage & verify all selected items without modifying live dst_default.
        if "storage" in wanted_set:
            step = "storage"
            total = 0
            # 1) Local Storage: handle older LevelDB (AdsPower/Chrome <159) AND newer SQLite (Chromium 159+)
            src_ls_ldb = src_profile / "Local Storage"
            src_ls_sql = src_profile / "LocalStorage"
            has_ls_ldb = _dir_size(src_ls_ldb, src_root) > 0
            has_ls_sql = _sqlite_bundle_size(src_ls_sql, src_root) > 0
            if has_ls_ldb:
                staged_ls = stage_default / "Local Storage"
                total += _copy_safe_tree(src_ls_ldb, staged_ls, src_root)
                if staged_ls.is_dir():
                    swaps.append(("storage", staged_ls, dst_default / "Local Storage"))
                    for p in _sqlite_bundle_paths(dst_default / "LocalStorage"):
                        removals.append(("storage", p))
            elif has_ls_sql:
                staged_sql = stage_default / "LocalStorage"
                total += copy_sqlite_wal_safe(src_ls_sql, staged_sql, source_root=src_root)
                _verify_staged_sqlite(staged_sql, "storage/LocalStorage")
                swaps.append(("storage", staged_sql, dst_default / "LocalStorage"))
                removals.append(("storage", dst_default / "Local Storage"))
                for p in _sqlite_companion_paths(dst_default / "LocalStorage"):
                    removals.append(("storage", p))

            # 2) Session Storage: same dual LevelDB / SQLite handling
            src_ss_ldb = src_profile / "Session Storage"
            src_ss_sql = src_profile / "SessionStorage"
            has_ss_ldb = _dir_size(src_ss_ldb, src_root) > 0
            has_ss_sql = _sqlite_bundle_size(src_ss_sql, src_root) > 0
            if has_ss_ldb:
                staged_ss = stage_default / "Session Storage"
                total += _copy_safe_tree(src_ss_ldb, staged_ss, src_root)
                if staged_ss.is_dir():
                    swaps.append(("storage", staged_ss, dst_default / "Session Storage"))
                    for p in _sqlite_bundle_paths(dst_default / "SessionStorage"):
                        removals.append(("storage", p))
            elif has_ss_sql:
                staged_sql = stage_default / "SessionStorage"
                total += copy_sqlite_wal_safe(src_ss_sql, staged_sql, source_root=src_root)
                _verify_staged_sqlite(staged_sql, "storage/SessionStorage")
                swaps.append(("storage", staged_sql, dst_default / "SessionStorage"))
                removals.append(("storage", dst_default / "Session Storage"))
                for p in _sqlite_companion_paths(dst_default / "SessionStorage"):
                    removals.append(("storage", p))

            # 3) IndexedDB (supports both *.indexeddb.leveldb and Chromium 159 SQLite bucket files)
            src_idb = src_profile / "IndexedDB"
            if _dir_size(src_idb, src_root) > 0:
                staged_idb = stage_default / "IndexedDB"
                total += _copy_safe_tree(src_idb, staged_idb, src_root)
                if staged_idb.is_dir():
                    swaps.append(("storage", staged_idb, dst_default / "IndexedDB"))

            # 4) WebStorage (QuotaManager + storage buckets)
            src_ws = src_profile / "WebStorage"
            if _dir_size(src_ws, src_root) > 0:
                staged_ws = stage_default / "WebStorage"
                total += _copy_safe_tree(src_ws, staged_ws, src_root)
                if staged_ws.is_dir():
                    swaps.append(("storage", staged_ws, dst_default / "WebStorage"))

            bytes_by_part["storage"] = total
            if total > 0:
                imported_parts.append("storage")

        if "bookmarks" in wanted_set:
            step = "bookmarks"
            bm_info = _inspect_bookmarks(src_profile, src_root)
            if bm_info["available"]:
                src_bm = src_profile / "Bookmarks"
                staged_bm = stage_default / "Bookmarks"
                shutil.copy2(src_bm, staged_bm)
                try:
                    json.loads(staged_bm.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError) as exc:
                    raise LocalProfileImportError(
                        "bookmarks",
                        f"「bookmarks」书签 JSON 校验失败，原环境未被修改：{exc}",
                        rolled_back=True,
                    ) from exc
                swaps.append(("bookmarks", staged_bm, dst_default / "Bookmarks"))
                removals.append(("bookmarks", dst_default / "Bookmarks.bak"))
                removals.append(("bookmarks", dst_default / "BookmarkMergedSurfaceOrdering"))
                bytes_by_part["bookmarks"] = staged_bm.stat().st_size
                counts["bookmarks"] = bm_info["count"]
                imported_parts.append("bookmarks")
            else:
                bytes_by_part["bookmarks"] = 0
                counts["bookmarks"] = 0

        if "history" in wanted_set:
            step = "history"
            hist_info = _inspect_history(src_profile, src_root)
            total = 0
            if hist_info["available"]:
                staged_hist = stage_default / "History"
                total += copy_sqlite_wal_safe(src_profile / "History", staged_hist, source_root=src_root)
                _verify_staged_sqlite(staged_hist, "history/History")
                swaps.append(("history", staged_hist, dst_default / "History"))
                for p in _sqlite_companion_paths(dst_default / "History"):
                    removals.append(("history", p))
                fav = src_profile / "Favicons"
                if _sqlite_bundle_size(fav, src_root) > 0:
                    staged_fav = stage_default / "Favicons"
                    total += copy_sqlite_wal_safe(fav, staged_fav, source_root=src_root)
                    _verify_staged_sqlite(staged_fav, "history/Favicons")
                    swaps.append(("history", staged_fav, dst_default / "Favicons"))
                    for p in _sqlite_companion_paths(dst_default / "Favicons"):
                        removals.append(("history", p))
                imported_parts.append("history")
            bytes_by_part["history"] = total
            counts["history"] = hist_info["count"]

        if "extensions_data" in wanted_set:
            step = "extensions_data"
            total = 0
            for d in _EXTENSION_DATA_DIRS:
                src_sub = src_profile / d
                if _dir_size(src_sub, src_root) > 0:
                    staged_sub = stage_default / d
                    total += _copy_safe_tree(src_sub, staged_sub, src_root)
                    if staged_sub.is_dir():
                        swaps.append(("extensions_data", staged_sub, dst_default / d))
            bytes_by_part["extensions_data"] = total
            if total > 0:
                imported_parts.append("extensions_data")

        if "login_data" in wanted_set:
            step = "login_data"
            ld_info = _inspect_login_data(src_profile, src_root)
            total = 0
            for fname in ("Login Data", "Login Data For Account"):
                src_ld = src_profile / fname
                if _sqlite_bundle_size(src_ld, src_root) > 0:
                    staged_ld = stage_default / fname
                    total += copy_sqlite_wal_safe(src_ld, staged_ld, source_root=src_root)
                    _verify_staged_sqlite(staged_ld, f"login_data/{fname}")
                    swaps.append(("login_data", staged_ld, dst_default / fname))
                    for p in _sqlite_companion_paths(dst_default / fname):
                        removals.append(("login_data", p))
            bytes_by_part["login_data"] = total
            counts["login_data"] = ld_info["count"]
            if total > 0:
                imported_parts.append("login_data")
                if ld_info.get("warning"):
                    warnings.append(ld_info["warning"])

        if "cookies" in wanted_set:
            step = "cookies"
            ck_info = _inspect_cookies_db(src_profile, src_root)
            src_ck = src_profile / "Network" / "Cookies"
            if _sqlite_bundle_size(src_ck, src_root) == 0:
                src_ck = src_profile / "Cookies"
            total = 0
            if _sqlite_bundle_size(src_ck, src_root) > 0:
                had_existing_encrypted_cookies = (
                    cookie_store.has_pending_session_cookies(target_path)
                    or (target_path / cookie_store.CHROMIUM_PORTABLE_FILENAME).exists()
                )
                staged_ck = stage_default / "Network" / "Cookies"
                total += copy_sqlite_wal_safe(src_ck, staged_ck, source_root=src_root)
                _verify_staged_sqlite(staged_ck, "cookies/Cookies")
                swaps.append(("cookies", staged_ck, dst_default / "Network" / "Cookies"))
                for p in _sqlite_companion_paths(dst_default / "Network" / "Cookies"):
                    removals.append(("cookies", p))
                for p in _sqlite_bundle_paths(dst_default / "Cookies"):
                    removals.append(("cookies", p))
                # Clear portable/pending cookie caches so Chromium uses the newly imported DB
                removals.append(("cookies", target_path / cookie_store.CHROMIUM_PORTABLE_FILENAME))
                removals.append(("cookies", target_path / cookie_store.PENDING_SESSION_FILENAME))
                imported_parts.append("cookies")
                if had_existing_encrypted_cookies:
                    warnings.append("已覆盖并清除了该环境原有的 Cookie 快照/待注入队列（含之前通过 TXT/表格导入的 Cookie）。")
                if ck_info.get("compatibility") in ("incompatible", "likely_incompatible", "same_keychain_only"):
                    if ck_info.get("warning"):
                        warnings.append(ck_info["warning"])
            bytes_by_part["cookies"] = total
            counts["cookies"] = ck_info["count"]

        # Phase 2: Atomic swap into dst_default with automatic rollback on any error.
        dst_default.mkdir(mode=0o700, parents=True, exist_ok=True)
        undo: list[tuple[Path, Path | None]] = []
        rb_seq = 0
        try:
            for op_step, staged_src, live_dst in swaps:
                step = f"commit:{op_step}"
                if live_dst.exists() or live_dst.is_symlink():
                    rb_seq += 1
                    rb_slot = rollback_root / f"rb-{rb_seq:06d}"
                    _swap_entry(live_dst, rb_slot)
                    undo.append((live_dst, rb_slot))
                else:
                    undo.append((live_dst, None))
                _swap_entry(staged_src, live_dst)

            for rem_step, rem_path in removals:
                step = f"commit:{rem_step}"
                if rem_path.exists() or rem_path.is_symlink():
                    rb_seq += 1
                    rb_slot = rollback_root / f"rem-{rb_seq:06d}"
                    _swap_entry(rem_path, rb_slot)
                    undo.append((rem_path, rb_slot))
        except Exception as exc:
            rollback_ok = True
            for live_dst, rb_slot in reversed(undo):
                try:
                    _remove_path_any(live_dst)
                    if rb_slot is not None and (rb_slot.exists() or rb_slot.is_symlink()):
                        _swap_entry(rb_slot, live_dst)
                except OSError:
                    rollback_ok = False
            preserved_rb: str | None = None
            if rollback_ok:
                suffix_msg = "已自动回滚保留原环境数据"
            else:
                # Preserve rollback_root when rollback itself failed so the last original copy
                # is never deleted by `finally` (Issue #33).
                keep_rollback = True
                preserved_rb = str(rollback_root)
                suffix_msg = f"回滚过程中出现部分异常，已保留原副本目录 {rollback_root}"
            raise LocalProfileImportError(
                step,
                f"本地目录导入在「{step}」阶段失败（{suffix_msg}）：{exc}",
                rolled_back=rollback_ok,
                rollback_path=preserved_rb,
            ) from exc

        if "bookmarks" in imported_parts and (target_path / "Default" / "Preferences").is_file():
            try:
                from . import chromium, profile_defaults

                if profile_defaults.get_profile_defaults().get("show_bookmark_bar", True):
                    chromium.ensure_bookmark_bar_preference(target_path, enabled=True, overwrite_existing=False)
            except Exception:  # noqa: BLE001
                pass

        return {
            "source_dir": str(src_profile),
            "requested_parts": sorted(wanted_set),
            "imported_parts": imported_parts,
            "bytes": sum(bytes_by_part.values()),
            "bytes_by_part": bytes_by_part,
            "counts": counts,
            "warnings": warnings,
        }
    except (ValueError, LocalProfileImportError):
        raise
    except Exception as exc:
        raise LocalProfileImportError(
            step,
            f"本地目录导入在「{step}」准备阶段失败，原环境数据未被修改：{exc}",
            rolled_back=True,
        ) from exc
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)
        if not keep_rollback:
            shutil.rmtree(rollback_root, ignore_errors=True)


def _list_direct_profile_subdirs(root: Path) -> list[tuple[str, Path, Path]]:
    found: list[tuple[str, Path, Path]] = []
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return found
    for child in children:
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        default_sub = child / "Default"
        if default_sub.is_dir() and not default_sub.is_symlink() and _has_profile_markers(default_sub):
            found.append((child.name, child, default_sub))
        elif _has_profile_markers(child):
            found.append((child.name, child, child))
    return found


def resolve_local_profile_batch_root(raw_path: str) -> tuple[Path, list[tuple[str, Path, Path]]]:
    """Resolve an AdsPower / Chromium parent directory into ``(root, [(folder_name, udd, profile_sub), ...])``.

    Checks direct child folders first; if none are Chromium profiles, also inspects
    ``<root>/cache`` and ``<root>/cwd_global/cache`` so users can select the top-level
    AdsPower folder directly (Issue #36).
    """
    text = (raw_path or "").strip()
    if not text:
        raise ValueError("请输入本地浏览器缓存总目录路径")
    candidate = Path(text).expanduser()
    if candidate.is_symlink():
        raise ValueError("不支持符号链接目录，请选择真实的本地缓存总目录")
    if not candidate.exists() or not candidate.is_dir():
        raise ValueError("指定的总目录不存在或不是文件夹")

    base = candidate.resolve(strict=True)
    for rel in ((), ("cache",), ("cwd_global", "cache")):
        probe = base.joinpath(*rel) if rel else base
        if probe.is_symlink() or not probe.is_dir():
            continue
        items = _list_direct_profile_subdirs(probe)
        if items:
            return probe, items

    raise ValueError(
        "未在该目录下找到包含浏览器配置的子文件夹（请指向 AdsPower 的 cache 总目录，或包含各环境子目录的上级文件夹）。"
    )


def _fast_detect_available_parts(profile_dir: Path) -> list[str]:
    """O(1) marker check for batch scanning hundreds of profile folders without opening SQLite or walking trees."""
    avail: list[str] = []
    if any((profile_dir / name).exists() for name in ("Local Storage", "LocalStorage", "Session Storage", "SessionStorage", "IndexedDB", "WebStorage")):
        avail.append("storage")
    if (profile_dir / "Bookmarks").is_file():
        avail.append("bookmarks")
    if (profile_dir / "History").is_file():
        avail.append("history")
    if any((profile_dir / d).is_dir() for d in _EXTENSION_DATA_DIRS):
        avail.append("extensions_data")
    if any((profile_dir / f).is_file() for f in ("Login Data", "Login Data For Account")):
        avail.append("login_data")
    if (profile_dir / "Network" / "Cookies").is_file() or (profile_dir / "Cookies").is_file():
        avail.append("cookies")
    return avail


def scan_local_profile_batch(
    raw_root: str,
    profiles: Iterable[dict[str, Any]],
    *,
    profile_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Match child profile folders under ``raw_root`` strictly & unambiguously to existing Moltskin profiles."""
    resolved_root, entries = resolve_local_profile_batch_root(raw_root)
    by_ext: dict[str, list[dict[str, Any]]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    by_id: dict[str, list[dict[str, Any]]] = {}
    for prof in profiles:
        pid = str(prof.get("id") or "").strip()
        if not pid:
            continue
        if profile_ids is not None and pid not in profile_ids:
            continue
        ext = str(prof.get("external_id") or "").strip().lower()
        name = str(prof.get("name") or "").strip().lower()
        if ext:
            by_ext.setdefault(ext, []).append(prof)
        if name:
            by_name.setdefault(name, []).append(prof)
        by_id.setdefault(pid.lower(), []).append(prof)

    matched: list[dict[str, Any]] = []
    unmatched_dirs: list[dict[str, str]] = []
    ambiguous: list[dict[str, Any]] = []
    assigned_pids: dict[str, str] = {}

    for folder_name, udd_root, prof_sub in entries:
        key = folder_name.strip().lower()
        chosen: dict[str, Any] | None = None
        match_by = ""
        is_ambig = False
        ambig_reason = ""
        for label, index in (("external_id", by_ext), ("name", by_name), ("id", by_id)):
            hits = index.get(key)
            if not hits:
                continue
            if len(hits) > 1:
                is_ambig = True
                ambig_reason = f"同时匹配到 {len(hits)} 个环境（按 {label}），已跳过防止串号"
                break
            chosen = hits[0]
            match_by = label
            break

        if is_ambig:
            ambiguous.append({"folder_name": folder_name, "source_dir": str(udd_root), "reason": ambig_reason})
            continue
        if chosen is None:
            unmatched_dirs.append({"folder_name": folder_name, "source_dir": str(udd_root)})
            continue

        pid = str(chosen["id"])
        if pid in assigned_pids:
            ambiguous.append({
                "folder_name": folder_name,
                "source_dir": str(udd_root),
                "reason": f"目标环境「{chosen.get('name', pid)}」已被子目录 {assigned_pids[pid]} 匹配，已跳过防止覆盖",
            })
            continue
        assigned_pids[pid] = folder_name

        avail = _fast_detect_available_parts(prof_sub)
        source_running = _detect_source_running(udd_root, prof_sub)
        target_running = str(chosen.get("status") or "") == "running"
        udd_target_raw = str(chosen.get("user_data_dir") or "").strip()
        target_has_cookies = False
        if udd_target_raw:
            tpath = Path(udd_target_raw)
            target_has_cookies = (
                cookie_store.has_pending_session_cookies(tpath)
                or (tpath / cookie_store.CHROMIUM_PORTABLE_FILENAME).exists()
            )
        matched.append({
            "profile_id": pid,
            "profile_name": str(chosen.get("name") or pid),
            "external_id": str(chosen.get("external_id") or ""),
            "folder_name": folder_name,
            "source_dir": str(udd_root),
            "match_by": match_by,
            "available_parts": avail,
            "source_running": source_running,
            "target_running": target_running,
            "target_has_cookies": target_has_cookies,
        })

    return {
        "root_dir": str(resolved_root),
        "matched": matched,
        "unmatched_dirs": unmatched_dirs,
        "ambiguous": ambiguous,
        "summary": {
            "total_dirs": len(entries),
            "matched_count": len(matched),
            "unmatched_count": len(unmatched_dirs),
            "ambiguous_count": len(ambiguous),
            "running_source_count": sum(1 for m in matched if m["source_running"]),
            "running_target_count": sum(1 for m in matched if m["target_running"]),
        },
    }
