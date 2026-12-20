"""Stealth CDP page-level control, behavioral biometrics, and MCP integration tests."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import math
import os
import random
import threading
from typing import Any

from fastapi.testclient import TestClient
from mcp.server.mcpserver import Image
import pytest

from chromium.native import CDP_STEALTH_CAPABILITY, default_binary, probe_capabilities
from moltskin.client import MoltskinClient
from moltskin.services.core import cdp, humanize, mcp_server


def test_mcp_exposes_complete_agent_toolset():
    tools = mcp_server.mcp._tool_manager.list_tools()
    tool_names = {tool.name for tool in tools}
    assert len(tool_names) == 64
    expected = {
        # Profile lifecycle & state
        "get_default_browser",
        "list_profiles",
        "get_profile",
        "create_profile",
        "update_profile",
        "trash_profile",
        "launch_profile",
        "stop_profile",
        "profile_status",
        "verify_profile",
        "run_self_test",
        "reset_fingerprint",
        "sync_profile_state",
        # Smart proxy & host network
        "parse_proxy_text",
        "test_proxy",
        "get_direct_ip",
        "assign_profile_proxy",
        "align_profile_proxy",
        "list_proxies",
        "create_proxy",
        "check_proxy",
        # Stealth & behavioral-biometrics page automation
        "list_pages",
        "new_page",
        "close_page",
        "navigate_page",
        "navigate_history",
        "wait_for_page",
        "snapshot_page",
        "move_mouse",
        "click_page",
        "hover_page",
        "drag_page",
        "scroll_page",
        "fill_page",
        "press_key",
        "evaluate_page",
        "screenshot_page",
        # Social media 2FA, biometric autofill, Synchronizer, Bookmarks & Cookie Robot
        "get_profile_totp",
        "autofill_profile_login",
        "paste_as_human",
        "arrange_windows",
        "broadcast_windows",
        "warmup_profile",
        "manage_bookmarks",
        # Social media asset vault, file upload & calendar scheduling for Claude Code / Codex
        "upload_file_to_page",
        "stage_social_media",
        "schedule_social_post",
        "batch_schedule_social_posts",
        "list_social_calendar",
        "run_social_calendar_task",
    }
    assert expected <= tool_names


def test_humanize_trajectory_curvature_velocity_and_hitbox_biometrics():
    rng = random.Random(42)

    # 1. Trajectory curvature (non-collinear wrist arc) + exact target landing + Fitts's Law scaling
    short_path = humanize.generate_mouse_trajectory((100, 100), (160, 130), rng=rng)
    long_path = humanize.generate_mouse_trajectory((80, 90), (880, 540), allow_overshoot=False, rng=rng)
    assert len(long_path) >= 12
    assert (long_path[-1].x, long_path[-1].y) == (880.0, 540.0)
    short_dur = sum(s.dt for s in short_path)
    long_dur = sum(s.dt for s in long_path)
    assert long_dur > short_dur * 1.4

    # Verify path is genuinely curved (max perpendicular deviation from straight chord > 8px)
    x0, y0 = 80.0, 90.0
    dx, dy = 800.0, 450.0
    chord_len = math.hypot(dx, dy)
    max_perp = max(abs((s.x - x0) * dy - (s.y - y0) * dx) / chord_len for s in long_path[:-1])
    assert max_perp > 8.0

    # Verify minimum-jerk bell velocity (mid-trajectory step speeds exceed final homing step speed)
    step_speeds = []
    prev = (x0, y0)
    for s in long_path:
        step_speeds.append(math.hypot(s.x - prev[0], s.y - prev[1]) / max(s.dt, 1e-4))
        prev = (s.x, s.y)
    mid_peak = max(step_speeds[len(step_speeds) // 5 : 3 * len(step_speeds) // 5])
    assert mid_peak > step_speeds[-1] * 1.5

    # 2. Target hitbox avoids robotic dead-center and left-biases wide text inputs
    btn_pts = [humanize.sample_hitbox_point(200, 300, 160, 48, tag="button", rng=rng) for _ in range(30)]
    assert any((px, py) != (280.0, 324.0) for px, py in btn_pts)
    assert all(202.0 <= px <= 358.0 and 302.0 <= py <= 346.0 for px, py in btn_pts)

    inp_pts = [humanize.sample_hitbox_point(100, 200, 300, 40, tag="input", input_type="text", rng=rng) for _ in range(40)]
    avg_inp_x = sum(p[0] for p in inp_pts) / len(inp_pts)
    assert avg_inp_x < 240.0  # Biased left of dead-center (250.0)

    # 3. Inertial wheel momentum preserves exact total delta across multiple decaying frames
    wheel = humanize.generate_wheel_steps(0.0, 540.0, rng=rng)
    assert len(wheel) >= 6
    assert math.isclose(sum(w[1] for w in wheel), 540.0, abs_tol=0.2)

    # 4. Keystroke dynamics handles shifted punctuation + CJK IME bursts
    plan = humanize.generate_typing_plan("Hi_世界!", rng=rng)
    assert plan[0].kind == "key" and plan[0].shift is True and plan[0].code == "KeyH"
    assert any(step.kind == "ime" and "世" in step.text for step in plan)
    assert plan[-1].kind == "key" and plan[-1].shift is True and plan[-1].code == "Digit1"


def test_mcp_connection_autodiscovery_and_smart_proxy_tools(tmp_path, monkeypatch, data_dir):
    desktop_dir = tmp_path / "Moltskin-Desktop"
    desktop_dir.mkdir()
    (desktop_dir / "api.token").write_text("tok_desktop_secret_99\n", encoding="utf-8")
    (desktop_dir / "manager-port").write_text("18991\n", encoding="utf-8")

    monkeypatch.delenv("MOLTSKIN_API", raising=False)
    monkeypatch.delenv("MOLTSKIN_TOKEN", raising=False)
    monkeypatch.setenv("MOLTSKIN_DATA_DIR", str(desktop_dir))
    assert mcp_server._resolve_connection() == ("http://127.0.0.1:18991", "tok_desktop_secret_99")

    monkeypatch.setenv("MOLTSKIN_DATA_DIR", str(data_dir))
    from moltskin.services.core import main
    from moltskin.services.core.security import get_token

    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        def _fake_request(method: str, path: str, **kwargs: Any) -> Any:
            res = client.request(method, f"/api/v1{path}", **kwargs)
            assert res.status_code < 400, res.text
            body = res.json()
            return body.get("data", body)

        monkeypatch.setattr(mcp_server, "_request", _fake_request)

        raw_curl = (
            '美国\n'
            'curl -U "user-mock01-ip-48.45.79.140:MockPass=922StaticISP" '
            '-x "isp.decodo.com:10001" "https://ip.decodo.com/json?provider=IPinfo"'
        )
        parsed = mcp_server.parse_proxy_text(raw_curl)
        assert parsed["host"] == "isp.decodo.com"
        assert parsed["port"] == 10001
        assert parsed["password"] == "MockPass=922StaticISP"
        assert parsed["channel"] == "decodo"

        prof = mcp_server.create_profile(
            "MCP US Store",
            os_family="windows",
            startup_urls=["https://ipinfo.io/json"],
        )
        pid = prof["id"]
        assert prof["startup_page"] == "custom"
        assert prof["startup_urls"] == ["https://ipinfo.io/json"]

        assigned = mcp_server.assign_profile_proxy(
            pid,
            mode="custom",
            proxy_text=raw_curl,
            auto_check=False,
        )
        bound_proxy_id = assigned["profile"]["proxy"]["id"]
        assert bound_proxy_id.startswith("px_")
        proxies = mcp_server.list_proxies()
        assert any(px["id"] == bound_proxy_id and px["host"] == "isp.decodo.com" for px in proxies)

        updated = mcp_server.update_profile(pid, remark="Managed via Claude/Codex MCP")
        assert updated["remark"] == "Managed via Claude/Codex MCP"

        direct = mcp_server.assign_profile_proxy(pid, mode="direct", auto_check=False)
        assert direct["profile"]["proxy"] is None

        trashed = mcp_server.trash_profile(pid)
        assert trashed["id"] == pid


def test_snapshot_clients_forward_cursor_and_labels_to_same_tab(data_dir, monkeypatch):
    from moltskin.services.core import main
    from moltskin.services.core.security import get_token

    def snapshot(directory, *, target_id, max_elements, include_text, text_offset, requested_fields, scope):
        assert directory == data_dir
        assert scope == expected_scope
        assert target_id == "tab-2"
        assert text_offset == 4000
        assert requested_fields == ["Field A"]
        return {"text": "continued", "next_text_offset": None}

    from moltskin.services.core import profile_helpers

    monkeypatch.setattr(profile_helpers, "_running_chromium_dir", lambda profile_id: data_dir)
    monkeypatch.setattr(cdp, "snapshot", snapshot)
    token = get_token()
    with TestClient(main.app, headers={"Authorization": f"Bearer {token}"}) as client:
        def request(method, path, **kwargs):
            return client.request(method, f"/api/v1{path}", **kwargs).raise_for_status().json()["data"]

        monkeypatch.setattr(mcp_server, "_request", request)
        with MoltskinClient(base_url="http://testserver", token=token) as sdk:
            monkeypatch.setattr(sdk, "_request", request)
            for expected_scope in ("all", "viewport"):
                for read in (sdk.snapshot, mcp_server.snapshot_page):
                    result = read("example", target_id="tab-2", text_offset=4000,
                                  requested_fields=["Field A"], scope=expected_scope)
                    assert result == {"text": "continued", "next_text_offset": None}


def test_page_endpoints_reject_stopped_or_unsupported_engine_profiles(data_dir):
    from moltskin.services.core import main
    from moltskin.services.core.security import get_token

    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        res_unsupported = client.post(
            "/api/v1/profiles", json={"name": "Unsupported", "engine": "camoufox"}
        )
        assert res_unsupported.status_code == 422

        chrome = client.post(
            "/api/v1/profiles", json={"name": "Chrome Stopped", "engine": "chromium"}
        ).raise_for_status().json()["data"]
        res_stopped = client.post(
            f"/api/v1/profiles/{chrome['id']}/pages/navigate",
            json={"url": "https://example.com"},
        )
        assert res_stopped.status_code == 409
        assert res_stopped.json()["error"]["code"] == "NOT_RUNNING"


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs the installed Chromium build")
def test_viewport_limits_before_cap_and_wait_states(tmp_path):
    from moltskin._platforms import current
    from playwright.sync_api import sync_playwright

    binary = current.resolve_chromium_binary(default_binary())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch_persistent_context(
            str(tmp_path), executable_path=str(binary), args=["--remote-debugging-port=0"],
        )
        try:
            page = browser.pages[0]
            page.set_content("""
                <button>Top</button><div style="height:3000px"></div>
                <button style="position:absolute;left:3000px">Outside</button>
                <iframe srcdoc="<button>In frame</button><div style='height:900px'></div><button>Clipped</button>">
                </iframe>
                <div id="later" hidden>Loading</div>
            """)
            page.frame_locator("iframe").get_by_text("In frame").wait_for()
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            assert cdp.snapshot(tmp_path, max_elements=1)["elements"][0]["label"] == "Top"
            view = cdp.snapshot(tmp_path, max_elements=1, scope="viewport")
            assert view["scope"] == "viewport"
            assert [el["label"] for el in view["elements"]] == ["In frame"]
            assert len(cdp.snapshot(tmp_path, scope="viewport")["elements"]) == 1
            assert cdp.wait_for(tmp_path, selector="#later", state="attached")["matched"]
            assert cdp.wait_for(tmp_path, selector="#later", state="hidden")["matched"]
            page.evaluate("""() => setTimeout(() => {
                const el = document.querySelector('#later');
                el.hidden = false;
                el.textContent = 'Ready';
            }, 150)""")
            assert cdp.wait_for(tmp_path, selector="#later", text="Ready", timeout=1)["matched"]
            with pytest.raises(cdp.CDPError) as missed:
                cdp.wait_for(tmp_path, selector="#absent", timeout=0.12)
            assert missed.value.code == "WAIT_TIMEOUT"
        finally:
            browser.close()


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs the installed Chromium build")
def test_fast_click_preserves_mouse_order_and_selection_events(tmp_path):
    from moltskin._platforms import current
    from playwright.sync_api import sync_playwright

    binary = current.resolve_chromium_binary(default_binary())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch_persistent_context(
            str(tmp_path), executable_path=str(binary), args=["--remote-debugging-port=0"],
        )
        try:
            page = browser.pages[0]
            page.set_content("""
                <button id="save">Save</button>
                <select id="country"><option>DE</option><option>SG</option></select>
                <button id="blocked" onmouseover="alert('stop')">Do not press</button>
                <script>
                  window.seen = [];
                  for (const ev of ['mousemove', 'mousedown', 'mouseup', 'click', 'input', 'change']) {
                    document.addEventListener(ev, e => {
                      if (e.target.id) seen.push(e.target.id + ':' + e.type);
                    });
                  }
                </script>
            """)
            for value in ("SG", "DE", "SG"):
                cdp.click(tmp_path, "#save", humanize_input=False)
                assert cdp.fill(tmp_path, "#country", value, humanize_input=False)["verified"]
            assert page.evaluate("window.seen") == [
                "save:mousemove", "save:mousedown", "save:mouseup", "save:click",
                "country:mousemove", "country:input", "country:change",
            ] * 3
            # An alert on pointer entry must stop the action before mousedown.
            with pytest.raises(cdp.CDPError) as unexpected:
                cdp.click(tmp_path, "#blocked", humanize_input=False)
            assert unexpected.value.code == "UNEXPECTED_DIALOG"
            assert "blocked:mousedown" not in page.evaluate("window.seen")
        finally:
            browser.close()


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs the installed Chromium build")
def test_snapshot_reindexes_mixed_siblings_after_reorder(tmp_path):
    from moltskin._platforms import current
    from playwright.sync_api import sync_playwright

    binary = current.resolve_chromium_binary(default_binary())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch_persistent_context(
            str(tmp_path), executable_path=str(binary), args=["--remote-debugging-port=0"],
        )
        try:
            page = browser.pages[0]
            page.set_content("<main><button>First</button><span>spacer</span><button>Second</button></main>")
            for first, second in [("First", "Second"), ("Second", "First")]:
                elements = cdp.snapshot(tmp_path)["elements"]
                assert [el["label"] for el in elements] == [first, second]
                for index, el in enumerate(elements, start=1):
                    assert el["selector"].endswith(f"button:nth-of-type({index})")
                    assert page.locator(el["selector"]).inner_text() == el["label"]
                if first == "First":
                    page.evaluate("const main = document.querySelector('main'); main.prepend(main.lastElementChild)")
        finally:
            browser.close()


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
def test_native_build_reports_cdp_stealth_and_windows_debug_shaders_hlsl():
    from playwright.sync_api import sync_playwright

    binary, _, capabilities = probe_capabilities(default_binary())
    assert CDP_STEALTH_CAPABILITY in capabilities

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=["--moltskin-hide-webdriver", "--moltskin-webgl-profile=windows"],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>shader test</body></html>")
            info = page.evaluate(
                """() => {
                  const canvas = document.createElement('canvas');
                  const gl = canvas.getContext('webgl2');
                  const ext = gl.getExtension('WEBGL_debug_shaders');
                  const vs1 = gl.createShader(gl.VERTEX_SHADER);
                  gl.shaderSource(vs1, `#version 300 es
                    uniform float u_probeAlpha;
                    uniform float u_deadUnused;
                    in vec3 a_customPos;
                    out vec2 v_texCoord;
                    void main() {
                      v_texCoord = a_customPos.xy * u_probeAlpha;
                      gl_Position = vec4(a_customPos, 1.0);
                    }`);
                  gl.compileShader(vs1);
                  const vs2 = gl.createShader(gl.VERTEX_SHADER);
                  gl.shaderSource(vs2, `#version 300 es
                    uniform mat4 u_viewProjMatrix;
                    void main() {
                      gl_Position = u_viewProjMatrix * vec4(1.0);
                    }`);
                  gl.compileShader(vs2);
                  return {
                    webdriver: navigator.webdriver,
                    hlsl1: ext ? ext.getTranslatedShaderSource(vs1) : '',
                    hlsl2: ext ? ext.getTranslatedShaderSource(vs2) : '',
                  };
                }"""
            )
            assert info["webdriver"] is False
            assert "metal_stdlib" not in info["hlsl1"]
            assert "cbuffer DriverConstants" in info["hlsl1"]
            assert "SV_Position" in info["hlsl1"]
            assert "_u_probeAlpha" in info["hlsl1"]
            assert "_a_customPos" in info["hlsl1"]
            assert "u_deadUnused" not in info["hlsl1"]
            assert "_u_viewProjMatrix" in info["hlsl2"]
            assert info["hlsl1"] != info["hlsl2"]
        finally:
            browser.close()


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
def test_stealth_page_control_defeats_cdp_traps_and_drives_biometric_ui(data_dir, monkeypatch):
    from moltskin.services.core import main
    from moltskin.services.core.security import get_token

    probe_capabilities(default_binary())

    html_index = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Stealth Trap & Biometrics</title>
  <style>
    body { min-height: 2600px; margin: 0; padding: 24px; font-family: sans-serif; }
    #hoverMenu { padding: 14px 24px; border: 1px solid #ccc; display: inline-block; margin-bottom: 16px; }
    #dragChip { width: 90px; height: 38px; background: #dbeafe; display: inline-flex; align-items: center; justify-content: center; margin-right: 40px; }
    #dropZone { width: 120px; height: 48px; border: 2px dashed #64748b; display: inline-flex; align-items: center; justify-content: center; }
    #userInput { width: 220px; height: 34px; }
    #actionBtn { width: 150px; height: 44px; }
  </style>
</head>
<body>
  <h1>Stealth Verification</h1>
  <div id="hoverMenu">Hover Menu Trigger</div>
  <div id="asyncMount"></div>
  <div style="margin: 12px 0;">
    <div id="dragChip">Drag Me</div>
    <div id="dropZone">Drop Here</div>
  </div>
  <form id="loginForm" onsubmit="event.preventDefault(); window.__submitted = true;">
    <input id="userInput" name="username" placeholder="Enter handle" value="old_value">
    <input id="secretPwd" type="password" value="top_secret_123">
    <select id="roleSelect"><option value="viewer">Viewer</option><option value="admin">Admin</option></select>
    <button id="actionBtn" type="button">Verify Action</button>
  </form>
  <div id="resultBox">idle</div>
  <script>
    window.__moves = [];
    window.__dragMoves = 0;
    window.__wheelEvents = [];
    window.__inputEvents = [];
    window.__keyDwells = [];
    window.__downMap = {};
    window.__clickTrusted = null;
    window.__hoverTrusted = null;
    window.__pressHoldMs = 0;
    window.__btnDownAt = 0;
    window.__dragCompleted = false;

    document.addEventListener('mousemove', (ev) => {
      window.__moves.push({ x: ev.clientX, y: ev.clientY, mx: ev.movementX, my: ev.movementY, trusted: ev.isTrusted, buttons: ev.buttons });
      if (ev.buttons === 1) window.__dragMoves += 1;
    });

    document.addEventListener('wheel', (ev) => {
      window.__wheelEvents.push({ dy: ev.deltaY, trusted: ev.isTrusted });
    }, { passive: true });

    document.getElementById('userInput').addEventListener('input', (ev) => {
      window.__inputEvents.push({ trusted: ev.isTrusted, inputType: ev.inputType });
    });
    document.getElementById('userInput').addEventListener('keydown', (ev) => {
      window.__downMap[ev.code] = performance.now();
    });
    document.getElementById('userInput').addEventListener('keyup', (ev) => {
      if (window.__downMap[ev.code]) {
        window.__keyDwells.push(performance.now() - window.__downMap[ev.code]);
      }
    });

    document.getElementById('hoverMenu').addEventListener('mousemove', (ev) => {
      if (window.__hoverTrusted === null) {
        window.__hoverTrusted = ev.isTrusted;
        setTimeout(() => {
          const badge = document.createElement('div');
          badge.id = 'asyncBadge';
          badge.textContent = 'Async Menu Ready';
          document.getElementById('asyncMount').appendChild(badge);
        }, 70);
      }
    });

    document.getElementById('dropZone').addEventListener('mouseup', (ev) => {
      if (ev.isTrusted && window.__dragMoves >= 4) {
        window.__dragCompleted = true;
      }
    });

    document.getElementById('actionBtn').addEventListener('mousedown', () => {
      window.__btnDownAt = performance.now();
    });
    document.getElementById('actionBtn').addEventListener('mouseup', () => {
      if (window.__btnDownAt) window.__pressHoldMs = performance.now() - window.__btnDownAt;
    });
    document.getElementById('actionBtn').addEventListener('click', (ev) => {
      window.__clickTrusted = ev.isTrusted;
      document.getElementById('resultBox').textContent =
        'clicked:' + document.getElementById('userInput').value + ':' + document.getElementById('roleSelect').value;
    });

    window.runAntiBotProbes = async () => {
      let trapped = [];
      const err = new Error('probe');
      Object.defineProperty(err, 'stack', { get() { trapped.push('error_stack'); return ''; } });
      console.debug(err);
      console.log(err);

      const div = document.createElement('div');
      Object.defineProperty(div, 'id', { get() { trapped.push('element_id'); return 'x'; } });
      console.debug(div);

      const row = {};
      Object.defineProperty(row, 'probeCol', { get() { trapped.push('console_table'); return 1; } });
      console.table([row]);

      const p = new Proxy({}, {
        get(t, k) {
          if (k !== Symbol.toPrimitive && k !== 'toString' && k !== 'valueOf' && k !== Symbol.toStringTag) {
            trapped.push('proxy_' + String(k));
          }
          return undefined;
        },
        ownKeys() { trapped.push('proxy_ownKeys'); return []; }
      });
      console.dir(p);

      const workerBlob = new Blob(
        ['postMessage({ truthy: Boolean(self.navigator.webdriver) });'],
        { type: 'application/javascript' }
      );
      const workerRes = await new Promise((resolve) => {
        const w = new Worker(URL.createObjectURL(workerBlob));
        w.onmessage = (e) => resolve(e.data);
      });

      return { webdriver: navigator.webdriver, workerWebdriver: workerRes.truthy, trapped };
    };
  </script>
</body>
</html>
""".encode("utf-8")

    html_second = b"<!doctype html><html><head><title>Second Page</title></head><body><h2>Page Two</h2></body></html>"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = html_second if self.path.startswith("/page2") else html_index
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header(
                "Set-Cookie",
                "live_login=captured_on_stop_888; Path=/; Max-Age=86400; HttpOnly; SameSite=Lax",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
            def _fake_request(method: str, path: str, **kwargs: Any) -> Any:
                res = client.request(method, f"/api/v1{path}", **kwargs)
                assert res.status_code < 400, res.text
                payload = res.json()
                return payload.get("data", payload)

            monkeypatch.setattr(mcp_server, "_request", _fake_request)

            profile = client.post(
                "/api/v1/profiles",
                json={
                    "name": "MCP Biometric Runner",
                    "engine": "chromium",
                    "headless": True,
                    "startup_page": "blank",
                },
            ).raise_for_status().json()["data"]
            pid = profile["id"]
            base = f"/api/v1/profiles/{pid}"

            client.post(f"{base}/launch").raise_for_status()
            try:
                nav = mcp_server.navigate_page(pid, f"http://127.0.0.1:{port}/", wait_until="load")
                assert nav["title"] == "Stealth Trap & Biometrics"

                # 1. Humanized hover + isolated-world wait (explicit human mode on localhost)
                hov = mcp_server.hover_page(pid, selector="#hoverMenu", input_mode="human", speed=1.8)
                assert hov["hovered"] is True
                assert hov["input_mode"] == "human"
                assert hov["trajectory_steps"] >= 5
                waited = mcp_server.wait_for_page(pid, selector="#asyncBadge", text="Async Menu Ready", timeout=5.0)
                assert waited["matched"] is True

                # 2. Humanized drag-and-drop (buttons=1 trajectory)
                dragged = mcp_server.drag_page(
                    pid, source_selector="#dragChip", target_selector="#dropZone", input_mode="human", speed=1.8
                )
                assert dragged["dragged"] is True
                assert dragged["trajectory_steps"] >= 8

                # 3. Inertial multi-frame momentum scroll
                scrolled = mcp_server.scroll_page(pid, delta_y=480, input_mode="human", speed=1.8)
                assert scrolled["scrolled"] is True
                assert scrolled["wheel_ticks"] >= 5
                assert scrolled["scroll_y"] > 0
                mcp_server.scroll_page(pid, delta_y=-480, input_mode="human", speed=2.0)

                # 4. Snapshot redacts password input
                snap = mcp_server.snapshot_page(pid)
                selectors = {el["selector"]: el for el in snap["elements"]}
                assert selectors["#secretPwd"]["value"] == "***"

                # 5. Humanized fill (trusted selectAll+Backspace clear + biometric keystrokes) & click
                filled = mcp_server.fill_page(
                    pid, selector="#userInput", value="Agent_01", clear=True, input_mode="human", speed=2.0
                )
                assert filled["keystrokes"] == len("Agent_01")
                mcp_server.fill_page(pid, selector="#roleSelect", value="admin", input_mode="human", speed=2.0)
                clicked = mcp_server.click_page(pid, selector="#actionBtn", input_mode="human", speed=1.8)
                assert clicked["clicked"] is True
                assert clicked["trajectory_steps"] >= 5

                # 5b. Default auto mode on localhost automatically selects fast direct input
                auto_hov = mcp_server.hover_page(pid, selector="#hoverMenu")
                assert auto_hov["input_mode"] == "fast"
                assert auto_hov["humanized"] is False
                assert auto_hov["trajectory_steps"] == 1

                # 6. Verify all anti-bot probes AND full behavioral biometrics telemetry!
                probe = client.post(
                    f"{base}/pages/evaluate",
                    json={
                        "expression": """(async () => ({
                          probes: await window.runAntiBotProbes(),
                          clickTrusted: window.__clickTrusted,
                          hoverTrusted: window.__hoverTrusted,
                          dragCompleted: window.__dragCompleted,
                          moveCount: window.__moves.length,
                          nonZeroMovement: window.__moves.some(m => m.mx !== 0 || m.my !== 0),
                          allMovesTrusted: window.__moves.every(m => m.trusted),
                          wheelCount: window.__wheelEvents.length,
                          allInputsTrusted: window.__inputEvents.length > 0 && window.__inputEvents.every(e => e.trusted),
                          keyDwellsCount: window.__keyDwells.length,
                          pressHoldMs: window.__pressHoldMs,
                          box: document.getElementById('resultBox').textContent
                        }))()""",
                        "await_promise": True,
                    },
                ).raise_for_status().json()["data"]["result"]

                assert probe["probes"] == {"webdriver": False, "workerWebdriver": False, "trapped": []}
                assert probe["clickTrusted"] is True
                assert probe["hoverTrusted"] is True
                assert probe["dragCompleted"] is True
                assert probe["moveCount"] >= 20
                assert probe["nonZeroMovement"] is True
                assert probe["allMovesTrusted"] is True
                assert probe["wheelCount"] >= 6
                assert probe["allInputsTrusted"] is True
                assert probe["keyDwellsCount"] >= 6
                assert probe["pressHoldMs"] >= 15
                assert probe["box"] == "clicked:Agent_01:admin"

                # 7. History navigation + native MCP Image screenshot
                mcp_server.navigate_page(pid, f"http://127.0.0.1:{port}/page2")
                assert mcp_server.navigate_history(pid, action="back")["navigated"] is True
                mcp_img = mcp_server.screenshot_page(pid)
                assert isinstance(mcp_img, Image)
                assert base64.b64decode(mcp_img.to_image_content().data).startswith(b"\x89PNG\r\n\x1a\n")

                # 8. Runtime.enable stays strictly forbidden
                with cdp.CDPBrowserSession(profile["user_data_dir"]) as raw_session:
                    with pytest.raises(cdp.CDPError) as exc_info:
                        raw_session.call("Runtime.enable")
                    assert exc_info.value.code == "CDP_FORBIDDEN_METHOD"
            finally:
                client.post(f"{base}/stop").raise_for_status()

            saved_cookies = client.get(f"{base}/cookies").raise_for_status().json()["data"]["cookies"]
            assert any(c["name"] == "live_login" and c["value"] == "captured_on_stop_888" for c in saved_cookies)
            assert MoltskinClient.drag_page is MoltskinClient.drag
    finally:
        srv.shutdown()
        srv.server_close()
