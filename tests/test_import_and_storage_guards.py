"""Read and retry failures must preserve the original storage and the intended target."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
import io
import json
import sqlite3
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import (
    cdp, config, cookies, db, main, memory_governor as governor, secret_store, table_import, vault,
)
from moltskin.services.core.security import get_token


@pytest.fixture
def api(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    client = TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"})
    yield client
    client.close()


def _window(api, name="example", external_id=""):
    profile = api.post("/api/v1/profiles", json={"name": name}).raise_for_status().json()["data"]
    pid = profile["id"]
    if external_id:
        with db.session() as conn:
            conn.execute("UPDATE profiles SET external_id=? WHERE id=?", (external_id, pid))
    return pid, config.profile_directory(pid)


def _sample(name="one"):
    return {"name": name, "domain": ".example.invalid", "value": "synthetic-" + name, "path": "/"}


def _sheet(*names):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["external_id", "name", "cookie"])
    for name in names:
        writer.writerow(["" if name == "C" else name, name, json.dumps([_sample(name)])])
    return buf.getvalue()


def _commit(text, **kwargs):
    return table_import.commit_table(filename="profiles.csv", pasted_text=text, randomize_fingerprint=False, **kwargs)


def _failed_upload(monkeypatch, text):
    with monkeypatch.context() as mp:
        mp.setattr(cookies, "write_cookies", Mock(side_effect=OSError("interrupted")))
        result = _commit(text)
    assert result["cookie_failed_count"] > 0
    return result["cookie_failed_rows"]


def test_vault_window_scope_and_preview_rebinding(api):
    first, _ = _window(api, "first", "A")
    second, _ = _window(api, "second", "B")
    data = "external_id,url,username\nA,https://site.example,alpha\nB,https://other.example,beta\n"
    for dry_run in (True, False):
        with pytest.raises(ValueError, match="全部窗口"):
            vault.import_password_csv(data, profile_id=first, dry_run=dry_run)
    preview = vault.import_password_csv(data, dry_run=True)
    with db.session() as conn:
        conn.execute("UPDATE profiles SET external_id='' WHERE id=?", (first,))
        conn.execute("UPDATE profiles SET external_id='A' WHERE id=?", (second,))
    with pytest.raises(ValueError, match="重新预览"):
        vault.import_password_csv(data, match_revision=preview["match_revision"])
    assert vault.list_items() == []


@pytest.mark.parametrize("damaged", ["pending", "quarantine", "invalid_entry"])
def test_unreadable_queues_preserve_bytes_and_block_destructive_changes(api, monkeypatch, damaged):
    pid, base = _window(api)
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    cookies.save_pending_session_cookies(base, [_sample()])
    pending = base / cookies.PENDING_SESSION_FILENAME
    quarantine = base / cookies.QUARANTINED_COOKIES_FILENAME
    if damaged == "pending":
        pending.write_bytes(b"unreadable")
    elif damaged == "quarantine":
        quarantine.write_bytes(b"unreadable")
    else:
        quarantine.write_text(secret_store.encrypt(json.dumps([{"cookie": _sample("ok")}, {}])))
    original = {p.name: p.read_bytes() for p in (pending, quarantine) if p.exists()}
    path = f"/api/v1/profiles/{pid}/cookies/pending"
    inject = Mock()
    monkeypatch.setattr(cdp, "apply_session_cookies_and_open", inject)
    assert api.post(path + "/quarantine").status_code == 409
    if damaged == "pending":
        assert api.post(path + "/retry").status_code == 409
        assert api.delete(path, params={"domain": ".example.invalid", "name": "one"}).status_code == 409
    info = api.get(path).raise_for_status().json()["data"]
    assert info["snapshot_blocked"]
    assert info.get("pending_error" if damaged == "pending" else "quarantined_error")
    assert not inject.called
    assert {p.name: p.read_bytes() for p in (pending, quarantine) if p.exists()} == original


def test_pending_failure_or_concurrent_change_cannot_remove_another_item(api, monkeypatch):
    pid, base = _window(api)
    path = f"/api/v1/profiles/{pid}/cookies/pending"
    cookies.save_pending_session_cookies(base, [_sample()])
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    assert api.delete(path, params={"domain": ".example.invalid"}).status_code == 422
    pending = base / cookies.PENDING_SESSION_FILENAME
    before = pending.read_bytes()
    for result in (None, {}, {"applied": 0, "failed": []}, {"applied": 0, "failed": [{"cookie": _sample("other")}]}):
        monkeypatch.setattr(cdp, "apply_session_cookies_and_open", Mock(return_value=result))
        assert api.post(path + "/retry").status_code == 409
        assert pending.read_bytes() == before

    def changed(*a, **kw):
        cookies.save_pending_session_cookies(base, [_sample("new")])
        return {"applied": 1, "failed": []}

    monkeypatch.setattr(cdp, "apply_session_cookies_and_open", changed)
    assert api.post(path + "/retry").status_code == 409
    assert cookies.read_pending_session_cookies(base, strict=True)[0]["name"] == "new"


def test_retry_requires_receipt_never_creates_and_only_repairs_failed_rows(api, monkeypatch):
    a, base = _window(api, "A", "A")
    text = _sheet("A", "B", "C")
    failed = _failed_upload(monkeypatch, text)
    assert [r["row_num"] for r in failed] == [3, 4]
    assert "synthetic" not in json.dumps(failed)
    db.init_db()
    with db.session() as conn:
        conn.execute("DELETE FROM logs")
        before = {r[0] for r in conn.execute("SELECT id FROM profiles")}
        assert len(before) == 3
        assert "synthetic" not in repr([tuple(r) for r in conn.execute("SELECT * FROM pending_cookie_imports")])
    endpoint = "/api/v1/import/table/commit"
    body = {"pasted_text": text, "filename": "import.csv", "backfill_missing_cookies": True}
    assert api.post(endpoint, json=body).status_code == 422
    assert api.post(endpoint, json={**body, "retry_cookie_rows": []}).status_code == 422
    forged = [{**failed[0], "profile_id": a}]
    assert _commit(text, retry_cookie_rows=forged)["cookies_backfilled"] == 0
    altered = text.replace("synthetic-B", "changed")
    assert _commit(altered, retry_cookie_rows=[failed[0]])["cookie_failed_count"] == 1
    result = api.post(endpoint, json={**body, "retry_cookie_rows": failed}).raise_for_status().json()["data"]
    assert result["created"] == 0 and result["cookies_backfilled"] == 2
    assert not cookies.has_stored_cookies(base)
    for target in failed:
        directory = config.profile_directory(target["profile_id"])
        assert cookies.read_pending_session_cookies(directory, strict=True)[0]["name"] == target["name"]
    assert _commit(text, retry_cookie_rows=failed)["cookies_backfilled"] == 0
    with db.session() as conn:
        assert {r[0] for r in conn.execute("SELECT id FROM profiles")} == before
        assert conn.execute("SELECT count(*) FROM pending_cookie_imports").fetchone()[0] == 0


@pytest.mark.parametrize("location", cookies.CHROMIUM_COOKIE_DATABASES)
@pytest.mark.parametrize("mode", ["occupied", "unreadable", "empty"])
def test_retry_checks_native_storage_even_without_portable_files(api, monkeypatch, location, mode):
    text = _sheet("B")
    failed = _failed_upload(monkeypatch, text)
    base = config.profile_directory(failed[0]["profile_id"])
    path = base / location
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode == "empty":
        cookies.write_cookies(base, [], mode="replace")
        primary = cookies.chromium_cookies_path(base)
        if primary != path:
            primary.rename(path)
        assert not cookies.has_stored_cookies(base)
        assert _commit(text, retry_cookie_rows=failed)["cookies_backfilled"] == 1
        return
    if mode == "occupied":
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE cookies (encrypted_value BLOB NOT NULL)")
            conn.execute("INSERT INTO cookies VALUES (?)", (b"opaque",))
            conn.commit()
        assert cookies.has_stored_cookies(base)
    else:
        path.write_bytes(b"invalid SQLite file")
        with pytest.raises(cookies.CookieSnapshotError):
            cookies.has_stored_cookies(base)
    before = path.read_bytes()
    result = _commit(text, retry_cookie_rows=failed)
    assert result["cookie_failed_count"] == 1 and result["cookies_backfilled"] == 0
    assert path.read_bytes() == before
    assert not (base / cookies.CHROMIUM_PORTABLE_FILENAME).exists()


def test_wal_and_secondary_storage_are_checked(api):
    _, base = _window(api)
    cookies.write_cookies(base, [], mode="replace")
    secondary = base / "Default" / "Cookies"
    with closing(sqlite3.connect(secondary)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE cookies (encrypted_value BLOB)")
        conn.execute("INSERT INTO cookies VALUES (?)", (b"pending-checkpoint",))
        conn.commit()
        assert cookies.has_stored_cookies(base)


def test_half_written_cookie_pair_repairs_only_missing_file(api, monkeypatch):
    text = _sheet("B")
    write = secret_store._write_atomic_bytes

    def fail_pending(path, data):
        if path.name == cookies.PENDING_SESSION_FILENAME:
            raise OSError("interrupted pending write")
        return write(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(secret_store, "_write_atomic_bytes", fail_pending)
        result = _commit(text)
    receipt, = result["cookie_failed_rows"]
    base = config.profile_directory(receipt["profile_id"])
    portable = base / cookies.CHROMIUM_PORTABLE_FILENAME
    before = portable.read_bytes()
    assert not (base / cookies.PENDING_SESSION_FILENAME).exists()
    with governor.WindowLease(receipt["profile_id"], "occupied"):
        assert _commit(text, retry_cookie_rows=[receipt])["cookie_failed_count"] == 1
    assert _commit(text)["cookies_backfilled"] == 1
    assert portable.read_bytes() == before
    assert cookies.read_pending_session_cookies(base, strict=True)[0]["name"] == "B"


def test_concurrent_retry_consumes_each_receipt_at_most_once(api, monkeypatch):
    text = _sheet("B")
    failed = _failed_upload(monkeypatch, text)
    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(lambda _: _commit(text, retry_cookie_rows=failed), range(20)))
    assert sum(r["cookies_backfilled"] for r in results) == 1
    assert sum(r["created"] for r in results) == 0
    assert not governor.has_active_lease(failed[0]["profile_id"])


def test_explicit_clear_or_recreated_window_invalidates_receipt(api, monkeypatch):
    text = _sheet("B", "C")
    failed = _failed_upload(monkeypatch, text)
    first, second = [row["profile_id"] for row in failed]
    assert api.delete(f"/api/v1/profiles/{first}/cookies").status_code == 200
    with db.session() as conn:
        conn.execute("DELETE FROM profiles WHERE id=?", (second,))
    _window(api, "replacement")
    result = _commit(text, retry_cookie_rows=failed)
    assert result["cookie_failed_count"] == 2 and result["created"] == 0
    assert result["cookies_backfilled"] == 0


def test_existing_id_with_a_different_account_or_directory_is_not_a_retry_target(api, monkeypatch):
    text = _sheet("A", "B", "C")
    failed = _failed_upload(monkeypatch, text)
    first, second, third = [row["profile_id"] for row in failed]
    with db.session() as conn:
        conn.execute("UPDATE profiles SET account_username='changed' WHERE id=?", (first,))
        conn.execute("UPDATE profiles SET social_platform='x' WHERE id=?", (second,))
    directory = config.profile_directory(third)
    directory.rename(directory.with_name("original"))
    directory.mkdir()
    result = _commit(text, retry_cookie_rows=failed)
    assert result["created"] == result["cookies_backfilled"] == 0
    assert result["cookie_failed_count"] == 3
    for pid in (first, second, third):
        assert not cookies.has_stored_cookies(config.profile_directory(pid))


def test_batch_rollback_keeps_both_directories_and_leaves_no_cleanup(api):
    from moltskin.services.core import recycle

    first, a = _window(api, "first")
    second, b = _window(api, "second")
    for path in (a, b):
        (path / "marker").write_text(path.name)
    with db.session() as conn:
        conn.execute("""
            CREATE TRIGGER injected_deletion_error BEFORE DELETE ON profiles
            WHEN OLD.name='second' BEGIN SELECT RAISE(ABORT,'abort second'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="abort second"):
        recycle.delete_profiles([first, second], True)
    with db.session() as conn:
        assert conn.execute("SELECT count(*) FROM profiles").fetchone()[0] == 2
    assert recycle.list_cleanups() == []
    assert [(p / "marker").read_text() for p in (a, b)] == [first, second]


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("silent", [False, True])
def test_failed_cleanup_is_visible_after_restart_and_bound_to_ticket(api, monkeypatch, batch, silent):
    from moltskin.services.core import recycle

    pid, directory = _window(api)
    (directory / "marker").write_text("original")
    attempts = []

    def unavailable(path):
        with db.session() as conn:
            assert conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone() is None
        attempts.append(path)
        if not silent:
            raise PermissionError("in use")

    with monkeypatch.context() as mp:
        mp.setattr(recycle.shutil, "rmtree", unavailable)
        if batch:
            result = api.post("/api/v1/profiles/batch", json={
                "action": "delete", "ids": [pid], "delete_data": True
            }).raise_for_status().json()["data"]
            assert result["failed"] == 1 and result["ok"] == 0
            error = result["results"][0]["error"]
        else:
            result = api.delete(f"/api/v1/profiles/{pid}?delete_data=true")
            assert result.status_code == 409
            error = result.json()["error"]
    assert error["code"] == "PROFILE_CLEANUP_PENDING" and error["profile_deleted"]
    assert attempts == [directory]
    db.init_db()
    record, = api.get("/api/v1/trash/profile-cleanups").raise_for_status().json()["data"]
    stats = api.get("/api/v1/stats").raise_for_status().json()["data"]
    assert stats["pending_cleanup_total"] == 1 and stats["trashed_total"] == 0
    assert record["profile_id"] == pid and record["id"] == error["cleanup_id"]
    assert "directory" not in record
    url = f"/api/v1/profiles/{pid}/cleanup/{record['id']}"
    assert api.post(url + "invalid").status_code == 404
    assert directory.is_dir()
    assert api.post(url).raise_for_status().json()["data"]["cleaned"]
    assert not directory.exists()
    assert api.post(url).status_code == 404
    assert recycle.list_cleanups() == []
    assert api.get("/api/v1/stats").raise_for_status().json()["data"]["pending_cleanup_total"] == 0


