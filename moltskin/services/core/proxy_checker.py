"""代理连通性、多渠道出口探测与本机直连 IP 检测（纯自研 HTTP/SOCKS5 探测 + 离线 MMDB 兜底）。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from ipaddress import ip_address
import os
from threading import Lock, Thread
import time
from typing import Any
from urllib.parse import quote, unquote, urlsplit
from urllib.request import getproxies

import httpx

from . import db, geoip, proxy_settings, workbench_location
from .proxy_bridge import ProxyBridge
from .proxy_settings import normalize_host
from .secret_store import decrypt

PROBE_CHANNELS: dict[str, tuple[str, ...]] = {
    "ipinfo": (
        "https://ipinfo.io/json",
        "https://ip.decodo.com/json?provider=IPinfo",
        "https://api64.ipify.org?format=json",
        "https://checkip.amazonaws.com",
    ),
    "decodo": (
        "https://ip.decodo.com/json?provider=IPinfo",
        "https://ipinfo.io/json",
        "https://api64.ipify.org?format=json",
        "https://checkip.amazonaws.com",
    ),
    "ipapi": (
        "http://ip-api.com/json/?fields=status,countryCode,regionName,city,lat,lon,timezone,query,isp,org,as,hosting,proxy,mobile",
        "https://ipinfo.io/json",
        "https://api64.ipify.org?format=json",
    ),
    "ipify": (
        "https://api64.ipify.org?format=json",
        "https://checkip.amazonaws.com",
    ),
}

_DIRECT_CACHE_TTL_SEC = 300.0
_DIRECT_FAIL_CACHE_TTL_SEC = 30.0
_direct_cache_lock = Lock()
_direct_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_direct_warm_lock = Lock()
_direct_warm_inflight = False


def _system_proxy_url() -> str | None:
    """Return OS-level system proxy URL (macOS scutil / Windows registry / env) matching Chromium's 系统网络."""
    try:
        proxies = getproxies()
    except Exception:  # noqa: BLE001
        return None
    return proxy_settings.normalize_system_proxy_url(proxies)


def _proxy_url(
    protocol: str,
    host: str,
    port: int,
    username: str | None = None,
    password: str | None = None,
) -> str:
    scheme = (protocol or "http").strip().lower()
    if scheme == "socks5h":
        scheme = "socks5"
    if scheme not in ("http", "https", "socks5"):
        raise ValueError(f"不支持的代理协议：{protocol}")
    clean_host = normalize_host(host)
    if ":" in clean_host and not clean_host.startswith("["):
        clean_host = f"[{clean_host}]"
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("代理端口范围无效")
    auth = ""
    if username:
        enc_user = quote(username, safe="")
        enc_pass = quote(password or "", safe="")
        auth = f"{enc_user}:{enc_pass}@" if password is not None else f"{enc_user}@"
    return f"{scheme}://{auth}{clean_host}:{port}"


@contextmanager
def routed_proxy_url(proxy_url: str | None):
    """Route explicit profile proxy HTTP clients through ProxyBridge when pre-proxy or system relay applies."""
    if not proxy_url:
        yield proxy_url
        return
    endpoint = urlsplit(proxy_url)
    scheme = (endpoint.scheme or "").strip().lower()
    if scheme == "socks5h":
        scheme = "socks5"
    host = endpoint.hostname or ""
    port = endpoint.port
    if scheme not in ("http", "https", "socks5") or not host or not port:
        yield proxy_url
        return

    proxy_cfg = {
        "protocol": scheme,
        "host": host,
        "port": int(port),
        "username": unquote(endpoint.username or "") or None,
        "password": unquote(endpoint.password or "") or None,
    }
    preproxy_port = proxy_settings.socks5_preproxy_port(scheme, host)
    if preproxy_port is not None:
        bridge = ProxyBridge(
            proxy_cfg,
            relay_mode="always",
            relay_url=f"http://127.0.0.1:{preproxy_port}",
            allow_local_relay=True,
        ).start()
        try:
            yield bridge.url
        finally:
            bridge.close()
        return

    relay_mode = proxy_settings.normalize_relay_mode(
        db.get_setting("proxy_relay_mode", "auto"), default="auto"
    )
    sys_proxy = _system_proxy_url()
    if relay_mode != "off" and sys_proxy and proxy_settings.can_relay_target(host, int(port), sys_proxy):
        bridge = ProxyBridge(proxy_cfg, relay_mode=relay_mode, relay_url=sys_proxy).start()
        try:
            yield bridge.url
        finally:
            bridge.close()
        return

    yield proxy_url


def _str_field(val: Any) -> str | None:
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


