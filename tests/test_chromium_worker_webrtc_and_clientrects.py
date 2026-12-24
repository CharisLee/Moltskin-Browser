"""End-to-end verification for 0042:
- Window / DedicatedWorker / SharedWorker / ServiceWorker full fingerprint parity
- WebRTC virtual proxy srflx synthesis across onicecandidate, multi-m-line SDP, and getStats()
- Native float32 sub-pixel ClientRects & TextMetrics anti-correlation with integer CSS box preservation
- Mobile TLS-aligned preset resolution (mobile -> android)
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
from threading import Event, Thread
import time

import pytest
from playwright.sync_api import sync_playwright

from chromium import native as chromium_native
from moltskin.services.core import cdp, chromium, chromium_presets


def test_mobile_alias_prefers_tls_aligned_android_preset():
    assert chromium_presets.resolve_os_family("mobile") == "android"
    mobile_bundle = chromium_presets.generate_chromium_preset(
        "mobile", seed=11, proxy_country="US", proxy_timezone="America/New_York"
    )
    assert mobile_bundle["os_family"] == "android"
    assert mobile_bundle["tls_native_aligned"] is True
    assert mobile_bundle["chromium_platform"].startswith("android:")

    ios_bundle = chromium_presets.generate_chromium_preset(
        "ios", seed=11, proxy_country="US", proxy_timezone="America/New_York"
    )
    assert ios_bundle["os_family"] == "ios"
    assert ios_bundle["tls_native_aligned"] is False


def test_client_rects_noise_seed_domain_separation_and_launch_switch(tmp_path, monkeypatch):
    s_canvas = chromium.canvas_noise_seed("pf_demo")
    s_rects = chromium.client_rects_noise_seed("pf_demo")
    s_audio = chromium.audio_noise_seed("pf_demo")
    s_hw = chromium.hardware_seed("pf_demo")
    assert len({s_canvas, s_rects, s_audio, s_hw}) == 4
    assert s_rects == chromium.client_rects_noise_seed("pf_demo")
    assert s_rects != chromium.client_rects_noise_seed("pf_other")

    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda _ver: chromium_native.InstalledBuild(
            Path("/bin/echo"), "158.0.8127.88", chromium_native.DESKTOP_CAPABILITIES
        ),
    )
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _dir: False)
    args, _ = chromium.prepare_launch(
        tmp_path / "p_rects",
        "standard",
        True,
        canvas_noise_seed=s_canvas,
        client_rects_noise_seed=s_rects,
    )
    assert f"--moltskin-canvas-noise={s_canvas}" in args
    assert f"--moltskin-client-rects-noise={s_rects}" in args


_UNIFIED_WORKER_SCRIPT = """
async function collectContextFingerprint(kind) {
  const uachHigh = navigator.userAgentData
    ? await navigator.userAgentData.getHighEntropyValues([
        "architecture", "bitness", "fullVersionList",
        "model", "platform", "platformVersion", "uaFullVersion", "wow64",
      ])
    : null;
  const est = navigator.storage && navigator.storage.estimate
    ? await navigator.storage.estimate()
    : null;
  let gpu = null;
  if (navigator.gpu) {
    const adapter = await navigator.gpu.requestAdapter();
    if (adapter && adapter.info) {
      gpu = {
        vendor: adapter.info.vendor,
        architecture: adapter.info.architecture,
      };
    }
  }
  let webgl = null;
  let textWidth = null;
  let fontCheckHelvetica = null;
  let fontCheckArial = null;
  const fontSet = (typeof document !== "undefined" && document.fonts)
    ? document.fonts
    : (self.fonts || null);
  if (fontSet && fontSet.check) {
    fontCheckHelvetica = fontSet.check('14px "Helvetica"');
    fontCheckArial = fontSet.check('14px "Arial"');
  }
  if (typeof OffscreenCanvas !== "undefined") {
    const ocGl = new OffscreenCanvas(64, 32);
    const gl = ocGl.getContext("webgl2");
    if (gl) {
      const dbg = gl.getExtension("WEBGL_debug_renderer_info");
      webgl = {
        vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null,
        renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null,
        maxTextureSize: gl.getParameter(gl.MAX_TEXTURE_SIZE),
      };
    }
    const oc2d = new OffscreenCanvas(200, 40);
    const c2d = oc2d.getContext("2d");
    if (c2d && c2d.measureText) {
      c2d.font = '16px "Arial"';
      textWidth = c2d.measureText("Moltskin Worker Parity 0123456789").width;
    }
  }
  const conn = navigator.connection
    ? {
        effectiveType: navigator.connection.effectiveType,
        rtt: navigator.connection.rtt,
        downlink: navigator.connection.downlink,
        saveData: navigator.connection.saveData,
      }
    : null;
  const dtf = Intl.DateTimeFormat().resolvedOptions();
  return {
    kind,
    ua: navigator.userAgent,
    platform: navigator.platform,
    language: navigator.language,
    languages: Array.from(navigator.languages || []),
    hc: navigator.hardwareConcurrency,
    dm: navigator.deviceMemory,
    uachLow: navigator.userAgentData
      ? {
          brands: navigator.userAgentData.brands,
          mobile: navigator.userAgentData.mobile,
          platform: navigator.userAgentData.platform,
        }
      : null,
    uachHigh,
    intlLocale: dtf.locale,
    intlTimeZone: dtf.timeZone,
    tzOffset: new Date("2026-07-01T12:00:00Z").getTimezoneOffset(),
    quota: est ? est.quota : null,
    gpu,
    webgl,
    textWidth,
    fontCheckHelvetica,
    fontCheckArial,
    conn,
  };
}

