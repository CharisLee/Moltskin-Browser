"""Verify that the one-click manager only reuses its own local service."""

import json
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

pytest.importorskip("fcntl")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chromium import open_panel


@pytest.mark.parametrize(("legacy", "expected"), [
    ("absent", "manager-desktop"),
    ("closed", "manager-browser"),
    ("tabbed", "manager-desktop"),
    ("app", "manager-browser"),
])
def test_desktop_window_launch_and_reuse(tmp_path, monkeypatch, legacy, expected):
    port = 18765
    app_switch = f"--app=http://127.0.0.1:{port}/#/windows"
    previous = tmp_path / "manager-browser"
    (tmp_path / "manager-port").write_text(str(port))
    if legacy != "absent":
        previous.mkdir()
    owners = {}

    def mark_open(folder, pid):
        (folder / "SingletonLock").symlink_to(f"{socket.gethostname()}-{pid}")
        owners[folder] = pid

    if legacy in {"tabbed", "app"}:
        mark_open(previous, 1001)
    launches, activations, prepared = [], [], []

    def prepare(binary, directory):
        with (directory / "panel.lock").open() as contender, pytest.raises(BlockingIOError):
            open_panel.fcntl.flock(contender, open_panel.fcntl.LOCK_EX | open_panel.fcntl.LOCK_NB)
        prepared.append(binary)
        return binary

    def launch(args, **kwargs):
        launches.append(args)
        directory = Path(next(arg.removeprefix("--user-data-dir=") for arg in args if arg.startswith("--user-data-dir=")))
        mark_open(directory, 1002)
        return SimpleNamespace(poll=lambda: None)

    def run(args, **kwargs):
        if args[0] == "ps":
            desktop = legacy == "app" or owners.get(previous) == 1002
            return SimpleNamespace(returncode=0, stdout="Chromium " + (app_switch if desktop else "chrome://moltskin/"))
        assert args[0] == "/usr/bin/osascript"
        activations.append(int(args[-2]))
        return SimpleNamespace(returncode=0, stdout="yes")

    monkeypatch.setattr(open_panel.sys, "platform", "darwin")
    monkeypatch.setattr(open_panel, "ensure_service", lambda *args: None)
    monkeypatch.setattr(open_panel.macos_bundle, "ensure_panel_app", prepare)
    monkeypatch.setattr(open_panel.native, "probe", lambda *args, **kwargs: ("/test/Chromium", "1"))
    monkeypatch.setattr(open_panel.native, "chromium_owns_directory", lambda directory: directory in owners)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", launch)
    open_panel.open_manager(port, tmp_path)
    open_panel.open_manager(port, tmp_path)

    assert len(prepared) == (0 if legacy in {"app", "tabbed"} else 1)
    if legacy == "app":
        assert not launches and activations == [1001, 1001]
    else:
        assert len(launches) == 1 and activations == [1002]
        assert launches[0][-1] == app_switch
        assert f"--user-data-dir={tmp_path / expected}" in launches[0]
    if legacy == "tabbed":
        assert owners[previous] == 1001
        # On the next cold start, keep the desktop's own local UI preferences.
        for folder in list(owners):
            (folder / "SingletonLock").unlink()
        owners.clear()
        open_panel.open_manager(port, tmp_path)
        assert f"--user-data-dir={tmp_path / 'manager-desktop'}" in launches[-1]


@pytest.mark.parametrize("direct_launch", [False, True], ids=["window-closed", "dock-launch"])
def test_active_manager_uses_existing_bundle(tmp_path, monkeypatch, direct_launch):
    port = 18765
    profile = tmp_path / "manager-desktop"
    profile.mkdir()
    executable = tmp_path / "Moltskin.app/Contents/MacOS/Chromium"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(open_panel.sys, "platform", "darwin")
    monkeypatch.setattr(open_panel, "ensure_service", lambda *args: None)
    monkeypatch.setattr(open_panel, "manager_pid", lambda *args: None if direct_launch else "901")
    monkeypatch.setattr(open_panel.native.host_platform, "resolve_chromium_binary", lambda _: executable)
    monkeypatch.setattr(open_panel.native, "chromium_owns_directory", lambda candidate: candidate == profile)
    monkeypatch.setattr(open_panel.native, "probe", lambda *a, **kw: pytest.fail("probed replacement"))
    monkeypatch.setattr(open_panel.macos_bundle, "ensure_panel_app", lambda *a: pytest.fail("changed live bundle"))
    def list_or_activate(args, **kwargs):
        if direct_launch:
            assert args == ["/bin/ps", "-axww", "-o", "comm="]
            return SimpleNamespace(returncode=0, stdout=str(executable))
        assert args[0] == "/usr/bin/osascript"
        return SimpleNamespace(returncode=0, stdout="no")

    monkeypatch.setattr(subprocess, "run", list_or_activate)
    launches = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: launches.append(args))
    open_panel.open_manager(port, tmp_path)
    assert len(launches) == 1
    assert launches[0][0] == str(executable)
    assert f"--app=http://127.0.0.1:{port}/#/windows" in launches[0]


