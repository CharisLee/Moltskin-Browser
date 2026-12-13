"""Zero-dependency team sync storage backends: S3-compatible (SigV4), WebDAV, and Shared Folder.

Features:
- Persistent HTTP connection pooling (reuses TCP/TLS sessions across batch sync operations)
- Bounded automatic retries with exponential backoff on transient network / 429 / 5xx errors
- Structured S3 XML error parsing (AccessDenied, NoSuchBucket, SignatureDoesNotMatch, etc.)
- XXE / DOCTYPE rejection on all remote XML responses
- Symlink-escape & path-traversal guards on local shared folders
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
import posixpath
import random
import re
import threading
import time
import uuid
from abc import ABC, abstractmethod
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse
from xml.etree import ElementTree as ET

import httpx

from moltskin._platforms import locks

_TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
_MAX_RETRIES = 3
_S3_ERROR_HINTS = {
    "AccessDenied": "存储桶访问被拒绝，请检查 Access Key 读写权限",
    "InvalidAccessKeyId": "Access Key ID 无效或不存在",
    "SignatureDoesNotMatch": "签名校验失败，请检查 Secret Access Key、Region 或 Path-Style 设置",
    "NoSuchBucket": "指定的存储桶（Bucket）不存在，请先在云端创建",
    "PermanentRedirect": "存储桶区域或 Endpoint 不匹配，请核对 Endpoint 与 Region",
    "AuthorizationHeaderMalformed": "Region 参数与存储桶所在区域不匹配",
}


class SyncStorageError(RuntimeError):
    """Raised when a remote or shared sync storage operation fails."""


class _ConditionalUnsupported(SyncStorageError):
    """The endpoint demonstrably does not implement this conditional operation."""


class _DavLockUnavailable(SyncStorageError):
    """The WebDAV server explicitly rejected a short lock with a transient error."""


_RELEASED_LEASE = re.compile(rb'\{"released":true,"id":"[0-9a-f]{32}"\}')


@dataclass(frozen=True)
class Snapshot:
    """Object and validator from one read. None denotes absence, never an empty file."""

    data: bytes | None
    etag: str = ""
    server_date: dt.datetime | None = None

    def lease_is_absent_or_released(self) -> bool:
        """Recognize only our exact release format, never malformed lock data."""
        return self.data is None or _RELEASED_LEASE.fullmatch(self.data) is not None

    def strong_etag(self) -> str:
        tag = self.etag
        if len(tag) < 2 or not tag.startswith('"') or not tag.endswith('"') or '"' in tag[1:-1]:
            raise _ConditionalUnsupported("团队存储未提供强 ETag，无法安全更新占用锁或同步版本")
        return tag


def _clean_rel_key(key: str) -> str:
    raw = str(key or "").replace("\\", "/").strip("/")
    if not raw:
        raise SyncStorageError("存储对象路径不能为空")
    parts = [p for p in raw.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise SyncStorageError("存储对象路径包含非法目录穿越段")
    return "/".join(parts)


def _clean_prefix(prefix: str) -> str:
    raw = str(prefix or "").replace("\\", "/").strip("/")
    if not raw:
        return ""
    parts = [p for p in raw.split("/") if p and p not in (".", "..")]
    return "/".join(parts)


def _validate_http_url(url: str, label: str) -> str:
    clean = str(url or "").strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SyncStorageError(f"{label} 必须是有效的 http:// 或 https:// 地址")
    return clean


def _safe_xml_parse(raw: bytes, context_label: str) -> ET.Element:
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise SyncStorageError(f"{context_label} 包含不安全的 XML 实体声明，已拒绝解析")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SyncStorageError(f"{context_label} 响应 XML 无效：{exc}") from exc


def _parse_s3_error(resp: httpx.Response, action: str) -> str:
    code = ""
    msg = ""
    if resp.content and b"<" in resp.content[:256]:
        try:
            root = _safe_xml_parse(resp.content, "S3 错误响应")
            for el in root.iter():
                if el.tag.endswith("}Code") or el.tag == "Code":
                    code = (el.text or "").strip()
                elif el.tag.endswith("}Message") or el.tag == "Message":
                    msg = (el.text or "").strip()
        except SyncStorageError:
            pass
    hint = _S3_ERROR_HINTS.get(code)
    if hint:
        return f"S3 {action}失败：{hint}（{code}，HTTP {resp.status_code}）"
    if code or msg:
        detail = f"{code}: {msg}" if (code and msg) else (code or msg)
        return f"S3 {action}失败（HTTP {resp.status_code}）：{detail[:160]}"
    return f"S3 {action}失败（HTTP {resp.status_code}）"


def _request_with_retry(fn, label: str) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = fn()
            if resp.status_code in _TRANSIENT_HTTP_STATUS and attempt + 1 < _MAX_RETRIES:
                time.sleep(0.25 * (2**attempt))
                continue
            return resp
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt + 1 < _MAX_RETRIES:
                time.sleep(0.25 * (2**attempt))
                continue
    raise SyncStorageError(f"{label}网络请求失败：{last_exc}") from last_exc


class SyncStorageBackend(ABC):
    """Minimal object-store abstraction shared by Local Folder, WebDAV, and S3 SigV4."""

    def close(self) -> None:
        return None

    def __enter__(self) -> SyncStorageBackend:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    @abstractmethod
    def get_bytes(self, key: str) -> bytes | None:
        """Return object bytes or None if the object does not exist (404)."""

    @abstractmethod
    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
        """Create or overwrite an object."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Delete an object if it exists (idempotent on 404)."""

    @abstractmethod
    def list_keys(self, prefix: str = "") -> list[str]:
        """Return relative object keys beneath ``prefix``."""

    def read_versioned(self, key: str) -> Snapshot:
        return Snapshot(self.get_bytes(key))

    def compare_and_swap(
        self, key: str, previous: Snapshot, data: bytes | None, *, content_type: str = "application/octet-stream"
    ) -> bool:
        """Atomically create, replace or delete a small object, or return False on a lost race."""
        raise SyncStorageError("此存储不支持团队同步所需的条件写入")

    def check_conditions(self, *, refresh: bool = False) -> None:
        """Verify support for conditional writes before relying on a remote store."""

    def test_connection(self) -> dict[str, Any]:
        """Verify read/write/delete connectivity using a temporary probe object."""
        probe_key = f".moltskin-probe-{uuid.uuid4().hex[:10]}.tmp"
        payload = b"moltskin-sync-ok"
        try:
            self.put_bytes(probe_key, payload, content_type="text/plain")
            got = self.get_bytes(probe_key)
            if got != payload:
                raise SyncStorageError("读写校验不一致，请检查存储权限或网络代理")
        finally:
            try:
                self.delete(probe_key)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True}


