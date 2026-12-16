"""Regression tests for interrupted startup, leased windows and protected repairs."""
import sqlite3
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from moltskin.services.core import cdp, config, db, launcher, main, memory_governor as governor, social_ops
from moltskin.services.core.scraper_ops.site_hub import _DirectSiteSession
from moltskin.services.core.security import get_token


@pytest.fixture
def window(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    client = TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"})
    pid = client.post("/api/v1/profiles", json={"name": "review-test"}).raise_for_status().json()["data"]["id"]
    yield client, pid
    client.close()
    assert not governor.has_active_lease(pid)


def test_duplicate_ids_are_reported_and_protected_until_resolved(window):
    client, pid = window
    other = client.post("/api/v1/profiles", json={"name": "other"}).raise_for_status().json()["data"]["id"]
    third = client.post("/api/v1/profiles", json={"name": "third"}).raise_for_status().json()["data"]["id"]
    with db.session() as conn:
        conn.execute("DROP INDEX idx_profiles_external_id")
        conn.execute("UPDATE profiles SET external_id='keep' WHERE id IN (?,?)", (pid, other))
    assert db._inspect_db_state(config.DB_PATH) == "needs_repair"
    db.init_db()
    assert db.db_health_status()["external_id_conflicts"] == [{"external_id": "keep", "count": 2}]
    with db.session() as conn:
        assert {r[0] for r in conn.execute("SELECT id FROM profiles WHERE external_id='keep'")} == {pid, other}
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE profiles SET external_id='keep' WHERE id=?", (third,))
        conn.execute("UPDATE profiles SET external_id='resolved' WHERE id=?", (other,))
    db.init_db()
    assert db.db_health_status()["external_id_conflicts"] == []
    with db.session() as conn:
        assert db._external_index_ok(conn)
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'guard_profile_ext_%'").fetchone()


def test_repair_needs_restore_point_even_on_current_schema(window, monkeypatch):
    with db.session() as conn:
        conn.execute("DROP INDEX idx_profiles_external_id")
    orig_connect = sqlite3.connect

    def fail_backup(name, *args, **kwargs):
        if str(name).endswith(".tmp"):
            raise sqlite3.OperationalError("simulated read-only destination")
        return orig_connect(name, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(db.sqlite3, "connect", fail_backup)
        with pytest.raises(db.DatabaseBackupError):
            db.init_db()
    assert db._inspect_db_state(config.DB_PATH) == "needs_repair"
    db.init_db()
    assert db._inspect_db_state(config.DB_PATH) == "up_to_date"


def test_lease_ownership_and_borrowed_steps(window):
    _, pid = window
    with governor.WindowLease(pid, "outer") as outer:
        with pytest.raises(governor.ProfileBusy):
            governor.acquire_lease(pid)
        with pytest.raises(governor.ProfileBusy):
            with governor.WindowLease(pid, "inner", parent_owner="other"):
                pytest.fail("must reject wrong owner")
        with governor.WindowLease(pid, "inner", parent_owner=outer.owner):
            assert not governor.release_lease(pid)
            assert not governor.release_lease(pid, reason="outer")
        assert governor.has_active_lease(pid)
    assert not governor.has_active_lease(pid)


def test_failed_launch_never_owns_window_or_advances_plan(window, monkeypatch):
    client, pid = window
    plan = social_ops.enroll_warmup_plan({"profile_id": pid})["plans"][0]
    monkeypatch.setattr(governor, "ensure_capacity_for_launch", lambda *a, **kw: None)
    sleep = Mock()
    monkeypatch.setattr(governor, "hibernate_profile", sleep)
    monkeypatch.setattr(launcher, "launch", Mock(side_effect=launcher.LaunchError("NO_BROWSER", "failed launch")))
    for _ in range(20):
        for path in (f"accounts/{pid}/inspect", f"warmup/{plan['id']}/advance"):
            response = client.post("/api/v1/social-ops/" + path, json={"auto_launch_slice": True})
            assert response.status_code == 409
            with governor.WindowLease(pid, "next"):
                pass
        with pytest.raises(launcher.LaunchError):
            _DirectSiteSession(swap_out_after=True).use_profile(pid)
        assert not governor.has_active_lease(pid)
    sleep.assert_not_called()
    with db.session() as conn:
        row = conn.execute("SELECT current_day,runs_completed,trust_score FROM social_warmup_plans WHERE id=?", (plan["id"],)).fetchone()
        assert all(row[k] == plan[k] for k in row.keys())


def test_open_session_requires_lease_and_does_not_hibernate(window, monkeypatch):
    client, pid = window
    plan = social_ops.enroll_warmup_plan({"profile_id": pid})["plans"][0]
    with db.session() as conn:
        conn.execute("INSERT INTO sessions (id,profile_id,state,started_at) VALUES('active',?,'running',?)", (pid, db.now()))
    for method in ("navigate", "scroll", "snapshot"):
        monkeypatch.setattr(cdp, method, Mock(return_value={}))
    hibernate = Mock()
    monkeypatch.setattr(governor, "hibernate_profile", hibernate)
    with governor.WindowLease(pid, "external"):
        for _ in range(20):
            for path in (f"accounts/{pid}/inspect", f"warmup/{plan['id']}/advance"):
                res = client.post("/api/v1/social-ops/" + path, json={"auto_launch_slice": True})
                assert res.status_code == 409 and res.json()["error"]["code"] == "PROFILE_BUSY"
        with pytest.raises(governor.ProfileBusy):
            _DirectSiteSession(swap_out_after=True).use_profile(pid)
    cdp.navigate.assert_not_called()
    cdp.snapshot.assert_not_called()
    cli = _DirectSiteSession(swap_out_after=True)
    cli.use_profile(pid)
    cli.close()
    cli.close()
    hibernate.assert_not_called()
    task = social_ops.create_calendar_task({"profile_id": pid, "task_type": "inspect", "title": "nested"})
    assert social_ops.execute_calendar_task(task["id"])["status"] == "completed"
    cdp.snapshot.assert_called_once()
    hibernate.assert_not_called()
