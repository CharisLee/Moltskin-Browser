from moltskin.services.core.web_templates import render_index_html
"""Per-profile unmasked WebGL vendor and renderer overrides."""

import os
from pathlib import Path
import sys

import pytest
from playwright.sync_api import sync_playwright

from chromium.native import (
    PLATFORM_CAPABILITY,
    WEBGL_GPU_FAMILIES_CAPABILITY,
    WEBGL_INFO_CAPABILITY,
    WEBGL_PARAMS_CAPABILITY,
    WEBGPU_CAPABILITY,
    WEBGPU_LIMITS_CAPABILITY,
    default_binary,
    probe_capabilities,
)
from moltskin.services.core import chromium

PRESET = (
    "Apple M1|Google Inc. (Apple)|"
    "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)"
)


def test_launcher_passes_webgl_preset(tmp_path, monkeypatch):
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "158.0.0.0", frozenset({WEBGL_INFO_CAPABILITY, WEBGL_PARAMS_CAPABILITY, PLATFORM_CAPABILITY})),
    )
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)
    args, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_webgl=PRESET,
        chromium_platform="windows:10.0.0:x86_64",
    )
    assert "--moltskin-webgl-vendor=Google Inc. (Apple)" in args
    assert "--moltskin-webgl-renderer=ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)" in args
    assert "--moltskin-webgl-profile=windows" in args


def test_launcher_selects_webgl_profile_by_gpu_family(tmp_path, monkeypatch):
    full_caps = frozenset({
        WEBGL_INFO_CAPABILITY,
        WEBGL_PARAMS_CAPABILITY,
        WEBGL_GPU_FAMILIES_CAPABILITY,
        PLATFORM_CAPABILITY,
    })
    legacy_caps = frozenset({
        WEBGL_INFO_CAPABILITY,
        WEBGL_PARAMS_CAPABILITY,
        PLATFORM_CAPABILITY,
    })
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)

    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "159.0.8154.59", full_caps),
    )
    cases = [
        (
            "windows:10.0.0:x86_64",
            "NVIDIA GeForce RTX 3060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)",
            "--moltskin-webgl-profile=windows-nvidia",
        ),
        (
            "windows:10.0.0:x86_64",
            "AMD Radeon RX 6600|Google Inc. (AMD)|ANGLE (AMD, AMD Radeon RX 6600 (0x00000073) Direct3D11 vs_5_0 ps_5_0, D3D11)",
            "--moltskin-webgl-profile=windows-amd",
        ),
        (
            "windows:10.0.0:x86_64",
            "Intel UHD 630|Google Inc. (Intel)|ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) Direct3D11 vs_5_0 ps_5_0, D3D11)",
            "--moltskin-webgl-profile=windows-intel",
        ),
        ("linux:6.8.0:x86_64", "", "--moltskin-webgl-profile=linux-mesa"),
    ]
    for platform_preset, webgl_preset, expected_flag in cases:
        args, _ = chromium.prepare_launch(
            tmp_path,
            "standard",
            True,
            chromium_webgl=webgl_preset,
            chromium_platform=platform_preset,
        )
        assert expected_flag in args, (platform_preset, webgl_preset, args)

    # Cross-OS macOS on Windows host emits macos-apple only on upgraded kernels
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")
    args_macos, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_webgl=PRESET,
        chromium_platform="macos:14.6.0:arm64",
    )
    assert "--moltskin-webgl-profile=macos-apple" in args_macos

    # Legacy pre-upgrade binaries must NOT receive macos-apple/linux-mesa
    # (older kernels treat any --moltskin-webgl-profile value as Windows D3D11).
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "159.0.8154.59", legacy_caps),
    )
    args_legacy_macos, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_webgl=PRESET,
        chromium_platform="macos:14.6.0:arm64",
    )
    assert not any(a.startswith("--moltskin-webgl-profile=") for a in args_legacy_macos)


