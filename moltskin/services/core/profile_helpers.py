"""Profile serialization, engine/proxy validation, and running-session helper utilities."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from fastapi import HTTPException, Request

from moltskin._chromium import native as chromium_native
from moltskin._platforms import current as host_platform

from . import (
    cdp,
    chromium,
    chromium_presets,
    config,
    db,
    launcher,
    memory_governor,
    social_accounts,
    vault as secret_vault,
)
from .proxy_settings import chromium_proxy_server
from .schemas import ChromiumWindowSettings

# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def new_id(prefix: str) -> str:
    return f"{prefix}_{os.urandom(6).hex()}"


def profile_query() -> str:
    return """
        SELECT p.*,
               g.name  AS group_name,
               COALESCE(pm.module, '') AS module_key,
               ep.name AS email_profile_name,
               ep.social_platform AS email_profile_platform,
               ep.account_username AS email_profile_account,
               px.name AS proxy_name,
               px.exit_ip AS proxy_exit_ip,
               px.country AS proxy_country,
               px.timezone AS proxy_timezone,
               px.latitude AS proxy_latitude,
               px.longitude AS proxy_longitude,
               px.latency_ms AS proxy_latency,
               px.status AS proxy_status
        FROM profiles p
        LEFT JOIN groups g ON g.id = p.group_id
        LEFT JOIN profile_modules pm ON pm.profile_id = p.id
        LEFT JOIN profiles ep ON ep.id = p.email_profile_id
        LEFT JOIN proxies px ON px.id = p.proxy_id
    """


def _js_platform_for_preset(chromium_platform: str) -> tuple[str | None, str | None]:
    if not chromium_platform:
        return None, None
    parts = chromium_platform.split(":")
    family = parts[0] if parts else ""
    arch = parts[2] if len(parts) > 2 else "x86_64"
    if family == "windows":
        return "windows", "Win32"
    if family == "macos":
        return "macos", "MacIntel"
    if family == "linux":
        return "linux", ("Linux aarch64" if arch == "arm64" else "Linux x86_64")
    if family in ("android", "ios"):
        # The selected mobile OS is known, the JS platform has not been measured.
        return family, None
    return None, None


def _parse_chromium_screen(spec: str) -> tuple[str | None, int | None]:
    if not spec:
        return None, None
    main_part = spec.split("|", 1)[0].split("@", 1)[0]
    pieces = main_part.split("x")
    if len(pieces) >= 2 and pieces[0].isdigit() and pieces[1].isdigit():
        depth = int(pieces[2]) if len(pieces) >= 3 and pieces[2].isdigit() else 24
        return f"{pieces[0]}x{pieces[1]}", depth
    return None, None


def _parse_chromium_webgl(spec: str) -> tuple[str | None, str | None]:
    if not spec or "|" not in spec:
        return None, None
    parts = spec.split("|", 2)
    if len(parts) == 3:
        return parts[1] or None, parts[2] or None
    return None, None


def _ua_os(user_agent: str) -> str | None:
    return chromium_presets.infer_os_family(user_agent) or None


def _preview_from_fields(data: dict[str, Any]) -> dict[str, Any] | None:
    ua = data.get("chromium_user_agent") or ""
    plat_spec = data.get("chromium_platform") or ""
    screen_spec = data.get("chromium_screen") or ""
    webgl_spec = data.get("chromium_webgl") or ""
    cores = int(data.get("chromium_hardware_concurrency") or 0)
    memory = int(data.get("chromium_device_memory") or 0)

    if not (ua or plat_spec or screen_spec or webgl_spec or cores or memory):
        return None

    os_family, js_platform = _js_platform_for_preset(plat_spec)
    if not os_family:
        os_family = _ua_os(ua) or host_platform.family
    screen_wh, color_depth = _parse_chromium_screen(screen_spec)
    webgl_vendor, webgl_renderer = _parse_chromium_webgl(webgl_spec)

    return {
        "os": os_family,
        "user_agent": ua or None,
        "platform": js_platform,
        "hardware_concurrency": cores or None,
        "device_memory": memory or None,
        "screen": screen_wh,
        "color_depth": color_depth,
        "webgl_vendor": webgl_vendor,
        "webgl_renderer": webgl_renderer,
    }


def chromium_fingerprint_preview(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any] | None:
    return _preview_from_fields(dict(row))


def _is_default_browser(profile_id: str) -> bool:
    if not profile_id:
        return False
    raw = str(db.get_setting("default_browser_profile_id", "") or "").strip()
    return bool(raw and raw == str(profile_id))


def serialize_profile(
    row: sqlite3.Row, *, plat_accounts: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw_sp = row["social_platform"] if "social_platform" in row.keys() else ""
    plats = social_accounts.parse_platforms(raw_sp)
    if plat_accounts is None:
        plat_accounts = secret_vault.profile_platform_accounts_summary(row)
    missing_pw_plats = [pk for pk in plats if not (plat_accounts.get(pk) or {}).get("has_password")]
    row_has_pw = bool(row["account_password"]) if "account_password" in row.keys() else False
    row_has_totp = bool(row["totp_secret"]) if "totp_secret" in row.keys() else False
    has_all_pw = (len(missing_pw_plats) == 0) if plats else (row_has_pw or any(v.get("has_password") for v in plat_accounts.values()))
    has_any_totp = row_has_totp or any(v.get("has_totp") for v in plat_accounts.values())
    return {
        "id": row["id"],
        "name": row["name"],
        "engine": row["engine"],
        "browser_version": row["browser_version"],
        "chromium_version": row["chromium_version"],
        "chromium_user_agent": row["chromium_user_agent"],
        "preview_platform": row["preview_platform"],
        "preview_platform_version": row["preview_platform_version"],
        "preview_architecture": row["preview_architecture"],
        "local_fonts": row["local_fonts"],
        "media_capture": row["media_capture"],
        "geolocation": row["geolocation"],
        "geolocation_latitude": row["geolocation_latitude"],
        "geolocation_longitude": row["geolocation_longitude"],
        "geolocation_accuracy": float(row["geolocation_accuracy"] or 0),
        "webrtc_policy": row["webrtc_policy"],
        "hardware_reporting": row["hardware_reporting"],
        "canvas_readback": row["canvas_readback"],
        "webgl_debug_info": row["webgl_debug_info"],
        "chromium_js_heap_mb": row["chromium_js_heap_mb"],
        "chromium_mute_audio": bool(row["chromium_mute_audio"]),
        "chromium_renderer_limit": row["chromium_renderer_limit"],
        "chromium_hardware_concurrency": row["chromium_hardware_concurrency"],
        "chromium_device_memory": row["chromium_device_memory"],
        "browser_language": row["browser_language"],
        "browser_timezone": row["browser_timezone"],
        "browser_window_size": row["browser_window_size"],
        "chromium_screen": row["chromium_screen"],
        "chromium_platform": row["chromium_platform"],
        "chromium_webgl": row["chromium_webgl"],
        "configuration_warning": chromium_presets.compatibility_error(
            row["chromium_platform"],
            row["chromium_webgl"],
            hardware_concurrency=int(row["chromium_hardware_concurrency"] or 0),
            user_agent=row["chromium_user_agent"] or "",
        ),
        "chromium_canvas_noise": bool(row["chromium_canvas_noise"]),
        "chromium_audio_noise": bool(row["chromium_audio_noise"]),
        "startup_page": row["startup_page"],
        "startup_urls": json.loads(row["startup_urls"] or "[]"),
        "block_images": bool(row["block_images"]),
        "social_platform": raw_sp,
        "social_platforms": plats,
        "account_username": row["account_username"] if "account_username" in row.keys() else "",
        "has_account_password": has_all_pw,
        "has_totp": has_any_totp,
        "email_profile_id": (row["email_profile_id"] if "email_profile_id" in row.keys() else None) or None,
        "email_profile_name": (row["email_profile_name"] if "email_profile_name" in row.keys() else None) or "",
        "email_profile_platform": (row["email_profile_platform"] if "email_profile_platform" in row.keys() else None) or "",
        "email_profile_account": (row["email_profile_account"] if "email_profile_account" in row.keys() else None) or "",
        "email_otp_address": (row["email_otp_address"] if "email_otp_address" in row.keys() else "") or "",
        "has_email_oauth": bool(row["email_oauth_enc"]) if "email_oauth_enc" in row.keys() else False,
        "has_email_otp": bool(
            (row["email_profile_id"] if "email_profile_id" in row.keys() else None)
            or (row["email_oauth_enc"] if "email_oauth_enc" in row.keys() else "")
        ),
        "sms_phone": (row["sms_phone"] if "sms_phone" in row.keys() else None) or "",
        "badge_text": (row["badge_text"] if "badge_text" in row.keys() else None) or "",
        "badge_color": (row["badge_color"] if "badge_color" in row.keys() else None) or "",
        "platform_accounts": plat_accounts,
        "missing_password_platforms": missing_pw_plats,
        "cookie_robot_warmed_at": row["cookie_robot_warmed_at"] if "cookie_robot_warmed_at" in row.keys() else None,
        "pinned_resident": bool(row["pinned_resident"]) if "pinned_resident" in row.keys() else False,
        "is_default_browser": _is_default_browser(row["id"]),
        "hibernated_at": row["hibernated_at"] if "hibernated_at" in row.keys() else None,
        "hibernated_tabs": json.loads(row["hibernated_tabs"] or "[]") if "hibernated_tabs" in row.keys() else [],
        "store_guard_enabled": bool(row["store_guard_enabled"]) if "store_guard_enabled" in row.keys() else False,
        "bound_exit_ip": row["bound_exit_ip"] if "bound_exit_ip" in row.keys() else "",
        "external_id": (row["external_id"] if "external_id" in row.keys() else "") or "",
        "sort_order": int(row["sort_order"] or 0) if "sort_order" in row.keys() else 0,
        "group": {"id": row["group_id"], "name": row["group_name"]} if row["group_id"] else None,
        "module": db.format_profile_modules(row["module_key"], strict=False) if "module_key" in row.keys() else "",
        "modules": db.parse_profile_modules(row["module_key"], strict=False) if "module_key" in row.keys() else [],
        "tags": json.loads(row["tags"] or "[]"),
        "remark": row["remark"],
        "os": row["os"],
        "headless": bool(row["headless"]),
        "status": row["status"],
        "fingerprint_preview": chromium_fingerprint_preview(row),
        "user_data_dir": row["user_data_dir"],
        "proxy": (
            {
                "id": row["proxy_id"],
                "name": row["proxy_name"],
                "exit_ip": row["proxy_exit_ip"],
                "country": row["proxy_country"],
                "timezone": row["proxy_timezone"],
                "latitude": row["proxy_latitude"],
                "longitude": row["proxy_longitude"],
                "latency_ms": row["proxy_latency"],
                "status": row["proxy_status"],
            }
            if row["proxy_id"]
            else None
        ),
        "last_session_id": row["last_session_id"],
        "last_opened_at": row["last_opened_at"],
        "task_checked_at": row["task_checked_at"] if "task_checked_at" in row.keys() else None,
        "open_count": row["open_count"] if "open_count" in row.keys() else 0,
        "agent_control": (
            memory_governor.get_agent_control(row["id"])
            if row["status"] == "running"
            else None
        ),
        "automation_active": (
            memory_governor.is_automation_active(row["id"])
            if row["status"] == "running"
            else False
        ),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_proxy(row: sqlite3.Row) -> dict[str, Any]:
    try:
        chromium_proxy_server(row)
        compatible = True
    except ValueError:
        compatible = False
    return {
        "id": row["id"],
        "name": row["name"],
        "protocol": row["protocol"],
        "host": row["host"],
        "port": row["port"],
        "username": row["username"],
        "has_password": bool(row["password"]),
        "chromium_compatible": compatible,
        "exit_ip": row["exit_ip"],
        "country": row["country"],
        "timezone": row["timezone"],
        "latitude": row["latitude"],
        "longitude": row["longitude"],
        "latency_ms": row["latency_ms"],
        "status": row["status"],
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"],
    }


PROFILE_MODULE_KEYS = ("social", "ai_web", "ecommerce", "scraper", "sales")


def _normalize_modules(modules: list[str] | None = None, module: str | None = None) -> str:
    raw = modules if modules is not None else module
    try:
        return db.format_profile_modules(raw)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_MODULE", "message": str(exc)}) from exc


def _set_profile_module(conn: sqlite3.Connection, profile_id: str, module: str) -> None:
    conn.execute(
        "INSERT INTO profile_modules(profile_id, module) VALUES (?, ?) "
        "ON CONFLICT(profile_id) DO UPDATE SET module=excluded.module",
        (profile_id, module),
    )


_EMAIL_PLATFORM_IDS = frozenset({"gmail", "outlook", "protonmail", "yahoo", "email"})
_WEBMAIL_URL_HINTS = (
    "mail.google.com",
    "outlook.live.com",
    "outlook.office",
    "mail.proton.me",
    "mail.yahoo.com",
    "mail.163.com",
    "mail.126.com",
    "mail.qq.com",
    "wx.mail.qq.com",
    "qiye.aliyun.com",
    "mail.zoho.com",
    "fastmail.com",
)


def _is_email_profile_row(row: sqlite3.Row) -> bool:
    plats = set(social_accounts.parse_platforms(row["social_platform"] or ""))
    if plats & _EMAIL_PLATFORM_IDS:
        return True
    raw_urls = (row["startup_urls"] or "").lower()
    if any(h in raw_urls for h in _WEBMAIL_URL_HINTS):
        return True
    return False


def _validate_badge_color(raw_color: str | None) -> str:
    clean = str(raw_color or "").strip().lstrip("#").lower()
    if not clean:
        return ""
    if clean in ("plain", "text", "none") or re.fullmatch(r"[0-9a-f]{6}", clean):
        return "plain" if clean == "text" else clean
    raise HTTPException(422, detail={"code": "INVALID_BADGE_COLOR", "message": "标识配色格式无效"})


def _validate_bound_sms_phone(raw_phone: str | None) -> str:
    clean = str(raw_phone or "").strip()
    if not clean:
        return ""
    digits = re.sub(r"\D+", "", clean)
    if len(digits) < 5 or len(digits) > 18 or not re.fullmatch(r"\+?[0-9][0-9\-\s()]{3,28}[0-9]", clean):
        raise HTTPException(422, detail={"code": "INVALID_SMS_PHONE", "message": "手机号格式无效（示例：+14155550199 或 13800138000）"})
    return clean


def _validate_bound_email_profile(conn: sqlite3.Connection, email_profile_id: str | None, *, self_id: str = "") -> str | None:
    eid = (email_profile_id or "").strip() or None
    if not eid:
        return None
    if self_id and eid == self_id:
        raise HTTPException(422, detail={"code": "INVALID_EMAIL_PROFILE", "message": "不能将当前窗口绑定为自己的接码邮箱窗口"})
    target = conn.execute("SELECT id, social_platform, startup_urls FROM profiles WHERE id=?", (eid,)).fetchone()
    if target is None:
        raise HTTPException(422, detail={"code": "EMAIL_PROFILE_NOT_FOUND", "message": "绑定的接码邮箱窗口不存在"})
    if not _is_email_profile_row(target):
        raise HTTPException(
            422,
            detail={
                "code": "NOT_AN_EMAIL_PROFILE",
                "message": "只能绑定邮箱类型的窗口（Gmail / Outlook / Proton / Yahoo / 企业邮箱）",
            },
        )
    return eid


def get_profile_row(profile_id: str) -> sqlite3.Row:
    with db.session() as conn:
        row = conn.execute(profile_query() + " WHERE p.id=?", (profile_id,)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": "环境不存在"})
    return row


def _check_chromium_proxy(conn: sqlite3.Connection, proxy_id: str) -> None:
    row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
    if row is None:
        raise HTTPException(422, detail={"code": "PROXY_NOT_FOUND", "message": "所选代理不存在"})
    try:
        chromium_proxy_server(row)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_CHROMIUM_PROXY", "message": str(exc)}) from exc


def _check_engine_options(
    engine: str, local_fonts: str, fingerprint: Any, window: ChromiumWindowSettings,
    *, previous: sqlite3.Row | None = None,
) -> None:
    # Existing windows may be renamed, backed up or repaired without silently
    # changing the user's platform and graphics settings.
    coherence_fields_changed = previous is None or (
        window.chromium_platform,
        window.chromium_webgl,
        window.chromium_hardware_concurrency,
        window.chromium_user_agent,
        window.chromium_screen,
        window.browser_window_size,
    ) != (
        previous["chromium_platform"],
        previous["chromium_webgl"],
        int(previous["chromium_hardware_concurrency"] or 0),
        previous["chromium_user_agent"] or "",
        previous["chromium_screen"] or "",
        previous["browser_window_size"] or "",
    )
    if coherence_fields_changed:
        if error := chromium_presets.compatibility_error(
            window.chromium_platform,
            window.chromium_webgl,
            hardware_concurrency=window.chromium_hardware_concurrency,
            user_agent=window.chromium_user_agent,
            chromium_screen=window.chromium_screen,
            browser_window_size=window.browser_window_size,
        ):
            raise HTTPException(422, detail={"code": "INCOMPATIBLE_PRESET", "message": error})
    if engine != "chromium" or local_fonts not in ("standard", "restricted"):
        message = "不支持的浏览器内核或字体访问设置"
    elif window.geolocation_latitude is not None and (
        not math.isfinite(window.geolocation_latitude) or not -90.0 <= window.geolocation_latitude <= 90.0
    ):
        message = "定位纬度必须在 -90 到 90 之间"
    elif window.geolocation_longitude is not None and (
        not math.isfinite(window.geolocation_longitude) or not -180.0 <= window.geolocation_longitude <= 180.0
    ):
        message = "定位经度必须在 -180 到 180 之间"
    elif window.geolocation_accuracy and (
        not math.isfinite(window.geolocation_accuracy) or not 0.0 <= window.geolocation_accuracy <= 100000.0
    ):
        message = "定位精度必须在 0 到 100000 米之间"
    elif window.geolocation == "custom" and (
        window.geolocation_latitude is None or window.geolocation_longitude is None
    ):
        message = "自定义定位模式必须同时填写纬度和经度"
    elif window.chromium_js_heap_mb and window.chromium_js_heap_mb not in config.CHROMIUM_JS_HEAP_LIMITS:
        message = "不支持的 JavaScript 堆内存设置"
    elif window.chromium_renderer_limit and window.chromium_renderer_limit not in config.CHROMIUM_RENDERER_LIMITS:
        message = "不支持的渲染进程数量"
    elif window.chromium_hardware_concurrency and window.chromium_hardware_concurrency not in config.CHROMIUM_HARDWARE_CONCURRENCY_VALUES:
        message = "不支持的逻辑处理器数量"
    elif window.chromium_device_memory and window.chromium_device_memory not in config.CHROMIUM_DEVICE_MEMORY_VALUES:
        message = "不支持的设备内存容量"
    elif window.browser_language and window.browser_language not in config.CHROMIUM_BROWSER_LANGUAGES:
        message = "不支持的 Chromium 语言"
    elif window.browser_timezone and not config.valid_browser_timezone(window.browser_timezone):
        message = "不支持的 Chromium 时区"
    elif window.browser_window_size and window.browser_window_size not in config.CHROMIUM_BROWSER_WINDOW_SIZES:
        message = "不支持的 Chromium 启动窗口大小"
    elif window.chromium_screen and window.chromium_screen not in config.CHROMIUM_SCREEN_PRESETS:
        message = "不支持的 Chromium 屏幕预设"
    elif window.chromium_platform and window.chromium_platform not in config.CHROMIUM_PLATFORM_PRESETS:
        message = "不支持的 Chromium 平台预设"
    elif window.chromium_webgl and window.chromium_webgl not in config.CHROMIUM_WEBGL_PRESETS:
        message = "不支持的 Chromium 显卡预设"
    elif fingerprint:
        message = "Moltskin Chromium 请使用原生指纹字段而非旧版 fingerprint 对象"
    elif window.chromium_version:
        try:
            build = chromium_native.resolve_build(window.chromium_version)
            chromium_native.check_access_policies(
                build.capabilities, window.media_capture, window.geolocation, window.webgl_debug_info, window.canvas_readback,
                window.hardware_reporting, window.webrtc_policy,
            )
            chromium.check_preset_capabilities(
                build.capabilities, **{k: getattr(window, k) for k in chromium.PRESET_CAPABILITIES},
            )
        except ValueError as exc:
            message = str(exc)
        else:
            return
    else:
        return
    raise HTTPException(422, detail={"code": "ENGINE_OPTIONS", "message": message})


def raise_launch_error(exc: launcher.LaunchError) -> None:
    raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message})




PANEL_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self' http://127.0.0.1:* ws://127.0.0.1:*; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "object-src 'none'"
)


def _is_loopback_client(request: Request) -> bool:
    client_host = (request.client.host if request.client else "") or ""
    if client_host in ("127.0.0.1", "::1", "localhost"):
        return True
    if os.environ.get("PYTEST_CURRENT_TEST") and client_host == "testclient":
        return True
    return False




# ---------------------------------------------------------------------------
# 页面级控制（运行中的 Chromium 会话）
# ---------------------------------------------------------------------------


def _running_chromium_dir(profile_id: str) -> Path:
    with db.session() as conn:
        session = launcher._active_session(conn, profile_id)
        if session is None and not conn.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
            raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": "环境不存在"})
    # Check ownership for this request. The periodic reaper handles other windows.
    if session is not None and not launcher._session_alive(session):
        launcher._recover_exit(session, "PROCESS_GONE", "进程已退出")
        session = None
    if session is None or session["state"] != "running":
        raise HTTPException(
            409, detail={"code": "NOT_RUNNING", "message": "该环境尚未启动，请先启动环境"}
        )
    try:
        return config.stored_profile_directory(profile_id, session["user_data_dir"])
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(
            409, detail={"code": "INVALID_PROFILE_DIRECTORY", "message": "环境目录异常"}
        ) from exc


def _raise_cdp_error(exc: cdp.CDPError):
    raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc


_SAFE_CACHE_RELPATHS = (
    ("Default", "Cache"),
    ("Default", "Code Cache"),
    ("Default", "GPUCache"),
    ("Default", "DawnGraphiteCache"),
    ("Default", "DawnWebGPUCache"),
    ("ShaderCache",),
    ("GrShaderCache",),
    ("GraphiteDawnCache",),
)


def _dir_size_bytes(path: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for fname in files:
                try:
                    total += (Path(root) / fname).stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


