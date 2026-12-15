"""Offline, security, and native Chromium 159 tests for local AdsPower/Chrome profile import & Vault CSV."""

from __future__ import annotations

from contextlib import closing
import http.server
import json
import os
from pathlib import Path
import socketserver
import sqlite3
import subprocess
import threading
import time
import urllib.request

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import (
    chromium as ch,
    cookies as cookie_store,
    db,
    local_profile_import as lpi,
    security,
    state_sync,
    vault as secret_vault,
)
from moltskin.services.core.main import app


def _encrypt_v10(plain: bytes, key: bytes) -> bytes:
    pad = 16 - (len(plain) % 16)
    padded = plain + bytes([pad]) * pad
    enc = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).encryptor()
    return b"v10" + enc.update(padded) + enc.finalize()


def _make_fake_adspower_profile(base: Path) -> Path:
    default = base / "Default"
    (default / "Local Storage" / "leveldb").mkdir(parents=True)
    (default / "Local Storage" / "leveldb" / "000003.log").write_bytes(b"msal.outlook.token=fake")
    (default / "Local Storage" / "leveldb" / "CURRENT").write_text("MANIFEST-000001\n", encoding="utf-8")
    (default / "Local Storage" / "leveldb" / "LOCK").write_bytes(b"")

    (default / "Session Storage").mkdir(parents=True)
    (default / "Session Storage" / "000003.log").write_bytes(b"sess_key=1")
    (default / "Session Storage" / "LOCK").write_bytes(b"")

    (default / "IndexedDB" / "https_outlook.live.com_0.indexeddb.leveldb").mkdir(parents=True)
    (default / "IndexedDB" / "https_outlook.live.com_0.indexeddb.leveldb" / "000003.log").write_bytes(b"idb_data")
    (default / "IndexedDB" / "https_outlook.live.com_0.indexeddb.leveldb" / "LOCK").write_bytes(b"")

    (default / "Cache").mkdir(parents=True)
    (default / "Cache" / "junk.bin").write_bytes(b"X" * 1024)
    (default / "Preferences").write_text('{"adspower_fp": true}', encoding="utf-8")
    (base / "Local State").write_text('{"os_crypt": {}}', encoding="utf-8")

    # Bookmarks JSON
    (default / "Bookmarks").write_text(
        json.dumps(
            {
                "version": 1,
                "roots": {
                    "bookmark_bar": {
                        "type": "folder",
                        "name": "Bookmarks Bar",
                        "children": [
                            {"type": "url", "name": "Outlook", "url": "https://outlook.live.com/mail/"},
                            {"type": "url", "name": "US Mobile", "url": "https://app.usmobile.com/"},
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    # History SQLite in WAL mode with uncheckpointed row
    hist = default / "History"
    conn = sqlite3.connect(str(hist))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
    conn.execute("INSERT INTO urls(url, title) VALUES ('https://outlook.live.com/mail/', 'Outlook')")
    conn.execute("INSERT INTO urls(url, title) VALUES ('https://app.usmobile.com/', 'US Mobile')")
    conn.commit()
    conn.close()

    # Login Data SQLite
    ld = default / "Login Data"
    with closing(sqlite3.connect(str(ld))) as lconn, lconn:
        lconn.execute("CREATE TABLE logins(origin_url TEXT, username_value TEXT, password_value BLOB)")
        lconn.execute(
            "INSERT INTO logins VALUES (?, ?, ?)",
            ("https://outlook.live.com/", "user@outlook.com", b"v10" + b"\xab" * 32),
        )

    # Network/Cookies SQLite
    (default / "Network").mkdir(parents=True)
    ck = default / "Network" / "Cookies"
    with closing(sqlite3.connect(str(ck))) as cconn, cconn:
        cconn.executescript(cookie_store.CHROMIUM_SCHEMA)
        cconn.execute(
            "INSERT INTO cookies VALUES (1,'example.com','','src_ck','val',X'','/',0,1,1,1,0,1,1,1,2,443,1,0,0)"
        )
    return base


def test_resolve_chromium_profile_dir_variants_and_rejections(tmp_path: Path):
    src = _make_fake_adspower_profile(tmp_path / "adspower_j12ab")

    # Parent dir containing Default/
    root1, prof1 = lpi.resolve_chromium_profile_dir(str(src))
    assert root1 == src.resolve()
    assert prof1 == (src / "Default").resolve()

    # Pointing directly at Default/
    root2, prof2 = lpi.resolve_chromium_profile_dir(str(src / "Default"))
    assert root2 == src.resolve()
    assert prof2 == (src / "Default").resolve()

    # Reject empty / non-existent / non-Chromium dir
    with pytest.raises(ValueError):
        lpi.resolve_chromium_profile_dir("")
    with pytest.raises(ValueError):
        lpi.resolve_chromium_profile_dir(str(tmp_path / "does_not_exist"))
    plain = tmp_path / "random_dir"
    plain.mkdir()
    (plain / "notes.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError, match="不是有效的"):
        lpi.resolve_chromium_profile_dir(str(plain))

    # Reject symlink root
    if os.name != "nt":
        link = tmp_path / "sym_profile"
        link.symlink_to(src)
        with pytest.raises(ValueError, match="符号链接"):
            lpi.resolve_chromium_profile_dir(str(link))

    # Detect SingletonLock
    (src / "SingletonLock").write_text("1234", encoding="utf-8")
    info = lpi.inspect_local_profile_dir(str(src))
    assert info["source_running"] is True
    assert info["warnings"]


def test_inspect_and_import_leveldb_storage_bookmarks_history_preserves_cookies(tmp_path: Path):
    src = _make_fake_adspower_profile(tmp_path / "adspower_src")
    target = tmp_path / "moltskin_target"
    (target / "Default").mkdir(parents=True)

    # Simulate previously opened Moltskin Chromium 159 profile with empty SQLite LocalStorage + imported .txt cookies
    (target / "Default" / "LocalStorage").write_bytes(b"stale sqlite")
    (target / "Default" / "LocalStorage-wal").write_bytes(b"stale wal")
    cookie_store.write_chromium_cookies(
        target,
        [{"name": "outlook_txt_cookie", "value": "keep_me", "domain": ".outlook.live.com", "path": "/", "secure": True}],
        mode="replace",
    )

    info = lpi.inspect_local_profile_dir(str(src), host_platform="macos")
    assert info["storage"]["available"] is True
    assert info["storage"]["local_storage_format"] == "leveldb"
    assert info["bookmarks"]["count"] == 2
    assert info["history"]["count"] == 2
    assert info["login_data"]["count"] == 1
    assert info["cookies"]["count"] == 1
    assert info["recommended_parts"] == ["storage", "bookmarks", "history"]

    result = lpi.import_local_profile_dir(target, str(src), parts=("storage", "bookmarks", "history"))
    assert set(result["imported_parts"]) == {"storage", "bookmarks", "history"}
    assert result["counts"]["bookmarks"] == 2
    assert result["counts"]["history"] == 2

    # LevelDB Local Storage copied (without LOCK), stale target SQLite LocalStorage removed
    assert (target / "Default" / "Local Storage" / "leveldb" / "000003.log").is_file()
    assert not (target / "Default" / "Local Storage" / "leveldb" / "LOCK").exists()
    assert not (target / "Default" / "LocalStorage").exists()
    assert not (target / "Default" / "LocalStorage-wal").exists()
    assert (target / "Default" / "IndexedDB" / "https_outlook.live.com_0.indexeddb.leveldb" / "000003.log").is_file()

    # Bookmarks & WAL-safe History copied
    bm = json.loads((target / "Default" / "Bookmarks").read_text(encoding="utf-8"))
    assert len(bm["roots"]["bookmark_bar"]["children"]) == 2
    with closing(sqlite3.connect(str(target / "Default" / "History"))) as hconn:
        urls = [r[0] for r in hconn.execute("SELECT url FROM urls ORDER BY id")]
    assert urls == ["https://outlook.live.com/mail/", "https://app.usmobile.com/"]

    # AdsPower Preferences, Local State, Cache NEVER copied
    assert not (target / "Default" / "Preferences").exists()
    assert not (target / "Local State").exists()
    assert not (target / "Default" / "Cache").exists()

    # Existing .txt-imported cookies preserved 100%
    kept = cookie_store.read_chromium_cookies(target)
    assert any(c["name"] == "outlook_txt_cookie" and c["value"] == "keep_me" for c in kept)


def test_import_sqlite_local_storage_merges_wal_and_clears_leveldb(tmp_path: Path):
    src = tmp_path / "chromium159_src"
    (src / "Default").mkdir(parents=True)
    db_file = src / "Default" / "LocalStorage"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO kv VALUES ('token', 'from_wal_only')")
        conn.commit()
        assert (src / "Default" / "LocalStorage-wal").stat().st_size > 0

        target = tmp_path / "moltskin_target"
        (target / "Default" / "Local Storage" / "leveldb").mkdir(parents=True)
        (target / "Default" / "Local Storage" / "leveldb" / "old.ldb").write_bytes(b"old")

        res = lpi.import_local_profile_dir(target, str(src), parts=("storage",))
        assert "storage" in res["imported_parts"]
        assert not (target / "Default" / "Local Storage").exists()
        assert (target / "Default" / "LocalStorage").is_file()
        assert not (target / "Default" / "LocalStorage-wal").exists()
        with closing(sqlite3.connect(str(target / "Default" / "LocalStorage"))) as tconn:
            assert tconn.execute("SELECT v FROM kv WHERE k='token'").fetchone()[0] == "from_wal_only"

        # Also verify state_sync.size_of counts WAL files
        sizes = state_sync.size_of(src)
        assert sizes["storage_bytes"] >= db_file.stat().st_size + (src / "Default" / "LocalStorage-wal").stat().st_size
    finally:
        conn.close()


def test_login_data_encryption_diagnostics():
    mock_mac = _encrypt_v10(b"s3cr3t!", lpi._MOCK_KEYCHAIN_KEY_MAC)
    mock_linux = _encrypt_v10(b"s3cr3t!", lpi._MOCK_KEYCHAIN_KEY_LINUX)

    assert lpi._classify_os_crypt_blobs([b"plainpw"], host_platform="macos")["compatibility"] == "compatible"
    diag_mock = lpi._classify_os_crypt_blobs([mock_mac], host_platform="macos")
    assert diag_mock["encryption_kind"] == "mock_keychain_v10"
    assert diag_mock["compatibility"] == "likely_incompatible"

    diag_kc = lpi._classify_os_crypt_blobs([b"v10" + b"\xde\xad" * 16], host_platform="macos")
    assert diag_kc["encryption_kind"] == "keychain_v10"
    assert diag_kc["compatibility"] == "same_keychain_only"

    diag_v20 = lpi._classify_os_crypt_blobs([b"v20" + b"\x00" * 32], host_platform="windows")
    assert diag_v20["encryption_kind"] == "app_bound_v20"
    assert diag_v20["compatibility"] == "incompatible"

    diag_win = lpi._classify_os_crypt_blobs([b"v10" + b"\x00" * 32], host_platform="windows")
    assert diag_win["encryption_kind"] == "dpapi_v10"
    assert diag_win["compatibility"] == "likely_incompatible"

    assert lpi._classify_os_crypt_blobs([mock_linux], host_platform="linux")["compatibility"] == "compatible"
    assert lpi._classify_os_crypt_blobs([b"v11" + b"\x00" * 32], host_platform="linux")["compatibility"] == "likely_incompatible"


def test_local_dir_import_api_security_running_guard_and_vault_csv(data_dir: Path, tmp_path: Path):
    db.init_db()

    master = security.get_token()
    src = _make_fake_adspower_profile(tmp_path / "adspower_api_src")

    with TestClient(app) as client:
        hdr_admin = {"Authorization": f"Bearer {master}"}
        r_prof = client.post("/api/v1/profiles", json={"name": "Migrated Outlook"}, headers=hdr_admin)
        assert r_prof.status_code == 201
        pid = r_prof.json()["data"]["id"]

        # Create non-admin tokens and verify ALL are blocked (403) from local filesystem endpoints
        for scope in ("read-only", "browser-control", "cookies", "vault"):
            tok_resp = client.post(
                "/api/v1/auth/tokens",
                json={"name": f"tok-{scope}", "scopes": [scope]},
                headers=hdr_admin,
            )
            assert tok_resp.status_code == 201
            tok = tok_resp.json()["data"]["token"]
            hdr = {"Authorization": f"Bearer {tok}"}
            assert client.post(
                f"/api/v1/profiles/{pid}/import-local-dir/inspect",
                json={"source_dir": str(src)},
                headers=hdr,
            ).status_code == 403
            assert client.post(
                f"/api/v1/profiles/{pid}/import-local-dir",
                json={"source_dir": str(src), "parts": ["storage"]},
                headers=hdr,
            ).status_code == 403
            assert client.post("/api/v1/system/pick-directory", json={}, headers=hdr).status_code == 403

        # Admin inspect + import succeed
        r_ins = client.post(
            f"/api/v1/profiles/{pid}/import-local-dir/inspect",
            json={"source_dir": str(src)},
            headers=hdr_admin,
        )
        assert r_ins.status_code == 200
        assert r_ins.json()["data"]["bookmarks"]["count"] == 2

        r_imp = client.post(
            f"/api/v1/profiles/{pid}/import-local-dir",
            json={"source_dir": str(src), "parts": ["storage", "bookmarks", "history"]},
            headers=hdr_admin,
        )
        assert r_imp.status_code == 200
        assert set(r_imp.json()["data"]["imported_parts"]) == {"storage", "bookmarks", "history"}
        assert r_imp.json()["data"]["state_size"]["storage_bytes"] > 0

        # Running target profile must return 409
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
        r_run = client.post(
            f"/api/v1/profiles/{pid}/import-local-dir",
            json={"source_dir": str(src), "parts": ["storage"]},
            headers=hdr_admin,
        )
        assert r_run.status_code == 409

        # Vault Password CSV import (UTF-8 BOM, Chrome/AdsPower format)
        csv_body = (
            "\ufeffname,url,username,password,note\n"
            "Outlook,https://login.live.com/,alice@outlook.com,P@ss123!,main mail\n"
            "US Mobile,https://app.usmobile.com/,alice@usmobile.com,Mob!9876,carrier\n"
        ).encode("utf-8")
        r_csv = client.post(
            "/api/v1/vault/import-csv",
            files={"file": ("passwords.csv", csv_body, "text/csv")},
            data={"profile_id": pid},
            headers=hdr_admin,
        )
        assert r_csv.status_code == 200
        assert r_csv.json()["data"] == {"created": 2, "updated": 0, "skipped": 0, "total": 2}

        # Verify encrypted secret reveals cleanly & duplicate CSV skips / updates cleanly
        items = secret_vault.list_items(profile_id=pid)
        assert len(items) == 2
        outlook_item = next(i for i in items if i["username"] == "alice@outlook.com")
        assert secret_vault.reveal_secret(outlook_item["id"])["password"] == "P@ss123!"

        csv_body_v2 = (
            "name,url,username,password,note\n"
            "Outlook,https://login.live.com/,alice@outlook.com,NewP@ss999!,updated\n"
            "US Mobile,https://app.usmobile.com/,alice@usmobile.com,Mob!9876,carrier\n"
        ).encode("utf-8")
        r_csv2 = client.post(
            "/api/v1/vault/import-csv",
            files={"file": ("passwords.csv", csv_body_v2, "text/csv")},
            data={"profile_id": pid},
            headers=hdr_admin,
        )
        assert r_csv2.status_code == 200
        assert r_csv2.json()["data"] == {"created": 0, "updated": 1, "skipped": 1, "total": 2}
        assert secret_vault.reveal_secret(outlook_item["id"])["password"] == "NewP@ss999!"

        # Restricted vault token with profile_ids allowlist cannot bind to unallowed profile
        tok_v = client.post(
            "/api/v1/auth/tokens",
            json={"name": "vault-other", "scopes": ["vault"], "profile_ids": ["pf_other"]},
            headers=hdr_admin,
        ).json()["data"]["token"]
        assert client.post(
            "/api/v1/vault/import-csv",
            files={"file": ("passwords.csv", csv_body, "text/csv")},
            data={"profile_id": pid},
            headers={"Authorization": f"Bearer {tok_v}"},
        ).status_code == 403


@pytest.mark.skipif(
    os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="Set MOLTSKIN_TEST_NATIVE_BROWSERS=1 to run live Chromium 159 migration test",
)
def test_native_chromium159_adspower_leveldb_migration_e2e(tmp_path: Path):
    """End-to-end real Chromium 159 test: LevelDB LocalStorage + IndexedDB + Bookmarks + History + preserved TXT cookie."""
    binary, _version, _caps = ch.resolve_build(None)

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if self.path == "/seed":
                self.wfile.write(
                    b"""<!doctype html><script>
localStorage.setItem('msal.outlook.token', 'outlook_live_token_v9');
const req = indexedDB.open('usmobile_auth', 1);
req.onupgradeneeded = () => req.result.createObjectStore('kv');
req.onsuccess = () => {
  const tx = req.result.transaction('kv', 'readwrite');
  tx.objectStore('kv').put('usmobile_refresh_v9', 'session');
  tx.oncomplete = () => { document.title = 'SEEDED'; };
};
</script><h1>seed</h1>"""
                )
            else:
                self.wfile.write(
                    b"""<!doctype html><script>
const ls = localStorage.getItem('msal.outlook.token') || '';
const ck = document.cookie || '';
const req = indexedDB.open('usmobile_auth', 1);
req.onupgradeneeded = () => { document.title = 'READ:' + ls + '|NO_IDB|' + ck; };
req.onsuccess = () => {
  try {
    const tx = req.result.transaction('kv', 'readonly');
    const g = tx.objectStore('kv').get('session');
    g.onsuccess = () => { document.title = 'READ:' + ls + '|' + (g.result || '') + '|' + ck; };
  } catch (e) {
    document.title = 'READ:' + ls + '|ERR|' + ck;
  }
};
</script><h1>verify</h1>"""
                )

        def log_message(self, *args):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    def _run_and_read_title(profile_dir: Path, url: str, extra_args: tuple[str, ...] = ()) -> str:
        from moltskin.services.core import cdp

        port_file = profile_dir / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        pending_cookies = cookie_store.read_pending_session_cookies(profile_dir)
        initial_url = "about:blank" if pending_cookies else url
        proc = subprocess.Popen(
            [
                str(binary),
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--headless=new",
                "--use-mock-keychain",
                "--remote-debugging-port=0",
                *extra_args,
                initial_url,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        title = ""
        try:
            if pending_cookies:
                cdp.apply_session_cookies_and_open(profile_dir, pending_cookies, [url], timeout=15.0)
                cookie_store.clear_pending_session_cookies(profile_dir)
            for _ in range(50):
                if port_file.is_file():
                    cdp_port = int(port_file.read_text(encoding="utf-8").splitlines()[0])
                    try:
                        raw = urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1).read()
                        for tab in json.loads(raw):
                            t = tab.get("title") or ""
                            if tab.get("type") == "page" and (t == "SEEDED" or t.startswith("READ:")):
                                title = t
                                break
                    except Exception:  # noqa: BLE001
                        pass
                    if title:
                        break
                time.sleep(0.25)
            time.sleep(0.8)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=4)
        return title

    try:
        # 1. Seed a LevelDB-backed source profile (simulating AdsPower SunBrowser)
        adspower_src = tmp_path / "adspower_source"
        t_seed = _run_and_read_title(
            adspower_src,
            f"http://127.0.0.1:{port}/seed",
            ("--disable-features=DomStorageSqlite,DomStorageSqliteNewDatabases,DomStorageSqliteMigration",),
        )
        assert t_seed == "SEEDED"
        assert (adspower_src / "Default" / "Local Storage" / "leveldb").is_dir()
        (adspower_src / "Default" / "Bookmarks").write_text(
            json.dumps(
                {
                    "version": 1,
                    "roots": {
                        "bookmark_bar": {
                            "type": "folder",
                            "name": "Bookmarks Bar",
                            "children": [{"type": "url", "name": "Outlook", "url": "https://outlook.live.com/mail/"}],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        # Seed an explicit Outlook entry in source History (headless quick-exit may skip async History flush)
        with closing(sqlite3.connect(str(adspower_src / "Default" / "History"))) as sconn, sconn:
            sconn.execute(
                "INSERT INTO urls(url, title, visit_count, typed_count, last_visit_time, hidden) "
                "VALUES ('https://outlook.live.com/mail/', 'Outlook', 5, 1, 13380000000000000, 0)"
            )

        # 2. Target Moltskin profile was ALREADY opened once (creates empty SQLite LocalStorage) + has TXT cookie
        target = tmp_path / "moltskin_target"
        _run_and_read_title(target, f"http://127.0.0.1:{port}/verify")
        cookie_store.write_chromium_cookies(
            target,
            [
                {
                    "name": "usm_cookie",
                    "value": "from_txt_import",
                    "domain": "127.0.0.1",
                    "path": "/",
                    "expires": time.time() + 3600,
                }
            ],
            mode="replace",
        )

        # 3. Run local profile dir import (default parts: storage + bookmarks + history)
        res = lpi.import_local_profile_dir(target, str(adspower_src), parts=("storage", "bookmarks", "history"))
        assert set(res["imported_parts"]) == {"storage", "bookmarks", "history"}
        assert not (target / "Default" / "LocalStorage").exists()

        # 4. Launch default Moltskin Chromium 159 on target and confirm ALL login state survived!
        t_verify = _run_and_read_title(target, f"http://127.0.0.1:{port}/verify")
        assert t_verify.startswith("READ:outlook_live_token_v9|usmobile_refresh_v9|"), f"Got title: {t_verify!r}"
        assert "usm_cookie=from_txt_import" in t_verify
        bm = json.loads((target / "Default" / "Bookmarks").read_text(encoding="utf-8"))
        assert bm["roots"]["bookmark_bar"]["children"][0]["url"] == "https://outlook.live.com/mail/"
        # Verify Chromium 159 opened and preserved the imported History SQLite cleanly
        with closing(sqlite3.connect(str(target / "Default" / "History"))) as hconn:
            hist_urls = [r[0] for r in hconn.execute("SELECT url FROM urls")]
        assert "https://outlook.live.com/mail/" in hist_urls
    finally:
        srv.shutdown()


def test_local_import_blocks_running_source_by_default_and_allows_force(data_dir: Path, tmp_path: Path):
    from fastapi.testclient import TestClient
    from moltskin.services.core import db, main
    from moltskin.services.core.security import get_token

    src = _make_fake_adspower_profile(tmp_path / "adspower_running")
    (src / "SingletonLock").write_text("4321", encoding="utf-8")
    target = tmp_path / "target_lock_test"
    (target / "Default" / "Local Storage" / "leveldb").mkdir(parents=True)
    (target / "Default" / "Local Storage" / "leveldb" / "keep.log").write_bytes(b"orig-token")

    with pytest.raises(lpi.SourceProfileRunningError, match="运行锁"):
        lpi.import_local_profile_dir(target, str(src), parts=("storage",))
    # Target untouched when blocked
    assert (target / "Default" / "Local Storage" / "leveldb" / "keep.log").read_bytes() == b"orig-token"

    # API route returns 409 SOURCE_PROFILE_RUNNING without force, and 200 with force=True
    db.init_db()
    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Authorization": f"Bearer {get_token()}"}) as client:
        prof = client.post("/api/v1/profiles", json={"name": "LockTest", "headless": True}).json()["data"]
        r_block = client.post(
            f"/api/v1/profiles/{prof['id']}/import-local-dir",
            json={"source_dir": str(src), "parts": ["storage", "bookmarks"]},
        )
        assert r_block.status_code == 409
        assert r_block.json()["error"]["code"] == "SOURCE_PROFILE_RUNNING"

        r_force = client.post(
            f"/api/v1/profiles/{prof['id']}/import-local-dir",
            json={"source_dir": str(src), "parts": ["storage", "bookmarks"], "force": True},
        )
        assert r_force.status_code == 200
        assert any("强制导入" in w for w in r_force.json()["data"]["warnings"])


def test_local_import_staging_and_commit_failures_preserve_original_login_state(tmp_path: Path, monkeypatch):
    src = _make_fake_adspower_profile(tmp_path / "adspower_src")
    target = tmp_path / "moltskin_target"
    orig_ls = target / "Default" / "Local Storage" / "leveldb" / "existing.log"
    orig_ls.parent.mkdir(parents=True)
    orig_ls.write_bytes(b"original-live-login-state")
    orig_bm = target / "Default" / "Bookmarks"
    orig_bm.write_text('{"roots":{"bookmark_bar":{"children":[{"name":"Orig"}]}}}', encoding="utf-8")

    # 1) Failure during staging (disk full while copying History) leaves target 100% untouched
    real_copy_sql = lpi.copy_sqlite_wal_safe

    def fail_history(src_db, dst_db, *, source_root):
        if src_db.name == "History":
            raise OSError(28, "No space left on device")
        return real_copy_sql(src_db, dst_db, source_root=source_root)

    monkeypatch.setattr(lpi, "copy_sqlite_wal_safe", fail_history)
    with pytest.raises(lpi.LocalProfileImportError) as stage_exc:
        lpi.import_local_profile_dir(target, str(src), parts=("storage", "bookmarks", "history"))
    assert stage_exc.value.step == "history"
    assert stage_exc.value.rolled_back is True
    assert orig_ls.read_bytes() == b"original-live-login-state"
    assert "Orig" in orig_bm.read_text(encoding="utf-8")
    assert not list(target.glob(".import-stage-*"))
    assert not list(target.glob(".import-rollback-*"))

    # 2) Failure mid-commit AFTER storage was swapped rolls back storage AND bookmarks completely
    monkeypatch.setattr(lpi, "copy_sqlite_wal_safe", real_copy_sql)
    real_swap = lpi._swap_entry

    def fail_on_bookmarks_swap(src_entry, dst_entry):
        if ".import-stage-" in str(src_entry) and dst_entry.name == "Bookmarks" and dst_entry.parent.name == "Default":
            raise OSError(28, "Disk full during commit")
        return real_swap(src_entry, dst_entry)

    monkeypatch.setattr(lpi, "_swap_entry", fail_on_bookmarks_swap)
    with pytest.raises(lpi.LocalProfileImportError) as commit_exc:
        lpi.import_local_profile_dir(target, str(src), parts=("storage", "bookmarks"))
    assert commit_exc.value.step == "commit:bookmarks"
    assert commit_exc.value.rolled_back is True
    assert orig_ls.read_bytes() == b"original-live-login-state"
    assert not (target / "Default" / "Local Storage" / "leveldb" / "000003.log").exists()
    assert "Orig" in orig_bm.read_text(encoding="utf-8")
    assert not list(target.glob(".import-stage-*"))
    assert not list(target.glob(".import-rollback-*"))


def test_issue35_extension_state_excluded_and_adspower_warnings(data_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    src = _make_fake_adspower_profile(tmp_path / "adspower_global" / "cwd_global" / "cache" / "k9test1")
    (src / "Default" / "Extension State").mkdir(parents=True, exist_ok=True)
    (src / "Default" / "Extension State" / "000001.log").write_bytes(b"stale-adspower-keepalive")
    (src / "Default" / "Local Extension Settings" / "ext_abc").mkdir(parents=True, exist_ok=True)
    (src / "Default" / "Local Extension Settings" / "ext_abc" / "000001.log").write_bytes(b"user-ext-pref")

    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=hdr) as client:
        prof = client.post("/api/v1/profiles", json={"name": "Issue35Guard"}).raise_for_status().json()["data"]
        pid = prof["id"]
        pdir = Path(prof["user_data_dir"])

        # Before TXT cookies: target_has_cookies is False
        ins1 = client.post(f"/api/v1/profiles/{pid}/import-local-dir/inspect", json={"source_dir": str(src)}).raise_for_status().json()["data"]
        assert ins1["target_has_cookies"] is False
        assert "Extension State" in ins1["extensions_data"]["skipped_internal_dirs"]
        assert "Extension State" not in ins1["extensions_data"]["dirs"]
        assert "AdsPower" in ins1["login_data"]["warning"]
        assert "AdsPower" in ins1["cookies"]["warning"]

        # macOS v10 diagnostic explicitly warns about AdsPower/SunBrowser while preserving compatibility key
        diag = lpi._classify_os_crypt_blobs([b"v10" + b"x" * 24], host_platform="macos")
        assert diag["compatibility"] == "same_keychain_only"
        assert "AdsPower" in diag["warning"]

        # After TXT cookie import: target_has_cookies is True
        cookie_store.write_chromium_cookies(
            pdir,
            [{"name": "txt_sid", "value": "keep_me", "domain": ".example.test", "path": "/", "expires": int(time.time()) + 3600, "secure": True}],
            mode="replace",
        )
        ins2 = client.post(f"/api/v1/profiles/{pid}/import-local-dir/inspect", json={"source_dir": str(src)}).raise_for_status().json()["data"]
        assert ins2["target_has_cookies"] is True

        # Importing extensions_data copies Local Extension Settings but skips Extension State
        res = client.post(
            f"/api/v1/profiles/{pid}/import-local-dir",
            json={"source_dir": str(src), "parts": ["extensions_data"]},
        ).raise_for_status().json()["data"]
        assert "extensions_data" in res["imported_parts"]
        assert (pdir / "Default" / "Local Extension Settings" / "ext_abc" / "000001.log").is_file()
        assert not (pdir / "Default" / "Extension State").exists()

        # Importing cookies explicitly emits an overwrite warning
        res_ck = client.post(
            f"/api/v1/profiles/{pid}/import-local-dir",
            json={"source_dir": str(src), "parts": ["cookies"]},
        ).raise_for_status().json()["data"]
        assert any("覆盖" in w for w in res_ck["warnings"])


def test_issue36_batch_scan_and_import_adspower_root(data_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()

    ads_top = tmp_path / "adspower_global"
    cache = ads_top / "cwd_global" / "cache"
    src1 = _make_fake_adspower_profile(cache / "k_ext_1")
    (src1 / "Default" / "Extension State").mkdir(parents=True, exist_ok=True)
    (src1 / "Default" / "Extension State" / "000001.log").write_bytes(b"must-not-copy")
    # Duplicate folder pointing to profile 1 by name (profile 1 already matched by external_id k_ext_1)
    _make_fake_adspower_profile(cache / "Shop One")
    # Matches profile 2 by name, with active SingletonLock
    src2 = _make_fake_adspower_profile(cache / "Shop Two")
    (src2 / "SingletonLock").write_text("4321", encoding="utf-8")
    # Unmatched folder
    _make_fake_adspower_profile(cache / "k_unknown")
    # Symlink folder (must be ignored)
    (cache / "k_symlink").symlink_to(tmp_path)

    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=hdr) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "Shop One"}).raise_for_status().json()["data"]
        p2 = client.post("/api/v1/profiles", json={"name": "Shop Two"}).raise_for_status().json()["data"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET external_id=? WHERE id=?", ("k_ext_1", p1["id"]))

        # Seed TXT cookie on p1 to verify safe default batch import preserves it
        p1_dir = Path(p1["user_data_dir"])
        cookie_store.write_chromium_cookies(
            p1_dir,
            [{"name": "txt_keep", "value": "v1", "domain": ".shop.test", "path": "/", "expires": int(time.time()) + 3600, "secure": True}],
            mode="replace",
        )

        # Non-admin scoped token must be blocked (403)
        for scope in ("read-only", "browser-control", "cookies", "vault"):
            tok = client.post("/api/v1/auth/tokens", json={"name": f"b-{scope}", "scopes": [scope]}).raise_for_status().json()["data"]["token"]
            assert client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(ads_top)}, headers={"Authorization": f"Bearer {tok}"}).status_code == 403
            assert client.post("/api/v1/import-local-dir/batch", json={"items": []}, headers={"Authorization": f"Bearer {tok}"}).status_code == 403

        # Top-level adspower_global auto-resolves to cwd_global/cache
        scan = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(ads_top)}).raise_for_status().json()["data"]
        assert Path(scan["root_dir"]) == cache.resolve()
        s = scan["summary"]
        assert s["matched_count"] == 2
        assert s["unmatched_count"] == 1
        assert s["ambiguous_count"] == 1
        assert s["running_source_count"] == 1
        assert s["total_dirs"] == 4  # symlink ignored

        by_pid = {m["profile_id"]: m for m in scan["matched"]}
        assert by_pid[p1["id"]]["match_by"] == "external_id"
        assert by_pid[p1["id"]]["target_has_cookies"] is True
        assert by_pid[p2["id"]]["match_by"] == "name"
        assert by_pid[p2["id"]]["source_running"] is True

        # Empty profile_ids filter is fail-closed (0 matches)
        empty_scan = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(ads_top), "profile_ids": []}).raise_for_status().json()["data"]
        assert empty_scan["summary"]["matched_count"] == 0

        # profile_ids scoping to [p1] returns only p1
        scoped_scan = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(ads_top), "profile_ids": [p1["id"]]}).raise_for_status().json()["data"]
        assert [m["profile_id"] for m in scoped_scan["matched"]] == [p1["id"]]

        # Batch import (force=False): p1 succeeds & preserves TXT cookie, p2 fails on SingletonLock without aborting p1
        batch = client.post(
            "/api/v1/import-local-dir/batch",
            json={
                "items": [{"profile_id": m["profile_id"], "source_dir": m["source_dir"]} for m in scan["matched"]],
                "parts": ["storage", "bookmarks", "history"],
                "force": False,
            },
        ).raise_for_status().json()["data"]
        assert batch["succeeded"] == 1
        assert batch["failed_count"] == 1
        assert batch["results"][0]["profile_id"] == p1["id"]
        assert batch["failed"][0]["profile_id"] == p2["id"]
        assert "运行锁" in batch["failed"][0]["reason"]
        assert (p1_dir / "Default" / "Local Storage" / "leveldb" / "000003.log").is_file()
        assert not (p1_dir / "Default" / "Extension State").exists()
        assert [c["name"] for c in cookie_store.read_cookies(p1_dir, strict=True)] == ["txt_keep"]


def test_issue36_adspower_source_cache_prefix_flower_resume_passwords_and_extensions(data_dir, tmp_path, monkeypatch):
    import sqlite3 as _sq
    from cryptography.hazmat.primitives import padding as _pad
    from cryptography.hazmat.primitives.ciphers import Cipher as _Cipher, algorithms as _alg, modes as _modes
    from moltskin.services.core import vault as _vault

    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()

    def _enc_peanuts_mac(plain: str) -> bytes:
        padder = _pad.PKCS7(128).padder()
        padded = padder.update(plain.encode("utf-8")) + padder.finalize()
        enc = _Cipher(_alg.AES(lpi._MOCK_KEYCHAIN_KEY_MAC), _modes.CBC(b" " * 16)).encryptor()
        return b"v10" + enc.update(padded) + enc.finalize()

    ads_top = tmp_path / "adspower_global"
    # Empty cwd_global/cache should be skipped in favor of cwd_global/source/cache
    (ads_top / "cwd_global" / "cache").mkdir(parents=True)
    cache = ads_top / "cwd_global" / "source" / "cache"

    # 1) Normal AdsPower folder k100c34j_h14usit + sibling Firefox FlowerBrowser folder k100c34j_h14usit_flower
    src_main = _make_fake_adspower_profile(cache / "k100c34j_h14usit")
    ff_dir = cache / "k100c34j_h14usit_flower"
    ff_dir.mkdir(parents=True)
    (ff_dir / "places.sqlite").write_bytes(b"sqlite")
    (ff_dir / "prefs.js").write_text("// gecko\n", encoding="utf-8")

    # 2) Sole _flower folder with Chromium markers -> matches via prefix with is_flower=True
    src_flower_cr = _make_fake_adspower_profile(cache / "k19qgcvb_h14usit_flower")

    # 3) Two Chromium folders tying on the same prefix -> BOTH ambiguous
    _make_fake_adspower_profile(cache / "ktie0001_a")
    _make_fake_adspower_profile(cache / "ktie0001_b")

    # 4) Exact match beats prefix match regardless of alphabetical order
    _make_fake_adspower_profile(cache / "kexact01_dup")
    src_exact = _make_fake_adspower_profile(cache / "kexact01")
    for sdir in (src_main, src_flower_cr, src_exact):
        for fn in ("Login Data", "Login Data-wal", "Login Data-shm"):
            (sdir / "Default" / fn).unlink(missing_ok=True)

    # Seed Local State + Login Data on src_main
    (src_main / "Local State").write_text('{"os_crypt":{"audit_enabled":true,"encrypted_key":"c2VjcmV0"}}', encoding="utf-8")
    ld_path = src_main / "Default" / "Login Data"
    with _sq.connect(str(ld_path)) as conn:
        conn.execute(
            "CREATE TABLE logins (origin_url TEXT, action_url TEXT, signon_realm TEXT, "
            "username_value TEXT, password_value BLOB, blacklisted_by_user INTEGER DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO logins VALUES (?, '', '', ?, ?, 0)",
            ("https://shop.example.test/login", "alice@example.test", _enc_peanuts_mac("S3cret!Mock")),
        )
        conn.execute(
            "INSERT INTO logins VALUES (?, '', '', ?, ?, 0)",
            ("https://bank.example.test/login", "bob@example.test", b"v10" + b"\x99" * 32),
        )
        conn.execute(
            "INSERT INTO logins VALUES (?, '', '', '', ?, 1)",
            ("https://never.example.test", b""),
        )

    # Seed extensions on src_main & src_flower_cr
    ext_a = src_main / "Default" / "Extensions" / ("a" * 32) / "1.2.3"
    (ext_a / "_locales" / "en").mkdir(parents=True)
    (ext_a / "manifest.json").write_text('{"name":"__MSG_extName__","version":"1.2.3","default_locale":"en"}', encoding="utf-8")
    (ext_a / "_locales" / "en" / "messages.json").write_text('{"extName":{"message":"My Wallet"}}', encoding="utf-8")
    (src_main / "Default" / "Preferences").write_text(
        '{"extensions":{"settings":{'
        f'"{("b" * 32)}":{{"location":5,"manifest":{{"name":"Component"}}}},'
        f'"{("c" * 32)}":{{"location":1,"manifest":{{"name":"AdGuard","version":"4.0"}}}}'
        "}}}",
        encoding="utf-8",
    )
    (src_main / "Default" / "Secure Preferences").write_text(
        '{"extensions":{"settings":{'
        f'"{("d" * 32)}":{{"location":5,"manifest":{{"name":"Gemini in Chrome"}}}},'
        f'"{("e" * 32)}":{{"location":1,"manifest":{{"name":"MetaMask","version":"12.0"}}}}'
        "}}}",
        encoding="utf-8",
    )
    ext_a2 = src_flower_cr / "Default" / "Extensions" / ("a" * 32) / "1.2.3"
    ext_a2.mkdir(parents=True)
    (ext_a2 / "manifest.json").write_text('{"name":"__MSG_extName__","version":"1.2.3"}', encoding="utf-8")

    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=hdr) as client:
        def _mk(name, ext_id):
            p = client.post("/api/v1/profiles", json={"name": name}).raise_for_status().json()["data"]
            with db.session() as conn:
                conn.execute("UPDATE profiles SET external_id=? WHERE id=?", (ext_id, p["id"]))
            return p

        p_main = _mk("MainShop", "k100c34j")
        p_fl = _mk("FlowerShop", "k19qgcvb")
        _mk("TieShop", "ktie0001")
        p_ex = _mk("ExactShop", "kexact01")

        # 403 scope check on all 3 new routes
        for scope in ("read-only", "browser-control", "cookies", "vault"):
            tok = client.post("/api/v1/auth/tokens", json={"name": f"r2-{scope}", "scopes": [scope]}).raise_for_status().json()["data"]["token"]
            h = {"Authorization": f"Bearer {tok}"}
            assert client.post("/api/v1/import-local-dir/passwords/scan", json={"items": []}, headers=h).status_code == 403
            assert client.post("/api/v1/import-local-dir/passwords/import", json={"items": []}, headers=h).status_code == 403
            assert client.post("/api/v1/import-local-dir/extensions/scan", json={"items": []}, headers=h).status_code == 403

        # Auto-resolve from top-level adspower_global and cwd_global
        for probe in (ads_top, ads_top / "cwd_global", ads_top / "cwd_global" / "source", cache):
            sc = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(probe)}).raise_for_status().json()["data"]
            assert Path(sc["root_dir"]) == cache.resolve()

        scan = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(ads_top)}).raise_for_status().json()["data"]
        s = scan["summary"]
        assert s["matched_count"] == 3
        assert s["unsupported_count"] == 1
        assert s["ambiguous_count"] == 3  # ktie0001_a, ktie0001_b, kexact01_dup
        assert s["already_imported_count"] == 0
        assert scan["unsupported_dirs"][0]["folder_name"] == "k100c34j_h14usit_flower"
        assert {a["folder_name"] for a in scan["ambiguous"]} == {"ktie0001_a", "ktie0001_b", "kexact01_dup"}

        by_pid = {m["profile_id"]: m for m in scan["matched"]}
        assert by_pid[p_main["id"]]["match_by"] == "external_id_prefix"
        assert by_pid[p_main["id"]]["folder_name"] == "k100c34j_h14usit"
        assert by_pid[p_fl["id"]]["match_by"] == "external_id_prefix"
        assert by_pid[p_fl["id"]]["is_flower"] is True
        assert by_pid[p_ex["id"]]["match_by"] == "external_id"
        assert by_pid[p_ex["id"]]["folder_name"] == "kexact01"

        # Import p_main -> resume scan flags p_main as already_imported
        client.post(
            "/api/v1/import-local-dir/batch",
            json={"items": [{"profile_id": p_main["id"], "source_dir": str(src_main)}], "parts": ["storage"]},
        ).raise_for_status()
        scan2 = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(ads_top)}).raise_for_status().json()["data"]
        by_pid2 = {m["profile_id"]: m for m in scan2["matched"]}
        assert by_pid2[p_main["id"]]["already_imported"] is True
        assert by_pid2[p_main["id"]]["last_imported_parts"] == ["storage"]
        assert by_pid2[p_fl["id"]]["already_imported"] is False
        assert scan2["summary"]["already_imported_count"] == 1

        # Password scan: never leaks plaintext password or raw encrypted_key
        items_payload = [{"profile_id": m["profile_id"], "profile_name": m["profile_name"], "source_dir": m["source_dir"]} for m in scan["matched"]]
        resp_pwd = client.post("/api/v1/import-local-dir/passwords/scan", json={"items": items_payload})
        assert resp_pwd.status_code == 200
        assert "S3cret!Mock" not in resp_pwd.text
        assert "c2VjcmV0" not in resp_pwd.text
        ps = resp_pwd.json()["data"]["summary"]
        assert ps["total_entries"] == 2
        assert ps["decryptable_entries"] == 1
        assert ps["undecryptable_entries"] == 1
        assert ps["local_state_sample"]["audit_enabled"] is True

        # Password import (idempotent)
        imp1 = client.post("/api/v1/import-local-dir/passwords/import", json={"items": items_payload}).raise_for_status().json()["data"]
        assert imp1["created"] == 1 and imp1["undecryptable_skipped"] == 1
        v_items = _vault.list_items(profile_id=p_main["id"])
        assert len(v_items) == 1
        assert _vault.reveal_secret(v_items[0]["id"])["password"] == "S3cret!Mock"
        imp2 = client.post("/api/v1/import-local-dir/passwords/import", json={"items": items_payload}).raise_for_status().json()["data"]
        assert imp2["created"] == 0 and imp2["skipped"] == 1

        # Extension scan
        ext_res = client.post("/api/v1/import-local-dir/extensions/scan", json={"items": items_payload}).raise_for_status().json()["data"]
        by_cid = {e["chrome_id"]: e for e in ext_res["extensions"]}
        assert ("b" * 32) not in by_cid
        assert ("d" * 32) not in by_cid
        assert by_cid["a" * 32]["display_name"] == "My Wallet"
        assert by_cid["a" * 32]["profile_count"] == 2
        assert by_cid["c" * 32]["display_name"] == "AdGuard"
        assert by_cid["c" * 32]["profile_count"] == 1
        assert by_cid["e" * 32]["display_name"] == "MetaMask"
        assert by_cid["e" * 32]["profile_count"] == 1


