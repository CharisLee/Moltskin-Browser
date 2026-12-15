"""Real profile storage and isolated clients. All sample data is a .test UI preference."""

from contextlib import closing
import io
import json
import os
import shutil
import sqlite3
import zipfile

import pytest

from moltskin.services.core import backup, config, cookies, db, launcher, team_sync
from moltskin.services.routers.profiles_routes import NewProfile, create_profile

THEME = {"domain": "example.test", "name": "ui_color", "value": "teal", "expires": 2000000000}


@pytest.fixture
def client_root(data_dir, monkeypatch):
    paths = {k: getattr(config, k).name for k in ("DB_PATH", "PROFILES_DIR", "RUN_DIR", "LOG_DIR", "SELFTEST_DIR", "TOKEN_PATH")}
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")

    def switch(name):
        base = data_dir / name
        monkeypatch.setenv("MOLTSKIN_DATA_DIR", str(base))
        monkeypatch.setattr(config, "DATA_DIR", base)
        for key, filename in paths.items():
            monkeypatch.setattr(config, key, base / filename)
        if not config.DB_PATH.exists():
            db.init_db()
            team_sync.save_config({
                "enabled": True, "provider": "local", "member_name": name, "passphrase": "test-team",
                "local_dir": str(data_dir / "share"), "prefix": "workspace", "lease_ttl_sec": 30,
            })

    switch("A")
    yield switch
    team_sync.release_all_my_locks()


@pytest.fixture
def published(client_root):
    pid = create_profile(NewProfile(name="Preference test"))["data"]["id"]
    cookies.write_cookies(config.profile_directory(pid), [THEME], mode="replace")
    assert team_sync.push_profile(pid)["revision"] == 1
    return pid


def test_empty_revision_cannot_be_republished_by_an_older_client(client_root, published):
    pid = published
    client_root("B")
    assert team_sync.pull_profile(pid)["cookies_applied"] == 1
    client_root("A")
    cookies.write_cookies(config.profile_directory(pid), [], mode="replace")
    assert team_sync.push_profile(pid)["revision"] == 2
    for member in ("C", "B"):
        client_root(member)
        assert team_sync.pull_profile(pid)["revision"] == 2
        assert cookies.read_cookies(config.profile_directory(pid)) == []
        assert team_sync.sync_all()["unchanged"] == 1
    with db.session() as conn:
        conn.execute("UPDATE profiles SET remark='only metadata' WHERE id=?", (pid,))
    assert team_sync.sync_all()["pushed"] == 1
    client_root("C")
    assert team_sync.pull_profile(pid)["revision"] == 3
    assert cookies.read_cookies(config.profile_directory(pid)) == []


@pytest.mark.parametrize("failure", [
    "read", "sqlite", "encrypted", "updated", "corrupt", "incomplete", "missing", "pending", "missing-store",
])
def test_incomplete_source_never_advances_revision_or_exports(published, monkeypatch, failure):
    pid = published
    root = config.profile_directory(pid)
    db_path = cookies.chromium_cookies_path(root)
    snapshot = root / cookies.CHROMIUM_PORTABLE_FILENAME
    if failure == "read":
        def fail(*args, **kw):
            raise OSError("private-value")
        monkeypatch.setattr(cookies, "read_cookies", fail)
    elif failure == "sqlite":
        db_path.write_bytes(b"bad database")
    elif failure in ("encrypted", "updated"):
        future_utc = cookies._chromium_now_utc() + 60_000_000
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                "INSERT INTO cookies ("
                "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
                "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
                "is_persistent, priority, samesite, source_scheme, source_port, "
                "last_update_utc, source_type, has_cross_site_ancestor"
                ") VALUES (?, ?, '', ?, '', X'0102', '/', ?, 0, 0, ?, 1, 1, 1, -1, 1, 80, ?, 1, 0)",
                (
                    future_utc,
                    THEME["domain"],
                    THEME["name"],
                    cookies._unix_to_chromium_utc(THEME["expires"]),
                    future_utc,
                    future_utc,
                ),
            )
            conn.commit()
        if failure == "encrypted":
            snapshot.unlink()
    elif failure == "corrupt":
        snapshot.write_bytes(b"enc:v1:damaged")
    elif failure == "pending":
        (root / cookies.PENDING_SESSION_FILENAME).write_bytes(b"enc:v1:damaged")
    elif failure == "missing-store":
        db_path.unlink()
        snapshot.unlink()
    elif failure == "incomplete":
        from moltskin.services.core import secret_store
        snapshot.write_text(secret_store.encrypt(json.dumps([THEME, None])))
    else:
        root.rename(root.with_name("moved"))
    for operation in (lambda: team_sync.push_profile(pid, force=True),
                      lambda: team_sync.export_profile_bundle(pid, "for-tests")):
        with pytest.raises(team_sync.TeamSyncError) as error:
            operation()
        assert "private-value" not in str(error.value)
    assert team_sync.remote_revision(pid)["revision"] == 1
    assert team_sync.sync_all()["errors"]
    assert team_sync._current_token(pid) is None
    assert team_sync.export_profile_bundle(pid, "for-tests", include_state=False)[0]


