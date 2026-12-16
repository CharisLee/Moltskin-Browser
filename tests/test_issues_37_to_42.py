"""Regression tests for Issues #37, #38, #39, #40, #41, and #42."""

from __future__ import annotations

import json
import sqlite3

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import (
    cdp,
    config,
    cookies as cookie_store,
    db,
    extensions,
    launcher,
    main,
    secret_store,
    social_accounts,
    table_import,
    vault,
)
from moltskin.services.core.security import get_token
from moltskin.services.routers import extensions as ext_router


@pytest.fixture
def api(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    secret_store._cached_key = None if hasattr(secret_store, "_cached_key") else None
    db.init_db()
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        yield client


# ---------------------------------------------------------------------------
# Issue #39: Extension deletion path traversal
# ---------------------------------------------------------------------------


def test_issue39_extension_path_traversal_and_symlink_blocked(api, tmp_path):
    victim_dir = tmp_path.parent / f"victim_{tmp_path.name}"
    victim_dir.mkdir(exist_ok=True)
    victim_file = victim_dir / "keep.txt"
    victim_file.write_text("safe", encoding="utf-8")

    # Sentinel inside DATA_DIR (parent of extensions/) that ".." would wipe
    sentinel = config.DATA_DIR / "sentinel.txt"
    sentinel.write_text("do-not-delete", encoding="utf-8")

    store = extensions.store_dir()
    sym = store / "ext_symlink_escape"
    sym.symlink_to(victim_dir)

    try:
        for bad in ("", ".", "..", "../outside", "a/b", "a\\b", "ext..bad", ".hidden", "ext\x00x", "ext_symlink_escape"):
            with pytest.raises(ValueError):
                extensions.addon_dir(bad)
            with pytest.raises(ValueError):
                extensions.remove(bad)

        # Direct router call with ".." must reject without touching DATA_DIR
        with pytest.raises(HTTPException) as exc_info:
            ext_router.delete_extension("..")
        assert exc_info.value.status_code == 422

        # HTTP requests with traversal / symlink IDs must be rejected
        for bad_url in ("ext..bad", "ext_symlink_escape", "%2e%2e", "."):
            resp = api.delete(f"/api/v1/extensions/{bad_url}")
            assert resp.status_code in (400, 404, 405, 422), f"{bad_url} -> {resp.status_code}"

        assert sentinel.is_file()
        assert victim_file.is_file()
        assert config.DB_PATH.is_file()

        # paths_for skips invalid/symlinked IDs instead of crashing launch
        assert extensions.paths_for(["ext..bad", "ext_symlink_escape", ".."]) == []

        # Legitimate extension directory still removes cleanly
        legit = store / "ext_legit123"
        legit.mkdir()
        (legit / "manifest.json").write_text('{"name":"ok","version":"1.0"}', encoding="utf-8")
        r = api.delete("/api/v1/extensions/ext_legit123")
        assert r.status_code == 200
        assert not legit.exists()
    finally:
        if sym.is_symlink():
            sym.unlink()
        if victim_file.exists():
            victim_file.unlink()
        if victim_dir.exists():
            victim_dir.rmdir()


# ---------------------------------------------------------------------------
# Issue #40: 0-byte DB silent reset to empty DB
# ---------------------------------------------------------------------------


def test_issue40_zero_byte_db_fresh_vs_prior_data(data_dir):
    # 1. Truly fresh 0-byte file (no backups, no profiles/) initializes cleanly
    config.DB_PATH.write_bytes(b"")
    db.init_db()
    assert config.DB_PATH.stat().st_size > 0

    # Create a real healthy backup and a 0-byte corrupt backup
    healthy_bak = config.DB_PATH.with_name(f"{config.DB_PATH.name}.pre-migrate.20261216-010000-000001.bak")
    src = sqlite3.connect(str(config.DB_PATH))
    dst = sqlite3.connect(str(healthy_bak))
    src.backup(dst)
    dst.close()
    src.close()

    empty_bak = config.DB_PATH.with_name(f"{config.DB_PATH.name}.pre-migrate.20261216-020000-000002.bak")
    empty_bak.write_bytes(b"")

    baks = db.list_pre_migrate_backups(config.DB_PATH, verify=True)
    by_name = {b["name"]: b for b in baks}
    assert by_name[healthy_bak.name]["healthy"] is True
    assert by_name[empty_bak.name]["healthy"] is False

    # 2. Truncated 0-byte live DB WITH backup raises DatabaseCorruptionError and recommends healthy backup
    config.DB_PATH.write_bytes(b"")
    for suffix in ("-wal", "-shm"):
        config.DB_PATH.with_name(config.DB_PATH.name + suffix).unlink(missing_ok=True)
    with pytest.raises(db.DatabaseCorruptionError) as exc_info:
        db.init_db()
    assert str(healthy_bak) in exc_info.value.healthy_backups
    assert str(empty_bak) not in exc_info.value.healthy_backups
    status = db.db_health_status(config.DB_PATH)
    assert status["ok"] is False
    assert status["recommended_backup"] == str(healthy_bak)

    # 3. Truncated 0-byte live DB WITH NO backups but existing profiles/ subdir also fails closed
    healthy_bak.unlink()
    empty_bak.unlink()
    (config.PROFILES_DIR / "pf_existing01").mkdir(parents=True, exist_ok=True)
    with pytest.raises(db.DatabaseCorruptionError):
        db.init_db()


# ---------------------------------------------------------------------------
# Issue #37: Permanent invalid pending cookie warning, quarantine, retry & delete
# ---------------------------------------------------------------------------


def test_issue37_pending_cookie_inspect_delete_quarantine_and_retry(api, monkeypatch):
    prof = api.post("/api/v1/profiles", json={"name": "CookieTest"}).raise_for_status().json()["data"]
    pid = prof["id"]
    pdir = config.stored_profile_directory(pid, prof["user_data_dir"])
    pdir.mkdir(parents=True, exist_ok=True)

    c_bad = {"name": "bad_ck", "value": "SECRET_BAD_VALUE_123", "domain": ".bad.example", "path": "/", "secure": False, "sameSite": "no_restriction"}
    c_good = {"name": "good_ck", "value": "SECRET_GOOD_VALUE_456", "domain": ".good.example", "path": "/", "secure": True, "sameSite": "lax"}
    c_third = {"name": "third_ck", "value": "SECRET_THIRD_VALUE_789", "domain": ".third.example", "path": "/", "secure": True, "sameSite": "lax"}
    cookie_store.save_pending_session_cookies(pdir, [c_bad, c_good, c_third])
    cookie_store.record_pending_cookie_errors(
        pdir,
        [{"cookie": c_bad, "reason": "SameSite=None requires Secure"}],
    )

    # Error metadata file on disk must NEVER contain secret cookie values
    err_text = (pdir / cookie_store.PENDING_ERRORS_FILENAME).read_text(encoding="utf-8")
    assert "SECRET_BAD_VALUE_123" not in err_text
    assert "SameSite=None" in err_text

    # List cookies exposes snapshot_blocked & pending_count
    summary = api.get(f"/api/v1/profiles/{pid}/cookies").raise_for_status().json()["data"]
    assert summary["snapshot_blocked"] is True
    assert summary["pending_count"] == 3

    # Pending listing exposes reason but never cookie value
    pend = api.get(f"/api/v1/profiles/{pid}/cookies/pending").raise_for_status().json()["data"]
    assert pend["count"] == 3
    assert pend["snapshot_blocked"] is True
    assert "SECRET_" not in json.dumps(pend)
    by_name = {it["name"]: it for it in pend["items"]}
    assert by_name["bad_ck"]["reason"] == "SameSite=None requires Secure"
    assert by_name["bad_ck"]["attempts"] == 1

    # Delete a single permanently invalid cookie
    del_res = api.delete(
        f"/api/v1/profiles/{pid}/cookies/pending",
        params={"domain": ".bad.example", "path": "/", "name": "bad_ck"},
    ).raise_for_status().json()["data"]
    assert del_res == {"removed": 1, "remaining": 2, "snapshot_blocked": True}

    # Retry while stopped returns 409
    assert api.post(f"/api/v1/profiles/{pid}/cookies/pending/retry").status_code == 409

    # Retry while running (partial failure: good succeeds, third stays)
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    monkeypatch.setattr(
        cdp,
        "apply_session_cookies_and_open",
        lambda *a, **kw: {"applied": 1, "failed": [{"cookie": c_third, "reason": "rejected"}]},
    )
    retry_res = api.post(f"/api/v1/profiles/{pid}/cookies/pending/retry").raise_for_status().json()["data"]
    assert retry_res["applied"] == 1
    assert retry_res["failed"] == 1
    assert retry_res["remaining"] == 1
    assert retry_res["snapshot_blocked"] is True

    # Quarantine remaining failing cookie -> snapshot saving is unblocked
    assert launcher._save_portable_snapshot(pdir, retry=False) is False
    q_res = api.post(f"/api/v1/profiles/{pid}/cookies/pending/quarantine").raise_for_status().json()["data"]
    assert q_res == {"quarantined": 1, "remaining": 0, "quarantined_total": 1, "snapshot_blocked": False}
    assert cookie_store.has_pending_session_cookies(pdir) is False
    monkeypatch.setattr(cdp, "export_live_cookies", lambda *a, **kw: [{**c_good, "expires": 2000000000}])
    assert launcher._save_portable_snapshot(pdir, retry=False) is True

    # Clear quarantine
    cq = api.delete(f"/api/v1/profiles/{pid}/cookies/quarantined").raise_for_status().json()["data"]
    assert cq["removed"] == 1

    # Corrupt unreadable pending file can still be cleared to unblock snapshots
    (pdir / cookie_store.PENDING_SESSION_FILENAME).write_text("not-fernet", encoding="utf-8")
    assert cookie_store.has_pending_session_cookies(pdir) is True
    clr = api.delete(f"/api/v1/profiles/{pid}/cookies/pending").raise_for_status().json()["data"]
    assert clr["snapshot_blocked"] is False
    assert cookie_store.has_pending_session_cookies(pdir) is False


# ---------------------------------------------------------------------------
# Issue #38: Table import cookie write failure retryable / backfillable
# ---------------------------------------------------------------------------


def test_issue38_table_import_cookie_failure_auto_backfills_on_reimport(api, monkeypatch):
    ck_a = json.dumps([{"name": "sid", "value": "aaa", "domain": ".a.example", "path": "/"}])
    ck_b = json.dumps([{"name": "sid", "value": "bbb", "domain": ".b.example", "path": "/"}])
    csv_text = (
        "external_id,name,cookie\n"
        f'ext_a,WinA,"{ck_a.replace(chr(34), chr(34)*2)}"\n'
        f'ext_b,WinB,"{ck_b.replace(chr(34), chr(34)*2)}"\n'
    )

    real_write = cookie_store.write_cookies
    fail_first = {"active": True}

    def flaky_write(udd, items, mode="replace", engine="chromium"):
        if fail_first["active"] and any(c.get("domain") == ".a.example" for c in items):
            raise OSError("simulated disk full")
        return real_write(udd, items, mode=mode, engine=engine)

    monkeypatch.setattr(cookie_store, "write_cookies", flaky_write)

    r1 = table_import.commit_table(filename="ads.csv", pasted_text=csv_text, randomize_fingerprint=False)
    assert r1["created"] == 2
    assert r1["cookies_imported"] == 1
    assert r1["cookie_failed_count"] == 1
    assert r1["cookie_failed_rows"][0]["external_id"] == "ext_a"
    assert r1["cookie_failed_rows"][0]["profile_id"].startswith("pf_")
    pid_a = r1["cookie_failed_rows"][0]["profile_id"]

    # Re-import once disk recovers (default backfill_missing_cookies=False still retries failed row!)
    fail_first["active"] = False
    r2 = table_import.commit_table(filename="ads.csv", pasted_text=csv_text, randomize_fingerprint=False)
    assert r2["created"] == 0
    assert r2["cookies_backfilled"] == 1
    assert r2["cookie_failed_count"] == 0
    assert r2["skipped_duplicates"] == 1
    assert r2["skipped_duplicate_rows"][0]["external_id"] == "ext_b"
    assert cookie_store.has_stored_cookies(config.PROFILES_DIR / pid_a) is True

    # Third import is completely idempotent
    r3 = table_import.commit_table(filename="ads.csv", pasted_text=csv_text, randomize_fingerprint=False)
    assert r3["created"] == 0
    assert r3["cookies_backfilled"] == 0
    assert r3["skipped_duplicates"] == 2


# ---------------------------------------------------------------------------
# Issue #41: Batch operation > 500 profiles & SQL IN chunking
# ---------------------------------------------------------------------------


def test_issue41_batch_tag_accepts_over_500_and_launch_caps_at_500(api):
    ids = [f"pf_bulk_{i:04d}" for i in range(567)]
    res = api.post("/api/v1/profiles/batch", json={"action": "tag", "ids": ids, "tags": ["vip"]})
    assert res.status_code == 200
    body = res.json()["data"]
    assert body["failed"] == 567  # nonexistent IDs reported cleanly, NOT 422 BATCH_TOO_LARGE

    # Launch still enforces sync 500 cap
    res_launch = api.post("/api/v1/profiles/batch", json={"action": "launch", "ids": ids})
    assert res_launch.status_code == 422

    # > 5000 rejected for tag
    res_huge = api.post("/api/v1/profiles/batch", json={"action": "tag", "ids": [f"pf_{i}" for i in range(5001)]})
    assert res_huge.status_code == 422

    # export_profiles_table with 1100 IDs does not hit SQLite 999 bind variable limit
    content, _, _ = table_import.export_profiles_table(fmt="csv", profile_ids=[f"pf_{i}" for i in range(1100)])
    assert content


# ---------------------------------------------------------------------------
# Issue #42: Vault strict site_url matching & external_id batch CSV import
# ---------------------------------------------------------------------------


def test_issue42_site_matching_and_no_cross_site_leak(api, monkeypatch):
    prof = api.post("/api/v1/profiles", json={"name": "VaultMatch"}).raise_for_status().json()["data"]
    pid = prof["id"]
    vault.create_item(title="Example", platform="", site_url="https://example.com/login", username="u_ex", password="p_ex", profile_id=pid)
    vault.create_item(title="Shop", platform="", site_url="https://shop.example.com", username="u_shop", password="p_shop", profile_id=pid)
    vault.create_item(title="PublicSuffix", platform="", site_url="https://co.uk", username="u_uk", password="p_uk", profile_id=pid)

    # Site-scoped vault items must NOT leak into default_creds
    default_creds, plat_map = vault.resolve_profile_credentials_map(pid)
    assert default_creds == ("", "", "")
    assert plat_map == {}

    site_creds = vault.resolve_profile_site_credentials(pid)
    assert social_accounts.match_site_credential("https://example.com/signin", site_creds) == ("u_ex", "p_ex", "")
    assert social_accounts.match_site_credential("https://www.example.com/login", site_creds) == ("u_ex", "p_ex", "")
    assert social_accounts.match_site_credential("https://app.example.com/login", site_creds) == ("u_ex", "p_ex", "")
    # Exact subdomain beats parent domain
    assert social_accounts.match_site_credential("https://shop.example.com/auth", site_creds) == ("u_shop", "p_shop", "")
    # Never downgrade HTTPS to HTTP
    assert social_accounts.match_site_credential("http://example.com/login", site_creds) is None
    # Never match unrelated or lookalike or bare public-suffix domains
    assert social_accounts.match_site_credential("https://evil-example.com/login", site_creds) is None
    assert social_accounts.match_site_credential("https://other.org/login", site_creds) is None
    assert social_accounts.match_site_credential("https://bank.co.uk/login", site_creds) is None
    assert social_accounts.match_site_credential("javascript:alert(1)", site_creds) is None

    # auto_autofill_open_tabs fills only the matching tab, never the unrelated tab
    filled_calls: list[tuple[str, str]] = []

    class _FakeSession:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def page_targets(self):
            return [
                {"target_id": "t_bad", "url": "https://unrelated.org/login"},
                {"target_id": "t_ok", "url": "https://example.com/login"},
            ]

        def attach_page(self, tid):
            return (f"s_{tid}", {})

        def eval_isolated(self, sid, _js):
            url = "https://example.com/login" if sid == "s_t_ok" else "https://unrelated.org/login"
            return {
                "url": url,
                "user_typing": False,
                "username_selector": "#u",
                "username_empty": True,
                "password_selector": "#p",
                "password_empty": True,
            }

    monkeypatch.setattr(cdp, "CDPBrowserSession", _FakeSession)
    monkeypatch.setattr(cdp, "fill", lambda _d, sel, val, target_id="", **kw: filled_calls.append((target_id, val)))

    social_accounts.auto_autofill_open_tabs(
        str(config.PROFILES_DIR / pid),
        site_credentials=site_creds,
    )
    assert filled_calls == [("t_ok", "u_ex"), ("t_ok", "p_ex")]


def test_issue42_vault_csv_batch_import_by_external_id(api):
    p1 = api.post("/api/v1/profiles", json={"name": "P1"}).raise_for_status().json()["data"]
    p2a = api.post("/api/v1/profiles", json={"name": "P2a"}).raise_for_status().json()["data"]
    p2b = api.post("/api/v1/profiles", json={"name": "P2b"}).raise_for_status().json()["data"]
    with db.session() as conn:
        for idx_row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='profiles' AND sql LIKE '%external_id%'"
        ).fetchall():
            conn.execute(f'DROP INDEX IF EXISTS "{idx_row["name"]}"')
        conn.execute("UPDATE profiles SET external_id='u100' WHERE id=?", (p1["id"],))
        conn.execute("UPDATE profiles SET external_id='u_dup' WHERE id IN (?, ?)", (p2a["id"], p2b["id"]))

    csv_data = (
        "user_id,url,username,password,note\n"
        "u100,https://example.com/login,alice,PASS_SECRET_1,first\n"
        "u100,https://example.com/signin,alice,PASS_SECRET_1,first\n"
        "u_missing,https://example.com,bob,PASS_SECRET_2,\n"
        "u_dup,https://example.com,carol,PASS_SECRET_3,\n"
    )

    # Dry-run preview does not write DB and does not echo passwords
    prev = api.post(
        "/api/v1/vault/import-csv",
        files={"file": ("pw.csv", csv_data.encode("utf-8"), "text/csv")},
        data={"dry_run": "1"},
    ).raise_for_status().json()["data"]
    assert prev["dry_run"] is True
    assert prev["has_external_id_column"] is True
    assert prev["matched_profile_count"] == 1
    assert prev["created"] == 1
    assert prev["updated"] == 0
    assert prev["skipped"] == 1
    assert prev["unmatched"] == 1
    assert prev["ambiguous"] == 1
    assert "PASS_SECRET_" not in json.dumps(prev)
    assert vault.list_items(profile_id=p1["id"]) == []

    # Real import
    res = api.post(
        "/api/v1/vault/import-csv",
        files={"file": ("pw.csv", csv_data.encode("utf-8"), "text/csv")},
    ).raise_for_status().json()["data"]
    assert res["created"] == 1
    assert res["skipped"] == 1
    assert res["unmatched"] == 1
    assert res["ambiguous"] == 1
    assert res["matched_profile_count"] == 1
    items = vault.list_items(profile_id=p1["id"])
    assert len(items) == 1
    assert vault.reveal_secret(items[0]["id"])["password"] == "PASS_SECRET_1"

    # Re-import with updated password updates the same (profile_id, origin, username) row
    csv_upd = "user_id,url,username,password\nu100,https://example.com/other,alice,PASS_SECRET_NEW\n"
    res2 = vault.import_password_csv(csv_upd)
    assert res2["created"] == 0
    assert res2["updated"] == 1
    assert vault.reveal_secret(items[0]["id"])["password"] == "PASS_SECRET_NEW"

    # Audit logs must never contain plaintext passwords
    with db.session() as conn:
        log_blob = json.dumps([dict(r) for r in conn.execute("SELECT action, detail FROM logs").fetchall()])
    assert "PASS_SECRET_" not in log_blob
