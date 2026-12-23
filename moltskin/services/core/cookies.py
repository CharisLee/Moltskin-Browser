"""Moltskin Chromium 环境 Cookie 的加密存储、读写与跨平台便携迁移。

所有导入/同步/恢复的 Cookie 仅以主密钥 Fernet 加密格式保存于
``moltskin-portable-cookies.enc`` 与 ``moltskin-pending-session-cookies.enc``，
绝不向 ``Default/Network/Cookies`` 写入明文 ``value`` 行；环境启动时通过
CDP ``Storage.setCookies`` 注入并由 Chromium 使用系统钥匙串 / DPAPI 原生加密落盘。
历史版本遗留的明文 Cookie SQLite 行会在服务启动、环境启动或恢复时自动迁移并 ``VACUUM`` 清除。
写入前必须确保环境已关闭。
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
import base64
import binascii
from datetime import datetime, timezone
from ipaddress import IPv6Address
import json
import math
from pathlib import Path
import sqlite3
from threading import RLock
import time
from typing import Any

from . import secret_store

CHROMIUM_PORTABLE_FILENAME = "moltskin-portable-cookies.enc"
PENDING_SESSION_FILENAME = "moltskin-pending-session-cookies.enc"
PENDING_ERRORS_FILENAME = "moltskin-pending-cookie-errors.json"
QUARANTINED_COOKIES_FILENAME = "moltskin-quarantined-cookies.enc"
CHROMIUM_COOKIE_DATABASES = ("Default/Network/Cookies", "Default/Cookies")
CHROMIUM_COOKIE_FILES = (
    CHROMIUM_PORTABLE_FILENAME, PENDING_SESSION_FILENAME,
    *(path + suffix for path in CHROMIUM_COOKIE_DATABASES for suffix in ("", "-journal", "-wal", "-shm")),
)
CHROMIUM_EPOCH_DELTA = 11644473600

# Keep read/modify/write operations on the same local queue together. Fixed
# stripes avoid a growing registry when thousands of profiles come and go.
_QUEUE_LOCKS = tuple(RLock() for _ in range(64))


def pending_lock(base: str | Path):
    return _QUEUE_LOCKS[hash(Path(base).resolve()) % len(_QUEUE_LOCKS)]


CHROMIUM_SAME_SITE_TO_INT = {
    "unspecified": -1,
    "none": 0,
    "no_restriction": 0,
    "lax": 1,
    "strict": 2,
}
CHROMIUM_INT_TO_SAME_SITE = {
    -1: "unspecified",
    0: "no_restriction",
    1: "lax",
    2: "strict",
}


class CookieImportError(ValueError):
    """An import error safe to show without disclosing cookie contents."""


class CookieScopeExportError(ValueError):
    """The requested format cannot represent a cookie's scope."""


class CookieSnapshotError(CookieImportError):
    """A partial result cannot safely replace a previously published state."""

    def __init__(self, message: str, code: str = "SYNC_STATE_INCOMPLETE"):
        super().__init__(message)
        self.code = code


class CookieQueueError(CookieSnapshotError):
    """Local pending or quarantined data could not be read or reconciled."""

    def __init__(self, message: str):
        super().__init__(message, "COOKIE_QUEUE_CONFLICT")


def check_snapshot_source(base: Path, state: dict[str, Any]) -> None:
    """Only confirmed local data may replace another copy of a window."""
    if state.get("needs_review"):
        raise CookieSnapshotError(
            "上次退出未能确认，已暂停发布。请检查本机窗口并从面板关闭，或手动拉取云端版本。",
            "SYNC_REVIEW_REQUIRED",
        )
    if state.get("had_cookie_db") and not chromium_cookies_path(base).is_file():
        raise CookieSnapshotError("上次同步的 Cookie 数据库已缺失，请检查本地文件或拉取云端版本。")
    if any(base.glob(".sync-*/previous")):
        raise CookieSnapshotError(
            "上次恢复未完成，原件保留在窗口目录的 .sync-*/previous 中。请先核对文件。",
            "SYNC_REVIEW_REQUIRED",
        )


def _flag(value: Any) -> bool:
    if isinstance(value, (bool, str, int)):
        value = str(value).lower()
        if value in ("1", "true"):
            return True
        if value in ("0", "false", ""):
            return False
    raise CookieImportError("Cookie 布尔字段格式无效")


def _expiry(value: Any) -> float:
    if value in (None, ""):
        return -1
    if isinstance(value, bool):
        raise CookieImportError("Cookie 到期时间格式无效")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        try:
            date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            result = (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
        except (ValueError, OverflowError, OSError):
            raise CookieImportError("Cookie 到期时间格式无效") from None
    if not math.isfinite(result) or result > 253402300799:
        raise CookieImportError("Cookie 到期时间超出范围")
    return -1 if result == -1 else max(result, 0)


def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise CookieImportError("每条 Cookie 必须是一个对象")
    fields = {key.lower(): val for key, val in raw.items()}
    if len(fields) != len(raw):
        raise CookieImportError("Cookie 字段名称重复")
    name = fields.get("name")
    domain = fields.get("domain") or fields.get("host")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(domain, str)
        or not domain.strip()
    ):
        raise CookieImportError("Cookie 缺少有效的名称或域名")
    path = fields.get("path", "/")
    if path in ("", None):
        path = "/"
    if not isinstance(path, str) or not path.startswith("/"):
        raise CookieImportError("Cookie 路径格式无效")
    value = fields.get("value")
    if not isinstance(value, str):
        raise CookieImportError("Cookie 缺少有效的值")
    if any(
        ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF
        for field in (name, domain, path, value)
        for c in field
    ):
        raise CookieImportError("Cookie 字段包含无效字符")
    name = name.strip()
    domain = domain.strip()
    if any(c in "=;" for c in name):
        raise CookieImportError("Cookie 名称格式无效")
    host = domain.removeprefix(".")
    if ":" in host:
        try:
            if host.startswith("[") != host.endswith("]"):
                raise ValueError
            IPv6Address(host.removeprefix("[").removesuffix("]"))
        except ValueError:
            raise CookieImportError("Cookie 域名格式无效") from None
    elif not all(label and all(c.isalnum() or c in "-_" for c in label) for label in host.removesuffix(".").split(".")):
        raise CookieImportError("Cookie 域名格式无效")
    if "hostonly" in fields:
        domain = host if _flag(fields["hostonly"]) else "." + host
    if (
        fields.get("partitionkey") not in (None, "")
        or _flag(fields.get("firstpartyonly", False))
        or fields.get("firstpartydomain")
        or fields.get("originattributes")
        or _flag(fields.get("partitioned", False))
        or _flag(fields.get("ispartitioned", False))
        or _flag(fields.get("ispartitionedattributeset", False))
    ):
        raise CookieImportError("此批 Cookie 含有分区、容器或第一方限制，暂不支持导入或复制")
    has_expiry = _flag(fields.get("hasexpires", True))
    persistent = _flag(fields.get("persistent", True))
    session = _flag(fields.get("session", False)) or not has_expiry or not persistent
    expires = (
        -1
        if session
        else _expiry(fields.get("expires", fields.get("expirationdate", fields.get("expiry", -1))))
    )
    raw_same_site = fields.get("samesite")
    same_site = "unspecified" if raw_same_site is None else str(raw_same_site).strip().lower()
    same_site = {
        "-1": "unspecified",
        "0": "no_restriction",
        "1": "lax",
        "2": "strict",
        "none": "no_restriction",
        "null": "unspecified",
        "unset": "unspecified",
        "": "unspecified",
    }.get(same_site, same_site)
    if same_site not in CHROMIUM_SAME_SITE_TO_INT:
        raise CookieImportError("Cookie SameSite 字段无效")
    return {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path,
        "expires": expires,
        "secure": _flag(fields.get("secure", False)),
        "httpOnly": _flag(fields.get("httponly", False)),
        "sameSite": same_site,
    }