def _archive(contents):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for filename, content in contents.items():
            archive.writestr(filename, content)
    return out.getvalue()


@pytest.mark.parametrize("failure", ["bad-json", "object", "bad-row", "write", "skipped", "file", "baseline", "legacy-empty"])
def test_failed_restore_rolls_back_files_config_and_sync_baseline(published, monkeypatch, failure):
    pid = published
    root = config.profile_directory(pid)
    before = team_sync._local_sync_info(pid)
    manifest, _ = team_sync._build_profile_manifest(pid, revision=2)
    manifest["profile"]["name"] = "Must roll back"
    prefs = root / "Default/Preferences"
    prefs.write_text("previous")
    payload = {"bad-json": "{", "object": "{}", "bad-row": "[null]", "legacy-empty": "[]"}.get(
        failure, json.dumps([dict(THEME, value="amber")]))
    archive = _archive({"cookies.json": payload, "state/Default/Preferences": "after"})

    def fail(*args, **kw):
        raise OSError("simulated I/O error")

    if failure == "write":
        monkeypatch.setattr(cookies, "write_cookies", fail)
    if failure == "skipped":
        monkeypatch.setattr(cookies, "write_cookies", lambda *args, **kw: {"applied": 1})
    if failure == "file":
        replace = os.replace

        def fail_once(src, dst):
            if dst == prefs:
                monkeypatch.setattr(os, "replace", replace)
                fail()
            replace(src, dst)
        monkeypatch.setattr(os, "replace", fail_once)
    if failure == "baseline":
        monkeypatch.setattr(team_sync, "_current_local_hash", fail)
    with pytest.raises(team_sync.TeamSyncError):
        team_sync._upsert_profile_from_manifest(manifest, archive)
    assert team_sync._local_sync_info(pid) == before
    assert prefs.read_text() == "previous"
    assert [r["value"] for r in cookies.read_cookies(root)] == ["teal"]


def test_confirmed_empty_close_clears_snapshot_failed_close_preserves_it(data_dir, monkeypatch):
    cookies.save_portable_chromium_cookies(data_dir, [THEME])
    path = data_dir / cookies.CHROMIUM_PORTABLE_FILENAME
    original = path.read_bytes()

    def fail(*args):
        raise TimeoutError

    monkeypatch.setattr(launcher.cdp, "export_live_cookies", fail)
    launcher._save_portable_snapshot(data_dir, retry=False)
    assert path.read_bytes() == original
    monkeypatch.setattr(launcher.cdp, "export_live_cookies", lambda *args: [])
    launcher._save_portable_snapshot(data_dir, retry=False)
    assert not path.exists()


