"""Global new-profile preference template & IP-driven browser language auto-alignment."""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any

from moltskin._chromium import native as chromium_native

from . import chromium_presets, config, db, geoip, proxy_checker

LANGUAGE_MODES = ("auto_ip", "fixed", "system")
HARDWARE_MODES = ("manual", "random_auto", "random_macos", "random_windows")
_HARDWARE_MODE_TO_OS: dict[str, str] = {
    "random_auto": "auto",
    "random_macos": "macos",
    "random_windows": "windows",
}
HARDWARE_TUPLE_FIELDS = (
    "chromium_platform",
    "chromium_webgl",
    "chromium_screen",
    "browser_window_size",
    "chromium_hardware_concurrency",
    "chromium_device_memory",
)

DEFAULT_PROFILE_DEFAULTS: dict[str, Any] = copy.deepcopy(config.DEFAULTS["profile_defaults"])


def hardware_random_os_family(defaults: Mapping[str, Any] | None) -> str:
    """Return target OS family for coherent random hardware draw, or '' when manual."""
    mode = str((defaults or {}).get("hardware_mode") or "manual").strip().lower()
    if mode == "random":
        mode = "random_auto"
    return _HARDWARE_MODE_TO_OS.get(mode, "")


def normalize_profile_defaults(raw: Any) -> dict[str, Any]:
    """Validate and normalize global new-profile preference template settings."""
    if raw is None:
        return copy.deepcopy(DEFAULT_PROFILE_DEFAULTS)
    if not isinstance(raw, dict):
        raise ValueError("全局新建环境偏好模板必须是对象格式。")

    out = copy.deepcopy(DEFAULT_PROFILE_DEFAULTS)

    lang_mode = str(raw.get("language_mode") or "auto_ip").strip().lower()
    if lang_mode not in LANGUAGE_MODES:
        raise ValueError("语言偏好模式仅支持 auto_ip、fixed 或 system。")
    out["language_mode"] = lang_mode

    lang = str(raw.get("browser_language") or "").strip()
    if lang and lang not in config.CHROMIUM_BROWSER_LANGUAGES:
        raise ValueError(f"不支持的默认浏览器语言：{lang}")
    out["browser_language"] = lang

    tz = str(raw.get("browser_timezone") or "").strip()
    if tz and not config.valid_browser_timezone(tz):
        raise ValueError(f"不支持的默认时区：{tz}")
    out["browser_timezone"] = tz

    sp = str(raw.get("startup_page") or "default").strip().lower()
    if sp not in ("default", "custom", "dashboard", "blank", "restore"):
        raise ValueError("默认启动页仅支持 default、custom、restore、blank 或 dashboard。")
    out["startup_page"] = sp

    raw_urls = raw.get("startup_urls", [])
    if isinstance(raw_urls, str):
        url_list = [ln.strip() for ln in raw_urls.splitlines() if ln.strip()]
    elif isinstance(raw_urls, list):
        url_list = [str(u).strip() for u in raw_urls if str(u).strip()]
    else:
        raise ValueError("自定义启动网址必须是列表或换行文本。")
    out["startup_urls"] = config.validate_startup_urls(url_list)

    has_fixed_hw = any(
        str(raw.get(k) or "").strip()
        for k in ("chromium_platform", "browser_window_size", "chromium_screen", "chromium_webgl")
    )
    default_hw_mode = "manual" if has_fixed_hw else str(DEFAULT_PROFILE_DEFAULTS.get("hardware_mode") or "random_auto")
    hw_mode = str(raw.get("hardware_mode") or default_hw_mode).strip().lower()
    if hw_mode == "random":
        hw_mode = "random_auto"
    if hw_mode not in HARDWARE_MODES:
        raise ValueError("默认硬件画像模式仅支持 manual、random_auto、random_macos 或 random_windows。")
    out["hardware_mode"] = hw_mode

    plat = str(raw.get("chromium_platform") or "").strip()
    if plat and plat not in config.CHROMIUM_PLATFORM_PRESETS:
        raise ValueError(f"不支持的默认系统平台标识：{plat}")
    out["chromium_platform"] = "" if hw_mode != "manual" else plat

    ua = str(raw.get("chromium_user_agent") or "").strip()
    if ua:
        ua = config.validate_chromium_user_agent(ua)
    out["chromium_user_agent"] = ua

    win_sz = str(raw.get("browser_window_size") or "").strip()
    if win_sz and win_sz not in config.CHROMIUM_BROWSER_WINDOW_SIZES:
        raise ValueError(f"不支持的默认窗口尺寸：{win_sz}")
    out["browser_window_size"] = "" if hw_mode != "manual" else win_sz

    scr = str(raw.get("chromium_screen") or "").strip()
    if scr and scr not in config.CHROMIUM_SCREEN_PRESETS:
        raise ValueError(f"不支持的默认屏幕分辨率预设：{scr}")
    out["chromium_screen"] = "" if hw_mode != "manual" else scr

    webgl = str(raw.get("chromium_webgl") or "").strip()
    if webgl and webgl not in config.CHROMIUM_WEBGL_PRESETS:
        raise ValueError(f"不支持的默认显卡 WebGL 预设：{webgl}")
    out["chromium_webgl"] = "" if hw_mode != "manual" else webgl

    webrtc = str(raw.get("webrtc_policy") or "standard").strip().lower()
    if webrtc not in ("standard", "proxy", "disabled"):
        raise ValueError("默认 WebRTC 策略仅支持 standard、proxy 或 disabled。")
    out["webrtc_policy"] = webrtc

    geo = str(raw.get("geolocation") or "standard").strip().lower()
    if geo not in ("standard", "blocked", "auto"):
        raise ValueError("默认地理位置策略仅支持 standard、blocked 或 auto。")
    out["geolocation"] = geo

    fonts = str(raw.get("local_fonts") or DEFAULT_PROFILE_DEFAULTS.get("local_fonts") or "restricted").strip().lower()
    if fonts not in ("standard", "restricted"):
        raise ValueError("默认字体访问策略仅支持 standard 或 restricted。")
    out["local_fonts"] = fonts

    out["block_images"] = bool(raw.get("block_images", False))
    out["chromium_mute_audio"] = bool(raw.get("chromium_mute_audio", False))
    out["chromium_canvas_noise"] = bool(raw.get("chromium_canvas_noise", DEFAULT_PROFILE_DEFAULTS.get("chromium_canvas_noise", False)))
    out["chromium_audio_noise"] = bool(raw.get("chromium_audio_noise", DEFAULT_PROFILE_DEFAULTS.get("chromium_audio_noise", True)))
    out["show_bookmark_bar"] = bool(raw.get("show_bookmark_bar", True))
    return out