_DATACENTER_KEYWORDS: tuple[str, ...] = (
    "amazon", "aws", "digitalocean", "vultr", "choopa", "linode", "akamai connected cloud",
    "hetzner", "ovh", "contabo", "google cloud", "google llc", "microsoft", "azure",
    "alibaba", "aliyun", "tencent", "oracle", "datacamp", "m247", "tzulo", "psychz",
    "sharktech", "zenlayer", "cogent", "leaseweb", "hostinger", "kamatera", "upcloud",
    "constant company", "velia.net", "melbicom", "latitude.sh", "equinix",
    "cloudflare", "packethub", "cdn77", "serverius", "frantech", "buyvm", "gcore",
    "racknerd", "hostwinds", "bandwagon", "it7", "hetzner", "scaleway", "vultr",
    "ionos", "choopa", "colocrossing", "quadranet", "multacom", "hosthatch",
)


_RESIDENTIAL_ISP_KEYWORDS: tuple[str, ...] = (
    "comcast", "xfinity", "at&t", "charter", "spectrum", "verizon", "cox communications",
    "frontier", "centurylink", "lumen", "optimum", "altice", "mediacom", "windstream",
    "deutsche telekom", "vodafone", "british telecommunications", "bt ", "virgin media",
    "sky uk", "orange", "free sas", "sfr", "bouygues", "telefonica", "movistar",
    "kpn", "ziggo", "swisscom", "telia", "ntt", "softbank", "kddi", "docomo",
    "korea telecom", "sk broadband", "lg uplus", "singtel", "starhub", "m1 limited",
    "chunghwa", "hinet", "rogers", "bell canada", "telus", "shaw", "telstra", "optus",
    "china telecom", "china unicom", "china mobile", "chinanet", "pccw", "hkbn",
)

_MOBILE_CARRIER_KEYWORDS: tuple[str, ...] = (
    "t-mobile", "verizon wireless", "at&t mobility", "sprint", "docomo",
    "vodafone mobile", "ee limited", "three uk", "o2 uk", "china mobile",
    "cellular", "wireless", "mobile broadband",
)

IP_TYPE_LABELS: dict[str, str] = {
    "mobile": "移动蜂窝 / 4G·5G",
    "residential": "原生家宽 / 住宅",
    "residential_isp": "本土宽带 / ISP",
    "datacenter": "机房 / 云服务器",
    "unknown": "待识别网络类型",
}

_INTEL_CACHE_LOCK = Lock()
_INTEL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def classify_ip_org(org: str | None) -> tuple[str, str]:
    """Classify ASN / ISP organization string into `(ip_type, ip_type_label)`."""
    clean = (org or "").strip()
    if not clean:
        return ("unknown", IP_TYPE_LABELS["unknown"])
    low = clean.lower()
    if any(kw in low for kw in _DATACENTER_KEYWORDS):
        return ("datacenter", IP_TYPE_LABELS["datacenter"])
    if any(kw in low for kw in _MOBILE_CARRIER_KEYWORDS):
        return ("mobile", IP_TYPE_LABELS["mobile"])
    if any(kw in low for kw in _RESIDENTIAL_ISP_KEYWORDS):
        return ("residential", IP_TYPE_LABELS["residential"])
    return ("residential_isp", IP_TYPE_LABELS["residential_isp"])


def _lookup_ip_intel(exit_ip: str) -> dict[str, Any]:
    """Best-effort fast ASN + hosting/proxy/mobile intelligence lookup for an exit IP."""
    if not exit_ip or os.environ.get("PYTEST_CURRENT_TEST"):
        return {}
    now = time.monotonic()
    with _INTEL_CACHE_LOCK:
        cached = _INTEL_CACHE.get(exit_ip)
        if cached and (now - cached[0]) < 1800.0:
            return dict(cached[1])
    try:
        url = f"http://ip-api.com/json/{quote(exit_ip)}?fields=status,isp,org,as,mobile,proxy,hosting"
        with httpx.Client(timeout=2.4, trust_env=False) as client:
            resp = client.get(url, headers={"Accept": "application/json", "User-Agent": "curl/8.7.1"})
            if resp.status_code != 200:
                return {}
            data = resp.json()
            if not isinstance(data, dict) or data.get("status") != "success":
                return {}
            intel = {
                "isp_org": _str_field(data.get("isp")) or _str_field(data.get("org")) or _str_field(data.get("as")),
                "is_hosting": bool(data.get("hosting")),
                "is_proxy": bool(data.get("proxy")),
                "is_mobile": bool(data.get("mobile")),
            }
            with _INTEL_CACHE_LOCK:
                if len(_INTEL_CACHE) > 256:
                    _INTEL_CACHE.clear()
                _INTEL_CACHE[exit_ip] = (now, intel)
            return dict(intel)
    except Exception:  # noqa: BLE001
        return {}


