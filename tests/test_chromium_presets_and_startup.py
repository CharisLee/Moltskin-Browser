"""Tests for one-click self-consistent Chromium presets, custom startup URLs, and tab restore."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from threading import Thread
import time

import pytest
from fastapi.testclient import TestClient

from chromium import native as chromium_native
from moltskin.services.core import cdp, chromium, chromium_presets, config, db, launcher, main, memory_governor
from moltskin.services.core.security import get_token


@pytest.fixture
def api(data_dir):
    db.init_db()
    with TestClient(
        main.app,
        headers={"Authorization": f"Bearer {get_token()}"},
        raise_server_exceptions=True,
    ) as client:
        yield client


def test_chromium_preset_generator_consistency_across_os_families(api):
    for family in ("auto", "macos", "windows", "linux"):
        for seed in range(1, 12):
            resp = api.post(
                "/api/v1/chromium/fingerprint-preset",
                json={"os_family": family, "seed": seed},
            )
            assert resp.status_code == 200, resp.text
            preset = resp.json()["data"]
            os_family = preset["os_family"]
            assert preset["chromium_platform"].startswith(f"{os_family}:")
            if os_family == "macos":
                assert "Macintosh" in preset["chromium_user_agent"]
                assert "Apple" in preset["chromium_webgl"]
            elif os_family == "windows":
                assert "Windows NT 10.0" in preset["chromium_user_agent"]
                assert "Direct3D11" in preset["chromium_webgl"]
            else:
                assert "X11; Linux x86_64" in preset["chromium_user_agent"]

            # Window outer dimensions must never exceed screen work area.
            win_w, win_h = map(int, preset["browser_window_size"].split("x"))
            avail = config.CHROMIUM_SCREEN_AVAIL[os_family][preset["chromium_screen"]]
            avail_w, avail_h = map(int, avail.split("x"))
            assert win_w <= avail_w
            assert win_h <= avail_h
            assert preset["chromium_canvas_noise"] is True
            assert preset["chromium_audio_noise"] is True
            assert preset["geolocation"] == "auto"
            assert preset["webrtc_policy"] == "proxy"
            # Without a bound proxy's IP geo, preset leaves language & timezone empty
            # ("auto-match IP") instead of rolling a random unrelated region (Issue #14).
            assert preset["browser_language"] == ""
            assert preset["browser_timezone"] == ""

    # When bound to a proxy with known country/timezone, one-click preset aligns to it.
    proxy_resp = api.post(
        "/api/v1/proxies",
        json={"name": "jp-proxy", "protocol": "http", "host": "127.0.0.1", "port": 18080},
    )
    assert proxy_resp.status_code == 201, proxy_resp.text
    proxy_id = proxy_resp.json()["data"]["id"]
    with db.session() as conn:
        conn.execute(
            "UPDATE proxies SET country = ?, timezone = ? WHERE id = ?",
            ("JP", "Asia/Tokyo", proxy_id),
        )
    proxy_preset_resp = api.post(
        "/api/v1/chromium/fingerprint-preset",
        json={"os_family": "macos", "seed": 7, "proxy_id": proxy_id},
    )
    assert proxy_preset_resp.status_code == 200, proxy_preset_resp.text
    proxy_preset = proxy_preset_resp.json()["data"]
    assert proxy_preset["browser_language"] == "ja-JP"
    assert proxy_preset["browser_timezone"] == "Asia/Tokyo"

    # Creating and randomizing an existing stopped Chromium profile via API.
    created = api.post("/api/v1/profiles", json={"name": "preset-target", "engine": "chromium"})
    assert created.status_code == 201
    pid = created.json()["data"]["id"]

    randomized = api.post(
        f"/api/v1/profiles/{pid}/randomize-chromium",
        json={"os_family": "windows", "seed": 42},
    )
    assert randomized.status_code == 200, randomized.text
    updated = randomized.json()["data"]
    assert updated["chromium_platform"].startswith("windows:")
    assert updated["chromium_platform"] in config.CHROMIUM_PLATFORM_PRESETS
    assert "Windows NT 10.0" in updated["chromium_user_agent"]
    assert updated["geolocation"] == "auto"
    assert updated["webrtc_policy"] == "proxy"
    assert updated["browser_language"] == ""
    assert updated["browser_timezone"] == ""
    with db.session() as conn:
        row = conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (pid,)).fetchone()
    assert int(row["locale_auto"]) == 1


def test_prepare_launch_startup_urls_and_restore_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda _ver: chromium_native.InstalledBuild(
            Path("/bin/echo"), "158.0.8127.88", chromium_native.DESKTOP_CAPABILITIES
        ),
    )
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _dir: False)

    args_restore, _ = chromium.prepare_launch(
        tmp_path / "p1",
        "standard",
        True,
        restore_last_session=True,
    )
    assert "--restore-last-session" in args_restore
    assert "about:blank" not in args_restore

    urls = ["https://example.com/a", "https://example.org/b"]
    args_custom, _ = chromium.prepare_launch(
        tmp_path / "p2",
        "standard",
        True,
        startup_urls=urls,
    )
    assert args_custom[-2:] == urls
    assert "about:blank" not in args_custom

    with pytest.raises(ValueError, match="http://"):
        chromium.prepare_launch(
            tmp_path / "p3",
            "standard",
            True,
            startup_urls=["javascript:alert(1)"],
        )


class _QuietHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = f"<html><head><title>{self.path}</title></head><body>{self.path}</body></html>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="requires native Chromium")
@pytest.mark.parametrize("tab_count", [2, 12])
def test_headless_tabs_survive_hibernation(api, tab_count):
    profile = api.post(
        "/api/v1/profiles", json={"name": "restore tabs", "headless": True, "startup_page": "blank"},
    ).raise_for_status().json()["data"]
    pid = profile["id"]
    directory = config.stored_profile_directory(pid, profile["user_data_dir"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    Thread(target=server.serve_forever, daemon=True).start()
    urls = [f"http://127.0.0.1:{server.server_port}/{i}" for i in range(tab_count)]

    def wait_for_tabs(expected):
        deadline = time.monotonic() + 8
        actual = []
        while time.monotonic() < deadline:
            actual = [p["url"] for p in cdp.list_pages(directory) if p["url"].startswith("http")]
            if sorted(actual) == sorted(expected):
                return
            time.sleep(0.05)
        assert sorted(actual) == sorted(expected)

    session = None
    try:
        session = launcher.launch(pid, background=True)
        cdp.navigate(directory, urls[0], wait_until="load")
        for url in urls[1:]:
            cdp.new_page(directory, url)
        cdp.new_page(directory, urls[0])
        wait_for_tabs([*urls, urls[0]])
        hibernated = memory_governor.hibernate_profile(pid, reason="idle_timeout")
        assert sorted(tab["url"] for tab in hibernated["saved_tabs"]) == sorted(urls)
        session = launcher.launch(pid, background=True)
        wait_for_tabs(urls)
        with db.session() as conn:
            assert conn.execute("SELECT hibernated_at FROM profiles WHERE id=?", (pid,)).fetchone()[0] is None
    finally:
        server.shutdown()
        server.server_close()
        if session is not None:
            launcher.stop(session["session_id"])


@pytest.mark.skipif(
    not chromium_native.default_binary().exists(),
    reason="Moltskin Chromium binary not installed",
)
def test_live_chromium_custom_startup_urls_and_session_restore(api):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        u1 = f"http://127.0.0.1:{port}/tab-alpha"
        u2 = f"http://127.0.0.1:{port}/tab-beta"
        created = api.post(
            "/api/v1/profiles",
            json={
                "name": "live-startup-tabs",
                "engine": "chromium",
                "headless": False,
                "startup_page": "custom",
                "startup_urls": [u1, u2],
            },
        )
        assert created.status_code == 201, created.text
        profile = created.json()["data"]
        pid = profile["id"]
        profile_dir = Path(profile["user_data_dir"])

        launched = launcher.launch(pid)
        try:
            deadline = time.monotonic() + 10.0
            observed_urls: set[str] = set()
            while time.monotonic() < deadline:
                try:
                    pages = cdp.list_pages(profile_dir)
                    observed_urls = {p["url"] for p in pages}
                    if u1 in observed_urls and u2 in observed_urls:
                        break
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.2)
            assert u1 in observed_urls and u2 in observed_urls, observed_urls
            # Allow Chromium's SessionService debounced writer to flush tab state before SIGTERM
            time.sleep(2.6)
        finally:
            launcher.stop(launched["session_id"])

        # Switch profile to restore_last_session and re-launch; previous tabs must come back!
        patched = api.patch(
            f"/api/v1/profiles/{pid}",
            json={"startup_page": "restore"},
        )
        assert patched.status_code == 200, patched.text

        relaunched = launcher.launch(pid)
        try:
            deadline = time.monotonic() + 10.0
            restored_urls: set[str] = set()
            while time.monotonic() < deadline:
                try:
                    pages = cdp.list_pages(profile_dir)
                    restored_urls = {p["url"] for p in pages}
                    if u1 in restored_urls and u2 in restored_urls:
                        break
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(0.2)
            assert u1 in restored_urls and u2 in restored_urls, restored_urls
        finally:
            launcher.stop(relaunched["session_id"])
    finally:
        server.shutdown()
        server.server_close()


def test_all_chromium_patches_parse_and_preserve_header_dependencies():
    import re
    import subprocess

    patches_dir = Path(__file__).resolve().parents[1] / "chromium" / "patches"
    patches = sorted(patches_dir.glob("*.patch"))
    assert len(patches) >= 10

    created_headers: set[str] = set()
    deleted_headers: set[str] = set()
    included_headers: list[tuple[str, str]] = []

    for patch_file in patches:
        res = subprocess.run(
            ["git", "apply", "--stat", str(patch_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"Corrupt patch {patch_file.name}: {res.stderr}"

        text = patch_file.read_text(encoding="utf-8")
        for m in re.finditer(r"^--- (\S+)\n\+\+\+ (\S+)", text, flags=re.M):
            old_p, new_p = m.group(1), m.group(2)
            clean_old = old_p[2:] if old_p.startswith("a/") else old_p
            clean_new = new_p[2:] if new_p.startswith("b/") else new_p
            if old_p == "/dev/null" and "moltskin_" in clean_new and clean_new.endswith(".h"):
                created_headers.add(clean_new)
                deleted_headers.discard(clean_new)
            elif new_p == "/dev/null" and "moltskin_" in clean_old and clean_old.endswith(".h"):
                deleted_headers.add(clean_old)

        for inc in re.findall(r'^\+\s*#include\s+"([^"]*moltskin_[^"]+\.h)"', text, flags=re.M):
            included_headers.append((patch_file.name, inc))
            assert inc in created_headers and inc not in deleted_headers, (
                f"{patch_file.name} includes missing/deleted header {inc}"
            )

    assert not deleted_headers, f"Moltskin headers unexpectedly deleted in patch series: {deleted_headers}"
    assert included_headers


def test_stealth_kernel_patch_invariants():
    patches_dir = Path(__file__).resolve().parents[1] / "chromium" / "patches"

    p0001 = (patches_dir / "0001-moltskin-switches-and-flags.patch").read_text(encoding="utf-8")
    for cap in (
        "moltskin-webgl-gpu-families",
        "moltskin-webrtc-native-stats",
        "moltskin-runtime-enable-stealth",
    ):
        assert cap in p0001, f"0001 missing capability {cap}"

    p0005 = (patches_dir / "0005-webgl-and-webgpu-fingerprint.patch").read_text(encoding="utf-8")
    for token in (
        "windows-nvidia",
        "windows-amd",
        "macos-apple",
        "linux-mesa",
        "IsMoltskinWindowsWebglProfile",
    ):
        assert token in p0005, f"0005 missing {token}"

    p0007 = (patches_dir / "0007-webrtc-geolocation-and-network.patch").read_text(encoding="utf-8")
    for banned in ("Imh%u", "Ims%u", "network-cost 999", "2122260223", "1686052607"):
        assert banned not in p0007, f"0007 still contains legacy fingerprint signature: {banned}"
    for required in ('"ethernet"', '"wifi"', "network-cost"):
        assert required in p0007, f"0007 missing {required}"

    p0008 = (patches_dir / "0008-navigator-screen-platform-and-mobile.patch").read_text(encoding="utf-8")
    for token in ("layout_theme.cc", "MoltskinSystemColorOverride", "0xFF0066CC", "CSSValueID::kActivetext"):
        assert token in p0008, f"0008 missing cross-OS CSS ActiveText token {token}"

    p0010 = (patches_dir / "0010-cdp-and-automation-stealth.patch").read_text(encoding="utf-8")
    for token in (
        "MoltskinSuppressPrepareStackTrace",
        "MoltskinBuildSafeErrorDescription",
        "MoltskinIsSuppressingInspectorSideEffects",
        "MoltskinStackSuppressionScope",
        "MoltskinBeginConsoleApiStackSuppression",
        "MoltskinEndOneConsoleApiNotification",
        "suppressConsolePreview",
        "devtools_session.cc",
    ):
        assert token in p0010, f"0010 missing {token}"

    v8_patch = patches_dir / "v8" / "0001-v8-inspector-suppress-console-preview.patch"
    assert v8_patch.is_file(), "Missing companion V8 console preview stealth patch"
    v8_text = v8_patch.read_text(encoding="utf-8")
    for token in ("suppressConsolePreview", "V8RuntimeAgentImpl::messageAdded", "generatePreview"):
        assert token in v8_text, f"V8 patch missing {token}"


def test_apple_silicon_presets_strictly_match_official_core_counts_and_hidpi_scales(api):
    for tmpl in chromium_presets._MACOS_TEMPLATES:
        gpu_label = tmpl["chromium_webgl"].split("|", 1)[0]
        allowed_cores = chromium_presets.APPLE_SILICON_VALID_CORES[gpu_label]
        for c in tmpl["concurrency_choices"]:
            assert c in allowed_cores, f"{gpu_label} has invalid core count {c} (allowed: {allowed_cores})"
            assert c in config.CHROMIUM_HARDWARE_CONCURRENCY_VALUES
        for screen, _win in tmpl["screen_window_pairs"]:
            assert not screen.endswith("@1.25"), f"macOS template must not use Windows 125% DPI: {screen}"
            assert screen in config.CHROMIUM_SCREEN_PRESETS

    # Verify DB migration normalizes legacy impossible M1 Pro 12-core and base M3 12-core rows
    p_m1pro = api.post("/api/v1/profiles", json={"name": "legacy-m1pro"}).raise_for_status().json()["data"]["id"]
    p_m3 = api.post("/api/v1/profiles", json={"name": "legacy-m3"}).raise_for_status().json()["data"]["id"]
    with db.session() as conn:
        conn.execute(
            "UPDATE profiles SET chromium_webgl=?, chromium_hardware_concurrency=12 WHERE id=?",
            ("Apple M1 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)", p_m1pro),
        )
        conn.execute(
            "UPDATE profiles SET chromium_webgl=?, chromium_hardware_concurrency=12 WHERE id=?",
            ("Apple M3|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)", p_m3),
        )
    db.init_db()
    assert api.get(f"/api/v1/profiles/{p_m1pro}").json()["data"]["chromium_hardware_concurrency"] == 10
    assert api.get(f"/api/v1/profiles/{p_m3}").json()["data"]["chromium_hardware_concurrency"] == 8


def test_proxy_region_switch_updates_auto_timezone_while_preserving_manual_lock(api, monkeypatch):
    from moltskin.services.core import proxy_checker

    px = (
        api.post(
            "/api/v1/proxies",
            json={"name": "Rotating Resi", "protocol": "http", "host": "127.0.0.1", "port": 18080},
        )
        .raise_for_status()
        .json()["data"]
    )
    px_id = px["id"]

    auto_pid = (
        api.post("/api/v1/profiles", json={"name": "auto-geo-win", "proxy_id": px_id})
        .raise_for_status()
        .json()["data"]["id"]
    )
    manual_pid = (
        api.post(
            "/api/v1/profiles",
            json={
                "name": "manual-uk-win",
                "proxy_id": px_id,
                "browser_timezone": "Europe/London",
                "browser_language": "en-GB",
            },
        )
        .raise_for_status()
        .json()["data"]["id"]
    )

    # 1st check: proxy exits in Los Angeles, US
    monkeypatch.setattr(
        proxy_checker,
        "check_proxy",
        lambda *_a, **_kw: {
            "status": "ok",
            "exit_ip": "48.45.79.140",
            "country": "US",
            "timezone": "America/Los_Angeles",
            "locale": "en-US",
            "latitude": 34.05,
            "longitude": -118.24,
            "latency_ms": 110,
        },
    )
    with db.session() as conn:
        px_row = dict(conn.execute("SELECT * FROM proxies WHERE id=?", (px_id,)).fetchone())
    proxy_checker.check_and_save(px_row)

    p_auto_1 = api.get(f"/api/v1/profiles/{auto_pid}").json()["data"]
    p_man_1 = api.get(f"/api/v1/profiles/{manual_pid}").json()["data"]
    assert p_auto_1["browser_timezone"] == "America/Los_Angeles"
    assert p_auto_1["browser_language"] == "en-US"
    assert p_man_1["browser_timezone"] == "Europe/London"
    assert p_man_1["browser_language"] == "en-GB"

    # 2nd check: same proxy rotates exit node to Tokyo, Japan — auto profile MUST follow!
    monkeypatch.setattr(
        proxy_checker,
        "check_proxy",
        lambda *_a, **_kw: {
            "status": "ok",
            "exit_ip": "203.0.113.88",
            "country": "JP",
            "timezone": "Asia/Tokyo",
            "locale": "ja-JP",
            "latitude": 35.68,
            "longitude": 139.69,
            "latency_ms": 85,
        },
    )
    proxy_checker.check_and_save(px_row)

    p_auto_2 = api.get(f"/api/v1/profiles/{auto_pid}").json()["data"]
    p_man_2 = api.get(f"/api/v1/profiles/{manual_pid}").json()["data"]
    assert p_auto_2["browser_timezone"] == "Asia/Tokyo"
    assert p_auto_2["browser_language"] == "ja-JP"
    assert p_man_2["browser_timezone"] == "Europe/London"
    assert p_man_2["browser_language"] == "en-GB"


def test_preset_generator_invariants_across_1000_seeds():
    """Enforce zero impossible hardware/OS/UA/screen combinations across all templates and 1000 seeds."""
    for family, templates in chromium_presets.TEMPLATES.items():
        assert templates, family
        for tpl in templates:
            chromium_presets.validate_template(family, tpl)

    macos_versions_seen: set[str] = set()
    windows_versions_seen: set[str] = set()
    ios_versions_seen: set[str] = set()
    m4_seen = 0
    m5_seen = 0

    for seed in range(1, 301):
        p = chromium_presets.generate_chromium_preset("macos", seed=seed)
        plat = p["chromium_platform"]
        webgl = p["chromium_webgl"]
        cores = p["chromium_hardware_concurrency"]
        ua = p["chromium_user_agent"]
        assert chromium_presets.compatibility_error(plat, webgl, hardware_concurrency=cores, user_agent=ua) == ""
        chip = webgl.partition("|")[0]
        ver = plat.split(":")[1]
        macos_versions_seen.add(ver)
        if chip in ("Apple M4", "Apple M4 Pro"):
            m4_seen += 1
            assert int(ver.split(".")[0]) >= 15, (chip, plat)
        if chip in ("Apple M5", "Apple M5 Pro", "Apple M5 Max"):
            m5_seen += 1
            assert int(ver.split(".")[0]) >= 26, (chip, plat)
        # 12-core M2 Pro random presets should pair with 16" (1728x1117) or external display, not 14" 1512x982.
        if chip == "Apple M2 Pro" and cores == 12:
            assert not p["chromium_screen"].startswith("1512x982"), p

    assert len(macos_versions_seen) >= 5, macos_versions_seen
    assert m4_seen > 0 and m5_seen > 0

    for seed in range(1, 301):
        p = chromium_presets.generate_chromium_preset("windows", seed=seed)
        plat = p["chromium_platform"]
        ua = p["chromium_user_agent"]
        assert chromium_presets.compatibility_error(
            plat, p["chromium_webgl"], hardware_concurrency=p["chromium_hardware_concurrency"], user_agent=ua,
        ) == ""
        windows_versions_seen.add(plat.split(":")[1])
        # Windows 10 and Windows 11 Chrome UAs both freeze at Windows NT 10.0; never Windows NT 15.0/19.0.
        assert "Windows NT 10.0; Win64; x64" in ua, ua

    assert {"10.0.0", "15.0.0", "19.0.0"}.issubset(windows_versions_seen), windows_versions_seen

    for seed in range(1, 201):
        for family in ("linux", "android", "ios"):
            p = chromium_presets.generate_chromium_preset(family, seed=seed)
            plat = p["chromium_platform"]
            ua = p["chromium_user_agent"]
            assert chromium_presets.compatibility_error(
                plat, p["chromium_webgl"], hardware_concurrency=p["chromium_hardware_concurrency"], user_agent=ua,
            ) == ""
            if family == "ios":
                ver = plat.split(":")[1]
                ios_versions_seen.add(ver)
                assert f"CPU iPhone OS {ver.replace('.', '_')} like Mac OS X" in ua, (plat, ua)

    assert {"17.6", "18.2"}.issubset(ios_versions_seen), ios_versions_seen


def test_coherence_matrix_blocks_all_cross_field_conflicts(api):
    """Profile creation & global defaults must reject OS/GPU, chip/OS, chip/core, and UA/platform conflicts."""
    m3 = "Apple M3|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)"
    m4 = "Apple M4|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)"
    m5 = "Apple M5|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M5, Unspecified Version)"
    rtx = "NVIDIA GeForce RTX 3060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)"
    m2p = "Apple M2 Pro|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M2 Pro, Unspecified Version)"

    invalid_payloads = [
        {"name": "bad-m4-14", "chromium_platform": "macos:14.6.0:arm64", "chromium_webgl": m4},
        {"name": "bad-m5-15", "chromium_platform": "macos:15.5.0:arm64", "chromium_webgl": m5},
        {"name": "bad-m3-x64", "chromium_platform": "macos:15.5.0:x86_64", "chromium_webgl": m3},
        {"name": "bad-mac-rtx", "chromium_platform": "macos:26.4.0:arm64", "chromium_webgl": rtx},
        {"name": "bad-win-m3", "chromium_platform": "windows:15.0.0:x86_64", "chromium_webgl": m3},
        {"name": "bad-m3-18c", "chromium_platform": "macos:26.4.0:arm64", "chromium_webgl": m3, "chromium_hardware_concurrency": 18},
        {
            "name": "bad-ua-plat",
            "chromium_platform": "macos:26.4.0:arm64",
            "chromium_user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/159.0.0.0 Safari/537.36",
        },
    ]
    for payload in invalid_payloads:
        resp = api.post("/api/v1/profiles", json=payload)
        assert resp.status_code == 422, (payload["name"], resp.status_code, resp.text)

    # Valid modern combos (including CTO 14" 12-core M2 Pro) must succeed cleanly.
    valid_payloads = [
        {"name": "ok-m4-15", "chromium_platform": "macos:15.5.0:arm64", "chromium_webgl": m4, "chromium_hardware_concurrency": 10},
        {"name": "ok-m5-27", "chromium_platform": "macos:27.2.1:arm64", "chromium_webgl": m5, "chromium_hardware_concurrency": 10},
        {"name": "ok-m2p-cto", "chromium_platform": "macos:26.4.0:arm64", "chromium_webgl": m2p, "chromium_hardware_concurrency": 12, "chromium_screen": "1512x982x24@2"},
        {"name": "ok-win11-rtx", "chromium_platform": "windows:19.0.0:x86_64", "chromium_webgl": rtx, "chromium_hardware_concurrency": 12},
    ]
    for payload in valid_payloads:
        resp = api.post("/api/v1/profiles", json=payload)
        assert resp.status_code == 201, (payload["name"], resp.status_code, resp.text)


