"""Regression tests for Issues #31, #32, #33, and #34 (cookie & rollback safety)."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
from urllib.parse import urlparse
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import (
    ai_web_ops,
    backup,
    cdp,
    config,
    cookies as cookie_store,
    db,
    launcher,
    local_profile_import,
    main,
)
from moltskin.services.core.security import get_token


def _make_cookie(name: str, value: str, *, domain: str = ".ebay.test", path: str = "/", secure: bool = True, same_site: str = "lax") -> dict:
    return {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path,
        "expires": int(time.time()) + 7200,
        "secure": secure,
        "httpOnly": True,
        "sameSite": same_site,
    }


def test_issue31_partial_cdp_injection_retains_only_failed_cookies(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    pdir = config.profile_directory("pf_issue31")
    pdir.mkdir(mode=0o700, parents=True)

    c_ok = _make_cookie("dp1", "ok_val", domain=".ebay.test")
    c_host = _make_cookie("__Host-sess", "host_val", domain="www.ebay.test", path="/", secure=True)
    c_bad = _make_cookie("bad_ns", "bad_val", domain=".ebay.test", secure=False, same_site="no_restriction")

    seen_single: list[dict] = []
    stored_cookies: list[dict] = []

    class FakeSession:
        def __init__(self, *_a, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def attach_page(self, *_a, **_kw):
            return ("sid_1", "target_1")

        def call(self, method: str, params: dict | None = None, **_kw):
            if method == "Storage.setCookies":
                batch = (params or {}).get("cookies") or []
                if len(batch) > 1:
                    raise cdp.CDPError("BATCH_REJECTED", "batch contains invalid cookie")
                one = batch[0]
                seen_single.append(one)
                if one["name"] == "bad_ns":
                    raise cdp.CDPError("INVALID_COOKIE", "SameSite=None requires Secure")
                if one["name"] == "silent_drop":
                    return {}
                dom = one.get("domain") or urlparse(one.get("url", "")).hostname or ""
                stored_cookies.append({
                    "name": one["name"],
                    "value": one.get("value", ""),
                    "domain": dom,
                    "path": one.get("path") or "/",
                })
            elif method == "Storage.getCookies":
                return {"cookies": list(stored_cookies)}
            return {}

    c_silent = _make_cookie("silent_drop", "s_val", domain=".ebay.test", secure=False, same_site="no_restriction")
    c_expired = _make_cookie("old_exp", "e_val", domain=".ebay.test")
    c_expired["expires"] = int(time.time()) - 60

    monkeypatch.setattr(cdp, "CDPBrowserSession", FakeSession)
    res = cdp.apply_session_cookies_and_open(pdir, [c_ok, c_host, c_bad, c_silent], urls=[], timeout=2.0)

    assert res["applied"] == 2
    failed_by_name = {e["cookie"]["name"]: e["reason"] for e in res["failed"]}
    assert set(failed_by_name) == {"bad_ns", "silent_drop"}
    assert "SameSite=None" in failed_by_name["bad_ns"]
    assert "SameSite=None" in failed_by_name["silent_drop"]

    # Verify valid __Host- cookie uses `url` without `domain` per CDP spec.
    host_param = next(p for p in seen_single if p["name"] == "__Host-sess")
    assert host_param.get("url") == "https://www.ebay.test/"
    assert "domain" not in host_param

    # Invalid __Host- cookie (secure=False) must NOT be silently upgraded to secure=True or given `url`.
    bad_host = _make_cookie("__Host-insecure", "x", domain="www.ebay.test", path="/", secure=False)
    bad_host_param = cdp._to_cdp_cookie_param(bad_host)
    assert bad_host_param["secure"] is False
    assert "url" not in bad_host_param

    # Single-cookie rejection must also return structured failure (1 CDP call, no raise) AND still open URLs.
    opened_urls: list[str] = []

    class SingleFailSession(FakeSession):
        set_calls = 0

        def call(self, method: str, params: dict | None = None, **_kw):
            if method == "Storage.setCookies":
                SingleFailSession.set_calls += 1
                raise cdp.CDPError("INVALID_COOKIE", "SameSite=None requires Secure")
            if method in ("Page.navigate", "Target.createTarget"):
                opened_urls.append((params or {}).get("url", ""))
            return {}

    monkeypatch.setattr(cdp, "CDPBrowserSession", SingleFailSession)
    res_one = cdp.apply_session_cookies_and_open(pdir, [c_bad], urls=["https://ebay.test/"], timeout=2.0)
    assert res_one["applied"] == 0 and len(res_one["failed"]) == 1
    assert SingleFailSession.set_calls == 1
    assert opened_urls == ["https://ebay.test/"]

    # Already-expired cookie discarded by Chromium must NOT remain stuck in failed/pending.
    class ExpireDropSession(FakeSession):
        def call(self, method: str, params: dict | None = None, **_kw):
            if method == "Storage.getCookies":
                return {"cookies": []}
            return {}

    monkeypatch.setattr(cdp, "CDPBrowserSession", ExpireDropSession)
    res_exp = cdp.apply_session_cookies_and_open(pdir, [c_expired], urls=[], timeout=2.0)
    assert res_exp == {"applied": 0, "failed": []}


def test_issue31_launcher_retains_pending_on_partial_and_total_failure(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    fake_bin = data_dir / "fake-chromium"
    fake_bin.write_text(
        """#!/usr/bin/env python3