def evaluate_ip_purity(
    org: str | None,
    *,
    is_hosting: bool | None = None,
    is_proxy: bool | None = None,
    is_mobile: bool | None = None,
    latency_ms: int | None = None,
) -> dict[str, Any]:
    """Compute IP category (`residential`/`residential_isp`/`mobile`/`datacenter`), 0-100 purity score, and human-vs-bot usage label."""
    ip_type, _ = classify_ip_org(org)
    if is_hosting is True:
        ip_type = "datacenter"
    elif is_mobile is True and ip_type != "datacenter":
        ip_type = "mobile"

    if ip_type == "mobile":
        score = 94
    elif ip_type == "residential":
        score = 92
    elif ip_type == "residential_isp":
        score = 84
    elif ip_type == "datacenter":
        score = 34
    else:
        score = 62

    if is_proxy is True:
        score -= 18 if ip_type != "datacenter" else 12
    if latency_ms is not None and int(latency_ms) > 3000:
        score -= 4

    score = max(5, min(99, int(score)))
    if score >= 80:
        usage_label = "真人使用为主"
    elif score >= 55:
        usage_label = "真人与代理混用"
    else:
        usage_label = "机器 / 爬虫高频段"

    return {
        "ip_type": ip_type,
        "ip_type_label": IP_TYPE_LABELS.get(ip_type, IP_TYPE_LABELS["unknown"]),
        "purity_score": score,
        "usage_label": usage_label,
        "heuristic": True,
        "is_hosting": is_hosting,
        "is_proxy": is_proxy,
        "is_mobile": is_mobile,
    }


def _parse_probe_response(response: httpx.Response) -> dict[str, Any]:
    text = response.text.strip()
    if not text:
        raise ValueError("探测接口返回空内容")
    if text.startswith("{"):
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("探测接口 JSON 响应无效")

        # Support both flat IPinfo / ip-api payloads AND nested Decodo payloads:
        # e.g. {"ip": {"ip": "48.45.79.140"}, "country": {"code": "US"}, "city": {"name": "..."}, "location": {...}}
        ip_field = payload.get("ip")
        if isinstance(ip_field, dict):
            raw_ip = str(ip_field.get("ip") or ip_field.get("address") or "").strip()
        else:
            raw_ip = str(ip_field or payload.get("query") or payload.get("origin") or "").strip()
        if "," in raw_ip:
            raw_ip = raw_ip.split(",", 1)[0].strip()
        exit_ip = str(ip_address(raw_ip))

        country_field = payload.get("country")
        if isinstance(country_field, dict):
            country = _str_field(country_field.get("code") or country_field.get("iso_code"))
        else:
            country = _str_field(country_field) or _str_field(payload.get("countryCode"))
            if country and len(country) > 2 and isinstance(payload.get("country_code"), str):
                country = _str_field(payload.get("country_code"))

        region_field = payload.get("region")
        if isinstance(region_field, dict):
            region = _str_field(region_field.get("name") or region_field.get("code"))
        else:
            region = _str_field(region_field) or _str_field(payload.get("regionName"))

        city_field = payload.get("city")
        if isinstance(city_field, dict):
            city = _str_field(city_field.get("name"))
        else:
            city = _str_field(city_field)

        location_obj = payload.get("location") if isinstance(payload.get("location"), dict) else {}
        timezone = (
            _str_field(payload.get("timezone"))
            or _str_field(location_obj.get("time_zone"))
            or _str_field(location_obj.get("timezone"))
        )

        coords = geoip.parse_loc_pair(payload.get("loc"))
        if coords is None:
            lat = payload.get("lat") if payload.get("lat") is not None else location_obj.get("latitude")
            lon = payload.get("lon") if payload.get("lon") is not None else location_obj.get("longitude")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                coords = geoip.parse_loc_pair(f"{lat},{lon}")

        asn_obj = payload.get("asn") if isinstance(payload.get("asn"), dict) else {}
        isp_org = (
            _str_field(payload.get("org"))
            or _str_field(payload.get("isp"))
            or _str_field(payload.get("as"))
            or _str_field(asn_obj.get("name"))
        )

        return {
            "exit_ip": exit_ip,
            "country": country.upper() if country and len(country) == 2 else country,
            "region": region,
            "city": city,
            "timezone": timezone,
            "coords": coords,
            "isp_org": isp_org,
            "is_hosting": payload.get("hosting") if isinstance(payload.get("hosting"), bool) else None,
            "is_proxy": payload.get("proxy") if isinstance(payload.get("proxy"), bool) else None,
            "is_mobile": payload.get("mobile") if isinstance(payload.get("mobile"), bool) else None,
        }
    exit_ip = str(ip_address(text.splitlines()[0].strip()))
    return {"exit_ip": exit_ip, "country": None, "region": None, "city": None, "timezone": None, "coords": None, "isp_org": None}


def _probe_urls_for_channel(channel: str | None) -> list[str]:
    selected = (channel or "").strip().lower()
    if selected and selected in PROBE_CHANNELS:
        return list(PROBE_CHANNELS[selected])
    configured = str(db.get_setting("proxy_check_url", "https://ipinfo.io/json") or "https://ipinfo.io/json").strip()
    defaults = PROBE_CHANNELS["ipinfo"]
    return [configured] + [u for u in defaults if u != configured]


