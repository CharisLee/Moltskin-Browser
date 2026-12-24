"""BitBrowser Local API compatibility layer and opt-in loopback bridge (127.0.0.1:54345).

Translates standard BitBrowser local HTTP API calls (``/browser/open``,
``/browser/close``, ``/browser/list``, ``/browser/detail``, ``/browser/update``,
``/browser/update/partial``, ``/browser/delete``, ``/browser/pids``,
``/browser/pids/alive``, ``/windowbounds``, ``/health``) onto Moltskin's native
profile database, Chromium launcher, CDP endpoint reader, and window arranger.

Security invariants:
- The authenticated routes under ``/api/v1/compat/bitbrowser/*`` on the main
  daemon port are always available and governed by Moltskin Bearer tokens and
  explicit RBAC scopes (``browser-control`` / ``admin``).
- The legacy unauthenticated port bridge (default ``127.0.0.1:54345``) is
  STRICTLY opt-in (default OFF), binds exclusively to ``127.0.0.1``, validates
  loopback ``Host`` headers (anti-DNS-rebinding), and blocks cross-site browser
  requests (``Origin`` / ``Sec-Fetch-Site``) so web pages cannot drive local
  profiles.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock, Thread
from typing import Any
from urllib.parse import urlparse
import uuid

from moltskin._chromium import native as chromium_native

from . import (
    cdp,
    chromium_presets,
    config,
    cookies as cookie_store,
    db,
    default_browser,
    geoip,
    launcher,
    live_view,
    proxy_settings,
    recycle,
    security,
    window_manager,
)
from .secret_store import encrypt

BRIDGE_SETTING_KEY = "bitbrowser_compat_bridge"
DEFAULT_BRIDGE_PORT = 54345
MAX_BRIDGE_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB

_DIRECT_PROXY_TYPES = frozenset({"", "noproxy", "none", "no_proxy", "direct", "local"})


def _ok(data: Any = None) -> dict[str, Any]:
    return {"success": True, "data": data}


def _err(msg: str, data: Any = None) -> dict[str, Any]:
    return {"success": False, "msg": str(msg), "data": data}


def _core_major_version(version_str: str = "") -> str:
    raw = (version_str or "").strip()
    if not raw:
        try:
            _, default_ver, _ = chromium_native.build_catalog()
            raw = str(default_ver or "")
        except Exception:  # noqa: BLE001
            raw = ""
    m = re.match(r"(\d+)", raw)
    return m.group(1) if m else "159"


def _ostype_from_platform(chromium_platform: str) -> str:
    low = (chromium_platform or "").lower()
    if low.startswith("windows"):
        return "Win32"
    if low.startswith("macos"):
        return "MacIntel"
    if low.startswith("linux"):
        return "Linux x86_64"
    return "PC"


def _os_family_from_bitbrowser(bfp: dict[str, Any] | None) -> str:
    if not isinstance(bfp, dict):
        return "auto"
    return chromium_presets.infer_os_family(str(bfp.get("ostype") or bfp.get("os") or "")) or "auto"


def _profile_base_query() -> str:
    return """
        SELECT p.*,
               g.name AS group_name,
               px.protocol AS px_protocol,
               px.host AS px_host,
               px.port AS px_port,
               px.username AS px_username
        FROM profiles p
        LEFT JOIN groups g ON g.id = p.group_id
        LEFT JOIN proxies px ON px.id = p.proxy_id
    """


def _profile_seq_map(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT id FROM profiles WHERE id != ? ORDER BY created_at ASC, id ASC",
        (default_browser.DEFAULT_BROWSER_ID,),
    ).fetchall()
    return {str(r["id"]): idx for idx, r in enumerate(rows, start=1)}


def _resolve_profile(conn: sqlite3.Connection, ref: Any) -> sqlite3.Row | None:
    """Resolve a profile by Moltskin ID, 1-based seq integer, or exact/case-insensitive name."""
    if ref is None:
        return None
    raw = str(ref).strip()
    if not raw:
        return None
    row = conn.execute(_profile_base_query() + " WHERE p.id = ?", (raw,)).fetchone()
    if row is not None:
        return row
    if raw.isdigit():
        seq_num = int(raw)
        if seq_num >= 1:
            seq_row = conn.execute(
                _profile_base_query() + " WHERE p.id != ? ORDER BY p.created_at ASC, p.id ASC LIMIT 1 OFFSET ?",
                (default_browser.DEFAULT_BROWSER_ID, seq_num - 1),
            ).fetchone()
            if seq_row is not None:
                return seq_row
    row = conn.execute(_profile_base_query() + " WHERE LOWER(p.name) = LOWER(?) LIMIT 1", (raw,)).fetchone()
    return row


def serialize_bitbrowser_profile(row: sqlite3.Row, *, seq: int = 1) -> dict[str, Any]:
    """Serialize a Moltskin profile row into BitBrowser's standard JSON profile schema (no plaintext secrets)."""
    keys = set(row.keys())
    px_host = row["px_host"] if "px_host" in keys else ""
    px_proto = row["px_protocol"] if "px_protocol" in keys else ""
    px_port = row["px_port"] if "px_port" in keys else ""
    px_user = row["px_username"] if "px_username" in keys else ""
    group_name = row["group_name"] if "group_name" in keys else ""

    startup_urls: list[str] = []
    try:
        parsed_urls = json.loads(row["startup_urls"] or "[]")
        if isinstance(parsed_urls, list):
            startup_urls = [str(u) for u in parsed_urls if u]
    except (TypeError, ValueError):
        startup_urls = []

    return {
        "id": row["id"],
        "seq": int(seq),
        "name": row["name"] or "",
        "groupId": row["group_id"] or "",
        "groupName": group_name or "",
        "remark": row["remark"] or "",
        "userName": row["account_username"] or "",
        "proxyMethod": 2,
        "proxyType": (px_proto or "noproxy") if px_host else "noproxy",
        "host": px_host or "",
        "port": str(px_port) if px_port else "",
        "proxyUserName": px_user or "",
        "url": startup_urls[0] if startup_urls else "",
        "extraUrl": startup_urls[1:] if len(startup_urls) > 1 else [],
        "status": 1 if row["status"] == "running" else 0,
        "createdTime": row["created_at"] or "",
        "browserFingerPrint": {
            "coreVersion": _core_major_version(row["chromium_version"] or ""),
            "ostype": _ostype_from_platform(row["chromium_platform"] or ""),
            "userAgent": row["chromium_user_agent"] or "",
        },
    }