def get_profile_defaults() -> dict[str, Any]:
    raw = db.get_setting("profile_defaults", DEFAULT_PROFILE_DEFAULTS)
    try:
        return normalize_profile_defaults(raw)
    except ValueError:
        return copy.deepcopy(DEFAULT_PROFILE_DEFAULTS)


_RANDOM_HW_REQUIRED_CAPS = frozenset({
    chromium_native.PLATFORM_CAPABILITY,
    chromium_native.WEBGL_INFO_CAPABILITY,
    chromium_native.SCREEN_METRICS_CAPABILITY,
    chromium_native.HARDWARE_PROFILE_CAPABILITY,
})


def _default_supported_by_capabilities(
    field: str,
    val: Any,
    capabilities: frozenset[str] | None,
) -> bool:
    if capabilities is None:
        return True
    if field == "local_fonts" and val == "restricted":
        return chromium_native.CAPABILITY in capabilities
    if field == "chromium_audio_noise" and val:
        return chromium_native.AUDIO_NOISE_CAPABILITY in capabilities
    if field == "chromium_canvas_noise" and val:
        return chromium_native.CANVAS_NOISE_CAPABILITY in capabilities
    if field == "chromium_platform" and val:
        return chromium_native.PLATFORM_CAPABILITY in capabilities
    if field == "chromium_webgl" and val:
        return chromium_native.WEBGL_INFO_CAPABILITY in capabilities
    if field == "chromium_screen" and val:
        return chromium_native.SCREEN_METRICS_CAPABILITY in capabilities
    if field == "webrtc_policy" and val == "proxy":
        return chromium_native.WEBRTC_IP_CAPABILITY in capabilities
    if field == "geolocation" and val == "auto":
        return chromium_native.GEOLOCATION_SPOOF_CAPABILITY in capabilities
    if field == "geolocation" and val == "blocked":
        return chromium_native.GEOLOCATION_CAPABILITY in capabilities
    return True