def _enrich_with_local_geo(parsed: dict[str, Any], latency_ms: int, *, allow_external_intel: bool = True) -> dict[str, Any]:
    exit_ip = parsed["exit_ip"]
    country = parsed.get("country")
    region = parsed.get("region")
    city = parsed.get("city")
    timezone = parsed.get("timezone")
    coords = parsed.get("coords")

    local_geo: dict[str, Any] = {}
    try:
        local_geo = workbench_location.lookup(exit_ip)
    except Exception:  # noqa: BLE001
        local_geo = {}

    if local_geo:
        country = country or local_geo.get("country")
        region = region or local_geo.get("region")
        city = city or local_geo.get("city")
        timezone = timezone or local_geo.get("timezone")
        if coords is None:
            coords = geoip.parse_loc_pair(local_geo.get("loc"))

    locale = geoip.locale_for_country(country) or None
    latitude = coords[0] if coords is not None else None
    longitude = coords[1] if coords is not None else None
    isp_org = parsed.get("isp_org")
    is_hosting = parsed.get("is_hosting")
    is_proxy = parsed.get("is_proxy")
    is_mobile = parsed.get("is_mobile")
    if allow_external_intel and (is_hosting is None or not isp_org):
        intel = _lookup_ip_intel(exit_ip)
        if intel:
            isp_org = isp_org or intel.get("isp_org")
            if is_hosting is None:
                is_hosting = intel.get("is_hosting")
            if is_proxy is None:
                is_proxy = intel.get("is_proxy")
            if is_mobile is None:
                is_mobile = intel.get("is_mobile")

    purity = evaluate_ip_purity(
        isp_org,
        is_hosting=is_hosting,
        is_proxy=is_proxy,
        is_mobile=is_mobile,
        latency_ms=latency_ms,
    )

    return {
        "status": "slow" if latency_ms > 3000 else "ok",
        "exit_ip": exit_ip,
        "country": country,
        "region": region,
        "city": city,
        "timezone": timezone,
        "locale": locale,
        "latitude": latitude,
        "longitude": longitude,
        "latency_ms": latency_ms,
        "isp_org": isp_org,
        "ip_type": purity["ip_type"],
        "ip_type_label": purity["ip_type_label"],
        "purity_score": purity["purity_score"],
        "usage_label": purity["usage_label"],
        "heuristic": True,
        "is_hosting": purity["is_hosting"],
        "is_proxy": purity["is_proxy"],
        "is_mobile": purity["is_mobile"],
        "error": None,
    }


def _is_proxy_auth_error(exc_or_text: Any) -> bool:
    text = str(exc_or_text or "").lower()
    return any(
        needle in text
        for needle in (
            "invalid username/password",
            "407",
            "proxy authentication required",
            "认证失败",
            "不支持所选认证方式",
            "凭据过长",
        )
    )


def _is_proxy_connect_error(exc: Exception) -> bool:
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError, ConnectionResetError)):
        return True
    if isinstance(exc, httpx.ProxyError) and not _is_proxy_auth_error(exc):
        text = str(exc).lower()
        return any(
            needle in text
            for needle in (
                "connection refused",
                "errno 61",
                "10061",
                "timed out",
                "reset by peer",
                "network is unreachable",
                "host is unreachable",
            )
        )
    text = str(exc).lower()
    return any(
        needle in text
        for needle in (
            "connection refused",
            "errno 61",
            "10061",
            "errno 51",
            "errno 65",
            "errno 54",
            "reset by peer",
            "timed out",
        )
    )


def _friendly_proxy_error(
    raw_error: str | None,
    *,
    relay_mode: str,
    sys_proxy: str | None,
    tried_relay: bool,
    can_relay: bool,
) -> str:
    msg = (raw_error or "代理探测失败").strip()
    low = msg.lower()
    if _is_proxy_auth_error(msg):
        suffix = "（已通过系统代理中转连上目标节点）" if tried_relay else ""
        if "认证失败" in msg:
            return f"{msg}{suffix}"
        return f"代理账号或密码验证失败{suffix}：{msg}"
    if any(k in low for k in ("connection refused", "errno 61", "10061")):
        if relay_mode == "off" and sys_proxy and can_relay:
            return (
                f"{msg}（目标端口未开放或该海外代理禁止国内直连；检测到本机系统代理 "
                f"{proxy_settings.redact_proxy_url(sys_proxy)}，可在「设置 → 代理与安全」开启「使用系统代理连接代理」）"
            )
        if not tried_relay and not sys_proxy:
            return (
                f"{msg}（目标端口未开放，或该海外代理禁止国内直连；"
                "若使用海外住宅/静态代理，请先开启本机代理软件的系统代理或 TUN 模式后重试）"
            )
    return msg


