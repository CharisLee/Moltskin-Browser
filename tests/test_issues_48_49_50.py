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


# --- Issues #48, #52, #55: recycle.restore() _directory_id verification & backup refresh ---


def test_restore_rejects_replaced_or_missing_directory_and_preserves_trash(api):
    prof = _create(api, "session-a")
    pid = prof["id"]
    directory = Path(prof["user_data_dir"])
    (directory / "cookie-a.txt").write_text("account-a", encoding="utf-8")

    api.post(f"{PROFILES}/{pid}/trash").raise_for_status()

    # 1. Externally deleted directory fails closed by default (no silent empty mkdir).
    shutil.rmtree(directory)
    missing = api.post(f"{TRASH}/{pid}/restore")
    assert missing.status_code == 409
    assert missing.json()["error"]["code"] == "TRASH_DIRECTORY_MISSING"
    assert not directory.exists()
    assert [row["id"] for row in api.get(TRASH).json()["data"]] == [pid]

    # Wrong flag (allow_unverified_legacy) must not unlock a missing directory.
    wrong_flag = api.post(f"{TRASH}/{pid}/restore?allow_unverified_legacy=true")
    assert wrong_flag.status_code == 409
    assert wrong_flag.json()["error"]["code"] == "TRASH_DIRECTORY_MISSING"
    assert not directory.exists()

    # 2. Newly created directory at the same path is HARD-BLOCKED even if both flags are true.
    directory.mkdir(mode=0o700)
    foreign = directory / "cookie-b.txt"
    foreign.write_text("account-b", encoding="utf-8")
    for qs in ("", "?allow_empty_dir=true", "?allow_unverified_legacy=true", "?allow_empty_dir=true&allow_unverified_legacy=true"):
        replaced = api.post(f"{TRASH}/{pid}/restore{qs}")
        assert replaced.status_code == 409
        assert replaced.json()["error"]["code"] == "PROFILE_CHANGED"
    assert foreign.read_text(encoding="utf-8") == "account-b"
    assert [row["id"] for row in api.get(TRASH).json()["data"]] == [pid]
    assert api.get(f"{PROFILES}/{pid}").status_code == 404

    # 3. Once the foreign dir is removed, explicit allow_empty_dir=true restores config with warning.
    shutil.rmtree(directory)
    restored = api.post(f"{TRASH}/{pid}/restore?allow_empty_dir=true").raise_for_status().json()["data"]
    assert restored["id"] == pid
    assert "不含原登录态" in (restored.get("restore_warning") or "")
    assert directory.is_dir()


