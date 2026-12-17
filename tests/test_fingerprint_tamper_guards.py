"""Regression tests for Win11 preset filtering, UA-CH truncation, and noise tamper probes."""

from __future__ import annotations

import http.server
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright

from chromium.native import BRAND_CAPABILITY, default_binary, probe_capabilities
from moltskin.services.core import chromium, chromium_presets as cp


def test_win11_host_never_draws_win10_presets_while_win10_and_macos_unchanged(monkeypatch):
    full_win = cp.enumerate_hardware_candidates("windows")
    assert any(c["chromium_platform"].startswith("windows:10.") for c, _ in full_win)

    # Windows 11 host (build >= 22000): exclude windows:10.* on auto and windows targets.
    monkeypatch.setattr(cp.host_platform, "family", "windows")
    monkeypatch.setattr(cp.sys, "getwindowsversion", lambda: SimpleNamespace(build=22631), raising=False)
    for target in ("auto", "windows"):
        for i in range(60):
            preset = cp.generate_chromium_preset(target, seed=4700 + i)
            assert preset["chromium_platform"].startswith("windows:")
            assert not preset["chromium_platform"].startswith("windows:10."), preset["chromium_platform"]
    # Full catalog enumeration remains intact for catalog-size contracts.
    assert len(cp.enumerate_hardware_candidates("windows")) == len(full_win)

    # Windows 10 host (build < 22000): windows:10.0.0 remains eligible.
    monkeypatch.setattr(cp.sys, "getwindowsversion", lambda: SimpleNamespace(build=19045), raising=False)
    win10_seen = {cp.generate_chromium_preset("windows", seed=4800 + i)["chromium_platform"] for i in range(60)}
    assert "windows:10.0.0:x86_64" in win10_seen

    # macOS host requesting Windows presets (cross-OS): still includes full Windows pool.
    monkeypatch.setattr(cp.host_platform, "family", "macos")
    mac_win_seen = {cp.generate_chromium_preset("windows", seed=4800 + i)["chromium_platform"] for i in range(60)}
    assert "windows:10.0.0:x86_64" in mac_win_seen