def _probe_via_direct_client(
    proxy_url: str,
    probe_urls: list[str],
    *,
    connect_timeout: float = 12.0,
) -> tuple[dict[str, Any] | None, int | None, str | None, bool, bool]:
    """Return ``(parsed, latency_ms, last_error, is_auth_err, is_connect_err)``."""
    parsed: dict[str, Any] | None = None
    last_error: str | None = None
    latency_ms: int | None = None
    is_auth_err = False
    is_connect_err = False
    timeout = httpx.Timeout(12.0, connect=connect_timeout)
    try:
        with httpx.Client(
            proxy=proxy_url,
            timeout=timeout,
            trust_env=False,
            follow_redirects=True,
            headers={"Accept": "application/json", "User-Agent": "curl/8.7.1"},
        ) as client:
            for url in probe_urls:
                started = time.perf_counter()
                try:
                    resp = client.get(url)
                    resp.raise_for_status()
                    parsed = _parse_probe_response(resp)
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)
                    if _is_proxy_auth_error(exc):
                        is_auth_err = True
                        break
                    if _is_proxy_connect_error(exc):
                        is_connect_err = True
                        break
    except Exception as exc:  # noqa: BLE001
        last_error = str(exc)
        is_auth_err = _is_proxy_auth_error(exc)
        is_connect_err = (not is_auth_err) and _is_proxy_connect_error(exc)
    return parsed, latency_ms, last_error, is_auth_err, is_connect_err


def _probe_via_relay_bridge(
    proxy_cfg: dict[str, Any],
    probe_urls: list[str],
    *,
    relay_url: str,
    allow_local_relay: bool = False,
) -> tuple[dict[str, Any] | None, int | None, str | None, bool]:
    """Probe target proxy chained through ``relay_url`` via an ephemeral ProxyBridge.

    Returns ``(parsed, latency_ms, last_error, relay_hop_failed)``.
    """
    bridge = ProxyBridge(
        proxy_cfg,
        relay_mode="always",
        relay_url=relay_url,
        allow_local_relay=allow_local_relay,
    )
    parsed: dict[str, Any] | None = None
    last_error: str | None = None
    latency_ms: int | None = None
    relay_hop_failed = False
    try:
        bridge.start()
        with httpx.Client(
            proxy=bridge.url,
            timeout=12.0,
            trust_env=False,
            follow_redirects=True,
            headers={"Accept": "application/json", "User-Agent": "curl/8.7.1"},
        ) as client:
            for url in probe_urls:
                bridge.last_error = None
                started = time.perf_counter()
                try:
                    resp = client.get(url)
                    resp.raise_for_status()
                    parsed = _parse_probe_response(resp)
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    break
                except Exception as exc:  # noqa: BLE001
                    bridge_err = bridge.last_error
                    last_error = bridge_err or str(exc)
                    if bridge_err and bridge_err.startswith("连接系统代理"):
                        relay_hop_failed = True
                        break
                    if _is_proxy_auth_error(last_error) or (
                        bridge_err and ("系统代理拒绝" in bridge_err or "连接上游代理失败" in bridge_err)
                    ):
                        break
    except Exception as exc:  # noqa: BLE001
        last_error = bridge.last_error or str(exc)
        if last_error.startswith("连接系统代理"):
            relay_hop_failed = True
    finally:
        bridge.close()
    return parsed, latency_ms, last_error, relay_hop_failed


