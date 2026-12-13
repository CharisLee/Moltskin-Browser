"""Observe the stock Python / Node network policy against non-forwarding proxies."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socketserver
import subprocess
import threading
import time
from urllib.parse import urlsplit

import pytest

from moltskin._platforms import current
from moltskin.services.core import cdp, chromium

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = ("page.route.test", "img.route.test", "prefetch.route.test", "connect.route.test")
PAGE = b"""<!doctype html>
<link rel="dns-prefetch" href="//prefetch.route.test">
<link rel="preconnect" href="http://connect.route.test">
<img src="http://img.route.test/icon.svg">"""


class Stub(socketserver.StreamRequestHandler):
    """A local fixture. No connection or DNS operation is made upstream."""

    def handle(self):
        self.connection.settimeout(5)
        try:
            self.respond()
        except (OSError, ValueError, IndexError, UnicodeError):
            return

    def respond(self):
        host = ""
        if self.server.protocol == "socks5":
            version, count = self.rfile.read(2)
            if version != 5 or 0 not in self.rfile.read(count):
                return
            self.wfile.write(b"\x05\x00")
            if self.rfile.read(4) != b"\x05\x01\x00\x03":
                return
            host = self.rfile.read(self.rfile.read(1)[0]).decode("ascii")
            self.rfile.read(2)
            if host not in DOMAINS:
                return
            self.wfile.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50")
        line = self.rfile.readline(8192).decode("latin1")
        if not line.startswith("GET "):
            return
        if not host:
            host = urlsplit(line.split()[1]).hostname
        if host not in DOMAINS:
            return
        while self.rfile.readline(8192) not in (b"\r\n", b""):
            pass
        self.server.seen.add(host)
        body, mime = (PAGE, "text/html") if host == DOMAINS[0] else (b"<svg/>", "image/svg+xml")
        self.wfile.write((f"HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nConnection: close\r\n"
                          f"Content-Length: {len(body)}\r\n\r\n").encode() + body)


@contextmanager
def browser(impl, profile, proxy, netlog):
    observation = [*current.disposable_keychain_args(), f"--log-net-log={netlog}"]
    url = f"http://{DOMAINS[0]}/"
    if impl == "python":
        cmd, _ = chromium.prepare_launch(profile, "standard", True, proxy_server=proxy, startup_urls=[url])
        cmd[1:1] = observation
    else:
        script = """
          import { launchBrowser } from "./packages/js/src/launcher.mjs";
          const browser = await launchBrowser(JSON.parse(process.argv[1]));
          browser.process.once("exit", () => process.stdin.pause());
          process.stdin.once("data", async () => { await browser.close(); process.stdin.pause(); });
        """
        args = dict(profile=str(profile), proxy=proxy, autoInstall=False, headless=True, startupUrls=[url], extraArgs=observation)
        cmd = [shutil.which("node"), "--input-type=module", "-e", script, json.dumps(args)]
    with subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                # The SDK's SIGTERM may interrupt the final NetLog write.
                # Request the same clean browser exit for both observations.
                if not cdp.close_browser(profile) and impl == "node":
                    proc.stdin.write(b"close\n")
                    proc.stdin.flush()
                try:
                    proc.wait(12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    raise
                assert proc.returncode == 0


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="requires installed Chromium")
@pytest.mark.parametrize("impl", ["python", "node"])
@pytest.mark.parametrize("protocol", ["http", "socks5"])
def test_proxy_destinations_do_not_start_dns_transactions(data_dir, impl, protocol):
    if impl == "node" and not shutil.which("node"):
        pytest.skip("Node unavailable")
    profile = data_dir / "network-test"
    profile.mkdir()
    netlog = data_dir / "netlog.json"
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Stub) as server:
        server.daemon_threads = True
        server.protocol = protocol
        server.seen = set()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"{protocol}://127.0.0.1:{server.server_address[1]}"
        try:
            with browser(impl, profile, endpoint, netlog) as proc:
                until = time.monotonic() + 15
                while not set(DOMAINS[:2]).issubset(server.seen):
                    assert proc.poll() is None and time.monotonic() < until, server.seen
                    time.sleep(0.05)
                time.sleep(0.3)
        finally:
            server.shutdown()
            thread.join(3)
    trace = json.loads(netlog.read_bytes())
    types = trace["constants"]["logEventTypes"]
    transactions = {types[name] for name in ("DNS_TRANSACTION", "HOST_RESOLVER_SYSTEM_TASK")}
    assert trace["events"]
    # A resolver request alone can be a local cache lookup. Require an actual
    # transaction / system task for a fixture host before reporting a leak.
    for event in trace["events"]:
        if event["type"] in transactions:
            params = json.dumps(event.get("params", {}))
            assert not any(domain in params for domain in DOMAINS), event["type"]
