"""Validate proxy endpoints and resolve optional system-proxy relay chaining."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv6Address, ip_address
import os
import re
from threading import Lock
import time
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies

VALID_PROXY_RELAY_MODES: tuple[str, ...] = ("auto", "always", "off")
_RELAY_HINT_TTL_SEC = 300.0
_relay_hint_lock = Lock()
_relay_hint_cache: dict[tuple[str, int], float] = {}


def normalize_relay_mode(value: Any, *, default: str = "auto") -> str:
    mode = str(value or "").strip().lower()
    if mode in VALID_PROXY_RELAY_MODES:
        return mode
    return default


def normalize_host(value: str) -> str:
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("主机格式无效")
    host = value.strip().lower()
    if ":" in host:
        address = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        if "%" in address:
            raise ValueError("不支持带区域标识的 IPv6 地址")
        try:
            return f"[{IPv6Address(address)}]"
        except ValueError:
            raise ValueError("IPv6 地址无效") from None
    host = host.removesuffix(".")
    labels = host.split(".")
    if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", labels[-1]):
        try:
            return str(IPv4Address(host))
        except ValueError:
            raise ValueError("IPv4 地址无效") from None
    if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
        raise ValueError("主机格式无效")
    return host


def chromium_proxy_server(proxy) -> str:
    # Credentials are consumed by the loopback proxy bridge, never by the
    # Chromium command line. This helper only validates the upstream endpoint.
    protocol = proxy["protocol"]
    port = proxy["port"]
    if protocol not in ("http", "https", "socks5"):
        raise ValueError("Chromium 代理协议须为 HTTP、HTTPS 或 SOCKS5")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("代理端口须在 1 至 65535 之间")
    return f"{protocol}://{normalize_host(proxy['host'])}:{port}"


def normalize_system_proxy_url(proxies: dict[str, Any] | None) -> str | None:
    """Normalize a ``urllib.request.getproxies()`` mapping to a single proxy URL."""
    if not isinstance(proxies, dict) or not proxies:
        return None
    for key in ("https", "http", "socks5", "socks", "all"):
        raw = str(proxies.get(key) or "").strip()
        if not raw:
            continue
        if "://" not in raw:
            scheme = "socks5" if key.startswith("socks") else "http"
            raw = f"{scheme}://{raw}"
        elif raw.startswith("socks://"):
            raw = "socks5://" + raw[len("socks://") :]
        elif raw.startswith("socks5h://"):
            raw = "socks5://" + raw[len("socks5h://") :]
        elif key.startswith("socks") and raw.startswith(("http://", "https://")):
            # macOS urllib.request.getproxies_macosx_sysconf prefixes SOCKS entries with http://
            _, _, rest = raw.partition("://")
            raw = f"socks5://{rest}"
        elif key == "https" and raw.startswith("https://"):
            http_equiv = str(proxies.get("http") or "").strip()
            if http_equiv.startswith("http://") or "127.0.0.1" in raw or "localhost" in raw:
                raw = "http://" + raw[len("https://") :]
        return raw
    return None


def system_proxy_url() -> str | None:
    """Return OS-level system proxy URL (macOS scutil / Windows registry / env)."""
    try:
        return normalize_system_proxy_url(getproxies())
    except Exception:  # noqa: BLE001
        return None


def parse_relay_url(raw_url: str | None) -> dict[str, Any] | None:
    """Parse a system proxy URL into ``{protocol, host, port, username, password, url}``."""
    text = str(raw_url or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = f"http://{text}"
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "http").strip().lower()
    if scheme in ("socks", "socks5h"):
        scheme = "socks5"
    if scheme not in ("http", "https", "socks5"):
        return None
    host = (parsed.hostname or "").strip()
    try:
        port = parsed.port
    except ValueError:
        return None
    if not host or not port or not 1 <= port <= 65535:
        return None
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    return {
        "protocol": scheme,
        "host": host,
        "port": int(port),
        "username": username,
        "password": password,
        "url": f"{scheme}://{host}:{int(port)}",
    }


def redact_proxy_url(raw_url: str | None) -> str | None:
    parsed = parse_relay_url(raw_url)
    return parsed["url"] if parsed else None


def is_local_or_non_global_host(host: str) -> bool:
    """Return True for loopback, LAN, link-local, CGNAT, or Fake-IP targets that must never be relayed."""
    clean = str(host or "").strip().strip("[]").lower().rstrip(".")
    if not clean:
        return True
    if clean in ("localhost", "localhost.localdomain") or clean.endswith((".local", ".localhost")):
        return True
    try:
        addr = ip_address(clean)
    except ValueError:
        return False
    eff = getattr(addr, "ipv4_mapped", None) or addr
    return not eff.is_global


def socks5_preproxy_port(protocol: str, host: str) -> int | None:
    """Optional explicit local HTTP CONNECT pre-proxy port for non-loopback SOCKS5 endpoints."""
    raw = os.environ.get("MOLTSKIN_SOCKS5_PREPROXY_PORT", "").strip()
    if not raw or str(protocol or "").strip().lower() not in ("socks5", "socks5h"):
        return None
    clean = normalize_host(host)
    if clean == "localhost" or clean.endswith(".localhost"):
        return None
    if clean.startswith("["):
        addr = IPv6Address(clean[1:-1])
        if (addr.ipv4_mapped or addr).is_loopback:
            return None
    elif clean.startswith("127.") and clean.replace(".", "").isdigit():
        return None
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise ValueError("MOLTSKIN_SOCKS5_PREPROXY_PORT must be a local HTTP proxy port (1-65535)")
    return int(raw)


def can_relay_target(
    target_host: str,
    target_port: int,
    relay_url: str | None,
    *,
    allow_local: bool = False,
) -> bool:
    """Return True if connecting to ``target_host:target_port`` through ``relay_url`` is safe (no loops)."""
    relay = parse_relay_url(relay_url)
    if relay is None:
        return False
    clean_target = str(target_host or "").strip().strip("[]").lower().rstrip(".")
    clean_relay = str(relay["host"] or "").strip().strip("[]").lower().rstrip(".")
    if not clean_target:
        return False
    if clean_target == clean_relay and int(target_port) == int(relay["port"]):
        return False
    if not allow_local and is_local_or_non_global_host(clean_target):
        return False
    return True


def mark_relay_hint(host: str, port: int, *, ttl: float = _RELAY_HINT_TTL_SEC) -> None:
    key = (str(host or "").strip().strip("[]").lower(), int(port))
    if not key[0]:
        return
    with _relay_hint_lock:
        _relay_hint_cache[key] = time.monotonic() + max(1.0, float(ttl))


def clear_relay_hint(host: str, port: int) -> None:
    key = (str(host or "").strip().strip("[]").lower(), int(port))
    with _relay_hint_lock:
        _relay_hint_cache.pop(key, None)


def has_relay_hint(host: str, port: int) -> bool:
    key = (str(host or "").strip().strip("[]").lower(), int(port))
    now = time.monotonic()
    with _relay_hint_lock:
        exp = _relay_hint_cache.get(key)
        if exp is None:
            return False
        if now >= exp:
            _relay_hint_cache.pop(key, None)
            return False
        return True