def test_atomic_snapshot_survives_disk_error_and_bad_rows(data_dir, monkeypatch):
    cookies.save_portable_chromium_cookies(data_dir, [THEME])
    path = data_dir / cookies.CHROMIUM_PORTABLE_FILENAME
    original = path.read_bytes()

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        cookies.save_portable_chromium_cookies(data_dir, [dict(THEME, value="amber")])
    with pytest.raises(cookies.CookieImportError):
        cookies.save_portable_chromium_cookies(data_dir, [dict(THEME, value="amber"), {}])
    assert path.read_bytes() == original
    assert not list(data_dir.glob(".moltskin-*.tmp*"))


@pytest.fixture
def interrupted(client_root, published, monkeypatch):
    pid, sid = published, "ss_interrupted"
    token = team_sync.on_before_launch(pid)
    assert team_sync._stop_heartbeat(pid, token) == token
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running',last_session_id=?,remark='unverified' WHERE id=?", (sid, pid))
        conn.execute("INSERT INTO sessions(id,profile_id,pid,state,started_at) VALUES (?,?,1234567,'running',?)",
                     (sid, pid, db.now()))
        conn.execute("INSERT INTO session_runtime(session_id,owner_pid,lease_hash) VALUES (?,?,?)",
                     (sid, 1234568, team_sync.session_lease_hash(sid, token)))
    monkeypatch.setattr(launcher, "_session_alive", lambda row: True)
    monkeypatch.setattr(launcher, "_pid_alive", lambda _pid: False)
    monkeypatch.setattr(launcher.chromium, "owns_lock", lambda path, pid: True)
    cfg = team_sync.get_decrypted_config()
    with team_sync._open_storage(cfg) as storage:
        try:
            yield pid, sid, token, storage
        finally:
            team_sync._stop_heartbeat(pid)


def test_restart_renews_exact_lease_and_releases_on_managed_close(interrupted):
    pid, sid, token, storage = interrupted
    key = team_sync._lock_key(pid)
    previous = json.loads(storage.get_bytes(key))
    assert launcher.cleanup_orphans() == 0
    renewed = json.loads(storage.get_bytes(key))
    assert team_sync._current_token(pid) == renewed["lock_token"] == token
    assert renewed["heartbeat_at"] > previous["heartbeat_at"]
    with pytest.raises(team_sync.TeamSyncError) as locked:
        team_sync.acquire_lock(pid)
    assert locked.value.code == "TEAM_PROFILE_LOCKED"
    launcher._finish_session(sid, pid, "stopped")
    team_sync.release_all_my_locks()
    assert team_sync.remote_revision(pid)["revision"] == 2
    assert storage.get_bytes(key) is None


@pytest.mark.parametrize("mode", ["expired", "same-device-successor", "changed-pid", "missing-proof", "no-lock"])
def test_unverified_restart_cannot_reacquire_or_upload(interrupted, mode, monkeypatch):
    pid, sid, token, storage = interrupted
    key = team_sync._lock_key(pid)
    record = json.loads(storage.get_bytes(key))
    if mode == "expired":
        record["heartbeat_at"] = "2000-01-01T00:00:00+00:00"
    if mode == "same-device-successor":
        record["lock_token"] = "other-incarnation"
    if mode == "changed-pid":
        monkeypatch.setattr(launcher.chromium, "owns_lock", lambda *_: False)
    if mode == "missing-proof":
        with db.session() as conn:
            conn.execute("DELETE FROM session_runtime WHERE session_id=?", (sid,))
    if mode == "no-lock":
        storage.delete(key)
    else:
        storage.put_bytes(key, json.dumps(record).encode())
    before = storage.get_bytes(key)
    launcher.cleanup_orphans()
    assert team_sync._current_token(pid) is None
    assert team_sync.get_sync_status()["profiles"][pid]["last_error"]
    launcher._finish_session(sid, pid, "stopped")
    team_sync.release_all_my_locks()
    assert storage.get_bytes(key) == before
    assert team_sync.remote_revision(pid)["revision"] == 1
    if mode in ("expired", "no-lock"):
        assert team_sync.sync_all()["errors"]
        assert team_sync.remote_revision(pid)["revision"] == 1


