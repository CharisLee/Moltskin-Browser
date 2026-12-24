"""Regression tests for proactive red-team audit Batch 1 (Python layer)."""

from __future__ import annotations

import asyncio
import inspect
import json
import socket
import struct
import subprocess
import time
from pathlib import Path

import pytest

from chromium.native import (
    BRAND_CAPABILITY,
    DESKTOP_CAPABILITIES,
    HARDWARE_PROFILE_CAPABILITY,
    PLATFORM_CAPABILITY,
    SCREEN_AVAIL_CAPABILITY,
    SCREEN_METRICS_CAPABILITY,
    WEBGL_GPU_FAMILIES_CAPABILITY,
    WEBGL_INFO_CAPABILITY,
    WEBGL_PARAMS_CAPABILITY,
    WEBGPU_CAPABILITY,
)
from moltskin._platforms import windows as win_platform
from moltskin.services.core import (
    cdp,
    cdp_async,
    chromium,
    chromium_presets,
    config,
    geoip,
    proxy_checker,
)
from moltskin.services.core.cdp_common import CDPError
from moltskin.services.core.cdp_ops import input_ops


_FULL_CAPS = DESKTOP_CAPABILITIES | frozenset({
    WEBGL_GPU_FAMILIES_CAPABILITY,
    BRAND_CAPABILITY,
    HARDWARE_PROFILE_CAPABILITY,
    PLATFORM_CAPABILITY,
    SCREEN_METRICS_CAPABILITY,
    SCREEN_AVAIL_CAPABILITY,
    WEBGL_INFO_CAPABILITY,
    WEBGL_PARAMS_CAPABILITY,
    WEBGPU_CAPABILITY,
})


def _stub_build(tmp_path: Path, monkeypatch, version: str = "159.0.8154.59"):
    monkeypatch.setattr(chromium, "resolve_build", lambda _v: (tmp_path / "Chromium", version, _FULL_CAPS))
    monkeypatch.setattr(chromium, "check_access_policies", lambda *a: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _p: False)


def test_windows_user_data_dir_regex_handles_spaces_and_list2cmdline():
    """A1: Windows list2cmdline wraps whole --user-data-dir=<path with spaces> in quotes."""
    profile_path = r"C:\Users\John Smith\AppData\Local\Moltskin\profiles\pf_space01"
    cmdline = subprocess.list2cmdline([
        r"C:\Program Files\Moltskin\chrome.exe",
        f"--user-data-dir={profile_path}",
        "--no-first-run",
        "--no-default-browser-check",
    ])
    assert f'"--user-data-dir={profile_path}"' in cmdline
    assert win_platform.user_data_dir_argument(cmdline) == profile_path
    assert win_platform.command_belongs_to_profile(cmdline, Path(profile_path))

    # Also keep value-quoted and unquoted forms working
    assert win_platform.user_data_dir_argument(f'chrome.exe --user-data-dir="{profile_path}" --x') == profile_path
    assert win_platform.user_data_dir_argument(r"chrome.exe --user-data-dir=C:\Moltskin\pf_1 --x") == r"C:\Moltskin\pf_1"


@pytest.mark.parametrize(
    ("host", "platform", "exp_vendor", "exp_profile", "exp_gpu_vendor"),
    [
        ("macos", "windows:15.0.0:x86_64", "Google Inc. (Intel)", "windows-intel", "intel"),
        ("windows", "macos:15.4.1:arm64", "Google Inc. (Apple)", "macos-apple", "apple"),
        ("windows", "macos:15.5.0:x86_64", "Google Inc. (Intel)", "macos-apple", "intel"),
        ("windows", "linux:6.8.0:x86_64", "Google Inc. (Intel)", "linux-mesa", "intel"),
        ("macos", "android:15.0.0:arm64:Pixel 9", "ARM", "android-mali", "arm"),
        ("windows", "ios:18.2:arm64", "Apple Inc.", "ios-apple", "apple"),
    ],
)
def test_cross_os_empty_webgl_emits_default_gpu_for_all_platforms(
    tmp_path, monkeypatch, host, platform, exp_vendor, exp_profile, exp_gpu_vendor
):
    """B3: Cross-OS profiles with chromium_webgl='' must never leak host GPU."""
    _stub_build(tmp_path, monkeypatch)
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: host)
    args, _ = chromium.prepare_launch(
        tmp_path / f"p_{host}_{platform.replace(':', '_')}",
        "standard",
        True,
        chromium_platform=platform,
        chromium_webgl="",
    )
    assert f"--moltskin-webgl-vendor={exp_vendor}" in args
    assert any(a.startswith("--moltskin-webgl-renderer=") for a in args)
    assert f"--moltskin-webgl-profile={exp_profile}" in args
    assert f"--moltskin-webgpu-vendor={exp_gpu_vendor}" in args


