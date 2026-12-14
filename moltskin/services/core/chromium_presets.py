"""Self-consistent real-world Chromium fingerprint templates and coherence validator."""

from __future__ import annotations

import os
import random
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
    "Apple M2": (12, 5),
    "Apple M2 Pro": (12, 5),
    "Apple M3": (14, 0),
    "Apple M3 Pro": (14, 0),
    "Apple M4": (15, 0),
    "Apple M4 Pro": (15, 0),
    "Apple M5": (26, 0),
    "Apple M5 Pro": (26, 0),
    "Apple M5 Max": (26, 0),
}

# Valid CPU logical core counts per Apple Silicon GPU model.
APPLE_SILICON_VALID_CORES: dict[str, tuple[int, ...]] = {
    "Apple M1": (8,),
    "Apple M1 Pro": (8, 10),
    "Apple M2": (8,),
    "Apple M2 Pro": (10, 12),
    "Apple M3": (8,),
    "Apple M3 Pro": (11, 12),
    "Apple M4": (8, 10),
    "Apple M4 Pro": (12, 14),
    "Apple M5": (10,),
    "Apple M5 Pro": (14,),
    "Apple M5 Max": (16, 18),
}

# Weighted real-world OS version pools so batch-generated profiles reflect
# modern population distributions instead of clustering on one outdated release.
_MACOS_ARM64_VERSION_POOL: tuple[tuple[str, int], ...] = (
    ("macos:14.6.0:arm64", 6),
    ("macos:15.3.2:arm64", 12),
    ("macos:15.5.0:arm64", 18),
    ("macos:26.2.0:arm64", 16),
    ("macos:26.4.0:arm64", 20),
    ("macos:27.1.0:arm64", 14),
    ("macos:27.2.1:arm64", 14),
)

_WINDOWS_X64_VERSION_POOL: tuple[tuple[str, int], ...] = (
    ("windows:10.0.0:x86_64", 28),
    ("windows:15.0.0:x86_64", 36),
    ("windows:19.0.0:x86_64", 36),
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
        return "windows", ""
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
) -> str:
    """Validate cross-field hardware/OS/GPU/UA coherence. Empty settings inherit the host."""
    plat_parts = platform.split(":") if platform else []
    plat_family = plat_parts[0] if plat_parts else ""
    plat_ver_str = plat_parts[1] if len(plat_parts) > 1 else ""
    plat_arch = plat_parts[2] if len(plat_parts) > 2 else ""

    chip_label = webgl.partition("|")[0] if webgl else ""

    # 1. OS family & architecture vs GPU backend family.
    if platform and webgl:
        req_os, req_arch = _webgl_target_family(webgl)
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

    # 3. Apple Silicon GPU vs explicit logical CPU core count.
    if webgl and hardware_concurrency and chip_label in APPLE_SILICON_VALID_CORES:
        valid_cores = APPLE_SILICON_VALID_CORES[chip_label]
        if hardware_concurrency not in valid_cores:
            valid_text = " / ".join(f"{c} 核" for c in valid_cores)
            return (
                f"{chip_label} 机型规格为 {valid_text}，不能搭配 {hardware_concurrency} 核逻辑处理器。"
            )

    # 4. Explicit User-Agent OS family vs explicit platform family.
    if platform and user_agent:
        ua_family = infer_os_family(user_agent)
        if ua_family and plat_family and ua_family != plat_family:
            return (
                f"自定义 User-Agent 属于 {ua_family} 系统，与所选运行平台 {platform} 冲突。"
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
        ("windows", ("win",)),
        ("linux", ("linux", "ubuntu", "x11")),
    ):
        if any(token in text for token in tokens):
            return family
    return ""