@pytest.mark.parametrize("failure", ["changed-address", "changed-proxy", "port-in-use"])
def test_proxy_recovery_failure_holds_the_original_lease_until_close(interrupted, monkeypatch, failure):
    import socket

    from moltskin.services.routers.proxies import ProxyCreate, create_proxy

    pid, sid, token, storage = interrupted
    proxy = create_proxy(ProxyCreate(
        name="Test", host="127.0.0.1", port=12345, protocol="http", username="test", password="fixture",
    ))["data"]
    with socket.socket() as occupied:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET proxy_id=? WHERE id=?", (proxy["id"], pid))
            conn.execute("UPDATE sessions SET pid=? WHERE id=?", (os.getpid(), sid))
            row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy["id"],)).fetchone()
            conn.execute("UPDATE session_runtime SET bridge_port=?,proxy_hash=? WHERE session_id=?",
                         (port, launcher._proxy_hash(row), sid))
            if failure == "changed-proxy":
                conn.execute("UPDATE proxies SET port=23456 WHERE id=?", (proxy["id"],))
        if failure != "port-in-use":
            occupied.close()
        address = 0 if failure == "changed-address" else port
        monkeypatch.setattr(launcher.host_platform, "process_command",
                            lambda _: f"browser --proxy-server=http://127.0.0.1:{address}")
        launcher.cleanup_orphans()
        assert team_sync._current_token(pid) == token
        assert sid not in launcher._active_bridges
        assert team_sync.get_sync_status()["profiles"][pid]["needs_review"]
        launcher._finish_session(sid, pid, "stopped")
    team_sync.release_all_my_locks()
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync.remote_revision(pid)["revision"] == 1


def test_unrequested_termination_never_advances_remote_revision(interrupted):
    pid, sid, token, storage = interrupted
    assert launcher.cleanup_orphans() == 0
    launcher._finish_session(sid, pid, "stopped", observed_exit=True, clean_exit=False)
    team_sync.release_all_my_locks()
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync.remote_revision(pid)["revision"] == 1
    assert team_sync.get_sync_status()["profiles"][pid]["needs_review"]


def test_local_only_window_keeps_the_backup_guard_until_a_confirmed_close(published):
    team_sync.save_config({"enabled": False})
    for i, pending in enumerate((1, 0)):
        sid = f"local-{i}"
        with db.session() as conn:
            conn.execute("UPDATE profiles SET last_session_id=?, status='running' WHERE id=?", (sid, published))
            conn.execute("INSERT INTO sessions(id,profile_id,state,started_at) VALUES (?,?,'stopping',?)",
                         (sid, published, db.now()))
            conn.execute("INSERT INTO session_runtime(session_id,owner_pid,snapshot_pending) VALUES (?,?,?)",
                         (sid, os.getpid(), pending))
        launcher._finish_session(sid, published, "stopped")
        assert team_sync.get_sync_status()["profiles"][published]["needs_review"] is bool(pending)
        if pending:
            with pytest.raises(cookies.CookieSnapshotError):
                backup.create(include_profiles=True)
            with pytest.raises(team_sync.TeamSyncError):
                team_sync.export_profile_bundle(published, "test")
    archive = backup.create(include_profiles=True)
    shutil.rmtree(archive.parent)
    assert team_sync.export_profile_bundle(published, "test")[0]


@pytest.mark.parametrize("copy", ["cookies", "profile"])
def test_unconfirmed_local_copy_cannot_overwrite_another_window(published, copy):
    from fastapi import HTTPException
    from moltskin.services.routers.backup_sync import sync_profile_state
    from moltskin.services.routers.cookies import copy_cookies

    target = create_profile(NewProfile(name="Keep my settings"))["data"]["id"]
    directory = config.profile_directory(target)
    cookies.write_cookies(directory, [dict(THEME, value="original")], mode="replace")
    team_sync._record_sync_error(published, "save failed", needs_review=True)
    with pytest.raises(HTTPException) as exc:
        if copy == "cookies":
            copy_cookies(target, published, mode="replace")
        else:
            sync_profile_state(target, published)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "SYNC_REVIEW_REQUIRED"
    assert [r["value"] for r in cookies.read_cookies(directory)] == ["original"]