def test_restore_legacy_trash_record_without_directory_id_fails_closed_until_confirmed(api):
    # Case A: legacy record with existing directory on disk (Issue #52).
    prof_dir = _create(api, "legacy-with-dir")
    pid_dir = prof_dir["id"]
    dir_a = Path(prof_dir["user_data_dir"])
    (dir_a / "legacy.txt").write_text("legacy-state", encoding="utf-8")
    api.post(f"{PROFILES}/{pid_dir}/trash").raise_for_status()

    # Case B: legacy record whose directory is missing on disk.
    prof_empty = _create(api, "legacy-missing-dir")
    pid_empty = prof_empty["id"]
    dir_b = Path(prof_empty["user_data_dir"])
    api.post(f"{PROFILES}/{pid_empty}/trash").raise_for_status()
    shutil.rmtree(dir_b)

    # Normal modern record for batch restore comparison.
    prof_ok = _create(api, "modern-ok")
    pid_ok = prof_ok["id"]
    api.post(f"{PROFILES}/{pid_ok}/trash").raise_for_status()

    with db.session() as conn:
        for pid in (pid_dir, pid_empty):
            raw = json.loads(conn.execute("SELECT profile_json FROM trashed_profiles WHERE id=?", (pid,)).fetchone()[0])
            raw.pop("_directory_id", None)
            conn.execute("UPDATE trashed_profiles SET profile_json=? WHERE id=?", (json.dumps(raw), pid))

    # Batch restore must only restore the verified modern profile; legacy records fail closed.
    batch = api.post(f"{TRASH}/restore", json={"ids": [pid_ok, pid_dir, pid_empty]}).raise_for_status().json()["data"]
    assert batch["restored"] == [pid_ok]
    failed_codes = {item["id"]: item["code"] for item in batch["failed"]}
    assert failed_codes == {
        pid_dir: "TRASH_LEGACY_UNVERIFIED",
        pid_empty: "TRASH_DIRECTORY_MISSING",
    }
    assert not dir_b.exists()

    # Single restore on Case A fails closed by default AND rejects allow_empty_dir=true.
    for qs in ("", "?allow_empty_dir=true"):
        denied = api.post(f"{TRASH}/{pid_dir}/restore{qs}")
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "TRASH_LEGACY_UNVERIFIED"
    restored_a = api.post(f"{TRASH}/{pid_dir}/restore?allow_unverified_legacy=true").raise_for_status().json()["data"]
    assert restored_a["id"] == pid_dir
    assert restored_a.get("restore_warning")
    assert (dir_a / "legacy.txt").read_text(encoding="utf-8") == "legacy-state"

    # Single restore on Case B fails closed by default AND rejects allow_unverified_legacy=true.
    for qs in ("", "?allow_unverified_legacy=true"):
        denied = api.post(f"{TRASH}/{pid_empty}/restore{qs}")
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "TRASH_DIRECTORY_MISSING"
        assert not dir_b.exists()
    restored_b = api.post(f"{TRASH}/{pid_empty}/restore?allow_empty_dir=true").raise_for_status().json()["data"]
    assert restored_b["id"] == pid_empty
    assert "不含原登录态" in (restored_b.get("restore_warning") or "")
    assert dir_b.is_dir()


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

    # Full backup to a brand-new root: both restore and purge succeed with zero warnings, and tampering is caught.
    full_root = data_dir / "new-full"
    _switch_root(full_root)
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as dest:
        dest.post("/api/v1/backup/restore", files={"file": ("full.zip", full_zip)}).raise_for_status()
        res_full = dest.post(f"{TRASH}/{p_restore['id']}/restore").raise_for_status().json()["data"]
        assert "restore_warning" not in res_full
        dest.delete(f"{TRASH}/{p_purge['id']}").raise_for_status()

    # Config-only backup to a clean root (Issue #55):
    # - `_directory_id` is preserved (NOT stripped) and flagged `_directory_missing_from_backup=True`.
    # - Default restore fails closed with 409 TRASH_DIRECTORY_MISSING and does NOT silently create an empty dir.
    # - Placing a foreign directory at target path is HARD-BLOCKED with 409 PROFILE_CHANGED for both restore & purge.
    # - Explicit allow_empty_dir=true restores config into an empty directory with an explicit warning.
    cfg_root = data_dir / "new-cfg"
    _switch_root(cfg_root)
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as dest:
        dest.post("/api/v1/backup/restore", files={"file": ("cfg.zip", cfg_zip)}).raise_for_status()
        with db.session() as conn:
            raw_cfg = json.loads(
                conn.execute("SELECT profile_json FROM trashed_profiles WHERE id=?", (p_restore["id"],)).fetchone()[0]
            )
        assert raw_cfg.get("_directory_id")
        assert raw_cfg.get("_directory_missing_from_backup") is True

        target_dir = config.PROFILES_DIR / p_restore["id"]
        assert not target_dir.exists()

        # 1) Default restore fails closed without creating empty dir.
        refused = dest.post(f"{TRASH}/{p_restore['id']}/restore")
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "TRASH_DIRECTORY_MISSING"
        assert "仅配置备份" in refused.json()["error"]["message"]
        assert not target_dir.exists()

        # 2) Foreign directory placed at target path is hard-blocked on both restore and purge.
        target_dir.mkdir(parents=True, exist_ok=True)
        foreign_cookie = target_dir / "foreign.txt"
        foreign_cookie.write_text("other-account", encoding="utf-8")
        hijack = dest.post(f"{TRASH}/{p_restore['id']}/restore?allow_empty_dir=true&allow_unverified_legacy=true")
        assert hijack.status_code == 409
        assert hijack.json()["error"]["code"] == "PROFILE_CHANGED"
        purge_hijack = dest.delete(f"{TRASH}/{p_restore['id']}")
        assert purge_hijack.status_code == 409
        assert purge_hijack.json()["error"]["code"] == "PROFILE_CHANGED"
        assert foreign_cookie.read_text(encoding="utf-8") == "other-account"

        # 3) Removing the foreign dir allows explicit empty-dir restore (and purge works for p_purge with missing dir).
        shutil.rmtree(target_dir)
        restored = dest.post(f"{TRASH}/{p_restore['id']}/restore?allow_empty_dir=true").raise_for_status().json()["data"]
        assert Path(restored["user_data_dir"]).is_dir()
        assert "不含原登录态" in (restored.get("restore_warning") or "")
        dest.delete(f"{TRASH}/{p_purge['id']}").raise_for_status()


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