def test_batch_import_generalization_guards_and_unrecognized_passwords(data_dir, tmp_path, monkeypatch):
    import sqlite3 as _sq
    from moltskin.services.core import vault as _vault

    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()

    # 1) Generic folder (not AdsPower): prefix match OFF by default, _flower not flagged
    gen_root = tmp_path / "my_profiles"
    src_pref = _make_fake_adspower_profile(gen_root / "shop_12345")
    _make_fake_adspower_profile(gen_root / "shop_backup")
    _make_fake_adspower_profile(gen_root / "myshop_flower")
    for fn in ("Login Data", "Login Data-wal", "Login Data-shm"):
        (src_pref / "Default" / fn).unlink(missing_ok=True)
    # Proprietary Base64 ciphertext without v10/v11/v20 prefix MUST NOT be imported as plaintext
    with _sq.connect(str(src_pref / "Default" / "Login Data")) as conn:
        conn.execute(
            "CREATE TABLE logins (origin_url TEXT, action_url TEXT, signon_realm TEXT, "
            "username_value TEXT, password_value BLOB, blacklisted_by_user INTEGER DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO logins VALUES (?, '', '', ?, ?, 0)",
            ("https://vault.example.test", "carol", b"U2FsdGVkX1+abc123ciphertext=="),
        )

    # 2) Dolphin Anty nested data_dir/Default layout
    dolphin_top = tmp_path / "dolphin_anty"
    dolphin_prof = dolphin_top / "browser_profiles" / "dp_99" / "data_dir"
    _make_fake_adspower_profile(dolphin_prof)
    udd, sub = lpi.resolve_chromium_profile_dir(str(dolphin_top / "browser_profiles" / "dp_99"))
    assert udd == dolphin_prof.resolve() and sub == (dolphin_prof / "Default").resolve()

    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=hdr) as client:
        def _mk(name, ext_id):
            p = client.post("/api/v1/profiles", json={"name": name}).raise_for_status().json()["data"]
            with db.session() as conn:
                conn.execute("UPDATE profiles SET external_id=? WHERE id=?", (ext_id, p["id"]))
            return p

        p_shop = _mk("ShopGeneric", "shop")
        p_fl = _mk("MyShopFlower", "myshop_flower")
        p_dp = _mk("DolphinWin", "dp_99")

        # Default generic scan: prefix_match_enabled=False -> shop_12345 unmatched, myshop_flower exact without is_flower
        sc_default = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(gen_root)}).raise_for_status().json()["data"]
        assert sc_default["source_hint"] == "generic"
        assert sc_default["prefix_match_enabled"] is False
        assert [m["profile_id"] for m in sc_default["matched"]] == [p_fl["id"]]
        assert sc_default["matched"][0]["is_flower"] is False

        # Explicit allow_prefix_match=True: matches shop_12345, still ignores shop_backup
        sc_pref = client.post(
            "/api/v1/import-local-dir/batch-scan",
            json={"root_dir": str(gen_root), "allow_prefix_match": True},
        ).raise_for_status().json()["data"]
        assert sc_pref["prefix_match_enabled"] is True
        by_pid = {m["profile_id"]: m for m in sc_pref["matched"]}
        assert by_pid[p_shop["id"]]["folder_name"] == "shop_12345"
        assert {u["folder_name"] for u in sc_pref["unmatched_dirs"]} == {"shop_backup"}

        # Dolphin Anty auto-resolution
        sc_dp = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(dolphin_top)}).raise_for_status().json()["data"]
        assert sc_dp["source_hint"] == "dolphin_anty"
        assert [m["profile_id"] for m in sc_dp["matched"]] == [p_dp["id"]]

        # Unprefixed Base64 ciphertext is rejected from Vault import & kept in inventory
        pwd_items = [{"profile_id": p_shop["id"], "profile_name": "ShopGeneric", "source_dir": str(src_pref)}]
        pscan = client.post("/api/v1/import-local-dir/passwords/scan", json={"items": pwd_items}).raise_for_status().json()["data"]
        assert pscan["summary"]["decryptable_entries"] == 0
        assert pscan["summary"]["undecryptable_entries"] == 1
        assert pscan["inventory"][0]["encryption_kind"] == "unrecognized_format"
        pimp = client.post("/api/v1/import-local-dir/passwords/import", json={"items": pwd_items}).raise_for_status().json()["data"]
        assert pimp["created"] == 0 and pimp["undecryptable_skipped"] == 1
        assert _vault.list_items(profile_id=p_shop["id"]) == []

        # Per-part resume union tracking
        client.post(f"/api/v1/profiles/{p_shop['id']}/import-local-dir", json={"source_dir": str(src_pref), "parts": ["bookmarks"]}).raise_for_status()
        sc_r1 = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(gen_root), "allow_prefix_match": True}).raise_for_status().json()["data"]
        assert next(m for m in sc_r1["matched"] if m["profile_id"] == p_shop["id"])["last_imported_parts"] == ["bookmarks"]
        client.post(f"/api/v1/profiles/{p_shop['id']}/import-local-dir", json={"source_dir": str(src_pref), "parts": ["storage"]}).raise_for_status()
        sc_r2 = client.post("/api/v1/import-local-dir/batch-scan", json={"root_dir": str(gen_root), "allow_prefix_match": True}).raise_for_status().json()["data"]
        assert next(m for m in sc_r2["matched"] if m["profile_id"] == p_shop["id"])["last_imported_parts"] == ["bookmarks", "storage"]