def test_same_os_webgl_preset_emits_profile_on_upgraded_kernel(tmp_path, monkeypatch):
    """Both macOS and Windows same-OS GPU switching must emit --moltskin-webgl-profile (Issue #15)."""
    full_caps = frozenset({
        WEBGL_INFO_CAPABILITY,
        WEBGL_PARAMS_CAPABILITY,
        WEBGL_GPU_FAMILIES_CAPABILITY,
        WEBGPU_CAPABILITY,
        PLATFORM_CAPABILITY,
    })
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "159.0.8154.59", full_caps),
    )

    # Same-OS macOS choosing Apple M3 (with explicit or inherited macOS platform)
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    m3 = "Apple M3|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)"
    for plat in ("macos:26.4.0:arm64", ""):
        args, _ = chromium.prepare_launch(tmp_path, "standard", True, chromium_platform=plat, chromium_webgl=m3)
        assert "--moltskin-webgl-profile=macos-apple" in args, (plat, args)

    # Same-OS Windows switching GPU family (e.g. NVIDIA host choosing Intel UHD 630 / AMD RX 6600)
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")
    for webgl_preset, expected in (
        ("Intel UHD 630|Google Inc. (Intel)|ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) Direct3D11 vs_5_0 ps_5_0, D3D11)", "--moltskin-webgl-profile=windows-intel"),
        ("NVIDIA GeForce RTX 3060|Google Inc. (NVIDIA)|ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002503) Direct3D11 vs_5_0 ps_5_0, D3D11)", "--moltskin-webgl-profile=windows-nvidia"),
        ("AMD Radeon RX 6600|Google Inc. (AMD)|ANGLE (AMD, AMD Radeon RX 6600 (0x00000073) Direct3D11 vs_5_0 ps_5_0, D3D11)", "--moltskin-webgl-profile=windows-amd"),
    ):
        args, _ = chromium.prepare_launch(
            tmp_path, "standard", True, chromium_platform="windows:15.0.0:x86_64", chromium_webgl=webgl_preset,
        )
        assert expected in args, (webgl_preset, args)


def test_editor_exposes_webgl_field():
    web = Path(__file__).resolve().parents[1] / "web"
    html = render_index_html()
    js = (web / "js" / "profiles.js").read_text(encoding="utf-8")
    assert 'id="fChromiumWebgl"' in html
    assert 'id="bChromiumWebgl"' in html
    assert 'key: "chromium_webgl"' in js


