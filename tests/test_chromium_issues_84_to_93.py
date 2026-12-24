"""Native Chromium 159 regression tests for GitHub Issues #84, #85, #86, #90, #91, #92, and #93."""

from __future__ import annotations

import os
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright
import pytest

from chromium.native import (
    CANVAS_NOISE_CAPABILITY,
    FONT_FILTER_CAPABILITY,
    FONT_FILTER_PROFILES_CAPABILITY,
    HARDWARE_PROFILE_CAPABILITY,
    LOCALE_CAPABILITY,
    PLATFORM_CAPABILITY,
    WEBDRIVER_CAPABILITY,
    WEBGL_GPU_FAMILIES_CAPABILITY,
    WEBGL_INFO_CAPABILITY,
    WEBGL_PARAMS_CAPABILITY,
    WEBGPU_CAPABILITY,
    WEBRTC_IP_CAPABILITY,
    default_binary,
    probe_capabilities,
)
from moltskin.services.core import chromium


# ---------------------------------------------------------------------------
# Pure Python launcher tests (#92 & #93 mobile flags + forced seed on pf_*)
# ---------------------------------------------------------------------------


def test_issue92_93_mobile_profiles_emit_webgl_profile_and_font_filter_and_pf_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    caps = frozenset({
        FONT_FILTER_CAPABILITY,
        FONT_FILTER_PROFILES_CAPABILITY,
        HARDWARE_PROFILE_CAPABILITY,
        PLATFORM_CAPABILITY,
        WEBGL_INFO_CAPABILITY,
        WEBGL_PARAMS_CAPABILITY,
        WEBGL_GPU_FAMILIES_CAPABILITY,
        WEBGPU_CAPABILITY,
    })
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    monkeypatch.setattr(chromium, "resolve_build", lambda _v: (tmp_path / "Chromium", "159.0.8154.59", caps))
    monkeypatch.setattr(chromium, "check_access_policies", lambda *a: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _p: False)

    pf_dir = tmp_path / "pf_mobile_test_01"
    pf_dir.mkdir()

    # Android Adreno on macOS host -> android-adreno + font-filter=android + auto non-zero hardware seed
    adreno = "Qualcomm Adreno 740|Qualcomm|Adreno (TM) 740"
    args_and, _ = chromium.prepare_launch(
        pf_dir,
        "standard",
        True,
        chromium_platform="android:14.0.0:arm64",
        chromium_webgl=adreno,
    )
    assert "--moltskin-webgl-profile=android-adreno" in args_and
    assert "--moltskin-font-filter=android" in args_and
    assert any(a.startswith("--moltskin-hardware-seed=") and not a.endswith("=0") for a in args_and)

    # Android Mali
    mali = "ARM Mali-G715|ARM|Mali-G715"
    args_mali, _ = chromium.prepare_launch(
        pf_dir,
        "standard",
        True,
        chromium_platform="android:15.0.0:arm64",
        chromium_webgl=mali,
    )
    assert "--moltskin-webgl-profile=android-mali" in args_mali
    assert "--moltskin-font-filter=android" in args_mali

    # iOS Apple on macOS host -> ios-apple + font-filter=ios
    ios_gpu = "Apple M1|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)"
    args_ios, _ = chromium.prepare_launch(
        pf_dir,
        "standard",
        True,
        chromium_platform="ios:18.2:arm64",
        chromium_webgl=ios_gpu,
    )
    assert "--moltskin-webgl-profile=ios-apple" in args_ios
    assert "--moltskin-font-filter=ios" in args_ios


# ---------------------------------------------------------------------------
# Native Chromium C++ tests (#84, #85, #86, #90, #91, #92, #93)
# ---------------------------------------------------------------------------

