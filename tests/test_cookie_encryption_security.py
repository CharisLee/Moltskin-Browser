"""Issue #25 security proofs: zero plaintext Cookie SQLite rows on disk & in backups.

Covers:
1. Cookie import writes zero plaintext cookie bytes to SQLite or disk, fails closed on missing master key.
2. Legacy plaintext Cookie SQLite DBs (including WAL) are auto-migrated & VACUUM-wiped on app startup.
3. Backups scrub any legacy plaintext rows (0 plaintext bytes in zip) and support passphrase-wrapped keys via API.
4. Native Chromium 159 full E2E: import -> 0 plaintext on disk -> launch -> HTTP receives cookies ->
   clean stop (Chromium OS-encrypted SQLite, 0 plaintext) -> relaunch persists -> passphrase backup
   (0 plaintext in zip) -> cross-root restore with fresh master key -> 0 plaintext on disk ->
   relaunch on Chromium 159 still sends login cookie!
"""

from __future__ import annotations

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import threading
import time
import zipfile

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import backup, config, cookies as cookie_store, db, launcher, main, secret_store
from moltskin.services.core.security import get_token


def _seed_legacy_plaintext_cookie_db(profile_dir: Path, *, name: str, value: str, domain: str = ".vault.test", wal: bool = False) -> Path:
    db_path = cookie_store.chromium_cookies_path(profile_dir)
    db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    now_utc = cookie_store._chromium_now_utc()
    exp_utc = cookie_store._unix_to_chromium_utc(time.time() + 7200)
    with closing(sqlite3.connect(db_path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.executescript(cookie_store.CHROMIUM_SCHEMA)
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('version', '24')")
        conn.execute(
            "INSERT INTO cookies ("
            "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
            "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
            "is_persistent, priority, samesite, source_scheme, source_port, "
            "last_update_utc, source_type, has_cross_site_ancestor"
            ") VALUES (?, ?, '', ?, ?, X'', '/', ?, 1, 1, ?, 1, 1, 1, 1, 2, 443, ?, 1, 0)",
            (now_utc, domain, name, value, exp_utc, now_utc, now_utc),
        )
        conn.commit()
    return db_path


def _assert_no_raw_secret_in_dir(root: Path, secret: bytes) -> None:
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            assert secret not in data, f"Raw plaintext secret found in {path}"


def test_import_writes_zero_plaintext_cookies_to_disk_and_fails_closed(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app, headers=headers) as client:
        prof = client.post("/api/v1/profiles", json={"name": "VaultZeroPlaintext"}).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])

        client.put(
            f"/api/v1/profiles/{pid}/cookies",
            json={
                "mode": "replace",
                "cookies": [
                    {
                        "name": "auth_persist",
                        "value": "ultra_secret_token_25",
                        "domain": ".vault.test",
                        "path": "/",
                        "expires": int(time.time()) + 7200,
                        "secure": True,
                        "httpOnly": True,
                        "sameSite": "lax",
                    },
                    {
                        "name": "auth_sess",
                        "value": "ephemeral_sess_25",
                        "domain": ".vault.test",
                        "path": "/",
                        "expires": -1,
                        "secure": True,
                        "httpOnly": True,
                        "sameSite": "lax",
                    },
                ],
            },
        ).raise_for_status()

        # Zero plaintext secret bytes anywhere on disk in the profile directory!
        _assert_no_raw_secret_in_dir(pdir, b"ultra_secret_token_25")
        _assert_no_raw_secret_in_dir(pdir, b"ephemeral_sess_25")

        db_path = cookie_store.chromium_cookies_path(pdir)
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM cookies WHERE value != ''").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM cookies").fetchone()[0] == 0

        for fname in (cookie_store.CHROMIUM_PORTABLE_FILENAME, cookie_store.PENDING_SESSION_FILENAME):
            raw_text = (pdir / fname).read_text(encoding="utf-8").strip()
            assert secret_store.is_encrypted(raw_text)

        listed = client.get(f"/api/v1/profiles/{pid}/cookies").raise_for_status().json()["data"]["cookies"]
        assert {c["name"]: c["value"] for c in listed} == {
            "auth_persist": "ultra_secret_token_25",
            "auth_sess": "ephemeral_sess_25",
        }

        # Fail-closed check: if master key is unavailable, write_cookies fails BEFORE touching existing snapshots!
        def fail_encrypt(*_a, **_kw):
            raise secret_store.MasterKeyUnavailableError("simulated missing keychain")

        with monkeypatch.context() as mp:
            mp.setattr(secret_store, "encrypt", fail_encrypt)
            with pytest.raises(secret_store.MasterKeyUnavailableError):
                cookie_store.write_chromium_cookies(
                    pdir,
                    [{"name": "other", "value": "should_not_write", "domain": ".vault.test", "path": "/"}],
                    mode="replace",
                )
        after = cookie_store.read_cookies(pdir, strict=True)
        assert {c["name"]: c["value"] for c in after} == {
            "auth_persist": "ultra_secret_token_25",
            "auth_sess": "ephemeral_sess_25",
        }


