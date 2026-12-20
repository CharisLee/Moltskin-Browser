"""Regression tests for P0/P1 security hardening (font traversal, backup secrets, updater fail-closed, kernel uninstall)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import backup, config, db, kernel_manager, main, secret_store, updater, vault


def test_fonts_route_blocks_traversal_and_windows_paths(data_dir):
    db.init_db()
    client = TestClient(main.app)

    for bad in (
        "../index.html",
        "..%2Findex.html",
        "..\\index.html",
        "..%5Cindex.html",
        "C:\\Windows\\win.ini",
        "C:%5CWindows%5Cwin.ini",
        "evil.txt",
        "sub/inter-400.woff2",
    ):
        resp = client.get(f"/fonts/{bad}")
        assert resp.status_code in (400, 404), f"Expected 400/404 for {bad!r}, got {resp.status_code}"

    ok = client.get("/fonts/inter-400.woff2")
    assert ok.status_code == 200


def test_backup_same_machine_os_key_backend_and_passphrase_cross_machine_all_secrets(data_dir, monkeypatch):
    db.init_db()
    key_a = Fernet.generate_key()
    key_b = Fernet.generate_key()
    active_key = {"k": key_a}

    # Simulate OS-backed Keychain/DPAPI (no plaintext proxy.key on disk!)
    monkeypatch.setattr(secret_store, "_master_key", lambda: active_key["k"])
    monkeypatch.setattr(backup, "_master_key", lambda: active_key["k"])
    assert not secret_store.key_path().exists()

    now = db.now()
    with db.session() as conn:
        vault._ensure_table(conn)
        conn.execute(
            "INSERT INTO proxies(id, name, protocol, host, port, username, password, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'ok', ?, ?)",
            ("px_1", "US Res", "socks5", "1.2.3.4", 10001, "u1", secret_store.encrypt("proxy_sec_1"), now, now),
        )
        conn.execute(
            "INSERT INTO profiles(id, name, engine, user_data_dir, account_password, totp_secret, created_at, updated_at) "
            "VALUES (?, ?, 'chromium', 'pf_1', ?, ?, ?, ?)",
            (
                "pf_1",
                "Win 1",
                secret_store.encrypt("acct_pw_1"),
                secret_store.encrypt("JBSWY3DPEHPK3PXP"),
                now,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO vault_items(id, title, platform, site_url, username, password_enc, totp_secret_enc, profile_id, notes, created_at, updated_at) "
            "VALUES (?, 'X Vault', 'x', 'https://x.com', '@u', ?, ?, 'pf_1', '', ?, ?)",
            ("v_1", secret_store.encrypt("vault_pw_1"), secret_store.encrypt("JBSWY3DPEHPK3PXQ"), now, now),
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
            ("sms_otp_gateway", json.dumps({"mode": "http_api", "api_token_enc": secret_store.encrypt("sms_tok_9")})),
        )
        conn.execute(
            "INSERT INTO trashed_profiles(id, name, engine, profile_json, sessions_json, extensions_json, trashed_at, purge_started) "
            "VALUES (?, 'Old Win', 'chromium', ?, '[]', '[]', ?, 0)",
            ("pf_old", json.dumps({"id": "pf_old", "name": "Old Win", "engine": "chromium", "account_password": secret_store.encrypt("trash_pw_1")}), now),
        )

    # 1. Same-machine backup WITHOUT proxy.key file on disk MUST restore cleanly under same OS key
    same_path = backup.create(include_profiles=False)
    same_bytes = same_path.read_bytes()
    res_same = backup.restore(same_bytes)
    assert res_same["manifest"]["app"] == "moltskin"

    # 2. Same-machine backup WITHOUT proxy.key MUST fail closed on a DIFFERENT machine key
    active_key["k"] = key_b
    with pytest.raises(ValueError, match="无法使用本机密钥解密"):
        backup.restore(same_bytes)

    # 3. Passphrase-protected portable backup MUST migrate ALL secret tables to key_b
    active_key["k"] = key_a
    port_path = backup.create(include_profiles=False, passphrase="StrongBackupPass!2026")
    port_bytes = port_path.read_bytes()

    active_key["k"] = key_b
    with pytest.raises(ValueError, match="备份口令"):
        backup.restore(port_bytes)
    with pytest.raises(ValueError, match="口令错误"):
        backup.restore(port_bytes, passphrase="wrong-password")

    backup.restore(port_bytes, passphrase="StrongBackupPass!2026")

    with closing(sqlite3.connect(config.DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        px_pw = conn.execute("SELECT password FROM proxies WHERE id='px_1'").fetchone()["password"]
        pf = conn.execute("SELECT account_password, totp_secret FROM profiles WHERE id='pf_1'").fetchone()
        vi = conn.execute("SELECT password_enc, totp_secret_enc FROM vault_items WHERE id='v_1'").fetchone()
        sms_cfg = json.loads(conn.execute("SELECT value FROM settings WHERE key='sms_otp_gateway'").fetchone()["value"])
        tr = json.loads(conn.execute("SELECT profile_json FROM trashed_profiles WHERE id='pf_old'").fetchone()["profile_json"])

    assert secret_store.decrypt(px_pw, key_b) == "proxy_sec_1"
    assert secret_store.decrypt(pf["account_password"], key_b) == "acct_pw_1"
    assert secret_store.decrypt(pf["totp_secret"], key_b) == "JBSWY3DPEHPK3PXP"
    assert secret_store.decrypt(vi["password_enc"], key_b) == "vault_pw_1"
    assert secret_store.decrypt(vi["totp_secret_enc"], key_b) == "JBSWY3DPEHPK3PXQ"
    assert secret_store.decrypt(sms_cfg["api_token_enc"], key_b) == "sms_tok_9"
    assert secret_store.decrypt(tr["account_password"], key_b) == "trash_pw_1"


def test_update_fails_closed_without_digest_and_parses_sha256sums(data_dir, monkeypatch):
    # 1. Multi-line SHA256SUMS.txt asset selection & exact filename digest matching
    assets = [
        {"name": "Moltskin-1.0.1-Setup-x64.exe", "browser_download_url": "https://ex/setup.exe", "size": 100},
        {"name": "Moltskin-1.0.1-Windows-x64.zip", "browser_download_url": "https://ex/win.zip", "size": 200},
        {"name": "SHA256SUMS.txt", "browser_download_url": "https://ex/SHA256SUMS.txt", "size": 194},
    ]
    chosen, sha_asset = updater._pick_platform_asset(assets, sys_platform="win32", machine="amd64")
    assert chosen is not None and chosen["name"] == "Moltskin-1.0.1-Setup-x64.exe"
    assert sha_asset is not None and sha_asset["name"] == "SHA256SUMS.txt"

    digest_exe = "a" * 64
    digest_zip = "b" * 64
    sums_text = f"{digest_exe}  Moltskin-1.0.1-Setup-x64.exe\n{digest_zip} *Moltskin-1.0.1-Windows-x64.zip\n"
    assert updater._parse_expected_sha256(sums_text, "Moltskin-1.0.1-Setup-x64.exe") == digest_exe
    assert updater._parse_expected_sha256(sums_text, "Moltskin-1.0.1-Windows-x64.zip") == digest_zip
    assert updater._parse_expected_sha256(sums_text, "Moltskin-1.0.1-other.exe") == ""

    # 2. Fail-closed when sha256_url is missing: must NEVER open installer
    opened: list[str] = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **kw: opened.append("popen"))
    mgr = updater.UpdateManager()
    mgr._run_download_and_apply(
        {
            "latest_version": "99.0.0",
            "asset_name": "Moltskin-99.0.0-Setup-x64.exe",
            "asset_size": 12,
            "download_url": "https://example.com/setup.exe",
            "sha256_url": "",
        }
    )
    assert mgr.current_info()["job"]["state"] == "error"
    assert "SHA-256" in mgr.current_info()["job"]["error"]
    assert opened == []


def test_kernel_uninstall_fails_closed_on_db_error(data_dir, monkeypatch):
    def boom():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(kernel_manager.db, "session", boom)
    monkeypatch.setattr(kernel_manager.chromium_native, "build_catalog", lambda: ([], "159.0.8154.59", None))
    with pytest.raises(kernel_manager.KernelError, match="无法确认内核占用状态"):
        kernel_manager.uninstall_kernel("158.0.8127.88")


def test_scoped_tokens_per_profile_acl_expiry_and_revocation(data_dir):
    from moltskin.services.core import security

    db.init_db()
    client = TestClient(main.app)
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}

    # Seed two profiles
    now = db.now()
    with db.session() as conn:
        for pid, name in (("pf_allowed", "Allowed Win"), ("pf_other", "Restricted Win")):
            conn.execute(
                "INSERT INTO profiles(id, name, engine, user_data_dir, created_at, updated_at) "
                "VALUES (?, ?, 'chromium', ?, ?, ?)",
                (pid, name, pid, now, now),
            )

    # 1. Mint a read-only token via admin endpoint
    r = client.post(
        "/api/v1/auth/tokens",
        headers=master_headers,
        json={"name": "ro-agent", "scopes": ["read-only"]},
    )
    assert r.status_code == 201
    ro_data = r.json()["data"]
    ro_tok = ro_data["token"]
    assert ro_tok.startswith("msk_")
    ro_headers = {"Authorization": f"Bearer {ro_tok}"}

    # List tokens must NOT expose raw token
    r_list = client.get("/api/v1/auth/tokens", headers=master_headers)
    assert r_list.status_code == 200
    assert all("token" not in t for t in r_list.json()["data"]["tokens"])

    # Read-only token can read profiles, cannot mutate, cannot read vault/cookies, cannot manage tokens
    assert client.get("/api/v1/profiles", headers=ro_headers).status_code == 200
    assert client.post("/api/v1/profiles", headers=ro_headers, json={"name": "x"}).status_code == 403
    assert client.get("/api/v1/vault/items", headers=ro_headers).status_code == 403
    assert client.get("/api/v1/profiles/pf_allowed/cookies", headers=ro_headers).status_code == 403
    assert client.get("/api/v1/auth/tokens", headers=ro_headers).status_code == 403

    # 2. Mint a browser-control token scoped to pf_allowed only (Per-Profile ACL)
    r2 = client.post(
        "/api/v1/auth/tokens",
        headers=master_headers,
        json={"name": "pf1-agent", "scopes": ["browser-control"], "profile_ids": ["pf_allowed"]},
    )
    assert r2.status_code == 201
    acl_tok = r2.json()["data"]["token"]
    acl_headers = {"Authorization": f"Bearer {acl_tok}"}

    # Listing profiles only returns pf_allowed
    listed = client.get("/api/v1/profiles", headers=acl_headers)
    assert listed.status_code == 200
    listed_ids = [p["id"] for p in listed.json()["data"]["items"]]
    assert listed_ids == ["pf_allowed"]
    compact = client.get("/api/v1/profiles", headers=acl_headers, params={"identity_only": True})
    identities = compact.raise_for_status().json()["data"]
    assert identities["total"] == 1
    assert identities["items"] == [{"id": "pf_allowed", "name": listed.json()["data"]["items"][0]["name"]}]

    # Direct access: allowed profile passes, other profile blocked with PROFILE_ACL_DENIED
    assert client.get("/api/v1/profiles/pf_allowed", headers=acl_headers).status_code == 200
    deny_other = client.get("/api/v1/profiles/pf_other", headers=acl_headers)
    assert deny_other.status_code == 403
    assert deny_other.json()["error"]["code"] == "PROFILE_ACL_DENIED"

    # High-privilege capabilities remain blocked without explicit scopes (using REAL registered routes)
    deny_eval = client.post("/api/v1/profiles/pf_allowed/pages/evaluate", headers=acl_headers, json={"expression": "1"})
    assert deny_eval.status_code == 403
    assert deny_eval.json()["error"]["required_scope"] == "evaluate"

    deny_cdp_ro = client.get("/api/v1/profiles/pf_allowed/cdp", headers=ro_headers)
    assert deny_cdp_ro.status_code == 403
    assert deny_cdp_ro.json()["error"]["required_scope"] == "evaluate"

    deny_cdp_bc = client.get("/api/v1/profiles/pf_allowed/cdp", headers=acl_headers)
    assert deny_cdp_bc.status_code == 403
    assert deny_cdp_bc.json()["error"]["required_scope"] == "evaluate"

    deny_bb_open = client.post("/api/v1/compat/bitbrowser/browser/open", headers=acl_headers, json={"id": "pf_allowed"})
    assert deny_bb_open.status_code == 403
    assert deny_bb_open.json()["error"]["required_scope"] == "evaluate"

    deny_cookie = client.get("/api/v1/profiles/pf_allowed/cookies", headers=acl_headers)
    assert deny_cookie.status_code == 403
    assert deny_cookie.json()["error"]["required_scope"] == "cookies"

    deny_sync = client.post("/api/v1/profiles/pf_allowed/sync-from/pf_allowed", headers=acl_headers)
    assert deny_sync.status_code == 403
    assert deny_sync.json()["error"]["required_scope"] == "cookies"

    deny_upd = client.post("/api/v1/system/update/install", headers=acl_headers)
    assert deny_upd.status_code == 403
    assert deny_upd.json()["error"]["required_scope"] == "update"

    # 3. Revocation immediately blocks the token with 401 TOKEN_REVOKED
    rev = client.delete(f"/api/v1/auth/tokens/{ro_data['id']}", headers=master_headers)
    assert rev.status_code == 200
    after_rev = client.get("/api/v1/profiles", headers=ro_headers)
    assert after_rev.status_code == 401
    assert after_rev.json()["error"]["code"] == "TOKEN_REVOKED"

    # 4. Expired token returns 401 TOKEN_EXPIRED
    exp_item = security.create_scoped_token("expired-agent", ["read-only"], expires_in_seconds=60)
    with db.session() as conn:
        conn.execute("UPDATE api_tokens SET expires_at = '2020-01-01T00:00:00Z' WHERE id = ?", (exp_item["id"],))
    after_exp = client.get("/api/v1/profiles", headers={"Authorization": f"Bearer {exp_item['token']}"})
    assert after_exp.status_code == 401
    assert after_exp.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_every_api_route_has_valid_explicit_scope():
    from moltskin.services.core import security

    schema = main.app.openapi()
    checked = 0
    vault_hits = 0
    cookies_hits = 0
    evaluate_hits: set[tuple[str, str]] = set()
    admin_hits = 0
    for path, methods in schema.get("paths", {}).items():
        if not path.startswith("/api/v1/") or path == "/api/v1/health":
            continue
        sample_path = (
            path.replace("{profile_id}", "pf_test123")
            .replace("{source_id}", "pf_src456")
            .replace("{id}", "pf_test123")
        )
        for method in sorted(methods.keys()):
            m_upper = method.upper()
            if m_upper not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                continue
            scope = security.required_scope_for_request(m_upper, sample_path)
            assert scope in security.VALID_SCOPES, f"Invalid scope {scope!r} for {m_upper} {path}"
            if "/vault" in sample_path or "/totp" in sample_path or "/credentials" in sample_path:
                assert scope == "vault", f"Expected vault scope for {m_upper} {path}, got {scope}"
                vault_hits += 1
            if "/cookies" in sample_path or "/sync-from/" in sample_path:
                assert scope == "cookies", f"Expected cookies scope for {m_upper} {path}, got {scope}"
                cookies_hits += 1
            if (
                "/pages/evaluate" in sample_path
                or sample_path.endswith("/cdp")
                or sample_path == "/api/v1/compat/bitbrowser/browser/open"
            ):
                assert scope == "evaluate", f"Expected evaluate scope for {m_upper} {path}, got {scope}"
                evaluate_hits.add((m_upper, path))
            if sample_path.startswith("/api/v1/auth/tokens") or sample_path.startswith("/api/v1/security/"):
                assert scope == "admin", f"Expected admin scope for {m_upper} {path}, got {scope}"
                admin_hits += 1
            checked += 1

    # Non-zero route-count assertions prevent silent typo regressions where a branch matches 0 OpenAPI paths
    assert checked >= 100
    assert vault_hits >= 5
    assert cookies_hits >= 6
    assert admin_hits >= 4
    assert ("POST", "/api/v1/profiles/{profile_id}/pages/evaluate") in evaluate_hits
    assert ("POST", "/api/v1/profiles/{profile_id}/pages/cdp") in evaluate_hits
    assert ("GET", "/api/v1/profiles/{profile_id}/cdp") in evaluate_hits
    assert ("POST", "/api/v1/compat/bitbrowser/browser/open") in evaluate_hits


def test_docker_default_host_and_non_loopback_token_guard():
    dockerfile = (config.ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "MOLTSKIN_HOST=127.0.0.1" in dockerfile
    assert "MOLTSKIN_HOST=0.0.0.0" not in dockerfile

    class _FakeClient:
        def __init__(self, host: str):
            self.host = host

    class _FakeReq:
        def __init__(self, host: str):
            self.client = _FakeClient(host)

    assert main._is_loopback_client(_FakeReq("127.0.0.1")) is True
    assert main._is_loopback_client(_FakeReq("::1")) is True
    assert main._is_loopback_client(_FakeReq("192.168.1.50")) is False
    assert main._is_loopback_client(_FakeReq("203.0.113.10")) is False


def test_master_key_rotation_and_pre_migrate_backup(data_dir, monkeypatch):
    from moltskin.services.core import security

    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    # Second init_db on existing DB must create pre-migrate backup
    db.init_db()
    assert config.DB_PATH.with_name(config.DB_PATH.name + ".pre-migrate.bak").is_file()

    old_key = secret_store._master_key()
    now = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxies(id, name, protocol, host, port, username, password, status, created_at, updated_at) "
            "VALUES ('px_rot', 'Rot', 'http', '1.2.3.4', 8080, 'u', ?, 'ok', ?, ?)",
            (secret_store.encrypt("rot_secret_1"), now, now),
        )

    client = TestClient(main.app)
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}
    resp = client.post("/api/v1/security/rotate-key", headers=master_headers)
    assert resp.status_code == 200
    assert resp.json()["data"]["rotated"] is True

    new_key = secret_store._master_key()
    assert new_key != old_key
    with db.session() as conn:
        enc_pw = conn.execute("SELECT password FROM proxies WHERE id='px_rot'").fetchone()["password"]
    assert secret_store.decrypt(enc_pw, new_key) == "rot_secret_1"
    with pytest.raises(ValueError):
        secret_store.decrypt(enc_pw, old_key)


def test_cloud_llm_pii_redaction_and_local_only_helper():
    from moltskin.services.core import agent_tools

    assert agent_tools.is_local_llm_url("http://127.0.0.1:11434/v1") is True
    assert agent_tools.is_local_llm_url("http://localhost:1234/v1") is True
    assert agent_tools.is_local_llm_url("https://api.deepseek.com") is False

    sample = {
        "url": "https://shop.example.com/order",
        "text": "Contact alice@example.com or +1 415-555-0199, card 4111-1111-1111-1111, key sk-abcdef1234567890",
        "elements": [{"ref": "@1", "text": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"}],
    }
    redacted = agent_tools.redact_pii_for_cloud_llm(sample)
    assert redacted["url"] == "https://shop.example.com/order"
    assert "alice@example.com" not in redacted["text"]
    assert "415-555-0199" not in redacted["text"]
    assert "4111-1111-1111-1111" not in redacted["text"]
    assert "sk-abcdef1234567890" not in redacted["text"]
    assert "[REDACTED_EMAIL]" in redacted["text"]
    assert "[REDACTED_SECRET]" in redacted["elements"][0]["text"]


def test_macos_keychain_write_passes_secret_via_stdin_not_argv(monkeypatch):
    import sys

    captured: dict = {}

    class _Done:
        returncode = 0

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["input"] = kwargs.get("input", "")
        return _Done()

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(secret_store.subprocess, "run", fake_run)
    ok = secret_store._macos_keychain_write("moltskin-test", b"SUPER_SECRET_KEY_123")
    assert ok is True
    assert captured["cmd"] == ["security", "-i"]
    assert all("SUPER_SECRET_KEY_123" not in arg for arg in captured["cmd"])
    assert "SUPER_SECRET_KEY_123" in captured["input"]


def test_browser_control_scope_cannot_ingest_arbitrary_local_media_path(builtin_plugins, tmp_path):
    from moltskin.services.core import security

    client = TestClient(main.app)
    img = tmp_path / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    bc = security.create_scoped_token("bc-agent", ["browser-control"])
    bc_headers = {"Authorization": f"Bearer {bc['token']}"}

    r_media = client.post("/api/v1/social-ops/media", headers=bc_headers, json={"file_path": str(img)})
    assert r_media.status_code == 403
    assert r_media.json()["error"]["code"] == "SCOPE_DENIED"

    r_cal = client.post(
        "/api/v1/social-ops/calendar",
        headers=bc_headers,
        json={"title": "test", "platform": "x", "media_paths": [str(img)]},
    )
    assert r_cal.status_code == 403
    assert r_cal.json()["error"]["code"] == "SCOPE_DENIED"

    # Master / admin token can still ingest local media paths normally
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}
    r_ok = client.post("/api/v1/social-ops/media", headers=master_headers, json={"file_path": str(img)})
    assert r_ok.status_code == 201


def test_workbench_and_runtime_pages_use_csp_nonce_without_unsafe_inline(data_dir):
    from moltskin.services.core import security

    db.init_db()
    now = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO profiles(id, name, engine, user_data_dir, status, last_session_id, created_at, updated_at) "
            "VALUES ('pf_wb', 'WB', 'chromium', ?, 'running', 'ss_112233445566', ?, ?)",
            (str(data_dir / "profiles" / "pf_wb"), now, now),
        )
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES ('ss_112233445566', 'pf_wb', 1, 'running', ?)",
            (now,),
        )

    client = TestClient(main.app)
    for url in ("/runtime.html", f"/workbench/ss_112233445566/{security.workbench_signature('ss_112233445566')}"):
        resp = client.get(url)
        assert resp.status_code == 200
        csp = resp.headers.get("content-security-policy", "")
        assert "script-src 'nonce-" in csp
        assert "script-src 'unsafe-inline'" not in csp
        assert "__CSP_NONCE__" not in resp.text
        assert 'nonce="' in resp.text


def test_per_profile_acl_enforced_on_body_query_compat_and_secondary_path_routes(data_dir, monkeypatch):
    """Per-profile ACL allowlists cannot be bypassed via JSON body, query params, name/seq refs, or secondary path IDs."""
    from moltskin.services.core import bitbrowser_compat, launcher, security

    db.init_db()
    now = db.now()
    with db.session() as conn:
        for pid, name, sort_ord in (("pf_allowed", "AllowedWin", 1), ("pf_other", "OtherWin", 2)):
            udir = data_dir / "profiles" / pid
            udir.mkdir(parents=True, exist_ok=True)
            conn.execute(
                "INSERT INTO profiles(id, name, engine, user_data_dir, status, sort_order, created_at, updated_at) "
                "VALUES (?, ?, 'chromium', ?, 'ready', ?, ?, ?)",
                (pid, name, str(udir), sort_ord, now, now),
            )
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES ('ss_allowed0001', 'pf_allowed', 1111, 'running', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES ('ss_other000002', 'pf_other', 2222, 'running', ?)",
            (now,),
        )

    launched: list[str] = []
    monkeypatch.setattr(launcher, "launch", lambda pid, **kw: launched.append(pid) or {"state": "running"})

    client = TestClient(main.app)
    tok = security.create_scoped_token(
        "single-profile-agent",
        ["browser-control", "evaluate", "cookies"],
        profile_ids=["pf_allowed"],
    )
    hdr = {"Authorization": f"Bearer {tok['token']}"}

    # 1. BitBrowser compat list/pids MUST filter strictly to pf_allowed
    bb_list = client.post("/api/v1/compat/bitbrowser/browser/list", headers=hdr, json={})
    assert bb_list.status_code == 200
    assert [row["id"] for row in bb_list.json()["data"]["list"]] == ["pf_allowed"]

    bb_pids = client.post("/api/v1/compat/bitbrowser/browser/pids", headers=hdr, json={})
    assert bb_pids.status_code == 200
    assert list(bb_pids.json()["data"].keys()) == ["pf_allowed"]

    # 2. BitBrowser compat detail/open/delete/update/pids by ID, NAME, or SEQ for pf_other -> 403 PROFILE_ACL_DENIED
    for path, body in (
        ("/api/v1/compat/bitbrowser/browser/detail", {"id": "pf_other"}),
        ("/api/v1/compat/bitbrowser/browser/detail", {"name": "OtherWin"}),
        ("/api/v1/compat/bitbrowser/browser/detail", {"seq": 2}),
        ("/api/v1/compat/bitbrowser/browser/open", {"id": "pf_other"}),
        ("/api/v1/compat/bitbrowser/browser/open", {"name": "OtherWin"}),
        ("/api/v1/compat/bitbrowser/browser/open", {"seq": 2}),
        ("/api/v1/compat/bitbrowser/browser/delete", {"id": "pf_other"}),
        ("/api/v1/compat/bitbrowser/browser/delete", {"ids": ["pf_allowed", "pf_other"]}),
        ("/api/v1/compat/bitbrowser/browser/update", {"id": "pf_other", "remark": "pwn"}),
        ("/api/v1/compat/bitbrowser/browser/update", {"name": "BrandNewOutsideACL"}),
        ("/api/v1/compat/bitbrowser/browser/update/partial", {"ids": ["pf_allowed", "pf_other"], "remark": "pwn"}),
        ("/api/v1/compat/bitbrowser/browser/pids", {"ids": ["pf_other"]}),
        ("/api/v1/compat/bitbrowser/windowbounds", {"seqlist": [2]}),
    ):
        resp = client.post(path, headers=hdr, json=body)
        assert resp.status_code == 403, f"Expected 403 on {path} {body}, got {resp.status_code}: {resp.text}"
        assert resp.json()["error"]["code"] == "PROFILE_ACL_DENIED"
    assert launched == []

    # Verify pf_allowed survived the blocked mixed delete ["pf_allowed", "pf_other"]
    assert client.post("/api/v1/compat/bitbrowser/browser/detail", headers=hdr, json={"name": "AllowedWin"}).status_code == 200

    # 3. BitBrowser update payload cannot smuggle vault secrets without vault scope
    deny_vault = client.post(
        "/api/v1/compat/bitbrowser/browser/update",
        headers=hdr,
        json={"id": "pf_allowed", "password": "secret"},
    )
    assert deny_vault.status_code == 403
    assert deny_vault.json()["error"]["required_scope"] == "vault"

    # 4. Profiles batch / batch-async / reorder / clear-cache enforce profile_ids
    for path, body in (
        ("/api/v1/profiles/batch", {"action": "delete", "ids": ["pf_other"]}),
        ("/api/v1/profiles/batch", {"action": "stop", "ids": ["pf_allowed", "pf_other"]}),
        ("/api/v1/profiles/batch-async", {"action": "stop", "ids": ["pf_other"]}),
        ("/api/v1/profiles/reorder", {"ids": ["pf_other", "pf_allowed"]}),
        ("/api/v1/profiles/clear-cache", {"profile_ids": ["pf_other"]}),
    ):
        resp = client.post(path, headers=hdr, json=body)
        assert resp.status_code == 403, f"Expected 403 on {path} {body}, got {resp.status_code}"
        assert resp.json()["error"]["code"] == "PROFILE_ACL_DENIED"

    # 5. Secondary path IDs & non-/profiles/{id} routes enforce profile_ids
    for method, url in (
        ("POST", "/api/v1/profiles/pf_allowed/cookies/copy-from/pf_other"),
        ("POST", "/api/v1/profiles/pf_allowed/sync-from/pf_other"),
        ("GET", "/api/v1/agent/memories/pf_other"),
        ("GET", "/api/v1/sessions?profile_id=pf_other"),
        ("GET", "/api/v1/sessions/ss_other000002"),
        ("POST", "/api/v1/agent/chat"),
    ):
        resp = client.request(method, url, headers=hdr, json={})
        assert resp.status_code == 403, f"Expected 403 on {method} {url}, got {resp.status_code}"
        assert resp.json()["error"]["code"] == "PROFILE_ACL_DENIED"
    # Stopping another profile's session is also denied (admin scope / ACL fail-closed)
    assert client.post("/api/v1/sessions/ss_other000002/stop", headers=hdr).status_code == 403

    # 6. Sessions listing filters strictly to pf_allowed
    sess_list = client.get("/api/v1/sessions", headers=hdr)
    assert sess_list.status_code == 200
    assert [s["profile_id"] for s in sess_list.json()["data"]] == ["pf_allowed"]

    # 7. Allowed profile still succeeds on evaluate/cdp auth (reaches handler -> 409 NOT_RUNNING, NOT 403)
    eval_allowed = client.post("/api/v1/profiles/pf_allowed/pages/evaluate", headers=hdr, json={"expression": "1"})
    assert eval_allowed.status_code != 403
    cdp_allowed = client.get("/api/v1/profiles/pf_allowed/cdp", headers=hdr)
    assert cdp_allowed.status_code != 403
    assert bitbrowser_compat.op_browser_list(allowed_profile_ids=frozenset({"pf_allowed"}))["data"]["totalNum"] == 1


def test_rotate_master_key_is_two_phase_crash_safe(data_dir, monkeypatch):
    """Master key rotation never overwrites the active key before SQLite commits, and self-heals post-commit crashes."""
    from moltskin.services.core import backup

    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    now = db.now()
    enc_secret = secret_store.encrypt("top-secret-proxy-pw")
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxies(id, name, protocol, host, port, username, password, created_at, updated_at) "
            "VALUES ('px_rot', 'RotPx', 'http', '127.0.0.1', 8080, 'u', ?, ?, ?)",
            (enc_secret, now, now),
        )
    old_key = secret_store.key_path().read_bytes().strip()

    # Scenario A: Crash mid-SQLite migration (Phase 2) -> active key MUST remain untouched on disk!
    persist_calls: list[bytes] = []
    real_persist = secret_store._persist_master_key

    def _spy_persist(key: bytes, *, prefer_existing_backend: bool = False) -> str:
        persist_calls.append(key)
        return real_persist(key, prefer_existing_backend=prefer_existing_backend)

    with monkeypatch.context() as mp:
        mp.setattr(secret_store, "_persist_master_key", _spy_persist)
        mp.setattr(backup, "_migrate_all_secrets", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom-mid-sql")))
        with pytest.raises(RuntimeError, match="boom-mid-sql"):
            secret_store.rotate_master_key()

    assert persist_calls == [], "Active master key must NEVER be overwritten before SQLite migration commits"
    assert secret_store.key_path().read_bytes().strip() == old_key
    assert not secret_store.pending_key_path().exists()
    with db.session() as conn:
        row_pw = conn.execute("SELECT password FROM proxies WHERE id='px_rot'").fetchone()["password"]
    assert secret_store.decrypt(row_pw) == "top-secret-proxy-pw"

    # Scenario B: Simulated SIGKILL right AFTER SQLite commit (Phase 2) and BEFORE active key write (Phase 3)
    def _crash_on_promote(key: bytes, *, prefer_existing_backend: bool = False) -> str:
        raise BaseException("simulated-sigkill-before-phase3")

    with monkeypatch.context() as mp:
        mp.setattr(secret_store, "_persist_master_key", _crash_on_promote)
        with pytest.raises(BaseException, match="simulated-sigkill-before-phase3"):
            secret_store.rotate_master_key()

    # Active file STILL has old_key, pending file holds new_key, DB already committed new_key ciphertexts
    assert secret_store.key_path().read_bytes().strip() == old_key
    assert secret_store.pending_key_path().is_file()
    pending_key = secret_store.pending_key_path().read_bytes().strip()
    assert pending_key != old_key
    assert config.DB_PATH.with_name(config.DB_PATH.name + ".pre-rotate.bak").is_file()

    # Next process boot: decrypt() automatically self-heals & promotes pending_key!
    with db.session() as conn:
        migrated_pw = conn.execute("SELECT password FROM proxies WHERE id='px_rot'").fetchone()["password"]
    assert secret_store.decrypt(migrated_pw) == "top-secret-proxy-pw"
    assert secret_store.key_path().read_bytes().strip() == pending_key
    assert not secret_store.pending_key_path().exists()