def _start_and_abandon_test_window(root, pid, sender):
    """Only the fresh test supervisor exits. The parent owns cleanup."""
    from moltskin._platforms import current
    from moltskin.services.core import chromium

    assert config.DATA_DIR.resolve() == root.resolve()
    prepare = chromium.prepare_launch

    def isolated(*args, **kwargs):
        command, version = prepare(*args, **kwargs)
        command[1:1] = current.disposable_keychain_args()
        return command, version

    chromium.prepare_launch = isolated
    result = launcher.launch(pid, background=True)
    sid = result["session_id"]
    sender.send((sid, launcher.status(pid)["pid"], launcher._active_bridges[sid].port))
    sender.close()
    os._exit(0)


@pytest.mark.skipif(os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="requires installed Chromium")
def test_native_restart_reconnects_the_original_browser_and_proxy(client_root):
    from http.client import HTTPConnection
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import multiprocessing
    import threading

    from moltskin.services.routers.proxies import ProxyCreate, create_proxy

    received = threading.Event()

    class Sink(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "http://restart.route.test/status" or not self.headers.get("Proxy-Authorization"):
                self.send_error(403)
                return
            received.set()
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, *args):
            pass

    ctx = multiprocessing.get_context("spawn")
    with ThreadingHTTPServer(("127.0.0.1", 0), Sink) as site:
        thread = threading.Thread(target=site.serve_forever, daemon=True)
        thread.start()
        proxy_id = create_proxy(ProxyCreate(
            name="Test proxy", host="127.0.0.1", port=site.server_port,
            protocol="http", username="test", password="fixture",
        ))["data"]["id"]
        pid = create_profile(NewProfile(
            name="Recovery", proxy_id=proxy_id, locale_auto=False, headless=True, startup_page="blank",
        ))["data"]["id"]
        assert team_sync.push_profile(pid)["revision"] == 1
        reader, sender = ctx.Pipe(duplex=False)
        job = ctx.Process(target=_start_and_abandon_test_window, args=(config.DATA_DIR, pid, sender))
        job.start()
        sender.close()
        try:
            assert reader.poll(45)
            sid, browser_pid, port = reader.recv()
            job.join(10)
            assert job.exitcode == 0
            before = team_sync.list_locks()[pid]
            assert launcher.cleanup_orphans() == 0
            assert launcher.status(pid)["pid"] == browser_pid
            assert launcher._active_bridges[sid].port == port
            assert team_sync._current_token(pid) == before["lock_token"]
            client = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                client.request("GET", "http://restart.route.test/status")
                assert client.getresponse().status == 403
                assert not received.is_set()
            finally:
                client.close()
            launcher.cdp.navigate(config.profile_directory(pid), "http://restart.route.test/status", timeout=10)
            assert received.wait(3)
            assert team_sync.remote_revision(pid)["revision"] == 1
        finally:
            if job.is_alive():
                job.terminate()
                job.join(5)
            reader.close()
            launcher.stop_all_active()
            team_sync.release_all_my_locks()
            site.shutdown()
            thread.join(5)
        assert pid not in team_sync.list_locks()
        assert team_sync.remote_revision(pid)["revision"] == 2


def test_failed_snapshot_does_not_publish_but_releases_original_lease(interrupted):
    pid, sid, token, storage = interrupted
    launcher.cleanup_orphans()
    with db.session() as conn:
        conn.execute("UPDATE session_runtime SET snapshot_pending=1 WHERE session_id=?", (sid,))
    launcher._finish_session(sid, pid, "stopped")
    team_sync.release_all_my_locks()
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync.remote_revision(pid)["revision"] == 1
    assert team_sync.get_sync_status()["profiles"][pid]["last_error"]
    assert team_sync.get_sync_status()["profiles"][pid]["needs_review"]
    assert team_sync.sync_all()["errors"]
    with pytest.raises(team_sync.TeamSyncError) as exc:
        team_sync.push_profile(pid, force=True)
    assert exc.value.code == "SYNC_REVIEW_REQUIRED"
    with pytest.raises(team_sync.TeamSyncError, match="暂停"):
        team_sync.export_profile_bundle(pid, "test")
    bundle, _ = team_sync.export_profile_bundle(pid, "test", include_state=False)
    team_sync.import_profile_bundle(bundle, "test", mode="auto")
    assert team_sync.get_sync_status()["profiles"][pid]["needs_review"]
    with pytest.raises(cookies.CookieSnapshotError):
        backup.create(include_profiles=True)
    assert team_sync.pull_profile(pid)["revision"] == 1
    assert not team_sync.get_sync_status()["profiles"][pid]["needs_review"]
    assert team_sync.sync_all()["unchanged"] == 1