def check_proxy(
    protocol: str,
    host: str,
    port: int,
    username: str | None = None,
    password: str | None = None,
    *,
    channel: str | None = None,
    relay_mode: str | None = None,
    relay_url: str | None = None,
    allow_local_relay: bool = False,
) -> dict[str, Any]:
    failed: dict[str, Any] = {
        "status": "failed",
        "exit_ip": None,
        "country": None,
        "region": None,
        "city": None,
        "timezone": None,
        "locale": None,
        "latitude": None,
        "longitude": None,
        "latency_ms": None,
        "via_system_proxy": False,
        "system_proxy": None,
        "error": None,
    }
    try:
        plain_password = decrypt(password)
        proxy_url = _proxy_url(protocol, host, int(port), username or None, plain_password)
        clean_host = normalize_host(host)
        scheme = (protocol or "http").strip().lower()
        if scheme == "socks5h":
            scheme = "socks5"
        preproxy_port = proxy_settings.socks5_preproxy_port(scheme, clean_host)
    except ValueError as exc:
        failed["error"] = str(exc)
        return failed

    if preproxy_port is not None:
        eff_relay_mode = "always"
        sys_proxy = f"http://127.0.0.1:{preproxy_port}"
        can_relay = True
        allow_local_relay = True
    else:
        eff_relay_mode = proxy_settings.normalize_relay_mode(
            relay_mode if relay_mode is not None else db.get_setting("proxy_relay_mode", "auto"),
            default="auto",
        )
        sys_proxy = relay_url if relay_url is not None else _system_proxy_url()
        can_relay = proxy_settings.can_relay_target(
            clean_host, int(port), sys_proxy, allow_local=allow_local_relay
        )
    proxy_cfg = {
        "protocol": scheme,
        "host": clean_host,
        "port": int(port),
        "username": username or None,
        "password": plain_password,
    }

    probe_urls = _probe_urls_for_channel(channel)
    parsed: dict[str, Any] | None = None
    last_error: str | None = None
    latency_ms: int | None = None
    via_system_proxy = False
    tried_relay = False

    if eff_relay_mode == "always" and can_relay and sys_proxy:
        tried_relay = True
        parsed, latency_ms, last_error, _ = _probe_via_relay_bridge(
            proxy_cfg, probe_urls, relay_url=sys_proxy, allow_local_relay=allow_local_relay
        )
        if parsed is not None:
            via_system_proxy = True
            proxy_settings.mark_relay_hint(clean_host, int(port))
    elif eff_relay_mode == "auto" and can_relay and sys_proxy and proxy_settings.has_relay_hint(clean_host, int(port)):
        tried_relay = True
        parsed, latency_ms, last_error, relay_hop_failed = _probe_via_relay_bridge(
            proxy_cfg, probe_urls, relay_url=sys_proxy, allow_local_relay=allow_local_relay
        )
        if parsed is not None:
            via_system_proxy = True
            proxy_settings.mark_relay_hint(clean_host, int(port))
        elif relay_hop_failed:
            # System proxy appears unreachable now; fall back to direct once.
            proxy_settings.clear_relay_hint(clean_host, int(port))
            tried_relay = False
            parsed, latency_ms, last_error, _, _ = _probe_via_direct_client(proxy_url, probe_urls)
    else:
        connect_timeout = 5.0 if (eff_relay_mode == "auto" and can_relay and sys_proxy) else 12.0
        parsed, latency_ms, last_error, is_auth_err, is_connect_err = _probe_via_direct_client(
            proxy_url, probe_urls, connect_timeout=connect_timeout
        )
        if parsed is None and eff_relay_mode == "auto" and can_relay and sys_proxy and not is_auth_err and is_connect_err:
            tried_relay = True
            r_parsed, r_lat, r_err, relay_hop_failed = _probe_via_relay_bridge(
                proxy_cfg, probe_urls, relay_url=sys_proxy, allow_local_relay=allow_local_relay
            )
            if r_parsed is not None:
                parsed, latency_ms = r_parsed, r_lat
                via_system_proxy = True
                proxy_settings.mark_relay_hint(clean_host, int(port))
            elif r_err and not relay_hop_failed:
                # Surface the real target-proxy error reached through relay (e.g. wrong password)
                last_error = r_err

    if parsed is None or latency_ms is None:
        failed["error"] = _friendly_proxy_error(
            last_error,
            relay_mode=eff_relay_mode,
            sys_proxy=sys_proxy,
            tried_relay=tried_relay,
            can_relay=can_relay,
        )
        return failed

    result = _enrich_with_local_geo(parsed, latency_ms, allow_external_intel=(channel or "").strip().lower() != "ipify")
    result["via_system_proxy"] = via_system_proxy
    result["system_proxy"] = proxy_settings.redact_proxy_url(sys_proxy) if via_system_proxy else None
    return result


def cached_direct_ip(*, max_age: float | None = None) -> dict[str, Any] | None:
    """Return the freshest non-expired cached direct-IP probe result without any network I/O."""
    ttl = _DIRECT_CACHE_TTL_SEC if max_age is None else max(0.0, float(max_age))
    now = time.monotonic()
    with _direct_cache_lock:
        best: tuple[float, dict[str, Any]] | None = None
        for ts, item in _direct_cache.values():
            is_ok = bool(item.get("ok")) or item.get("status") in ("ok", "slow")
            if (now - ts) < ttl and is_ok:
                if best is None or ts > best[0]:
                    best = (ts, item)
        return dict(best[1]) if best else None


def has_fresh_direct_ip_failure(
    *,
    channel: str = "ipinfo",
    max_age: float | None = None,
) -> bool:
    """Return True if a recent direct-IP probe for the current system proxy failed within cooldown."""
    chan = (channel or "ipinfo").strip().lower() or "ipinfo"
    sys_proxy = _system_proxy_url()
    cache_key = f"{chan}|{sys_proxy or 'direct'}"
    ttl = _DIRECT_FAIL_CACHE_TTL_SEC if max_age is None else max(0.0, float(max_age))
    now = time.monotonic()
    with _direct_cache_lock:
        cached = _direct_cache.get(cache_key)
        if not cached:
            return False
        ts, item = cached
        return item.get("status") == "failed" and (now - ts) < ttl