def test_stale_cleanup_cannot_remove_replacement_or_live_directory(api, monkeypatch):
    from moltskin.services.core import recycle

    pid, directory = _window(api)
    with governor.WindowLease(pid, "background"):
        assert api.delete(f"/api/v1/profiles/{pid}?delete_data=true").status_code == 409
        assert api.post(f"/api/v1/profiles/{pid}/trash").status_code == 409
    with db.session() as conn:
        ticket = recycle.remove_profile_record(conn, pid, True)
    url = f"/api/v1/profiles/{pid}/cleanup/{ticket}"
    with monkeypatch.context() as mp:
        mp.setattr(recycle, "chromium_owns_directory", lambda path: True)
        assert api.post(url).status_code == 409
    directory.rename(directory.with_name("prior"))
    directory.mkdir()
    marker = directory / "new"
    marker.write_text("safe")
    assert api.post(url).status_code == 409
    assert marker.read_text() == "safe"
    assert len(recycle.list_cleanups()) == 1


def test_cleanup_absent_after_filesystem_success_can_be_acknowledged(api):
    from moltskin.services.core import recycle

    pid, directory = _window(api)
    with db.session() as conn:
        ticket = recycle.remove_profile_record(conn, pid, True)
    directory.rmdir()
    recycle.finish_cleanup(pid, ticket)
    assert recycle.list_cleanups() == []