@pytest.mark.parametrize("missing_runtime", [False, True])
def test_delayed_exit_cannot_publish_or_release_a_successor(interrupted, missing_runtime):
    pid, sid, token, storage = interrupted
    successor = team_sync.acquire_lock(pid, force=True)["lock_token"]
    if missing_runtime:
        with db.session() as conn:
            conn.execute("DELETE FROM session_runtime WHERE session_id=?", (sid,))
    launcher._finish_session(sid, pid, "stopped")
    with team_sync._heartbeat_lock:
        job = team_sync._pending_closes.get(pid)
    if job:
        job.join(3)
    assert team_sync._current_token(pid) == successor
    assert team_sync.remote_revision(pid)["revision"] == 1
    assert team_sync.release_lock(pid, expected_token=successor)["released"]


def test_interrupted_replace_never_discards_the_last_good_file(published, monkeypatch):
    pid = published
    root = config.profile_directory(pid)
    prefs = root / "Default/Preferences"
    prefs.write_bytes(b"last known good")
    manifest, _ = team_sync._build_profile_manifest(pid, revision=2)
    archive = _archive({"cookies.json": json.dumps([THEME]), "state/Default/Preferences": b"replacement"})
    replace = os.replace

    def cannot_restore(src, dst):
        if dst == prefs:
            raise OSError("device unavailable")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", cannot_restore)
    with pytest.raises(team_sync.TeamSyncError) as error:
        team_sync._upsert_profile_from_manifest(manifest, archive)
    assert error.value.code == "SYNC_ROLLBACK_FAILED"
    assert [p.read_bytes() for p in root.glob(".sync-*/previous/Default/Preferences")] == [b"last known good"]
    assert team_sync._local_sync_info(pid)["remote_rev"] == 1
    with pytest.raises(team_sync.TeamSyncError):
        team_sync.push_profile(pid, force=True)
    assert team_sync.remote_revision(pid)["revision"] == 1


def test_corrupt_full_backup_is_rejected_before_live_db_changes(published):
    archive = backup.create(include_profiles=True)
    try:
        with zipfile.ZipFile(archive) as source:
            entries = {name: source.read(name) for name in source.namelist()}
    finally:
        shutil.rmtree(archive.parent)
    path = f"profiles/{published}/{cookies.CHROMIUM_PORTABLE_FILENAME}"
    assert path in entries
    entries[path] = b"enc:v1:invalid"
    with db.session() as conn:
        conn.execute("UPDATE profiles SET name='Keep this' WHERE id=?", (published,))
    with pytest.raises(cookies.CookieSnapshotError):
        backup.restore(_archive(entries))
    assert team_sync._local_sync_info(published)["name"] == "Keep this"
    assert not config.DB_PATH.with_suffix(".db.bak").exists()


def test_full_restore_replaces_cookie_files_as_one_set(published):
    root = config.profile_directory(published)
    cookies.write_cookies(root, [], mode="replace")
    archive = backup.create(include_profiles=True)
    try:
        cookies.write_cookies(root, [THEME, dict(THEME, name="session_theme", expires=-1)], mode="replace")
        cookies.chromium_cookies_path(root).rename(root / "Default/Cookies")
        assert (root / cookies.PENDING_SESSION_FILENAME).exists()
        backup.restore(archive.read_bytes())
        assert cookies.read_cookies(root, strict=True) == []
        for filename in (cookies.PENDING_SESSION_FILENAME, cookies.CHROMIUM_PORTABLE_FILENAME, "Default/Cookies"):
            assert not (root / filename).exists()
    finally:
        shutil.rmtree(archive.parent)