def _resolve_or_create_group(conn: sqlite3.Connection, group_id: str, group_name: str, ts: str) -> str | None:
    if group_id:
        found = conn.execute("SELECT id FROM groups WHERE id=?", (group_id,)).fetchone()
        if found is not None:
            return str(found["id"])
    if group_name:
        clean = group_name.strip()[:80]
        found = conn.execute("SELECT id FROM groups WHERE LOWER(name)=LOWER(?)", (clean,)).fetchone()
        if found is not None:
            return str(found["id"])
        new_gid = f"gp_{uuid.uuid4().hex[:12]}"
        conn.execute("INSERT INTO groups(id, name, created_at, updated_at) VALUES (?, ?, ?, ?)", (new_gid, clean, ts, ts))
        return new_gid
    return None


def _resolve_or_create_proxy(conn: sqlite3.Connection, body: dict[str, Any], ts: str) -> tuple[str | None, bool, str | None]:
    """Parse BitBrowser proxy fields. Returns (proxy_id, should_update_proxy_col, error_message)."""
    has_proxy_fields = any(
        k in body for k in ("proxyType", "host", "port", "proxyUserName", "proxyPassword")
    )
    if not has_proxy_fields:
        return None, False, None

    ptype = str(body.get("proxyType") or "").strip().lower()
    host = str(body.get("host") or "").strip()
    raw_port = body.get("port")
    username = str(body.get("proxyUserName") or "").strip()
    password = str(body.get("proxyPassword") or "").strip()

    if ptype in _DIRECT_PROXY_TYPES and not host:
        return None, True, None
    if ptype in _DIRECT_PROXY_TYPES and ptype != "":
        return None, True, None
    if not host:
        return None, True, None

    proto = "socks5" if ptype in ("socks5", "socks5h") else (ptype or "http")
    if proto not in ("http", "https", "socks5"):
        return None, False, f"不支持的 proxyType：{proto}（支持 noproxy / http / https / socks5）"
    try:
        host = proxy_settings.normalize_host(host)
    except ValueError as exc:
        return None, False, f"代理主机无效：{exc}"
    try:
        port = int(str(raw_port).strip())
    except (TypeError, ValueError):
        return None, False, "代理端口必须是 1-65535 的整数"
    if not (1 <= port <= 65535):
        return None, False, "代理端口必须是 1-65535 的整数"

    existing = conn.execute(
        "SELECT id FROM proxies WHERE LOWER(protocol)=? AND LOWER(host)=? AND port=? AND COALESCE(username,'')=? LIMIT 1",
        (proto, host.lower(), port, username),
    ).fetchone()
    if existing is not None:
        if password:
            conn.execute(
                "UPDATE proxies SET password=?, updated_at=? WHERE id=?",
                (encrypt(password), ts, existing["id"]),
            )
        return str(existing["id"]), True, None

    px_id = f"px_{uuid.uuid4().hex[:12]}"
    conn.execute(
        "INSERT INTO proxies(id, name, protocol, host, port, username, password, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            px_id,
            f"{host}:{port}",
            proto,
            host,
            port,
            username or None,
            encrypt(password) if password else None,
            ts,
            ts,
        ),
    )
    return px_id, True, None