@pytest.mark.parametrize("url, expected", [
    ("https://sellercentral.amazon.co.uk/", "amazon"),
    ("https://www.ebay.de/", "ebay"),
    ("https://seller.shopee.sg/", "shopee"),
    ("https://amazon.invalid", ""),
    ("https://sellercentral.example.invalid", ""),
    ("https://shopee.sg.example.invalid/", ""),
    ("https://ebay.com.example.invalid/", ""),
    ("https://localhost:bad/", ""),
    ("http://x.com/", ""),
    ("https://x.com:8443/", ""),
    ("https://x.com@unrelated.invalid/", ""),
])
def test_platform_matching_uses_known_domains(url, expected):
    from moltskin.services.core import social_accounts
    assert social_accounts.match_platform_for_url(url) == expected


def test_site_bound_credentials_cannot_fall_back_to_broader_platform(api, monkeypatch):
    from moltskin.services.core import social_accounts
    from moltskin.services.routers import social_suite

    pid, path = _window(api)
    other, _ = _window(api, "other")
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running',social_platform='x',account_username='site-only' WHERE id=?", (pid,))
    item = vault.create_item(title="scoped", profile_id=pid, platform="x",
                             site_url="https://limited.example.invalid", username="site-only")
    _, platforms, sites = vault.resolve_profile_autofill(pid)
    assert platforms == {}
    assert social_accounts._site_or_platform_match("https://x.com", sites, platforms) is None
    assert social_accounts._site_or_platform_match("https://limited.example.invalid:8443", sites, platforms) is None
    with pytest.raises(ValueError, match="其他窗口"):
        vault.autofill_item(item["id"], profile_id=other)
    target = {"url": "https://x.com/", "target_id": "t"}

    class LocalTab:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def page_targets(self):
            return [target]

        def attach_page(self, tid):
            return "session", target

        def eval_isolated(self, sid, script):
            return {"url": target["url"], "username_selector": "#user", "username_empty": True,
                    "password_selector": "#password", "password_empty": True}

    fill = Mock()
    monkeypatch.setattr(cdp, "CDPBrowserSession", LocalTab)
    monkeypatch.setattr(cdp, "fill", fill)
    monkeypatch.setattr(social_suite, "_running_chromium_dir", lambda _: path)
    assert social_accounts.auto_autofill_open_tabs(str(path), platform_credentials=platforms, site_credentials=sites) == []
    assert api.post(f"/api/v1/profiles/{pid}/autofill", json={"platform": "x"}).status_code == 422
    assert api.post(f"/api/v1/vault/{item['id']}/autofill", json={}).status_code == 422
    with pytest.raises(social_accounts.CredentialScopeError):
        vault.autofill_primary_profile(pid, str(path))
    assert not fill.called
    target["url"] = "https://limited.example.invalid/login"
    assert api.post(f"/api/v1/profiles/{pid}/autofill", json={}).status_code == 200
    assert api.post(f"/api/v1/vault/{item['id']}/autofill", json={}).status_code == 200
    assert social_accounts.auto_autofill_open_tabs(str(path), platform_credentials=platforms, site_credentials=sites) == ["username"]
    assert fill.call_count == 3
    assert all(call.kwargs["expected_origin"] == "https://limited.example.invalid" for call in fill.call_args_list)