def test_legacy_plaintext_cookie_db_auto_migrated_and_vacuum_wiped_on_startup(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    pid = "pf_legacy_v109"
    pdir = config.profile_directory(pid)
    pdir.mkdir(mode=0o700, parents=True)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles(id,name,engine,user_data_dir,status,created_at,updated_at) "
            "VALUES (?,?,?,?, 'ready', ?, ?)",
            (pid, "Legacy v109", "chromium", str(pdir), db.now(), db.now()),
        )

    db_path = _seed_legacy_plaintext_cookie_db(
        pdir, name="legacy_sid", value="legacy_v109_secret_xyz", wal=True
    )
    # Pre-condition: raw plaintext secret exists in SQLite / WAL before startup.
    pre_bytes = db_path.read_bytes() + (
        Path(str(db_path) + "-wal").read_bytes() if Path(str(db_path) + "-wal").is_file() else b""
    )
    assert b"legacy_v109_secret_xyz" in pre_bytes

    # Booting the FastAPI lifespan must auto-migrate & VACUUM-wipe the legacy plaintext DB.
    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app, headers=headers) as client:
        _assert_no_raw_secret_in_dir(pdir, b"legacy_v109_secret_xyz")
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM cookies WHERE value != ''").fetchone()[0] == 0
        assert not Path(str(db_path) + "-wal").exists()

        # Cookies API & strict reader still see the migrated cookie via Fernet-encrypted storage!
        resp = client.get(f"/api/v1/profiles/{pid}/cookies").raise_for_status().json()["data"]["cookies"]
        assert [(c["name"], c["value"]) for c in resp] == [("legacy_sid", "legacy_v109_secret_xyz")]
        pending = cookie_store.read_pending_session_cookies(pdir, strict=True)
        assert [(c["name"], c["value"]) for c in pending] == [("legacy_sid", "legacy_v109_secret_xyz")]