def test_prepare_launch_omits_redundant_default_ua_without_platform(tmp_path, monkeypatch):
    caps = frozenset({BRAND_CAPABILITY})
    monkeypatch.setattr(chromium, "resolve_build", lambda _v: (tmp_path / "Chromium", "159.0.8154.59", caps))
    monkeypatch.setattr(chromium, "check_access_policies", lambda *a: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _p: False)

    win_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    mac_ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    custom_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CustomAgent/1.0"

    # Matching host reduced UA without chromium_platform is redundant when moltskin-brand is active.
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")
    args, _ = chromium.prepare_launch(tmp_path / "w1", "standard", True, chromium_user_agent=win_ua)
    assert "--moltskin-brand=chrome" in args
    assert "--moltskin-brand-version=159.0.0.0" in args
    assert "--moltskin-brand-full-version=159.0.8154.59" in args
    assert not any(a.startswith("--user-agent=") for a in args)

    # Matching macOS host reduced UA without chromium_platform is also omitted.
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    args_mac, _ = chromium.prepare_launch(tmp_path / "m1", "standard", True, chromium_user_agent=mac_ua)
    assert not any(a.startswith("--user-agent=") for a in args_mac)

    # Cross-OS UA without chromium_platform MUST still be passed.
    args_cross, _ = chromium.prepare_launch(tmp_path / "m2", "standard", True, chromium_user_agent=win_ua)
    assert f"--user-agent={win_ua}" in args_cross

    # Non-Chrome custom UA MUST still be passed.
    args_custom, _ = chromium.prepare_launch(tmp_path / "m3", "standard", True, chromium_user_agent=custom_ua)
    assert f"--user-agent={custom_ua}" in args_custom


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs Chromium")
def test_native_prepare_launch_preserves_uach_without_platform(tmp_path: Path):
    """Verify Python-side redundant --user-agent omission preserves UA-CH even on shipped kernels."""
    binary, version, capabilities = probe_capabilities(default_binary())
    assert BRAND_CAPABILITY in capabilities

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><html><body>ok</body></html>")

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    major = version.split(".", 1)[0]
    default_ua = chromium._default_host_reduced_ua(f"{major}.0.0.0")
    assert default_ua is not None

    args, ver = chromium.prepare_launch(tmp_path / "uach", "standard", True, chromium_user_agent=default_ua)
    assert not any(a.startswith("--user-agent=") for a in args)
    extra = [
        a for a in args[1:]
        if a.startswith("--") and not a.startswith(("--user-data-dir", "--remote-debugging-port", "--headless"))
    ]
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=str(binary), headless=True, args=extra)
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                res = page.evaluate(
                    "async () => ({ua: navigator.userAgent, he: await navigator.userAgentData.getHighEntropyValues(['fullVersionList', 'platformVersion'])})"
                )
            finally:
                browser.close()
    finally:
        srv.shutdown()

    assert res["ua"] == default_ua
    assert {"brand": "Google Chrome", "version": ver} in res["he"]["fullVersionList"]
    assert res["he"]["platformVersion"] != ""


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1" or os.getenv("MOLTSKIN_TEST_UNRELEASED_KERNEL") != "1",
    reason="requires rebuilt Chromium binary containing #47 C++ patches (0001/0003/0004/0008)",
)
def test_native_uach_canvas_rect_audio_buffer_and_clientrects_tamper_guards():
    binary, version, capabilities = probe_capabilities(default_binary())
    assert BRAND_CAPABILITY in capabilities

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><html><body>ok</body></html>")

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    major = version.split(".", 1)[0]
    ua = f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=str(binary),
                headless=True,
                args=[
                    "--moltskin-brand=chrome",
                    f"--moltskin-brand-version={major}.0.0.0",
                    f"--moltskin-brand-full-version={version}",
                    "--moltskin-hide-webdriver",
                    f"--user-agent={ua}",
                    "--moltskin-canvas-noise=12345",
                    "--moltskin-client-rects-noise=12345",
                    "--moltskin-audio-noise=12345",
                ],
            )
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                res = page.evaluate("""async () => {
                    const he = await navigator.userAgentData.getHighEntropyValues([
                        'fullVersionList', 'platformVersion', 'architecture', 'bitness'
                    ]);

                    // 1. Canvas beginPath + rect + fill adjacent solid integer rectangles
                    const c = document.createElement('canvas');
                    c.width = 100; c.height = 100;
                    const ctx = c.getContext('2d');
                    ctx.fillStyle = 'rgb(255,0,0)';
                    ctx.beginPath(); ctx.rect(0, 0, 50, 100); ctx.fill();
                    ctx.fillStyle = 'rgb(0,0,255)';
                    ctx.beginPath(); ctx.rect(50, 0, 50, 100); ctx.fill();
                    const d = ctx.getImageData(0, 0, 100, 100).data;
                    let pathRectMutated = 0;
                    for (let y = 0; y < 100; y++) {
                        for (let x = 0; x < 100; x++) {
                            const i = (y * 100 + x) * 4;
                            const er = x < 50 ? 255 : 0, eb = x < 50 ? 0 : 255;
                            if (d[i] !== er || d[i+1] !== 0 || d[i+2] !== eb || d[i+3] !== 255) pathRectMutated++;
                        }
                    }

                    // 2. Deterministic AudioBufferSourceNode pass-through (no DSP/oscillator)
                    const oac = new OfflineAudioContext(1, 128, 44100);
                    const buf = oac.createBuffer(1, 128, 44100);
                    const ch = buf.getChannelData(0);
                    for (let i = 0; i < 128; i++) ch[i] = (i % 2 === 0) ? 0.25 : 0.75;
                    const src = oac.createBufferSource();
                    src.buffer = buf;
                    src.connect(oac.destination);
                    src.start(0);
                    const out = (await oac.startRendering()).getChannelData(0);
                    let audioBufferMutated = 0;
                    for (let i = 0; i < 128; i++) {
                        if (out[i] !== ((i % 2 === 0) ? 0.25 : 0.75)) audioBufferMutated++;
                    }

                    // 3. Adjacent explicit inline-block boxes stay exact & inline span stays on 1/64 px grid
                    document.body.innerHTML =
                        '<div style="width:100px"><div id="a" style="display:inline-block;width:33.33px;height:10px"></div>' +
                        '<div id="b" style="display:inline-block;width:33.33px;height:10px"></div></div>' +
                        '<span id="s" style="font:17px Arial;letter-spacing:0.15px">LayoutUnit Check 123</span>';
                    const ra = document.getElementById('a').getBoundingClientRect();
                    const rb = document.getElementById('b').getBoundingClientRect();
                    const rs = document.getElementById('s').getBoundingClientRect();
                    return {
                        he,
                        pathRectMutated,
                        audioBufferMutated,
                        seamGap: ra.right - rb.left,
                        raGridRem: (ra.width * 64) % 1,
                        spanGridRemW: (rs.width * 64) % 1,
                        spanGridRemH: (rs.height * 64) % 1,
                        spanWidth: rs.width,
                    };
                }""")
            finally:
                browser.close()
    finally:
        srv.shutdown()

    assert {"brand": "Google Chrome", "version": version} in res["he"]["fullVersionList"]
    assert res["he"]["platformVersion"] != ""
    assert res["pathRectMutated"] == 0
    assert res["audioBufferMutated"] == 0
    assert res["seamGap"] == 0
    assert res["raGridRem"] == 0
    assert res["spanGridRemW"] == 0
    assert res["spanGridRemH"] == 0