def test_auto_kernel_ua_rebase_and_ios_crios_brand(tmp_path, monkeypatch):
    """B4: Auto-tracking profiles rebase stale 158 UA major to 159; CriOS emits chrome brand."""
    old_win_ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    )
    rebased = chromium.sync_auto_kernel_user_agent(old_win_ua, "159.0.8154.59")
    assert "Chrome/159.0.0.0" in rebased

    old_ios_ua = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) CriOS/158.0.0.0 Mobile/15E148 Safari/604.1"
    )
    rebased_ios = chromium.sync_auto_kernel_user_agent(old_ios_ua, "159.0.8154.59")
    assert "CriOS/159.0.0.0" in rebased_ios

    # Custom manually pinned Chrome/126 UA stays untouched
    custom_ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
    assert chromium.sync_auto_kernel_user_agent(custom_ua, "159.0.8154.59") == custom_ua

    _stub_build(tmp_path, monkeypatch)
    args, _ = chromium.prepare_launch(
        tmp_path / "ios_brand",
        "standard",
        True,
        chromium_platform="ios:18.2:arm64",
        chromium_user_agent=rebased_ios,
    )
    assert "--moltskin-brand=chrome" in args
    assert "--moltskin-brand-version=159.0.0.0" in args
    assert "--moltskin-brand-full-version=159.0.8154.59" in args


def test_window_size_clamping_hardware_defaults_and_macos_touch_disable(tmp_path, monkeypatch):
    """#5, #6, #13: Clamp window > screen avail, default cross-OS/Apple cores, disable touch on cross-OS macOS."""
    _stub_build(tmp_path, monkeypatch)
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")

    # Desktop window larger than screen avail gets clamped (1366x768 -> avail 1366x728 on Windows)
    args_win, _ = chromium.prepare_launch(
        tmp_path / "clamp",
        "standard",
        True,
        chromium_platform="windows:15.0.0:x86_64",
        chromium_screen="1366x768x24@1",
        browser_window_size="1920x1080",
    )
    assert "--window-size=1366,728" in args_win

    # Cross-OS macOS on Windows host disables touch, sets fine/hover pointer, and sets Apple M1 default 8 cores
    m1 = "Apple M1|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)"
    args_mac, _ = chromium.prepare_launch(
        tmp_path / "mac_on_win",
        "standard",
        True,
        chromium_platform="macos:15.4.1:arm64",
        chromium_webgl=m1,
    )
    assert "--touch-events=disabled" in args_mac
    assert any("primaryPointerType=4" in a and "availablePointerTypes=4" in a for a in args_mac)
    assert "--moltskin-hardware-concurrency=8" in args_mac
    assert "--moltskin-device-memory=8" in args_mac

    # Cross-OS iOS gets default 6c/4GB (never leaks 16-core host)
    args_ios, _ = chromium.prepare_launch(
        tmp_path / "ios_defaults",
        "standard",
        True,
        chromium_platform="ios:18.2:arm64",
    )
    assert "--moltskin-hardware-concurrency=6" in args_ios
    assert "--moltskin-device-memory=4" in args_ios


def test_compatibility_error_and_galaxy_s24_model_and_webgl_profile_override(tmp_path, monkeypatch):
    """#7, #8: Strict compatibility validation + Galaxy S24 SM-S921B model + backend-driven webgl profile."""
    rtx = "NVIDIA GeForce RTX 3060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)"
    m1 = "Apple M1|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)"

    # x86 D3D11 GPU rejected on windows:arm64
    assert chromium_presets.compatibility_error("windows:15.0.0:arm64", rtx) != ""
    # UA/GPU conflict caught even when platform==""
    win_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/159.0.0.0 Safari/537.36"
    assert chromium_presets.compatibility_error("", m1, user_agent=win_ua) != ""
    # Window exceeding screen avail rejected
    assert chromium_presets.compatibility_error(
        "windows:15.0.0:x86_64", rtx, chromium_screen="1366x768x24@1", browser_window_size="1920x1080"
    ) != ""
    # Mobile screen on desktop rejected & vice versa
    assert chromium_presets.compatibility_error(
        "windows:15.0.0:x86_64", rtx, chromium_screen="390x844x24@3"
    ) != ""
    assert chromium_presets.compatibility_error(
        "android:15.0.0:arm64:Pixel 9", "", chromium_screen="1920x1080x24@1"
    ) != ""
    # Core bounds
    assert chromium_presets.compatibility_error("ios:18.2:arm64", "", hardware_concurrency=16) != ""
    assert chromium_presets.compatibility_error("windows:15.0.0:x86_64", rtx, hardware_concurrency=11) != ""

    # Explicit D3D11 GPU on macOS host with platform="" still selects windows-nvidia, NOT macos-apple
    assert chromium._webgl_profile_family("macos", rtx) == "windows-nvidia"

    # Galaxy S24 Android preset carries SM-S921B model (not Pixel 9) and Android screens
    models_seen = set()
    for seed in range(1, 40):
        bundle = chromium_presets.generate_chromium_preset("android", seed=seed)
        models_seen.add(bundle["chromium_platform"])
        assert bundle["chromium_screen"] in ("360x780x24@3", "412x915x24@2.625")
        if "Adreno 740" in bundle["chromium_webgl"]:
            assert bundle["chromium_platform"] == "android:14.0.0:arm64:SM-S921B"
        else:
            assert bundle["chromium_platform"] == "android:15.0.0:arm64:Pixel 9"
    assert "android:14.0.0:arm64:SM-S921B" in models_seen


