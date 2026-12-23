"""Regression tests for GitHub Issues #72, #73, #75, #76, #77, #78, and #80."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from unittest.mock import MagicMock
import zipfile

from cryptography.fernet import Fernet
import pytest

from moltskin.services.core import (
    backup,
    cdp,
    config,
    cookies as cookie_store,
    db,
    extensions_loader,
    launcher,
    secret_store,
    security,
    vault,
)


# ---------------------------------------------------------------------------
# Issue #75: Master key in-process cache + macOS Keychain subprocess timeout
# ---------------------------------------------------------------------------


def test_issue75_macos_keychain_cached_in_process_across_batch(data_dir: Path, monkeypatch):
    secret_store.clear_master_key_cache()
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(secret_store.sys, "platform", "darwin")

    real_key = Fernet.generate_key().decode("ascii")
    ref_path = secret_store.keychain_ref_path()
    ref_path.write_text("keychain:moltskin-test-cache\n", encoding="ascii")

    calls: list[dict] = []

    def _fake_run(cmd, **kwargs):
        calls.append({"cmd": cmd, "timeout": kwargs.get("timeout")})
        return subprocess.CompletedProcess(cmd, 0, stdout=real_key + "\n", stderr="")

    monkeypatch.setattr(secret_store.subprocess, "run", _fake_run)

    # 200 encryptions + 200 decryptions must invoke `security` only ONCE (and with timeout set).
    tokens = [secret_store.encrypt(f"secret-{i}") for i in range(200)]
    plains = [secret_store.decrypt(t) for t in tokens]
    assert plains == [f"secret-{i}" for i in range(200)]
    assert len(calls) == 1
    assert calls[0]["timeout"] == secret_store._OS_KEYRING_TIMEOUT

    # Explicit cache clear forces a reload.
    secret_store.clear_master_key_cache()
    assert secret_store.decrypt(tokens[0]) == "secret-0"
    assert len(calls) == 2

    # External replacement of pointer file invalidates cache automatically via stat fingerprint.
    ref_path.write_text("keychain:moltskin-test-cache-v2\n", encoding="ascii")
    assert secret_store.decrypt(tokens[1]) == "secret-1"
    assert len(calls) == 3
    secret_store.clear_master_key_cache()


def test_issue75_macos_keychain_timeout_fails_closed(data_dir: Path, monkeypatch):
    secret_store.clear_master_key_cache()
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "os")
    monkeypatch.setattr(secret_store.sys, "platform", "darwin")
    secret_store.keychain_ref_path().write_text("keychain:moltskin-timeout\n", encoding="ascii")

    def _timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 5))

    monkeypatch.setattr(secret_store.subprocess, "run", _timeout_run)

    with pytest.raises(secret_store.MasterKeyUnavailableError) as exc_info:
        secret_store.encrypt("hello")
    assert exc_info.value.reason == "keychain_missing"
    secret_store.clear_master_key_cache()


# ---------------------------------------------------------------------------
# Issue #72: Pending cookies containing expired / duplicate entries
# ---------------------------------------------------------------------------


def test_issue72_save_pending_dedups_and_filters_expired(data_dir: Path):
    pdir = data_dir / "profiles" / "pf_c72_save"
    pdir.mkdir(parents=True)
    now = time.time()
    raw = [
        {"name": "sid", "value": "old", "domain": ".Example.com", "path": "/", "expires": now + 3600},
        {"name": "sid", "value": "new", "domain": ".example.com", "path": "/", "expires": now + 3600},
        {"name": "dead", "value": "x", "domain": ".example.com", "path": "/", "expires": now - 10},
        {"name": "sess", "value": "s1", "domain": ".example.com", "path": "/", "expires": -1},
    ]
    count = cookie_store.save_pending_session_cookies(pdir, raw)
    assert count == 2
    saved = cookie_store.read_pending_session_cookies(pdir, strict=True)
    assert [(c["name"], c["value"]) for c in saved] == [("sid", "new"), ("sess", "s1")]


def test_issue72_apply_and_confirm_clears_legacy_duplicate_and_expired_pending(data_dir: Path, monkeypatch):
    pdir = data_dir / "profiles" / "pf_c72_legacy"
    pdir.mkdir(parents=True)
    now = time.time()
    # Write a legacy-style encrypted pending queue containing both duplicates and expired entries
    # (also covers cookies that expire between import and browser launch).
    legacy_pending = [
        cookie_store._normalize_persisted(
            {"name": "tok", "value": "v1", "domain": ".shop.test", "path": "/", "expires": now + 3600}
        ),
        cookie_store._normalize_persisted(
            {"name": "tok", "value": "v2", "domain": ".shop.test", "path": "/", "expires": now + 3600}
        ),
        cookie_store._normalize_persisted(
            {"name": "expired_tok", "value": "gone", "domain": ".shop.test", "path": "/", "expires": now - 60}
        ),
    ]
    encoded = secret_store.encrypt(json.dumps(legacy_pending, ensure_ascii=False))
    assert encoded is not None
    (pdir / cookie_store.PENDING_SESSION_FILENAME).write_text(encoded, encoding="utf-8")

    fake_session = MagicMock()

    def _fake_call(method, params=None, session_id=None):
        if method == "Storage.setCookies":
            return {}
        if method == "Storage.getCookies":
            return {
                "cookies": [
                    {"name": "tok", "value": "v2", "domain": ".shop.test", "path": "/"},
                ]
            }
        return {}

    fake_session.__enter__.return_value.call.side_effect = _fake_call
    monkeypatch.setattr(cdp, "CDPBrowserSession", lambda *a, **kw: fake_session)

    pending = cookie_store.read_pending_session_cookies(pdir, strict=True)
    assert len(pending) == 3

    res = cdp.apply_session_cookies_and_open(pdir, pending)
    assert res == {"applied": 1, "failed": []}

    applied, failed = cookie_store.confirm_pending_result(pdir, pending, res)
    assert applied == 1
    assert failed == []
    assert not cookie_store.has_pending_session_cookies(pdir)


# ---------------------------------------------------------------------------
# Issue #73: Backup restore clean replacement + missing dir warning
# ---------------------------------------------------------------------------


def test_issue73_full_restore_replaces_stale_storage_extensions_and_native_cookies(data_dir: Path):
    db.init_db()
    pid = "pf_b73"
    pdir = config.profile_directory(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    now = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
            "VALUES (?, 'Clean Profile', 'chromium', ?, 'ready', ?, ?)",
            (pid, str(pdir), now, now),
        )

    # Seed Account A state: LocalStorage file + portable encrypted cookies ONLY (no native Cookies DB) + extension A.
    ls_dir = pdir / "Default" / "Local Storage" / "leveldb"
    ls_dir.mkdir(parents=True, exist_ok=True)
    (ls_dir / "acct_a.ldb").write_bytes(b"account-a-ls")
    cookie_store.save_portable_chromium_cookies(
        pdir,
        [{"name": "acct", "value": "A", "domain": ".example.com", "path": "/", "expires": time.time() + 3600}],
    )
    ext_a = config.DATA_DIR / "extensions" / "ext_a" / "manifest.json"
    ext_a.parent.mkdir(parents=True, exist_ok=True)
    ext_a.write_text('{"name":"A"}', encoding="utf-8")

    archive_path = backup.create(include_profiles=True)
    try:
        archive_bytes = archive_path.read_bytes()
    finally:
        shutil.rmtree(archive_path.parent, ignore_errors=True)

    # Pollute live workspace with Account B state (stale LocalStorage, IndexedDB, native Cookies SQLite, stale extension).
    (ls_dir / "acct_b_stale.ldb").write_bytes(b"account-b-residual")
    idb_stale = pdir / "Default" / "IndexedDB" / "stale_b.dat"
    idb_stale.parent.mkdir(parents=True, exist_ok=True)
    idb_stale.write_bytes(b"stale-idb-b")
    native_cookie_db = pdir / "Default" / "Network" / "Cookies"
    native_cookie_db.parent.mkdir(parents=True, exist_ok=True)
    native_cookie_db.write_bytes(b"stale-native-cookies-b")
    ext_stale = config.DATA_DIR / "extensions" / "ext_stale" / "stale.js"
    ext_stale.parent.mkdir(parents=True, exist_ok=True)
    ext_stale.write_text("stale", encoding="utf-8")

    backup.restore(archive_bytes)

    assert (ls_dir / "acct_a.ldb").read_bytes() == b"account-a-ls"
    assert not (ls_dir / "acct_b_stale.ldb").exists()
    assert not idb_stale.exists()
    assert not native_cookie_db.exists()
    assert ext_a.exists()
    assert not ext_stale.exists()


def test_issue73_backup_manifest_records_missing_dirs_for_previously_launched_profiles(data_dir: Path):
    db.init_db()
    now = db.now()
    with db.session() as conn:
        # Previously launched profile whose directory was deleted from disk -> should be flagged
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,last_opened_at,created_at,updated_at) "
            "VALUES ('pf_missing', 'Gone Dir', 'chromium', ?, 'ready', ?, ?, ?)",
            (str(config.profile_directory("pf_missing")), now, now, now),
        )
        # Never-launched profile without a directory yet -> should NOT be falsely flagged
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,last_opened_at,created_at,updated_at) "
            "VALUES ('pf_never', 'Fresh Profile', 'chromium', ?, 'ready', NULL, ?, ?)",
            (str(config.profile_directory("pf_never")), now, now),
        )

    archive_path = backup.create(include_profiles=True)
    try:
        with zipfile.ZipFile(archive_path) as zf:
            manifest = json.loads(zf.read("manifest.json"))
    finally:
        shutil.rmtree(archive_path.parent, ignore_errors=True)

    assert manifest["missing_profile_dirs"] == ["pf_missing"]


# ---------------------------------------------------------------------------
# Issue #76: Concurrency lock between backup restore and profile launch
# ---------------------------------------------------------------------------


def test_issue76_launch_blocked_during_restore_and_restore_rejects_active_sessions(data_dir: Path, monkeypatch):
    db.init_db()
    pid = "pf_lock76"
    pdir = config.profile_directory(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    now = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
            "VALUES (?, 'Lock Test', 'chromium', ?, 'ready', ?, ?)",
            (pid, str(pdir), now, now),
        )

    archive_path = backup.create(include_profiles=False)
    try:
        archive_bytes = archive_path.read_bytes()
    finally:
        shutil.rmtree(archive_path.parent, ignore_errors=True)

    # 1. Active restore blocks launch with 409 BACKUP_RESTORE_IN_PROGRESS
    monkeypatch.setattr(backup, "_RESTORE_ACTIVE", True)
    with pytest.raises(launcher.LaunchError) as exc_info:
        launcher.launch(pid)
    assert exc_info.value.code == "BACKUP_RESTORE_IN_PROGRESS"
    assert exc_info.value.status == 409
    monkeypatch.setattr(backup, "_RESTORE_ACTIVE", False)

    # 2. Active session in DB blocks backup.restore() before mutating live data
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sessions(id, profile_id, state, started_at) VALUES ('ss_busy', ?, 'starting', ?)",
            (pid, now),
        )
    with pytest.raises(ValueError, match="正在运行或启动中"):
        backup.restore(archive_bytes)


# ---------------------------------------------------------------------------
# Issue #77: Vault multi-account per platform in the same profile
# ---------------------------------------------------------------------------


def test_issue77_vault_sync_preserves_multiple_accounts_on_same_platform(data_dir: Path):
    db.init_db()
    pid = "pf_v77"
    vault.sync_profile_platform_credentials(
        pid,
        "Multi X Window",
        [
            {"platform": "x", "username": "alice_x", "password": "pw_alice"},
            {"platform": "x", "username": "bob_x", "password": "pw_bob"},
        ],
    )
    items = [r for r in vault.list_items(profile_id=pid) if r["platform"] == "x"]
    by_user = {r["username"]: vault.reveal_secret(r["id"]) for r in items}
    assert set(by_user) == {"alice_x", "bob_x"}
    assert by_user["alice_x"]["password"] == "pw_alice"
    assert by_user["bob_x"]["password"] == "pw_bob"

    # Updating alice's password must NOT overwrite bob's record
    vault.sync_profile_platform_credentials(
        pid,
        "Multi X Window",
        [{"platform": "x", "username": "alice_x", "password": "pw_alice_v2"}],
    )
    items_after = [r for r in vault.list_items(profile_id=pid) if r["platform"] == "x"]
    by_user_after = {r["username"]: vault.reveal_secret(r["id"]) for r in items_after}
    assert set(by_user_after) == {"alice_x", "bob_x"}
    assert by_user_after["alice_x"]["password"] == "pw_alice_v2"
    assert by_user_after["bob_x"]["password"] == "pw_bob"


# ---------------------------------------------------------------------------
# Issue #78: Extension API prefix cannot downgrade core/admin routes
# ---------------------------------------------------------------------------


def test_issue78_extension_prefixes_cannot_downgrade_core_or_admin_routes(monkeypatch):
    bad_ext = extensions_loader.MoltskinExtension(
        id="untrusted_ext",
        name="Untrusted",
        api_prefixes=(
            "/api/v1/",
            "/api/v1/p",
            "/api/v1/plugins",
            "/api/v1/plugins/load",
            "/api/v1/settings",
            "/api/v1/auth/tokens",
            "/api/v1/../system",
            "/api/v1/pl",
            "/api/v1/foo",
            "/api/v1/my-plugin/",
        ),
    )
    monkeypatch.setattr(extensions_loader, "loaded_extensions", lambda: (bad_ext,))

    prefixes = extensions_loader.allowed_extension_api_prefixes()
    assert "/api/v1/" not in prefixes
    assert "/api/v1" not in prefixes
    assert "/api/v1/p" not in prefixes
    assert "/api/v1/plugins" not in prefixes
    assert "/api/v1/plugins/load" not in prefixes
    assert "/api/v1/settings" not in prefixes
    assert "/api/v1/auth/tokens" not in prefixes
    assert "/api/v1/../system" not in prefixes
    assert "/api/v1/my-plugin" in prefixes

    # Core admin routes stay `admin` (never downgraded to `browser-control`)
    assert security.required_scope_for_request("POST", "/api/v1/plugins/load") == "admin"
    assert security.required_scope_for_request("PUT", "/api/v1/settings") == "admin"
    assert security.required_scope_for_request("POST", "/api/v1/foobar/mutate") == "admin"
    # Legitimate plugin route works with `browser-control`
    assert security.required_scope_for_request("POST", "/api/v1/my-plugin/run") == "browser-control"
    assert security.required_scope_for_request("POST", "/api/v1/my-plugin") == "browser-control"


# ---------------------------------------------------------------------------
# Issue #80: Native-quit macOS sessions skip serial CDP polling
# ---------------------------------------------------------------------------


def test_issue80_native_quit_session_skips_cdp_poll_and_reaps_immediately_on_exit(data_dir: Path, monkeypatch):
    db.init_db()
    with launcher._window_watch_lock:
        launcher._window_watch_state.clear()
        launcher._headless_sessions.clear()
        launcher._native_quit_sessions.clear()

    now = db.now()
    pdir_native = data_dir / "profiles" / "pf_nat80"
    pdir_legacy = data_dir / "profiles" / "pf_leg80"
    pdir_native.mkdir(parents=True)
    pdir_legacy.mkdir(parents=True)
    with db.session() as conn:
        for pid, sid, pdir in (("pf_nat80", "ss_nat80", pdir_native), ("pf_leg80", "ss_leg80", pdir_legacy)):
            conn.execute(
                "INSERT INTO profiles(id,name,engine,user_data_dir,status,headless,last_session_id,created_at,updated_at) "
                "VALUES (?, ?, 'chromium', ?, 'running', 0, ?, ?, ?)",
                (pid, pid, str(pdir), sid, now, now),
            )
            conn.execute(
                "INSERT INTO sessions(id,profile_id,browser_version,pid,state,started_at) "
                "VALUES (?, ?, '159.0.8154.59', ?, 'running', ?)",
                (sid, pid, os.getpid(), now),
            )

    with launcher._window_watch_lock:
        launcher._native_quit_sessions.add("ss_nat80")

    cdp_probed: list[str] = []
    reaped: list[list[str]] = []
    alive_map = {"ss_nat80": True, "ss_leg80": True}

    monkeypatch.setattr(launcher, "_session_alive", lambda row: alive_map[row["id"]])
    monkeypatch.setattr(
        cdp,
        "count_open_pages",
        lambda pdir, timeout=1.2: cdp_probed.append(Path(pdir).name) or 1,
    )
    monkeypatch.setattr(launcher, "reap_stale", lambda *, profile_ids=None: reaped.append(list(profile_ids or [])) or 1)

    try:
        launcher.check_closed_macos_windows(force_platform=True)
        # Native-quit session skipped CDP completely; legacy session still polled.
        assert cdp_probed == ["pf_leg80"]
        assert reaped == []

        # Once the native-quit process exits, watcher reaps it promptly without waiting 15s.
        alive_map["ss_nat80"] = False
        launcher.check_closed_macos_windows(force_platform=True)
        assert reaped == [["pf_nat80"]]
    finally:
        with launcher._window_watch_lock:
            launcher._native_quit_sessions.discard("ss_nat80")
            launcher._window_watch_state.clear()