def test_changed_origin_stops_field_input():
    from moltskin.services.core.cdp_common import CDPError
    from moltskin.services.core.cdp_ops.input_ops import require_origin_op

    check = require_origin_op("test-tab", "https://first.invalid")
    next(check)
    with pytest.raises(CDPError, match="跳转"):
        check.send("https://second.invalid")

def test_silent_receipt_insert_failure_rolls_back_creation_and_deletion(api):
    from moltskin.services.core import recycle

    pid, path = _window(api)
    marker = path / "keep"
    marker.write_text("original")
    with db.session() as conn:
        for table in ("pending_profile_cleanups", "pending_cookie_imports"):
            conn.execute(f"CREATE TRIGGER skip_{table} BEFORE INSERT ON {table} BEGIN SELECT RAISE(IGNORE); END")
    with pytest.raises(sqlite3.IntegrityError, match="cleanup record"):
        recycle.delete_profiles([pid], True)
    result = _commit(_sheet("A"))
    assert result["created"] == 0 and result["failed_count"] == 1
    with db.session() as conn:
        assert [r["id"] for r in conn.execute("SELECT id FROM profiles")] == [pid]
    assert recycle.list_cleanups() == []
    assert marker.read_text() == "original"


def test_new_pending_items_during_browser_export_keep_original_snapshot(api, monkeypatch):
    from moltskin.services.core import launcher

    _, directory = _window(api)
    cookies.save_portable_chromium_cookies(directory, [_sample()])
    path = directory / cookies.CHROMIUM_PORTABLE_FILENAME
    before = path.read_bytes()

    def during_export(directory):
        cookies.save_pending_session_cookies(directory, [_sample("new")])
        return []

    monkeypatch.setattr(cdp, "export_live_cookies", during_export)
    assert not launcher._save_portable_snapshot(directory, retry=True)
    assert path.read_bytes() == before
    assert cookies.read_pending_session_cookies(directory, strict=True)[0]["name"] == "new"