def apply_defaults_to_new_profile(
    payload: Any,
    defaults: dict[str, Any] | None = None,
    *,
    exclude_signatures: Iterable[str] | Mapping[str, int] | None = None,
    os_family_override: str = "",
    preset_meta: dict[str, Any] | None = None,
    skip_fields: Iterable[str] | None = None,
    capabilities: frozenset[str] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Apply saved global template defaults only to fields not explicitly provided by caller.

    When ``defaults["hardware_mode"]`` is a random mode (``random_auto``, ``random_macos``,
    ``random_windows``) and the caller did not supply explicit hardware values, draws one
    coherent hardware tuple (platform, WebGL, cores, memory, screen, window) without
    replacement via :func:`chromium_presets.generate_chromium_preset`, while strictly
    preserving fixed recipe settings (local_fonts, canvas/audio noise, WebRTC, geolocation,
    auto-by-IP locale, and empty UA on same-OS profiles).

    When ``capabilities`` is provided (from an installed Chromium binary), auto-applied
    defaults that require missing capabilities are gracefully skipped so legacy binaries
    never fail to launch on implicit template fields; caller-explicit fields are untouched.
    """
    defs = defaults if defaults is not None else get_profile_defaults()
    explicit = set(getattr(payload, "model_fields_set", set()) or set()) | set(skip_fields or ())
    updates: dict[str, Any] = {}

    # Fixed browser language applies only when user configured language_mode == "fixed"
    if defs.get("language_mode") == "fixed" and defs.get("browser_language") and "browser_language" not in explicit:
        updates["browser_language"] = defs["browser_language"]
    if defs.get("browser_timezone") and "browser_timezone" not in explicit:
        updates["browser_timezone"] = defs["browser_timezone"]

    copy_fields = (
        "startup_page",
        "startup_urls",
        "chromium_platform",
        "chromium_user_agent",
        "browser_window_size",
        "chromium_screen",
        "chromium_webgl",
        "webrtc_policy",
        "geolocation",
        "local_fonts",
        "block_images",
        "chromium_mute_audio",
        "chromium_canvas_noise",
        "chromium_audio_noise",
    )
    for k in copy_fields:
        if k in explicit:
            continue
        val = defs.get(k)
        if not _default_supported_by_capabilities(k, val, capabilities):
            continue
        if val != getattr(payload, k, None):
            updates[k] = copy.deepcopy(val)

    random_os = hardware_random_os_family(defs)
    can_random_hw = capabilities is None or _RANDOM_HW_REQUIRED_CAPS.issubset(capabilities)
    if random_os and can_random_hw:
        has_explicit_hw = any(
            bool(getattr(payload, k, None))
            for k in HARDWARE_TUPLE_FIELDS
        )
        if not has_explicit_hw:
            target_os = (os_family_override or "").strip().lower() or random_os
            if target_os == "auto" and "chromium_user_agent" in explicit:
                explicit_ua = str(getattr(payload, "chromium_user_agent", "") or "")
                ua_os = chromium_presets.infer_os_family(explicit_ua)
                if ua_os in ("macos", "windows", "linux", "android", "ios"):
                    target_os = ua_os
            preset = chromium_presets.generate_chromium_preset(
                target_os,
                chromium_version=str(getattr(payload, "chromium_version", "") or ""),
                exclude_signatures=exclude_signatures,
            )
            for k in HARDWARE_TUPLE_FIELDS:
                if k not in explicit or not getattr(payload, k, None):
                    updates[k] = preset[k]
            # Keep UA empty on same-OS so Chromium natively emits an up-to-date reduced UA,
            # while filling UA on cross-OS so UA never contradicts Sec-CH-UA-Platform.
            has_ua = bool(
                ("chromium_user_agent" in explicit and getattr(payload, "chromium_user_agent", ""))
                or updates.get("chromium_user_agent")
            )
            if preset.get("cross_os_simulated") and not has_ua and preset.get("chromium_user_agent"):
                updates["chromium_user_agent"] = preset["chromium_user_agent"]
            if preset_meta is not None:
                preset_meta.update(
                    {
                        "hardware_signature": preset.get("hardware_signature") or "",
                        "hardware_pool_size": int(preset.get("hardware_pool_size") or 0),
                        "hardware_pool_exhausted": bool(preset.get("hardware_pool_exhausted")),
                        "hardware_collision": bool(preset.get("hardware_collision")),
                        "cross_os_simulated": bool(preset.get("cross_os_simulated")),
                    }
                )

    # If user configured custom startup URLs in the template without changing startup_page, activate custom mode cleanly
    if "startup_urls" in updates and updates["startup_urls"] and "startup_page" not in explicit and "startup_page" not in updates:
        updates["startup_page"] = "custom"

    effective = payload.model_copy(update=updates) if updates else payload
    return effective, defs


def resolve_ip_locale(
    *,
    proxy_country: str = "",
    proxy_timezone: str = "",
    proxy_exit_ip: str = "",
    allow_cached_direct_ip: bool = True,
    allow_live_direct_ip: bool = False,
    allow_stale_direct_ip: bool = False,
    direct_cache_max_age: float | None = None,
    direct_probe_timeout: float = 1.8,
) -> tuple[str, str]:
    """Resolve (browser_language, browser_timezone) from proxy geo/exit IP or host direct IP."""
    country = (proxy_country or "").strip().upper()
    tz = (proxy_timezone or "").strip()
    if (not country or not tz) and proxy_exit_ip:
        ip_country, ip_tz = geoip.country_and_timezone_for_ip(proxy_exit_ip)
        country = country or ip_country
        tz = tz or ip_tz

    if not country and not proxy_exit_ip and (allow_cached_direct_ip or allow_live_direct_ip):
        direct = proxy_checker.cached_direct_ip(max_age=direct_cache_max_age)
        if not direct and allow_stale_direct_ip:
            stale = proxy_checker.cached_direct_ip(max_age=1800.0)
            if stale:
                direct = stale
                if allow_live_direct_ip:
                    proxy_checker.warm_direct_ip_async(channel="ipinfo")
        if not direct and allow_live_direct_ip and not proxy_checker.has_fresh_direct_ip_failure(channel="ipinfo"):
            try:
                probed = proxy_checker.check_direct_ip(
                    channel="ipinfo",
                    timeout=direct_probe_timeout,
                    max_age=direct_cache_max_age,
                )
                if probed.get("status") in ("ok", "slow") or probed.get("ok"):
                    direct = probed
            except Exception:  # noqa: BLE001 - offline launch must never fail
                direct = None
        if direct:
            country = str(direct.get("country") or "").strip().upper()
            tz = tz or str(direct.get("timezone") or "").strip()
            if (not country or not tz) and direct.get("exit_ip"):
                ip_country, ip_tz = geoip.country_and_timezone_for_ip(str(direct["exit_ip"]))
                country = country or ip_country
                tz = tz or ip_tz

    lang = geoip.locale_for_country(country) if country else ""
    if not tz and country:
        tz = geoip.timezone_for_country(country)
    if tz and not config.valid_browser_timezone(tz):
        tz = ""
    return lang, tz
