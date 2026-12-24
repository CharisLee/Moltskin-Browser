"""Native Chromium regression tests for proactive red-team audit Batch 2 (C++ & V8)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import sys
from threading import Thread

import pytest
from playwright.sync_api import sync_playwright

from chromium.native import (
    FONT_FILTER_CAPABILITY,
    PLATFORM_CAPABILITY,
    SPEECH_VOICES_CAPABILITY,
    WEBDRIVER_CAPABILITY,
    WEBGL_GPU_FAMILIES_CAPABILITY,
    WEBGPU_CAPABILITY,
    default_binary,
    probe_capabilities,
)

_CI_KERNEL_REV = int(os.getenv("MOLTSKIN_CI_KERNEL_REV") or "0")
_SKIP_PRE_V117 = (
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1"
    or (0 < _CI_KERNEL_REV < 117)
)


@pytest.mark.skipif(_SKIP_PRE_V117, reason="needs locally compiled or v117+ Chromium binary")
def test_batch2_webgpu_request_device_limits_features_and_subgroups():
    """B1: requestDevice enforces capped limits, device.limits <= adapter.limits, features & subgroups match target GPU."""
    binary, _, caps = probe_capabilities(default_binary())
    assert WEBGPU_CAPABILITY in caps

    def _probe(args: list[str]) -> dict:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=str(binary), headless=True, args=args)
            try:
                page = browser.new_page()
                page.set_content("<html><body>webgpu batch2</body></html>")
                return page.evaluate(
                    """async () => {
                      if (!navigator.gpu) return { available: false };
                      const adapter = await navigator.gpu.requestAdapter();
                      if (!adapter) return { available: false };
                      const features = Array.from(adapter.features);
                      const aBuf = adapter.limits.maxBufferSize;
                      const aInv = adapter.limits.maxComputeInvocationsPerWorkgroup;

                      // Try requesting above the spoofed adapter limit — must reject with OperationError!
                      let overRejected = false;
                      let overName = '';
                      try {
                        const badDev = await adapter.requestDevice({
                          requiredLimits: { maxBufferSize: aBuf + 65536 },
                        });
                        if (badDev) badDev.destroy();
                      } catch (e) {
                        overRejected = true;
                        overName = e && e.name ? e.name : String(e);
                      }

                      // Default requestDevice must return device.limits <= adapter.limits
                      const dev = await adapter.requestDevice();
                      const dBuf = dev.limits.maxBufferSize;
                      const dInv = dev.limits.maxComputeInvocationsPerWorkgroup;
                      dev.destroy();

                      return {
                        available: true,
                        vendor: adapter.info.vendor,
                        subgroupMinSize: adapter.info.subgroupMinSize,
                        subgroupMaxSize: adapter.info.subgroupMaxSize,
                        features,
                        aBuf,
                        aInv,
                        dBuf,
                        dInv,
                        overRejected,
                        overName,
                      };
                    }"""
                )
            finally:
                browser.close()

    win_intel = _probe([
        "--moltskin-webgl-profile=windows-intel",
        "--moltskin-webgpu-vendor=intel",
        "--moltskin-webgpu-architecture=gen-9",
    ])
    if win_intel.get("available"):
        assert win_intel["vendor"] == "intel"
        assert win_intel["subgroupMinSize"] == 8
        assert win_intel["subgroupMaxSize"] == 32
        assert "texture-compression-astc" not in win_intel["features"]
        assert "texture-compression-astc-sliced-3d" not in win_intel["features"]
        assert "texture-compression-etc2" not in win_intel["features"]
        assert win_intel["overRejected"] is True
        assert win_intel["overName"] == "OperationError"
        assert win_intel["dBuf"] <= win_intel["aBuf"]
        assert win_intel["dInv"] <= win_intel["aInv"]

    mali = _probe([
        "--moltskin-webgl-profile=android-mali",
        "--moltskin-webgpu-vendor=arm",
        "--moltskin-webgpu-architecture=valhall",
    ])
    if mali.get("available"):
        assert mali["subgroupMinSize"] == 16
        assert mali["subgroupMaxSize"] == 16
        assert "texture-compression-bc" not in mali["features"]
        assert "texture-compression-bc-sliced-3d" not in mali["features"]
        assert mali["overRejected"] is True
        assert mali["dBuf"] <= mali["aBuf"]


@pytest.mark.skipif(_SKIP_PRE_V117, reason="needs locally compiled or v117+ Chromium binary")
def test_batch2_webgl_case_insensitive_extension_and_mobile_isolation():
    """#1 & #18: gl.getExtension is ASCII case-insensitive; mobile profiles hide desktop S3TC/BPTC & use fp16."""
    binary, _, caps = probe_capabilities(default_binary())
    assert WEBGL_GPU_FAMILIES_CAPABILITY in caps

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=["--moltskin-webgl-profile=android-mali"],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>webgl batch2</body></html>")
            res = page.evaluate(
                """() => {
                  const gl = document.createElement('canvas').getContext('webgl2');
                  if (!gl) return null;
                  const lowF = gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.LOW_FLOAT);
                  const medF = gl.getShaderPrecisionFormat(gl.FRAGMENT_SHADER, gl.MEDIUM_FLOAT);
                  return {
                    loseLower: gl.getExtension('webgl_lose_context') !== null,
                    loseUpper: gl.getExtension('WEBGL_lose_context') !== null,
                    s3tc: gl.getExtension('WEBGL_compressed_texture_s3tc') !== null,
                    bptc: gl.getExtension('EXT_texture_compression_bptc') !== null,
                    exts: gl.getSupportedExtensions() || [],
                    lowF: lowF ? [lowF.rangeMin, lowF.rangeMax, lowF.precision] : null,
                    medF: medF ? [medF.rangeMin, medF.rangeMax, medF.precision] : null,
                  };
                }"""
            )
        finally:
            browser.close()

    assert res is not None
    assert res["loseLower"] is True and res["loseUpper"] is True
    assert res["s3tc"] is False
    assert res["bptc"] is False
    assert "WEBGL_compressed_texture_s3tc" not in res["exts"]
    assert "EXT_texture_compression_bptc" not in res["exts"]
    assert res["lowF"] == [15, 15, 10]
    assert res["medF"] == [15, 15, 10]