def test_shared_login_host_requires_an_unambiguous_account():
    from moltskin.services.core import social_accounts as accounts

    sign_in = "https://accounts.google.com/ServiceLogin"
    opts = {"youtube": ("video", "", ""), "gmail": ("inbox", "", "")}
    assert accounts._site_or_platform_match(sign_in, [], opts) is None
    assert accounts._site_or_platform_match(sign_in, [], opts, "youtube") == opts["youtube"]
    assert accounts._site_or_platform_match(sign_in, [], {"youtube": opts["youtube"]}) == opts["youtube"]
    assert accounts._site_or_platform_match("https://mail.google.com/", [], opts, "youtube") is None
    assert accounts._site_or_platform_match("https://seller.tiktok.com/", [], {"tiktok": opts["youtube"]}) is None
    sites = [{"site_url": sign_in, "platform": k, "username": v[0]} for k, v in opts.items()]
    with pytest.raises(accounts.CredentialScopeError):
        accounts._site_or_platform_match(sign_in, sites, opts)
    assert accounts._site_or_platform_match(sign_in, sites, opts, "gmail") == opts["gmail"]
    assert accounts._site_or_platform_match("https://shop.sub.example.test/", [
        {"site_url": "example.test", "username": "broad"},
        {"site_url": "sub.example.test", "username": "narrow"},
    ], {}) == ("narrow", "", "")


def test_same_username_on_another_site_never_inherits_primary_password(api, monkeypatch):
    from moltskin.services.core import social_accounts

    pid, path = _window(api)
    with db.session() as conn:
        conn.execute("UPDATE profiles SET account_username='same',account_password=?,social_platform='x' WHERE id=?",
                     (secret_store.encrypt("first"), pid))
    vault.create_item(title="restricted", profile_id=pid, site_url="https://limited.example.invalid",
                      platform="x", username="same", password="second")
    fill = Mock()
    monkeypatch.setattr(social_accounts, "autofill_credentials", fill)
    with pytest.raises(social_accounts.CredentialScopeError):
        vault.autofill_primary_profile(pid, str(path))
    assert not fill.called
    vault.sync_profile_platform_credentials(pid, "example", [{"platform": "x", "username": "same", "password": "first"}])
    _, platforms, sites = vault.resolve_profile_autofill(pid)
    assert platforms["x"] == ("same", "first", "")
    assert social_accounts.match_site_credential("https://limited.example.invalid", sites) == ("same", "second", "")