def test_backup_scrubs_legacy_plaintext_and_supports_passphrase_api(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    headers = {"Authorization": f"Bearer {get_token()}"}
    with TestClient(main.app, headers=headers) as source:
        prof = source.post("/api/v1/profiles", json={"name": "BackupVault"}).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])

        # Seed a legacy plaintext SQLite row AFTER startup to verify backup.create itself scrubs it.
        _seed_legacy_plaintext_cookie_db(pdir, name="vault_tok", value="backup_secret_no_leak_99", wal=True)

        archive = source.get(
            "/api/v1/backup?include_profiles=true",
            headers={"X-Backup-Passphrase": "strong-vault-pass"},
        ).raise_for_status().content

    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        names = set(zf.namelist())
        assert "secrets/master.key.enc" in names
        assert "secrets/proxy.key" not in names
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["plaintext_cookies_scrubbed"] is True
        assert manifest["cookie_storage"] == "encrypted-only"
        assert manifest["key_mode"] == "passphrase"
        for member in names:
            assert b"backup_secret_no_leak_99" not in zf.read(member), f"Plaintext leaked in zip: {member}"

    # Restore onto a brand-new machine root with a fresh master key
    new_root = data_dir / "machine-b-passphrase"
    new_root.mkdir(parents=True)
    (new_root / "proxy.key").write_bytes(Fernet.generate_key())
    monkeypatch.setattr(config, "DATA_DIR", new_root)
    for attr in ("DB_PATH", "PROFILES_DIR", "RUN_DIR", "LOG_DIR", "SELFTEST_DIR", "TOKEN_PATH"):
        monkeypatch.setattr(config, attr, new_root / getattr(config, attr).name)

    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as dest:
        # Missing passphrase rejected
        r_no_pass = dest.post("/api/v1/backup/restore", files={"file": ("backup.zip", archive)})
        assert r_no_pass.status_code == 422

        # Wrong passphrase rejected
        r_bad_pass = dest.post(
            "/api/v1/backup/restore",
            files={"file": ("backup.zip", archive)},
            data={"passphrase": "wrong-pass"},
        )
        assert r_bad_pass.status_code == 422

        # Correct passphrase restores cleanly with ZERO plaintext cookies on disk!
        r_ok = dest.post(
            "/api/v1/backup/restore",
            files={"file": ("backup.zip", archive)},
            data={"passphrase": "strong-vault-pass"},
        ).raise_for_status().json()["data"]
        assert r_ok["profiles"] == 1

        restored_dir = config.profile_directory(pid)
        _assert_no_raw_secret_in_dir(restored_dir, b"backup_secret_no_leak_99")
        with closing(sqlite3.connect(cookie_store.chromium_cookies_path(restored_dir))) as conn:
            assert conn.execute("SELECT COUNT(*) FROM cookies WHERE value != ''").fetchone()[0] == 0

        cookies_list = dest.get(f"/api/v1/profiles/{pid}/cookies").raise_for_status().json()["data"]["cookies"]
        assert [(c["name"], c["value"]) for c in cookies_list] == [("vault_tok", "backup_secret_no_leak_99")]