def test_direct_probe_race_prefers_geo_complete_over_fast_ip_only(monkeypatch):
    """#9: Fast IP-only endpoint must not beat geo-capable endpoint and poison cache."""

    class _FakeResp:
        def __init__(self, text: str, content_type: str):
            self.text = text
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

        def json(self):
            return json.loads(self.text)

    class _FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, url: str):
            if "amazonaws" in url:
                return _FakeResp("198.51.100.10\n", "text/plain")
            time.sleep(0.06)
            return _FakeResp(
                json.dumps({"ip": "198.51.100.10", "country": "JP", "timezone": "Asia/Tokyo", "loc": "35.68,139.76"}),
                "application/json",
            )

    monkeypatch.setattr(proxy_checker.httpx, "Client", _FakeClient)
    parsed, _lat, err = proxy_checker._race_direct_probe_urls(
        ["https://checkip.amazonaws.com", "https://ipinfo.io/json"],
        candidate_proxy=None,
        timeout=2.0,
    )
    assert err is None
    assert parsed is not None
    assert parsed["country"] == "JP"
    assert parsed["timezone"] == "Asia/Tokyo"


def test_geoip_expanded_country_coverage():
    """#10: Previously unmapped European/LatAm/African/Asian countries resolve cleanly."""
    for code, expected_tz in (("CZ", "Europe/Prague"), ("RO", "Europe/Bucharest"), ("GR", "Europe/Athens"), ("NG", "Africa/Lagos")):
        assert geoip.locale_for_country(code) in config.CHROMIUM_BROWSER_LANGUAGES
        assert geoip.timezone_for_country(code) == expected_tz


def _ws_text_frame(payload: bytes) -> bytes:
    header = bytearray([0x81])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


def test_sync_and_async_ws_preserve_partial_frame_across_short_timeout():
    """#11: Mid-frame timeout in recv_event must never desync or corrupt the WebSocket stream."""
    msg = json.dumps({"method": "Page.loadEventFired", "params": {"timestamp": 123}}).encode("utf-8")
    frame = _ws_text_frame(msg)
    part1, part2 = frame[:3], frame[3:]

    # 1. Sync _LoopbackWebSocket
    s_srv, s_cli = socket.socketpair()
    try:
        ws = object.__new__(cdp._LoopbackWebSocket)
        ws._sock = s_cli
        ws._sock.settimeout(2.0)
        ws.read_deadline = None
        ws._buf = bytearray()
        ws._fragments = bytearray()

        s_srv.sendall(part1)
        with pytest.raises(CDPError) as exc:
            ws.recv_json(timeout=0.06)
        assert exc.value.code == "CDP_TIMEOUT"
        # Header bytes remain intact in _buf; once remainder arrives, frame parses cleanly!
        s_srv.sendall(part2)
        parsed = ws.recv_json(timeout=1.0)
        assert parsed == {"method": "Page.loadEventFired", "params": {"timestamp": 123}}
    finally:
        s_srv.close()
        s_cli.close()

    # 2. Async _AsyncLoopbackWebSocket
    async def _run_async():
        reader = asyncio.StreamReader()
        ws_a = cdp_async._AsyncLoopbackWebSocket(reader, None, timeout=2.0)  # type: ignore[arg-type]
        reader.feed_data(part1)
        with pytest.raises(CDPError) as exc_a:
            await ws_a.recv_json(timeout=0.06)
        assert exc_a.value.code == "CDP_TIMEOUT"
        reader.feed_data(part2)
        parsed_a = await ws_a.recv_json(timeout=1.0)
        assert parsed_a == {"method": "Page.loadEventFired", "params": {"timestamp": 123}}

    asyncio.run(_run_async())


def test_cdp_async_expected_origin_and_drag_op_stale_error():
    """#12: cdp_async.fill/press_key accept expected_origin; drag_op raises STALE_ELEMENT_REF not KeyError."""
    assert "expected_origin" in inspect.signature(cdp_async.fill).parameters
    assert "expected_origin" in inspect.signature(cdp_async.press_key).parameters

    gen = input_ops.drag_op(source_selector="snap-ref:e1", target_selector="snap-ref:e2")
    req1 = next(gen)
    assert req1.method == "attach_page"
    req2 = gen.send(("sid1", {"target_id": "t1", "url": "https://example.com"}))
    assert req2.method == "eval_isolated"
    with pytest.raises(CDPError) as exc:
        gen.send({"stale": True})
    assert exc.value.code == "STALE_ELEMENT_REF"
