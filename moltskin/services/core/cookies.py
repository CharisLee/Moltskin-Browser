"""Moltskin Chromium 环境 Cookie 的读写与跨平台便携迁移。

Cookie 写入 ``Default/Network/Cookies``（v24 明文迁移兼容格式）并同步加密保存
``moltskin-portable-cookies.enc`` 便携快照，实现跨机器备份恢复与环境间复制。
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
import time
from typing import Any

from . import secret_store

CHROMIUM_PORTABLE_FILENAME = "moltskin-portable-cookies.enc"
PENDING_SESSION_FILENAME = "moltskin-pending-session-cookies.enc"
CHROMIUM_COOKIE_DATABASES = ("Default/Network/Cookies", "Default/Cookies")
CHROMIUM_COOKIE_FILES = (
    CHROMIUM_PORTABLE_FILENAME, PENDING_SESSION_FILENAME,
    *(path + suffix for path in CHROMIUM_COOKIE_DATABASES for suffix in ("", "-journal", "-wal", "-shm")),
)
CHROMIUM_EPOCH_DELTA = 11644473600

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


def normalize_snapshot(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare portable values at Chromium's persisted timestamp precision."""
    result = [_normalize(item) for item in items]
    for item in result:
        if item["expires"] > 0:
            item["expires"] = _chromium_utc_to_unix(_unix_to_chromium_utc(item["expires"]))
    return sorted(result, key=lambda item: (item["domain"], item["name"], item["path"]))


def save_portable_chromium_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    *,
    key: bytes | None = None,
) -> int:
    base = Path(user_data_dir)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    normalized = [_normalize(raw) for raw in cookies]
    target = base / CHROMIUM_PORTABLE_FILENAME
    if not normalized:
        target.unlink(missing_ok=True)
        return 0
    encoded = secret_store.encrypt(json.dumps(normalized, ensure_ascii=False), key=key)
    assert encoded is not None
    secret_store._write_atomic_bytes(target, encoded.encode("utf-8"))
    return len(normalized)


def _read_portable_chromium_cookies(
    user_data_dir: str | Path, *, key: bytes | None = None, strict: bool = False
) -> list[dict[str, Any]]:
    path = Path(user_data_dir) / CHROMIUM_PORTABLE_FILENAME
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
        return [_normalize(item) for item in parsed]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        if strict:
            raise CookieSnapshotError("便携快照不可读或已损坏，请检查本机密钥和数据目录") from exc
        return []


def save_pending_session_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    *,
    key: bytes | None = None,
) -> int:
    base = Path(user_data_dir)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    session_items: list[dict[str, Any]] = []
    for raw in cookies:
        try:
            norm = _normalize(raw)
        except CookieImportError:
            continue
        if norm["expires"] == -1:
            session_items.append(norm)
    target = base / PENDING_SESSION_FILENAME
    if not session_items:
        target.unlink(missing_ok=True)
        return 0
    encoded = secret_store.encrypt(json.dumps(session_items, ensure_ascii=False), key=key)
    assert encoded is not None
    secret_store._write_atomic_bytes(target, encoded.encode("utf-8"))
    return len(session_items)


def read_pending_session_cookies(
    user_data_dir: str | Path, *, key: bytes | None = None, strict: bool = False
) -> list[dict[str, Any]]:
    path = Path(user_data_dir) / PENDING_SESSION_FILENAME
    try:
        if path.is_symlink():
            raise ValueError
        try:
            encoded = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return []
        if strict and not secret_store.is_encrypted(encoded):
            raise ValueError
        parsed = json.loads(secret_store.decrypt(encoded, key=key) or "")
        if not isinstance(parsed, list):
            raise ValueError
        items = [_normalize(item) for item in parsed]
        if strict and any(c["expires"] != -1 for c in items):
            raise ValueError
        return [c for c in items if c["expires"] == -1]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        if strict:
            raise CookieSnapshotError("待恢复的会话文件不可读或已损坏，请检查后重试") from exc
        return []


def clear_pending_session_cookies(user_data_dir: str | Path) -> None:
    (Path(user_data_dir) / PENDING_SESSION_FILENAME).unlink(missing_ok=True)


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

    if strict and has_db and any(key not in seen and item["expires"] != -1 for key, item in merged.items()):
        raise CookieSnapshotError("便携快照与浏览器数据库不一致，请重新打开窗口并从面板关闭")
    if strict:
        for item in read_pending_session_cookies(base, strict=True):
            if merged.get((item["domain"], item["path"], item["name"], "")) != item:
                raise CookieSnapshotError("待恢复的会话文件与窗口数据不一致，请检查后重试")
    needle = domain.lower().lstrip(".") if domain else ""
    items = [
        item
        for item in merged.values()
        if not needle or needle in item["domain"].lower()
    ]
    return sorted(items, key=lambda item: (item["domain"], item["name"], item["path"], item.get("partitionKey", "")))


