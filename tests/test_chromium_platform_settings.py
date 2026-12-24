from moltskin.services.core.web_templates import render_index_html
"""Per-profile platform and User-Agent Client Hints overrides."""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from playwright.sync_api import sync_playwright

from chromium.native import PLATFORM_CAPABILITY, default_binary, probe_capabilities
from moltskin.services.core import chromium


def test_launcher_passes_platform_preset(tmp_path, monkeypatch):
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "158.0.0.0", frozenset({PLATFORM_CAPABILITY})),
    )
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)
    args, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_platform="windows:10.0.0:x86_64",
    )
    assert "--moltskin-platform=windows:10.0.0:x86_64" in args


def test_editor_exposes_platform_field():
    web = Path(__file__).resolve().parents[1] / "web"
    html = render_index_html()
    js = (web / "js" / "profiles.js").read_text(encoding="utf-8")
    assert 'id="fChromiumPlatform"' in html
    assert 'id="bChromiumPlatform"' in html
    assert 'key: "chromium_platform"' in js


def test_profile_platform_persists_and_exports(data_dir):
    from fastapi.testclient import TestClient

    from moltskin.services.core import main
    from moltskin.services.core.security import get_token

    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app) as client:
        client.put(
            "/api/v1/settings",
            headers=headers,
            json={"profile_defaults": {"hardware_mode": "manual", "local_fonts": "standard", "chromium_audio_noise": False}},
        ).raise_for_status()
        created = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={
                "name": "platform-profile",
                "engine": "chromium",
                "headless": True,
                "chromium_platform": "windows:10.0.0:x86_64",
            },
        )
        assert created.status_code == 201, created.text
        profile = created.json()["data"]
        assert profile["chromium_platform"] == "windows:10.0.0:x86_64"

        updated = client.patch(
            f"/api/v1/profiles/{profile['id']}",
            headers=headers,
            json={"chromium_platform": "linux:6.8.0:arm64"},
        )
        assert updated.status_code == 200
        assert updated.json()["data"]["chromium_platform"] == "linux:6.8.0:arm64"

        exported = client.get("/api/v1/export/profiles", headers=headers)
        assert exported.status_code == 200
        assert exported.json()["version"] == 12
        assert exported.json()["profiles"][0]["chromium_platform"] == "linux:6.8.0:arm64"


PLATFORM_CASES = {
    "windows:10.0.0:x86_64": {
        "navigator": "Win32",
        "ua": "(Windows NT 10.0",
        "platform": "Windows",
        "architecture": "x86",
        "platform_version": "10.0.0",
    },
    "macos:14.6.0:arm64": {
        "navigator": "MacIntel",
        "ua": "(Macintosh; Intel Mac OS X 10_15_7)",
        "platform": "macOS",
        "architecture": "arm",
        "platform_version": "14.6.0",
    },
    "linux:6.8.0:x86_64": {
        "navigator": "Linux x86_64",
        "ua": "(X11; Linux x86_64)",
        "platform": "Linux",
        "architecture": "x86",
        "platform_version": "6.8.0",
    },
}


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
@pytest.mark.parametrize("preset", PLATFORM_CASES)
def test_native_platform_is_consistent(preset):
    expected = PLATFORM_CASES[preset]
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append({key.lower(): value for key, value in self.headers.items()})
            body = b"<!doctype html><title>platform probe</title>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header(
                "Accept-CH",
                "Sec-CH-UA-Platform, Sec-CH-UA-Platform-Version, Sec-CH-UA-Arch, Sec-CH-UA-Bitness",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        binary, _, capabilities = probe_capabilities(default_binary())
        assert PLATFORM_CAPABILITY in capabilities
        with sync_playwright() as driver:
            browser = driver.chromium.launch(
                executable_path=str(binary),
                headless=True,
                args=[f"--moltskin-platform={preset}"],
            )
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                page.wait_for_timeout(500)
                values = page.evaluate(
                    """async () => ({
                      platform: navigator.platform,
                      ua: navigator.userAgent,
                      data: navigator.userAgentData ? {
                        platform: navigator.userAgentData.platform,
                        high: await navigator.userAgentData.getHighEntropyValues(
                          ['architecture', 'bitness', 'platformVersion']),
                      } : null,
                    })"""
                )
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join()

    assert values["platform"] == expected["navigator"]
    assert expected["ua"] in values["ua"]
    assert values["data"]["platform"] == expected["platform"]
    assert values["data"]["high"]["architecture"] == expected["architecture"]
    assert values["data"]["high"]["bitness"] == "64"
    # Real Linux Chrome always reports empty Sec-CH-UA-Platform-Version ("")
    # (fixed in v117; pre-v117 CI kernels reported "6.8.0").
    allowed_pvs = (
        ("", expected["platform_version"])
        if preset.startswith("linux:")
        else (expected["platform_version"],)
    )
    assert values["data"]["high"]["platformVersion"] in allowed_pvs

    hinted = [
        request for request in requests
        if "sec-ch-ua-platform-version" in request
    ]
    assert hinted, requests
    assert hinted[-1]["sec-ch-ua-platform"] == f'"{expected["platform"]}"'
    assert hinted[-1]["sec-ch-ua-arch"] == f'"{expected["architecture"]}"'
    assert hinted[-1]["sec-ch-ua-bitness"] == '"64"'
    assert hinted[-1]["sec-ch-ua-platform-version"] in {f'"{v}"' for v in allowed_pvs}


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
def test_native_win11_and_ios17_ua_uach_alignment():
    from chromium.native import FONT_FILTER_PROFILES_CAPABILITY

    binary, _, capabilities = probe_capabilities(default_binary())
    if FONT_FILTER_PROFILES_CAPABILITY not in capabilities:
        pytest.skip("installed Chromium binary predates 0008 Win11 frozen UA & dynamic iOS UA patch")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"<!doctype html><html><body>ua probe</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def inspect(preset: str) -> dict:
            with sync_playwright() as driver:
                browser = driver.chromium.launch(
                    executable_path=str(binary),
                    headless=True,
                    args=[f"--moltskin-platform={preset}"],
                )
                try:
                    page = browser.new_page()
                    page.goto(f"http://127.0.0.1:{server.server_port}/")
                    return page.evaluate(
                        """async () => ({
                          ua: navigator.userAgent,
                          platform: navigator.userAgentData ? navigator.userAgentData.platform : '',
                          high: navigator.userAgentData
                            ? await navigator.userAgentData.getHighEntropyValues(['platformVersion', 'mobile'])
                            : {},
                        })"""
                    )
                finally:
                    browser.close()

        win11 = inspect("windows:15.0.0:x86_64")
        assert "(Windows NT 10.0; Win64; x64)" in win11["ua"], win11
        assert "Windows NT 15" not in win11["ua"]
        assert win11["platform"] == "Windows"
        assert win11["high"]["platformVersion"] == "15.0.0"

        ios17 = inspect("ios:17.6:arm64")
        assert "(iPhone; CPU iPhone OS 17_6 like Mac OS X)" in ios17["ua"], ios17
        assert ios17["platform"] == "iOS"
        assert ios17["high"]["platformVersion"] == "17.6"
        assert ios17["high"]["mobile"] is True
    finally:
        server.shutdown()
        thread.join()