def warm_direct_ip_async(channel: str = "ipinfo") -> None:
    """Refresh the host direct-IP cache asynchronously in a single deduplicated daemon thread."""
    global _direct_warm_inflight
    with _direct_warm_lock:
        if _direct_warm_inflight:
            return
        _direct_warm_inflight = True

    def _run() -> None:
        global _direct_warm_inflight
        try:
            check_direct_ip(channel=channel, force_refresh=False, timeout=2.5)
        except Exception:  # noqa: BLE001 - best-effort background warmup
            pass
        finally:
            with _direct_warm_lock:
                _direct_warm_inflight = False

    Thread(target=_run, daemon=True, name="moltskin-direct-ip-warm").start()


def _race_direct_probe_urls(
    probe_urls: list[str] | tuple[str, ...],
    *,
    candidate_proxy: str | None,
    timeout: float,
) -> tuple[dict[str, Any] | None, int | None, str | None]:
    """Probe direct-IP endpoints concurrently and return the first valid parsed response."""
    urls = list(probe_urls)
    if not urls:
        return None, None, "未配置探测地址"
    eff_timeout = max(0.8, float(timeout))

    def _probe_one(url: str) -> tuple[dict[str, Any], int]:
        client_kwargs: dict[str, Any] = {
            "timeout": eff_timeout,
            "trust_env": False,
            "follow_redirects": True,
            "headers": {"Accept": "application/json", "User-Agent": "curl/8.7.1"},
        }
        if candidate_proxy:
            client_kwargs["proxy"] = candidate_proxy
        started = time.perf_counter()
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url)
            resp.raise_for_status()
            parsed = _parse_probe_response(resp)
            latency_ms = int((time.perf_counter() - started) * 1000)
            return parsed, latency_ms

    if len(urls) == 1:
        try:
            parsed, latency_ms = _probe_one(urls[0])
            return parsed, latency_ms, None
        except Exception as exc:  # noqa: BLE001
            return None, None, str(exc)

    last_error: str | None = None
    fallback_result: tuple[dict[str, Any], int] | None = None
    pool = ThreadPoolExecutor(max_workers=min(4, len(urls)), thread_name_prefix="moltskin-ip-probe")
    futures = [pool.submit(_probe_one, u) for u in urls]
    try:
        for fut in as_completed(futures, timeout=eff_timeout + 0.5):
            try:
                parsed, latency_ms = fut.result()
                # Prefer geo-complete responses (country + timezone) so fast
                # IP-only endpoints like checkip.amazonaws.com / ipify do not
                # poison the 5-minute direct-IP cache with country=None.
                if parsed.get("country") and parsed.get("timezone"):
                    return parsed, latency_ms, None
                if fallback_result is None:
                    fallback_result = (parsed, latency_ms)
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
    except Exception as exc:  # noqa: BLE001 - TimeoutError or transient pool error
        last_error = last_error or str(exc)
    finally:
        for fut in futures:
            fut.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
    if fallback_result is not None:
        return fallback_result[0], fallback_result[1], None
    return None, None, last_error


def check_direct_ip(
    *,
    channel: str = "ipinfo",
    force_refresh: bool = False,
    timeout: float = 3.0,
    max_age: float | None = None,
    fail_max_age: float | None = None,
) -> dict[str, Any]:
    """Probe the host machine's system-network public exit IP & country (respecting OS system proxy).

    Caches both healthy responses (default 5 min) and failed probes (default 30s) per
    ``(channel, system_proxy)`` key and races endpoints concurrently so slow/offline
    networks never stall profile launch for 15-20s.
    """
    chan = (channel or "ipinfo").strip().lower() or "ipinfo"
    sys_proxy = _system_proxy_url()
    cache_key = f"{chan}|{sys_proxy or 'direct'}"
    ttl = _DIRECT_CACHE_TTL_SEC if max_age is None else max(0.0, float(max_age))
    fail_ttl = (
        min(ttl, _DIRECT_FAIL_CACHE_TTL_SEC)
        if fail_max_age is None
        else max(0.0, float(fail_max_age))
    )
    now = time.monotonic()
    if not force_refresh:
        with _direct_cache_lock:
            cached = _direct_cache.get(cache_key)
            if cached:
                ts, item = cached
                age = now - ts
                if item.get("status") == "failed":
                    if age < fail_ttl:
                        return dict(item)
                elif age < ttl:
                    return dict(item)

    probe_urls = _probe_urls_for_channel(chan)
    parsed: dict[str, Any] | None = None
    last_error: str | None = None
    latency_ms: int | None = None
    proxy_candidates: list[str | None] = [sys_proxy, None] if sys_proxy else [None]

    for candidate_proxy in proxy_candidates:
        if parsed is not None:
            break
        p_res, p_lat, p_err = _race_direct_probe_urls(
            probe_urls,
            candidate_proxy=candidate_proxy,
            timeout=timeout,
        )
        if p_res is not None and p_lat is not None:
            parsed, latency_ms = p_res, p_lat
            break
        if p_err:
            last_error = p_err

    if parsed is None or latency_ms is None:
        failed_result = {
            "status": "failed",
            "exit_ip": None,
            "country": None,
            "region": None,
            "city": None,
            "timezone": None,
            "locale": None,
            "latitude": None,
            "longitude": None,
            "latency_ms": None,
            "error": last_error or "无法探测本机公网出口 IP",
        }
        with _direct_cache_lock:
            _direct_cache[cache_key] = (time.monotonic(), dict(failed_result))
        return failed_result

    result = _enrich_with_local_geo(parsed, latency_ms, allow_external_intel=(chan != "ipify"))
    with _direct_cache_lock:
        if result["status"] in ("ok", "slow"):
            _direct_cache[cache_key] = (time.monotonic(), dict(result))
    return result