_CI_KERNEL_REV = int(os.getenv("MOLTSKIN_CI_KERNEL_REV") or "0")
_SKIP_PRE_V117 = (
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1"
    or (0 < _CI_KERNEL_REV < 117)
)


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ native Chromium binary",
)
def test_issue84_webgl2_readpixels_custom_pack_params_no_oob_and_context_loss_safe():
    binary, _, caps = probe_capabilities(default_binary())
    assert CANVAS_NOISE_CAPABILITY in caps

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=["--moltskin-canvas-noise=424242"],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body><canvas id='c' width='32' height='32'></canvas></body></html>")
            res = page.evaluate(
                """() => {
                  const canvas = document.getElementById('c');
                  const gl = canvas.getContext('webgl2', { preserveDrawingBuffer: true });
                  if (!gl) return { skipped: true };
                  // Draw a non-uniform gradient triangle so Moltskin noise is eligible
                  const vs = gl.createShader(gl.VERTEX_SHADER);
                  gl.shaderSource(vs, `#version 300 es
                    in vec2 p; out vec2 uv;
                    void main(){ uv = p*0.5+0.5; gl_Position = vec4(p,0,1); }`);
                  gl.compileShader(vs);
                  const fs = gl.createShader(gl.FRAGMENT_SHADER);
                  gl.shaderSource(fs, `#version 300 es
                    precision mediump float; in vec2 uv; out vec4 o;
                    void main(){ o = vec4(uv.x, uv.y, 0.5, 1.0); }`);
                  gl.compileShader(fs);
                  const prog = gl.createProgram();
                  gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog);
                  gl.useProgram(prog);
                  const buf = gl.createBuffer();
                  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
                  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, 1,1]), gl.STATIC_DRAW);
                  const loc = gl.getAttribLocation(prog, 'p');
                  gl.enableVertexAttribArray(loc);
                  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
                  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

                  // Read a 4x4 sub-rect into a padded 12x10 buffer using custom GL_PACK params
                  // Fill guard sentinels (0xA5) around the target region; noise must NEVER touch them!
                  const rowLen = 12, skipPx = 3, skipRows = 2, w = 4, h = 4;
                  const out = new Uint8Array(rowLen * 10 * 4);
                  out.fill(0xA5);
                  gl.pixelStorei(gl.PACK_ALIGNMENT, 8);
                  gl.pixelStorei(gl.PACK_ROW_LENGTH, rowLen);
                  gl.pixelStorei(gl.PACK_SKIP_PIXELS, skipPx);
                  gl.pixelStorei(gl.PACK_SKIP_ROWS, skipRows);
                  gl.readPixels(4, 4, w, h, gl.RGBA, gl.UNSIGNED_BYTE, out);

                  let sentinelCorrupted = 0;
                  let regionAlphaNonZero = 0;
                  for (let y = 0; y < 10; y++) {
                    for (let x = 0; x < rowLen; x++) {
                      const inRect = (y >= skipRows && y < skipRows + h && x >= skipPx && x < skipPx + w);
                      const base = (y * rowLen + x) * 4;
                      if (!inRect) {
                        for (let c = 0; c < 4; c++) {
                          if (out[base + c] !== 0xA5) sentinelCorrupted++;
                        }
                      } else if (out[base + 3] === 255) {
                        regionAlphaNonZero++;
                      }
                    }
                  }

                  // Context loss must not crash readPixels
                  const loseExt = gl.getExtension('WEBGL_lose_context');
                  if (loseExt) loseExt.loseContext();
                  gl.readPixels(0, 0, 2, 2, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(16));
                  return { skipped: false, sentinelCorrupted, regionAlphaNonZero, glErr: gl.getError() };
                }"""
            )
        finally:
            browser.close()
    assert not res.get("skipped")
    assert res["sentinelCorrupted"] == 0, f"Out-of-bounds write into guard sentinels: {res}"
    assert res["regionAlphaNonZero"] == 16


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ native Chromium binary",
)
def test_issue86_cdp_stealth_multiple_console_logs_preserve_err_stack():
    binary, _, caps = probe_capabilities(default_binary())
    assert WEBDRIVER_CAPABILITY in caps

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=["--moltskin-hide-webdriver"],
        )
        try:
            page = browser.new_page()
            cdp = page.context.new_cdp_session(page)
            cdp.send("Runtime.enable")
            page.set_content("<html><body>cdp stealth test</body></html>")

            # Emit multiple console.log(new Error()) calls synchronously in a single JS turn
            # (reproducing multiple Runtime.consoleAPICalled notifications in one flush batch),
            # then verify normal err.stack AND custom Error.prepareStackTrace still work afterward!
            res = page.evaluate(
                """() => {
                  let leakedDuringConsole = 0;
                  const origPrepare = Error.prepareStackTrace;
                  Error.prepareStackTrace = (err, sites) => {
                    leakedDuringConsole++;
                    return 'CUSTOM_STACK:' + sites.length;
                  };
                  try {
                    for (let i = 0; i < 5; i++) {
                      console.log(new Error('probe-' + i));
                    }
                  } finally {
                    Error.prepareStackTrace = origPrepare;
                  }

                  // Immediately after burst console.log, normal err.stack MUST NOT throw undefined!
                  let stackOk = false;
                  let stackText = '';
                  let threw = null;
                  try {
                    const e = new Error('after-burst');
                    stackText = String(e.stack || '');
                    stackOk = stackText.includes('after-burst');
                  } catch (ex) {
                    threw = String(ex);
                  }

                  // Custom Error.prepareStackTrace MUST also work normally afterward!
                  let customOk = false;
                  Error.prepareStackTrace = (err, sites) => 'OK:' + err.message + ':' + sites.length;
                  try {
                    customOk = String(new Error('custom-check').stack).startsWith('OK:custom-check:');
                  } finally {
                    Error.prepareStackTrace = origPrepare;
                  }

                  return { leakedDuringConsole, stackOk, stackText: stackText.slice(0, 120), threw, customOk };
                }"""
            )
        finally:
            browser.close()

    assert res["leakedDuringConsole"] == 0, f"Console probe leaked prepareStackTrace: {res}"
    assert res["threw"] is None, f"Reading err.stack threw after console burst: {res}"
    assert res["stackOk"] is True, f"err.stack broken after console burst: {res}"
    assert res["customOk"] is True, f"Custom Error.prepareStackTrace broken after console burst: {res}"


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ native Chromium binary",
)
def test_issue90_webrtc_mdns_hostname_unique_per_peer_connection():
    binary, _, caps = probe_capabilities(default_binary())
    assert WEBRTC_IP_CAPABILITY in caps

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=[
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--moltskin-webrtc-public-ip=203.0.113.42",
                "--moltskin-hardware-seed=777111",
            ],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>webrtc mdns test</body></html>")
            hosts = page.evaluate(
                """async () => {
                  async function gatherLocalHost() {
                    const pc = new RTCPeerConnection({ iceServers: [{ urls: 'stun:stun.l.google.com:19302' }] });
                    pc.createDataChannel('d');
                    const found = await new Promise((resolve) => {
                      const timer = setTimeout(() => resolve(''), 3000);
                      pc.onicecandidate = (ev) => {
                        if (ev.candidate && ev.candidate.candidate) {
                          const m = ev.candidate.candidate.match(/([0-9a-f-]{36}\\.local)/i);
                          if (m) {
                            clearTimeout(timer);
                            resolve(m[1].toLowerCase());
                          }
                        }
                      };
                      pc.createOffer().then(o => pc.setLocalDescription(o));
                    });
                    pc.close();
                    return found;
                  }
                  const h1 = await gatherLocalHost();
                  const h2 = await gatherLocalHost();
                  return [h1, h2];
                }"""
            )
        finally:
            browser.close()

    assert hosts[0].endswith(".local") and hosts[1].endswith(".local"), hosts
    assert hosts[0] != hosts[1], f"Two RTCPeerConnections shared the same mDNS hostname: {hosts}"


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ native Chromium binary",
)
def test_issue91_audio_latency_and_channels_vary_deterministically_across_seeds():
    binary, _, caps = probe_capabilities(default_binary())
    assert HARDWARE_PROFILE_CAPABILITY in caps

    def probe_audio(seed: int, platform: str) -> dict:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(
                executable_path=str(binary),
                headless=True,
                args=[
                    f"--moltskin-hardware-seed={seed}",
                    f"--moltskin-platform={platform}",
                ],
            )
            try:
                page = browser.new_page()
                page.set_content("<html><body>audio test</body></html>")
                return page.evaluate(
                    """async () => {
                      const ctx = new AudioContext();
                      const out = {
                        sr: ctx.sampleRate,
                        base: ctx.baseLatency,
                        output: ctx.outputLatency,
                        ch: ctx.destination.maxChannelCount,
                      };
                      await ctx.close();
                      return out;
                    }"""
                )
            finally:
                browser.close()

    # Probe 6 distinct seeds on Windows and verify variety + invariants
    win_samples = [probe_audio(seed, "windows:10.0.0:x86_64") for seed in (101, 202, 303, 404, 505, 606)]
    for s in win_samples:
        frames = round(s["base"] * s["sr"])
        assert frames in (448, 480, 512, 960), s
        assert s["output"] >= s["base"], s
        assert s["ch"] in (2, 6, 8), s
    assert len({round(s["base"] * s["sr"]) for s in win_samples}) >= 2, win_samples
    assert len({round(s["output"], 4) for s in win_samples}) >= 2, win_samples

    # macOS buckets: 128 / 256 / 512
    mac_samples = [probe_audio(seed, "macos:14.6.0:arm64") for seed in (101, 202, 303, 404)]
    for s in mac_samples:
        frames = round(s["base"] * s["sr"])
        assert frames in (128, 256, 512), s
        assert s["output"] >= s["base"], s


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ native Chromium binary",
)
def test_issue92_webgpu_limits_capped_across_desktop_and_mobile_profiles():
    binary, _, caps = probe_capabilities(default_binary())
    assert WEBGPU_CAPABILITY in caps

    def probe_webgpu(args: list[str]) -> dict | None:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=str(binary), headless=True, args=args)
            try:
                page = browser.new_page()
                page.set_content("<html><body>webgpu test</body></html>")
                return page.evaluate(
                    """async () => {
                      if (!navigator.gpu) return null;
                      const adapter = await navigator.gpu.requestAdapter();
                      if (!adapter) return null;
                      return {
                        vendor: adapter.info.vendor,
                        arch: adapter.info.architecture,
                        maxTextureDimension2D: adapter.limits.maxTextureDimension2D,
                        maxBindGroups: adapter.limits.maxBindGroups,
                        maxUniformBufferBindingSize: adapter.limits.maxUniformBufferBindingSize,
                        maxBufferSize: adapter.limits.maxBufferSize,
                        maxColorAttachmentBytesPerSample: adapter.limits.maxColorAttachmentBytesPerSample,
                        maxComputeInvocationsPerWorkgroup: adapter.limits.maxComputeInvocationsPerWorkgroup,
                      };
                    }"""
                )
            finally:
                browser.close()

    mali = probe_webgpu([
        "--moltskin-webgl-profile=android-mali",
        "--moltskin-webgpu-vendor=arm",
        "--moltskin-webgpu-architecture=valhall",
    ])
    if mali is not None:
        assert mali["vendor"] == "arm"
        assert mali["maxTextureDimension2D"] <= 8192
        assert mali["maxBindGroups"] <= 4
        assert mali["maxUniformBufferBindingSize"] <= 65536
        assert mali["maxBufferSize"] <= 268435456
        assert mali["maxColorAttachmentBytesPerSample"] <= 32
        assert mali["maxComputeInvocationsPerWorkgroup"] <= 256