def to_netscape(cookies: Iterable[dict[str, Any]]) -> str:
    lines = ["# Netscape HTTP Cookie File", "# Exported by Moltskin", ""]
    for c in cookies:
        if (
            c.get("originAttributes")
            or c.get("isPartitionedAttributeSet")
            or c.get("top_frame_site_key")
            or c.get("partitionKey")
        ):
            raise CookieScopeExportError("Netscape 格式无法保存 Cookie 的分区或容器信息，请导出 JSON。")
        domain = c["domain"]
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if c["secure"] else "FALSE"
        expires = int(c["expires"]) if c.get("expires", -1) > 0 else 0
        if c["httpOnly"]:
            domain = "#HttpOnly_" + domain
        lines.append(
            "\t".join([domain, include_sub, c["path"], secure, str(expires), c["name"], c["value"]])
        )
    return "\n".join(lines) + "\n"


def parse_netscape(text: str) -> list[dict[str, Any]]:
    cookies = []
    for index, line in enumerate(text.splitlines(), start=1):
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line.removeprefix("#HttpOnly_")
        elif not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t", 6)
        if len(parts) < 7:
            parts = line.split(maxsplit=6)
        if len(parts) != 7:
            raise CookieImportError(f"第 {index} 行的 Netscape Cookie 格式无效")
        domain, include_subdomains, path, secure, expires, name, value = parts
        if include_subdomains.upper() not in ("TRUE", "FALSE") or secure.upper() not in (
            "TRUE",
            "FALSE",
        ):
            raise CookieImportError(f"第 {index} 行的 Netscape Cookie 标志无效")
        if include_subdomains.upper() == "TRUE" and not domain.startswith("."):
            domain = "." + domain
        elif include_subdomains.upper() == "FALSE":
            domain = domain.lstrip(".")
        expires_at = _expiry(expires)
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path or "/",
                "expires": expires_at if expires_at > 0 else -1,
                "secure": secure.upper() == "TRUE",
                "httpOnly": http_only,
                "sameSite": "unspecified",
            }
        )
    if not cookies and not any(
        line.strip() in ("# Netscape HTTP Cookie File", "# HTTP Cookie File") for line in text.splitlines()
    ):
        raise CookieImportError("无法识别此 Cookie 导出文件")
    return cookies


def _try_decode_base64_cookies(text: str) -> str | None:
    """Decode base64-encoded JSON or Netscape cookie exports (common in BitBrowser/AdsPower)."""
    compact = "".join(text.split())
    if len(compact) < 16 or len(compact) % 4 not in (0, 2, 3):
        return None
    if any(c in compact for c in ("\t", ";", " ")):
        return None
    padded = compact + "=" * ((4 - len(compact) % 4) % 4)
    try:
        raw = base64.b64decode(padded, validate=True)
        decoded = raw.decode("utf-8").lstrip("\ufeff")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    stripped = decoded.lstrip()
    if stripped.startswith(("[", "{", "# Netscape", "# HTTP", "#HttpOnly_")) or "\t" in decoded:
        return decoded
    return None


def parse_payload(payload: Any) -> tuple[list[dict[str, Any]], str]:
    """Accept native JSON, storage_state, Netscape, base64, BitBrowser/AdsPower and Hubstudio exports."""
    source = "json"
    for _ in range(6):
        if isinstance(payload, list):
            if any(isinstance(row, dict) and "Name" in row for row in payload):
                source = "hubstudio"
            items = []
            for index, row in enumerate(payload, start=1):
                try:
                    items.append(_normalize(row))
                except CookieImportError as exc:
                    raise CookieImportError(f"第 {index} 条 Cookie：{exc}") from None
            return items, source
        if isinstance(payload, dict):
            if str(payload.get("code", 0)) != "0":
                raise CookieImportError("导出接口返回错误，无法导入 Cookie")
            if "cookies" in payload:
                source = "storage_state"
                payload = payload["cookies"]
            elif "cookie" in payload:
                payload = payload["cookie"]
            elif "data" in payload:
                payload = payload["data"]
            else:
                break
        elif isinstance(payload, str):
            text = payload.lstrip("\ufeff")
            if text.lstrip().startswith(("[", "{", '"')):
                try:
                    payload = json.loads(text)
                except (ValueError, RecursionError):
                    raise CookieImportError("Cookie JSON 格式无效") from None
            else:
                decoded_b64 = _try_decode_base64_cookies(text)
                if decoded_b64 is not None:
                    payload = decoded_b64
                    continue
                return [_normalize(row) for row in parse_netscape(text)], "netscape"
        else:
            break
    raise CookieImportError("无法识别此 Cookie 导出文件")