@pytest.mark.skipif(_SKIP_PRE_V117, reason="needs locally compiled or v117+ Chromium binary")
def test_batch2_fonts_generic_families_distinct_and_document_fonts_check_spec():
    """C1 & C2: Generic serif/sans-serif/monospace stay distinct on cross-OS; document.fonts.check matches W3C spec."""
    binary, _, caps = probe_capabilities(default_binary())
    assert FONT_FILTER_CAPABILITY in caps

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=["--moltskin-font-filter=windows"],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>font batch2</body></html>")
            res = page.evaluate(
                """() => {
                  const ctx = document.createElement('canvas').getContext('2d');
                  const sample = 'mmmmmmmmmmlli 0123456789 WM';
                  const measure = f => { ctx.font = '24px ' + f; return ctx.measureText(sample).width; };
                  return {
                    serif: measure('serif'),
                    sans: measure('sans-serif'),
                    mono: measure('monospace'),
                    arial: measure('Arial, monospace'),
                    timesNewRoman: measure('"Times New Roman", monospace'),
                    courierNew: measure('"Courier New", serif'),
                    blinkMac: measure('BlinkMacSystemFont, monospace'),
                    nonExistentCheck: document.fonts.check('12px "__moltskin_nonexistent_probe__"'),
                    helveticaCheck: document.fonts.check('12px "Helvetica"'),
                    helveticaWidth: measure('"Helvetica", monospace'),
                  };
                }"""
            )
        finally:
            browser.close()

    # Generic families must NOT collapse onto Times
    assert res["sans"] != res["mono"], res
    assert res["serif"] != res["mono"], res
    assert res["sans"] != res["serif"], res
    # Blocked fonts still fall back identically to monospace
    assert res["helveticaWidth"] == res["mono"], res
    if sys.platform == "darwin":
        assert res["blinkMac"] == res["mono"], res
    # W3C spec: document.fonts.check() returns true for unknown / non-matching fonts (no 1-line detector)
    assert res["nonExistentCheck"] is True
    assert res["helveticaCheck"] is True