# ---------------------------------------------------------------------------
# 1. Shared Local Folder / SMB / iCloud / OneDrive / Syncthing directory
# ---------------------------------------------------------------------------


class LocalFolderStorage(SyncStorageBackend):
    def __init__(self, root_dir: str | Path, *, prefix: str = ""):
        raw = str(root_dir or "").strip()
        if not raw:
            raise SyncStorageError("请填写共享同步目录路径")
        base = Path(raw).expanduser().resolve()
        sub = _clean_prefix(prefix)
        self.root = (base / sub).resolve() if sub else base
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SyncStorageError(f"无法访问或创建同步目录（{self.root}）：{exc}") from exc

    def _resolve_path(self, key: str) -> Path:
        rel = _clean_rel_key(key)
        raw_target = self.root / rel
        # Guard against symlinks inside the sync directory redirecting outside self.root
        cur = self.root
        for part in Path(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                raise SyncStorageError("同步目录内存在符号链接，已拒绝访问以防路径穿越")
        target = raw_target.resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise SyncStorageError("目标路径超出同步目录边界") from exc
        return target

    def get_bytes(self, key: str) -> bytes | None:
        path = self._resolve_path(key)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise SyncStorageError(f"读取同步文件失败：{exc}") from exc

    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
        path = self._resolve_path(key)
        tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("xb") as f:
                f.write(data)
            os.replace(tmp, path)
        except OSError as exc:
            if not isinstance(exc, FileExistsError):
                with suppress(OSError):
                    tmp.unlink(missing_ok=True)
            raise SyncStorageError(f"写入同步文件失败：{exc}") from exc

    def check_conditions(self, *, refresh: bool = False) -> None:
        if not refresh:
            return
        # A local probe can reject a filesystem that ignores advisory locks.
        # It cannot prove two machines are using the very same mount.
        probe = self._resolve_path(f".moltskin-probe-{uuid.uuid4().hex}.tmp")
        try:
            with probe.open("xb") as owner, locks.exclusive(owner, blocking=False):
                with probe.open("a+b") as other:
                    try:
                        with locks.exclusive(other, blocking=False):
                            raise SyncStorageError("此共享目录未能阻止重复加锁，请使用支持文件锁的共享存储")
                    except BlockingIOError:
                        return
        except OSError as exc:
            raise SyncStorageError(f"共享目录文件锁测试失败：{exc}") from exc
        finally:
            with suppress(OSError):
                probe.unlink()

    def compare_and_swap(
        self, key: str, previous: Snapshot, data: bytes | None, *, content_type: str = "application/octet-stream"
    ) -> bool:
        # Keep a stable inode: locking the object itself would lose exclusion
        # on os.replace(). Never unlink the sidecar while other clients can wait.
        rel = _clean_rel_key(key)
        guard = self._resolve_path(posixpath.join(posixpath.dirname(rel), f".{posixpath.basename(rel)}.guard"))
        try:
            guard.parent.mkdir(parents=True, exist_ok=True)
            with guard.open("a+b") as handle:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        locks.acquire(handle, blocking=False)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise SyncStorageError("共享目录文件锁等待超时，请稍后重试") from None
                        time.sleep(0.01)
                try:
                    if self.get_bytes(key) != previous.data:
                        return False
                    if data is None:
                        self.delete(key)
                    else:
                        self.put_bytes(key, data, content_type=content_type)
                    return True
                finally:
                    locks.release(handle)
        except OSError as exc:
            raise SyncStorageError(f"共享目录无法取得文件锁：{exc}") from exc

    def delete(self, key: str) -> None:
        path = self._resolve_path(key)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise SyncStorageError(f"删除同步文件失败：{exc}") from exc

    def list_keys(self, prefix: str = "") -> list[str]:
        clean = _clean_prefix(prefix)
        start = (self.root / clean).resolve() if clean else self.root
        if not start.exists():
            return []
        try:
            start.relative_to(self.root)
        except ValueError:
            return []
        keys: list[str] = []
        for entry in start.rglob("*"):
            if entry.is_symlink() or not entry.is_file() or entry.name.startswith("."):
                continue
            rel = entry.relative_to(self.root).as_posix()
            keys.append(rel)
        return sorted(keys)


def _use_http_environment(url: str) -> bool:
    parsed = urlparse(url)
    return not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"})


class _ConditionalHTTPStorage(SyncStorageBackend):
    """Shared WebDAV/S3 strong-ETag protocol. A read-back alone cannot grant a lease."""

    _checked_until: dict[tuple, tuple[float, str]] = {}
    _checks_lock = threading.Lock()
    _checking: dict[tuple, Future[str]] = {}

    @abstractmethod
    def _object_request(
        self, method: str, key: str, data: bytes = b"", content_type: str | None = None,
        condition: tuple[str, str] | None = None,
    ) -> httpx.Response:
        """Return the response, including precondition failures."""

    @abstractmethod
    def _store_identity(self) -> tuple:
        """Identify the server and namespace, without retaining credentials."""

    def read_versioned(self, key: str) -> Snapshot:
        resp = self._object_request("GET", key)
        if resp.status_code not in (200, 404):
            raise SyncStorageError(f"读取团队存储失败（HTTP {resp.status_code}）")
        # Use the same clock for both lease holders, even on a 404 before
        # the initial creation. Some storage gateways omit Date entirely.
        server_date = None
        if resp.headers.get("Date"):
            with suppress(ValueError, TypeError, OverflowError):
                parsed = parsedate_to_datetime(resp.headers["Date"])
                if parsed.tzinfo:
                    server_date = parsed.astimezone(dt.timezone.utc)
        if resp.status_code == 404:
            return Snapshot(None, server_date=server_date)
        return Snapshot(resp.content, resp.headers.get("ETag", "").strip(), server_date)

    def get_bytes(self, key: str) -> bytes | None:
        return self.read_versioned(key).data

    def _conditional_request(self, key: str, previous: Snapshot, data: bytes | None, content_type: str) -> bool:
        if previous.data is None:
            if data is None:
                return False
            condition = ("If-None-Match", "*")
        else:
            condition = ("If-Match", previous.strong_etag())
        if data is None:
            resp = self._object_request("DELETE", key, condition=condition)
        else:
            resp = self._object_request("PUT", key, data, content_type, condition)
        if resp.status_code in (409, 412) or (previous.data is not None and resp.status_code == 404):
            return False
        if resp.status_code in (400, 405, 501):
            raise _ConditionalUnsupported(f"团队存储不支持 {condition[0]} 条件操作（HTTP {resp.status_code}）")
        if resp.status_code not in (200, 201, 204):
            raise SyncStorageError(f"团队存储条件更新失败（HTTP {resp.status_code}）")
        return True

    def check_conditions(self, *, refresh: bool = False) -> None:
        self._protocol(refresh=refresh)

    def _protocol(self, *, refresh: bool = False) -> str:
        namespace = self._store_identity()
        # Share a single in-flight probe per namespace, including its failure.
        # Never hold the cache mutex during a network request.
        with self._checks_lock:
            cached = self._checked_until.get(namespace)
            if not refresh and cached and cached[0] > time.monotonic():
                return cached[1]
            self._checked_until.pop(namespace, None)
            pending = self._checking.get(namespace)
            if pending is None:
                self._checking[namespace] = own = Future()
        if pending is not None:
            return pending.result()
        try:
            protocol = self._probe_protocol()
        except BaseException as exc:
            with self._checks_lock:
                self._checking.pop(namespace)
                own.set_exception(exc)
            raise
        with self._checks_lock:
            self._checked_until[namespace] = (time.monotonic() + 600, protocol)
            self._checking.pop(namespace)
            own.set_result(protocol)
        return protocol

    def _probe_protocol(self) -> str:
        # Some compatible services silently ignore If-Match. Probe on a private
        # disposable object, never by attempting an invalid write on a real lock.
        key = f"locks/.moltskin-probe-{uuid.uuid4().hex}.tmp"
        unsupported = "团队存储未正确执行条件创建或替换，无法保证窗口独占。请检查 ETag 和条件请求支持。"
        cleaned = False
        try:
            def write(old: Snapshot, data: bytes | None) -> bool:
                return self._conditional_request(key, old, data, "application/octet-stream")

            if not write(Snapshot(None), b"first") or write(Snapshot(None), b"duplicate"):
                raise _ConditionalUnsupported(unsupported)
            first = self.read_versioned(key)
            if first.data != b"first":
                raise SyncStorageError("团队存储条件创建后读取不一致")
            if not write(first, b"other") or write(first, b"stale"):
                raise _ConditionalUnsupported(unsupported)
            second = self.read_versioned(key)
            if second.data != b"other":
                raise SyncStorageError("团队存储条件替换后读取不一致")
            if second.strong_etag() == first.etag:
                raise _ConditionalUnsupported(unsupported)
            # Only after both PUT conditions have been verified may clients
            # use a release marker instead of a conditional DELETE.
            try:
                if write(first, None) or not write(second, None):
                    return "etag-put"
            except _ConditionalUnsupported:
                return "etag-put"
            cleaned = self.get_bytes(key) is None
            return "etag" if cleaned else "etag-put"
        finally:
            # This random private probe is the only object we can safely
            # clean up without a validator, even on a PUT-only backend.
            if not cleaned:
                with suppress(SyncStorageError):
                    self.delete(key)

    def compare_and_swap(
        self, key: str, previous: Snapshot, data: bytes | None, *, content_type: str = "application/octet-stream"
    ) -> bool:
        return self._etag_swap(self._protocol(), key, previous, data, content_type)

    def _etag_swap(self, protocol: str, key: str, previous: Snapshot, data: bytes | None, content_type: str) -> bool:
        if protocol == "etag-put" and data is None:
            if not key.startswith("locks/") or not key.endswith(".lock") or previous.data is None:
                raise SyncStorageError("此存储不支持安全的条件删除")
            # Unique values prevent a subsequent release from recreating the
            # same content-derived ETag and admitting a delayed claimant.
            data = b'{"released":true,"id":"' + uuid.uuid4().hex.encode("ascii") + b'"}'
            content_type = "application/json"
        return self._conditional_request(key, previous, data, content_type)


# ---------------------------------------------------------------------------
# 2. WebDAV (Synology NAS, fnOS, Nextcloud, OwnCloud, Jianguoyun, Alist)
# ---------------------------------------------------------------------------


class WebDAVStorage(_ConditionalHTTPStorage):
    _DAV_LOCK_SECONDS = 4  # Only protects one small-object CAS, never a browser session.

    def __init__(
        self,
        base_url: str,
        *,
        username: str = "",
        password: str = "",
        prefix: str = "",
        timeout: float = 20.0,
    ):
        self.base_url = _validate_http_url(base_url, "WebDAV 地址")
        self.prefix = _clean_prefix(prefix)
        self.auth = (username, password) if (username or password) else None
        self.timeout = timeout
        self._client = httpx.Client(
            auth=self.auth,
            timeout=timeout,
            trust_env=_use_http_environment(self.base_url),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=6),
        )
        self._known_dirs: set[str] = set()
        self._dir_lock = threading.Lock()

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass

    def _full_url(self, rel_key: str, *, trailing_slash: bool = False) -> str:
        rel = _clean_rel_key(rel_key) if rel_key else ""
        joined = "/".join(p for p in (self.prefix, rel) if p)
        encoded = "/".join(quote(seg, safe="") for seg in joined.split("/")) if joined else ""
        url = f"{self.base_url}/{encoded}" if encoded else self.base_url
        if trailing_slash and not url.endswith("/"):
            url += "/"
        return url

    def _ensure_dirs(self, rel_key: str) -> None:
        joined = "/".join(p for p in (self.prefix, _clean_rel_key(rel_key)) if p)
        parts = joined.split("/")[:-1]
        cur: list[str] = []
        for seg in parts:
            cur.append(quote(seg, safe=""))
            dir_key = "/".join(cur)
            with self._dir_lock:
                if dir_key in self._known_dirs:
                    continue
            dir_url = f"{self.base_url}/{dir_key}/"
            resp = _request_with_retry(lambda u=dir_url: self._client.request("MKCOL", u), "WebDAV 创建目录")
            # Apache can return 403 (EEXIST) if a peer wins mkdir between
            # its presence check and creation. Verify that exact collection.
            if resp.status_code in (200, 201, 204, 301, 302, 405) or (
                resp.status_code == 403 and self._collection_exists(dir_url)
            ):
                with self._dir_lock:
                    self._known_dirs.add(dir_key)
            elif resp.status_code in (401, 403):
                raise SyncStorageError(f"WebDAV 认证或权限失败（HTTP {resp.status_code}）")
            else:
                raise SyncStorageError(f"WebDAV 创建目录失败（HTTP {resp.status_code}）")

    def _collection_exists(self, url: str) -> bool:
        res = _request_with_retry(
            lambda: self._client.request("PROPFIND", url, headers={"Depth": "0"}), "WebDAV 核对目录"
        )
        if res.status_code != 207:
            return False
        path = unquote(urlparse(url).path).rstrip("/")
        for item in _safe_xml_parse(res.content, "WebDAV").findall("{DAV:}response"):
            href = item.findtext("{DAV:}href", "")
            if unquote(urlparse(href).path).rstrip("/") == path:
                return item.find(".//{DAV:}resourcetype/{DAV:}collection") is not None
        return False

    def _store_identity(self) -> tuple:
        account = self.auth[0] if self.auth else ""
        return ("dav", hashlib.sha256(f"{self.base_url}\0{account}".encode()).digest(), self.prefix)

    def _dav_lock(self, key: str, *, existing: bool = False) -> tuple[str, bool]:
        self._ensure_dirs(key)
        body = (b'<d:lockinfo xmlns:d="DAV:"><d:lockscope><d:exclusive/></d:lockscope>'
                b'<d:locktype><d:write/></d:locktype><d:owner>Moltskin</d:owner></d:lockinfo>')
        # Do not replay LOCK after a lost reply. This short server-side lock
        # protects just one compare-and-swap, not the whole browser session.
        headers = {"Depth": "0", "Timeout": f"Second-{self._DAV_LOCK_SECONDS}", "Content-Type": "application/xml"}
        if existing:
            # A delayed renewal must not materialize a zero-byte resource
            # after another device has already released the lease.
            headers["If-Match"] = "*"
        try:
            res = self._client.request("LOCK", self._full_url(key), content=body, headers=headers)
        except httpx.HTTPError as exc:
            raise SyncStorageError(f"WebDAV 加锁失败：{exc}") from exc
        if res.status_code == 423 or (existing and res.status_code in (404, 412)):
            return "", False
        if res.status_code in _TRANSIENT_HTTP_STATUS:
            raise _DavLockUnavailable(f"WebDAV 暂时无法加锁（HTTP {res.status_code}）")
        token = res.headers.get("Lock-Token", "").strip()
        if (res.status_code not in (200, 201) or not token.startswith("<") or not token.endswith(">")
                or any(c in token[1:-1] for c in "<>() ")):
            raise SyncStorageError(f"WebDAV 条件写入不可用，且无法取得独占写入锁（HTTP {res.status_code}）")
        return token, res.status_code == 201

    def _dav_unlock(self, key: str, token: str) -> None:
        with suppress(httpx.HTTPError):
            self._client.request("UNLOCK", self._full_url(key), headers={"Lock-Token": token})

    def _dav_owns_null_resource(self, key: str, token: str) -> bool:
        # Some DAV servers can return two successful LOCK responses for the
        # same missing path. Only the token in lockdiscovery may create it.
        body = b'<d:propfind xmlns:d="DAV:"><d:prop><d:lockdiscovery/></d:prop></d:propfind>'
        res = _request_with_retry(
            lambda: self._client.request(
                "PROPFIND", self._full_url(key), content=body,
                headers={"Depth": "0", "Content-Type": "application/xml", "Cache-Control": "no-cache"},
            ),
            "WebDAV 核对独占锁",
        )
        if res.status_code in (404, 412, 423):
            return False
        if res.status_code != 207:
            raise SyncStorageError(f"WebDAV 无法核对独占锁（HTTP {res.status_code}）")
        doc = _safe_xml_parse(res.content, "WebDAV")
        active = doc.findall(".//{DAV:}lockdiscovery/{DAV:}activelock")
        return (
            len(active) == 1
            and active[0].find("{DAV:}lockscope/{DAV:}exclusive") is not None
            and active[0].findtext("{DAV:}locktoken/{DAV:}href", "").strip() == token[1:-1]
        )

    def _dav_write(
        self, key: str, token: str, data: bytes | None, content_type: str = "application/octet-stream",
        *, create_only: bool = False,
    ) -> bool:
        # A tagged condition binds the write to this exact URL and live lock.
        # Apache checks the parent as well for an untagged DELETE condition.
        condition = ("If", f"<{self._full_url(key)}> ({token})")
        if data is None:
            res = self._object_request("DELETE", key, condition=condition)
        else:
            if create_only and not self._dav_owns_null_resource(key, token):
                return False
            res = self._object_request("PUT", key, data, content_type, condition, create_only=create_only)
        if res.status_code in (409, 412, 423, 424):
            return False
        if res.status_code not in (200, 201, 204):
            raise SyncStorageError(f"WebDAV 条件更新失败（HTTP {res.status_code}）")
        return True

    def _probe_protocol(self) -> str:
        try:
            return super()._probe_protocol()
        except _ConditionalUnsupported:
            pass
        key = f"locks/.moltskin-probe-{uuid.uuid4().hex}.tmp"
        unsupported = "WebDAV 未校验独占写入令牌，无法保证团队窗口独占"
        try:
            token, _ = self._dav_lock(key)
            if not token:
                raise SyncStorageError(unsupported)
            try:
                duplicate, _ = self._dav_lock(key)
                if duplicate:
                    self._dav_unlock(key, duplicate)
                    raise SyncStorageError(unsupported)
                if not self._dav_write(key, token, b"first", create_only=self.get_bytes(key) is None):
                    raise SyncStorageError(unsupported)
            finally:
                self._dav_unlock(key, token)
            # A successful LOCK alone is insufficient. Check that stale tokens
            # cannot write or delete after UNLOCK, even if GET still succeeds.
            if self._dav_write(key, token, b"stale") or self._dav_write(key, token, None):
                raise SyncStorageError(unsupported)
            if self.get_bytes(key) != b"first" or not self._dav_swap(key, Snapshot(b"first"), None):
                raise SyncStorageError(unsupported)
            if self.get_bytes(key) is not None:
                raise SyncStorageError(unsupported)
        except SyncStorageError:
            with suppress(SyncStorageError):
                self.delete(key)
            raise
        return "dav-lock"

    def _dav_swap(self, key: str, previous: Snapshot, data: bytes | None, content_type: str = "application/octet-stream") -> bool:
        token, created = self._dav_lock(key, existing=previous.data is not None)
        if not token:
            return False
        deleted = False
        try:
            # A LOCK may materialize an empty placeholder with HTTP 200
            # as well as 201. Do not send If-None-Match for that placeholder.
            current = self.get_bytes(key)
            missing = current is None
            if current == b"" and (created or previous.data is None):
                if previous.data is not None:
                    # A late renew/delete must not leave a new empty lock behind.
                    deleted = self._dav_write(key, token, None)
                    return False
                current = None
            if current != previous.data:
                return False
            if not self._dav_write(key, token, data, content_type, create_only=missing):
                return False
            deleted = data is None
            return deleted or self.get_bytes(key) == data
        finally:
            if not deleted:
                self._dav_unlock(key, token)

    def compare_and_swap(
        self, key: str, previous: Snapshot, data: bytes | None, *, content_type: str = "application/octet-stream"
    ) -> bool:
        protocol = self._protocol()
        if protocol != "dav-lock":
            return self._etag_swap(protocol, key, previous, data, content_type)
        # Even after UNLOCK succeeds, some servers briefly return 423 for
        # the same resource. Allow one short lock to expire, never retarget
        # the retry to a new value or report unchanged data as a conflict.
        deadline = time.monotonic() + self._DAV_LOCK_SECONDS + 1
        delay = 0.02
        while True:
            try:
                if self._dav_swap(key, previous, data, content_type):
                    return True
            except _DavLockUnavailable:
                if time.monotonic() >= deadline:
                    raise
            if self.get_bytes(key) != previous.data:
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SyncStorageError("WebDAV 写入锁仍被占用，请稍后再试")
            time.sleep(min(remaining, random.uniform(delay / 2, delay)))
            delay = min(0.5, delay * 2)

    def _object_request(
        self, method: str, key: str, data: bytes = b"", content_type: str | None = None,
        condition: tuple[str, str] | None = None, *, create_only: bool = False,
    ) -> httpx.Response:
        url = self._full_url(key)
        if method == "PUT":
            self._ensure_dirs(key)
        headers = {"Cache-Control": "no-cache"}
        if create_only:
            headers["If-None-Match"] = "*"
        if condition:
            headers[condition[0]] = condition[1]
        if content_type:
            headers["Content-Type"] = content_type
        return _request_with_retry(
            lambda: self._client.request(method, url, content=data, headers=headers), f"WebDAV {method}"
        )

    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
        resp = self._object_request("PUT", key, data, content_type)
        if resp.status_code >= 400:
            raise SyncStorageError(f"WebDAV 写入错误（HTTP {resp.status_code}）")

    def delete(self, key: str) -> None:
        resp = self._object_request("DELETE", key)
        if resp.status_code not in (200, 202, 204, 404):
            raise SyncStorageError(f"WebDAV 删除错误（HTTP {resp.status_code}）")

    def _propfind(self, rel_dir: str, depth: str = "1") -> list[tuple[str, bool]]:
        url = self._full_url(rel_dir, trailing_slash=True)
        body = b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'
        resp = _request_with_retry(
            lambda: self._client.request(
                "PROPFIND",
                url,
                headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
                content=body,
            ),
            "WebDAV 列目录",
        )
        if resp.status_code == 404:
            return []
        if resp.status_code >= 400:
            raise SyncStorageError(f"WebDAV 列目录错误（HTTP {resp.status_code}）")

        base_path = urlparse(self.base_url).path.rstrip("/")
        full_prefix = "/".join(p for p in (base_path, self.prefix) if p).strip("/")
        req_path = urlparse(url).path.rstrip("/")
        root = _safe_xml_parse(resp.content, "WebDAV PROPFIND")

        entries: list[tuple[str, bool]] = []
        for node in root.iter():
            if not (node.tag.endswith("}response") or node.tag == "response"):
                continue
            href_el = next((c for c in node.iter() if c.tag.endswith("}href") or c.tag == "href"), None)
            if href_el is None or not href_el.text:
                continue
            href_path = unquote(urlparse(href_el.text.strip()).path).rstrip("/")
            if href_path == req_path:
                continue
            is_dir = any(c.tag.endswith("}collection") or c.tag == "collection" for c in node.iter())
            clean_href = href_path.strip("/")
            if full_prefix:
                if clean_href == full_prefix:
                    continue
                if clean_href.startswith(full_prefix + "/"):
                    rel = clean_href[len(full_prefix) + 1 :]
                else:
                    continue
            else:
                rel = clean_href
            if rel:
                entries.append((rel, is_dir))
        return entries

    def list_keys(self, prefix: str = "") -> list[str]:
        clean = _clean_prefix(prefix)
        found: list[str] = []
        visited: set[str] = set()
        queue: list[str] = [clean]
        while queue:
            cur = queue.pop(0)
            if cur in visited:
                continue
            visited.add(cur)
            for rel, is_dir in self._propfind(cur, depth="1"):
                if is_dir:
                    if rel not in visited and len(visited) < 256:
                        queue.append(rel)
                elif not posixpath.basename(rel).startswith("."):
                    found.append(rel)
        return sorted(set(found))


