"""The loopback bridge performs upstream proxy authentication over asyncio."""

import base64
from concurrent.futures import ThreadPoolExecutor
import socket
import threading

from moltskin.services.core.proxy_bridge import ProxyBridge


class FakeProxy:
    def __init__(self, *, response=b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"):
        self.response = response
        self.requests = []
        self.lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(128)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = client.recv(4096)
            if not chunk:
                client.close()
                return
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        line = head.split(b"\r\n", 1)[0]
        if line.startswith(b"CONNECT"):
            with self.lock:
                self.requests.append(head + b"\r\n\r\n")
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                client.sendall(b"echo:" + rest)
            while True:
                chunk = client.recv(65536)
                if not chunk:
                    break
                client.sendall(b"echo:" + chunk)
        else:
            headers = {}
            for raw_line in head.split(b"\r\n")[1:]:
                k, _, v = raw_line.partition(b":")
                headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()
            body = bytearray(rest)
            if "content-length" in headers:
                total = int(headers["content-length"])
                while len(body) < total:
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    body.extend(chunk)
            elif "chunked" in headers.get("transfer-encoding", "").lower():
                while not body.endswith(b"0\r\n\r\n"):
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    body.extend(chunk)
            with self.lock:
                self.requests.append(head + b"\r\n\r\n" + bytes(body))
            client.sendall(self.response)
        client.close()

    def close(self):
        self.sock.close()


def test_connect_forwards_upstream_basic_auth():
    upstream = FakeProxy()
    bridge = ProxyBridge({
        "protocol": "http", "host": "127.0.0.1", "port": upstream.port,
        "username": "user", "password": "p@ss",
    }).start()
    try:
        client = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
        client.sendall(b"CONNECT example.test:443 HTTP/1.1\r\nHost: example.test:443\r\n\r\n")
        assert client.recv(4096).startswith(b"HTTP/1.1 200")
        client.sendall(b"ping")
        assert client.recv(4096) == b"echo:ping"
        client.close()
    finally:
        bridge.close()
        upstream.close()
    request = upstream.requests[0].decode("latin-1")
    assert "CONNECT example.test:443" in request
    token = base64.b64encode(b"user:p@ss").decode()
    assert f"Proxy-Authorization: Basic {token}" in request


def test_plain_http_forwarding_keeps_absolute_target():
    upstream = FakeProxy()
    bridge = ProxyBridge({
        "protocol": "http", "host": "127.0.0.1", "port": upstream.port,
        "username": "user", "password": "secret",
    }).start()
    try:
        client = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
        client.sendall(
            b"GET http://example.test/a?b=1 HTTP/1.1\r\nHost: example.test\r\n\r\n")
        response = b""
        while True:
            chunk = client.recv(4096)
            if not chunk:
                break
            response += chunk
        client.close()
    finally:
        bridge.close()
        upstream.close()
    assert response.endswith(b"ok")
    request = upstream.requests[0].decode("latin-1")
    assert request.startswith("GET http://example.test/a?b=1 HTTP/1.1")
    assert "Proxy-Authorization: Basic" in request


def test_upstream_failure_returns_proxy_error():
    upstream = socket.socket()
    upstream.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    upstream.bind(("127.0.0.1", 0))
    upstream.listen(1)
    port = upstream.getsockname()[1]

    def accept_and_close():
        client, _ = upstream.accept()
        client.close()
        upstream.close()

    threading.Thread(target=accept_and_close, daemon=True).start()
    bridge = ProxyBridge({"protocol": "http", "host": "127.0.0.1", "port": port,
                          "username": "user", "password": "secret"}).start()
    try:
        client = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
        client.sendall(b"CONNECT example.test:443 HTTP/1.1\r\nHost: example.test:443\r\n\r\n")
        assert client.recv(4096).startswith(b"HTTP/1.1 502")
        client.close()
    finally:
        bridge.close()


def test_socks5_authentication_and_target_forwarding():
    seen = {}
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def recv_exact(client, size):
        data = b""
        while len(data) < size:
            chunk = client.recv(size - len(data))
            if not chunk:
                raise AssertionError("short read")
            data += chunk
        return data

    def serve():
        client, _ = server.accept()
        greeting = recv_exact(client, 4)
        assert greeting[:2] == b"\x05\x02"
        client.sendall(b"\x05\x02")
        auth = recv_exact(client, 2)
        seen["username"] = recv_exact(client, auth[1]).decode()
        plen = recv_exact(client, 1)[0]
        seen["password"] = recv_exact(client, plen).decode()
        client.sendall(b"\x01\x00")
        request = recv_exact(client, 4)
        assert request[:3] == b"\x05\x01\x00"
        if request[3] == 3:
            length = recv_exact(client, 1)[0]
            seen["host"] = recv_exact(client, length).decode()
        elif request[3] == 1:
            seen["host"] = socket.inet_ntoa(recv_exact(client, 4))
        else:
            seen["host"] = socket.inet_ntop(socket.AF_INET6, recv_exact(client, 16))
        seen["target_port"] = int.from_bytes(recv_exact(client, 2), "big")
        client.sendall(b"\x05\x00\x00\x01" + b"\x00" * 4 + b"\x00\x00")
        while True:
            data = client.recv(4096)
            if not data:
                break
            client.sendall(b"echo:" + data)
        client.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    bridge = ProxyBridge({
        "protocol": "socks5", "host": "127.0.0.1", "port": port,
        "username": "user", "password": "secret",
    }).start()
    try:
        client = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
        client.sendall(b"CONNECT example.test:8443 HTTP/1.1\r\nHost: example.test:8443\r\n\r\n")
        assert client.recv(4096).startswith(b"HTTP/1.1 200")
        client.sendall(b"ping")
        assert client.recv(4096) == b"echo:ping"
        client.close()
    finally:
        bridge.close()
    assert seen == {"username": "user", "password": "secret",
                    "host": "example.test", "target_port": 8443}


def test_high_concurrency_parallel_tunnels_use_single_event_loop_thread():
    upstream = FakeProxy()
    bridge = ProxyBridge({
        "protocol": "http", "host": "127.0.0.1", "port": upstream.port,
        "username": "u", "password": "p",
    }).start()

    def worker(idx: int) -> bytes:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as client:
            # Send pipelined payload right after CONNECT headers to verify zero byte loss.
            payload = f"hello-{idx}".encode("ascii")
            client.sendall(
                b"CONNECT stream.test:443 HTTP/1.1\r\nHost: stream.test:443\r\n\r\n" + payload
            )
            received = b""
            expected_suffix = b"echo:" + payload
            while expected_suffix not in received:
                chunk = client.recv(4096)
                if not chunk:
                    break
                received += chunk
            return received

    try:
        with ThreadPoolExecutor(max_workers=32) as pool:
            results = list(pool.map(worker, range(64)))
        bridge_threads = [t for t in threading.enumerate() if t.name == "moltskin-proxy-bridge"]
        assert len(bridge_threads) == 1
    finally:
        bridge.close()
        upstream.close()

    assert len(results) == 64
    for idx, res in enumerate(results):
        assert res.startswith(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        assert res.endswith(f"echo:hello-{idx}".encode("ascii"))


def test_streaming_chunked_and_large_body_http_forwarding():
    large_resp = b"X" * (256 * 1024)
    upstream = FakeProxy(
        response=(
            f"HTTP/1.1 200 OK\r\nContent-Length: {len(large_resp)}\r\n\r\n".encode("latin-1")
            + large_resp
        )
    )
    bridge = ProxyBridge({
        "protocol": "http", "host": "127.0.0.1", "port": upstream.port,
        "username": "user", "password": "secret",
    }).start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as client:
            client.sendall(
                b"POST http://upload.test/chunked HTTP/1.1\r\n"
                b"Host: upload.test\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n"
                b"5\r\nhello\r\n6\r\n-world\r\n0\r\n\r\n"
            )
            data = bytearray()
            while True:
                chunk = client.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
    finally:
        bridge.close()
        upstream.close()

    _, _, body = bytes(data).partition(b"\r\n\r\n")
    assert len(body) == len(large_resp)
    assert body == large_resp
    forwarded = upstream.requests[0]
    assert b"5\r\nhello\r\n6\r\n-world\r\n0\r\n\r\n" in forwarded


def test_profile_and_process_budgets_cover_idle_headers_and_recover(monkeypatch):
    import time
    from contextlib import ExitStack
    from moltskin.services.core import proxy_bridge

    slots = threading.BoundedSemaphore(3)
    monkeypatch.setattr(proxy_bridge, "_connection_slots", slots)
    monkeypatch.setattr(proxy_bridge, "MAX_BRIDGE_CONNECTIONS", 2)

    def until(condition):
        deadline = time.monotonic() + 3
        while not condition():
            assert time.monotonic() < deadline
            time.sleep(0.005)

    def connect(bridge):
        return socket.create_connection(("127.0.0.1", bridge.port), timeout=3)

    with ExitStack() as stack:
        upstream = FakeProxy()
        stack.callback(upstream.close)
        first, second = (ProxyBridge({"protocol": "http", "host": "127.0.0.1", "port": upstream.port}).start()
                         for _ in range(2))
        stack.callback(first.close)
        stack.callback(second.close)
        idle = [stack.enter_context(connect(first)) for _ in range(2)]
        until(lambda: len(first._tasks) == 2)
        with connect(first) as overloaded:
            assert overloaded.recv(256).startswith(b"HTTP/1.1 503")
        stack.enter_context(connect(second))
        until(lambda: len(second._tasks) == 1)
        with connect(second) as overloaded:
            assert overloaded.recv(256).startswith(b"HTTP/1.1 503")
        idle[0].close()
        until(lambda: len(first._tasks) == 1)
        with connect(second) as allowed:
            allowed.sendall(b"GET http://budget.test/ HTTP/1.1\r\nHost: budget.test\r\n\r\n")
            assert allowed.recv(256).startswith(b"HTTP/1.1 200")
    assert all(slots.acquire(blocking=False) for _ in range(3))
    assert not slots.acquire(blocking=False)


def test_other_local_process_and_origin_form_are_denied():
    import subprocess
    import sys

    upstream = FakeProxy()
    bridge = ProxyBridge({"protocol": "http", "host": "127.0.0.1", "port": upstream.port}).start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=3) as page:
            page.sendall(b"GET / HTTP/1.1\r\nHost: ui.test\r\n\r\n")
            assert page.recv(256).startswith(b"HTTP/1.1 403")
        result = subprocess.check_output([sys.executable, "-c", """
from http.client import HTTPConnection
import sys
c = HTTPConnection('127.0.0.1', int(sys.argv[1]), timeout=3)
c.request('GET', 'http://ui.test/')
print(c.getresponse().status)
c.close()
""", str(bridge.port)], timeout=8)
        assert result.strip() == b"403"
        assert upstream.requests == []
    finally:
        bridge.close()
        upstream.close()


def test_local_clients_checks_recursive_network_service_owner_and_half_closed():
    import asyncio
    from types import SimpleNamespace
    import psutil
    from moltskin.services.core.proxy_bridge import _LocalClients

    peer_net = (("127.0.0.1", 51001), ("127.0.0.1", 52000))
    peer_owner = (("127.0.0.1", 51002), ("127.0.0.1", 52000))
    peer_half = (("127.0.0.1", 51003), ("127.0.0.1", 52000))
    peer_other = (("127.0.0.1", 51004), ("127.0.0.1", 52000))

    class FakeProc:
        def __init__(self, pid, cmd, conns, kids=()):
            self.pid = pid
            self._cmd = cmd
            self._conns = conns
            self._kids = kids
            self.recursive_calls = []

        def is_running(self):
            return True

        def cmdline(self):
            return list(self._cmd)

        def children(self, recursive=False):
            self.recursive_calls.append(recursive)
            return list(self._kids) if recursive else []

        def net_connections(self, kind="tcp4"):
            return list(self._conns)

    net_proc = FakeProc(
        999002,
        ["chromium-helper", "--utility-sub-type=network.mojom.NetworkService"],
        [
            SimpleNamespace(laddr=peer_net[0], raddr=peer_net[1], status=psutil.CONN_ESTABLISHED),
            SimpleNamespace(laddr=peer_half[0], raddr=peer_half[1], status=psutil.CONN_FIN_WAIT2),
        ],
    )
    owner_proc = FakeProc(
        999001,
        ["chromium"],
        [SimpleNamespace(laddr=peer_owner[0], raddr=peer_owner[1], status=psutil.CONN_ESTABLISHED)],
        kids=[net_proc],
    )

    clients = _LocalClients()
    clients.owner = owner_proc

    def make_writer(pair):
        return SimpleNamespace(get_extra_info=lambda k: pair[0] if k == "peername" else pair[1])

    async def run():
        assert await clients.permits(make_writer(peer_net)) is True
        assert await clients.permits(make_writer(peer_owner)) is True
        assert await clients.permits(make_writer(peer_half)) is True
        assert await clients.permits(make_writer(peer_other)) is False

    asyncio.run(run())
    assert owner_proc.recursive_calls and all(owner_proc.recursive_calls)


class FakeHttpRelay:
    """Real TCP-tunneling HTTP CONNECT relay mimicking Clash/Surge system proxy."""

    def __init__(self):
        self.connect_targets: list[str] = []
        self.lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    @staticmethod
    def _pump(src: socket.socket, dst: socket.socket):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _handle(self, client: socket.socket):
        upstream = None
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = client.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            target = parts[1]
            with self.lock:
                self.connect_targets.append(target)
            host, _, port_s = target.rpartition(":")
            upstream = socket.create_connection((host.strip("[]"), int(port_s)), timeout=5)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            t1 = threading.Thread(target=self._pump, args=(client, upstream), daemon=True)
            t2 = threading.Thread(target=self._pump, args=(upstream, client), daemon=True)
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
        except OSError:
            pass
        finally:
            if upstream:
                upstream.close()
            client.close()

    def close(self):
        self.sock.close()


class FakeSocks5Proxy:
    """Minimal authenticated SOCKS5 server (either echoes target payload or tunnels TCP)."""

    def __init__(self, *, username: str | None = None, password: str | None = None, tunnel: bool = False):
        self.username = username
        self.password = password
        self.tunnel = tunnel
        self.authed_users: list[tuple[str, str]] = []
        self.targets: list[tuple[str, int]] = []
        self.lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    def _handle(self, client: socket.socket):
        upstream = None
        try:
            ver, nmethods = self._recv_exact(client, 2)
            if ver != 5:
                return
            methods = self._recv_exact(client, nmethods)
            if self.username is not None:
                if 2 not in methods:
                    client.sendall(b"\x05\xff")
                    return
                client.sendall(b"\x05\x02")
                _subver = self._recv_exact(client, 1)
                ulen = self._recv_exact(client, 1)[0]
                u = self._recv_exact(client, ulen).decode("utf-8")
                plen = self._recv_exact(client, 1)[0]
                p = self._recv_exact(client, plen).decode("utf-8")
                with self.lock:
                    self.authed_users.append((u, p))
                if u != self.username or p != (self.password or ""):
                    client.sendall(b"\x01\x01")
                    return
                client.sendall(b"\x01\x00")
            else:
                client.sendall(b"\x05\x00")

            head = self._recv_exact(client, 4)
            atyp = head[3]
            if atyp == 1:
                host = socket.inet_ntoa(self._recv_exact(client, 4))
            elif atyp == 3:
                hlen = self._recv_exact(client, 1)[0]
                host = self._recv_exact(client, hlen).decode("utf-8")
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._recv_exact(client, 16))
            else:
                client.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            port = int.from_bytes(self._recv_exact(client, 2), "big")
            with self.lock:
                self.targets.append((host, port))

            if self.tunnel:
                upstream = socket.create_connection((host, port), timeout=5)
                client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                t1 = threading.Thread(target=FakeHttpRelay._pump, args=(client, upstream), daemon=True)
                t2 = threading.Thread(target=FakeHttpRelay._pump, args=(upstream, client), daemon=True)
                t1.start()
                t2.start()
                t1.join(timeout=5)
                t2.join(timeout=5)
                return

            client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            payload = client.recv(4096)
            if payload.startswith(b"GET "):
                body = f"socks-http:{host}:{port}".encode("ascii")
                client.sendall(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
            else:
                client.sendall(b"socks-echo:" + payload)
        except (OSError, EOFError):
            pass
        finally:
            if upstream:
                upstream.close()
            client.close()

    def close(self):
        self.sock.close()


def test_relay_chain_http_system_proxy_to_socks5_upstream():
    relay = FakeHttpRelay()
    socks_upstream = FakeSocks5Proxy(username="u1", password="p1")
    bridge = ProxyBridge(
        {
            "protocol": "socks5",
            "host": "127.0.0.1",
            "port": socks_upstream.port,
            "username": "u1",
            "password": "p1",
        },
        relay_mode="always",
        relay_url=f"http://127.0.0.1:{relay.port}",
        allow_local_relay=True,
    ).start()
    try:
        # 1. HTTPS CONNECT tunnel through HTTP relay -> SOCKS5 target proxy
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5) as c1:
            c1.sendall(b"CONNECT target.example:443 HTTP/1.1\r\nHost: target.example:443\r\n\r\n")
            assert c1.recv(4096).startswith(b"HTTP/1.1 200")
            c1.sendall(b"secret-data")
            assert c1.recv(4096) == b"socks-echo:secret-data"

        # 2. Plain HTTP GET through HTTP relay -> SOCKS5 target proxy
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5) as c2:
            c2.sendall(b"GET http://plain.example/hi HTTP/1.1\r\nHost: plain.example\r\n\r\n")
            resp = b""
            while True:
                chunk = c2.recv(4096)
                if not chunk:
                    break
                resp += chunk
            assert resp.endswith(b"socks-http:plain.example:80")

        assert bridge.used_relay is True
    finally:
        bridge.close()
        socks_upstream.close()
        relay.close()

    # The system proxy ONLY ever saw the target SOCKS5 proxy, never the destination sites!
    assert relay.connect_targets == [f"127.0.0.1:{socks_upstream.port}"] * 2
    assert socks_upstream.authed_users == [("u1", "p1"), ("u1", "p1")]
    assert socks_upstream.targets == [("target.example", 443), ("plain.example", 80)]