# Curated real-world hardware templates verified against official vendor spec
# sheets. Each macOS template binds (cores, screen, window) per physical chassis
# form factor (e.g. 14" vs 16" MacBook Pro) and samples OS versions strictly at
# or above the chip's shipping macOS floor.
_MACOS_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "label": 'MacBook Air 13" (Apple M1 · 8核 / 8GB)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M1"),
        "chromium_webgl": "Apple M1|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1440x900x24@2", "1280x800"),
            ("1920x1080x24@2", "1440x900"),
            ("2560x1440x24@1", "1440x900"),
        ),
        "hardware_variants": (
            (8, "1440x900x24@2", "1280x800"),
            (8, "1920x1080x24@2", "1440x900"),
            (8, "2560x1440x24@1", "1440x900"),
        ),
    },
    {
        "label": 'MacBook Air 13.6" (Apple M2 · 8核 / 8-16GB)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M2"),
        "chromium_webgl": "Apple M2|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1470x956x24@2", "1280x800"),
            ("1440x900x24@2", "1280x800"),
            ("2560x1440x24@2", "1440x900"),
        ),
        "hardware_variants": (
            (8, "1470x956x24@2", "1280x800"),
            (8, "1440x900x24@2", "1280x800"),
            (8, "2560x1440x24@2", "1440x900"),
        ),
    },
    {
        "label": 'MacBook Pro 14"/16" (Apple M1 Pro · 8/10核 / 16GB+)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M1 Pro"),
        "chromium_webgl": "Apple M1 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)",
        "concurrency_choices": (8, 10),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1728x1117x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        "hardware_variants": (
            (8, "1512x982x24@2", "1280x800"),
            (10, "1512x982x24@2", "1280x800"),
            (10, "1728x1117x24@2", "1440x900"),
            (10, "2560x1440x24@2", "1920x1080"),
        ),
    },
    {
        "label": 'MacBook Pro 14"/16" (Apple M2 Pro · 10/12核 / 16GB+)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M2 Pro"),
        "chromium_webgl": "Apple M2 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M2 Pro, Unspecified Version)",
        "concurrency_choices": (10, 12),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1728x1117x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        # Bind 10-core predominantly to 14" (1512x982) and 12-core to 16" (1728x1117) or external displays.
        "hardware_variants": (
            (10, "1512x982x24@2", "1280x800"),
            (10, "2560x1440x24@2", "1920x1080"),
            (12, "1728x1117x24@2", "1440x900"),
            (12, "2560x1440x24@2", "1920x1080"),
        ),
    },
    {
        "label": 'MacBook Air / Pro (Apple M3 · 8核 / 8-16GB)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M3"),
        "chromium_webgl": "Apple M3|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1470x956x24@2", "1280x800"),
            ("1512x982x24@2", "1280x800"),
            ("1920x1080x24@2", "1440x900"),
        ),
        "hardware_variants": (
            (8, "1470x956x24@2", "1280x800"),
            (8, "1512x982x24@2", "1280x800"),
            (8, "1920x1080x24@2", "1440x900"),
        ),
    },
    {
        "label": 'MacBook Pro 14"/16" (Apple M3 Pro · 11/12核 / 18GB+)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M3 Pro"),
        "chromium_webgl": "Apple M3 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M3 Pro, Unspecified Version)",
        "concurrency_choices": (11, 12),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1728x1117x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        "hardware_variants": (
            (11, "1512x982x24@2", "1280x800"),
            (11, "2560x1440x24@2", "1920x1080"),
            (12, "1728x1117x24@2", "1440x900"),
            (12, "2560x1440x24@2", "1920x1080"),
        ),
    },
    {
        "label": 'MacBook Pro 14" / Mac mini (Apple M4 · 10核 / 16GB+)',
        "chromium_platform": "macos:15.5.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M4"),
        "chromium_webgl": "Apple M4|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)",
        "concurrency_choices": (10,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1920x1080x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        "hardware_variants": (
            (10, "1512x982x24@2", "1280x800"),
            (10, "1920x1080x24@2", "1440x900"),
            (10, "2560x1440x24@2", "1920x1080"),
        ),
    },
    {
        "label": 'MacBook Pro 14"/16" (Apple M4 Pro · 12/14核 / 24GB+)',
        "chromium_platform": "macos:26.4.0:arm64",
        "platform_choices": compatible_macos_platforms("Apple M4 Pro"),
        "chromium_webgl": "Apple M4 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M4 Pro, Unspecified Version)",
        "concurrency_choices": (12, 14),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1728x1117x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        "hardware_variants": (
            (12, "1512x982x24@2", "1280x800"),
            (14, "1728x1117x24@2", "1440x900"),
            (14, "2560x1440x24@2", "1920x1080"),
        ),
    },
    {
        "label": 'MacBook Pro 14" (Apple M5 · 10核 / 16GB+)',
        "chromium_platform": "macos:27.2.1:arm64",
        "platform_choices": compatible_macos_platforms("Apple M5"),
        "chromium_webgl": "Apple M5|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M5, Unspecified Version)",
        "concurrency_choices": (10,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1920x1080x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        "hardware_variants": (
            (10, "1512x982x24@2", "1280x800"),
            (10, "1920x1080x24@2", "1440x900"),
            (10, "2560x1440x24@2", "1920x1080"),
        ),
    },
    {
        "label": 'MacBook Pro 14"/16" (Apple M5 Pro · 14核 / 24GB+)',
        "chromium_platform": "macos:27.2.1:arm64",
        "platform_choices": compatible_macos_platforms("Apple M5 Pro"),
        "chromium_webgl": "Apple M5 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M5 Pro, Unspecified Version)",
        "concurrency_choices": (14,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1512x982x24@2", "1280x800"),
            ("1728x1117x24@2", "1440x900"),
            ("2560x1440x24@2", "1920x1080"),
        ),
        "hardware_variants": (
            (14, "1512x982x24@2", "1280x800"),
            (14, "1728x1117x24@2", "1440x900"),
            (14, "2560x1440x24@2", "1920x1080"),
        ),
    },
)

