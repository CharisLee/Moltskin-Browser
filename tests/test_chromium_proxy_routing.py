"""Verify fixed proxy routing and failure through two real desktop profiles."""

import os
import socket
import time
from contextlib import ExitStack, contextmanager, suppress
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Error, sync_playwright

from moltskin.services.core import chromium, config, launcher, main
from moltskin.services.core.security import get_token


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextmanager
def serve(handler):
    connections = []

    class Server(ThreadingHTTPServer):
        def get_request(self):
            connection, peer = super().get_request()
            connections.append(connection)
            return connection, peer

    with Server(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
            # Chromium preconnects. Stopping accept() alone leaves those sockets serving requests.
            for connection in connections:
                with suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
                connection.close()


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs the installed Chromium")
def test_two_profiles_keep_their_proxy_and_fail_closed(data_dir, monkeypatch, disposable_chromium_keychain):
    class Origin(Handler):
        def do_GET(self):
            if self.path.partition("?")[0] != "/route":
                self.send_error(404)
                return
            self.reply(self.headers.get("X-Test-Route", "direct").encode())

    with ExitStack() as resources:
        origin = resources.enter_context(serve(Origin))
        url = f"http://route.test:{origin}/route"

        def proxy(marker):
            class Proxy(Handler):
                def do_GET(self):
                    if (marker == "B") != bool(self.headers.get("Proxy-Authorization")):
                        self.send_error(407)
                        return
                    if self.path.partition("?")[0] != url:
                        self.send_error(403)
                        return
                    conn = HTTPConnection("127.0.0.1", origin, timeout=5)
                    try:
                        conn.request("GET", "/route", headers={"X-Test-Route": marker})
                        self.reply(conn.getresponse().read())
                    finally:
                        conn.close()

            return serve(Proxy)

        proxy_a = resources.enter_context(ExitStack())
        ports = {"A": proxy_a.enter_context(proxy("A")), "B": resources.enter_context(proxy("B"))}
        api = resources.enter_context(TestClient(main.app, headers={"Authorization": "Bearer " + get_token()}))
        profiles = {}
        for name in ("direct", "A", "B"):
            settings = {"name": name, "engine": "chromium", "headless": True, "startup_page": "blank"}
            if name in ports:
                record = api.post("/api/v1/proxies", json={
                    "name": name, "host": "127.0.0.1", "port": ports[name], "protocol": "http",
                    **({"username": "fixture", "password": "test-only"} if name == "B" else {}),
                }).raise_for_status().json()["data"]
                settings["proxy_id"] = record["id"]
            profile = api.post("/api/v1/profiles", json=settings).raise_for_status().json()["data"]
            profiles[name] = profile["id"]

        prepare_launch = chromium.prepare_launch

        def local_test_launch(profile_dir, *args, **kwargs):
            argv, version = prepare_launch(profile_dir, *args, **kwargs)
            # The synthetic origin needs a name mapping only in the direct control.
            # Proxied clients must exercise the launcher's actual network policy.
            if profile_dir.name == profiles["direct"]:
                argv[1:1] = [
                    "--no-proxy-server", "--disable-background-networking",
                    "--host-resolver-rules=MAP route.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                ]
            return argv, version

        monkeypatch.setattr(chromium, "prepare_launch", local_test_launch)
        driver = resources.enter_context(sync_playwright())

        @contextmanager
        def page_for(name):
            ident = profiles[name]
            path = "/api/v1/profiles/" + ident
            port_file = config.profile_directory(ident) / "DevToolsActivePort"
            port_file.unlink(missing_ok=True)
            api.post(path + "/launch").raise_for_status()
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    lines = port_file.read_text().splitlines() if port_file.exists() else []
                    if len(lines) >= 2 and lines[0].isdigit():
                        break
                    time.sleep(0.05)
                else:
                    pytest.fail(f"{name} did not publish its test debugging port")
                browser = driver.chromium.connect_over_cdp(f"http://127.0.0.1:{lines[0]}")
                yield browser.contexts[0].new_page()
            finally:
                api.post(path + "/stop").raise_for_status()

        probes = count()

        def route(page):
            return page.goto(f"{url}?probe={next(probes)}", timeout=10000).text()

        with page_for("direct") as control, page_for("B") as b:
            assert route(control) == "direct"
            bridge = launcher._active_bridges[launcher.status(profiles["B"])["session_id"]]
            # Even a syntactically valid proxy request from another local
            # process must not spend this browser's upstream credentials.
            client = HTTPConnection("127.0.0.1", bridge.port, timeout=5)
            try:
                client.request("GET", url)
                assert client.getresponse().status == 403
            finally:
                client.close()
            with page_for("A") as a:
                assert route(a) == "A"
                assert route(b) == "B"
            with page_for("A") as restarted:
                assert route(restarted) == "A"
                proxy_a.close()
                with pytest.raises(Error, match="ERR_PROXY_CONNECTION_FAILED"):
                    pytest.fail("received body after the proxy stopped: " + repr(route(restarted)))
                assert route(control) == "direct"
                assert route(b) == "B"


@pytest.fixture
def local_preproxy(monkeypatch):
    """A loopback CONNECT responder simulates a SOCKS5 server without forwarding traffic."""
    seen = []

    class Relay(Handler):
        def do_CONNECT(self):
            if self.path != "gateway.test:1080" or self.headers.get("Proxy-Authorization"):
                self.send_error(403)
                return
            self.connection.settimeout(4)
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            read = self.rfile.read
            if read(1) != b"\x05":
                return
            methods = read(int.from_bytes(read(1), "big"))
            auth = None
            if 2 in methods:
                self.wfile.write(b"\x05\x02")
                if read(1) != b"\x01":
                    return
                auth = (read(int.from_bytes(read(1), "big")), read(int.from_bytes(read(1), "big")))
                self.wfile.write(b"\x01\x00")
            else:
                self.wfile.write(b"\x05\x00")
            if read(4) != b"\x05\x01\x00\x03":
                return
            host = read(int.from_bytes(read(1), "big"))
            port = int.from_bytes(read(2), "big")
            if host != b"probe.test" or port != 80:
                return
            self.wfile.write(b"\x05\x00\x00\x01" + bytes(6))
            if self.rfile.readline(1024).startswith(b"GET /ip "):
                seen.append(auth)
                self.reply(b"192.0.2.42")

    with serve(Relay) as port:
        monkeypatch.setenv("MOLTSKIN_SOCKS5_PREPROXY_PORT", str(port))
        yield seen


def test_socks5_check_through_local_http_proxy(data_dir, monkeypatch, local_preproxy):
    from moltskin.services.core import proxy_checker

    monkeypatch.setitem(proxy_checker.PROBE_CHANNELS, "ipify", ("http://probe.test/ip",))
    with TestClient(main.app, headers={"Authorization": "Bearer " + get_token()}) as api:
        payload = {"protocol": "socks5", "host": "gateway.test", "port": 1080,
                   "username": "fixt@ure", "password": "test:/%+", "channel": "ipify"}
        result = api.post("/api/v1/proxies/test", json=payload).raise_for_status().json()["data"]
        assert result["exit_ip"] == "192.0.2.42", result["error"]
        assert local_preproxy == [(b"fixt@ure", b"test:/%+")]


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs installed Chromium")
def test_socks5_launch_through_local_http_proxy(data_dir, disposable_chromium_keychain, local_preproxy):
    from moltskin.services.core import cdp

    with TestClient(main.app, headers={"Authorization": "Bearer " + get_token()}) as api:
        proxy = api.post("/api/v1/proxies", json={
            "name": "test relay", "protocol": "socks5", "host": "gateway.test", "port": 1080,
        }).raise_for_status().json()["data"]
        profile = api.post("/api/v1/profiles", json={
            "name": "test profile", "headless": True, "startup_page": "blank", "proxy_id": proxy["id"],
        }).raise_for_status().json()["data"]
        path = "/api/v1/profiles/" + profile["id"]
        api.post(path + "/launch").raise_for_status()
        try:
            port, _ = cdp.read_devtools_endpoint(config.profile_directory(profile["id"]), timeout=15)
            with sync_playwright() as pw:
                browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                page = browser.contexts[0].new_page()
                assert page.goto("http://probe.test/ip", timeout=10000).text() == "192.0.2.42"
                assert local_preproxy == [None]
        finally:
            api.post(path + "/stop").raise_for_status()


def test_ai_quota_probe_uses_bound_socks5_route(monkeypatch, local_preproxy):
    from moltskin.plugins.ai_accounts import providers, quota_probes

    monkeypatch.setattr(quota_probes, "read_profile_cookies_for_provider", lambda *_: [
        {"name": "c_user", "value": "fixture", "domain": ".muse.ai", "path": "/"},
    ])

    def probe(client, _cookie_header, result):
        result.quota_text = client.get("http://probe.test/ip").raise_for_status().text
        return True

    monkeypatch.setattr(quota_probes, "_probe_muse_http", probe)
    result = quota_probes.probe_account(
        {"proxy_id": "fixture"},
        {"protocol": "socks5", "host": "gateway.test", "port": 1080},
        providers.BUILTIN_PROVIDER_MAP["muse"],
    )
    assert local_preproxy == [None]
    assert result.quota_text == "192.0.2.42"


def test_ai_quota_probe_uses_system_proxy_relay_without_env_var(data_dir, monkeypatch):
    from moltskin.plugins.ai_accounts import providers, quota_probes
    from moltskin.services.core import db, proxy_checker

    db.init_db()
    db.set_setting("proxy_relay_mode", "always")
    monkeypatch.delenv("MOLTSKIN_SOCKS5_PREPROXY_PORT", raising=False)

    seen = []

    class Relay(Handler):
        def do_CONNECT(self):
            if self.path != "gateway.test:1080":
                self.send_error(403)
                return
            self.connection.settimeout(4)
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            read = self.rfile.read
            if read(1) != b"\x05":
                return
            _ = read(int.from_bytes(read(1), "big"))
            self.wfile.write(b"\x05\x00")
            if read(4) != b"\x05\x01\x00\x03":
                return
            host = read(int.from_bytes(read(1), "big"))
            port = int.from_bytes(read(2), "big")
            if host != b"probe.test" or port != 80:
                return
            self.wfile.write(b"\x05\x00\x00\x01" + bytes(6))
            if self.rfile.readline(1024).startswith(b"GET /ip "):
                seen.append("sys-relay")
                self.reply(b"198.51.100.88")

    with serve(Relay) as port:
        monkeypatch.setattr(proxy_checker, "_system_proxy_url", lambda: f"http://127.0.0.1:{port}")
        monkeypatch.setattr(quota_probes, "read_profile_cookies_for_provider", lambda *_: [
            {"name": "c_user", "value": "fixture", "domain": ".muse.ai", "path": "/"},
        ])
        monkeypatch.setattr(
            quota_probes,
            "_probe_muse_http",
            lambda client, _ck, result: (
                setattr(result, "quota_text", client.get("http://probe.test/ip").raise_for_status().text) or True
            ),
        )
        result = quota_probes.probe_account(
            {"proxy_id": "fixture"},
            {"protocol": "socks5", "host": "gateway.test", "port": 1080},
            providers.BUILTIN_PROVIDER_MAP["muse"],
        )
    assert seen == ["sys-relay"]
    assert result.quota_text == "198.51.100.88"
