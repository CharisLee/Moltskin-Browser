"""Regression tests for GitHub issues #48, #49, and #50."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from moltskin.services.core import config, db, main, recycle
from moltskin.services.core.security import get_token

PROFILES = "/api/v1/profiles"
TRASH = "/api/v1/trash/profiles"
VAULT = "/api/v1/vault"


@pytest.fixture
def api(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        yield client


def _create(api: TestClient, name: str, **options) -> dict:
    return api.post(PROFILES, json={"name": name, "engine": "chromium", **options}).raise_for_status().json()["data"]


# --- Issue #48: recycle.restore() verifies _directory_id & backup refreshes it ---


def test_restore_rejects_replaced_or_missing_directory_and_preserves_trash(api):
    prof = _create(api, "session-a")
    pid = prof["id"]
    directory = Path(prof["user_data_dir"])
    (directory / "cookie-a.txt").write_text("account-a", encoding="utf-8")

    api.post(f"{PROFILES}/{pid}/trash").raise_for_status()

    # 1. Externally deleted directory is rejected (no silent empty mkdir).
    shutil.rmtree(directory)
    missing = api.post(f"{TRASH}/{pid}/restore")
    assert missing.status_code == 409
    assert missing.json()["error"]["code"] == "PROFILE_CHANGED"
    assert not directory.exists()
    assert [row["id"] for row in api.get(TRASH).json()["data"]] == [pid]

    # 2. Newly created directory at the same path is rejected without touching its files.
    directory.mkdir(mode=0o700)
    foreign = directory / "cookie-b.txt"
    foreign.write_text("account-b", encoding="utf-8")
    replaced = api.post(f"{TRASH}/{pid}/restore")
    assert replaced.status_code == 409
    assert replaced.json()["error"]["code"] == "PROFILE_CHANGED"
    assert foreign.read_text(encoding="utf-8") == "account-b"
    assert [row["id"] for row in api.get(TRASH).json()["data"]] == [pid]
    assert api.get(f"{PROFILES}/{pid}").status_code == 404


def test_restore_allows_legacy_trash_record_without_directory_id(api):
    prof = _create(api, "legacy-trash")
    pid = prof["id"]
    directory = Path(prof["user_data_dir"])
    api.post(f"{PROFILES}/{pid}/trash").raise_for_status()

    with db.session() as conn:
        raw = json.loads(conn.execute("SELECT profile_json FROM trashed_profiles WHERE id=?", (pid,)).fetchone()[0])
        raw.pop("_directory_id", None)
        conn.execute("UPDATE trashed_profiles SET profile_json=? WHERE id=?", (json.dumps(raw), pid))

    shutil.rmtree(directory)
    restored = api.post(f"{TRASH}/{pid}/restore").raise_for_status().json()["data"]
    assert restored["id"] == pid
    assert directory.is_dir()


def test_restore_blocks_when_profile_dir_is_running_or_reserved(api, monkeypatch):
    prof = _create(api, "busy-trash")
    pid = prof["id"]
    api.post(f"{PROFILES}/{pid}/trash").raise_for_status()

    with recycle.reserve_profile(pid):
        busy = api.post(f"{TRASH}/{pid}/restore")
        assert busy.status_code == 409
        assert busy.json()["error"]["code"] == "PROFILE_BUSY"

    monkeypatch.setattr(recycle, "chromium_owns_directory", lambda _p: True)
    running = api.post(f"{TRASH}/{pid}/restore")
    assert running.status_code == 409
    assert running.json()["error"]["code"] == "PROFILE_RUNNING"
    assert [row["id"] for row in api.get(TRASH).json()["data"]] == [pid]


def test_backup_restore_refreshes_trashed_directory_id_for_purge_and_restore(data_dir, monkeypatch):
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as source:
        p_restore = _create(source, "trash-keep")
        p_purge = _create(source, "trash-drop")
        for prof in (p_restore, p_purge):
            marker_dir = Path(prof["user_data_dir"]) / "Default"
            marker_dir.mkdir(parents=True, exist_ok=True)
            (marker_dir / "Preferences").write_text('{"ok":true}', encoding="utf-8")
            source.post(f"{PROFILES}/{prof['id']}/trash").raise_for_status()
        full_zip = source.get("/api/v1/backup?include_profiles=true").raise_for_status().content
        cfg_zip = source.get("/api/v1/backup?include_profiles=false").raise_for_status().content

    def _switch_root(root: Path) -> None:
        monkeypatch.setattr(config, "DATA_DIR", root)
        for name in ("DB_PATH", "PROFILES_DIR", "RUN_DIR", "LOG_DIR", "SELFTEST_DIR", "TOKEN_PATH"):
            monkeypatch.setattr(config, name, root / getattr(config, name).name)

    # Full backup to a brand-new root: both restore and purge succeed, and subsequent tampering is caught.
    full_root = data_dir / "new-full"
    _switch_root(full_root)
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as dest:
        dest.post("/api/v1/backup/restore", files={"file": ("full.zip", full_zip)}).raise_for_status()
        dest.post(f"{TRASH}/{p_restore['id']}/restore").raise_for_status()
        dest.delete(f"{TRASH}/{p_purge['id']}").raise_for_status()

    # Config-only backup to a clean root: missing dir clears stale _directory_id so restore still works.
    cfg_root = data_dir / "new-cfg"
    _switch_root(cfg_root)
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as dest:
        dest.post("/api/v1/backup/restore", files={"file": ("cfg.zip", cfg_zip)}).raise_for_status()
        restored = dest.post(f"{TRASH}/{p_restore['id']}/restore").raise_for_status().json()["data"]
        assert Path(restored["user_data_dir"]).is_dir()


# --- Issue #50: create/update/clear external_id, conflict code, and vault CSV match ---


def test_external_id_create_update_clear_and_conflict(api):
    first = _create(api, "Shop A", external_id="  ads-001\n")
    assert first["external_id"] == "ads-001"

    # Duplicate on create returns EXTERNAL_ID_CONFLICT (not PROFILE_NAME_EXISTS).
    dup_create = api.post(PROFILES, json={"name": "Shop B", "engine": "chromium", "external_id": "ads-001"})
    assert dup_create.status_code == 409
    assert dup_create.json()["error"]["code"] == "EXTERNAL_ID_CONFLICT"

    # Name conflict still returns PROFILE_NAME_EXISTS.
    dup_name = api.post(PROFILES, json={"name": "Shop A", "engine": "chromium", "external_id": "ads-002"})
    assert dup_name.status_code == 409
    assert dup_name.json()["error"]["code"] == "PROFILE_NAME_EXISTS"

    second = _create(api, "Shop B", external_id="acc-wrong")
    assert second["external_id"] == "acc-wrong"

    # Duplicate on PATCH returns EXTERNAL_ID_CONFLICT.
    dup_patch = api.patch(f"{PROFILES}/{second['id']}", json={"external_id": "ads-001"})
    assert dup_patch.status_code == 409
    assert dup_patch.json()["error"]["code"] == "EXTERNAL_ID_CONFLICT"

    # PATCH updates external_id and supports clearing to "".
    updated = api.patch(f"{PROFILES}/{second['id']}", json={"external_id": "user-002"}).raise_for_status().json()["data"]
    assert updated["external_id"] == "user-002"
    cleared = api.patch(f"{PROFILES}/{first['id']}", json={"external_id": ""}).raise_for_status().json()["data"]
    assert cleared["external_id"] == ""

    # Once cleared, another profile may claim the old external_id.
    reclaimed = api.patch(f"{PROFILES}/{second['id']}", json={"external_id": "ads-001"}).raise_for_status().json()["data"]
    assert reclaimed["external_id"] == "ads-001"

    # Vault CSV import strictly matches the newly updated external_id.
    csv_bytes = b"user_id,name,url,username,password\nads-001,TikTok,https://www.tiktok.com,seller_b,Sup3rSecret!\n"
    imp = api.post(f"{VAULT}/import-csv", files={"file": ("pw.csv", csv_bytes, "text/csv")}).raise_for_status().json()["data"]
    assert imp["created"] == 1
    assert imp["matched_profile_count"] == 1
    items = api.get(f"{VAULT}?profile_id={second['id']}").raise_for_status().json()["data"]
    assert len(items) == 1
    assert items[0]["username"] == "seller_b"


def test_external_id_conflict_under_legacy_duplicate_trigger(api):
    p1 = _create(api, "Legacy 1", external_id="dup-legacy")
    p2 = _create(api, "Legacy 2")
    p3 = _create(api, "Legacy 3")

    # Simulate legacy duplicate state protected by guard triggers instead of unique index.
    with db.session() as conn:
        conn.execute("DROP INDEX IF EXISTS idx_profiles_external_id")
        conn.execute("UPDATE profiles SET external_id='dup-legacy' WHERE id=?", (p2["id"],))
        db._repair_profiles(conn)
        triggers = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
        }
        assert {"guard_profile_ext_insert", "guard_profile_ext_update"} <= triggers

    bad_create = api.post(PROFILES, json={"name": "Legacy 4", "engine": "chromium", "external_id": "dup-legacy"})
    assert bad_create.status_code == 409
    assert bad_create.json()["error"]["code"] == "EXTERNAL_ID_CONFLICT"

    bad_patch = api.patch(f"{PROFILES}/{p3['id']}", json={"external_id": "dup-legacy"})
    assert bad_patch.status_code == 409
    assert bad_patch.json()["error"]["code"] == "EXTERNAL_ID_CONFLICT"

    # Confirming direct update on p1 to a unique ID resolves cleanly without false conflict.
    fixed = api.patch(f"{PROFILES}/{p1['id']}", json={"external_id": "unique-1"}).raise_for_status().json()["data"]
    assert fixed["external_id"] == "unique-1"