_WINDOWS_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "label": "Windows PC (Intel UHD 630 · 6-8核 / 8GB)",
        "chromium_platform": "windows:10.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "chromium_webgl": "Intel UHD 630|Google Inc. (Intel)|ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (6, 8),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1920x1080x24@1", "1440x900"),
            ("1920x1080x24@1.25", "1280x800"),
            ("1536x864x24@1.25", "1280x800"),
        ),
    },
    {
        "label": "Windows Laptop (Intel Iris Xe · 8/12核 / 16GB)",
        "chromium_platform": "windows:15.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "chromium_webgl": "Intel Iris Xe|Google Inc. (Intel)|ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x00009A49) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (8, 12),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1536x864x24@1.25", "1280x800"),
            ("1920x1080x24@1.25", "1440x900"),
            ("2560x1440x24@1.25", "1440x900"),
        ),
    },
    {
        "label": "Windows Desktop (NVIDIA RTX 3060 · 12/16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "chromium_webgl": "NVIDIA GeForce RTX 3060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1920x1080x24@1", "1440x900"),
            ("2560x1440x24@1", "1920x1080"),
            ("2560x1440x24@1.25", "1920x1080"),
        ),
    },
    {
        "label": "Windows Desktop (AMD Radeon RX 6600 · 12/16核 / 16GB+)",
        "chromium_platform": "windows:19.0.0:x86_64",
        "platform_choices": _WINDOWS_X64_VERSION_POOL,
        "chromium_webgl": "AMD Radeon RX 6600|Google Inc. (AMD)|ANGLE (AMD, AMD Radeon RX 6600 (0x00000073) Direct3D11 vs_5_0 ps_5_0, D3D11)",
        "concurrency_choices": (12, 16),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("1920x1080x24@1", "1440x900"),
            ("2560x1440x24@1", "1920x1080"),
        ),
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
        "chromium_platform": "android:15.0.0:arm64",
        "platform_choices": (("android:15.0.0:arm64", 1),),
        "chromium_webgl": "ARM Mali-G715|ARM|Mali-G715",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("412x915x24@2.625", "412x915"),
            ("393x852x24@3", "393x852"),
        ),
    },
    {
        "label": "Android 14 · Galaxy S24",
        "chromium_platform": "android:14.0.0:arm64",
        "platform_choices": (("android:14.0.0:arm64", 1),),
        "chromium_webgl": "Qualcomm Adreno 740|Qualcomm|Adreno (TM) 740",
        "concurrency_choices": (8,),
        "memory_choices": (8,),
        "screen_window_pairs": (
            ("412x915x24@2.625", "412x915"),
            ("390x844x24@3", "390x844"),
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


# Coherent (website language, IANA timezone) pairs used when generating a
# random profile without a checked proxy.
_LOCALE_TIMEZONE_PAIRS: tuple[tuple[str, str], ...] = (
    ("en-US", "America/New_York"),
    ("en-US", "America/Los_Angeles"),
    ("en-US", "America/Chicago"),
    ("en-GB", "Europe/London"),
    ("ja-JP", "Asia/Tokyo"),
    ("de-DE", "Europe/Berlin"),
    ("fr-FR", "Europe/Paris"),
)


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


def _pick_weighted_platform(rng: random.Random, template: dict[str, Any]) -> str:
    choices = template.get("platform_choices")
    if not choices:
        return str(template["chromium_platform"])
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


def generate_chromium_preset(
    os_family: str = "auto",
    *,
    chromium_version: str = "",
    seed: int | None = None,
    proxy_country: str = "",
    proxy_timezone: str = "",
    proxy_exit_ip: str = "",
) -> dict[str, Any]:
    """Generate a complete, spec-verified Chromium fingerprint bundle."""
    target_os = resolve_os_family(os_family)
    host_os = host_platform.family
    cross_os = bool(host_os in ("macos", "windows", "linux") and target_os != host_os)
    rng = random.Random(seed if seed is not None else int.from_bytes(os.urandom(8), "big"))
    chosen = rng.choice(TEMPLATES[target_os])
    validate_template(target_os, chosen)
    chosen_platform = _pick_weighted_platform(rng, chosen)
    variants = chosen.get("hardware_variants")
    if variants:
        concurrency, screen, window_size = rng.choice(variants)
    else:
        screen, window_size = rng.choice(chosen["screen_window_pairs"])
        concurrency = rng.choice(chosen["concurrency_choices"])
    memory = rng.choice(chosen["memory_choices"])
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
        "template_label": chosen["label"],
        "chromium_platform": chosen_platform,
        "chromium_user_agent": ua,
        "chromium_webgl": chosen["chromium_webgl"],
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
