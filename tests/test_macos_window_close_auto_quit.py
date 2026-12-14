"""Tests for Issue #6 & Issue #11 (item 3): macOS auto-quit profile process when last window closes."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time

from fastapi.testclient import TestClient
import pytest

from moltskin._chromium import native as chromium_native
from moltskin.services.core import cdp, db, launcher, security
from moltskin.services.core.main import app


def _seed_running_session(profile_id: str, session_id: str, profile_dir: Path, *, headless: int = 0) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    now = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles (id, name, engine, user_data_dir, status, headless, last_session_id, created_at, updated_at) "
            "VALUES (?, ?, 'chromium', ?, 'running', ?, ?, ?, ?)",
            (profile_id, f"Win-{profile_id}", str(profile_dir), headless, session_id, now, now),
        )
        conn.execute(
            "INSERT INTO sessions (id, profile_id, browser_version, pid, state, started_at) "
            "VALUES (?, ?, '159.0.8154.59', ?, 'running', ?)",
            (session_id, profile_id, os.getpid(), now),
        )


def test_quit_on_last_window_close_setting_roundtrip(data_dir: Path):
    db.init_db()
    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app) as client:
        s0 = client.get("/api/v1/settings", headers=hdr).json()["data"]
        assert s0["quit_on_last_window_close"] is True

        r1 = client.put("/api/v1/settings", json={"quit_on_last_window_close": False}, headers=hdr)
        assert r1.status_code == 200
        assert r1.json()["data"]["quit_on_last_window_close"] is False

        r2 = client.put("/api/v1/settings", json={"quit_on_last_window_close": True}, headers=hdr)
        assert r2.status_code == 200
        assert r2.json()["data"]["quit_on_last_window_close"] is True


def test_macos_window_close_watcher_debounce_and_guards(data_dir: Path, monkeypatch):
    db.init_db()
    with launcher._window_watch_lock:
        launcher._window_watch_state.clear()
        launcher._headless_sessions.clear()

    pdir_normal = data_dir / "profiles" / "pf_mac_norm"
    pdir_fast = data_dir / "profiles" / "pf_mac_fast"
    pdir_hl = data_dir / "profiles" / "pf_mac_hl"
    _seed_running_session("pf_mac_norm", "sess_mac_norm", pdir_normal, headless=0)
    _seed_running_session("pf_mac_fast", "sess_mac_fast", pdir_fast, headless=0)
    _seed_running_session("pf_mac_hl", "sess_mac_hl", pdir_hl, headless=1)

    pages_by_dir: dict[str, int | None] = {
        str(pdir_normal): 1,
        str(pdir_fast): 0,
        str(pdir_hl): 0,
    }
    stopped: list[tuple[str, str]] = []

    monkeypatch.setattr(launcher, "_session_alive", lambda row: True)
    monkeypatch.setattr(cdp, "count_open_pages", lambda pdir, timeout=1.2: pages_by_dir.get(str(pdir)))

    def _fake_stop(sid: str, actor: str = "local") -> dict:
        stopped.append((sid, actor))
        with db.session() as conn:
            conn.execute("UPDATE sessions SET state='stopped' WHERE id=?", (sid,))
        return {"session_id": sid, "state": "stopped"}

    monkeypatch.setattr(launcher, "stop", _fake_stop)

    # Tick 1: normal has 1 page (saw_page=True), fast has 0 (streak 1/4), headless ignored
    assert launcher.check_closed_macos_windows(force_platform=True) == []
    assert stopped == []

    # Tick 2: transient CDP error (None) on normal must NOT trigger close
    pages_by_dir[str(pdir_normal)] = None
    assert launcher.check_closed_macos_windows(force_platform=True) == []
    assert stopped == []

    # Tick 3: normal user closes red X (0 pages -> streak 1/2), fast hits streak 3/4 -> neither stops yet
    pages_by_dir[str(pdir_normal)] = 0
    assert launcher.check_closed_macos_windows(force_platform=True) == []
    assert stopped == []

    # Tick 4: normal hits streak 2/2 and fast hits streak 4/4 -> BOTH gracefully stop with actor='window-close'
    closed = launcher.check_closed_macos_windows(force_platform=True)
    assert set(closed) == {"sess_mac_norm", "sess_mac_fast"}
    assert ("sess_mac_norm", "window-close") in stopped
    assert ("sess_mac_fast", "window-close") in stopped
    assert all(sid != "sess_mac_hl" for sid, _ in stopped)


def test_macos_window_close_watcher_respects_disabled_setting_and_runtime_headless(data_dir: Path, monkeypatch):
    db.init_db()
    with launcher._window_watch_lock:
        launcher._window_watch_state.clear()
        launcher._headless_sessions.clear()

    pdir = data_dir / "profiles" / "pf_mac_off"
    _seed_running_session("pf_mac_off", "sess_mac_off", pdir, headless=0)

    stopped: list[str] = []
    monkeypatch.setattr(launcher, "_session_alive", lambda row: True)
    monkeypatch.setattr(cdp, "count_open_pages", lambda p, timeout=1.2: 0)
    monkeypatch.setattr(launcher, "stop", lambda sid, actor="local": stopped.append(sid) or {"state": "stopped"})

    # Disabled setting -> never stops
    db.set_setting("quit_on_last_window_close", False)
    for _ in range(5):
        assert launcher.check_closed_macos_windows(force_platform=True) == []
    assert stopped == []

    # Re-enabled, but session marked headless at runtime -> still never stops
    db.set_setting("quit_on_last_window_close", True)
    with launcher._window_watch_lock:
        launcher._headless_sessions.add("sess_mac_off")
    try:
        for _ in range(5):
            assert launcher.check_closed_macos_windows(force_platform=True) == []
        assert stopped == []
    finally:
        with launcher._window_watch_lock:
            launcher._headless_sessions.discard("sess_mac_off")


def test_prepare_launch_emits_native_macos_quit_on_last_window_close_switch(tmp_path: Path, monkeypatch):
    from moltskin.services.core import chromium

    caps = chromium_native.DESKTOP_CAPABILITIES | {chromium_native.QUIT_ON_LAST_WINDOW_CLOSE_CAPABILITY}
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda _ver: chromium_native.InstalledBuild(Path("/bin/echo"), "159.0.8154.59", caps),
    )
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _d: False)
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    monkeypatch.setattr(chromium.macos_bundle, "ensure_browser_app_branded", lambda _b: None)

    args_on, _ = chromium.prepare_launch(tmp_path / "p_on", "standard", False, quit_on_last_window_close=True)
    assert "--moltskin-quit-on-last-window-close" in args_on

    args_off, _ = chromium.prepare_launch(tmp_path / "p_off", "standard", False, quit_on_last_window_close=False)
    assert "--moltskin-quit-on-last-window-close" not in args_off

    args_hl, _ = chromium.prepare_launch(tmp_path / "p_hl", "standard", True, quit_on_last_window_close=True)
    assert "--moltskin-quit-on-last-window-close" not in args_hl


def test_open_panel_detects_closed_macos_panel_window(tmp_path: Path, monkeypatch):
    from chromium import open_panel
    import socket

    prof = tmp_path / "manager-desktop"
    prof.mkdir(parents=True)
    (prof / "SingletonLock").symlink_to(f"{socket.gethostname()}-42424")
    monkeypatch.setattr(open_panel.sys, "platform", "darwin")
    monkeypatch.setattr(open_panel.native, "chromium_owns_directory", lambda p: p == prof)

    monkeypatch.setattr(open_panel, "_has_visible_macos_window", lambda pid: False)
    assert open_panel._is_manager_panel_open(tmp_path) is False

    monkeypatch.setattr(open_panel, "_has_visible_macos_window", lambda pid: True)
    assert open_panel._is_manager_panel_open(tmp_path) is True


@pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="Native macOS Chromium window-close verification",
)
def test_native_macos_last_window_close_auto_quits_chromium(data_dir: Path, disposable_chromium_keychain):
    builds, ver, _ = chromium_native.build_catalog()
    if not ver:
        pytest.skip("No native Chromium kernel installed")

    db.init_db()
    db.set_setting("quit_on_last_window_close", True)
    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app) as client:
        prof = client.post(
            "/api/v1/profiles",
            json={"name": "Mac-AutoQuit-Test", "startup_page": "blank"},
            headers=hdr,
        ).json()["data"]
        pid = prof["id"]
        launch_r = client.post(f"/api/v1/profiles/{pid}/launch", json={"headless": False}, headers=hdr)
        assert launch_r.status_code == 200
        sid = launch_r.json()["data"]["session_id"]
        pdir = Path(prof["user_data_dir"])

        try:
            # Confirm watcher observes >=1 open page initially
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if (cdp.count_open_pages(pdir, timeout=1.5) or 0) >= 1:
                    break
                time.sleep(0.2)
            assert (cdp.count_open_pages(pdir, timeout=1.5) or 0) >= 1
            assert launcher.check_closed_macos_windows() == []

            # Close every page target (reproduces clicking red X / Cmd+W on last window on macOS)
            with cdp.CDPBrowserSession(pdir, timeout=5.0) as sess:
                for info in sess.call("Target.getTargets").get("targetInfos") or []:
                    if info.get("type") == "page":
                        sess.call("Target.closeTarget", {"targetId": info["targetId"]})

            has_native_quit = (
                chromium_native.QUIT_ON_LAST_WINDOW_CLOSE_CAPABILITY in builds[ver].capabilities
            )
            if has_native_quit:
                # Native C++ --moltskin-quit-on-last-window-close exits immediately (<500ms)
                # without needing Python polling ticks, and leaves zero SNAPSHOT_UNCONFIRMED error.
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    st = client.get(f"/api/v1/profiles/{pid}/status", headers=hdr).json()["data"]
                    if st["status"] == "ready":
                        break
                    time.sleep(0.1)
                assert st["status"] == "ready"
                with db.session() as conn:
                    srow = conn.execute("SELECT state, error_code FROM sessions WHERE id=?", (sid,)).fetchone()
                assert srow["state"] == "stopped"
                assert srow["error_code"] is None
            else:
                # Legacy kernel fallback: wait until zero pages are visible, then run 2 debounce ticks
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if cdp.count_open_pages(pdir, timeout=1.5) == 0:
                        break
                    time.sleep(0.15)
                assert cdp.count_open_pages(pdir, timeout=1.5) == 0

                assert launcher.check_closed_macos_windows() == []
                closed = launcher.check_closed_macos_windows()
                assert closed == [sid]

                st = client.get(f"/api/v1/profiles/{pid}/status", headers=hdr).json()["data"]
                assert st["status"] == "ready"
        finally:
            try:
                client.post(f"/api/v1/profiles/{pid}/stop", headers=hdr)
            except Exception:
                pass