@pytest.mark.skipif(_SKIP_PRE_V117, reason="needs locally compiled or v117+ Chromium binary")
def test_batch2_speech_19_locales_android_en_gb_and_cross_os_linux():
    """B2 & #3: SpeechSynthesis supports ko-KR/es-ES/zh-TW, fixes Android en-GB default, and hides host voices on cross-OS Linux."""
    binary, _, caps = probe_capabilities(default_binary())
    assert SPEECH_VOICES_CAPABILITY in caps

    def _voices(args: list[str]) -> list[dict]:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=str(binary), headless=True, args=args)
            try:
                page = browser.new_page()
                page.set_content("<html><body>speech batch2</body></html>")
                return page.evaluate(
                    """async () => {
                      // First call triggers async mojom voice list initialization.
                      let list = speechSynthesis.getVoices();
                      if (!list.length) {
                        await new Promise(resolve => {
                          let done = false;
                          const finish = () => { if (!done) { done = true; resolve(); } };
                          speechSynthesis.onvoiceschanged = finish;
                          const deadline = Date.now() + 800;
                          const poll = () => {
                            if (speechSynthesis.getVoices().length || Date.now() >= deadline) {
                              finish();
                            } else {
                              setTimeout(poll, 40);
                            }
                          };
                          poll();
                        });
                        list = speechSynthesis.getVoices();
                      }
                      return list.map(v => ({
                        name: v.name, lang: v.lang, def: v.default
                      }));
                    }"""
                )
            finally:
                browser.close()

    # Windows ko-KR (previously fell through to macOS host voices!)
    win_ko = _voices(["--moltskin-platform=windows:15.0.0:x86_64", "--moltskin-speech-voices=ko-KR"])
    assert len(win_ko) >= 1
    assert all("Microsoft" in v["name"] for v in win_ko), win_ko
    assert win_ko[0]["lang"] == "ko-KR" and win_ko[0]["def"] is True

    # Windows es-ES & zh-TW
    win_es = _voices(["--moltskin-platform=windows:15.0.0:x86_64", "--moltskin-speech-voices=es-ES"])
    assert win_es and all("Microsoft" in v["name"] for v in win_es) and win_es[0]["lang"] == "es-ES"

    # Android en-GB selects Google UK English Female (NOT Google US English!)
    and_gb = _voices(["--moltskin-platform=android:15.0.0:arm64:Pixel 9", "--moltskin-locale=en-GB"])
    defaults = [v for v in and_gb if v["def"]]
    assert len(defaults) == 1 and defaults[0]["lang"] == "en-GB", defaults

    # Cross-OS Linux on macOS/Windows host never leaks host Apple/Microsoft voices
    if sys.platform != "linux":
        linux_v = _voices(["--moltskin-platform=linux:6.8.0:x86_64", "--moltskin-locale=en-US"])
        assert linux_v == [], linux_v