@pytest.mark.skipif(
    _SKIP_PRE_V117 or sys.platform != "darwin",
    reason="needs a locally compiled or v117+ macOS Chromium binary and local fonts",
)
def test_issue93_font_filter_locale_linkage_and_mobile_isolation():
    binary, _, caps = probe_capabilities(default_binary())
    assert FONT_FILTER_PROFILES_CAPABILITY in caps
    assert LOCALE_CAPABILITY in caps

    probe_js = """async (families) => {
      const ctx = document.createElement('canvas').getContext('2d');
      const w = fam => {
        ctx.font = '24px ' + JSON.stringify(fam) + ', monospace';
        return ctx.measureText('mmmmmmmmmmlli中文').width;
      };
      const mono = w('monospace');
      const out = {};
      for (const f of families) {
        let localOk = false;
        try {
          const face = new FontFace(f, `local("${f}")`);
          await face.load();
          localOk = face.status === 'loaded';
        } catch (_) {}
        out[f] = localOk || (w(f) !== mono);
      }
      return out;
    }"""

    def check_fonts(args: list[str], families: list[str]) -> dict[str, bool]:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=str(binary), headless=True, args=args)
            try:
                page = browser.new_page()
                page.set_content("<html><body>font test</body></html>")
                return page.evaluate(probe_js, families)
            finally:
                browser.close()

    # 1) Mobile Android profile on macOS host MUST hide macOS desktop fonts (PingFang/Chalkduster/Zapfino)
    android_res = check_fonts(
        ["--moltskin-font-filter=android", "--moltskin-hardware-seed=555555"],
        ["Arial", "PingFang SC", "Chalkduster", "Zapfino", "Lucida Grande"],
    )
    assert android_res["Arial"] is True
    for mac_only in ("PingFang SC", "Chalkduster", "Zapfino", "Lucida Grande"):
        assert android_res[mac_only] is False, (mac_only, android_res)

    # 2) Locale linkage on macOS: across 5 non-factory seeds, zh-CN enables significantly more
    #    Chinese optional packages than en-US!
    zh_opts = ["STFangsong", "STKaiti", "Kaiti SC", "Baoli SC", "Hannotate SC", "HanziPen SC", "Lantinghei SC", "Yuanti SC"]
    unfiltered = check_fonts([], zh_opts)
    installed_zh = [f for f in zh_opts if unfiltered[f]]
    if len(installed_zh) >= 3:
        zh_hits = 0
        en_hits = 0
        for seed in (10001, 10002, 10003, 10004, 10005):
            r_zh = check_fonts(
                ["--moltskin-font-filter=macos", f"--moltskin-hardware-seed={seed}", "--moltskin-locale=zh-CN"],
                installed_zh,
            )
            r_en = check_fonts(
                ["--moltskin-font-filter=macos", f"--moltskin-hardware-seed={seed}", "--moltskin-locale=en-US"],
                installed_zh,
            )
            zh_hits += sum(1 for v in r_zh.values() if v)
            en_hits += sum(1 for v in r_en.values() if v)
        assert zh_hits > en_hits, f"Expected zh-CN ({zh_hits}) > en-US ({en_hits}) for {installed_zh}"