# ---------------------------------------------------------------------------
# 3. S3-Compatible Object Storage (Cloudflare R2, Aliyun OSS, COS, MinIO, AWS S3)
# ---------------------------------------------------------------------------


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _s3_signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


class S3SigV4Storage(_ConditionalHTTPStorage):
    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "auto",
        prefix: str = "",
        path_style: bool = True,
        timeout: float = 20.0,
    ):
        self.endpoint = _validate_http_url(endpoint, "S3 Endpoint")
        self.bucket = str(bucket or "").strip().strip("/")
        self.access_key = str(access_key or "").strip()
        self.secret_key = str(secret_key or "").strip()
        self.region = str(region or "auto").strip() or "auto"
        self.prefix = _clean_prefix(prefix)
        self.path_style = bool(path_style)
        self.timeout = timeout
        if not self.bucket:
            raise SyncStorageError("请填写存储桶名称（Bucket）")
        if not self.access_key or not self.secret_key:
            raise SyncStorageError("请填写 Access Key ID 与 Secret Access Key")
        self._client = httpx.Client(
            timeout=timeout,
            trust_env=_use_http_environment(self.endpoint),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=6),
        )

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001
            pass

    def _object_key(self, rel_key: str) -> str:
        rel = _clean_rel_key(rel_key)
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def _build_request_url_and_host(self, object_key: str = "") -> tuple[str, str, str]:
        parsed = urlparse(self.endpoint)
        scheme = parsed.scheme
        netloc = parsed.netloc
        base_path = parsed.path.rstrip("/")
        enc_key = "/".join(quote(seg, safe="-_.~") for seg in object_key.split("/")) if object_key else ""
        if self.path_style:
            canonical_uri = f"{base_path}/{quote(self.bucket, safe='-_.~')}"
            if enc_key:
                canonical_uri += f"/{enc_key}"
            host_header = netloc
            url = f"{scheme}://{netloc}{canonical_uri}"
        else:
            host_header = f"{self.bucket}.{netloc}"
            canonical_uri = f"{base_path}/{enc_key}" if enc_key else (base_path or "/")
            url = f"{scheme}://{host_header}{canonical_uri}"
        if not canonical_uri.startswith("/"):
            canonical_uri = "/" + canonical_uri
        return url, host_header, canonical_uri

    def _signed_headers(
        self,
        method: str,
        canonical_uri: str,
        host_header: str,
        *,
        query_params: list[tuple[str, str]] | None = None,
        payload: bytes = b"",
        content_type: str | None = None,
        condition: tuple[str, str] | None = None,
    ) -> dict[str, str]:
        now = dt.datetime.now(dt.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(payload).hexdigest()

        canonical_query = "&".join(
            f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
            for k, v in sorted(query_params or [])
        )
        hdrs: dict[str, str] = {
            "host": host_header,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            hdrs["content-type"] = content_type
        if condition:
            hdrs[condition[0].lower()] = condition[1]

        sorted_keys = sorted(hdrs.keys())
        canonical_headers = "".join(f"{k}:{hdrs[k].strip()}\n" for k in sorted_keys)
        signed_header_names = ";".join(sorted_keys)
        canonical_request = "\n".join(
            [method.upper(), canonical_uri, canonical_query, canonical_headers, signed_header_names, payload_hash]
        )
        credential_scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = _s3_signing_key(self.secret_key, date_stamp, self.region)
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{credential_scope}, "
            f"SignedHeaders={signed_header_names}, Signature={signature}"
        )
        out = {
            "Authorization": auth_header,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            out["Content-Type"] = content_type
        if condition:
            out[condition[0]] = condition[1]
        return out

    def _store_identity(self) -> tuple:
        account = hashlib.sha256(f"{self.endpoint}\0{self.access_key}".encode()).digest()
        return ("s3", account, self.bucket, self.region, self.path_style, self.prefix)

    def _object_request(
        self, method: str, key: str, data: bytes = b"", content_type: str | None = None,
        condition: tuple[str, str] | None = None,
    ) -> httpx.Response:
        url, host, uri = self._build_request_url_and_host(self._object_key(key))
        resp = _request_with_retry(
            lambda: self._client.request(
                method, url, content=data,
                headers=self._signed_headers(method, uri, host, payload=data, content_type=content_type, condition=condition),
            ),
            f"S3 {method}",
        )
        if condition and resp.status_code in (400, 405, 501):
            raise _ConditionalUnsupported(_parse_s3_error(resp, method))
        if resp.status_code >= 400 and resp.status_code not in (404, 409, 412):
            raise SyncStorageError(_parse_s3_error(resp, method))
        return resp

    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
        resp = self._object_request("PUT", key, data, content_type)
        if resp.status_code >= 400:
            raise SyncStorageError(_parse_s3_error(resp, "写入"))

    def delete(self, key: str) -> None:
        resp = self._object_request("DELETE", key)
        if resp.status_code not in (200, 202, 204, 404):
            raise SyncStorageError(_parse_s3_error(resp, "删除"))

    def list_keys(self, prefix: str = "") -> list[str]:
        clean_sub = _clean_prefix(prefix)
        full_prefix = "/".join(p for p in (self.prefix, clean_sub) if p)
        if full_prefix and not full_prefix.endswith("/"):
            full_prefix += "/"
        keys: list[str] = []
        token: str | None = None

        for _ in range(25):
            params: list[tuple[str, str]] = [("list-type", "2")]
            if full_prefix:
                params.append(("prefix", full_prefix))
            if token:
                params.append(("continuation-token", token))
            url, host, uri = self._build_request_url_and_host("")
            query_str = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(params))
            resp = _request_with_retry(
                lambda q=query_str, p=params: self._client.get(
                    f"{url}?{q}",
                    headers=self._signed_headers("GET", uri, host, query_params=p),
                ),
                "S3 列举对象",
            )
            if resp.status_code >= 400:
                raise SyncStorageError(_parse_s3_error(resp, "列举对象"))
            root = _safe_xml_parse(resp.content, "S3 ListObjectsV2")
            for elem in root.iter():
                if elem.tag.endswith("}Key") or elem.tag == "Key":
                    k = (elem.text or "").strip()
                    if not k or k.endswith("/"):
                        continue
                    rel = k[len(self.prefix) + 1 :] if (self.prefix and k.startswith(self.prefix + "/")) else k
                    if rel and not posixpath.basename(rel).startswith("."):
                        keys.append(rel)
            is_trunc = next(
                (
                    (e.text or "").strip().lower() == "true"
                    for e in root.iter()
                    if e.tag.endswith("}IsTruncated") or e.tag == "IsTruncated"
                ),
                False,
            )
            next_tok = next(
                (
                    (e.text or "").strip()
                    for e in root.iter()
                    if e.tag.endswith("}NextContinuationToken") or e.tag == "NextContinuationToken"
                ),
                "",
            )
            if is_trunc and next_tok:
                token = next_tok
            else:
                break
        return sorted(set(keys))


def build_storage(cfg: dict[str, Any]) -> SyncStorageBackend:
    """Instantiate the configured SyncStorageBackend from decrypted config dict."""
    provider = str(cfg.get("provider") or "").strip().lower()
    prefix = str(cfg.get("prefix") or "moltskin-team").strip()
    if provider == "local":
        return LocalFolderStorage(str(cfg.get("local_dir") or ""), prefix=prefix)
    if provider == "webdav":
        return WebDAVStorage(
            str(cfg.get("webdav_url") or ""),
            username=str(cfg.get("webdav_user") or ""),
            password=str(cfg.get("webdav_password") or ""),
            prefix=prefix,
        )
    if provider == "s3":
        return S3SigV4Storage(
            endpoint=str(cfg.get("s3_endpoint") or ""),
            bucket=str(cfg.get("s3_bucket") or ""),
            access_key=str(cfg.get("s3_access_key") or ""),
            secret_key=str(cfg.get("s3_secret_key") or ""),
            region=str(cfg.get("s3_region") or "auto"),
            prefix=prefix,
            path_style=bool(cfg.get("s3_path_style", True)),
        )
    raise SyncStorageError("请先选择有效的团队同步存储类型（S3 兼容 / WebDAV / 共享目录）")