def _write_chromium_sqlite(
    db_path: Path, items: list[dict[str, Any]], *, replace_all: bool
) -> None:
    db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Let SQLite recover or checkpoint the WAL. Removing it before opening
    # the database can discard the last committed transaction.
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.executescript(CHROMIUM_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        for meta_key, meta_val in (
            ("mmap_status", "-1"),
            ("version", "24"),
            ("last_compatible_version", "24"),
        ):
            conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)",
                (meta_key, meta_val),
            )
        if replace_all:
            conn.execute("DELETE FROM cookies")
        now_utc = _chromium_now_utc()
        for cookie in items:
            conn.execute(
                "DELETE FROM cookies WHERE host_key=? AND path=? AND name=? AND top_frame_site_key=''",
                (cookie["domain"], cookie["path"], cookie["name"]),
            )
            is_persistent = 1 if cookie["expires"] != -1 else 0
            expires_utc = _unix_to_chromium_utc(cookie["expires"]) if is_persistent else 0
            source_scheme = 2 if cookie["secure"] else 1
            source_port = 443 if cookie["secure"] else 80
            conn.execute(
                "INSERT INTO cookies ("
                "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
                "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
                "is_persistent, priority, samesite, source_scheme, source_port, "
                "last_update_utc, source_type, has_cross_site_ancestor"
                ") VALUES (?, ?, '', ?, ?, X'', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, 1, 0)",
                (
                    now_utc,
                    cookie["domain"],
                    cookie["name"],
                    cookie["value"],
                    cookie["path"],
                    expires_utc,
                    int(cookie["secure"]),
                    int(cookie["httpOnly"]),
                    now_utc,
                    is_persistent,
                    is_persistent,
                    CHROMIUM_SAME_SITE_TO_INT[cookie["sameSite"]],
                    source_scheme,
                    source_port,
                    now_utc,
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def write_chromium_cookies(
    user_data_dir: str | Path,
    cookies: Iterable[dict[str, Any]],
    mode: str = "merge",
) -> dict[str, int | str]:
    base = Path(user_data_dir)
    items = [_normalize(raw) for raw in cookies]
    for item in items:
        if item.get("partitionKey") or item.get("isPartitionedAttributeSet") or item.get("originAttributes"):
            raise CookieImportError("此批 Cookie 含有分区、容器或第一方限制，暂不支持导入或复制")
    replace_all = mode == "replace"
    db_path = chromium_cookies_path(base)
    _write_chromium_sqlite(db_path, items, replace_all=replace_all)
    if replace_all and db_path.parent.name == "Network":
        # An older database can coexist after an upgrade. Never discard it
        # before the replacement transaction succeeds.
        legacy = base / "Default" / "Cookies"
        for suffix in ("", "-journal", "-shm", "-wal"):
            Path(str(legacy) + suffix).unlink(missing_ok=True)

    if replace_all:
        portable = items
        pending = [c for c in items if c["expires"] == -1]
    else:
        by_key = {(c["domain"], c["path"], c["name"]): c for c in _read_portable_chromium_cookies(base)}
        pending_by_key = {(c["domain"], c["path"], c["name"]): c for c in read_pending_session_cookies(base)}
        for c in items:
            key = (c["domain"], c["path"], c["name"])
            by_key[key] = c
            if c["expires"] == -1:
                pending_by_key[key] = c
            else:
                pending_by_key.pop(key, None)
        portable = list(by_key.values())
        pending = list(pending_by_key.values())
    save_portable_chromium_cookies(base, portable)
    save_pending_session_cookies(base, pending)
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
    """Re-encrypt portable Chromium cookies after backup restore and materialize
    plaintext v24 SQLite rows so cross-machine restores work without the source
    machine's OS Keychain/DPAPI secret.
    """
    base = Path(user_data_dir)
    pending_path = base / PENDING_SESSION_FILENAME
    if pending_path.is_file() and not pending_path.is_symlink():
        pending_items = read_pending_session_cookies(base, key=backup_key, strict=True)
        save_pending_session_cookies(base, pending_items)
    portable_path = base / CHROMIUM_PORTABLE_FILENAME
    if not portable_path.is_file() or portable_path.is_symlink():
        return 0
    items = _read_portable_chromium_cookies(base, key=backup_key, strict=True)
    if not items:
        return 0
    save_portable_chromium_cookies(base, items)
    db_path = chromium_cookies_path(base)
    _write_chromium_sqlite(db_path, items, replace_all=False)
    return len(items)