CHROMIUM_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(
  key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY,
  value LONGVARCHAR
);
CREATE TABLE IF NOT EXISTS cookies(
  creation_utc INTEGER NOT NULL,
  host_key TEXT NOT NULL,
  top_frame_site_key TEXT NOT NULL,
  name TEXT NOT NULL,
  value TEXT NOT NULL,
  encrypted_value BLOB NOT NULL,
  path TEXT NOT NULL,
  expires_utc INTEGER NOT NULL,
  is_secure INTEGER NOT NULL,
  is_httponly INTEGER NOT NULL,
  last_access_utc INTEGER NOT NULL,
  has_expires INTEGER NOT NULL,
  is_persistent INTEGER NOT NULL,
  priority INTEGER NOT NULL,
  samesite INTEGER NOT NULL,
  source_scheme INTEGER NOT NULL,
  source_port INTEGER NOT NULL,
  last_update_utc INTEGER NOT NULL,
  source_type INTEGER NOT NULL,
  has_cross_site_ancestor INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS cookies_unique_index
ON cookies(host_key, top_frame_site_key, has_cross_site_ancestor, name, path, source_scheme, source_port);
"""


def chromium_cookies_path(user_data_dir: str | Path) -> Path:
    base = Path(user_data_dir)
    network_path, legacy_path = (base / name for name in CHROMIUM_COOKIE_DATABASES)
    if network_path.exists() or not legacy_path.exists():
        return network_path
    return legacy_path


def _chromium_now_utc() -> int:
    return round((time.time() + CHROMIUM_EPOCH_DELTA) * 1_000_000)


def _unix_to_chromium_utc(unix_sec: float) -> int:
    if unix_sec <= 0:
        return 0
    return round((unix_sec + CHROMIUM_EPOCH_DELTA) * 1_000_000)


def _chromium_utc_to_unix(chrome_us: int) -> float:
    if not chrome_us or chrome_us <= 0:
        return -1
    return max(0.0, chrome_us / 1_000_000 - CHROMIUM_EPOCH_DELTA)


def _normalize_persisted(raw: dict[str, Any]) -> dict[str, Any]:
    item = _normalize(raw)
    if item["expires"] > 0:
        item["expires"] = _chromium_utc_to_unix(_unix_to_chromium_utc(item["expires"]))
    return item


def normalize_snapshot(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare portable values at Chromium's persisted timestamp precision."""
    result = [_normalize_persisted(item) for item in items]
    return sorted(result, key=lambda item: (item["domain"], item["name"], item["path"]))


def save_portable_chromium_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    *,
    key: bytes | None = None,
) -> int:
    base = Path(user_data_dir)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    normalized = [_normalize_persisted(raw) for raw in cookies]
    target = base / CHROMIUM_PORTABLE_FILENAME
    if not normalized:
        target.unlink(missing_ok=True)
        return 0
    encoded = secret_store.encrypt(json.dumps(normalized, ensure_ascii=False), key=key)
    assert encoded is not None
    secret_store._write_atomic_bytes(target, encoded.encode("utf-8"))
    return len(normalized)


def _read_encrypted_list(
    base: str | Path, filename: str, *, key: bytes | None, strict: bool, label: str,
) -> list[dict[str, Any]]:
    path = Path(base) / filename
    try:
        if path.is_symlink():
            raise ValueError
        try:
            data = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return []
        if strict and not secret_store.is_encrypted(data):
            raise ValueError
        parsed = json.loads(secret_store.decrypt(data, key=key) or "")
        if not isinstance(parsed, list):
            raise ValueError
        if filename == QUARANTINED_COOKIES_FILENAME:
            for entry in parsed:
                if not isinstance(entry, dict):
                    raise ValueError
                _normalize_persisted(entry.get("cookie"))
            return parsed
        return [_normalize_persisted(item) for item in parsed]
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        if strict:
            error = CookieSnapshotError if filename == CHROMIUM_PORTABLE_FILENAME else CookieQueueError
            raise error(f"{label}不可读或已损坏，请检查本机密钥和数据目录") from exc
        return []


def _read_portable_chromium_cookies(
    user_data_dir: str | Path, *, key: bytes | None = None, strict: bool = False
) -> list[dict[str, Any]]:
    return _read_encrypted_list(
        user_data_dir, CHROMIUM_PORTABLE_FILENAME, key=key, strict=strict, label="便携快照"
    )


def save_pending_session_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    *,
    key: bytes | None = None,
) -> int:
    """Encrypt all non-expired deduplicated cookies awaiting CDP injection on launch."""
    base = Path(user_data_dir)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    now_ts = time.time()
    deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for raw in cookies:
        item = _normalize_persisted(raw)
        exp = float(item.get("expires") or -1)
        if 0 < exp <= now_ts:
            continue
        deduped[(str(item["domain"]).lower(), str(item.get("path") or "/"), str(item["name"]))] = item
    pending_items = list(deduped.values())
    target = base / PENDING_SESSION_FILENAME
    if not pending_items:
        target.unlink(missing_ok=True)
        clear_pending_cookie_errors(base)
        return 0
    encoded = secret_store.encrypt(json.dumps(pending_items, ensure_ascii=False), key=key)
    assert encoded is not None
    secret_store._write_atomic_bytes(target, encoded.encode("utf-8"))
    _prune_pending_cookie_errors(base, {(c["domain"], c["path"], c["name"]) for c in pending_items})
    return len(pending_items)


def read_pending_session_cookies(
    user_data_dir: str | Path, *, key: bytes | None = None, strict: bool = False
) -> list[dict[str, Any]]:
    return _read_encrypted_list(
        user_data_dir, PENDING_SESSION_FILENAME, key=key, strict=strict, label="待恢复的会话文件"
    )