@pytest.mark.skipif(_SKIP_PRE_V117, reason="needs locally compiled or v117+ Chromium binary")
def test_batch2_runtime_enable_stealth_console_clear_classlist_and_iframe_destroy():
    """D1: V8 RAII stealth closes console.clear(Error), classList.length getter, and iframe-destroy stack leak."""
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
            cdp_sess = page.context.new_cdp_session(page)
            cdp_sess.send("Runtime.enable")
            page.set_content("<html><body>cdp batch2</body></html>")
            res = page.evaluate(
                """() => {
                  let clearLeaked = 0;
                  let classListLeaked = 0;
                  const origPrepare = Error.prepareStackTrace;

                  // 1. console.clear(new Error()) must NOT trigger Error.prepareStackTrace
                  Error.prepareStackTrace = (err, sites) => { clearLeaked++; return 'LEAK'; };
                  try {
                    console.clear(new Error('clear-probe'));
                    console.log(new Error('log-probe'));
                  } finally {
                    Error.prepareStackTrace = origPrepare;
                  }

                  // 2. DOMTokenList.length getter must NOT trigger under Runtime.enable
                  const div = document.createElement('div');
                  Object.defineProperty(div.classList, 'length', {
                    get() { classListLeaked++; return 0; }
                  });
                  console.log(div.classList);

                  // 3. Destroying an iframe inside console.log toString() must NOT break new Error().stack!
                  const iframe = document.createElement('iframe');
                  document.body.appendChild(iframe);
                  try {
                    iframe.contentWindow.console.log([{
                      toString() { iframe.remove(); return 'gone'; }
                    }]);
                  } catch (_) {}

                  const e = new Error('still-works');
                  const stackOk = typeof e.stack === 'string' && e.stack.includes('still-works');
                  return { clearLeaked, classListLeaked, stackOk };
                }"""
            )
        finally:
            browser.close()

    assert res["clearLeaked"] == 0, res
    assert res["classListLeaked"] == 0, res
    assert res["stackOk"] is True, res


@pytest.mark.skipif(_SKIP_PRE_V117, reason="needs locally compiled or v117+ Chromium binary")
def test_batch2_ua_ch_linux_android_arm64_and_system_colors_and_touch():
    """B4, #15, #18, #19: Linux empty platformVersion, Android Mobile UA + model, ARM64 frozen UA, macOS maxTouchPoints=0, SelectedItem."""
    binary, _, caps = probe_capabilities(default_binary())
    assert PLATFORM_CAPABILITY in caps

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"<!doctype html><html><body>platform batch2</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"

    def _probe(args: list[str]) -> dict:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=str(binary), headless=True, args=args)
            try:
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded")
                return page.evaluate(
                    """async () => {
                      const hi = await navigator.userAgentData.getHighEntropyValues([
                        'architecture', 'bitness', 'model', 'platform', 'platformVersion'
                      ]);
                      const getColor = name => {
                        const s = document.createElement('span');
                        s.style.color = name;
                        document.body.appendChild(s);
                        const c = getComputedStyle(s).color;
                        s.remove();
                        return c;
                      };
                      return {
                        ua: navigator.userAgent,
                        platform: navigator.platform,
                        maxTouchPoints: navigator.maxTouchPoints,
                        hi,
                        selectedItem: getColor('SelectedItem'),
                        selectedItemText: getColor('SelectedItemText'),
                        activeText: getColor('ActiveText'),
                      };
                    }"""
                )
            finally:
                browser.close()

    try:
        lin_arm = _probe(["--moltskin-platform=linux:6.8.0:arm64"])
        assert lin_arm["platform"] == "Linux x86_64"
        assert "X11; Linux x86_64" in lin_arm["ua"]
        assert lin_arm["hi"]["platformVersion"] == ""
        assert lin_arm["hi"]["architecture"] == "arm"

        win_arm = _probe(["--moltskin-platform=windows:15.0.0:arm64"])
        assert "Windows NT 10.0; Win64; x64" in win_arm["ua"]
        assert win_arm["hi"]["architecture"] == "arm"
        assert win_arm["selectedItem"] == "rgb(0, 120, 215)"
        assert win_arm["selectedItemText"] == "rgb(255, 255, 255)"

        and_s24 = _probe(["--moltskin-platform=android:14.0.0:arm64:SM-S921B"])
        assert " Mobile " in and_s24["ua"]
        assert and_s24["hi"]["model"] == "SM-S921B"
        assert and_s24["activeText"] == "rgb(255, 0, 0)"
        assert and_s24["selectedItem"] == "rgb(25, 103, 210)"

        mac = _probe(["--moltskin-platform=macos:15.4.1:arm64"])
        assert mac["maxTouchPoints"] == 0
    finally:
        server.shutdown()
        server.server_close()