def _extract_startup_urls(body: dict[str, Any]) -> tuple[list[str] | None, str | None]:
    if "url" not in body and "extraUrl" not in body and "openTabs" not in body:
        return None, None
    raw_urls: list[str] = []
    if body.get("url"):
        raw_urls.append(str(body["url"]).strip())
    for key in ("extraUrl", "openTabs"):
        val = body.get(key)
        if isinstance(val, list):
            raw_urls.extend(str(x).strip() for x in val if x and str(x).strip())
        elif isinstance(val, str) and val.strip():
            raw_urls.extend(p.strip() for p in re.split(r"[\s,，;；]+", val) if p.strip())
    normalized = []
    for u in raw_urls:
        if not u:
            continue
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
            u = "https://" + u
        if u not in normalized:
            normalized.append(u)
    try:
        return config.validate_startup_urls(normalized), None
    except ValueError as exc:
        return None, f"起始页网址无效：{exc}"


# ---------------------------------------------------------------------------
# BitBrowser Local API Operations
# ---------------------------------------------------------------------------


class ProfileACLDeniedError(PermissionError):
    """Raised when a scoped token with a profile allowlist targets a disallowed profile."""

    def __init__(self, profile_id: str, message: str) -> None:
        super().__init__(message)
        self.profile_id = profile_id


def _assert_profile_allowed(profile_id: str, allowed_profile_ids: frozenset[str] | None) -> None:
    if allowed_profile_ids is not None and profile_id not in allowed_profile_ids:
        raise ProfileACLDeniedError(
            profile_id,
            f"当前 token 无权访问环境 {profile_id}（受限范围：{len(allowed_profile_ids)} 个指定环境）",
        )