def confirm_pending_result(
    base: str | Path, pending: list[dict[str, Any]], result: Any,
) -> tuple[int, list[dict[str, Any]]]:
    """Only remove items confirmed by a complete result for the exact queue we sent."""
    applied = result.get("applied") if isinstance(result, dict) else None
    failed = result.get("failed") if isinstance(result, dict) else None
    if type(applied) is not int or applied < 0 or not isinstance(failed, list):
        raise CookieQueueError("Cookie 注入结果不完整，已保留待恢复文件")
    # Compute the effective deduplicated live count so legacy pending queues containing
    # duplicate (domain, path, name) rows or cookies that expired before/during launch
    # never deadlock forever (Issue #72), while still rejecting incomplete CDP results.
    now_ts = time.time()
    deduped_latest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for c in pending:
        deduped_latest[(str(c["domain"]).lower(), c["path"], c["name"])] = c
    live_count = 0
    just_expired_count = 0
    for c in deduped_latest.values():
        exp = float(c.get("expires") or -1)
        if 0 < exp <= now_ts:
            if exp >= now_ts - 60.0:
                just_expired_count += 1
        else:
            live_count += 1
    accounted = applied + len(failed)
    if not (live_count <= accounted <= live_count + just_expired_count):
        raise CookieQueueError("Cookie 注入结果不完整，已保留待恢复文件")
    original_by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for c in pending:
        original_by_key.setdefault((str(c["domain"]).lower(), c["path"], c["name"]), []).append(c)
    for entry in failed:
        try:
            cookie = _normalize_persisted(entry.get("cookie") if isinstance(entry, dict) else None)
        except (ValueError, TypeError, OverflowError) as exc:
            raise CookieQueueError("无法确认失败项，已保留待恢复文件") from exc
        bucket = original_by_key.get((str(cookie["domain"]).lower(), cookie["path"], cookie["name"]))
        if not bucket or cookie not in bucket:
            raise CookieQueueError("注入结果与待恢复项不一致，已保留原文件")
        bucket.remove(cookie)
    with pending_lock(base):
        if read_pending_session_cookies(base, strict=True) != pending:
            raise CookieQueueError("待恢复列表已发生变化，请刷新后重试")
        if failed:
            save_pending_session_cookies(base, [e["cookie"] for e in failed])
            record_pending_cookie_errors(base, failed)
        else:
            clear_pending_session_cookies(base)
    return applied, failed


def clear_pending_session_cookies(user_data_dir: str | Path) -> None:
    base = Path(user_data_dir)
    (base / PENDING_SESSION_FILENAME).unlink(missing_ok=True)
    clear_pending_cookie_errors(base)


def has_pending_session_cookies(user_data_dir: str | Path) -> bool:
    """Return True if an encrypted pending-cookie queue still awaits CDP injection (fail-closed)."""
    path = Path(user_data_dir) / PENDING_SESSION_FILENAME
    return path.exists() or path.is_symlink()


def _cookie_key_str(domain: str, path: str, name: str) -> str:
    return f"{domain}\t{path or '/'}\t{name}"