self.onmessage = async () => {
  self.postMessage(await collectContextFingerprint("dedicated"));
};
self.onconnect = (event) => {
  const port = event.ports[0];
  port.onmessage = async () => {
    port.postMessage(await collectContextFingerprint("shared"));
  };
};
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("message", async (event) => {
  if (event.data === "probe" && event.ports && event.ports[0]) {
    event.ports[0].postMessage(await collectContextFingerprint("service"));
  }
});
"""

_PROBE_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body { margin: 0; padding: 16px; font-family: Arial, sans-serif; }
    #intBox { width: 120px; height: 40px; position: fixed; left: 10px; top: 10px; }
    #fracSpan { font-size: 17px; letter-spacing: 0.15px; }
    #wrapPara { width: 150px; font-size: 15px; line-height: 21.5px; margin: 0; }
  </style>
</head>
<body>
  <div id="intBox"></div>
  <div><span id="fracSpan">Subpixel Glyph Metrics Verification 12345</span></div>
  <p id="wrapPara">Multi-line paragraph range geometry must preserve exact union invariants across lines.</p>
</body>
</html>
"""


class _StealthProbeServer(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/worker.js"):
            body = _UNIFIED_WORKER_SCRIPT.encode("utf-8")
            ctype = "application/javascript; charset=utf-8"
        else:
            body = _PROBE_HTML.encode("utf-8")
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


def _launch_and_connect(binary: Path, user_data: Path, extra_args: list[str], url: str, tz: str) -> subprocess.Popen:
    env = dict(os.environ)
    tz_env = chromium.launch_environment(tz)
    if tz_env:
        env.update(tz_env)
    return subprocess.Popen(
        [
            str(binary),
            f"--user-data-dir={user_data}",
            "--no-first-run",
            "--no-default-browser-check",
            "--headless",
            "--remote-debugging-port=0",
            "--moltskin-hide-webdriver",
            *extra_args,
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def _wait_cdp_ws(user_data: Path, timeout: float = 12.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            dev_port, ws_path = cdp.read_devtools_endpoint(user_data)
            return f"ws://127.0.0.1:{dev_port}{ws_path}"
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    raise AssertionError("Timed out waiting for DevToolsActivePort")


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Moltskin Chromium build",
)
def test_worker_parity_webrtc_stats_and_client_rects_stealth():
    binary, version, capabilities = chromium_native.probe_capabilities(chromium_native.default_binary())
    assert chromium_native.CLIENT_RECTS_NOISE_CAPABILITY in capabilities
    assert chromium_native.WEBRTC_IP_CAPABILITY in capabilities

    http_server = ThreadingHTTPServer(("127.0.0.1", 0), _StealthProbeServer)
    http_port = http_server.server_address[1]
    Thread(target=http_server.serve_forever, daemon=True).start()

    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_sock.bind(("127.0.0.1", 0))
    udp_sock.settimeout(0.2)
    stun_port = udp_sock.getsockname()[1]
    leaked_udp: list[bytes] = []
    stop_udp = Event()

    def _watch_udp() -> None:
        while not stop_udp.is_set():
            try:
                pkt, _ = udp_sock.recvfrom(2048)
                leaked_udp.append(pkt)
            except TimeoutError:
                continue
            except OSError:
                break

    Thread(target=_watch_udp, daemon=True).start()
    origin = f"http://127.0.0.1:{http_port}"
    preset = chromium_presets.generate_chromium_preset(
        "windows",
        chromium_version=version,
        seed=77,
        proxy_country="DE",
        proxy_timezone="Europe/Berlin",
    )
    _, vendor, renderer = preset["chromium_webgl"].split("|", 2)

    def _collect_profile_probe(hw_seed: int, rects_seed: int) -> dict:
        with tempfile.TemporaryDirectory() as td:
            user_data = Path(td)
            proc = _launch_and_connect(
                binary,
                user_data,
                [
                    "--moltskin-brand=chrome",
                    f"--moltskin-brand-version={version.split('.', 1)[0]}.0.0.0",
                    f"--moltskin-brand-full-version={version}",
                    f"--user-agent={preset['chromium_user_agent']}",
                    f"--moltskin-platform={preset['chromium_platform']}",
                    "--accept-lang=de-DE,de",
                    "--moltskin-locale=de-DE",
                    "--moltskin-font-filter=windows",
                    "--moltskin-webgl-profile=windows",
                    f"--moltskin-webgl-vendor={vendor}",
                    f"--moltskin-webgl-renderer={renderer}",
                    "--moltskin-webgpu-vendor=intel",
                    "--moltskin-webgpu-architecture=gen-12lp",
                    "--moltskin-hardware-concurrency=12",
                    "--moltskin-device-memory=8",
                    f"--moltskin-hardware-seed={hw_seed}",
                    f"--moltskin-client-rects-noise={rects_seed}",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
                    "--moltskin-webrtc-public-ip=203.0.113.99",
                ],
                f"{origin}/",
                "Europe/Berlin",
            )
            try:
                ws_url = _wait_cdp_ws(user_data)
                with sync_playwright() as pw:
                    browser = pw.chromium.connect_over_cdp(ws_url)
                    page = browser.contexts[0].pages[0]
                    page.goto(f"{origin}/", wait_until="domcontentloaded")
                    return page.evaluate(
                        f"""async () => {{
                          {_UNIFIED_WORKER_SCRIPT.split("self.onmessage")[0]}
                          const win = await collectContextFingerprint("window");
                          win.webdriver = navigator.webdriver;
                          const canvas = document.createElement("canvas");
                          const ctx = canvas.getContext("2d");
                          ctx.font = '16px "Arial"';
                          const tm = ctx.measureText("Moltskin Worker Parity 0123456789");
                          win.canvasTextWidth = tm.width;
                          win.canvasEmptyWidth = ctx.measureText("").width;
                          win.canvasAlignConsistent = Math.fround(tm.width) === tm.width;

                          const dw = await new Promise((res, rej) => {{
                            const w = new Worker("/worker.js");
                            w.onmessage = e => res(e.data);
                            w.onerror = e => rej(e.message);
                            w.postMessage("go");
                          }});
                          const sh = await new Promise((res) => {{
                            const w = new SharedWorker("/worker.js");
                            w.port.onmessage = e => res(e.data);
                            w.port.start();
                            w.port.postMessage("go");
                          }});
                          const reg = await navigator.serviceWorker.register("/worker.js");
                          await navigator.serviceWorker.ready;
                          const swTarget = reg.active || reg.waiting || reg.installing;
                          const sw = await new Promise((res) => {{
                            const mc = new MessageChannel();
                            mc.port1.onmessage = e => res(e.data);
                            swTarget.postMessage("probe", [mc.port2]);
                          }});

                          // ClientRects & Range invariants
                          const intRect = document.getElementById("intBox").getBoundingClientRect();
                          const spanEl = document.getElementById("fracSpan");
                          const spanBbox = spanEl.getBoundingClientRect();
                          const spanRect0 = spanEl.getClientRects()[0];

                          const range = document.createRange();
                          range.selectNodeContents(document.getElementById("wrapPara"));
                          const rangeRects = Array.from(range.getClientRects()).map(r => ({{
                            x: r.x, y: r.y, width: r.width, height: r.height,
                            left: r.left, top: r.top, right: r.right, bottom: r.bottom,
                            froundW: Math.fround(r.width) === r.width,
                            froundH: Math.fround(r.height) === r.height,
                          }}));
                          const rangeBbox = range.getBoundingClientRect();

                          // WebRTC multi-m-line + getStats verification
                          const pc = new RTCPeerConnection({{
                            iceServers: [{{ urls: "stun:127.0.0.1:{stun_port}" }}],
                          }});
                          const events = [];
                          const done = new Promise(resolve => {{
                            pc.onicecandidate = e => {{
                              if (e.candidate) {{
                                events.push({{
                                  type: e.candidate.type,
                                  address: e.candidate.address,
                                  port: e.candidate.port,
                                  foundation: e.candidate.foundation,
                                  priority: e.candidate.priority,
                                  candidate: e.candidate.candidate,
                                  url: e.candidate.url,
                                }});
                              }} else {{
                                resolve();
                              }}
                            }};
                          }});
                          pc.createDataChannel("chat");
                          const offer = await pc.createOffer({{
                            offerToReceiveAudio: true,
                            offerToReceiveVideo: true,
                          }});
                          await pc.setLocalDescription(offer);
                          await done;
                          const localStats = [];
                          (await pc.getStats()).forEach(s => {{
                            if (s.type === "local-candidate") localStats.push(s);
                          }});
                          const sdpLines = pc.localDescription.sdp
                            .split("\\r\\n")
                            .filter(l => l.startsWith("c="));
                          pc.close();

                          return {{
                            win, dw, sh, sw,
                            rects: {{
                              intBox: {{ w: intRect.width, h: intRect.height, x: intRect.x, y: intRect.y }},
                              spanBbox: {{
                                x: spanBbox.x, y: spanBbox.y, w: spanBbox.width, h: spanBbox.height,
                                right: spanBbox.right, bottom: spanBbox.bottom,
                                froundW: Math.fround(spanBbox.width) === spanBbox.width,
                                matchesClientRect0: spanBbox.width === spanRect0.width && spanBbox.height === spanRect0.height,
                              }},
                              rangeRects,
                              rangeBbox: {{
                                x: rangeBbox.x, y: rangeBbox.y, w: rangeBbox.width, h: rangeBbox.height,
                                left: rangeBbox.left, top: rangeBbox.top, right: rangeBbox.right, bottom: rangeBbox.bottom,
                              }},
                            }},
                            webrtc: {{ events, localStats, sdpLines }},
                          }};
                        }}"""
                    )
            finally:
                proc.terminate()
                proc.wait(timeout=5)

    try:
        p1_first = _collect_profile_probe(hw_seed=111222333, rects_seed=444555666)
        p1_repeat = _collect_profile_probe(hw_seed=111222333, rects_seed=444555666)
        p2_other = _collect_profile_probe(hw_seed=999888777, rects_seed=777666555)
    finally:
        stop_udp.set()
        udp_sock.close()
        http_server.shutdown()
        http_server.server_close()

    # 1. Full parity across Window, DedicatedWorker, SharedWorker, and ServiceWorker
    win = p1_first["win"]
    assert win["webdriver"] is False
    assert win["language"] == "de-DE"
    assert win["languages"] == ["de-DE", "de"]
    assert win["intlLocale"] == "de-DE"
    assert win["intlTimeZone"] == "Europe/Berlin"
    assert win["hc"] == 12
    assert win["dm"] == 8
    assert win["conn"]["rtt"] >= 50
    assert win["conn"]["downlink"] > 0 and abs(win["conn"]["downlink"] - 1.6) > 1e-6
    assert win["fontCheckArial"] is True
    assert win["canvasEmptyWidth"] == 0
    assert win["canvasTextWidth"] == win["textWidth"]
    assert win["canvasAlignConsistent"] is True

    for worker_key in ("dw", "sh", "sw"):
        worker = p1_first[worker_key]
        for field in (
            "ua", "platform", "language", "languages", "hc", "dm",
            "uachLow", "uachHigh", "intlLocale", "intlTimeZone",
            "tzOffset", "quota", "gpu", "webgl", "textWidth", "conn",
        ):
            assert worker[field] == win[field], (worker_key, field, worker[field], win[field])
        if worker["fontCheckHelvetica"] is not None:
            assert worker["fontCheckHelvetica"] == win["fontCheckHelvetica"]
            assert worker["fontCheckArial"] is True

    # Cross-profile NetworkInformation & quota anti-correlation
    assert p1_first["win"]["conn"] == p1_repeat["win"]["conn"]
    assert (p1_first["win"]["conn"], p1_first["win"]["quota"]) != (
        p2_other["win"]["conn"], p2_other["win"]["quota"]
    )

    # 2. WebRTC multi-m-line SDP + RTCStatsReport + zero UDP leak
    assert leaked_udp == []
    wrtc = p1_first["webrtc"]
    assert [e["type"] for e in wrtc["events"]] == ["host", "srflx"]
    srflx_evt = wrtc["events"][1]
    assert srflx_evt["address"] == "203.0.113.99"
    assert wrtc["sdpLines"] == [
        "c=IN IP4 203.0.113.99",
        "c=IN IP4 203.0.113.99",
        "c=IN IP4 203.0.113.99",
    ]
    local_stats = wrtc["localStats"]
    for st in local_stats:
        assert st.get("address") not in ("0.0.0.0", "::"), st
        assert st.get("ip") not in ("0.0.0.0", "::"), st
    srflx_stats = [s for s in local_stats if s.get("candidateType") == "srflx"]
    assert len(srflx_stats) == 1
    assert srflx_stats[0]["address"] == "203.0.113.99"
    assert srflx_stats[0]["ip"] == "203.0.113.99"
    assert srflx_stats[0]["port"] == srflx_evt["port"]
    assert srflx_stats[0]["foundation"] == srflx_evt["foundation"]
    assert srflx_stats[0]["url"] == f"stun:127.0.0.1:{stun_port}"
    udp_host_stats = [
        s for s in local_stats if s.get("candidateType") == "host" and s.get("protocol") == "udp"
    ]
    assert len(udp_host_stats) == 1
    assert udp_host_stats[0]["address"] == ""
    assert udp_host_stats[0]["port"] == srflx_evt["port"]

    if chromium_native.WEBRTC_NATIVE_STATS_CAPABILITY in capabilities:
        for st in (udp_host_stats[0], srflx_stats[0]):
            assert re.fullmatch(r"I[0-9A-Za-z]{8}", st["id"]), st
            assert not st["id"].startswith(("Imh", "Ims")), st
            assert st.get("networkType") in ("ethernet", "wifi"), st
            assert st["priority"] not in (2122260223, 1686052607), st
        assert srflx_stats[0]["priority"] == srflx_evt["priority"]
        assert udp_host_stats[0]["priority"] == wrtc["events"][0]["priority"]
        for evt in wrtc["events"]:
            assert "network-cost 999" not in evt["candidate"], evt
            assert ("network-cost 10" in evt["candidate"] or "network-cost 50" in evt["candidate"]), evt
        other_srflx = [
            s for s in p2_other["webrtc"]["localStats"] if s.get("candidateType") == "srflx"
        ][0]
        assert other_srflx["id"] != srflx_stats[0]["id"]
        assert other_srflx["priority"] != srflx_stats[0]["priority"]

    # 3. ClientRects & TextMetrics invariants + determinism + cross-profile uniqueness
    r1 = p1_first["rects"]
    assert r1["intBox"] == {"w": 120, "h": 40, "x": 10, "y": 10}
    sb = r1["spanBbox"]
    assert sb["froundW"] is True
    assert sb["matchesClientRect0"] is True
    assert sb["right"] == sb["x"] + sb["w"]
    assert sb["bottom"] == sb["y"] + sb["h"]

    rr = r1["rangeRects"]
    assert len(rr) >= 2
    for item in rr:
        assert item["froundW"] is True and item["froundH"] is True
        assert item["right"] == item["x"] + item["width"]
        assert item["bottom"] == item["y"] + item["height"]
    rb = r1["rangeBbox"]
    assert rb["left"] == pytest.approx(min(x["left"] for x in rr), abs=1e-6)
    assert rb["top"] == pytest.approx(min(x["top"] for x in rr), abs=1e-6)
    assert rb["right"] == pytest.approx(max(x["right"] for x in rr), abs=1e-6)
    assert rb["bottom"] == pytest.approx(max(x["bottom"] for x in rr), abs=1e-6)

    # Deterministic within same profile, distinct across profiles
    assert p1_first["rects"] == p1_repeat["rects"]
    assert p1_first["win"]["textWidth"] == p1_repeat["win"]["textWidth"]
    assert p1_first["rects"]["spanBbox"]["w"] != p2_other["rects"]["spanBbox"]["w"]
    assert p1_first["win"]["textWidth"] != p2_other["win"]["textWidth"]