def op_health(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return _ok({"status": "ok", "engine": "moltskin", "compat": "bitbrowser"})


def op_browser_list(
    payload: dict[str, Any] | None = None,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    try:
        page = max(0, int(body.get("page", 0) or 0))
    except (TypeError, ValueError):
        page = 0
    try:
        page_size = max(1, min(200, int(body.get("pageSize", 20) or 20)))
    except (TypeError, ValueError):
        page_size = 20

    name_q = str(body.get("name") or "").strip().lower()
    group_id = str(body.get("groupId") or "").strip()
    seq_filter = body.get("seq")

    with db.session() as conn:
        seq_map = _profile_seq_map(conn)
        rows = conn.execute(
            _profile_base_query() + " WHERE p.id != ? ORDER BY p.created_at DESC, p.id DESC",
            (default_browser.DEFAULT_BROWSER_ID,),
        ).fetchall()

    filtered = []
    for r in rows:
        if allowed_profile_ids is not None and str(r["id"]) not in allowed_profile_ids:
            continue
        seq = seq_map.get(str(r["id"]), 0)
        if name_q and name_q not in str(r["name"] or "").lower():
            continue
        if group_id and str(r["group_id"] or "") != group_id:
            continue
        if seq_filter not in (None, ""):
            try:
                if seq != int(seq_filter):
                    continue
            except (TypeError, ValueError):
                continue
        filtered.append((r, seq))

    total = len(filtered)
    start = page * page_size
    chunk = filtered[start : start + page_size]
    items = [serialize_bitbrowser_profile(r, seq=seq) for r, seq in chunk]
    return _ok({"page": page, "pageSize": page_size, "totalNum": total, "list": items})


def op_browser_detail(
    payload: dict[str, Any] | None = None,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    ref = body.get("id") or body.get("name") or body.get("seq")
    with db.session() as conn:
        row = _resolve_profile(conn, ref)
        if row is None:
            return _err("窗口不存在")
        _assert_profile_allowed(str(row["id"]), allowed_profile_ids)
        seq = _profile_seq_map(conn).get(str(row["id"]), 1)
    return _ok(serialize_bitbrowser_profile(row, seq=seq))


def op_browser_open(
    payload: dict[str, Any] | None = None,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    ref = body.get("id") or body.get("name") or body.get("seq")
    if ref in (None, ""):
        return _err("缺少窗口 id")

    with db.session() as conn:
        row = _resolve_profile(conn, ref)
        if row is None:
            return _err(f"窗口不存在：{ref}")
        profile_id = str(row["id"])
        _assert_profile_allowed(profile_id, allowed_profile_ids)
        seq = _profile_seq_map(conn).get(profile_id, 1)
        active = launcher._active_session(conn, profile_id)

    if active is not None and not launcher._session_alive(active):
        launcher._recover_exit(active, "PROCESS_GONE", "进程已退出")
        active = None

    if active is None:
        try:
            launcher.launch(profile_id, actor="bitbrowser-compat")
        except launcher.LaunchError as exc:
            return _err(exc.message)

    with db.session() as conn:
        row = conn.execute(_profile_base_query() + " WHERE p.id=?", (profile_id,)).fetchone()
        active = launcher._active_session(conn, profile_id)

    if row is None:
        return _err("窗口不存在")

    pid = int(active["pid"]) if (active is not None and active["pid"]) else 0
    ws_url = ""
    http_addr = ""
    try:
        profile_dir = config.stored_profile_directory(profile_id, row["user_data_dir"])
        port, ws_path = cdp.read_devtools_endpoint(profile_dir, timeout=8.0)
        ws_url = f"ws://127.0.0.1:{port}{ws_path}"
        http_addr = f"127.0.0.1:{port}"
    except Exception:  # noqa: BLE001 - still return pid/meta if test stub has no DevToolsActivePort
        pass

    return _ok(
        {
            "id": profile_id,
            "ws": ws_url,
            "http": http_addr,
            "coreVersion": _core_major_version(row["chromium_version"] or ""),
            "driver": "",
            "seq": seq,
            "name": row["name"] or "",
            "remark": row["remark"] or "",
            "groupId": row["group_id"] or "",
            "pid": pid,
        }
    )


def op_browser_close(
    payload: dict[str, Any] | None = None,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    refs: list[Any] = []
    if isinstance(body.get("ids"), list) and body["ids"]:
        refs.extend(body["ids"])
    elif body.get("id") not in (None, ""):
        refs.append(body["id"])
    elif body.get("name") not in (None, ""):
        refs.append(body["name"])
    elif body.get("seq") not in (None, ""):
        refs.append(body["seq"])
    if not refs:
        return _err("缺少窗口 id")

    resolved_targets: list[tuple[str, Any]] = []
    with db.session() as conn:
        for ref in refs:
            row = _resolve_profile(conn, ref)
            if row is None:
                continue
            profile_id = str(row["id"])
            _assert_profile_allowed(profile_id, allowed_profile_ids)
            resolved_targets.append((profile_id, launcher._active_session(conn, profile_id)))

    closed: list[str] = []
    for profile_id, active in resolved_targets:
        if active is not None:
            live_view.live_manager.stop(profile_id)
            try:
                launcher.stop(active["id"], actor="bitbrowser-compat")
            except launcher.LaunchError:
                pass
        closed.append(profile_id)

    if not closed:
        return _err("未找到指定窗口")
    return _ok({"id": closed[0], "ids": closed, "closed": True})


def _apply_cookies_if_present(profile_dir: Path, raw_cookie: Any, running: bool) -> str | None:
    if raw_cookie in (None, "", []):
        return None
    if running:
        return "窗口正在运行，无法直接写入 Cookie（请先关闭窗口）"
    try:
        parsed, _ = cookie_store.parse_payload(raw_cookie)
        if parsed:
            cookie_store.write_cookies(profile_dir, parsed, mode="replace", engine="chromium")
        return None
    except cookie_store.CookieImportError as exc:
        return f"Cookie 格式无效：{exc}"


def op_browser_update(
    payload: dict[str, Any] | None = None,
    *,
    partial: bool = False,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Create a profile (when ``id``/``ids`` omitted) or update existing profile(s)."""
    body = payload if isinstance(payload, dict) else {}
    ts = db.now()

    target_refs: list[Any] = []
    if partial and isinstance(body.get("ids"), list) and body["ids"]:
        target_refs = list(body["ids"])
    elif body.get("id") not in (None, ""):
        target_refs = [body["id"]]

    if not target_refs and allowed_profile_ids is not None:
        raise ProfileACLDeniedError("", "当前受限环境白名单 token 不允许创建新环境")

    urls, url_err = _extract_startup_urls(body)
    if url_err:
        return _err(url_err)

    bfp = body.get("browserFingerPrint") if isinstance(body.get("browserFingerPrint"), dict) else {}
    custom_ua = str(bfp.get("userAgent") or "").strip()
    if custom_ua:
        try:
            custom_ua = config.validate_chromium_user_agent(custom_ua)
        except ValueError as exc:
            return _err(f"User-Agent 无效：{exc}")

    parsed_cookies: list[dict[str, Any]] | None = None
    if body.get("cookie") not in (None, "", []):
        try:
            parsed_cookies, _ = cookie_store.parse_payload(body.get("cookie"))
        except cookie_store.CookieImportError as exc:
            return _err(f"Cookie 格式无效：{exc}")

    # Create new profile when no id/ids specified
    if not target_refs:
        raw_name = str(body.get("name") or "").strip()[:120] or f"BitAPI-{uuid.uuid4().hex[:6]}"
        with db.session() as conn:
            profile_limit = int(db.get_setting("profile_limit", 200) or 0)
            cur_cnt = default_browser.count_user_profiles(conn)
            if profile_limit > 0 and cur_cnt >= profile_limit:
                return _err(f"已达环境数量上限（{profile_limit}）")

            group_id = _resolve_or_create_group(
                conn,
                str(body.get("groupId") or "").strip(),
                str(body.get("groupName") or "").strip(),
                ts,
            )
            proxy_id, _, px_err = _resolve_or_create_proxy(conn, body, ts)
            if px_err:
                conn.rollback()
                return _err(px_err)

            px_country = ""
            px_tz = ""
            if proxy_id:
                p_geo = conn.execute("SELECT country, timezone FROM proxies WHERE id=?", (proxy_id,)).fetchone()
                if p_geo is not None:
                    px_country = p_geo["country"] or ""
                    px_tz = p_geo["timezone"] or ""

            try:
                existing_hw = chromium_presets.load_existing_hardware_signatures(conn)
                preset = chromium_presets.generate_chromium_preset(
                    _os_family_from_bitbrowser(bfp),
                    proxy_country=px_country,
                    proxy_timezone=px_tz,
                    exclude_signatures=existing_hw or None,
                )
            except ValueError as exc:
                conn.rollback()
                return _err(str(exc))

            profile_id = f"pf_{uuid.uuid4().hex[:12]}"
            final_name = db.available_profile_name(conn, raw_name)
            user_data_dir = config.PROFILES_DIR / profile_id
            user_data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

            acc_user = str(body.get("userName") or "").strip()[:160]
            acc_pass = str(body.get("password") or "")[:512]
            totp_raw = str(body.get("faSecretKey") or "").strip()[:512]
            remark = str(body.get("remark") or "")
            eff_tz = px_tz
            eff_lang = geoip.locale_for_country(px_country) or "" if px_country else ""
            startup_urls = urls or []

            conn.execute(
                "INSERT INTO profiles(id, name, group_id, proxy_id, tags, remark, os, "
                "fingerprint, user_data_dir, headless, status, created_at, updated_at, "
                "engine, local_fonts, media_capture, geolocation, webrtc_policy, "
                "startup_page, startup_urls, block_images, "
                "social_platform, account_username, account_password, totp_secret, "
                "chromium_hardware_concurrency, chromium_device_memory, "
                "browser_language, browser_timezone, locale_auto, browser_window_size, chromium_screen, "
                "chromium_platform, chromium_webgl, chromium_canvas_noise, chromium_audio_noise, chromium_user_agent) "
                "VALUES (?, ?, ?, ?, '[]', ?, 'native', '{}', ?, 0, 'ready', ?, ?, 'chromium', "
                "'standard', 'standard', ?, ?, ?, ?, 0, '', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
                (
                    profile_id,
                    final_name,
                    group_id,
                    proxy_id,
                    remark,
                    str(user_data_dir),
                    ts,
                    ts,
                    preset.get("geolocation") or "standard",
                    "proxy" if proxy_id else (preset.get("webrtc_policy") or "standard"),
                    "custom" if startup_urls else "default",
                    json.dumps(startup_urls, ensure_ascii=False),
                    acc_user,
                    encrypt(acc_pass) or "" if acc_pass else "",
                    encrypt(totp_raw) or "" if totp_raw else "",
                    int(preset.get("chromium_hardware_concurrency") or 0),
                    int(preset.get("chromium_device_memory") or 0),
                    eff_lang,
                    eff_tz,
                    preset.get("browser_window_size") or "",
                    preset.get("chromium_screen") or "",
                    preset.get("chromium_platform") or "",
                    preset.get("chromium_webgl") or "",
                    int(preset.get("chromium_canvas_noise", 1)),
                    int(preset.get("chromium_audio_noise", 1)),
                    custom_ua or preset.get("chromium_user_agent") or "",
                ),
            )
            if parsed_cookies:
                cookie_store.write_cookies(user_data_dir, parsed_cookies, mode="replace", engine="chromium")
            row = conn.execute(_profile_base_query() + " WHERE p.id=?", (profile_id,)).fetchone()
            seq = _profile_seq_map(conn).get(profile_id, 1)

        db.log("compat.bitbrowser.create", profile_id, {"name": final_name})
        return _ok(serialize_bitbrowser_profile(row, seq=seq))

    # Update existing profile(s)
    updated_items: list[dict[str, Any]] = []
    with db.session() as conn:
        resolved_rows: list[sqlite3.Row] = []
        for ref in target_refs:
            row = _resolve_profile(conn, ref)
            if row is None:
                return _err(f"窗口不存在：{ref}")
            _assert_profile_allowed(str(row["id"]), allowed_profile_ids)
            resolved_rows.append(row)

        proxy_id, should_update_proxy, px_err = _resolve_or_create_proxy(conn, body, ts)
        if px_err:
            return _err(px_err)
        group_touched = "groupId" in body or "groupName" in body
        group_id = (
            _resolve_or_create_group(
                conn,
                str(body.get("groupId") or "").strip(),
                str(body.get("groupName") or "").strip(),
                ts,
            )
            if group_touched
            else None
        )

        for row in resolved_rows:
            pid = str(row["id"])
            sets: list[str] = ["updated_at=?"]
            params: list[Any] = [ts]

            if "name" in body and str(body["name"] or "").strip():
                sets.append("name=?")
                params.append(str(body["name"]).strip()[:120])
            if "remark" in body:
                sets.append("remark=?")
                params.append(str(body.get("remark") or ""))
            if group_touched:
                sets.append("group_id=?")
                params.append(group_id)
            if should_update_proxy:
                sets.append("proxy_id=?")
                params.append(proxy_id)
            if "userName" in body:
                sets.append("account_username=?")
                params.append(str(body.get("userName") or "").strip()[:160])
            if "password" in body and body.get("password"):
                sets.append("account_password=?")
                params.append(encrypt(str(body["password"])[:512]) or "")
            if "faSecretKey" in body and body.get("faSecretKey"):
                sets.append("totp_secret=?")
                params.append(encrypt(str(body["faSecretKey"]).strip()[:512]) or "")
            if urls is not None:
                sets.append("startup_urls=?")
                params.append(json.dumps(urls, ensure_ascii=False))
                sets.append("startup_page=?")
                params.append("custom" if urls else "default")
            if custom_ua:
                sets.append("chromium_user_agent=?")
                params.append(custom_ua)

            params.append(pid)
            conn.execute(f"UPDATE profiles SET {', '.join(sets)} WHERE id=?", params)

            if parsed_cookies:
                if row["status"] == "running":
                    return _err("窗口正在运行，无法直接写入 Cookie（请先关闭窗口）")
                udir = Path(row["user_data_dir"] or (config.PROFILES_DIR / pid))
                udir.mkdir(mode=0o700, parents=True, exist_ok=True)
                cookie_store.write_cookies(udir, parsed_cookies, mode="replace", engine="chromium")

            fresh = conn.execute(_profile_base_query() + " WHERE p.id=?", (pid,)).fetchone()
            seq = _profile_seq_map(conn).get(pid, 1)
            updated_items.append(serialize_bitbrowser_profile(fresh, seq=seq))

    db.log("compat.bitbrowser.update", updated_items[0]["id"] if updated_items else None, {"count": len(updated_items)})
    if partial and len(updated_items) > 1:
        return _ok({"updated": len(updated_items), "list": updated_items})
    return _ok(updated_items[0] if updated_items else None)


def op_browser_delete(
    payload: dict[str, Any] | None = None,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    refs: list[Any] = []
    if isinstance(body.get("ids"), list) and body["ids"]:
        refs.extend(body["ids"])
    elif body.get("id") not in (None, ""):
        refs.append(body["id"])
    elif body.get("name") not in (None, ""):
        refs.append(body["name"])
    elif body.get("seq") not in (None, ""):
        refs.append(body["seq"])
    if not refs:
        return _err("缺少窗口 id")

    resolved_pids: list[str] = []
    with db.session() as conn:
        for ref in refs:
            row = _resolve_profile(conn, ref)
            if row is None:
                continue
            pid = str(row["id"])
            _assert_profile_allowed(pid, allowed_profile_ids)
            resolved_pids.append(pid)

    deleted: list[str] = []
    for pid in resolved_pids:
        try:
            recycle.archive(pid)
            deleted.append(pid)
        except Exception as exc:  # noqa: BLE001
            detail = getattr(exc, "detail", None)
            msg = detail.get("message") if isinstance(detail, dict) else str(exc)
            return _err(msg or "删除失败")

    if not deleted:
        return _err("未找到指定窗口")
    return _ok({"deleted": True, "ids": deleted})


def op_browser_pids(
    payload: dict[str, Any] | None = None,
    *,
    alive_only: bool = False,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    req_ids = [str(x).strip() for x in (body.get("ids") or []) if str(x).strip()] if isinstance(body.get("ids"), list) else []

    with db.session() as conn:
        if req_ids:
            resolved_ids = []
            for ref in req_ids:
                r = _resolve_profile(conn, ref)
                if r is not None:
                    pid_s = str(r["id"])
                    _assert_profile_allowed(pid_s, allowed_profile_ids)
                    resolved_ids.append(pid_s)
            if not resolved_ids:
                return _ok({})
            rows = conn.execute(
                f"SELECT * FROM sessions WHERE profile_id IN ({','.join('?' for _ in resolved_ids)}) "
                "AND state IN ('starting','running') ORDER BY started_at DESC",
                resolved_ids,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE state IN ('starting','running') ORDER BY started_at DESC"
            ).fetchall()

    result: dict[str, int] = {}
    for sess in rows:
        pid_key = str(sess["profile_id"])
        if allowed_profile_ids is not None and pid_key not in allowed_profile_ids:
            continue
        if pid_key in result:
            continue
        if alive_only and not launcher._session_alive(sess):
            continue
        os_pid = int(sess["pid"] or 0)
        if os_pid > 0:
            result[pid_key] = os_pid
    return _ok(result)


def op_windowbounds(
    payload: dict[str, Any] | None = None,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    layout_type = str(body.get("type") or "box").strip().lower()
    layout = "cascade" if layout_type == "diagonal" else "grid"

    target_ids: list[str] | None = None
    refs: list[Any] = []
    if isinstance(body.get("ids"), list) and body["ids"]:
        refs.extend(body["ids"])
    elif isinstance(body.get("seqlist"), list) and body["seqlist"]:
        refs.extend(body["seqlist"])
    if refs:
        with db.session() as conn:
            target_ids = []
            for ref in refs:
                r = _resolve_profile(conn, ref)
                if r is not None:
                    pid_s = str(r["id"])
                    _assert_profile_allowed(pid_s, allowed_profile_ids)
                    target_ids.append(pid_s)
    elif allowed_profile_ids is not None:
        target_ids = sorted(allowed_profile_ids)

    try:
        cols = int(body["col"]) if body.get("col") not in (None, "", 0) else None
    except (TypeError, ValueError):
        cols = None

    arranged = window_manager.arrange_browser_windows(
        profile_ids=target_ids,
        layout=layout,
        cols=cols,
    )
    ok_count = sum(1 for item in arranged if item.get("ok"))
    return _ok({"count": ok_count, "items": arranged})


def dispatch_compat_path(path: str, payload: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
    """Route a normalized BitBrowser compat path (e.g. ``/browser/open``) to its handler."""
    clean = "/" + (path or "").strip().strip("/")
    handlers = {
        "/health": op_health,
        "/browser/list": op_browser_list,
        "/browser/detail": op_browser_detail,
        "/browser/open": op_browser_open,
        "/browser/close": op_browser_close,
        "/browser/update": lambda p: op_browser_update(p, partial=False),
        "/browser/update/partial": lambda p: op_browser_update(p, partial=True),
        "/browser/delete": op_browser_delete,
        "/browser/pids": lambda p: op_browser_pids(p, alive_only=False),
        "/browser/pids/alive": lambda p: op_browser_pids(p, alive_only=True),
        "/windowbounds": op_windowbounds,
    }
    fn = handlers.get(clean)
    if fn is None:
        return 404, _err(f"不支持的 BitBrowser 兼容接口：{clean}")
    return 200, fn(payload or {})


# ---------------------------------------------------------------------------
# Opt-in Loopback-Only Bridge Server (default OFF, 127.0.0.1:54345)
# ---------------------------------------------------------------------------


def load_bridge_config() -> dict[str, Any]:
    raw = db.get_setting(BRIDGE_SETTING_KEY, None)
    enabled = False
    port = DEFAULT_BRIDGE_PORT
    if isinstance(raw, dict):
        enabled = bool(raw.get("enabled", False))
        try:
            p = int(raw.get("port", DEFAULT_BRIDGE_PORT))
            if 1024 <= p <= 65535:
                port = p
        except (TypeError, ValueError):
            port = DEFAULT_BRIDGE_PORT
    return {"enabled": enabled, "port": port}


def save_bridge_config(enabled: bool, port: int) -> dict[str, Any]:
    if not isinstance(port, int) or not (1024 <= port <= 65535):
        raise ValueError("兼容端口必须是 1024-65535 之间的整数")
    cfg = {"enabled": bool(enabled), "port": int(port)}
    db.set_setting(BRIDGE_SETTING_KEY, cfg)
    return cfg


class _ReusableLoopbackHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_bridge_handler(bound_port: int):
    allowed_hosts = {
        f"127.0.0.1:{bound_port}",
        f"localhost:{bound_port}",
        f"[::1]:{bound_port}",
        "127.0.0.1",
        "localhost",
    }

    class _BitBrowserBridgeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def _check_local_guards(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host and host not in allowed_hosts:
                self._send_json(403, _err("非法的 Host 请求头"))
                return False
            origin = (self.headers.get("Origin") or "").strip()
            if origin and not security.is_allowed_origin(origin):
                self._send_json(403, _err("禁止跨站 Origin 访问本地 BitBrowser 兼容端口"))
                return False
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if fetch_site == "cross-site":
                self._send_json(403, _err("禁止跨站浏览器页面调用本地兼容端口"))
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_local_guards():
                return
            path = urlparse(self.path).path
            if path in ("/", "/health"):
                self._send_json(200, op_health())
                return
            self._send_json(404, _err(f"不支持的 GET 接口：{path}"))

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_local_guards():
                return
            try:
                content_len = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send_json(400, _err("无效的 Content-Length"))
                return
            if content_len < 0 or content_len > MAX_BRIDGE_BODY_BYTES:
                self._send_json(413, _err("请求体超过 2 MB 限制"))
                return
            raw_body = self.rfile.read(content_len) if content_len > 0 else b""
            payload: dict[str, Any] = {}
            if raw_body.strip():
                try:
                    parsed = json.loads(raw_body.decode("utf-8"))
                    if not isinstance(parsed, dict):
                        self._send_json(400, _err("请求体必须是 JSON 对象"))
                        return
                    payload = parsed
                except (UnicodeDecodeError, ValueError):
                    self._send_json(400, _err("请求体不是有效的 JSON"))
                    return
            path = urlparse(self.path).path
            status, body = dispatch_compat_path(path, payload)
            self._send_json(status, body)

    return _BitBrowserBridgeHandler


class BitBrowserBridgeManager:
    """Manages the optional 127.0.0.1:<port> BitBrowser compatibility listener."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._server: _ReusableLoopbackHTTPServer | None = None
        self._thread: Thread | None = None
        self._port: int | None = None
        self._last_error: str = ""

    def start(self, port: int = DEFAULT_BRIDGE_PORT) -> dict[str, Any]:
        with self._lock:
            if self._server is not None and self._port == port:
                return self._status_locked()
            self._stop_locked()
            try:
                srv = _ReusableLoopbackHTTPServer(("127.0.0.1", int(port)), _make_bridge_handler(int(port)))
                actual_port = int(srv.server_address[1])
                srv.RequestHandlerClass = _make_bridge_handler(actual_port)
            except OSError as exc:
                self._last_error = f"无法监听 127.0.0.1:{port}：{exc}"
                raise ValueError(self._last_error) from exc
            t = Thread(target=srv.serve_forever, name=f"moltskin-bitbrowser-bridge-{actual_port}", daemon=True)
            t.start()
            self._server = srv
            self._thread = t
            self._port = actual_port
            self._last_error = ""
            return self._status_locked()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
            return self._status_locked()

    def _stop_locked(self) -> None:
        srv = self._server
        thr = self._thread
        self._server = None
        self._thread = None
        self._port = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                srv.server_close()
            except Exception:  # noqa: BLE001
                pass
        if thr is not None and thr.is_alive():
            thr.join(timeout=2.0)

    def sync_from_db(self) -> dict[str, Any]:
        cfg = load_bridge_config()
        if cfg["enabled"]:
            try:
                return self.start(cfg["port"])
            except ValueError:
                return self.status()
        return self.stop()

    def _status_locked(self) -> dict[str, Any]:
        cfg = load_bridge_config()
        running = self._server is not None and self._thread is not None and self._thread.is_alive()
        port = self._port if running else cfg["port"]
        return {
            "enabled": bool(cfg["enabled"]),
            "running": running,
            "host": "127.0.0.1",
            "port": port,
            "bridge_url": f"http://127.0.0.1:{port}",
            "auth_compat_base": "/api/v1/compat/bitbrowser",
            "last_error": self._last_error,
            "endpoints": [
                "/health",
                "/browser/list",
                "/browser/detail",
                "/browser/open",
                "/browser/close",
                "/browser/update",
                "/browser/update/partial",
                "/browser/delete",
                "/browser/pids",
                "/browser/pids/alive",
                "/windowbounds",
            ],
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()


bridge = BitBrowserBridgeManager()