import os, signal, socket, sys
from pathlib import Path
if "--version" in sys.argv[1:]:
    print("Chromium 159.0.0.1")
    print("moltskin-disable-local-font-access")
    sys.exit(0)
directory = Path(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--user-data-dir=")))
lock = directory / "SingletonLock"
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
lock.symlink_to(f"{socket.gethostname()}-{os.getpid()}")
try:
    signal.alarm(30)
    signal.pause()
finally:
    lock.unlink(missing_ok=True)
""",
        encoding="utf-8",
    )
    fake_bin.chmod(0o700)
    monkeypatch.setenv("MOLTSKIN_CHROMIUM_BINARY", str(fake_bin))

    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app, headers=headers) as client:
        prof = client.post("/api/v1/profiles", json={"name": "LaunchFail31", "headless": True}).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])
        c_ok = _make_cookie("ok_tok", "1", domain=".ebay.test")
        c_bad = _make_cookie("bad_tok", "2", domain=".ebay.test", secure=False, same_site="no_restriction")
        client.put(f"/api/v1/profiles/{pid}/cookies", json={"mode": "replace", "cookies": [c_ok, c_bad]}).raise_for_status()

        # 1. Partial failure: only bad_tok stays in pending, warning + audit log recorded.
        with monkeypatch.context() as mp:
            mp.setattr(
                cdp,
                "apply_session_cookies_and_open",
                lambda *_a, **_kw: {"applied": 1, "failed": [{"cookie": c_bad, "reason": "SameSite=None"}]},
            )
            res = launcher.launch(pid, actor="test", background=True)
        try:
            assert res["failed_cookie_count"] == 1
            assert res["cookie_warnings"]
            assert [c["name"] for c in cookie_store.read_pending_session_cookies(pdir, strict=True)] == ["bad_tok"]
            with db.session() as conn:
                evt = conn.execute(
                    "SELECT action, detail FROM logs WHERE target_id=? AND action='profile.cookie_inject_partial'",
                    (pid,),
                ).fetchone()
            assert evt is not None and "bad_tok" in evt["detail"]
        finally:
            launcher.stop(res["session_id"], actor="test")

        # 2. Total exception: remaining pending cookie stays intact, warning + audit log recorded.
        with monkeypatch.context() as mp:
            def _boom(*_a, **_kw):
                raise TimeoutError("CDP timeout")
            mp.setattr(cdp, "apply_session_cookies_and_open", _boom)
            res2 = launcher.launch(pid, actor="test", background=True)
        try:
            assert res2["failed_cookie_count"] == 1
            assert res2["cookie_warnings"]
            assert [c["name"] for c in cookie_store.read_pending_session_cookies(pdir, strict=True)] == ["bad_tok"]
            with db.session() as conn:
                evt2 = conn.execute(
                    "SELECT action, detail FROM logs WHERE target_id=? AND action='profile.cookie_inject_failed'",
                    (pid,),
                ).fetchone()
            assert evt2 is not None and "CDP timeout" in evt2["detail"]
        finally:
            launcher.stop(res2["session_id"], actor="test")


def test_issue32_pending_cookies_block_portable_overwrite_on_stop_read_and_export(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    headers = {"Authorization": f"Bearer {get_token()}"}

    with TestClient(main.app, headers=headers) as client:
        prof = client.post("/api/v1/profiles", json={"name": "Issue32Guard"}).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])

        orig_persist = _make_cookie("ebay_auth", "precious_login_token", domain=".ebay.test")
        client.put(f"/api/v1/profiles/{pid}/cookies", json={"mode": "replace", "cookies": [orig_persist]}).raise_for_status()
        assert cookie_store.has_pending_session_cookies(pdir) is True

        # Simulate a running profile whose launch-time CDP injection failed (so browser only has an unrelated/empty cookie).
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
        monkeypatch.setattr(cdp, "export_live_cookies", lambda _d: [_make_cookie("anon", "guest", domain=".ebay.test")])

        # 1. GET /cookies must NOT overwrite portable snapshot or clear pending, and must still surface both!
        listed = client.get(f"/api/v1/profiles/{pid}/cookies").raise_for_status().json()["data"]["cookies"]
        assert {c["name"] for c in listed} == {"ebay_auth", "anon"}
        assert cookie_store.has_pending_session_cookies(pdir) is True
        assert [c["name"] for c in cookie_store._read_portable_chromium_cookies(pdir, strict=True)] == ["ebay_auth"]

        # 2. ai_web_ops export helper must NOT overwrite portable snapshot either!
        with db.session() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
        ai_web_ops._exportable_profile_cookies(row)
        assert [c["name"] for c in cookie_store._read_portable_chromium_cookies(pdir, strict=True)] == ["ebay_auth"]

        # 3. Closing window (_save_portable_snapshot) must refuse to overwrite portable or clear pending!
        assert launcher._save_portable_snapshot(pdir, retry=True) is False
        assert cookie_store.has_pending_session_cookies(pdir) is True
        assert [c["name"] for c in cookie_store._read_portable_chromium_cookies(pdir, strict=True)] == ["ebay_auth"]
        assert [c["name"] for c in cookie_store.read_pending_session_cookies(pdir, strict=True)] == ["ebay_auth"]

        # 4. Once pending is cleared (clean injection), snapshot saving resumes normally.
        cookie_store.clear_pending_session_cookies(pdir)
        assert launcher._save_portable_snapshot(pdir, retry=False) is True
        assert [c["name"] for c in cookie_store._read_portable_chromium_cookies(pdir, strict=True)] == ["anon"]


def test_issue33_and_34_restore_rolls_back_mid_db_copy_and_preserves_failed_rollback(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    headers = {"Authorization": f"Bearer {get_token()}"}

    with TestClient(main.app, headers=headers) as client:
        prof = client.post("/api/v1/profiles", json={"name": "OriginalBeforeRestore"}).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])
        (pdir / "Default").mkdir(parents=True, exist_ok=True)
        (pdir / "Default" / "Preferences").write_text(json.dumps({"marker": "v_backup"}), encoding="utf-8")
        archive = client.get("/api/v1/backup?include_profiles=true").raise_for_status().content

        # Mutate live DB & profile file so we can verify rollback restores "OriginalLive".
        with db.session() as conn:
            conn.execute("UPDATE profiles SET name='OriginalLive' WHERE id=?", (pid,))
        (pdir / "Default" / "Preferences").write_text(json.dumps({"marker": "v_live"}), encoding="utf-8")

    # Issue #34: Concurrent restore rejected while _RESTORE_LOCK is held.
    assert backup._RESTORE_LOCK.acquire(blocking=False)
    try:
        with pytest.raises(ValueError, match="正在进行"):
            backup.restore(archive)
    finally:
        backup._RESTORE_LOCK.release()

    # Issue #34: Mid-_copy_database failure (after partially mutating live DB) MUST roll back from rollback_db!
    real_copy = backup._copy_database
    injected = {"done": False}

    def fail_live_db_copy(src: Path, dst: Path) -> None:
        if dst.resolve() == config.DB_PATH.resolve() and not injected["done"]:
            injected["done"] = True
            # Corrupt/mutate live DB before failing mid-copy!
            real_copy(src, dst)
            raise sqlite3.OperationalError("database or disk is full")
        real_copy(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(backup, "_copy_database", fail_live_db_copy)
        with pytest.raises(backup.BackupRestoreError) as exc_info:
            backup.restore(archive)
    assert exc_info.value.step == "commit_db"
    assert exc_info.value.rolled_back is True
    assert exc_info.value.rollback_path is None
    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        name = conn.execute("SELECT name FROM profiles WHERE id=?", (pid,)).fetchone()[0]
    assert name == "OriginalLive"
    # Clean rollback_root removed when rollback succeeded.
    assert not list(config.DATA_DIR.glob(".restore-rollback-*"))

    # Issue #33 (backup.restore): When rollback itself fails, rollback_root MUST be preserved & reported!
    real_move = backup._atomic_move_file
    calls = {"to_live_prefs": 0}

    def fail_on_second_move_and_rollback(src: Path, dst: Path) -> None:
        if dst.name == "Preferences" and str(pdir) in str(dst):
            calls["to_live_prefs"] += 1
            if calls["to_live_prefs"] == 1:
                raise OSError("simulated swap failure")
            raise OSError("simulated rollback failure")
        real_move(src, dst)

    with monkeypatch.context() as mp:
        mp.setattr(backup, "_atomic_move_file", fail_on_second_move_and_rollback)
        with pytest.raises(backup.BackupRestoreError) as exc_info2:
            backup.restore(archive)
    assert exc_info2.value.rolled_back is False
    rb_path = exc_info2.value.rollback_path
    assert rb_path and Path(rb_path).is_dir()
    assert rb_path in str(exc_info2.value)
    assert any(p.is_file() and "v_live" in p.read_text(encoding="utf-8", errors="ignore") for p in Path(rb_path).rglob("*"))


def test_issue33_local_profile_import_preserves_rollback_on_rollback_failure(data_dir, monkeypatch):
    src_root = data_dir / "adspower_src"
    src_def = src_root / "Default"
    src_def.mkdir(parents=True)
    (src_def / "Bookmarks").write_text(json.dumps({"roots": {}, "version": 1, "src": "new"}), encoding="utf-8")

    dst_root = data_dir / "target_prof"
    dst_def = dst_root / "Default"
    dst_def.mkdir(parents=True)
    (dst_def / "Bookmarks").write_text(json.dumps({"roots": {}, "version": 1, "src": "original"}), encoding="utf-8")

    real_swap = local_profile_import._swap_entry
    state = {"to_dst": 0}

    def fail_swap_and_rollback(src: Path, dst: Path) -> None:
        if dst == dst_def / "Bookmarks":
            state["to_dst"] += 1
            raise OSError("simulated failure on bookmarks swap/rollback")
        real_swap(src, dst)

    monkeypatch.setattr(local_profile_import, "_swap_entry", fail_swap_and_rollback)
    with pytest.raises(local_profile_import.LocalProfileImportError) as exc_info:
        local_profile_import.import_local_profile_dir(dst_root, str(src_root), ["bookmarks"])

    assert exc_info.value.rolled_back is False
    rb_path = exc_info.value.rollback_path
    assert rb_path and Path(rb_path).is_dir()
    assert rb_path in str(exc_info.value)
    assert any(p.is_file() and '"original"' in p.read_text(encoding="utf-8", errors="ignore") for p in Path(rb_path).rglob("*"))


def test_native_chromium159_issue31_32_partial_cookie_injection_and_snapshot_guard(data_dir, disposable_chromium_keychain, monkeypatch):
    if os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1":
        pytest.skip("requires MOLTSKIN_TEST_NATIVE_BROWSERS=1")

    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app, headers=headers) as client:
        prof = client.post(
            "/api/v1/profiles",
            json={"name": "NativeCookie31", "headless": True, "locale_auto": False},
        ).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])

        c_ok = _make_cookie("ebay_ok", "valid_tok_1", domain=".ebay.test", secure=True, same_site="lax")
        c_host_plain = _make_cookie("ebay_host", "plain_host_tok", domain="www.ebay.test", path="/", secure=True, same_site="lax")
        c_host = _make_cookie("__Host-ebay", "host_tok_2", domain="www.ebay.test", path="/", secure=True, same_site="lax")
        c_bad_ns = _make_cookie("ebay_bad_ns", "bad_tok_3", domain=".ebay.test", secure=False, same_site="no_restriction")
        c_bad_host = _make_cookie("__Host-bad", "bad_tok_4", domain="www.ebay.test", path="/", secure=False, same_site="lax")
        client.put(
            f"/api/v1/profiles/{pid}/cookies",
            json={"mode": "replace", "cookies": [c_ok, c_host_plain, c_host, c_bad_ns, c_bad_host]},
        ).raise_for_status()

        launched = launcher.launch(pid, actor="test", background=True)
        sid = launched["session_id"]
        try:
            # Valid + plain host-only + __Host- cookies must be injected into real Chromium 159!
            live = cdp.export_live_cookies(pdir)
            live_map = {c["name"]: c["value"] for c in live}
            print("NATIVE_159_LAUNCHED:", launched)
            print("NATIVE_159_LIVE:", sorted(live_map.keys()))
            assert live_map.get("ebay_ok") == "valid_tok_1"
            assert live_map.get("ebay_host") == "plain_host_tok"
            assert live_map.get("__Host-ebay") == "host_tok_2"

            # Chromium 159 rejects BOTH:
            # - __Host-bad (secure=False) via CDPError ("Invalid cookie fields")
            # - ebay_bad_ns (SameSite=None, secure=False) silently (caught by Storage.getCookies readback!)
            assert "ebay_bad_ns" not in live_map
            assert "__Host-bad" not in live_map
            assert launched.get("failed_cookie_count") == 2
            assert launched.get("cookie_warnings")
            pending_names = {c["name"] for c in cookie_store.read_pending_session_cookies(pdir, strict=True)}
            assert pending_names == {"ebay_bad_ns", "__Host-bad"}
        finally:
            launcher.stop(sid, actor="test")

        # After stop, pending remains and portable snapshot still holds all 5 original imported cookies!
        assert cookie_store.has_pending_session_cookies(pdir) is True
        port_names = {c["name"] for c in cookie_store._read_portable_chromium_cookies(pdir, strict=True)}
        assert port_names == {"ebay_ok", "ebay_host", "__Host-ebay", "ebay_bad_ns", "__Host-bad"}
        with db.session() as conn:
            skip_evt = conn.execute(
                "SELECT action FROM logs WHERE target_id=? AND action='profile.cookie_snapshot_skipped'",
                (pid,),
            ).fetchone()
        assert skip_evt is not None