def read_pending_cookie_errors(user_data_dir: str | Path) -> dict[str, dict[str, Any]]:
    path = Path(user_data_dir) / PENDING_ERRORS_FILENAME
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_pending_cookie_errors(user_data_dir: str | Path, errors: dict[str, dict[str, Any]]) -> None:
    path = Path(user_data_dir) / PENDING_ERRORS_FILENAME
    if not errors:
        path.unlink(missing_ok=True)
        return
    Path(user_data_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
    secret_store._write_atomic_bytes(path, json.dumps(errors, ensure_ascii=False).encode("utf-8"))


def _prune_pending_cookie_errors(user_data_dir: str | Path, keep_keys: set[tuple[str, str, str]]) -> None:
    existing = read_pending_cookie_errors(user_data_dir)
    if not existing:
        return
    allowed = {_cookie_key_str(d, p, n) for d, p, n in keep_keys}
    pruned = {k: v for k, v in existing.items() if k in allowed}
    if len(pruned) != len(existing):
        _write_pending_cookie_errors(user_data_dir, pruned)


def clear_pending_cookie_errors(user_data_dir: str | Path) -> None:
    (Path(user_data_dir) / PENDING_ERRORS_FILENAME).unlink(missing_ok=True)


def record_pending_cookie_errors(user_data_dir: str | Path, failed_entries: Iterable[dict[str, Any]]) -> None:
    """Persist non-secret failure metadata (domain/path/name/reason/attempts) for rejected pending cookies."""
    existing = read_pending_cookie_errors(user_data_dir)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for entry in failed_entries:
        cookie = entry.get("cookie") if isinstance(entry, dict) else None
        if not isinstance(cookie, dict):
            continue
        domain = str(cookie.get("domain") or "")
        path = str(cookie.get("path") or "/")
        name = str(cookie.get("name") or "")
        if not domain or not name:
            continue
        key = _cookie_key_str(domain, path, name)
        prev = existing.get(key) if isinstance(existing.get(key), dict) else {}
        existing[key] = {
            "domain": domain,
            "path": path,
            "name": name,
            "reason": str(entry.get("reason") or "Chromium rejected cookie")[:240],
            "attempts": int(prev.get("attempts") or 0) + 1,
            "updated_at": now,
        }
    _write_pending_cookie_errors(user_data_dir, existing)


def list_pending_cookie_summaries(user_data_dir: str | Path) -> list[dict[str, Any]]:
    """Return redacted pending-cookie metadata (never exposing cookie values)."""
    items = read_pending_session_cookies(user_data_dir, strict=True)
    errors = read_pending_cookie_errors(user_data_dir)
    out: list[dict[str, Any]] = []
    for c in items:
        key = _cookie_key_str(c["domain"], c.get("path") or "/", c["name"])
        err = errors.get(key) if isinstance(errors.get(key), dict) else {}
        out.append(
            {
                "domain": c["domain"],
                "path": c.get("path") or "/",
                "name": c["name"],
                "secure": bool(c.get("secure")),
                "httpOnly": bool(c.get("httpOnly")),
                "sameSite": str(c.get("sameSite") or "unspecified"),
                "reason": str(err.get("reason") or ""),
                "attempts": int(err.get("attempts") or 0),
                "updated_at": str(err.get("updated_at") or ""),
            }
        )
    return out


def remove_pending_session_cookies(
    user_data_dir: str | Path,
    keys: Iterable[tuple[str, str, str]] | None = None,
) -> dict[str, int]:
    """Delete specified pending cookies (or all when ``keys is None``)."""
    base = Path(user_data_dir)
    if keys is None:
        had_file = has_pending_session_cookies(base)
        count = len(read_pending_session_cookies(base))
        clear_pending_session_cookies(base)
        return {"removed": count if count else (1 if had_file else 0), "remaining": 0}
    target_keys = {(str(d), str(p or "/"), str(n)) for d, p, n in keys}
    items = read_pending_session_cookies(base, strict=True)
    kept = [c for c in items if (c["domain"], c.get("path") or "/", c["name"]) not in target_keys]
    removed = len(items) - len(kept)
    remaining = save_pending_session_cookies(base, kept) if removed else len(kept)
    return {"removed": removed, "remaining": remaining}


def read_quarantined_cookies(
    user_data_dir: str | Path, *, key: bytes | None = None, strict: bool = False
) -> list[dict[str, Any]]:
    return _read_encrypted_list(
        user_data_dir, QUARANTINED_COOKIES_FILENAME, key=key, strict=strict, label="Cookie 隔离文件"
    )


def _save_quarantined_cookies(
    user_data_dir: str | Path, items: list[dict[str, Any]], *, key: bytes | None = None
) -> int:
    base = Path(user_data_dir)
    target = base / QUARANTINED_COOKIES_FILENAME
    if not items:
        target.unlink(missing_ok=True)
        return 0
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoded = secret_store.encrypt(json.dumps(items, ensure_ascii=False), key=key)
    assert encoded is not None
    secret_store._write_atomic_bytes(target, encoded.encode("utf-8"))
    return len(items)


def quarantine_pending_cookies(
    user_data_dir: str | Path,
    keys: Iterable[tuple[str, str, str]] | None = None,
) -> dict[str, int]:
    """Move selected (or all) pending cookies into encrypted quarantine to unblock snapshot saving."""
    base = Path(user_data_dir)
    items = read_pending_session_cookies(base, strict=True)
    errors = read_pending_cookie_errors(base)
    target_keys = {(str(d), str(p or "/"), str(n)) for d, p, n in keys} if keys is not None else None
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    moved: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for c in items:
        triple = (c["domain"], c.get("path") or "/", c["name"])
        if target_keys is None or triple in target_keys:
            err = errors.get(_cookie_key_str(*triple)) or {}
            moved.append(
                {
                    "cookie": c,
                    "reason": str(err.get("reason") or ""),
                    "quarantined_at": now,
                }
            )
        else:
            kept.append(c)

    existing_q = read_quarantined_cookies(base, strict=True)
    if moved:
        merged_q: dict[tuple[str, str, str], dict[str, Any]] = {}
        for entry in existing_q + moved:
            ck = entry.get("cookie") if isinstance(entry, dict) else None
            if isinstance(ck, dict) and ck.get("domain") and ck.get("name"):
                merged_q[(str(ck["domain"]), str(ck.get("path") or "/"), str(ck["name"]))] = entry
        q_total = _save_quarantined_cookies(base, list(merged_q.values()))
    else:
        q_total = len(existing_q)

    remaining = save_pending_session_cookies(base, kept) if moved else len(kept)
    return {"quarantined": len(moved), "remaining": remaining, "quarantined_total": q_total}


def list_quarantined_cookie_summaries(user_data_dir: str | Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in read_quarantined_cookies(user_data_dir, strict=True):
        ck = entry.get("cookie") if isinstance(entry, dict) else None
        if not isinstance(ck, dict):
            continue
        out.append(
            {
                "domain": str(ck.get("domain") or ""),
                "path": str(ck.get("path") or "/"),
                "name": str(ck.get("name") or ""),
                "reason": str(entry.get("reason") or ""),
                "quarantined_at": str(entry.get("quarantined_at") or ""),
            }
        )
    return out


def clear_quarantined_cookies(user_data_dir: str | Path) -> int:
    base = Path(user_data_dir)
    count = len(read_quarantined_cookies(base))
    (base / QUARANTINED_COOKIES_FILENAME).unlink(missing_ok=True)
    return count


def _native_storage_occupied(base: Path) -> bool:
    """Inspect both Chromium layouts in read-only mode, including opaque rows and WAL."""
    occupied = False
    try:
        for relative in CHROMIUM_COOKIE_DATABASES:
            path = base / relative
            companions = [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
            if any(p.is_symlink() for p in (base, base / "Default", path.parent, path, *companions)):
                raise CookieSnapshotError("Cookie 数据库路径异常，已停止补写")
            try:
                path.stat()
            except FileNotFoundError:
                if any(p.exists() for p in companions):
                    raise CookieSnapshotError("Cookie 数据库缺失但仍有日志，已停止补写")
                continue
            if not path.is_file() or any(p.exists() and not p.is_file() for p in companions):
                raise CookieSnapshotError("Cookie 数据库路径异常，已停止补写")
            uri = path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.3)) as conn:
                if conn.execute("SELECT 1 FROM cookies LIMIT 1").fetchone() is not None:
                    occupied = True
    except (OSError, sqlite3.Error) as exc:
        raise CookieSnapshotError("无法确认 Chromium Cookie 数据库是否为空，未写入任何数据") from exc
    return occupied


def cookie_import_state(
    user_data_dir: str | Path, expected: list[dict[str, Any]] | None = None,
) -> str:
    """Return empty, occupied or a verifiable partial write. Unreadable state always raises."""
    base = Path(user_data_dir)
    native = _native_storage_occupied(base)
    portable = _read_portable_chromium_cookies(base, strict=True)
    pending = read_pending_session_cookies(base, strict=True)
    quarantine = read_quarantined_cookies(base, strict=True)
    if native or quarantine:
        return "occupied"
    if not portable and not pending:
        return "empty"
    if expected:
        wanted = normalize_snapshot(expected)
        if ((not portable or normalize_snapshot(portable) == wanted)
                and (not pending or normalize_snapshot(pending) == wanted)):
            if not pending:
                return "missing_pending"
            if not portable:
                return "missing_portable"
            return "complete"
    return "occupied"


def has_stored_cookies(user_data_dir: str | Path) -> bool:
    return cookie_import_state(user_data_dir) != "empty"


def confirm_empty_after_exit(base: Path, started_at: str) -> None:
    """Only a clean exit and a freshly committed empty store can confirm a clear."""
    snapshot = base / CHROMIUM_PORTABLE_FILENAME
    if not snapshot.is_file() or snapshot.is_symlink() or (base / PENDING_SESSION_FILENAME).exists():
        return
    paths = (base / name for name in CHROMIUM_COOKIE_DATABASES)
    databases = [p for p in paths if p.exists()]
    if len(databases) != 1:
        return
    path = databases[0]
    if not path.is_file() or path.resolve() != path:
        return
    if path.stat().st_mtime <= max(snapshot.stat().st_mtime, datetime.fromisoformat(started_at).timestamp()):
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as conn:
        if conn.execute("SELECT 1 FROM cookies LIMIT 1").fetchone() is not None:
            return
        if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            return
    if _read_portable_chromium_cookies(base, strict=True):
        snapshot.unlink(missing_ok=True)


def read_chromium_cookies(user_data_dir: str | Path, domain: str = "", *, strict: bool = False) -> list[dict[str, Any]]:
    base = Path(user_data_dir)
    if strict and (not base.is_dir() or base.is_symlink()):
        raise CookieSnapshotError("源窗口目录缺失或异常，未覆盖目标窗口")
    merged: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for item in _read_portable_chromium_cookies(base, strict=strict):
        merged[(item["domain"], item["path"], item["name"], "")] = item
    pending_items = read_pending_session_cookies(base, strict=strict)
    pending_keys: set[tuple[str, str, str, str]] = set()
    for item in pending_items:
        pkey = (item["domain"], item["path"], item["name"], "")
        pending_keys.add(pkey)
        if not strict:
            merged.setdefault(pkey, item)
    portable_time = _unix_to_chromium_utc((base / CHROMIUM_PORTABLE_FILENAME).stat().st_mtime) if strict and merged else 0
    seen = set()
    has_db = False

    for candidate in (base / rel for rel in CHROMIUM_COOKIE_DATABASES):
        if strict:
            if (any(p.is_symlink() for p in (base, base / "Default", candidate.parent, candidate))
                    or (candidate.exists() and not candidate.is_file())):
                raise CookieSnapshotError("Cookie 数据库路径异常")
        if not candidate.is_file() or candidate.is_symlink():
            continue
        has_db = True
        uri = candidate.resolve().as_uri() + "?mode=ro"
        conn = None
        try:
            conn = sqlite3.connect(uri, uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT host_key, top_frame_site_key, has_cross_site_ancestor, name, value, "
                "encrypted_value, path, expires_utc, is_secure, is_httponly, has_expires, "
                "is_persistent, samesite, last_update_utc FROM cookies"
            ).fetchall()
            for row in rows:
                val = row["value"] or ""
                enc = row["encrypted_value"] or b""
                is_session = not row["has_expires"] or not row["is_persistent"]
                expires = -1 if is_session else _chromium_utc_to_unix(int(row["expires_utc"] or 0))
                top_site = row["top_frame_site_key"] or ""
                key = (row["host_key"], row["path"] or "/", row["name"], top_site)
                if strict:
                    # Native Chromium sessions routinely store third-party CHIPS
                    # partitioned cookies (Cloudflare/Stripe/YouTube embeds) as
                    # encrypted rows with a non-empty top_frame_site_key. Skip
                    # those native rows instead of blocking sync/backup, while
                    # still rejecting plaintext/imported scoped rows and
                    # duplicate unpartitioned keys.
                    if enc and not val and top_site:
                        continue
                    if top_site or (row["has_cross_site_ancestor"] and not enc) or key in seen:
                        raise CookieSnapshotError("含有当前格式无法完整表示的 Cookie，已暂停同步")
                    seen.add(key)
                if enc and not val:
                    # A name match alone is insufficient: the value may have
                    # changed after the last successful panel close.
                    if strict:
                        if is_session:
                            merged.pop(key, None)
                        elif (key not in merged or merged[key]["expires"] == -1
                              or int(row["last_update_utc"]) > portable_time):
                            raise CookieSnapshotError("浏览器有未确认的持久化更改，请重新打开窗口并从面板关闭后再同步")
                    continue
                item: dict[str, Any] = {
                    "name": row["name"],
                    "value": val,
                    "domain": row["host_key"],
                    "path": row["path"] or "/",
                    "expires": expires,
                    "secure": bool(row["is_secure"]),
                    "httpOnly": bool(row["is_httponly"]),
                    "sameSite": CHROMIUM_INT_TO_SAME_SITE.get(row["samesite"], "unspecified"),
                }
                if top_site:
                    item["partitionKey"] = top_site
                    item["isPartitionedAttributeSet"] = True
                elif row["has_cross_site_ancestor"]:
                    item["isPartitionedAttributeSet"] = True
                merged[key] = item
        except sqlite3.Error as exc:
            if strict:
                raise CookieSnapshotError("Cookie 数据库暂时无法读取，请检查后重试") from exc
            continue
        finally:
            if conn is not None:
                conn.close()

    if strict and has_db and any(
        key not in seen and key not in pending_keys and item["expires"] != -1
        for key, item in merged.items()
    ):
        raise CookieSnapshotError("便携快照与浏览器数据库不一致，请重新打开窗口并从面板关闭")
    if strict:
        for item in pending_items:
            if merged.get((item["domain"], item["path"], item["name"], "")) != item:
                raise CookieSnapshotError("待恢复的会话文件与窗口数据不一致，请检查后重试")
    needle = domain.lower().lstrip(".") if domain else ""
    items = [
        item
        for item in merged.values()
        if not needle or needle in item["domain"].lower()
    ]
    return sorted(items, key=lambda item: (item["domain"], item["name"], item["path"], item.get("partitionKey", "")))


def _row_to_cookie(row: sqlite3.Row) -> dict[str, Any] | None:
    val = row["value"] or ""
    if not val:
        return None
    is_session = not row["has_expires"] or not row["is_persistent"]
    expires = -1 if is_session else _chromium_utc_to_unix(int(row["expires_utc"] or 0))
    raw = {
        "name": row["name"],
        "value": val,
        "domain": row["host_key"],
        "path": row["path"] or "/",
        "expires": expires,
        "secure": bool(row["is_secure"]),
        "httpOnly": bool(row["is_httponly"]),
        "sameSite": CHROMIUM_INT_TO_SAME_SITE.get(row["samesite"], "unspecified"),
    }
    try:
        return _normalize_persisted(raw)
    except CookieImportError:
        return None


def _read_plaintext_rows_from_sqlite(db_path: Path) -> list[dict[str, Any]]:
    """Read unpartitioned legacy plaintext rows (``value != ''``) from a Chromium Cookies SQLite DB."""
    if not db_path.is_file() or db_path.is_symlink():
        return []
    conn = None
    try:
        try:
            conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        except sqlite3.Error:
            conn = sqlite3.connect(db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cookies'").fetchone() is None:
            return []
        rows = conn.execute(
            "SELECT host_key, name, value, path, expires_utc, is_secure, is_httponly, "
            "has_expires, is_persistent, samesite "
            "FROM cookies WHERE value != '' AND top_frame_site_key = ''"
        ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            parsed = _row_to_cookie(row)
            if parsed is not None:
                items.append(parsed)
        return items
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            conn.close()


def _has_plaintext_rows_fast(db_path: Path) -> bool:
    if not db_path.is_file() or db_path.is_symlink():
        return False
    conn = None
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cookies'").fetchone() is None:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM cookies WHERE value != '' AND top_frame_site_key = '' LIMIT 1"
            ).fetchone()
            is not None
        )
    except sqlite3.Error:
        # e.g. WAL file present without -shm; fall back to full check
        return Path(str(db_path) + "-wal").is_file()
    finally:
        if conn is not None:
            conn.close()


def _scrub_sqlite_file(
    db_path: Path,
    *,
    delete_all: bool = False,
    delete_keys: Iterable[tuple[str, str, str]] = (),
    ensure_schema: bool = False,
    scrub_all_plaintext: bool = True,
    scrub_partitioned_plaintext: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Maintain Chromium's v24 cookie SQLite container without ever storing plaintext cookie values.

    When rows are deleted, checkpoints any WAL, switches ``journal_mode=DELETE``, and
    runs ``VACUUM`` so deleted plaintext strings do not linger in SQLite free pages.
    """
    if not db_path.exists() and not ensure_schema:
        return [], 0
    if ensure_schema:
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Open normally so SQLite recovers/checkpoints any committed WAL frames first.
    conn = sqlite3.connect(db_path, timeout=10)
    extracted: list[dict[str, Any]] = []
    deleted = 0
    try:
        conn.row_factory = sqlite3.Row
        has_table = (
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cookies'").fetchone()
            is not None
        )
        if not has_table:
            if not ensure_schema:
                return [], 0
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.executescript(CHROMIUM_SCHEMA)
        if ensure_schema:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.executescript(CHROMIUM_SCHEMA)
        rows = conn.execute(
            "SELECT host_key, name, value, path, expires_utc, is_secure, is_httponly, "
            "has_expires, is_persistent, samesite "
            "FROM cookies WHERE value != '' AND top_frame_site_key = ''"
        ).fetchall()
        for row in rows:
            parsed = _row_to_cookie(row)
            if parsed is not None:
                extracted.append(parsed)

        keys = list(delete_keys)
        needs_write = ensure_schema or delete_all or bool(keys) or (scrub_all_plaintext and bool(rows))
        if scrub_partitioned_plaintext and not needs_write:
            needs_write = (
                conn.execute("SELECT 1 FROM cookies WHERE value != '' LIMIT 1").fetchone() is not None
            )
        if not needs_write:
            return extracted, 0

        conn.execute("BEGIN IMMEDIATE")
        if ensure_schema:
            for meta_key, meta_val in (
                ("mmap_status", "-1"),
                ("version", "24"),
                ("last_compatible_version", "24"),
            ):
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)",
                    (meta_key, meta_val),
                )
        if delete_all:
            deleted += conn.execute("DELETE FROM cookies").rowcount or 0
        else:
            for domain, path, name in keys:
                deleted += (
                    conn.execute(
                        "DELETE FROM cookies WHERE host_key=? AND path=? AND name=? AND top_frame_site_key=''",
                        (domain, path, name),
                    ).rowcount
                    or 0
                )
            if scrub_partitioned_plaintext:
                deleted += conn.execute("DELETE FROM cookies WHERE value != ''").rowcount or 0
            elif scrub_all_plaintext:
                deleted += (
                    conn.execute("DELETE FROM cookies WHERE value != '' AND top_frame_site_key = ''").rowcount
                    or 0
                )
        conn.commit()
        if deleted > 0:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("VACUUM")
        return extracted, deleted
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def scrub_cookie_db_copy(db_path: Path) -> tuple[list[dict[str, Any]], int]:
    """Scrub ALL plaintext cookie rows (``value != ''``) from a temporary backup SQLite copy.

    Returns ``(extracted_unpartitioned_cookies, deleted_row_count)`` after ``VACUUM``.
    """
    return _scrub_sqlite_file(
        db_path,
        delete_all=False,
        ensure_schema=False,
        scrub_all_plaintext=True,
        scrub_partitioned_plaintext=True,
    )


def scrub_plaintext_cookies(user_data_dir: str | Path) -> int:
    """Migrate any legacy plaintext SQLite cookies into Fernet-encrypted snapshots and wipe them via VACUUM.

    Fast-paths without mutating files or mtimes when no plaintext rows exist.
    Fail-closed: encrypts and persists the snapshots BEFORE deleting SQLite rows.
    """
    base = Path(user_data_dir)
    if not base.is_dir() or base.is_symlink():
        return 0
    candidates = [
        base / rel
        for rel in CHROMIUM_COOKIE_DATABASES
        if (base / rel).is_file() and not (base / rel).is_symlink()
    ]
    if not candidates or not any(_has_plaintext_rows_fast(c) for c in candidates):
        return 0

    extracted: list[dict[str, Any]] = []
    dirty_candidates: list[Path] = []
    for candidate in candidates:
        rows = _read_plaintext_rows_from_sqlite(candidate)
        if rows:
            extracted.extend(rows)
            dirty_candidates.append(candidate)
    if not extracted:
        return 0

    portable_by_key = {
        (c["domain"], c["path"], c["name"]): c for c in _read_portable_chromium_cookies(base, strict=True)
    }
    pending_by_key = {
        (c["domain"], c["path"], c["name"]): c for c in read_pending_session_cookies(base, strict=True)
    }
    for item in extracted:
        key = (item["domain"], item["path"], item["name"])
        portable_by_key[key] = item
        pending_by_key[key] = item

    # Fail-closed: persist encrypted snapshots first so master-key failure never drops cookies.
    save_portable_chromium_cookies(base, list(portable_by_key.values()))
    save_pending_session_cookies(base, list(pending_by_key.values()))

    removed = 0
    for candidate in dirty_candidates:
        _, count = _scrub_sqlite_file(candidate, ensure_schema=False, scrub_all_plaintext=True)
        removed += count
    return removed


def migrate_all_plaintext_cookies(
    profiles_dir: str | Path,
    *,
    is_running: Any | None = None,
) -> dict[str, int]:
    """Startup sweep: migrate and VACUUM-wipe legacy plaintext cookie DBs for all stopped profiles."""
    root = Path(profiles_dir)
    migrated_profiles = 0
    migrated_cookies = 0
    if not root.is_dir() or root.is_symlink():
        return {"profiles_migrated": 0, "cookies_migrated": 0}
    for entry in root.iterdir():
        if not entry.is_dir() or entry.is_symlink():
            continue
        if is_running is not None:
            try:
                if is_running(entry):
                    continue
            except Exception:  # noqa: BLE001
                continue
        try:
            count = scrub_plaintext_cookies(entry)
        except Exception:  # noqa: BLE001 - never let one locked/broken profile block startup
            continue
        if count > 0:
            migrated_profiles += 1
            migrated_cookies += count
    return {"profiles_migrated": migrated_profiles, "cookies_migrated": migrated_cookies}


def write_chromium_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    mode: str = "merge",
) -> dict[str, int | str]:
    base = Path(user_data_dir)
    items = [_normalize_persisted(raw) for raw in cookies]
    for item in items:
        if item.get("partitionKey") or item.get("isPartitionedAttributeSet") or item.get("originAttributes"):
            raise CookieImportError("此批 Cookie 含有分区、容器或第一方限制，暂不支持导入或复制")
    replace_all = mode == "replace"
    db_path = chromium_cookies_path(base)

    if replace_all:
        dedup = {(c["domain"], c["path"], c["name"]): c for c in items}
        portable = list(dedup.values())
        pending = list(dedup.values())
    else:
        by_key = {(c["domain"], c["path"], c["name"]): c for c in _read_portable_chromium_cookies(base, strict=True)}
        pending_by_key = {(c["domain"], c["path"], c["name"]): c for c in read_pending_session_cookies(base, strict=True)}
        for candidate in (base / rel for rel in CHROMIUM_COOKIE_DATABASES):
            if candidate.is_file() and not candidate.is_symlink():
                for legacy_item in _read_plaintext_rows_from_sqlite(candidate):
                    lkey = (legacy_item["domain"], legacy_item["path"], legacy_item["name"])
                    by_key.setdefault(lkey, legacy_item)
                    pending_by_key.setdefault(lkey, legacy_item)
        for c in items:
            key = (c["domain"], c["path"], c["name"])
            by_key[key] = c
            pending_by_key[key] = c
        portable = list(by_key.values())
        pending = list(pending_by_key.values())

    # Encrypt payloads in memory FIRST (fail-closed) before touching SQLite or snapshots.
    portable_encoded = (
        secret_store.encrypt(json.dumps(portable, ensure_ascii=False))
        if portable
        else None
    )
    pending_encoded = (
        secret_store.encrypt(json.dumps(pending, ensure_ascii=False))
        if pending
        else None
    )

    # Maintain an empty/scrubbed v24 SQLite container with ZERO plaintext cookie rows.
    incoming_keys = [(c["domain"], c["path"], c["name"]) for c in items]
    _scrub_sqlite_file(
        db_path,
        delete_all=replace_all,
        delete_keys=() if replace_all else incoming_keys,
        ensure_schema=True,
        scrub_all_plaintext=True,
    )
    if replace_all and db_path.parent.name == "Network":
        # An older database can coexist after an upgrade. Never discard it
        # before the replacement transaction succeeds.
        legacy = base / "Default" / "Cookies"
        for suffix in ("", "-journal", "-shm", "-wal"):
            Path(str(legacy) + suffix).unlink(missing_ok=True)
    elif not replace_all:
        other = (
            (base / "Default" / "Cookies")
            if db_path.parent.name == "Network"
            else (base / "Default" / "Network" / "Cookies")
        )
        if other.is_file() and not other.is_symlink():
            _scrub_sqlite_file(
                other,
                delete_keys=incoming_keys,
                ensure_schema=False,
                scrub_all_plaintext=True,
            )

    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    portable_target = base / CHROMIUM_PORTABLE_FILENAME
    if portable_encoded is None:
        portable_target.unlink(missing_ok=True)
    else:
        secret_store._write_atomic_bytes(portable_target, portable_encoded.encode("utf-8"))

    pending_target = base / PENDING_SESSION_FILENAME
    if pending_encoded is None:
        pending_target.unlink(missing_ok=True)
    else:
        secret_store._write_atomic_bytes(pending_target, pending_encoded.encode("utf-8"))

    return {"applied": len(items), "mode": mode}


def read_cookies(
    user_data_dir: str | Path, domain: str = "", *, engine: str = "chromium", strict: bool = False
) -> list[dict[str, Any]]:
    return read_chromium_cookies(user_data_dir, domain, strict=strict)


def write_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    mode: str = "merge",
    *,
    engine: str = "chromium",
) -> dict[str, int | str]:
    return write_chromium_cookies(user_data_dir, cookies, mode=mode)


def hydrate_portable_chromium_cookies(
    user_data_dir: str | Path, *, backup_key: bytes | None = None
) -> int:
    """Re-encrypt portable & pending Chromium cookies after backup restore with the
    destination master key and queue them for CDP injection on launch — never
    writing plaintext cookie values into SQLite. Also scrubs any legacy plaintext
    rows from pre-#25 backups.
    """
    base = Path(user_data_dir)
    pending_path = base / PENDING_SESSION_FILENAME
    portable_path = base / CHROMIUM_PORTABLE_FILENAME

    pending_items: list[dict[str, Any]] = []
    if pending_path.is_file() and not pending_path.is_symlink():
        pending_items = read_pending_session_cookies(base, key=backup_key, strict=True)

    portable_items: list[dict[str, Any]] = []
    if portable_path.is_file() and not portable_path.is_symlink():
        portable_items = _read_portable_chromium_cookies(base, key=backup_key, strict=True)

    legacy_plaintext: list[dict[str, Any]] = []
    for candidate in (base / rel for rel in CHROMIUM_COOKIE_DATABASES):
        if candidate.is_file() and not candidate.is_symlink():
            legacy_plaintext.extend(_read_plaintext_rows_from_sqlite(candidate))

    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in portable_items:
        by_key[(item["domain"], item["path"], item["name"])] = item
    for item in legacy_plaintext:
        by_key[(item["domain"], item["path"], item["name"])] = item

    pending_by_key: dict[tuple[str, str, str], dict[str, Any]] = dict(by_key)
    for item in pending_items:
        key = (item["domain"], item["path"], item["name"])
        pending_by_key[key] = item
        by_key.setdefault(key, item)

    merged_portable = list(by_key.values())
    merged_pending = list(pending_by_key.values())

    if merged_portable:
        save_portable_chromium_cookies(base, merged_portable)
    elif portable_path.exists():
        portable_path.unlink(missing_ok=True)

    if merged_pending:
        save_pending_session_cookies(base, merged_pending)
    elif pending_path.exists():
        pending_path.unlink(missing_ok=True)

    delete_keys = list(by_key.keys())
    for candidate in (base / rel for rel in CHROMIUM_COOKIE_DATABASES):
        if candidate.is_file() and not candidate.is_symlink():
            _scrub_sqlite_file(
                candidate,
                delete_keys=delete_keys,
                ensure_schema=False,
                scrub_all_plaintext=True,
            )

    return len(merged_portable)