def check_system_proxy(*, channel: str = "ipinfo", timeout: float = 5.0) -> dict[str, Any]:
    """Inspect OS system proxy configuration and probe connectivity strictly through it."""
    sys_proxy = _system_proxy_url()
    redacted = proxy_settings.redact_proxy_url(sys_proxy)
    if not sys_proxy:
        return {
            "configured": False,
            "status": "unconfigured",
            "system_proxy": None,
            "exit_ip": None,
            "country": None,
            "region": None,
            "city": None,
            "timezone": None,
            "locale": None,
            "latency_ms": None,
            "error": "未检测到本机系统代理，请先在 Clash / Surge / v2rayN 等工具中开启系统代理",
        }
    chan = (channel or "ipinfo").strip().lower() or "ipinfo"
    probe_urls = _probe_urls_for_channel(chan)
    parsed, latency_ms, last_error = _race_direct_probe_urls(
        probe_urls,
        candidate_proxy=sys_proxy,
        timeout=timeout,
    )
    if parsed is None or latency_ms is None:
        return {
            "configured": True,
            "status": "failed",
            "system_proxy": redacted,
            "exit_ip": None,
            "country": None,
            "region": None,
            "city": None,
            "timezone": None,
            "locale": None,
            "latency_ms": None,
            "error": last_error or f"无法通过系统代理（{redacted}）访问外网",
        }
    result = _enrich_with_local_geo(parsed, latency_ms, allow_external_intel=(chan != "ipify"))
    result["configured"] = True
    result["system_proxy"] = redacted
    return result


def check_and_save(
    proxy: dict[str, Any],
    *,
    channel: str | None = None,
    exclude_profile_id: str | None = None,
    save_on_failure: bool = True,
) -> dict[str, Any]:
    result = check_proxy(
        proxy["protocol"],
        proxy["host"],
        proxy["port"],
        proxy.get("username"),
        proxy.get("password"),
        channel=channel,
    )
    is_ok = result["status"] in ("ok", "slow")
    if is_ok and not result.get("timezone") and result.get("country"):
        result["timezone"] = geoip.timezone_for_country(result.get("country")) or None
    language = geoip.locale_for_country(result.get("country"), result.get("locale"))
    if is_ok or save_on_failure:
        with db.session() as conn:
            conn.execute(
                "UPDATE proxies SET status=?, exit_ip=?, country=?, timezone=?, latitude=?, longitude=?, "
                "latency_ms=?, isp_org=?, ip_type=?, purity_score=?, usage_label=?, last_checked_at=?, updated_at=? WHERE id=?",
                (
                    result["status"],
                    result["exit_ip"],
                    result["country"],
                    result["timezone"],
                    result["latitude"],
                    result["longitude"],
                    result["latency_ms"],
                    result.get("isp_org"),
                    result.get("ip_type"),
                    result.get("purity_score"),
                    result.get("usage_label"),
                    db.now(),
                    db.now(),
                    proxy["id"],
                ),
            )
            # Keep auto-following profiles (`locale_auto = 1`) synchronized whenever the proxy's
            # exit region changes (e.g. rotating residential or switched upstream node), while
            # preserving explicit operator overrides (`locale_auto = 0`) and avoiding mutating
            # a profile mid-launch (`exclude_profile_id`).
            if is_ok and (result.get("timezone") or language):
                params: list[Any] = [
                    result.get("timezone") or "",
                    result.get("timezone") or "",
                    language or "",
                    language or "",
                    db.now(),
                    proxy["id"],
                ]
                extra_where = ""
                if exclude_profile_id:
                    extra_where = " AND id != ?"
                    params.append(exclude_profile_id)
                conn.execute(
                    "UPDATE profiles SET "
                    "browser_timezone = CASE WHEN ? != '' THEN ? ELSE browser_timezone END, "
                    "browser_language = CASE WHEN ? != '' THEN ? ELSE browser_language END, "
                    "updated_at = ? "
                    f"WHERE proxy_id = ? AND engine = 'chromium' AND COALESCE(locale_auto, 1) = 1{extra_where}",
                    tuple(params),
                )
    result["id"] = proxy["id"]
    return result
