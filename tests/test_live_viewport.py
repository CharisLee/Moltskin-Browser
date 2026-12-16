"""Tests for Moltskin embedded live viewport relay, API routes, and background launch."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import live_view, main
from moltskin.services.core.security import get_token

pytestmark = pytest.mark.usefixtures("data_dir")


def test_passive_viewer_grace_period_is_per_attachment(tmp_path, monkeypatch):
    from types import SimpleNamespace

    manager = live_view.LiveViewportManager()
    relay = SimpleNamespace(
        _ws_attach_pending=True, is_alive=True, has_ws_clients=False, snapshot_state=lambda: {},
    )
    monkeypatch.setattr(manager, "get_or_create", lambda *args, **kwargs: relay)
    monkeypatch.setattr(manager, "_ensure_ws_server", lambda: SimpleNamespace(port=1))
    waits = []

    def attach(delay):
        waits.append(delay)
        relay.has_ws_clients = True

    monkeypatch.setattr(live_view.time, "sleep", attach)
    manager.ensure_passive_ready("one", tmp_path)
    assert len(waits) == 1
    relay.has_ws_clients = False
    for _ in range(4):
        assert manager.ensure_passive_ready("one", tmp_path) is relay
    assert len(waits) == 1
    manager.create_ws_session("one", tmp_path, passive=True)
    manager.ensure_passive_ready("one", tmp_path)
    assert len(waits) == 2


def test_live_view_normalize_url():
    assert live_view._normalize_url("x.com") == "https://x.com"
    assert live_view._normalize_url("https://facebook.com") == "https://facebook.com"
    assert live_view._normalize_url("moltskin browser") == "https://www.google.com/search?q=moltskin browser"
    assert live_view._normalize_url("") == ""


def test_live_view_endpoints_and_ui_elements():
    with TestClient(main.app) as client:
        headers = {"Authorization": f"Bearer {get_token()}"}
        # HTML contains embedded live viewport dialog & loads modular live-view script
        html = client.get("/").text
        assert 'id="liveViewMask"' in html
        assert 'id="liveViewCanvas"' in html
        assert 'id="agentMonitorTakeoverBtn"' in html
        assert "/js/live-view.js" in html
        live_js_resp = client.get("/js/live-view.js")
        assert live_js_resp.status_code == 200
        assert "openLiveViewport" in live_js_resp.text

        # Create a profile (not running yet)
        created = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "LiveViewportTest", "engine": "chromium"},
        )
        assert created.status_code == 201
        pid = created.json()["data"]["id"]

        # Live input/control on stopped profile returns 409 NOT_RUNNING
        res_in = client.post(
            f"/api/v1/profiles/{pid}/live/input",
            headers=headers,
            json={"events": [{"kind": "insertText", "text": "hello"}]},
        )
        assert res_in.status_code == 409

        res_ctrl = client.post(
            f"/api/v1/profiles/{pid}/live/control",
            headers=headers,
            json={"action": "navigate", "url": "https://x.com"},
        )
        assert res_ctrl.status_code == 409

        # DELETE /live is idempotent even when no relay exists
        res_del = client.delete(f"/api/v1/profiles/{pid}/live", headers=headers)
        assert res_del.status_code == 200
        assert res_del.json()["data"]["stopped"] is True


def test_live_relay_mocked_dispatch_and_control(tmp_path, monkeypatch):

    dispatched: list[dict] = []
    controls: list[tuple[str, dict]] = []

    class _FakeRelay:
        target_id = "tab_1"
        is_alive = True

        def dispatch_events(self, events):
            dispatched.extend(events)
            return len(events)

        def control(self, action, payload=None):
            controls.append((action, dict(payload or {})))
            return {
                "target_id": "tab_1",
                "url": "https://x.com/home",
                "title": "Home / X",
                "tabs": [{"target_id": "tab_1", "title": "Home / X", "url": "https://x.com/home", "active": True}],
            }

        def close(self):
            self.is_alive = False

    with TestClient(main.app) as client:
        headers = {"Authorization": f"Bearer {get_token()}"}
        created = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "RelayMockTest", "engine": "chromium"},
        )
        pid = created.json()["data"]["id"]

        from moltskin.services.core import profile_helpers

        monkeypatch.setattr(profile_helpers, "_running_chromium_dir", lambda _pid: tmp_path)
        monkeypatch.setattr(live_view.live_manager, "get_or_create", lambda *_a, **_kw: _FakeRelay())

        r1 = client.post(
            f"/api/v1/profiles/{pid}/live/input",
            headers=headers,
            json={
                "events": [
                    {"kind": "mouse", "type": "mousePressed", "x": 120, "y": 240, "button": "left", "clickCount": 1},
                    {"kind": "insertText", "text": "测试输入123"},
                ]
            },
        )
        assert r1.status_code == 200
        assert r1.json()["data"]["sent"] == 2
        assert len(dispatched) == 2

        r2 = client.post(
            f"/api/v1/profiles/{pid}/live/control",
            headers=headers,
            json={"action": "navigate", "url": "x.com"},
        )
        assert r2.status_code == 200
        assert r2.json()["data"]["url"] == "https://x.com/home"
        assert controls[0][0] == "navigate"


def test_binding_proxy_sets_webrtc_policy_to_proxy():
    with TestClient(main.app) as client:
        headers = {"Authorization": f"Bearer {get_token()}"}
        px = client.post(
            "/api/v1/proxies",
            headers=headers,
            json={"name": "US Residential", "protocol": "http", "host": "127.0.0.1", "port": 18080},
        )
        assert px.status_code == 201
        proxy_id = px.json()["data"]["id"]

        # Create with proxy -> webrtc_policy defaults to "proxy"
        created = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "ProxyAutoWebRTC", "engine": "chromium", "proxy_id": proxy_id},
        )
        assert created.status_code == 201
        assert created.json()["data"]["webrtc_policy"] == "proxy"

        # Create without proxy -> stays "standard", then PATCH proxy_id -> auto-upgrades to "proxy"
        direct = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "DirectThenProxy", "engine": "chromium"},
        )
        assert direct.status_code == 201
        assert direct.json()["data"]["webrtc_policy"] == "standard"
        dp_id = direct.json()["data"]["id"]

        patched = client.patch(
            f"/api/v1/profiles/{dp_id}",
            headers=headers,
            json={"proxy_id": proxy_id},
        )
        assert patched.status_code == 200
        assert patched.json()["data"]["webrtc_policy"] == "proxy"


def test_live_ws_server_binary_frame_and_fifo_input(tmp_path, monkeypatch):
    from moltskin.services.core import cdp

    received_inputs: list[dict] = []

    class _MockRelay:
        is_alive = True
        target_id = "tab_main"

        def touch(self):
            pass

        def snapshot_state(self):
            return {
                "target_id": "tab_main",
                "url": "https://example.com",
                "title": "Example",
                "viewport": {"width": 960, "height": 720},
                "tabs": [{"target_id": "tab_main", "title": "Example", "url": "https://example.com", "active": True}],
            }

        def add_ws_client(self, client):
            self._client = client
            client.send_json({"type": "meta", **self.snapshot_state()})
            client.send_binary_frame({"seq": 1, "w": 960, "h": 720, "url": "https://example.com", "title": "Example"}, b"\xff\xd8\xff\xd9")

        def remove_ws_client(self, client):
            client.close()

        def dispatch_events(self, events):
            received_inputs.extend(events)
            return len(events)

        def control(self, action, payload=None):
            return self.snapshot_state()

        def close(self):
            self.is_alive = False

    mock_relay = _MockRelay()
    mgr = live_view.LiveViewportManager()
    monkeypatch.setattr(mgr, "get_or_create", lambda *_a, **_kw: mock_relay)
    mgr._relays["pf_ws_1"] = mock_relay

    sess = mgr.create_ws_session("pf_ws_1", tmp_path)
    assert sess["ws_url"].startswith("ws://127.0.0.1:")
    assert sess["viewport"] == {"width": 960, "height": 720}

    # Connect using _LoopbackWebSocket client to verify RFC 6455 handshake + binary frame + FIFO input
    host_port, ws_path = sess["ws_url"][5:].split("/", 1)
    port = int(host_port.split(":")[1])
    ws = cdp._LoopbackWebSocket(port, "/" + ws_path, timeout=5.0)
    try:
        # First frame is text JSON meta
        meta_msg = ws.recv_json()
        assert meta_msg["type"] == "meta"
        assert meta_msg["viewport"]["width"] == 960

        # Send strict FIFO mouse events over WebSocket
        ws.send_json({
            "type": "input",
            "events": [
                {"kind": "mouse", "type": "mouseMoved", "x": 100, "y": 200},
                {"kind": "mouse", "type": "mousePressed", "x": 100, "y": 200, "button": "left"},
                {"kind": "mouse", "type": "mouseReleased", "x": 100, "y": 200, "button": "left"},
            ],
        })
        import time as _t
        for _ in range(30):
            if len(received_inputs) >= 3:
                break
            _t.sleep(0.02)
        assert [e["type"] for e in received_inputs] == ["mouseMoved", "mousePressed", "mouseReleased"]
    finally:
        ws.close()
        mgr.stop("pf_ws_1")


def test_cdp_cursor_broadcast_over_live_ws(tmp_path, monkeypatch):
    from moltskin.services.core import cdp

    class _CursorRelay:
        is_alive = True
        target_id = "tab_cur"

        def __init__(self, pdir):
            self.profile_dir = pdir
            self._clients = []

        @property
        def has_ws_clients(self):
            return bool(self._clients)

        def touch(self):
            pass

        def snapshot_state(self):
            return {
                "target_id": "tab_cur",
                "url": "https://example.com",
                "title": "Example",
                "viewport": {"width": 1280, "height": 800},
                "tabs": [],
            }

        def add_ws_client(self, client):
            self._clients.append(client)
            client.send_json({"type": "meta", **self.snapshot_state()})

        def remove_ws_client(self, client):
            if client in self._clients:
                self._clients.remove(client)
            client.close()

        def broadcast_cursor(self, x, y, vw, vh, pressed=False):
            for c in list(self._clients):
                c.send_json({"type": "cursor", "x": round(x, 1), "y": round(y, 1), "vw": int(vw), "vh": int(vh), "pressed": bool(pressed)})

        def close(self):
            self.is_alive = False

    relay = _CursorRelay(tmp_path)
    mgr = live_view.LiveViewportManager()
    monkeypatch.setattr(mgr, "get_or_create", lambda *_a, **_kw: relay)
    mgr._relays["pf_cur_1"] = relay
    cdp.register_cursor_listener(mgr.on_cdp_cursor)

    sess = mgr.create_ws_session("pf_cur_1", tmp_path, passive=True)
    host_port, ws_path = sess["ws_url"][5:].split("/", 1)
    port = int(host_port.split(":")[1])
    ws = cdp._LoopbackWebSocket(port, "/" + ws_path, timeout=5.0)
    try:
        meta = ws.recv_json()
        assert meta["type"] == "meta"
        # stop_if_idle should NOT close relay while ws client is connected
        assert mgr.stop_if_idle("pf_cur_1") is False

        cdp._emit_cursor(tmp_path, 420.4, 315.8, 1280, 800, pressed=True)
        cur_msg = ws.recv_json()
        assert cur_msg == {
            "type": "cursor",
            "x": 420.4,
            "y": 315.8,
            "vw": 1280,
            "vh": 800,
            "pressed": True,
        }
    finally:
        ws.close()
        mgr.stop("pf_cur_1")


@pytest.mark.parametrize("passive_first", [False, True])
def test_shared_relay_only_closes_after_last_viewer(tmp_path, monkeypatch, passive_first):
    from types import SimpleNamespace
    from unittest.mock import Mock
    import threading

    class Relay(live_view.LiveViewportRelay):
        def __init__(self, *args, **kwargs):
            self._clients_lock = threading.Lock()
            self._ws_clients = set()
            self._frame_cond = threading.Condition()
            self._latest_frame = self._latest_jpeg = self._last_cursor = None
            self._viewport_w, self._viewport_h = 800, 600
            self._target_id = "local"
            self._closed = False
            self.control = Mock()

        @property
        def is_alive(self):
            return not self._closed

        def snapshot_state(self):
            return {"target_id": self.target_id}

        def close(self):
            self._closed = True

    manager = live_view.LiveViewportManager()
    monkeypatch.setattr(live_view, "LiveViewportRelay", Relay)
    monkeypatch.setattr(manager, "_ensure_ws_server", lambda: SimpleNamespace(port=1))
    viewers = [Mock(), Mock()]
    tokens = []
    for viewer, passive in zip(viewers, (passive_first, not passive_first)):
        session = manager.create_ws_session("profile", tmp_path, passive=passive, stage_width=1100, stage_height=720)
        tokens.append(session["ws_url"].rsplit("/", 1)[1])
        relay = manager.resolve_ws_token(tokens[-1])
        assert relay is manager.resolve_ws_token(tokens[0])
        relay.add_ws_client(viewer)
        viewer.send_json.assert_called_once_with({"type": "meta", "target_id": "local"})
    assert tokens[0] != tokens[1]
    if passive_first:
        relay.control.assert_called_once_with("fit_viewport", {"width": 1100, "height": 720})
    else:
        relay.control.assert_not_called()
    relay.remove_ws_client(viewers[0])
    assert not manager.stop_if_idle("profile")
    assert manager.get("profile") is relay
    viewers[1].close.assert_not_called()
    relay.remove_ws_client(viewers[1])
    assert manager.stop_if_idle("profile")
    assert not relay.is_alive
    assert all(manager.resolve_ws_token(token) is None for token in tokens)
