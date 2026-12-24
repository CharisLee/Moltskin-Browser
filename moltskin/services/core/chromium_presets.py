"""Self-consistent real-world Chromium fingerprint templates and coherence validator."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
import json
import os
import random
import sys
from typing import Any

from moltskin._chromium import native as chromium_native
from moltskin._platforms import current as host_platform

from . import config, geoip

# Only these fields belong to a generated preset. Never copy descriptive
# metadata into a profile or accidentally overwrite unrelated preferences.
PRESET_FIELDS = (
    "chromium_platform", "chromium_user_agent", "chromium_webgl", "chromium_screen",
    "browser_window_size", "browser_language", "browser_timezone",
    "chromium_hardware_concurrency", "chromium_device_memory",
    "chromium_canvas_noise", "chromium_audio_noise", "geolocation", "webrtc_policy",
)

# Minimum shipping macOS version per Apple Silicon chip generation.
# Prevents impossible hardware/OS combinations (e.g., Apple M4 on macOS 14.6
# or Apple M5 on macOS 15.x).
APPLE_SILICON_MIN_MACOS: dict[str, tuple[int, ...]] = {
    "Apple M1": (11, 0),
    "Apple M1 Pro": (11, 0),
    "Apple M1 Max": (12, 0),
    "Apple M2": (12, 5),
    "Apple M2 Pro": (12, 5),
    "Apple M2 Max": (13, 2),
    "Apple M3": (14, 0),
    "Apple M3 Pro": (14, 0),
    "Apple M3 Max": (14, 1),
    "Apple M4": (15, 0),
    "Apple M4 Pro": (15, 0),
    "Apple M4 Max": (15, 1),
    "Apple M5": (26, 0),
    "Apple M5 Pro": (26, 0),
    "Apple M5 Max": (26, 0),
}

# Valid CPU logical core counts per Apple Silicon GPU model.
APPLE_SILICON_VALID_CORES: dict[str, tuple[int, ...]] = {
    "Apple M1": (8,),
    "Apple M1 Pro": (8, 10),
    "Apple M1 Max": (10,),
    "Apple M2": (8,),
    "Apple M2 Pro": (10, 12),
    "Apple M2 Max": (12,),
    "Apple M3": (8,),
    "Apple M3 Pro": (11, 12),
    "Apple M3 Max": (14, 16),
    "Apple M4": (8, 10),
    "Apple M4 Pro": (12, 14),
    "Apple M4 Max": (14, 16),
    "Apple M5": (10,),
    "Apple M5 Pro": (14,),
    "Apple M5 Max": (16, 18),
}

# Weighted real-world OS version pools so batch-generated profiles reflect
# modern population distributions instead of clustering on one outdated release.
_MACOS_ARM64_VERSION_POOL: tuple[tuple[str, int], ...] = (
    ("macos:14.5.0:arm64", 3),
    ("macos:14.6.0:arm64", 5),
    ("macos:14.7.1:arm64", 6),
    ("macos:15.1.1:arm64", 7),
    ("macos:15.2.0:arm64", 9),
    ("macos:15.3.2:arm64", 12),
    ("macos:15.4.1:arm64", 14),
    ("macos:15.5.0:arm64", 16),
    ("macos:26.1.0:arm64", 8),
    ("macos:26.2.0:arm64", 11),
    ("macos:26.3.0:arm64", 13),
    ("macos:26.4.0:arm64", 15),
    ("macos:27.0.1:arm64", 7),
    ("macos:27.1.0:arm64", 10),
    ("macos:27.2.1:arm64", 12),
)

_WINDOWS_X64_VERSION_POOL: tuple[tuple[str, int], ...] = (
    ("windows:10.0.0:x86_64", 24),
    ("windows:13.0.0:x86_64", 8),
    ("windows:14.0.0:x86_64", 16),
    ("windows:15.0.0:x86_64", 26),
    ("windows:19.0.0:x86_64", 26),
)

_WINDOWS_11_X64_VERSION_POOL: tuple[tuple[str, int], ...] = (
    ("windows:14.0.0:x86_64", 20),
    ("windows:15.0.0:x86_64", 38),
    ("windows:19.0.0:x86_64", 42),
)


def _parse_version_tuple(raw: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in (raw or "").strip().split("."):
        if piece.isdigit():
            parts.append(int(piece))
        else:
            break
    return tuple(parts)


def _format_min_version(ver: tuple[int, ...]) -> str:
    return ".".join(str(x) for x in ver)


def _webgl_target_family(webgl: str) -> tuple[str, str]:
    """Return (required_os_family, required_arch_or_empty) for a WebGL preset."""
    if not webgl:
        return "", ""
    label, _, renderer = webgl.partition("|")
    lower = f"{label} {renderer}".lower()
    if label == "Apple GPU (iOS)" or ("apple gpu" in lower and "angle" not in lower):
        return "ios", "arm64"
    if label in APPLE_SILICON_MIN_MACOS or "angle metal renderer: apple m" in lower:
        return "macos", "arm64"
    if "direct3d11" in lower or "d3d11" in lower:
        return "windows", "x86_64"
    if "adreno" in lower or "mali-" in lower:
        return "android", "arm64"
    return "", ""


def compatible_macos_platforms(chip_label: str) -> tuple[tuple[str, int], ...]:
    """Return weighted macOS arm64 platform presets valid for the given Apple Silicon chip."""
    min_ver = APPLE_SILICON_MIN_MACOS.get(chip_label, (11, 0))
    eligible = tuple(
        (plat, weight)
        for plat, weight in _MACOS_ARM64_VERSION_POOL
        if _parse_version_tuple(plat.split(":")[1]) >= min_ver
    )
    return eligible or (("macos:27.2.1:arm64", 1),)


def compatibility_error(
    platform: str,
    webgl: str,
    *,
    hardware_concurrency: int = 0,
    user_agent: str = "",
    chromium_screen: str = "",
    browser_window_size: str = "",
) -> str:
    """Validate cross-field hardware/OS/GPU/UA/display coherence. Empty settings inherit the host."""
    plat_parts = platform.split(":") if platform else []
    plat_family = plat_parts[0] if plat_parts else ""
    plat_ver_str = plat_parts[1] if len(plat_parts) > 1 else ""
    plat_arch = plat_parts[2] if len(plat_parts) > 2 else ""

    chip_label = webgl.partition("|")[0] if webgl else ""

    # 1. OS family & architecture vs GPU backend family.
    if webgl:
        req_os, req_arch = _webgl_target_family(webgl)
        if platform:
            if req_os and plat_family and req_os != plat_family:
                return (
                    f"显卡预设「{chip_label}」仅适用于 {req_os} 平台，不能搭配 {platform}。"
                    "请将运行平台或显卡型号调整为同一系统家族。"
                )
            if req_arch and plat_arch and req_arch != plat_arch:
                return (
                    f"显卡预设「{chip_label}」仅支持 {req_arch} 架构，不能搭配 {platform}。"
                )

            # 2. Apple Silicon chip generation vs minimum shipping macOS version.
            if plat_family == "macos" and chip_label in APPLE_SILICON_MIN_MACOS:
                min_ver = APPLE_SILICON_MIN_MACOS[chip_label]
                cur_ver = _parse_version_tuple(plat_ver_str)
                if cur_ver and cur_ver < min_ver:
                    min_text = _format_min_version(min_ver)
                    return (
                        f"{chip_label} 机型最低需要 macOS {min_text}，不能搭配 macOS {plat_ver_str}。"
                        f"请改选 macOS {min_text}+ 或将平台改为跟随系统。"
                    )
        if user_agent and req_os:
            ua_family = infer_os_family(user_agent)
            if ua_family and ua_family != req_os:
                return (
                    f"显卡预设「{chip_label}」仅适用于 {req_os} 平台，与自定义 User-Agent（{ua_family}）冲突。"
                )

    # 3. CPU logical core count vs Apple Silicon / platform hardware bounds.
    if webgl and hardware_concurrency and chip_label in APPLE_SILICON_VALID_CORES:
        valid_cores = APPLE_SILICON_VALID_CORES[chip_label]
        if hardware_concurrency not in valid_cores:
            valid_text = " / ".join(f"{c} 核" for c in valid_cores)
            return (
                f"{chip_label} 机型规格为 {valid_text}，不能搭配 {hardware_concurrency} 核逻辑处理器。"
            )
    if platform and hardware_concurrency:
        if plat_family == "ios" and hardware_concurrency > 6:
            return f"iOS 机型不支持 {hardware_concurrency} 核逻辑处理器（最高 6 核）。"
        if plat_family == "android" and hardware_concurrency > 10:
            return f"Android 机型不支持 {hardware_concurrency} 核逻辑处理器（最高 10 核）。"
        if plat_family == "windows" and hardware_concurrency == 11:
            return "Windows x86_64 机型不存在 11 核逻辑处理器，请改选偶数核心。"

    # 4. Explicit User-Agent OS family vs explicit platform family.
    if platform and user_agent:
        ua_family = infer_os_family(user_agent)
        if ua_family and plat_family and ua_family != plat_family:
            return (
                f"自定义 User-Agent 属于 {ua_family} 系统，与所选运行平台 {platform} 冲突。"
            )

    # 5. Screen preset vs platform form-factor, and window size vs screen work area.
    if chromium_screen:
        is_mobile_screen = chromium_screen in config._CHROMIUM_SCREEN_AVAIL_MOBILE
        if plat_family in ("android", "ios") and not is_mobile_screen:
            return f"移动平台 {platform} 不能搭配桌面屏幕预设 {chromium_screen}。"
        if plat_family in ("windows", "macos", "linux") and is_mobile_screen:
            return f"桌面平台 {platform} 不能搭配手机屏幕预设 {chromium_screen}。"
        if browser_window_size and "x" in browser_window_size:
            avail_map = config.CHROMIUM_SCREEN_AVAIL.get(
                plat_family or ("android" if is_mobile_screen else "windows"),
                config._CHROMIUM_SCREEN_AVAIL_DESKTOP,
            )
            avail_str = avail_map.get(chromium_screen)
            if avail_str and "x" in avail_str:
                try:
                    win_w, win_h = (int(x) for x in browser_window_size.split("x", 1))
                    avail_w, avail_h = (int(x) for x in avail_str.split("x", 1))
                except ValueError:
                    win_w = win_h = avail_w = avail_h = 0
                if win_w > avail_w or win_h > avail_h:
                    return (
                        f"启动窗口尺寸 {browser_window_size} 超过所选屏幕可用工作区 {avail_str}，"
                        "请调小启动窗口尺寸或改选更大屏幕预设。"
                    )

    return ""


def infer_os_family(raw: str) -> str:
    """Parse a platform name or UA for imports and previews, without a default."""
    text = (raw or "").strip().lower()
    if not text:
        return ""
    # Android also mentions Linux, iPhone mentions Mac OS X and Darwin ends in win.
    for family, tokens in (
        ("ios", ("ios", "iphone", "ipad")),
        ("android", ("android",)),
        ("macos", ("mac", "darwin", "osx", "os x")),
        ("windows", ("windows", "win32", "win64", "wow64", "winnt")),
        ("linux", ("linux", "ubuntu", "x11")),
    ):
        if any(token in text for token in tokens):
            return family
    return ""


def _expand_variants(
    cores: tuple[int, ...],
    screen_windows: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[int, str, str], ...]]:
    pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    variants: list[tuple[int, str, str]] = []
    for scr, wins in screen_windows:
        for win in wins:
            if (scr, win) not in seen_pairs:
                seen_pairs.add((scr, win))
                pairs.append((scr, win))
            for core in cores:
                variants.append((core, scr, win))
    return tuple(pairs), tuple(variants)


def _macos_template(
    *,
    label: str,
    chip: str,
    default_platform: str,
    weight: float,
    concurrency_choices: tuple[int, ...],
    memory_choices: tuple[int, ...],
    chassis_specs: tuple[tuple[tuple[int, ...], tuple[tuple[str, tuple[str, ...]], ...]], ...],
) -> dict[str, Any]:
    all_pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    all_variants: list[tuple[int, str, str]] = []
    seen_variants: set[tuple[int, str, str]] = set()
    for cores, sw_specs in chassis_specs:
        pairs, variants = _expand_variants(cores, sw_specs)
        for p in pairs:
            if p not in seen_pairs:
                seen_pairs.add(p)
                all_pairs.append(p)
        for v in variants:
            if v not in seen_variants:
                seen_variants.add(v)
                all_variants.append(v)
    return {
        "label": label,
        "weight": weight,
        "chromium_platform": default_platform,
        "platform_choices": compatible_macos_platforms(chip),
        "chromium_webgl": (
            f"{chip}|Google Inc. (Apple)|"
            f"ANGLE (Apple, ANGLE Metal Renderer: {chip}, Unspecified Version)"
        ),
        "concurrency_choices": concurrency_choices,
        "memory_choices": memory_choices,
        "screen_window_pairs": tuple(all_pairs),
        "hardware_variants": tuple(all_variants),
    }


# Real-world chassis-bound display/window profiles (all strictly <= macOS avail work area).
_MBA_13_SCREENS = (
    ("1280x800x24@2", ("1152x720", "1280x720")),
    ("1440x900x24@2", ("1024x768", "1152x720", "1200x760", "1240x780", "1280x720", "1280x760", "1280x800", "1320x820")),
    ("1680x1050x24@2", ("1200x760", "1240x780", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920")),
    ("1920x1080x24@1", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("1920x1080x24@2", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("2560x1440x24@1", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2560x1440x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
)
_MBA_136_15_SCREENS = (
    ("1280x832x24@2", ("1152x720", "1280x720")),
    ("1440x900x24@2", ("1024x768", "1152x720", "1200x760", "1240x780", "1280x720", "1280x760", "1280x800", "1320x820")),
    ("1470x956x24@2", ("1152x720", "1200x760", "1240x780", "1280x720", "1280x760", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840")),
    ("1680x1050x24@2", ("1200x760", "1240x780", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920")),
    ("1710x1112x24@2", ("1240x780", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960")),
    ("1920x1080x24@1", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("1920x1080x24@2", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("2560x1440x24@1", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2560x1440x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
)
_MBP_14_SCREENS = (
    ("1352x878x24@2", ("1024x768", "1152x720", "1200x760", "1240x780", "1280x720", "1280x760")),
    ("1512x982x24@2", ("1200x760", "1240x780", "1280x760", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900")),
    ("1800x1169x24@2", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("1920x1080x24@1", ("1280x800", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("1920x1080x24@2", ("1280x800", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("2304x1296x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2560x1440x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
)
_MBP_16_SCREENS = (
    ("1496x967x24@2", ("1200x760", "1240x780", "1280x760", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840")),
    ("1728x1117x24@2", ("1240x780", "1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("2048x1280x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2304x1296x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2560x1440x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("3008x1692x24@2", ("1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
)
_MAC_DESKTOP_SCREENS = (
    ("1920x1080x24@1", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("1920x1080x24@2", ("1280x800", "1320x820", "1360x840", "1400x860", "1440x840", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000")),
    ("2304x1296x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2560x1440x24@1", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("2560x1440x24@2", ("1360x840", "1400x860", "1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
    ("3008x1692x24@2", ("1440x900", "1520x900", "1600x920", "1680x960", "1720x1000", "1920x1080")),
)

# Curated real-world hardware templates verified against official vendor spec
# sheets, weighted by approximate real-world Apple Silicon installed-base share
# so mainstream M1/M2/M3/M4 Air & Pro dominate over niche flagship M5 Pro/Max.
_MACOS_TEMPLATES: tuple[dict[str, Any], ...] = (
    _macos_template(
        label='MacBook Air 13" / Mac mini / iMac (Apple M1 · 8核 / 8-16GB)',
        chip="Apple M1",
        default_platform="macos:15.5.0:arm64",
        weight=21.0,
        concurrency_choices=(8,),
        memory_choices=(8,),
        chassis_specs=(
            ((8,), _MBA_13_SCREENS),
            ((8,), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Air 13.6"/15" / Mac mini (Apple M2 · 8核 / 8-16GB)',
        chip="Apple M2",
        default_platform="macos:15.5.0:arm64",
        weight=23.0,
        concurrency_choices=(8,),
        memory_choices=(8,),
        chassis_specs=(
            ((8,), _MBA_136_15_SCREENS),
            ((8,), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" (Apple M1 Pro · 8/10核 / 16GB+)',
        chip="Apple M1 Pro",
        default_platform="macos:15.5.0:arm64",
        weight=7.0,
        concurrency_choices=(8, 10),
        memory_choices=(8,),
        chassis_specs=(
            ((8, 10), _MBP_14_SCREENS),
            ((10,), _MBP_16_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" / Mac Studio (Apple M1 Max · 10核 / 32GB+)',
        chip="Apple M1 Max",
        default_platform="macos:15.5.0:arm64",
        weight=1.5,
        concurrency_choices=(10,),
        memory_choices=(8,),
        chassis_specs=(
            ((10,), _MBP_14_SCREENS),
            ((10,), _MBP_16_SCREENS),
            ((10,), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" (Apple M2 Pro · 10/12核 / 16GB+)',
        chip="Apple M2 Pro",
        default_platform="macos:15.5.0:arm64",
        weight=7.0,
        concurrency_choices=(10, 12),
        memory_choices=(8,),
        chassis_specs=(
            ((10,), _MBP_14_SCREENS),
            ((12,), _MBP_16_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" / Mac Studio (Apple M2 Max · 12核 / 32GB+)',
        chip="Apple M2 Max",
        default_platform="macos:15.5.0:arm64",
        weight=1.5,
        concurrency_choices=(12,),
        memory_choices=(8,),
        chassis_specs=(
            ((12,), _MBP_14_SCREENS),
            ((12,), _MBP_16_SCREENS),
            ((12,), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Air / Pro / iMac (Apple M3 · 8核 / 8-16GB)',
        chip="Apple M3",
        default_platform="macos:15.5.0:arm64",
        weight=21.0,
        concurrency_choices=(8,),
        memory_choices=(8,),
        chassis_specs=(
            ((8,), _MBA_136_15_SCREENS),
            ((8,), _MBP_14_SCREENS),
            ((8,), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" (Apple M3 Pro · 11/12核 / 18GB+)',
        chip="Apple M3 Pro",
        default_platform="macos:15.5.0:arm64",
        weight=6.0,
        concurrency_choices=(11, 12),
        memory_choices=(8,),
        chassis_specs=(
            ((11,), _MBP_14_SCREENS),
            ((12,), _MBP_16_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" (Apple M3 Max · 14/16核 / 36GB+)',
        chip="Apple M3 Max",
        default_platform="macos:15.5.0:arm64",
        weight=1.8,
        concurrency_choices=(14, 16),
        memory_choices=(8,),
        chassis_specs=(
            ((14,), _MBP_14_SCREENS),
            ((14, 16), _MBP_16_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Air / Pro / Mac mini (Apple M4 · 8/10核 / 16GB+)',
        chip="Apple M4",
        default_platform="macos:15.5.0:arm64",
        weight=17.0,
        concurrency_choices=(8, 10),
        memory_choices=(8,),
        chassis_specs=(
            ((10,), _MBA_136_15_SCREENS),
            ((10,), _MBP_14_SCREENS),
            ((8, 10), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" / Mac mini (Apple M4 Pro · 12/14核 / 24GB+)',
        chip="Apple M4 Pro",
        default_platform="macos:26.4.0:arm64",
        weight=4.5,
        concurrency_choices=(12, 14),
        memory_choices=(8,),
        chassis_specs=(
            ((12,), _MBP_14_SCREENS),
            ((14,), _MBP_16_SCREENS),
            ((12, 14), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" / Mac Studio (Apple M4 Max · 14/16核 / 36GB+)',
        chip="Apple M4 Max",
        default_platform="macos:26.4.0:arm64",
        weight=1.8,
        concurrency_choices=(14, 16),
        memory_choices=(8,),
        chassis_specs=(
            ((14,), _MBP_14_SCREENS),
            ((14, 16), _MBP_16_SCREENS),
            ((14, 16), _MAC_DESKTOP_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14" / MacBook Air (Apple M5 · 10核 / 16GB+)',
        chip="Apple M5",
        default_platform="macos:27.2.1:arm64",
        weight=2.2,
        concurrency_choices=(10,),
        memory_choices=(8,),
        chassis_specs=(
            ((10,), _MBA_136_15_SCREENS),
            ((10,), _MBP_14_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" (Apple M5 Pro · 14核 / 24GB+)',
        chip="Apple M5 Pro",
        default_platform="macos:27.2.1:arm64",
        weight=1.1,
        concurrency_choices=(14,),
        memory_choices=(8,),
        chassis_specs=(
            ((14,), _MBP_14_SCREENS),
            ((14,), _MBP_16_SCREENS),
        ),
    ),
    _macos_template(
        label='MacBook Pro 14"/16" / Mac Studio (Apple M5 Max · 16/18核 / 36GB+)',
        chip="Apple M5 Max",
        default_platform="macos:27.2.1:arm64",
        weight=0.7,
        concurrency_choices=(16, 18),
        memory_choices=(8,),
        chassis_specs=(
            ((16,), _MBP_14_SCREENS),
            ((16, 18), _MBP_16_SCREENS),
            ((16, 18), _MAC_DESKTOP_SCREENS),
        ),
    ),
)

_WIN_OFFICE_SCREENS: tuple[tuple[str, str], ...] = (
    ("1366x768x24@1", "1280x720"),
    ("1440x900x24@1", "1280x760"),
    ("1440x900x24@1", "1360x840"),
    ("1536x864x24@1.25", "1240x780"),
    ("1536x864x24@1.25", "1280x760"),
    ("1536x864x24@1.25", "1280x800"),
    ("1600x900x24@1", "1280x800"),
    ("1600x900x24@1", "1360x840"),
    ("1600x900x24@1", "1440x840"),
    ("1920x1080x24@1", "1280x720"),
    ("1920x1080x24@1", "1280x800"),
    ("1920x1080x24@1", "1360x840"),
    ("1920x1080x24@1", "1400x860"),
    ("1920x1080x24@1", "1440x900"),
    ("1920x1080x24@1", "1520x900"),
    ("1920x1080x24@1", "1600x920"),
    ("1920x1080x24@1.25", "1280x760"),
    ("1920x1080x24@1.25", "1280x800"),
    ("1920x1080x24@1.25", "1360x840"),
    ("1920x1080x24@1.25", "1440x900"),
)

_WIN_LAPTOP_SCREENS: tuple[tuple[str, str], ...] = (
    ("1280x800x24@1.5", "1152x720"),
    ("1280x800x24@1.5", "1200x760"),
    ("1366x768x24@1", "1280x720"),
    ("1536x864x24@1.25", "1240x780"),
    ("1536x864x24@1.25", "1280x760"),
    ("1536x864x24@1.25", "1280x800"),
    ("1536x960x24@1.25", "1280x800"),
    ("1536x960x24@1.25", "1360x840"),
    ("1536x960x24@1.25", "1440x900"),
    ("1707x960x24@1.5", "1360x840"),
    ("1707x960x24@1.5", "1440x900"),
    ("1707x960x24@1.5", "1520x900"),
    ("1920x1080x24@1.25", "1280x800"),
    ("1920x1080x24@1.25", "1360x840"),
    ("1920x1080x24@1.25", "1400x860"),
    ("1920x1080x24@1.25", "1440x900"),
    ("1920x1080x24@1.25", "1520x900"),
    ("1920x1080x24@1", "1360x840"),
    ("1920x1080x24@1", "1440x900"),
    ("2048x1152x24@1.25", "1440x900"),
    ("2048x1152x24@1.25", "1600x920"),
    ("2560x1440x24@1.25", "1440x900"),
    ("2560x1440x24@1.25", "1600x920"),
    ("2560x1600x24@1.5", "1440x900"),
    ("2560x1600x24@1.5", "1600x920"),
)

_WIN_DESKTOP_SCREENS: tuple[tuple[str, str], ...] = (
    ("1600x900x24@1", "1360x840"),
    ("1600x900x24@1", "1440x840"),
    ("1707x960x24@1.5", "1440x900"),
    ("1707x960x24@1.5", "1520x900"),
    ("1920x1080x24@1", "1280x800"),
    ("1920x1080x24@1", "1360x840"),
    ("1920x1080x24@1", "1400x860"),
    ("1920x1080x24@1", "1440x900"),
    ("1920x1080x24@1", "1520x900"),
    ("1920x1080x24@1", "1600x920"),
    ("1920x1080x24@1", "1680x960"),
    ("1920x1080x24@1.25", "1440x900"),
    ("1920x1080x24@1.25", "1600x920"),
    ("2048x1152x24@1.25", "1440x900"),
    ("2048x1152x24@1.25", "1600x920"),
    ("2048x1152x24@1.25", "1680x960"),
    ("2560x1440x24@1", "1440x900"),
    ("2560x1440x24@1", "1600x920"),
    ("2560x1440x24@1", "1680x960"),
    ("2560x1440x24@1", "1720x1000"),
    ("2560x1440x24@1", "1920x1080"),
    ("2560x1440x24@1.25", "1600x920"),
    ("2560x1440x24@1.25", "1680x960"),
    ("2560x1440x24@1.25", "1720x1000"),
    ("2560x1440x24@1.25", "1920x1080"),
    ("3840x2160x24@1.5", "1680x960"),
    ("3840x2160x24@1.5", "1920x1080"),
)

_WINDOWS_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "label": "Windows PC (Intel UHD 630 · 4-8核 / 4-8GB)",
        "chromium_platform": "windows:10.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 11.0,
        "chromium_webgl": "Intel UHD 630|Google Inc. (Intel)|ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (4, 6, 8),
        "memory_choices": (4, 8),
        "screen_window_pairs": _WIN_OFFICE_SCREENS,
    },
    {
        "label": "Windows PC (Intel UHD 730 · 6-12核 / 8GB+)",
        "chromium_platform": "windows:15.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 9.0,
        "chromium_webgl": "Intel UHD 730|Google Inc. (Intel)|ANGLE (Intel, Intel(R) UHD Graphics 730 (0x00004692) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (6, 8, 12),
        "memory_choices": (4, 8),
        "screen_window_pairs": _WIN_OFFICE_SCREENS,
    },
    {
        "label": "Windows Desktop (Intel UHD 770 · 8-16核 / 16GB+)",
        "chromium_platform": "windows:15.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 8.0,
        "chromium_webgl": "Intel UHD 770|Google Inc. (Intel)|ANGLE (Intel, Intel(R) UHD Graphics 770 (0x00004680) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Laptop (Intel Iris Xe · 8/12核 / 8-16GB)",
        "chromium_platform": "windows:15.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 16.0,
        "chromium_webgl": "Intel Iris Xe|Google Inc. (Intel)|ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x00009A49) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12),
        "memory_choices": (4, 8),
        "screen_window_pairs": _WIN_LAPTOP_SCREENS,
    },
    {
        "label": "Windows Ultra Laptop (Intel Arc · 12-16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_11_X64_VERSION_POOL,
        "weight": 5.0,
        "chromium_webgl": "Intel Arc Graphics|Google Inc. (Intel)|ANGLE (Intel, Intel(R) Arc(TM) Graphics (0x00007D55) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (12, 14, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_LAPTOP_SCREENS,
    },
    {
        "label": "Windows PC (NVIDIA GTX 1650 · 6-12核 / 8-16GB)",
        "chromium_platform": "windows:10.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 7.0,
        "chromium_webgl": "NVIDIA GeForce GTX 1650|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce GTX 1650 (0x00001F82) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (6, 8, 12),
        "memory_choices": (4, 8),
        "screen_window_pairs": _WIN_OFFICE_SCREENS,
    },
    {
        "label": "Windows Desktop (NVIDIA GTX 1660 SUPER · 6-12核 / 16GB)",
        "chromium_platform": "windows:10.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 6.0,
        "chromium_webgl": "NVIDIA GeForce GTX 1660 SUPER|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER (0x000021C4) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (6, 8, 12),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Desktop (NVIDIA RTX 2060 · 6-12核 / 16GB)",
        "chromium_platform": "windows:15.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 6.0,
        "chromium_webgl": "NVIDIA GeForce RTX 2060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 2060 (0x00001F08) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (6, 8, 12),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Desktop (NVIDIA RTX 3060 · 8-16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 12.0,
        "chromium_webgl": "NVIDIA GeForce RTX 3060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Desktop (NVIDIA RTX 4060 · 8-16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 10.0,
        "chromium_webgl": "NVIDIA GeForce RTX 4060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 (0x00002882) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Workstation (NVIDIA RTX 4070 · 12/16核 / 32GB)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_11_X64_VERSION_POOL,
        "weight": 4.0,
        "chromium_webgl": "NVIDIA GeForce RTX 4070|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 4070 (0x00002786) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Desktop (AMD Radeon RX 6600 · 8-16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "weight": 5.0,
        "chromium_webgl": "AMD Radeon RX 6600|Google Inc. (AMD)|ANGLE (AMD, AMD Radeon RX 6600 (0x00000073) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
    {
        "label": "Windows Ryzen Laptop (AMD Radeon 780M · 12/16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_11_X64_VERSION_POOL,
        "weight": 5.0,
        "chromium_webgl": "AMD Radeon 780M|Google Inc. (AMD)|ANGLE (AMD, AMD Radeon 780M Graphics (0x000015BF) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_LAPTOP_SCREENS,
    },
    {
        "label": "Windows Desktop (AMD Radeon RX 7600 · 8-16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_11_X64_VERSION_POOL,
        "weight": 4.0,
        "chromium_webgl": "AMD Radeon RX 7600|Google Inc. (AMD)|ANGLE (AMD, AMD Radeon RX 7600 (0x00007480) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": _WIN_DESKTOP_SCREENS,
    },
)

_LINUX_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "label": "Linux Workstation (8/12核 / 8GB)",
        "chromium_platform": "linux:6.8.0:x86_64",
        "platform_choices": (("linux:6.8.0:x86_64", 1),),
        "chromium_webgl": "",
        "concurrency_choices": (8, 12),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1920x1080x24@1", "1440x900"),
            ("2560x1440x24@1", "1920x1080"),
        ),
    },
)

_ANDROID_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "label": "Android 15 · Google Pixel 9",
        "chromium_platform": "android:15.0.0:arm64:Pixel 9",
        "platform_choices": (("android:15.0.0:arm64:Pixel 9", 1),),
        "chromium_webgl": "ARM Mali-G715|ARM|Mali-G715",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("412x915x24@2.625", "412x915"),
            ("360x780x24@3", "360x780"),
        ),
    },
    {
        "label": "Android 14 · Galaxy S24",
        "chromium_platform": "android:14.0.0:arm64:SM-S921B",
        "platform_choices": (("android:14.0.0:arm64:SM-S921B", 1),),
        "chromium_webgl": "Qualcomm Adreno 740|Qualcomm|Adreno (TM) 740",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("360x780x24@3", "360x780"),
            ("412x915x24@2.625", "412x915"),
        ),
    },
)

_IOS_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "label": "iOS 18 · iPhone 16 Pro",
        "chromium_platform": "ios:18.2:arm64",
        "platform_choices": (("ios:18.2:arm64", 1),),
        "chromium_webgl": "Apple GPU (iOS)|Apple Inc.|Apple GPU",
        "concurrency_choices": (6,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("393x852x24@3", "393x852"),
            ("430x932x24@3", "430x932"),
        ),
    },
    {
        "label": "iOS 17 · iPhone 15",
        "chromium_platform": "ios:17.6:arm64",
        "platform_choices": (("ios:17.6:arm64", 1),),
        "chromium_webgl": "Apple GPU (iOS)|Apple Inc.|Apple GPU",
        "concurrency_choices": (6,),
        "memory_choices": (4, 8),
        "screen_window_pairs": (
            ("390x844x24@3", "390x844"),
            ("393x852x24@3", "393x852"),
        ),
    },
)

TEMPLATES = {
    "macos": _MACOS_TEMPLATES,
    "windows": _WINDOWS_TEMPLATES,
    "linux": _LINUX_TEMPLATES,
    "android": _ANDROID_TEMPLATES,
    "ios": _IOS_TEMPLATES,
}


def validate_template(family: str, template: dict[str, Any]) -> None:
    """Validate every possible choice in a hardware template, not just one seed."""
    platform_choices = template.get("platform_choices") or ((template["chromium_platform"], 1),)
    webgl = template["chromium_webgl"]
    if webgl and webgl not in config.CHROMIUM_WEBGL_PRESETS:
        raise ValueError("模板中的显卡预设不受支持")
    cores = template["concurrency_choices"]
    memory = template["memory_choices"]
    if not cores or not set(cores).issubset(config.CHROMIUM_HARDWARE_CONCURRENCY_VALUES):
        raise ValueError("模板中的处理器数量不受支持")
    if family == "macos" and not set(cores).issubset(APPLE_SILICON_VALID_CORES.get(webgl.partition("|")[0], ())):
        raise ValueError("模板中的机型与处理器数量不匹配")
    if not memory or not set(memory).issubset(config.CHROMIUM_DEVICE_MEMORY_VALUES):
        raise ValueError("模板中的网页设备内存不受支持")
    for plat, weight in platform_choices:
        if weight <= 0:
            raise ValueError("模板中的平台权重必须大于 0")
        if plat not in config.CHROMIUM_PLATFORM_PRESETS or plat.partition(":")[0] != family:
            raise ValueError(f"模板中的运行平台不受支持: {plat}")
        for core_count in cores:
            if error := compatibility_error(plat, webgl, hardware_concurrency=core_count):
                raise ValueError(error)
    pairs = template["screen_window_pairs"]
    if not pairs:
        raise ValueError("模板没有可用的屏幕和窗口组合")
    for screen, window in pairs:
        work_area = config.CHROMIUM_SCREEN_AVAIL[family].get(screen)
        if not work_area or screen not in config.CHROMIUM_SCREEN_PRESETS or window not in config.CHROMIUM_BROWSER_WINDOW_SIZES:
            raise ValueError("模板中的屏幕或窗口尺寸不受支持")
        width, height = map(int, window.split("x"))
        max_width, max_height = map(int, work_area.split("x"))
        if width > max_width or height > max_height:
            raise ValueError("模板中的启动窗口超出屏幕工作区")
    for variant in template.get("hardware_variants") or ():
        v_cores, v_screen, v_window = variant
        if v_cores not in cores or (v_screen, v_window) not in pairs:
            raise ValueError("模板中的硬件规格变体引用了未声明的核数或屏幕组合")


def _installed_major_version(chromium_version: str = "") -> str:
    try:
        if chromium_version:
            return chromium_version.split(".", 1)[0]
        _, default_ver, _ = chromium_native.build_catalog()
        if default_ver:
            return default_ver.split(".", 1)[0]
    except Exception:  # noqa: BLE001
        pass
    return "159"


def _reduced_user_agent(os_family: str, major: str, platform_spec: str = "") -> str:
    if os_family == "android":
        return (
            f"Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile Safari/537.36"
        )
    if os_family == "ios":
        raw_ver = platform_spec.split(":")[1] if platform_spec and ":" in platform_spec else "18.2"
        ios_token = raw_ver.replace(".", "_") or "18_2"
        return (
            f"Mozilla/5.0 (iPhone; CPU iPhone OS {ios_token} like Mac OS X) AppleWebKit/605.1.15 "
            f"(KHTML, like Gecko) CriOS/{major}.0.0.0 Mobile/15E148 Safari/604.1"
        )
    if os_family == "macos":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif os_family == "linux":
        os_token = "X11; Linux x86_64"
    else:
        # Chrome freezes desktop Windows UA at Windows NT 10.0 for both Windows 10 and Windows 11;
        # Windows 11 (15.0.0 / 19.0.0) is reported strictly via Sec-CH-UA-Platform-Version.
        os_token = "Windows NT 10.0; Win64; x64"
    return (
        f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


def _host_is_windows_11() -> bool:
    if host_platform.family != "windows":
        return False
    get_win_ver = getattr(sys, "getwindowsversion", None)
    if callable(get_win_ver):
        try:
            ver = get_win_ver()
            return int(getattr(ver, "build", 0) or 0) >= 22000
        except OSError:
            return False
    return False


def _pick_weighted_platform(rng: random.Random, template: dict[str, Any]) -> str:
    choices = template.get("platform_choices")
    if not choices:
        return str(template["chromium_platform"])
    if _host_is_windows_11():
        win11 = [(plat, weight) for plat, weight in choices if not str(plat).startswith("windows:10.")]
        if win11:
            choices = win11
    platforms = [plat for plat, _ in choices]
    weights = [weight for _, weight in choices]
    return rng.choices(platforms, weights=weights, k=1)[0]


def resolve_os_family(os_family: str = "auto") -> str:
    normalized = (os_family or "auto").strip().lower()
    if normalized == "auto":
        family = host_platform.family
        return family if family in ("macos", "windows", "linux") else "windows"
    if normalized == "mobile":
        # Prefer Android Chrome on Chromium so BoringSSL JA3/JA4 & HTTP/2 frames
        # match the JS fingerprint natively without WebKit TLS divergence.
        return "android"
    if normalized not in ("macos", "windows", "linux", "android", "ios"):
        raise ValueError("不支持的画像系统类型，可选 auto / mobile / macos / windows / linux / android / ios")
    return normalized


def hardware_signature(item: Mapping[str, Any]) -> str:
    """Canonical clustering signature of the visible hardware/OS/display tuple."""
    plat = str(item.get("chromium_platform") or "").strip()
    webgl = str(item.get("chromium_webgl") or "").strip()
    cores = int(item.get("chromium_hardware_concurrency") or 0)
    mem = int(item.get("chromium_device_memory") or 0)
    screen = str(item.get("chromium_screen") or "").strip()
    win = str(item.get("browser_window_size") or "").strip()
    if not any((plat, webgl, screen, win)) and not cores:
        return ""
    return f"{plat}|{webgl}|{cores}|{mem}|{screen}|{win}"


def count_collision_pairs(signatures: Iterable[str]) -> int:
    """Return total unordered colliding pairs sum(c*(c-1)//2) across non-empty signatures."""
    counts = Counter(sig for sig in signatures if sig)
    return sum(c * (c - 1) // 2 for c in counts.values() if c > 1)


def hardware_tuple_signature(item: Mapping[str, Any] | str) -> str:
    """OS-version-independent pure hardware tuple (WebGL|cores|memory|screen|window)."""
    if isinstance(item, str):
        return item.partition("|")[2] if "|" in item else ""
    full = hardware_signature(item)
    return full.partition("|")[2] if full else ""


def load_existing_hardware_signatures(
    conn,
    *,
    exclude_profile_id: str | None = None,
    include_drafts: bool = True,
    exclude_draft_id: str | None = None,
) -> dict[str, int]:
    """Load usage counts of existing profiles (and active preview drafts) for sampling without replacement."""
    counts: dict[str, int] = {}
    try:
        if exclude_profile_id:
            rows = conn.execute(
                """SELECT chromium_platform, chromium_webgl, chromium_hardware_concurrency,
                          chromium_device_memory, chromium_screen, browser_window_size
                   FROM profiles WHERE id != ?""",
                (exclude_profile_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT chromium_platform, chromium_webgl, chromium_hardware_concurrency,
                          chromium_device_memory, chromium_screen, browser_window_size
                   FROM profiles"""
            ).fetchall()
    except Exception:  # noqa: BLE001
        return counts
    for row in rows:
        sig = hardware_signature(dict(row))
        if sig:
            counts[sig] = counts.get(sig, 0) + 1
    if include_drafts:
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
            if exclude_draft_id:
                draft_rows = conn.execute(
                    "SELECT preset FROM profile_preset_drafts WHERE selection_id IS NOT NULL AND created_at >= ? AND id != ?",
                    (cutoff, exclude_draft_id),
                ).fetchall()
            else:
                draft_rows = conn.execute(
                    "SELECT preset FROM profile_preset_drafts WHERE selection_id IS NOT NULL AND created_at >= ?",
                    (cutoff,),
                ).fetchall()
            for drow in draft_rows:
                try:
                    bundle = json.loads(drow["preset"] or "{}")
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(bundle, dict):
                    sig = hardware_signature(bundle)
                    if sig:
                        counts[sig] = counts.get(sig, 0) + 1
        except Exception:  # noqa: BLE001
            pass
    return counts


def enumerate_hardware_candidates(os_family: str = "auto") -> list[tuple[dict[str, Any], float]]:
    """Expand every spec-verified hardware combination for ``os_family`` with its market weight."""
    target_os = resolve_os_family(os_family)
    by_sig: dict[str, tuple[dict[str, Any], float]] = {}
    for tmpl in TEMPLATES[target_os]:
        validate_template(target_os, tmpl)
        tmpl_weight = float(tmpl.get("weight", 1.0))
        plat_choices = tmpl.get("platform_choices") or ((tmpl["chromium_platform"], 1),)
        total_plat_w = sum(float(w) for _, w in plat_choices) or 1.0
        variants = tmpl.get("hardware_variants")
        if variants:
            hw_tuples = list(variants)
        else:
            hw_tuples = [
                (c, s, w)
                for c in tmpl["concurrency_choices"]
                for s, w in tmpl["screen_window_pairs"]
            ]
        mem_choices = list(tmpl["memory_choices"])
        denom = max(1, len(hw_tuples) * len(mem_choices))
        for plat, plat_w in plat_choices:
            p_share = (float(plat_w) / total_plat_w)
            cand_w = (tmpl_weight * p_share) / denom
            for cores, screen, win in hw_tuples:
                for mem in mem_choices:
                    cand = {
                        "template_label": tmpl["label"],
                        "chromium_platform": plat,
                        "chromium_webgl": tmpl["chromium_webgl"],
                        "chromium_hardware_concurrency": int(cores),
                        "chromium_device_memory": int(mem),
                        "chromium_screen": screen,
                        "browser_window_size": win,
                    }
                    sig = hardware_signature(cand)
                    cand["hardware_signature"] = sig
                    if sig in by_sig:
                        prev_cand, prev_w = by_sig[sig]
                        by_sig[sig] = (prev_cand, prev_w + cand_w)
                    else:
                        by_sig[sig] = (cand, cand_w)
    return list(by_sig.values())


def generate_chromium_preset(
    os_family: str = "auto",
    *,
    chromium_version: str = "",
    seed: int | None = None,
    proxy_country: str = "",
    proxy_timezone: str = "",
    proxy_exit_ip: str = "",
    exclude_signatures: Iterable[str] | Mapping[str, int] | None = None,
    min_window_size: str = "",
) -> dict[str, Any]:
    """Generate a complete, spec-verified Chromium fingerprint bundle.

    When ``exclude_signatures`` is provided (a set/list of used signatures or a
    ``{signature: count}`` mapping), draws **without replacement** weighted by
    real-world market share until every unique hardware combination is exhausted,
    then falls back to the least-used tier and sets ``hardware_pool_exhausted=True``.
    """
    target_os = resolve_os_family(os_family)
    host_os = host_platform.family
    cross_os = bool(host_os in ("macos", "windows", "linux") and target_os != host_os)
    rng = random.Random(seed if seed is not None else int.from_bytes(os.urandom(8), "big"))

    candidates = enumerate_hardware_candidates(target_os)
    if target_os == "windows" and _host_is_windows_11():
        win11_only = [
            item for item in candidates if not str(item[0].get("chromium_platform", "")).startswith("windows:10.")
        ]
        if win11_only:
            candidates = win11_only
    if min_window_size and "x" in min_window_size:
        try:
            req_w, req_h = (int(x) for x in min_window_size.strip().split("x", 1))
        except ValueError:
            req_w = req_h = 0
        if req_w > 0 and req_h > 0:
            avail_map = config.CHROMIUM_SCREEN_AVAIL.get(target_os, {})
            fitting = []
            for item in candidates:
                avail_str = avail_map.get(str(item[0].get("chromium_screen") or ""))
                if avail_str and "x" in avail_str:
                    aw, ah = (int(x) for x in avail_str.split("x", 1))
                    if aw >= req_w and ah >= req_h:
                        fitting.append(item)
            if fitting:
                candidates = fitting
    pool_size = len(candidates)
    used_counts: dict[str, int] = {}
    if isinstance(exclude_signatures, Mapping):
        for k, v in exclude_signatures.items():
            if k and int(v or 0) > 0:
                used_counts[str(k)] = int(v)
    elif exclude_signatures is not None:
        for k in exclude_signatures:
            if k:
                used_counts[str(k)] = used_counts.get(str(k), 0) + 1

    if used_counts:
        min_use = min(used_counts.get(cand["hardware_signature"], 0) for cand, _ in candidates)
        eligible = [(cand, w) for cand, w in candidates if used_counts.get(cand["hardware_signature"], 0) == min_use]
        # Secondary preference: among least-used full signatures, also avoid repeating the
        # pure hardware tuple (WebGL + cores + memory + screen + window) differing only by OS minor version.
        hw_used: dict[str, int] = {}
        for sig, cnt in used_counts.items():
            tkey = hardware_tuple_signature(sig)
            if tkey:
                hw_used[tkey] = hw_used.get(tkey, 0) + cnt
        if hw_used and len(eligible) > 1:
            min_hw_use = min(hw_used.get(hardware_tuple_signature(cand["hardware_signature"]), 0) for cand, _ in eligible)
            hw_eligible = [
                (cand, w)
                for cand, w in eligible
                if hw_used.get(hardware_tuple_signature(cand["hardware_signature"]), 0) == min_hw_use
            ]
            if hw_eligible:
                eligible = hw_eligible
        pool_exhausted = min_use > 0
        collision = min_use > 0
    else:
        eligible = candidates
        pool_exhausted = False
        collision = False

    picked_cand = rng.choices([c for c, _ in eligible], weights=[w for _, w in eligible], k=1)[0]
    chosen_platform = picked_cand["chromium_platform"]
    chosen_webgl = picked_cand["chromium_webgl"]
    concurrency = picked_cand["chromium_hardware_concurrency"]
    memory = picked_cand["chromium_device_memory"]
    screen = picked_cand["chromium_screen"]
    window_size = picked_cand["browser_window_size"]
    hw_sig = picked_cand["hardware_signature"]
    major = _installed_major_version(chromium_version)
    ua = config.validate_chromium_user_agent(_reduced_user_agent(target_os, major, chosen_platform))

    # Align website language (and therefore Chromium's default SpeechSynthesis voice)
    # plus timezone strictly to the bound proxy's IP geo when known; otherwise leave
    # empty ("") so Moltskin dynamically auto-matches the real proxy/direct exit IP
    # instead of rolling a random unrelated region (Issue #14).
    px_country = (proxy_country or "").strip().upper()
    px_tz = (proxy_timezone or "").strip()
    px_ip = (proxy_exit_ip or "").strip()
    if (not px_country or not px_tz) and px_ip:
        ip_country, ip_tz = geoip.country_and_timezone_for_ip(px_ip)
        px_country = px_country or ip_country
        px_tz = px_tz or ip_tz
    if px_country or px_tz:
        derived_lang = geoip.locale_for_country(px_country) if px_country else ""
        if derived_lang and derived_lang not in config.CHROMIUM_BROWSER_LANGUAGES:
            derived_lang = "en-US"
        derived_tz = px_tz if (px_tz and config.valid_browser_timezone(px_tz)) else ""
        if not derived_tz and px_country:
            derived_tz = geoip.timezone_for_country(px_country)
        browser_language, browser_timezone = derived_lang, derived_tz
    else:
        browser_language, browser_timezone = "", ""

    tls_native_aligned = target_os != "ios"
    if target_os == "android":
        fidelity_note = (
            "移动端 Chromium 同源画像（BoringSSL JA3/JA4 与 HTTP/2 帧特征和 Android Chrome 原生一致）"
        )
    elif target_os == "ios":
        fidelity_note = (
            "移动端 iOS 兼容模拟（底层 TLS 握手仍为 Chromium BoringSSL 而非 WebKit SecureTransport，高风控站点建议优先选用 Android 画像）"
        )
    elif cross_os:
        fidelity_note = (
            "跨系统兼容模拟（已启用平台字体白名单、WebGL 参数与扩展画像及亚像素防关联微扰，高风控平台优先推荐同系统原生画像）"
        )
    else:
        fidelity_note = (
            "原生同宿主真机规格（已同步芯片代际 OS 版本、核数/屏幕配对、WebGL 参数/扩展与 WebGPU 档位，搭配字体受限可收窄至出厂系统字体集）"
        )

    return {
        "os_family": target_os,
        "host_os_family": host_os,
        "cross_os_simulated": cross_os,
        "tls_native_aligned": tls_native_aligned,
        "fidelity_note": fidelity_note,
        "template_label": picked_cand["template_label"],
        "hardware_signature": hw_sig,
        "hardware_pool_size": pool_size,
        "hardware_pool_exhausted": pool_exhausted,
        "hardware_collision": collision,
        "chromium_platform": chosen_platform,
        "chromium_user_agent": ua,
        "chromium_webgl": chosen_webgl,
        "chromium_screen": screen,
        "browser_window_size": window_size,
        "browser_language": browser_language,
        "browser_timezone": browser_timezone,
        "chromium_hardware_concurrency": concurrency,
        "chromium_device_memory": memory,
        "chromium_canvas_noise": True,
        "chromium_audio_noise": True,
        "geolocation": "auto",
        "webrtc_policy": "proxy",
    }