def test_full_backup_includes_committed_wal_changes(published):
    root = config.profile_directory(published)
    cookies.clear_pending_session_cookies(root)
    with closing(sqlite3.connect(cookies.chromium_cookies_path(root))) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        now_utc = cookies._chromium_now_utc()
        conn.execute(
            "INSERT INTO cookies ("
            "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
            "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
            "is_persistent, priority, samesite, source_scheme, source_port, "
            "last_update_utc, source_type, has_cross_site_ancestor"
            ") VALUES (?, ?, '', ?, 'amber', X'', '/', ?, 0, 0, ?, 1, 1, 1, -1, 1, 80, ?, 1, 0)",
            (now_utc, THEME["domain"], THEME["name"], cookies._unix_to_chromium_utc(THEME["expires"]), now_utc, now_utc),
        )
        conn.commit()
        cookies.save_portable_chromium_cookies(root, [dict(THEME, value="amber")])
        archive = backup.create(include_profiles=True)
    try:
        with zipfile.ZipFile(archive) as src:
            # Backup must scrub plaintext WAL rows from archived SQLite (0 plaintext bytes!)
            for member in src.namelist():
                assert b"amber" not in src.read(member), f"plaintext cookie leaked in {member}"
            extracted = src.extract(f"profiles/{published}/Default/Network/Cookies", archive.parent)
        with closing(sqlite3.connect(extracted)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM cookies WHERE value != ''").fetchone()[0] == 0
        # Yet restoring the archive faithfully recovers the committed WAL value via encrypted snapshots!
        cookies.write_cookies(root, [], mode="replace")
        backup.restore(archive.read_bytes())
        assert [c["value"] for c in cookies.read_cookies(root, strict=True)] == ["amber"]
    finally:
        shutil.rmtree(archive.parent)


@pytest.mark.parametrize("bad", [None, {}, {"cookies": None}, {"cookies": [None]}, {"cookies": [{"name": "incomplete"}]}])
def test_missing_or_malformed_browser_response_does_not_mean_empty(data_dir, monkeypatch, bad):
    from unittest.mock import MagicMock
    session = MagicMock()
    session.__enter__.return_value.call.return_value = bad
    monkeypatch.setattr(launcher.cdp, "CDPBrowserSession", lambda *args, **kwargs: session)
    cookies.save_portable_chromium_cookies(data_dir, [THEME])
    assert not launcher._save_portable_snapshot(data_dir, retry=False)
    assert len(cookies.read_cookies(data_dir)) == 1


def test_native_chips_partitioned_cookies_do_not_block_snapshot_sync_or_backup(published, monkeypatch):
    from unittest.mock import MagicMock

    root = config.profile_directory(published)
    # Simulate a profile whose launch-time pending cookies were already injected cleanly (Issue #32).
    cookies.clear_pending_session_cookies(root)
    chips_cookie = {
        "name": "__cf_bm",
        "value": "partitioned-embed",
        "domain": ".cloudflare.test",
        "path": "/",
        "expires": 1999999999,
        "secure": True,
        "httpOnly": True,
        "sameSite": "None",
        "partitionKey": {"topLevelSite": "https://example.test", "hasCrossSiteAncestor": True},
    }
    session = MagicMock()
    session.__enter__.return_value.call.return_value = {"cookies": [dict(THEME, value="cobalt"), chips_cookie]}
    monkeypatch.setattr(launcher.cdp, "CDPBrowserSession", lambda *args, **kwargs: session)
    assert launcher._save_portable_snapshot(root, retry=False)

    # Simulate real Chromium storing a native encrypted CHIPS row alongside the
    # updated OS-encrypted unpartitioned cookie in Default/Network/Cookies.
    with closing(sqlite3.connect(cookies.chromium_cookies_path(root))) as conn, conn:
        conn.execute(
            "INSERT INTO cookies ("
            "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
            "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
            "is_persistent, priority, samesite, source_scheme, source_port, "
            "last_update_utc, source_type, has_cross_site_ancestor"
            ") VALUES (1, ?, '', ?, '', X'763130cafebabe', "
            "'/', ?, 0, 0, 1, 1, 1, 1, -1, 1, 80, 1, 1, 0)",
            (THEME["domain"], THEME["name"], cookies._unix_to_chromium_utc(THEME["expires"])),
        )
        conn.execute(
            "INSERT INTO cookies ("
            "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
            "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
            "is_persistent, priority, samesite, source_scheme, source_port, "
            "last_update_utc, source_type, has_cross_site_ancestor"
            ") VALUES (1, '.cloudflare.test', 'https://example.test', '__cf_bm', '', X'763130deadbeef', "
            "'/', 14000000000000000, 1, 1, 1, 1, 1, 1, 0, 2, 443, 1, 1, 1)"
        )

    strict_items = cookies.read_cookies(root, strict=True)
    assert [c["value"] for c in strict_items] == ["cobalt"]
    assert team_sync.push_profile(published)["revision"] == 2
    archive = backup.create(include_profiles=True)
    try:
        assert archive.is_file()
    finally:
        shutil.rmtree(archive.parent)


@pytest.mark.skipif(os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="requires installed Chromium")
def test_native_direct_exit_panel_confirmation_and_explicit_clear(client_root, disposable_chromium_keychain):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import time

    class PreferenceSite(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            if self.path in ("/theme", "/other", "/clear"):
                color = "amber" if self.path == "/other" else "teal"
                age = 0 if self.path == "/clear" else 1800
                self.send_header("Set-Cookie", f"ui_color={color}; Path=/; Max-Age={age}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, *args):
            pass

    pid = create_profile(NewProfile(name="Exit test", locale_auto=False, headless=True, startup_page="blank"))["data"]["id"]
    root = config.profile_directory(pid)
    assert team_sync.push_profile(pid)["revision"] == 1

    def visit(path, *, external):
        sid = launcher.launch(pid, background=True)["session_id"]
        try:
            launcher.cdp.navigate(root, f"http://127.0.0.1:{site.server_port}/{path}", timeout=10)
            if external:
                assert launcher.cdp.close_browser(root)
            else:
                launcher.stop(sid)
            deadline = time.monotonic() + 15
            while team_sync._current_token(pid):
                assert time.monotonic() < deadline, "window did not finish its handoff"
                time.sleep(0.05)
        finally:
            launcher.stop(sid)
            team_sync.release_all_my_locks()
        return team_sync.get_sync_status()["profiles"][pid]

    with ThreadingHTTPServer(("127.0.0.1", 0), PreferenceSite) as site:
        thread = threading.Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            for url, value in (("theme", "teal"), ("other", "amber")):
                rev = team_sync.remote_revision(pid)["revision"]
                status = visit(url, external=True)
                if status["last_error"]:
                    assert status["remote_rev"] == rev
                    assert status["needs_review"]
                    assert team_sync.sync_all()["errors"]
                else:
                    # On platforms with readable rows, publication must contain the new value.
                    assert [r["value"] for r in cookies.read_cookies(root, strict=True)] == [value]
                confirmed = visit("check", external=False)
                assert confirmed["last_error"] == ""
                assert not confirmed["needs_review"]
                assert confirmed["remote_rev"] == status["remote_rev"] + 1
                assert [r["value"] for r in cookies.read_cookies(root, strict=True)] == [value]
            cleared = visit("clear", external=True)
            assert cleared["last_error"] == ""
            assert cleared["remote_rev"] == confirmed["remote_rev"] + 1
            assert cookies.read_cookies(root, strict=True) == []
            client_root("B")
            assert team_sync.pull_profile(pid)["cookies_applied"] == 0
        finally:
            site.shutdown()
            thread.join(5)