@pytest.mark.skipif(os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="requires installed Chromium 159")
def test_native_chromium159_issue25_zero_plaintext_full_lifecycle_e2e(data_dir, tmp_path, monkeypatch, disposable_chromium_keychain):
    """Real Chromium 159 E2E proving zero plaintext cookies at every stage:
    import -> launch -> clean stop (OS-encrypted SQLite) -> relaunch -> passphrase backup ->
    cross-root restore (fresh master key) -> launch on Chromium 159 still receives login cookie.
    """
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    seen_cookies: queue.Queue[str] = queue.Queue()

    class AuthSite(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/whoami":
                seen_cookies.put(self.headers.get("Cookie", ""))
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, *_a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), AuthSite)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    try:
        db.init_db()
        url = f"http://127.0.0.1:{port}/whoami"
        headers = {"Authorization": f"Bearer {get_token()}"}
        with TestClient(main.app, headers=headers) as client:
            prof = client.post(
                "/api/v1/profiles",
                json={
                    "name": "Issue25 Live Chromium159",
                    "headless": True,
                    "locale_auto": False,
                    "startup_page": "custom",
                    "startup_urls": [url],
                },
            ).raise_for_status().json()["data"]
            pid = prof["id"]
            pdir = Path(prof["user_data_dir"])

            # 1. Import persistent + session cookies
            client.put(
                f"/api/v1/profiles/{pid}/cookies",
                json={
                    "mode": "replace",
                    "cookies": [
                        {
                            "name": "vault_persist",
                            "value": "persist_vault_tok_159",
                            "domain": "127.0.0.1",
                            "path": "/",
                            "expires": int(time.time()) + 7200,
                            "secure": False,
                            "httpOnly": True,
                            "sameSite": "lax",
                        },
                        {
                            "name": "vault_sess",
                            "value": "sess_vault_tok_159",
                            "domain": "127.0.0.1",
                            "path": "/",
                            "expires": -1,
                            "secure": False,
                            "httpOnly": True,
                            "sameSite": "lax",
                        },
                    ],
                },
            ).raise_for_status()

            # Proof 1: Zero plaintext cookie bytes anywhere on disk after import!
            _assert_no_raw_secret_in_dir(pdir, b"persist_vault_tok_159")
            _assert_no_raw_secret_in_dir(pdir, b"sess_vault_tok_159")

            # 2. First real Chromium 159 launch via launcher.launch() -> receives BOTH persistent + session cookies
            sid1 = launcher.launch(pid, background=True)["session_id"]
            try:
                hdr1 = seen_cookies.get(timeout=25)
                assert "vault_persist=persist_vault_tok_159" in hdr1
                assert "vault_sess=sess_vault_tok_159" in hdr1
            finally:
                launcher.stop(sid1)

            # Proof 2: After clean close, Chromium wrote OS-encrypted SQLite row with ZERO plaintext!
            db_path = cookie_store.chromium_cookies_path(pdir)
            _assert_no_raw_secret_in_dir(pdir, b"persist_vault_tok_159")
            _assert_no_raw_secret_in_dir(pdir, b"sess_vault_tok_159")
            with closing(sqlite3.connect(db_path)) as conn:
                assert conn.execute("SELECT COUNT(*) FROM cookies WHERE value != ''").fetchone()[0] == 0
                assert conn.execute("SELECT COUNT(*) FROM cookies WHERE encrypted_value != X''").fetchone()[0] >= 1

            # 3. Second real Chromium 159 launch (pending already cleared!) -> Chromium loads from its own OS-encrypted DB!
            sid2 = launcher.launch(pid, background=True)["session_id"]
            try:
                hdr2 = seen_cookies.get(timeout=25)
                assert "vault_persist=persist_vault_tok_159" in hdr2
            finally:
                launcher.stop(sid2)

            # 4. Passphrase-protected backup -> 0 plaintext bytes anywhere in the zip!
            archive_path = backup.create(include_profiles=True, passphrase="e2e-vault-passphrase")
            try:
                archive_bytes = archive_path.read_bytes()
            finally:
                shutil.rmtree(archive_path.parent, ignore_errors=True)

            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
                for member in zf.namelist():
                    assert b"persist_vault_tok_159" not in zf.read(member), f"Plaintext leaked in zip {member}"

        # 5. Restore into a brand-new DATA_DIR with a fresh master key -> 0 plaintext on disk!
        dest_root = tmp_path / "machine-b-e2e"
        dest_root.mkdir(parents=True)
        (dest_root / "proxy.key").write_bytes(Fernet.generate_key())
        monkeypatch.setattr(config, "DATA_DIR", dest_root)
        for attr in ("DB_PATH", "PROFILES_DIR", "RUN_DIR", "LOG_DIR", "SELFTEST_DIR", "TOKEN_PATH"):
            monkeypatch.setattr(config, attr, dest_root / getattr(config, attr).name)

        backup.restore(archive_bytes, passphrase="e2e-vault-passphrase")
        db.init_db()
        restored_dir = config.profile_directory(pid)
        _assert_no_raw_secret_in_dir(restored_dir, b"persist_vault_tok_159")
        with closing(sqlite3.connect(cookie_store.chromium_cookies_path(restored_dir))) as conn:
            assert conn.execute("SELECT COUNT(*) FROM cookies WHERE value != ''").fetchone()[0] == 0

        # 6. Launch REAL Chromium 159 in the restored root -> login cookie STILL works!
        sid3 = launcher.launch(pid, background=True)["session_id"]
        try:
            hdr3 = seen_cookies.get(timeout=25)
            assert "vault_persist=persist_vault_tok_159" in hdr3
        finally:
            launcher.stop(sid3)
    finally:
        launcher.stop_all_active()
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
