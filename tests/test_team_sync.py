"""End-to-end tests for Stage 1 Team Collaboration (E2EE .mskin bundles, BYOS sync & lease locks)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from platforms import current as host_platform
from moltskin.services.core import cookies as cookie_store, db, main, secret_store, security, sync_storage, team_sync


@pytest.fixture
def api(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {security.get_token()}"}) as client:
        yield client


def _seed_profile_with_proxy_and_cookie(api, name: str = "Team-US-01"):
    px = api.post(
        "/api/v1/proxies",
        json={
            "name": "us-isp",
            "protocol": "socks5",
            "host": "198.51.100.77",
            "port": 10001,
            "username": "team_px_u",
            "password": "TeamProxySecret99!",
        },
    ).raise_for_status().json()["data"]
    prof = api.post(
        "/api/v1/profiles",
        json={
            "name": name,
            "social_platform": "tiktok",
            "account_username": "ops01@team.example",
            "account_password": "TeamAccountSecret88!",
            "totp_secret": "JBSWY3DPEHPK3PXP",
            "proxy_id": px["id"],
            "remark": "shared team account",
        },
    ).raise_for_status().json()["data"]
    cookie_store.write_cookies(
        prof["user_data_dir"],
        [{"name": "sessionid", "value": "tok_team_cookie_777", "domain": ".tiktok.com", "path": "/", "secure": True}],
        mode="replace",
        engine="chromium",
    )
    return prof, px


def test_mskin_bundle_e2ee_export_import_and_cross_os_guard(api, monkeypatch):
    prof, _ = _seed_profile_with_proxy_and_cookie(api, "Bundle-Source")

    # Export E2EE .mskin bundle
    exp = api.post(
        f"/api/v1/sync/profiles/{prof['id']}/export-bundle",
        json={"passphrase": "TeamPass2026!", "include_state": True},
    )
    assert exp.status_code == 200
    bundle = exp.content
    assert bundle.startswith(team_sync.BUNDLE_MAGIC)
    # Zero plaintext leakage inside encrypted bundle
    for secret in (b"TeamAccountSecret88!", b"TeamProxySecret99!", b"JBSWY3DPEHPK3PXP", b"tok_team_cookie_777"):
        assert secret not in bundle

    # Wrong passphrase rejected
    bad = api.post(
        "/api/v1/sync/import-bundle",
        files={"file": ("src.mskin", bundle, "application/octet-stream")},
        data={"passphrase": "WrongPassword", "mode": "new"},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "WRONG_PASSPHRASE"

    # Cross-OS import triggers 409 warning unless allow_cross_os=true
    fake_other_os = "windows" if host_platform.family != "windows" else "macos"
    monkeypatch.setattr(team_sync.host_platform, "family", fake_other_os)
    blocked = api.post(
        "/api/v1/sync/import-bundle",
        files={"file": ("src.mskin", bundle, "application/octet-stream")},
        data={"passphrase": "TeamPass2026!", "mode": "new", "allow_cross_os": "false"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "CROSS_OS_MISMATCH"

    # Allowing cross-OS restores full profile, credentials, proxy, and portable cookies
    restored = api.post(
        "/api/v1/sync/import-bundle",
        files={"file": ("src.mskin", bundle, "application/octet-stream")},
        data={"passphrase": "TeamPass2026!", "mode": "new", "allow_cross_os": "true"},
    ).raise_for_status().json()["data"]
    assert restored["profile_id"] != prof["id"]
    assert restored["cookies_applied"] == 1
    assert restored["proxy_bound"] is True
    assert restored["cross_os"] is True

    with db.session() as conn:
        row = conn.execute("SELECT * FROM profiles WHERE id=?", (restored["profile_id"],)).fetchone()
        assert secret_store.decrypt(row["account_password"]) == "TeamAccountSecret88!"
        assert secret_store.decrypt(row["totp_secret"]) == "JBSWY3DPEHPK3PXP"
    restored_cookies = cookie_store.read_cookies(row["user_data_dir"], engine="chromium")
    assert any(c["name"] == "sessionid" and c["value"] == "tok_team_cookie_777" for c in restored_cookies)


def test_byos_local_folder_team_sync_invite_locks_and_two_way_sync(api, tmp_path):
    shared_dir = tmp_path / "team-nas-share"
    prof, _ = _seed_profile_with_proxy_and_cookie(api, "Shared-Store-01")

    # Configure local shared folder sync backend
    saved = api.put(
        "/api/v1/sync/config",
        json={
            "enabled": True,
            "provider": "local",
            "member_name": "Alice-Mac",
            "prefix": "acme-ops",
            "local_dir": str(shared_dir),
            "passphrase": "AcmeTeamSecret!",
            "auto_lock_pull": True,
            "auto_push_on_close": True,
        },
    ).raise_for_status().json()["data"]
    assert saved["enabled"] is True
    assert saved["has_passphrase"] is True
    assert "AcmeTeamSecret!" not in json.dumps(saved)

    # Connection probe succeeds
    probe = api.post("/api/v1/sync/test", json={}).raise_for_status().json()["data"]
    assert probe["ok"] is True

    # Invite code export & import roundtrip
    invite = api.post("/api/v1/sync/invite/export").raise_for_status().json()["data"]
    assert invite["invite_code"].startswith(team_sync.INVITE_PREFIX)
    joined = api.post(
        "/api/v1/sync/invite/import",
        json={"invite_code": invite["invite_code"], "passphrase": "AcmeTeamSecret!", "member_name": "Bob-Win"},
    ).raise_for_status().json()["data"]
    assert joined["enabled"] is True
    assert joined["member_name"] == "Bob-Win"

    # Push profile to shared folder -> stored files must be ciphertext only
    pushed = api.post(f"/api/v1/sync/profiles/{prof['id']}/push", json={}).raise_for_status().json()["data"]
    assert pushed["revision"] == 1
    manifest_disk = (shared_dir / "acme-ops" / "profiles" / prof["id"] / "manifest.enc").read_bytes()
    state_disk = (shared_dir / "acme-ops" / "profiles" / prof["id"] / "state.enc").read_bytes()
    assert b"TeamAccountSecret88!" not in manifest_disk
    assert b"tok_team_cookie_777" not in state_disk

    # Simulate another teammate holding an active lease lock
    lock_file = shared_dir / "acme-ops" / "locks" / f"{prof['id']}.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text(
        json.dumps({
            "profile_id": prof["id"],
            "holder": "张三-Win",
            "device_id": "dev_other_teammate",
            "host_os": "windows",
            "acquired_at": db.now(),
            "heartbeat_at": db.now(),
            "lease_ttl": 120,
        }),
        encoding="utf-8",
    )

    st = api.get("/api/v1/sync/status").raise_for_status().json()["data"]
    assert prof["id"] in st["locks"]
    assert st["locks"][prof["id"]]["holder"] == "张三-Win"
    assert st["locks"][prof["id"]]["held_by_me"] is False

    # Launching / acquiring lock must fail closed with 409 TEAM_PROFILE_LOCKED
    with pytest.raises(team_sync.TeamSyncError) as exc_info:
        team_sync.on_before_launch(prof["id"])
    assert exc_info.value.code == "TEAM_PROFILE_LOCKED"
    assert "张三-Win" in exc_info.value.message

    # Force unlock clears the teammate lock
    unlocked = api.post(f"/api/v1/sync/profiles/{prof['id']}/unlock", json={"force": True}).raise_for_status().json()["data"]
    assert unlocked["released"] is True
    assert not lock_file.exists()

    # Delete local profile then run two-way sync_now -> pulls it right back from team storage!
    api.delete(f"/api/v1/profiles/{prof['id']}?delete_data=true").raise_for_status()
    assert api.get("/api/v1/profiles").json()["data"]["items"] == []

    synced = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert synced["pulled"] == 1
    items = api.get("/api/v1/profiles").json()["data"]["items"]
    assert len(items) == 1 and items[0]["id"] == prof["id"]


def test_s3_sigv4_signing_and_webdav_storage_against_local_server():
    # 1) Verify S3 SigV4 produces canonical AWS4-HMAC-SHA256 headers
    s3 = sync_storage.S3SigV4Storage(
        endpoint="https://example.r2.cloudflarestorage.com",
        bucket="team-bucket",
        access_key="AKIA_TEST",
        secret_key="SECRET_TEST",
        region="auto",
        prefix="ws",
    )
    hdrs = s3._signed_headers("PUT", "/team-bucket/ws/a.enc", "example.r2.cloudflarestorage.com", payload=b"hello")
    assert hdrs["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST/")
    assert "Signature=" in hdrs["Authorization"]
    assert len(hdrs["x-amz-content-sha256"]) == 64

    # 2) Verify WebDAV backend end-to-end against an in-process mock WebDAV server
    store: dict[str, bytes] = {}

    class _MockDAV(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_MKCOL(self):
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_PUT(self):
            length = int(self.headers.get("Content-Length") or 0)
            path = unquote(self.path).strip("/")
            store[path] = self.rfile.read(length)
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            path = unquote(self.path).strip("/")
            if path not in store:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = store[path]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self):
            path = unquote(self.path).strip("/")
            store.pop(path, None)
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_PROPFIND(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            req_dir = unquote(self.path).strip("/")
            items_xml = []
            seen_dirs = set()
            prefix = req_dir + "/" if req_dir else ""
            for k in sorted(store.keys()):
                if not k.startswith(prefix):
                    continue
                rest = k[len(prefix) :]
                if "/" in rest:
                    sub = rest.split("/", 1)[0]
                    full_d = f"/{prefix}{sub}/"
                    if full_d not in seen_dirs:
                        seen_dirs.add(full_d)
                        items_xml.append(f"<d:response><d:href>{full_d}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>")
                else:
                    items_xml.append(f"<d:response><d:href>/{k}</d:href><d:propstat><d:prop><d:resourcetype/></d:prop></d:propstat></d:response>")
            body = f'<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">{"".join(items_xml)}</d:multistatus>'.encode("utf-8")
            self.send_response(207)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockDAV)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        dav = sync_storage.WebDAVStorage(f"http://127.0.0.1:{srv.server_port}/dav", username="u", password="p", prefix="team1")
        assert dav.test_connection()["ok"] is True
        dav.put_bytes("profiles/pf_1/manifest.enc", b"cipher-1")
        assert dav.get_bytes("profiles/pf_1/manifest.enc") == b"cipher-1"
        assert dav.list_keys("profiles") == ["profiles/pf_1/manifest.enc"]
        dav.delete("profiles/pf_1/manifest.enc")
        assert dav.get_bytes("profiles/pf_1/manifest.enc") is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_team_sync_security_scope_and_ui_rendered(api):
    # Auth required
    denied = {"Authorization": "Bearer invalid"}
    assert api.get("/api/v1/sync/config", headers=denied).status_code == 401
    assert api.post("/api/v1/sync/now", headers=denied).status_code == 401

    # Read-only & browser-control tokens cannot access team sync endpoints (requires update/admin)
    ro = security.create_scoped_token(name="ro", scopes=["read-only", "browser-control"])
    ro_hdr = {"Authorization": f"Bearer {ro['token']}"}
    assert api.get("/api/v1/sync/config", headers=ro_hdr).status_code == 403
    assert api.get("/api/v1/sync/profiles/test/revision", headers=ro_hdr).status_code == 403
    assert api.post("/api/v1/sync/now", headers=ro_hdr).status_code == 403

    # Settings panel + modals + team-sync.js served cleanly (200)
    from moltskin.services.core.web_templates import render_index_html

    html = render_index_html(Path(__file__).resolve().parents[1] / "web")
    assert 'id="teamSyncPanelCard"' in html
    assert 'id="teamInviteMask"' in html
    assert 'id="bundleExportMask"' in html
    assert 'id="bundleImportMask"' in html
    assert 'id="tsConflictsBox"' in html
    assert 'id="winTeamSyncBtn"' in html
    assert '/js/team-sync.js' in html
    assert api.get("/js/team-sync.js").status_code == 200


def test_three_way_hash_sync_conflict_detection_and_vault_refresh(api, tmp_path):
    shared_dir = tmp_path / "team-3way"
    prof, _ = _seed_profile_with_proxy_and_cookie(api, "ThreeWay-01")
    api.put(
        "/api/v1/sync/config",
        json={
            "enabled": True,
            "provider": "local",
            "member_name": "Device-A",
            "prefix": "ws3",
            "local_dir": str(shared_dir),
            "passphrase": "StrongTeamKey!",
        },
    ).raise_for_status()

    # 1) Initial sync pushes v1; immediate re-sync reports unchanged (zero redundant push)
    s1 = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert s1["pushed"] == 1 and s1["pulled"] == 0
    s2 = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert s2["pushed"] == 0 and s2["pulled"] == 0 and s2["unchanged"] == 1

    # 2) Edit profile locally -> 3-way hash detects local_dirty and automatically pushes v2!
    api.patch(
        f"/api/v1/profiles/{prof['id']}",
        json={"remark": "edited locally", "account_password": "UpdatedLocalPwd!"},
    ).raise_for_status()
    s3 = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert s3["pushed"] == 1 and s3["conflicts"] == []
    assert s3["pushed_items"][0]["revision"] == 2

    # 3) True divergence: remote advances to v3 while local ALSO changes -> conflict recorded, zero overwrite!
    storage = sync_storage.LocalFolderStorage(shared_dir, prefix="ws3")
    raw_mf = storage.get_bytes(f"profiles/{prof['id']}/manifest.enc")
    remote_mf = json.loads(team_sync.decrypt_envelope(raw_mf, "StrongTeamKey!").decode("utf-8"))
    remote_mf["revision"] = 3
    remote_mf["updated_by"] = "Teammate-B"
    remote_mf["profile"]["remark"] = "teammate remote edit"
    remote_mf["profile"]["account_password"] = "TeammateNewPwd!"
    storage.put_bytes(
        f"profiles/{prof['id']}/manifest.enc",
        team_sync.encrypt_envelope(json.dumps(remote_mf, ensure_ascii=False).encode("utf-8"), "StrongTeamKey!"),
    )
    api.patch(f"/api/v1/profiles/{prof['id']}", json={"remark": "conflicting local edit"}).raise_for_status()

    s4 = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert len(s4["conflicts"]) == 1
    assert s4["pushed"] == 0 and s4["pulled"] == 0
    st = api.get("/api/v1/sync/status").raise_for_status().json()["data"]
    assert len(st["conflicts"]) == 1

    # 4) Resolving via pull updates local profile + refreshes Vault password + clears conflict
    api.post(f"/api/v1/sync/profiles/{prof['id']}/pull", json={"allow_cross_os": True}).raise_for_status()
    with db.session() as conn:
        prow = conn.execute("SELECT remark, account_password FROM profiles WHERE id=?", (prof["id"],)).fetchone()
        vrow = conn.execute("SELECT password_enc FROM vault_items WHERE profile_id=?", (prof["id"],)).fetchone()
        assert prow["remark"] == "teammate remote edit"
        assert secret_store.decrypt(prow["account_password"]) == "TeammateNewPwd!"
        assert secret_store.decrypt(vrow["password_enc"]) == "TeammateNewPwd!"
    st_after = api.get("/api/v1/sync/status").raise_for_status().json()["data"]
    assert st_after["conflicts"] == []


def test_lock_token_guard_launch_abort_and_storage_security(api, tmp_path):
    shared_dir = tmp_path / "team-locks"
    prof, _ = _seed_profile_with_proxy_and_cookie(api, "Lock-Test-01")
    api.put(
        "/api/v1/sync/config",
        json={
            "enabled": True,
            "provider": "local",
            "member_name": "Device-A",
            "prefix": "lk",
            "local_dir": str(shared_dir),
            "passphrase": "LockSecret!",
        },
    ).raise_for_status()

    # Stale lock token cannot delete a newer session's lock
    doc1 = team_sync.acquire_lock(prof["id"])
    doc2 = team_sync.acquire_lock(prof["id"], force=True)
    assert doc1["lock_token"] != doc2["lock_token"]

    stale_rel = team_sync.release_lock(prof["id"], expected_token=doc1["lock_token"])
    assert stale_rel["released"] is False
    assert (shared_dir / "lk" / "locks" / f"{prof['id']}.lock").is_file()

    # Launch abort immediately releases matching token
    team_sync.on_launch_aborted(prof["id"], doc2["lock_token"])
    assert not (shared_dir / "lk" / "locks" / f"{prof['id']}.lock").exists()

    # release_all_my_locks cleans up every held lock on graceful quit
    team_sync.acquire_lock(prof["id"])
    assert team_sync.release_all_my_locks() == 1
    assert not (shared_dir / "lk" / "locks" / f"{prof['id']}.lock").exists()

    # LocalFolderStorage rejects symlinks escaping sync root
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    storage = sync_storage.LocalFolderStorage(shared_dir, prefix="lk")
    (storage.root / "escape.txt").symlink_to(outside)
    with pytest.raises(sync_storage.SyncStorageError):
        storage.get_bytes("escape.txt")

    # S3 XML error parser returns human-readable Chinese guidance and rejects XXE
    import httpx

    fake_resp = httpx.Response(
        403,
        content=b'<?xml version="1.0"?><Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>',
    )
    msg = sync_storage._parse_s3_error(fake_resp, "写入")
    assert "AccessDenied" in msg and "权限" in msg
    with pytest.raises(sync_storage.SyncStorageError):
        sync_storage._safe_xml_parse(b'<!DOCTYPE foo [<!ENTITY xxe "boom">]><r/>', "test")


@pytest.fixture
def shared_window(api, tmp_path):
    prof, _ = _seed_profile_with_proxy_and_cookie(api, "Lease verification")
    team_sync.save_config({
        "enabled": True, "provider": "local", "member_name": "Member A", "prefix": "workspace",
        "local_dir": str(tmp_path / "share"), "passphrase": "local-tests", "lease_ttl_sec": 30,
    })
    cfg = team_sync.get_decrypted_config()
    with sync_storage.build_storage(cfg) as storage:
        try:
            yield prof["id"], cfg, storage
        finally:
            team_sync.release_all_my_locks()


def test_force_confirmation_only_overwrites_the_revision_displayed(shared_window, api):
    pid, _, storage = shared_window
    path = f"/api/v1/sync/profiles/{pid}"
    assert api.get(path + "/revision").json()["data"]["revision"] == 0
    team_sync.push_profile(pid)
    shown = api.get(path + "/revision").json()["data"]
    assert shown == {"revision": 1, "updated_by": "Member A"}
    api.patch(f"/api/v1/profiles/{pid}", json={"remark": "during confirm"}).raise_for_status()
    assert team_sync.push_profile(pid)["revision"] == 2
    published = storage.get_bytes(team_sync._manifest_key(pid))
    stale = api.post(path + "/push", json={"force": True, "expected_revision": shown["revision"]})
    assert stale.status_code == 409 and stale.json()["error"]["remote_rev"] == 2
    assert storage.get_bytes(team_sync._manifest_key(pid)) == published
    fresh = api.post(path + "/push", json={"force": True, "expected_revision": 2})
    assert fresh.json()["data"]["revision"] == 3
    assert storage.get_bytes(team_sync._lock_key(pid)) is None


def test_legacy_state_upgrades_once_and_config_edits_reuse_ciphertext(shared_window, api):
    pid, cfg, storage = shared_window
    team_sync.push_profile(pid)
    legacy = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    storage.delete(team_sync._snapshot_key(pid, legacy.pop("state_sha256")))
    legacy.pop("state_hash")
    storage.put_bytes(team_sync._manifest_key(pid), team_sync.encrypt_envelope(json.dumps(legacy).encode(), cfg["passphrase"]))
    assert team_sync.pull_profile(pid)["cookies_applied"] == 1
    assert team_sync.push_profile(pid)["state_bytes"] > 0
    v2 = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    api.patch(f"/api/v1/profiles/{pid}", json={"remark": "settings only"}).raise_for_status()
    assert team_sync.push_profile(pid)["state_bytes"] == 0
    v3 = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    assert v3["state_sha256"] == v2["state_sha256"]
    assert v3["profile"]["remark"] == "settings only"
    assert team_sync.pull_profile(pid)["revision"] == 3


def test_committed_write_with_lost_reply_is_not_published_twice(shared_window, monkeypatch):
    pid, cfg, storage = shared_window
    real_swap = sync_storage.LocalFolderStorage.compare_and_swap

    def lose_reply(self, key, previous, data, **kwargs):
        result = real_swap(self, key, previous, data, **kwargs)
        if result and data is not None:
            raise sync_storage.SyncStorageError("reply lost")
        return result

    monkeypatch.setattr(sync_storage.LocalFolderStorage, "compare_and_swap", lose_reply)
    assert team_sync.push_profile(pid)["revision"] == 1
    assert team_sync.sync_all()["unchanged"] == 1
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)["revision"] == 1


def test_batch_rechecks_local_and_cloud_during_download(shared_window, monkeypatch, api):
    pid, cfg, storage = shared_window
    team_sync.push_profile(pid)
    key = team_sync._manifest_key(pid)
    doc = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    doc["revision"] += 1
    doc["profile"]["remark"] = "teammate"
    storage.put_bytes(key, team_sync.encrypt_envelope(json.dumps(doc).encode(), cfg["passphrase"]))
    read_state = team_sync._read_state

    def edit_during_download(*args):
        state = read_state(*args)
        api.patch(f"/api/v1/profiles/{pid}", json={"remark": "local change"}).raise_for_status()
        return state

    monkeypatch.setattr(team_sync, "_read_state", edit_during_download)
    result = team_sync.sync_all()
    assert result["pushed"] == result["pulled"] == 0 and len(result["conflicts"]) == 1
    with db.session() as conn:
        assert conn.execute("SELECT remark FROM profiles WHERE id=?", (pid,)).fetchone()[0] == "local change"
    assert team_sync.get_sync_status()["profiles"][pid]["remote_rev"] == 1


def test_shutdown_does_not_release_slow_closing_session(shared_window, monkeypatch):
    pid, _, storage = shared_window
    entered, finish = threading.Event(), threading.Event()
    original = team_sync._publish_profile

    def pause(*args, **kwargs):
        entered.set()
        assert finish.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(team_sync, "_publish_profile", pause)
    monkeypatch.setattr(team_sync, "CLOSE_WAIT_SECONDS", 0.01)
    token = team_sync.on_before_launch(pid)
    team_sync.on_after_close(pid)
    job = team_sync._pending_closes[pid]
    try:
        assert entered.wait(3)
        assert team_sync.release_all_my_locks() == 0
        assert json.loads(storage.get_bytes(team_sync._lock_key(pid)))["lock_token"] == token
        with pytest.raises(team_sync.TeamSyncError) as busy:
            team_sync.on_before_launch(pid)
        assert busy.value.code == "TEAM_SYNC_BUSY"
    finally:
        finish.set()
        job.join(5)
    assert not job.is_alive()
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync.remote_revision(pid)["revision"] == 1


def test_expired_owner_cannot_renew_delete_or_replace_live_session(shared_window, api):
    pid, cfg, storage = shared_window
    assert team_sync._heartbeat_interval(30) <= 10
    key = team_sync._lock_key(pid)
    first = team_sync.acquire_lock(pid)
    with pytest.raises(team_sync.TeamSyncError, match="占用|使用中"):
        team_sync.acquire_lock(pid)  # Same database identity is not a second licence.
    team_sync._renew_lease(storage, cfg, pid, first["lock_token"])
    assert json.loads(storage.get_bytes(key))["heartbeat_at"] > first["heartbeat_at"]
    expired = dict(first, heartbeat_at="2000-01-01T00:00:00+00:00")
    storage.put_bytes(key, json.dumps(expired).encode())
    with pytest.raises(team_sync.TeamSyncError) as err:
        team_sync._renew_lease(storage, cfg, pid, first["lock_token"])
    assert err.value.code == "TEAM_LEASE_LOST"
    second = team_sync.acquire_lock(pid)
    assert second["lock_token"] != first["lock_token"]
    snapshot = storage.get_bytes(key)
    stale = api.post(f"/api/v1/sync/profiles/{pid}/unlock", json={"force": True, "expected_token": first["lock_token"]})
    assert stale.status_code == 409
    team_sync.on_launch_aborted(pid, first["lock_token"])
    assert storage.get_bytes(key) == snapshot
    assert team_sync._current_token(pid) == second["lock_token"]
    assert api.post(
        f"/api/v1/sync/profiles/{pid}/unlock", json={"force": True, "expected_token": second["lock_token"]}
    ).json()["data"]["released"]
    with pytest.raises(team_sync.TeamSyncError):
        team_sync._renew_lease(storage, cfg, pid, second["lock_token"])
    assert storage.get_bytes(key) is None


def test_broken_and_tokenless_locks_can_only_be_cleared_as_displayed(shared_window, api):
    pid, _, storage = shared_window
    key = team_sync._lock_key(pid)
    endpoint = f"/api/v1/sync/profiles/{pid}/unlock"
    storage.put_bytes(key, b"broken")
    broken = team_sync.list_locks()[pid]
    with pytest.raises(team_sync.TeamSyncError) as blocked:
        team_sync.acquire_lock(pid)
    assert blocked.value.code == "INVALID_TEAM_LOCK"
    legacy = {"profile_id": pid, "device_id": "other", "heartbeat_at": db.now(), "holder": "Old client"}
    storage.put_bytes(key, json.dumps(legacy).encode())
    assert api.post(endpoint, json={"force": True, "expected_token": broken["lock_token"]}).status_code == 409
    shown = team_sync.list_locks()[pid]
    assert shown["holder"] == "Old client" and shown["lock_token"]
    assert api.post(endpoint, json={"force": True, "expected_token": shown["lock_token"]}).json()["data"]["released"]
    assert storage.get_bytes(key) is None


@pytest.mark.parametrize("action", ["heartbeat", "release"])
def test_takeover_between_lease_read_and_write_never_mutates_successor(shared_window, monkeypatch, action):
    pid, cfg, storage = shared_window
    key = team_sync._lock_key(pid)
    held = team_sync.acquire_lock(pid)
    successor = dict(held, lock_token="successor", device_id="peer")
    swap = storage.compare_and_swap

    def takeover(*args, **kwargs):
        storage.put_bytes(key, json.dumps(successor).encode())
        return swap(*args, **kwargs)

    monkeypatch.setattr(storage, "compare_and_swap", takeover)
    if action == "heartbeat":
        with pytest.raises(team_sync.TeamSyncError) as err:
            team_sync._renew_lease(storage, cfg, pid, held["lock_token"])
        assert err.value.code == "TEAM_LEASE_LOST"
    else:
        assert not team_sync._release_lease(storage, cfg, pid, held["lock_token"], force=True)["released"]
    assert json.loads(storage.get_bytes(key)) == successor
    team_sync.on_launch_aborted(pid, held["lock_token"])


def test_force_upload_never_steals_an_active_lease(shared_window):
    pid, cfg, storage = shared_window
    first = team_sync.acquire_lock(pid)
    other = dict(first, device_id="second", lock_token="later", holder="Member B")
    key = team_sync._lock_key(pid)
    storage.put_bytes(key, json.dumps(other).encode())
    with pytest.raises(team_sync.TeamSyncError) as err:
        team_sync.push_profile(pid, force=True)
    assert err.value.code == "TEAM_PROFILE_LOCKED"
    with pytest.raises(team_sync.TeamSyncError):
        team_sync._renew_lease(storage, cfg, pid, first["lock_token"])
    team_sync.on_after_close(pid)
    team_sync.release_all_my_locks()
    assert storage.get_bytes(team_sync._manifest_key(pid)) is None
    assert json.loads(storage.get_bytes(key)) == other
    assert team_sync._current_token(pid) is None


def test_force_unlock_targets_confirmed_remote_owner_even_with_stale_local_heartbeat(shared_window, api):
    pid, _, storage = shared_window
    key = team_sync._lock_key(pid)
    original = team_sync.acquire_lock(pid)
    remote = dict(original, device_id="second", lock_token="new-owner", holder="Member B")
    storage.put_bytes(key, json.dumps(remote).encode())
    endpoint = f"/api/v1/sync/profiles/{pid}/unlock"
    shown = api.get("/api/v1/sync/status").json()["data"]["locks"][pid]["lock_token"]
    assert shown == "new-owner"
    assert api.post(endpoint, json={"expected_token": shown}).status_code == 409
    assert api.post(endpoint, json={"force": True, "expected_token": original["lock_token"]}).status_code == 409
    assert team_sync._current_token(pid) == original["lock_token"]
    assert json.loads(storage.get_bytes(key)) == remote
    assert api.post(endpoint, json={"force": True, "expected_token": shown}).json()["data"]["released"]
    assert team_sync._current_token(pid) is None
    assert storage.get_bytes(key) is None


@pytest.mark.parametrize("force", [False, True])
def test_manual_push_rejects_running_profile_before_accessing_storage(shared_window, api, force, monkeypatch):
    pid, _, storage = shared_window
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    monkeypatch.setattr(team_sync, "_open_storage", lambda *_: pytest.fail("running window touched storage"))
    response = api.post(f"/api/v1/sync/profiles/{pid}/push", json={"force": force})
    assert response.status_code == 409 and "PROFILE_RUNNING" in response.text
    assert storage.list_keys() == []


@pytest.fixture
def pending_browser(shared_window, monkeypatch):
    from unittest.mock import Mock
    from moltskin.services.core import launcher

    pid, _, storage = shared_window
    with db.session() as conn:
        conn.execute("UPDATE profiles SET proxy_id=NULL, headless=1, locale_auto=0 WHERE id=?", (pid,))
    process = Mock(pid=123456, poll=Mock(return_value=None))
    monkeypatch.setattr(launcher.chromium, "prepare_launch", lambda *a, **kw: (["fake"], "159.0.8154.59"))
    monkeypatch.setattr(launcher.chromium, "check_profile_version", lambda *a: None)
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *a, **kw: process)
    return pid, storage, process


def test_cancelled_launch_keeps_lease_until_browser_exits(pending_browser, monkeypatch):
    from unittest.mock import Mock
    from moltskin.services.core import launcher

    pid, storage, process = pending_browser

    def stopping(*_):
        # stop() has committed its state change and is still exporting cookies.
        with db.session() as conn:
            conn.execute("UPDATE sessions SET state='stopping' WHERE profile_id=?", (pid,))
        return True

    monitors = []
    monkeypatch.setattr(launcher.chromium, "owns_lock", stopping)
    monkeypatch.setattr(launcher, "Thread", lambda target, args, **kw: Mock(start=lambda: monitors.append((target, args))))
    with pytest.raises(launcher.LaunchError) as cancelled:
        launcher.launch(pid)
    assert cancelled.value.code == "LAUNCH_CANCELLED"
    assert len(monitors) == 1
    token = team_sync._current_token(pid)
    assert token and json.loads(storage.get_bytes(team_sync._lock_key(pid)))["lock_token"] == token
    with pytest.raises(team_sync.TeamSyncError) as busy:
        team_sync.acquire_lock(pid)
    assert busy.value.code == "TEAM_PROFILE_LOCKED"
    process.wait.return_value = 0
    target, args = monitors[0]
    assert target is launcher._monitor
    target(*args)
    team_sync.release_all_my_locks()
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync._current_token(pid) is None


def test_failure_between_spawn_and_monitor_waits_before_unlock(pending_browser, monkeypatch):
    from unittest.mock import Mock
    from moltskin.services.core import launcher

    pid, storage, process = pending_browser
    monkeypatch.setattr(launcher.chromium, "owns_lock", Mock(side_effect=RuntimeError("startup interrupted")))
    held_at_wait = []

    def exit_child(timeout):
        held_at_wait.append(storage.get_bytes(team_sync._lock_key(pid)))
        process.poll.return_value = 0
        return 0

    process.wait.side_effect = exit_child
    with pytest.raises(RuntimeError, match="startup interrupted"):
        launcher.launch(pid)
    process.terminate.assert_called_once()
    assert len(held_at_wait) == 1 and held_at_wait[0]
    assert team_sync._current_token(pid) is None
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert storage.get_bytes(team_sync._manifest_key(pid)) is None
    assert pid not in team_sync._pending_closes


def test_quit_does_not_unlock_a_browser_that_failed_to_stop(shared_window):
    pid, _, storage = shared_window
    token = team_sync.on_before_launch(pid)
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    try:
        assert team_sync.release_all_my_locks() == 0
        assert json.loads(storage.get_bytes(team_sync._lock_key(pid)))["lock_token"] == token
        team_sync.validate_launch_lease(pid, token)
        storage.delete(team_sync._lock_key(pid))
        with pytest.raises(team_sync.TeamSyncError) as revoked:
            team_sync.validate_launch_lease(pid, token)
        assert revoked.value.code == "TEAM_LEASE_LOST"
    finally:
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='ready' WHERE id=?", (pid,))
        team_sync.on_launch_aborted(pid, token)


def test_revoked_during_state_upload_does_not_commit_or_leave_staging(shared_window, monkeypatch):
    pid, _, storage = shared_window
    write = sync_storage.LocalFolderStorage.put_bytes

    def takeover(self, key, data, **kwargs):
        write(self, key, data, **kwargs)
        if "/state-" in key:
            record = json.loads(self.get_bytes(team_sync._lock_key(pid)))
            record.update(lock_token="new", device_id="other")
            write(self, team_sync._lock_key(pid), json.dumps(record).encode())

    monkeypatch.setattr(sync_storage.LocalFolderStorage, "put_bytes", takeover)
    with pytest.raises(team_sync.TeamSyncError) as lost:
        team_sync.push_profile(pid)
    assert lost.value.code == "TEAM_LEASE_LOST"
    assert storage.list_keys("profiles") == []
    assert json.loads(storage.get_bytes(team_sync._lock_key(pid)))["lock_token"] == "new"


def test_final_push_finishes_before_reopen_and_shutdown(shared_window, api):
    pid, cfg, storage = shared_window
    one = team_sync.on_before_launch(pid)
    api.patch(f"/api/v1/profiles/{pid}", json={"remark": "first save"}).raise_for_status()
    team_sync.on_after_close(pid)
    two = team_sync.on_before_launch(pid)
    assert two and two != one
    assert team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)["profile"]["remark"] == "first save"
    api.patch(f"/api/v1/profiles/{pid}", json={"remark": "at shutdown"}).raise_for_status()
    team_sync.on_after_close(pid)
    team_sync.release_all_my_locks()
    manifest = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    assert manifest["revision"] == 2 and manifest["profile"]["remark"] == "at shutdown"
    assert storage.get_bytes(team_sync._lock_key(pid)) is None


def test_failed_upload_keeps_previously_published_state_readable(shared_window, monkeypatch):
    pid, cfg, storage = shared_window
    team_sync.push_profile(pid)
    key = team_sync._manifest_key(pid)
    original = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    old_state = team_sync._read_state(storage, cfg, original)
    with db.session() as conn:
        root = Path(conn.execute("SELECT user_data_dir FROM profiles WHERE id=?", (pid,)).fetchone()[0])
    (root / "Default").mkdir(parents=True, exist_ok=True)
    (root / "Default/Preferences").write_text('{"second":true}')
    real_swap = sync_storage.LocalFolderStorage.compare_and_swap

    def disconnect(self, name, previous, data, **kwargs):
        if name == key:
            raise sync_storage.SyncStorageError("interrupted manifest update")
        return real_swap(self, name, previous, data, **kwargs)

    with monkeypatch.context() as failure:
        failure.setattr(sync_storage.LocalFolderStorage, "compare_and_swap", disconnect)
        with pytest.raises(team_sync.TeamSyncError, match="interrupted"):
            team_sync.push_profile(pid)
    current = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    assert current == original and team_sync._read_state(storage, cfg, current) == old_state
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync.push_profile(pid)["revision"] == 2
    new = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    assert new["state_sha256"] != original["state_sha256"]
    assert team_sync._read_state(storage, cfg, new) != old_state
    # A stale reader can fail cleanly, but must never restore the newer cookies under v1.
    with pytest.raises(team_sync.TeamSyncError) as stale:
        team_sync._read_state(storage, cfg, original)
    assert stale.value.code == "SYNC_STATE_CHANGED"


def test_launch_rejects_divergent_edits_and_bad_remote_state(shared_window, api):
    pid, cfg, storage = shared_window
    team_sync.push_profile(pid)
    key = team_sync._manifest_key(pid)
    manifest = team_sync._read_remote_manifest(storage, cfg["passphrase"], pid)
    manifest["revision"] += 1
    manifest["profile"]["remark"] = "new in cloud"
    storage.put_bytes(key, team_sync.encrypt_envelope(json.dumps(manifest).encode(), cfg["passphrase"]))
    patch_url = f"/api/v1/profiles/{pid}"
    api.patch(patch_url, json={"remark": "edited here too"}).raise_for_status()
    with pytest.raises(team_sync.TeamSyncError) as diverged:
        team_sync.on_before_launch(pid)
    assert diverged.value.code == "SYNC_CONFLICT"
    assert api.get(patch_url).json()["data"]["remark"] == "edited here too"
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    storage.put_bytes(team_sync._snapshot_key(pid, manifest["state_sha256"]), b"wrong state")
    with pytest.raises(team_sync.TeamSyncError) as broken:
        team_sync.pull_profile(pid)
    assert broken.value.code == "SYNC_STATE_CHANGED"
    assert api.get(patch_url).json()["data"]["remark"] == "edited here too"


def test_launch_fails_closed_on_remote_read_failure(shared_window, monkeypatch):
    pid, _, storage = shared_window
    original = sync_storage.LocalFolderStorage.get_bytes

    def offline(self, key):
        if key == team_sync._manifest_key(pid):
            raise sync_storage.SyncStorageError("temporary disconnect")
        return original(self, key)

    monkeypatch.setattr(sync_storage.LocalFolderStorage, "get_bytes", offline)
    with pytest.raises(team_sync.TeamSyncError, match="temporary disconnect"):
        team_sync.on_before_launch(pid)
    assert storage.get_bytes(team_sync._lock_key(pid)) is None
    assert team_sync._current_token(pid) is None