def test_relay_chain_socks5_system_proxy_to_http_upstream():
    socks_relay = FakeSocks5Proxy(tunnel=True)
    http_upstream = FakeProxy()
    bridge = ProxyBridge(
        {
            "protocol": "http",
            "host": "127.0.0.1",
            "port": http_upstream.port,
            "username": "alice",
            "password": "pw",
        },
        relay_mode="always",
        relay_url=f"socks5://127.0.0.1:{socks_relay.port}",
        allow_local_relay=True,
    ).start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5) as c:
            c.sendall(b"CONNECT chained.test:443 HTTP/1.1\r\nHost: chained.test:443\r\n\r\n")
            assert c.recv(4096).startswith(b"HTTP/1.1 200")
            c.sendall(b"hi")
            assert c.recv(4096) == b"echo:hi"
        assert bridge.used_relay is True
    finally:
        bridge.close()
        http_upstream.close()
        socks_relay.close()

    assert socks_relay.targets == [("127.0.0.1", http_upstream.port)]
    assert b"CONNECT chained.test:443" in http_upstream.requests[0]


def test_auto_relay_falls_back_on_direct_connect_error_and_preserves_auth_errors(monkeypatch):
    from moltskin.services.core import proxy_bridge, proxy_settings

    relay = FakeHttpRelay()
    socks_upstream = FakeSocks5Proxy(username="u1", password="p1")
    proxy_settings.clear_relay_hint("127.0.0.1", socks_upstream.port)

    real_open = proxy_bridge._open_upstream_tcp
    direct_calls = []

    async def fake_open(proxy, *, with_tls, relay=None, timeout=proxy_bridge.CONNECT_TIMEOUT):
        if relay is None:
            direct_calls.append((proxy["host"], proxy["port"]))
            raise proxy_bridge._DirectUpstreamConnectError("Connection refused")
        return await real_open(proxy, with_tls=with_tls, relay=relay, timeout=timeout)

    monkeypatch.setattr(proxy_bridge, "_open_upstream_tcp", fake_open)

    bridge = ProxyBridge(
        {
            "protocol": "socks5",
            "host": "127.0.0.1",
            "port": socks_upstream.port,
            "username": "u1",
            "password": "p1",
        },
        relay_mode="auto",
        relay_url=f"http://127.0.0.1:{relay.port}",
        allow_local_relay=True,
    ).start()
    try:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5) as c1:
            c1.sendall(b"CONNECT first.example:443 HTTP/1.1\r\nHost: first.example:443\r\n\r\n")
            assert c1.recv(4096).startswith(b"HTTP/1.1 200")
            c1.sendall(b"one")
            assert c1.recv(4096) == b"socks-echo:one"

        # Second request reuses cached relay preference without retrying direct!
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5) as c2:
            c2.sendall(b"CONNECT second.example:443 HTTP/1.1\r\nHost: second.example:443\r\n\r\n")
            assert c2.recv(4096).startswith(b"HTTP/1.1 200")
            c2.sendall(b"two")
            assert c2.recv(4096) == b"socks-echo:two"

        assert len(direct_calls) == 1
        assert bridge.used_relay is True
        assert proxy_settings.has_relay_hint("127.0.0.1", socks_upstream.port) is True
    finally:
        bridge.close()
        proxy_settings.clear_relay_hint("127.0.0.1", socks_upstream.port)

    # Wrong credentials must fail closed (502) and record clear auth error
    bad_bridge = ProxyBridge(
        {
            "protocol": "socks5",
            "host": "127.0.0.1",
            "port": socks_upstream.port,
            "username": "u1",
            "password": "WRONG",
        },
        relay_mode="always",
        relay_url=f"http://127.0.0.1:{relay.port}",
        allow_local_relay=True,
    ).start()
    try:
        with socket.create_connection(("127.0.0.1", bad_bridge.port), timeout=5) as c3:
            c3.sendall(b"CONNECT authfail.example:443 HTTP/1.1\r\nHost: authfail.example:443\r\n\r\n")
            assert c3.recv(4096).startswith(b"HTTP/1.1 502")
        assert bad_bridge.last_error and "认证失败" in bad_bridge.last_error
    finally:
        bad_bridge.close()
        socks_upstream.close()
        relay.close()