def test_profile_webgl_persists_and_exports(data_dir):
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
                "name": "webgl-profile",
                "engine": "chromium",
                "headless": True,
                "chromium_webgl": PRESET,
            },
        )
        assert created.status_code == 201, created.text
        profile = created.json()["data"]
        assert profile["chromium_webgl"] == PRESET

        exported = client.get("/api/v1/export/profiles", headers=headers)
        assert exported.status_code == 200
        assert exported.json()["version"] == 13
        assert exported.json()["profiles"][0]["chromium_webgl"] == PRESET

        engine = client.get("/api/v1/engine", headers=headers)
        assert engine.status_code == 200
        assert PRESET in engine.json()["data"]["chromium"]["chromium_webgl_presets"]

        rejected = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "bad-webgl", "engine": "chromium", "chromium_webgl": "not-a-preset"},
        )
        assert rejected.status_code == 422


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
def test_native_webgl_info_is_consistent():
    binary, _, capabilities = probe_capabilities(default_binary())
    assert WEBGL_INFO_CAPABILITY in capabilities
    assert WEBGL_PARAMS_CAPABILITY in capabilities
    launch_args = [
        "--moltskin-webgl-vendor=Google Inc. (Apple)",
        "--moltskin-webgl-renderer=ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)",
        "--moltskin-webgl-profile=windows",
    ]
    if os.environ.get("CI") and sys.platform != "darwin":
        launch_args.extend(["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=launch_args,
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>webgl probe</body></html>")
            values = page.evaluate(
                """() => {
                  const gl = document.createElement('canvas').getContext('webgl');
                  const ext = gl.getExtension('WEBGL_debug_renderer_info');
                  return {
                    vendor: gl.getParameter(ext.UNMASKED_VENDOR_WEBGL),
                    renderer: gl.getParameter(ext.UNMASKED_RENDERER_WEBGL),
                    maskedVendor: gl.getParameter(gl.VENDOR),
                    maskedRenderer: gl.getParameter(gl.RENDERER),
                    maxTexture: gl.getParameter(gl.MAX_TEXTURE_SIZE),
                    viewportDims: Array.from(gl.getParameter(gl.MAX_VIEWPORT_DIMS)),
                    astc: Boolean(gl.getExtension('WEBGL_compressed_texture_astc')),
                    astcSupported: gl.getSupportedExtensions().includes('WEBGL_compressed_texture_astc'),
                  };
                }"""
            )
            webgl2 = page.evaluate(
                """() => {
                  const gl2 = document.createElement('canvas').getContext('webgl2');
                  if (!gl2) return null;
                  return {
                    varyingVectors: gl2.getParameter(gl2.MAX_VARYING_VECTORS),
                    fragUniformVectors: gl2.getParameter(gl2.MAX_FRAGMENT_UNIFORM_VECTORS),
                    uboBindings: gl2.getParameter(gl2.MAX_UNIFORM_BUFFER_BINDINGS),
                    uboBlockSize: gl2.getParameter(gl2.MAX_UNIFORM_BLOCK_SIZE),
                    uboAlignment: gl2.getParameter(gl2.UNIFORM_BUFFER_OFFSET_ALIGNMENT),
                    combinedVertexUniforms: gl2.getParameter(gl2.MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS),
                    combinedFragmentUniforms: gl2.getParameter(gl2.MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS),
                    pls: Boolean(gl2.getExtension('WEBGL_shader_pixel_local_storage')),
                    plsSupported: gl2.getSupportedExtensions().includes('WEBGL_shader_pixel_local_storage'),
                  };
                }"""
            )
        finally:
            browser.close()
    assert values["vendor"] == "Google Inc. (Apple)"
    assert values["renderer"] == "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)"
    assert values["maskedVendor"] == "WebKit"
    assert values["maskedRenderer"] == "WebKit WebGL"
    assert values["maxTexture"] == 16384
    assert values["viewportDims"] == [32767, 32767]
    assert values["astc"] is False
    assert values["astcSupported"] is False
    if webgl2 is not None:
        assert webgl2["varyingVectors"] == 30
        assert webgl2["fragUniformVectors"] == 1024
        assert webgl2["uboBindings"] == 24
        assert webgl2["uboBlockSize"] == 65536
        assert webgl2["uboAlignment"] == 256
        assert webgl2["combinedVertexUniforms"] == 212992
        assert webgl2["combinedFragmentUniforms"] == 200704
        assert webgl2["pls"] is False
        assert webgl2["plsSupported"] is False


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
def test_native_webgl_gpu_families_and_shader_guard():
    binary, _, capabilities = probe_capabilities(default_binary())
    if WEBGL_GPU_FAMILIES_CAPABILITY not in capabilities:
        pytest.skip("installed Chromium binary predates 0005 multi-family WebGL tables")

    def _probe(profile_name: str) -> dict:
        launch_args = [f"--moltskin-webgl-profile={profile_name}"]
        if os.environ.get("CI") and sys.platform != "darwin":
            launch_args.extend(["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        with sync_playwright() as driver:
            browser = driver.chromium.launch(
                executable_path=str(binary),
                headless=True,
                args=launch_args,
            )
            try:
                page = browser.new_page()
                page.set_content("<html><body>webgl family probe</body></html>")
                return page.evaluate(
                    """() => {
                      const gl = document.createElement('canvas').getContext('webgl2');
                      if (!gl) return null;
                      let translated = '';
                      const dbg = gl.getExtension('WEBGL_debug_shaders');
                      if (dbg) {
                        const vs = gl.createShader(gl.VERTEX_SHADER);
                        gl.shaderSource(vs, 'attribute vec2 p; void main(){ gl_Position = vec4(p,0.0,1.0); }');
                        gl.compileShader(vs);
                        translated = dbg.getTranslatedShaderSource(vs) || '';
                      }
                      return {
                        maxSamples: gl.getParameter(gl.MAX_SAMPLES),
                        viewportDims: Array.from(gl.getParameter(gl.MAX_VIEWPORT_DIMS)),
                        uboAlign: gl.getParameter(gl.UNIFORM_BUFFER_OFFSET_ALIGNMENT),
                        uboBindings: gl.getParameter(gl.MAX_UNIFORM_BUFFER_BINDINGS),
                        pointRange: Array.from(gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)),
                        astc: gl.getSupportedExtensions().includes('WEBGL_compressed_texture_astc'),
                        hasD3d11Cbuffer: translated.includes('cbuffer DriverConstants'),
                      };
                    }"""
                )
            finally:
                browser.close()

    intel = _probe("windows-intel")
    nv = _probe("windows-nvidia")
    amd = _probe("windows-amd")
    mac = _probe("macos-apple")
    lin = _probe("linux-mesa")
    assert all(x is not None for x in (intel, nv, amd, mac, lin))

    assert intel["maxSamples"] == 4 and intel["viewportDims"] == [32767, 32767] and intel["astc"] is False
    assert nv["maxSamples"] == 8 and nv["viewportDims"] == [32767, 32767] and nv["astc"] is False
    assert amd["maxSamples"] == 8 and amd["viewportDims"] == [16384, 16384] and amd["astc"] is False
    assert mac["maxSamples"] == 8 and mac["viewportDims"] == [16384, 16384]
    assert mac["uboAlign"] == 16 and mac["uboBindings"] == 32 and mac["pointRange"] == [1, 511]
    assert mac["hasD3d11Cbuffer"] is False
    assert lin["maxSamples"] == 8 and lin["viewportDims"] == [16384, 16384]
    assert lin["uboBindings"] == 72 and lin["pointRange"] == [1, 2047] and lin["hasD3d11Cbuffer"] is False


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1" or sys.platform != "darwin",
    reason="needs the installed macOS Chromium build with Metal WebGPU",
)
def test_native_same_os_macos_webgpu_limits_tier_cap():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    binary, _, capabilities = probe_capabilities(default_binary())
    if WEBGPU_LIMITS_CAPABILITY not in capabilities:
        pytest.skip("installed Chromium binary predates 0005 WebGPU limit tier capping")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"<!doctype html><html><body>webgpu probe</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        def probe_gpu(renderer_name: str):
            with sync_playwright() as driver:
                browser = driver.chromium.launch(
                    executable_path=str(binary),
                    headless=False,
                    args=[
                        "--window-position=-2000,-2000",
                        "--moltskin-webgl-vendor=Google Inc. (Apple)",
                        f"--moltskin-webgl-renderer=ANGLE (Apple, ANGLE Metal Renderer: {renderer_name}, Unspecified Version)",
                        "--moltskin-webgl-profile=macos-apple",
                        "--moltskin-webgpu-vendor=apple",
                        "--moltskin-webgpu-architecture=metal-3",
                    ],
                )
                try:
                    page = browser.new_page()
                    page.goto(f"http://127.0.0.1:{srv.server_port}/")
                    return page.evaluate(
                        """async () => {
                          if (!navigator.gpu) return null;
                          const a = await navigator.gpu.requestAdapter();
                          if (!a) return null;
                          return {
                            vendor: a.info.vendor,
                            arch: a.info.architecture,
                            maxBufferSize: a.limits.maxBufferSize,
                            maxStorageBufferBindingSize: a.limits.maxStorageBufferBindingSize,
                            maxColorAttachmentBytesPerSample: a.limits.maxColorAttachmentBytesPerSample,
                          };
                        }"""
                    )
                finally:
                    browser.close()

        m3 = probe_gpu("Apple M3")
        m3p = probe_gpu("Apple M3 Pro")
        if m3 is None or m3p is None:
            pytest.skip("WebGPU adapter unavailable on this runner")
        assert m3["vendor"] == "apple" and m3["arch"] == "metal-3"
        assert m3["maxBufferSize"] <= 1073741824
        assert m3["maxStorageBufferBindingSize"] <= 1073741824
        assert m3["maxColorAttachmentBytesPerSample"] <= 64
        assert m3p["maxBufferSize"] <= 2147483648
        assert m3p["maxStorageBufferBindingSize"] <= 2147483648
    finally:
        srv.shutdown()