def test_start_and_reuse_service(tmp_path, monkeypatch):
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    children = []
    popen = subprocess.Popen

    def capture(*args, **kwargs):
        proc = popen(*args, **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", capture)
    try:
        with (tmp_path / "service.log").open("w") as log:
            open_panel.ensure_service(port, tmp_path, log)
            open_panel.ensure_service(port, tmp_path, log)
        assert len(children) == 1
        assert open_panel.service_matches(port, tmp_path)
        wrong_data = tmp_path / "another-installation"
        wrong_data.mkdir()
        (wrong_data / "api.token").write_text("unrelated-token")
        assert not open_panel.service_matches(port, wrong_data)
    finally:
        for child in children:
            child.terminate()
            child.wait(timeout=10)


def test_unrelated_port_never_receives_api_token(tmp_path):
    token = "test-token-only-known-to-the-launcher"
    (tmp_path / "api.token").write_text(token)
    requests = []

    class OtherApp(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, str(self.headers)))
            body = json.dumps({"status": "ok", "panel_proof": "0" * 64}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), OtherApp) as other:
        serving = Thread(target=other.serve_forever, daemon=True)
        serving.start()
        try:
            with (tmp_path / "service.log").open("w") as log, pytest.raises(RuntimeError, match="occupied"):
                open_panel.ensure_service(other.server_port, tmp_path, log)
        finally:
            other.shutdown()
            serving.join()
    assert requests
    for target, headers in requests:
        assert target.startswith("/api/v1/health?panel_challenge=")
        assert "Authorization" not in headers
        assert token not in headers and token not in target


@pytest.mark.parametrize("profiles_running", [0, 2])
def test_restart_stale_version_respects_profiles_running_and_closes_panel(tmp_path, monkeypatch, profiles_running):
    token = "stale-upgrade-token"
    (tmp_path / "api.token").write_text(token)
    (tmp_path / "daemon.pid").write_text("4242")
    (tmp_path / "manager-port").write_text("0")
    profile = tmp_path / "manager-desktop"
    profile.mkdir()
    (profile / "SingletonLock").symlink_to(f"{socket.gethostname()}-5151")

    prepare_quit_calls = []

    class FakeOldDaemon(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/v1/stats":
                body = json.dumps({"data": {"profiles_total": 5, "profiles_running": profiles_running}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            if self.path == "/api/v1/system/prepare-quit":
                prepare_quit_calls.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[]}')
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_):
            pass

    terminated = []
    monkeypatch.setattr(open_panel, "_current_app_version", lambda: "1.0.8")
    monkeypatch.setattr(open_panel, "_probe_service_health", lambda port, data: {"status": "ok", "version": "1.0.7"})
    monkeypatch.setattr(open_panel.native, "chromium_owns_directory", lambda folder: folder == profile)
    monkeypatch.setattr(open_panel, "_terminate_pid", lambda pid, timeout_sec=4.0: terminated.append(pid))
    monkeypatch.setattr(open_panel, "_port_is_free", lambda port: True)

    with HTTPServer(("127.0.0.1", 0), FakeOldDaemon) as server:
        (tmp_path / "manager-port").write_text(str(server.server_port))
        serving = Thread(target=server.serve_forever, daemon=True)
        serving.start()
        try:
            open_panel._restart_stale_version_service_if_idle(server.server_port, tmp_path)
            status = open_panel.service_status(server.server_port, tmp_path)
        finally:
            server.shutdown()
            serving.join()

    assert status["running_profiles"] == profiles_running
    assert status["total_profiles"] == 5
    if profiles_running > 0:
        assert prepare_quit_calls == []
        assert terminated == []
    else:
        assert prepare_quit_calls == ["/api/v1/system/prepare-quit"]
        assert terminated == [5151, 4242]


def test_open_manager_reloads_stale_panel_window_version(tmp_path, monkeypatch):
    port = 18765
    profile = tmp_path / "manager-desktop"
    profile.mkdir()
    (tmp_path / "manager-port").write_text(str(port))
    (tmp_path / "manager-version").write_text("1.0.7")
    (profile / "SingletonLock").symlink_to(f"{socket.gethostname()}-7001")
    owners = {profile: 7001}
    terminated = []
    launches = []

    def terminate(pid, timeout_sec=4.0):
        terminated.append(pid)
        if owners.get(profile) == pid:
            owners.pop(profile, None)
            (profile / "SingletonLock").unlink(missing_ok=True)

    def launch(args, **kwargs):
        launches.append(args)
        (profile / "SingletonLock").symlink_to(f"{socket.gethostname()}-7002")
        owners[profile] = 7002
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(open_panel.sys, "platform", "darwin")
    monkeypatch.setattr(open_panel, "ensure_service", lambda *args: None)
    monkeypatch.setattr(open_panel, "_current_app_version", lambda: "1.0.8")
    monkeypatch.setattr(open_panel, "_probe_service_health", lambda p, d: {"status": "ok", "version": "1.0.8"})
    monkeypatch.setattr(open_panel, "_ensure_panel_dock_shim", lambda d: None)
    monkeypatch.setattr(open_panel, "_terminate_pid", terminate)
    monkeypatch.setattr(open_panel.native, "chromium_owns_directory", lambda folder: folder in owners)
    monkeypatch.setattr(open_panel.native, "probe", lambda *args, **kwargs: ("/test/Chromium", "1"))
    monkeypatch.setattr(open_panel.macos_bundle, "ensure_panel_app", lambda binary, d: binary)
    monkeypatch.setattr(subprocess, "Popen", launch)

    open_panel.open_manager(port, tmp_path)

    assert terminated == [7001]
    assert len(launches) == 1
    assert (tmp_path / "manager-version").read_text(encoding="utf-8") == "1.0.8"


def test_panel_version_meta_and_api_header(tmp_path):
    from fastapi.testclient import TestClient
    from moltskin import __version__
    from moltskin.services.core.main import app
    from moltskin.services.core.web_templates import render_index_html

    html = render_index_html()
    assert f'<meta name="moltskin-version" content="v{__version__}">' in html
    assert f'id="brandVer" data-no-i18n>v{__version__}</span>' in html

    client = TestClient(app)
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.headers.get("X-Moltskin-Version") == __version__