def test_can_relay_target_blocks_local_and_private_hosts():
    from moltskin.services.core.proxy_settings import can_relay_target

    sys_proxy = "http://127.0.0.1:7890"
    assert can_relay_target("127.0.0.1", 1080, sys_proxy) is False
    assert can_relay_target("localhost", 1080, sys_proxy) is False
    assert can_relay_target("192.168.1.10", 8080, sys_proxy) is False
    assert can_relay_target("10.0.0.2", 8080, sys_proxy) is False
    assert can_relay_target("100.64.0.1", 8080, sys_proxy) is False
    assert can_relay_target("198.18.0.1", 8080, sys_proxy) is False
    assert can_relay_target("::1", 1080, sys_proxy) is False
    assert can_relay_target("::ffff:127.0.0.1", 1080, sys_proxy) is False
    assert can_relay_target("sub.localhost", 1080, sys_proxy) is False
    assert can_relay_target("198.11.36.187", 1324, sys_proxy) is True
    assert can_relay_target("isp.decodo.com", 10001, sys_proxy) is True
    assert can_relay_target("198.11.36.187", 1324, None) is False


def test_local_preproxy_is_explicit_and_scoped(monkeypatch):
    import pytest

    from moltskin.services.core import launcher
    from moltskin.services.core.proxy_settings import socks5_preproxy_port

    proxy = dict(id="fixture", protocol="socks5", host="gateway.test", port=1080, username="", password="")
    monkeypatch.delenv("MOLTSKIN_SOCKS5_PREPROXY_PORT", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")
    direct = launcher._proxy_hash(proxy)
    assert socks5_preproxy_port("socks5", proxy["host"]) is None
    monkeypatch.setenv("MOLTSKIN_SOCKS5_PREPROXY_PORT", "3128")
    assert socks5_preproxy_port("socks5", proxy["host"]) == 3128
    assert launcher._proxy_hash(proxy) != direct
    assert socks5_preproxy_port("http", proxy["host"]) is None
    assert socks5_preproxy_port("https", proxy["host"]) is None
    for host in ("localhost", "127.0.0.2", "[::1]", "::ffff:127.0.0.1"):
        assert socks5_preproxy_port("socks5", host) is None
    for invalid in ("0", "65536", "http://other.test:1234", "-1"):
        monkeypatch.setenv("MOLTSKIN_SOCKS5_PREPROXY_PORT", invalid)
        with pytest.raises(ValueError):
            socks5_preproxy_port("socks5", proxy["host"])


def test_local_preproxy_rejection_stops_before_socks_auth(monkeypatch):
    import asyncio
    import pytest

    from moltskin.services.core import proxy_bridge

    async def check():
        attempts = []
        upstream = asyncio.StreamReader()
        upstream.feed_data(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        upstream.feed_eof()
        sent = bytearray()

        class Writer:
            def get_extra_info(self, key):
                return None

            def write(self, data):
                sent.extend(data)

            async def drain(self):
                pass

            def close(self):
                pass

            async def wait_closed(self):
                pass

        async def connect(host, port, **kwargs):
            attempts.append((host, port))
            return upstream, Writer()

        monkeypatch.setenv("MOLTSKIN_SOCKS5_PREPROXY_PORT", "3128")
        monkeypatch.setattr(asyncio, "open_connection", connect)
        with pytest.raises(proxy_bridge.ProxyBridgeError, match="403"):
            await proxy_bridge._socks5_connect(
                {"host": "gateway.test", "port": 1080, "username": "fixture", "password": "test-only"},
                "probe.test", 443,
            )
        assert attempts == [("127.0.0.1", 3128)]
        assert sent.startswith(b"CONNECT gateway.test:1080 HTTP/1.1\r\n")
        assert b"fixture" not in sent and b"test-only" not in sent and b"Proxy-Authorization" not in sent
        assert sent.endswith(b"\r\n\r\n")

    asyncio.run(check())
