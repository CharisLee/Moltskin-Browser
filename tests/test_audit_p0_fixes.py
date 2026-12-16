"""Regression and concurrency tests for the 2026-12-15 backend audit P0 fixes (MS-01 to MS-05)."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timedelta
import json
import sqlite3
import threading

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import (
    agent,
    config,
    db,
    launcher,
    main,
    memory_governor,
    secret_store,
    social_ops,
    social_publishers,
    team_sync,
)
from moltskin.services.core.security import get_token
from moltskin.services.core.social_ops import calendar as cal_mod, common as soc_common


@pytest.fixture
def api(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    if hasattr(secret_store, "_cached_key"):
        secret_store._cached_key = None
    db.init_db()
    with memory_governor._lock:
        memory_governor._active_leases.clear()
    with soc_common._task_lock:
        soc_common._running_task_ids.clear()
        soc_common._queued_task_ids.clear()
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        yield client
    with memory_governor._lock:
        memory_governor._active_leases.clear()
    with soc_common._task_lock:
        soc_common._running_task_ids.clear()
        soc_common._queued_task_ids.clear()


def _create_due_post(api: TestClient, profile_id: str, title: str, *, minutes_ago: int = 2) -> dict:
    sched = (datetime.now().astimezone() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M")
    return (
        api.post(
            "/api/v1/social-ops/calendar",
            json={
                "profile_id": profile_id,
                "platform": "X",
                "task_type": "post",
                "title": title,
                "content_body": f"body for {title}",
                "scheduled_at": sched,
                "jitter_minutes": 0,
                "swap_out_after": True,
            },
        )
        .raise_for_status()
        .json()["data"]
    )


def _stub_publish_env(monkeypatch, on_publish):
    monkeypatch.setattr(launcher, "launch", lambda *a, **kw: {"status": "running"})
    monkeypatch.setattr(cal_mod, "_capture_task_evidence_screenshot", lambda *a, **kw: "")
    monkeypatch.setattr(cal_mod, "dispatch_social_notification", lambda *a, **kw: None)
    monkeypatch.setattr(cal_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(memory_governor, "ensure_capacity_for_launch", lambda *a, **kw: None)

    def _fake_pub(*args, **kwargs):
        on_publish(kwargs.get("title", ""))
        return social_publishers.PublishResult(
            platform="X",
            studio_url="https://x.com/compose/post",
            publish_mode="auto",
            published=True,
        )

    monkeypatch.setattr(social_publishers, "publish_to_platform", _fake_pub)


# ---------------------------------------------------------------------------
# P0-1 (MS-01): Paused / rescheduled / deleted queued calendar tasks
# ---------------------------------------------------------------------------


def test_p0_1_queued_calendar_task_respects_pause_reschedule_and_delete(api, monkeypatch):
    prof = api.post("/api/v1/profiles", json={"name": "CalPauseProf"}).raise_for_status().json()["data"]
    published: list[str] = []
    _stub_publish_env(monkeypatch, published.append)
    monkeypatch.setattr(memory_governor, "hibernate_profile", lambda *a, **kw: None)

    queued: list[tuple] = []
    monkeypatch.setattr(cal_mod._slice_executor, "submit", lambda fn, tid: queued.append((fn, tid)))

    # 1. Enqueue while due, then emergency-pause (12 rounds) -> 0 published
    for i in range(12):
        queued.clear()
        task = _create_due_post(api, prof["id"], f"pause-{i}")
        assert social_ops.tick_due_timeslice_tasks() == 1
        assert len(queued) == 1
        social_ops.emergency_pause_scheduled_tasks(domain="social")
        fn, tid = queued[0]
        res = fn(tid)
        assert res["skipped"] is True
        assert res["status"] == "cancelled"
        assert res["reason"] == "status_changed"
    assert published == []

    # 2. Enqueue while due, then reschedule to tomorrow (12 rounds) -> 0 published
    tomorrow = (datetime.now().astimezone() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    for i in range(12):
        queued.clear()
        task = _create_due_post(api, prof["id"], f"resched-{i}")
        assert social_ops.tick_due_timeslice_tasks() == 1
        social_ops.update_calendar_task(task["id"], {"scheduled_at": tomorrow})
        fn, tid = queued[0]
        res = fn(tid)
        assert res["skipped"] is True
        assert res["status"] == "scheduled"
        # Clean up so next round's tick picks the new due task cleanly
        social_ops.delete_calendar_task(task["id"])
    assert published == []

    # 3. Enqueue while due, then delete -> skipped cleanly without raising KeyError
    queued.clear()
    deleted_task = _create_due_post(api, prof["id"], "deleted-0")
    assert social_ops.tick_due_timeslice_tasks() == 1
    social_ops.delete_calendar_task(deleted_task["id"])
    fn, tid = queued[0]
    res = fn(tid)
    assert res["skipped"] is True and res["reason"] == "deleted"
    assert published == []

    # 4. Duplicate queued copy of same (task, version) -> fires strictly once
    queued.clear()
    _create_due_post(api, prof["id"], "once-only")
    assert social_ops.tick_due_timeslice_tasks() == 1
    fn, tid = queued[0]
    r1 = fn(tid)
    r2 = fn(tid)
    assert r1["status"] == "completed"
    assert r2["skipped"] is True
    assert published == ["once-only"]

    # 5. Manual explicit retry/run on a paused task still runs and succeeds
    paused_manual = _create_due_post(api, prof["id"], "manual-override")
    social_ops.emergency_pause_scheduled_tasks(domain="social")
    r_man = social_ops.execute_calendar_task(paused_manual["id"])
    assert r_man["status"] == "completed"
    assert published[-1] == "manual-override"

    # 6. Manual run on missing task returns 404 via API (not silent 200)
    r_404 = api.post("/api/v1/social-ops/calendar/cal_missing_xyz/run")
    assert r_404.status_code == 404


# ---------------------------------------------------------------------------
# P0-2 (MS-02): Same-profile exclusive lease & owner-checked release
# ---------------------------------------------------------------------------


def test_p0_2_same_profile_calendar_tasks_are_mutually_exclusive_and_owner_safe(api, monkeypatch):
    p1 = api.post("/api/v1/profiles", json={"name": "LeaseP1"}).raise_for_status().json()["data"]
    p2 = api.post("/api/v1/profiles", json={"name": "LeaseP2"}).raise_for_status().json()["data"]

    active_lock = threading.Lock()
    active_count = 0
    max_concurrent = 0
    entered_titles: list[str] = []
    hibernated: list[str] = []
    release_gate = threading.Event()
    first_entered = threading.Event()

    def _on_publish(title: str):
        nonlocal active_count, max_concurrent
        with active_lock:
            active_count += 1
            max_concurrent = max(max_concurrent, active_count)
            entered_titles.append(title)
            if active_count == 1:
                first_entered.set()
        release_gate.wait(timeout=3.0)
        with active_lock:
            active_count -= 1

    _stub_publish_env(monkeypatch, _on_publish)
    monkeypatch.setattr(memory_governor, "hibernate_profile", lambda pid, **kw: hibernated.append(pid))

    # Same profile, two different tasks launched concurrently -> 0 overlap across 20 rounds
    overlaps = 0
    premature_lease_drops = 0
    for i in range(20):
        t_a = _create_due_post(api, p1["id"], f"same-a-{i}")
        t_b = _create_due_post(api, p1["id"], f"same-b-{i}")
        active_count = 0
        max_concurrent = 0
        entered_titles.clear()
        release_gate.clear()
        first_entered.clear()
        barrier = threading.Barrier(2)

        def _worker(tid: str):
            barrier.wait(timeout=5.0)
            return social_ops.execute_calendar_task(tid, scheduled_only=True)

        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(_worker, t_a["id"])
            fb = pool.submit(_worker, t_b["id"])
            assert first_entered.wait(timeout=5.0)
            # Wait for the losing worker to actually finish and return profile_busy
            # while the winner is still blocked inside _on_publish holding the lease.
            done, pending = wait_futures([fa, fb], timeout=5.0, return_when=FIRST_COMPLETED)
            assert len(done) == 1 and len(pending) == 1
            if not memory_governor.has_active_lease(p1["id"]):
                premature_lease_drops += 1
            release_gate.set()
            ra, rb = fa.result(timeout=5.0), fb.result(timeout=5.0)

        if max_concurrent > 1:
            overlaps += 1
        assert len(entered_titles) == 1
        statuses = {ra["status"], rb["status"]}
        assert statuses == {"completed", "scheduled"}
        assert (ra.get("reason") == "profile_busy") ^ (rb.get("reason") == "profile_busy")
        assert not memory_governor.has_active_lease(p1["id"])
        social_ops.delete_calendar_task(t_a["id"])
        social_ops.delete_calendar_task(t_b["id"])

    assert overlaps == 0
    assert premature_lease_drops == 0

    # Different profiles still run in parallel
    both_entered = threading.Barrier(2)
    release_gate.clear()
    max_concurrent = 0
    active_count = 0

    def _on_pub_parallel(title: str):
        nonlocal active_count, max_concurrent
        with active_lock:
            active_count += 1
            max_concurrent = max(max_concurrent, active_count)
        both_entered.wait(timeout=5.0)
        with active_lock:
            active_count -= 1

    _stub_publish_env(monkeypatch, _on_pub_parallel)
    tp1 = _create_due_post(api, p1["id"], "par-1")
    tp2 = _create_due_post(api, p2["id"], "par-2")
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(social_ops.execute_calendar_task, tp1["id"])
        f2 = pool.submit(social_ops.execute_calendar_task, tp2["id"])
        assert f1.result(timeout=5.0)["status"] == "completed"
        assert f2.result(timeout=5.0)["status"] == "completed"
    assert max_concurrent == 2

    # Wrong owner cannot release an active lease
    assert memory_governor.try_acquire_lease(p1["id"], "timeslice:post", owner="owner-A") is True
    assert memory_governor.try_acquire_lease(p1["id"], "timeslice:post", owner="owner-B") is False
    assert memory_governor.release_lease(p1["id"], owner="owner-B") is False
    assert memory_governor.has_active_lease(p1["id"]) is True
    assert memory_governor.release_lease(p1["id"], owner="owner-A") is True
    assert memory_governor.has_active_lease(p1["id"]) is False


# ---------------------------------------------------------------------------
# P0-3 (MS-03): AI Agent cold-session hydration race & persist error visibility
# ---------------------------------------------------------------------------


def test_p0_3_agent_cold_session_hydration_returns_single_instance(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    orch = agent.AgentOrchestrator()

    for i in range(50):
        sid = f"ag_cold_{i:03d}"
        with db.session() as conn:
            conn.execute(
                "INSERT INTO agent_threads(id, title, title_custom, scope_profiles, messages_json, ui_events_json, created_at, updated_at) "
                "VALUES (?, ?, 0, '[]', ?, '[]', ?, ?)",
                (sid, f"Thread {i}", json.dumps([{"role": "user", "content": "hi"}]), db.now(), db.now()),
            )
        barrier = threading.Barrier(4)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(lambda: (barrier.wait(5.0), orch.get_or_create_session(sid))[1]) for _ in range(4)]
            objs = [f.result(timeout=5.0) for f in futs]
        assert len({id(o) for o in objs}) == 1
        assert len({id(o.turn_lock) for o in objs}) == 1
        orch.drop_cached_session(sid)

    # New session ID race also yields one canonical object
    barrier = threading.Barrier(4)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(lambda: (barrier.wait(5.0), orch.get_or_create_session("ag_brand_new"))[1]) for _ in range(4)]
        objs = [f.result(timeout=5.0) for f in futs]
    assert len({id(o) for o in objs}) == 1

    # Persistence failure is recorded visibly instead of silently swallowed
    sess = objs[0]
    sess.messages.append({"role": "user", "content": "persist me"})

    def _boom():
        raise sqlite3.OperationalError("disk I/O error")

    logged_errors: list[tuple] = []
    monkeypatch.setattr(db, "session", _boom)
    monkeypatch.setattr(db, "log", lambda event, *a, **kw: logged_errors.append((event, a, kw)))
    ok = orch._persist_session(sess)
    assert ok is False
    assert "disk I/O error" in sess.last_persist_error
    assert any(ev[0] == "agent.persist_failed" for ev in logged_errors)


# ---------------------------------------------------------------------------
# P0-4 (MS-04): Team sync cross-OS confirmation respected in sync_all
# ---------------------------------------------------------------------------


def test_p0_4_team_sync_all_respects_cross_os_confirmation(api, tmp_path, monkeypatch):
    shared_dir = tmp_path / "team_shared"
    shared_dir.mkdir()
    other_os = "windows" if team_sync.host_platform.family != "windows" else "macos"

    prof = (
        api.post("/api/v1/profiles", json={"name": "CrossOsWin"})
        .raise_for_status()
        .json()["data"]
    )
    pid = prof["id"]

    api.put(
        "/api/v1/sync/config",
        json={
            "enabled": True,
            "provider": "local",
            "member_name": "RemoteMember",
            "prefix": "p04",
            "local_dir": str(shared_dir),
            "passphrase": "SyncSecret2026!",
            "warn_cross_os": True,
        },
    ).raise_for_status()

    # Push profile from simulated remote OS, then remove it locally
    monkeypatch.setattr(team_sync.host_platform, "family", other_os)
    api.post(f"/api/v1/sync/profiles/{pid}/push", json={}).raise_for_status()
    api.delete(f"/api/v1/profiles/{pid}").raise_for_status()
    with db.session() as conn:
        conn.execute("DELETE FROM trashed_profiles WHERE id=?", (pid,))
        conn.execute("DELETE FROM profile_sync_state WHERE profile_id=?", (pid,))

    # Switch back to local host OS
    local_os = "macos" if other_os == "windows" else "windows"
    monkeypatch.setattr(team_sync.host_platform, "family", local_os)

    # 1. warn_cross_os=True + omitted allow_cross_os -> blocked (pending list, NOT written)
    res_omit = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert res_omit["pulled"] == 0
    assert len(res_omit["cross_os_pending"]) == 1
    assert res_omit["cross_os_pending"][0]["profile_id"] == pid
    assert res_omit["cross_os_pending"][0]["origin_os"] == other_os
    assert api.get(f"/api/v1/profiles/{pid}").status_code == 404

    # 2. warn_cross_os=True + explicit allow_cross_os=False -> still blocked
    res_deny = api.post("/api/v1/sync/now", json={"allow_cross_os": False}).raise_for_status().json()["data"]
    assert res_deny["pulled"] == 0
    assert len(res_deny["cross_os_pending"]) == 1
    assert api.get(f"/api/v1/profiles/{pid}").status_code == 404

    # 3. Single pull with allow_cross_os=False still returns 409 CROSS_OS_MISMATCH
    r_single = api.post(f"/api/v1/sync/profiles/{pid}/pull", json={"allow_cross_os": False})
    assert r_single.status_code == 409

    # 4. warn_cross_os=True + explicit allow_cross_os=True -> pulls cleanly
    res_allow = api.post("/api/v1/sync/now", json={"allow_cross_os": True}).raise_for_status().json()["data"]
    assert res_allow["pulled"] == 1
    assert res_allow["cross_os_pending"] == []
    assert api.get(f"/api/v1/profiles/{pid}").status_code == 200

    # 5. warn_cross_os=False + omitted allow_cross_os -> pulls cleanly without prompt
    api.delete(f"/api/v1/profiles/{pid}").raise_for_status()
    with db.session() as conn:
        conn.execute("DELETE FROM trashed_profiles WHERE id=?", (pid,))
        conn.execute("DELETE FROM profile_sync_state WHERE profile_id=?", (pid,))
    api.put("/api/v1/sync/config", json={"warn_cross_os": False}).raise_for_status()
    res_no_warn = api.post("/api/v1/sync/now", json={}).raise_for_status().json()["data"]
    assert res_no_warn["pulled"] == 1
    assert res_no_warn["cross_os_pending"] == []


# ---------------------------------------------------------------------------
# P0-5 (MS-05): DB migration requires verified backup before modifying schema
# ---------------------------------------------------------------------------


def test_p0_5_db_migration_aborts_when_backup_fails(data_dir, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")

    # 1. Fresh DB initializes cleanly without needing an existing backup
    assert db._inspect_db_state(config.DB_PATH) == "new"
    db.init_db()
    assert db._inspect_db_state(config.DB_PATH) == "up_to_date"

    # 2. Up-to-date DB: simulate backup failure -> does not crash normal startup, no migration runs
    orig_connect = sqlite3.connect

    def _fail_tmp_backup(target, *args, **kwargs):
        if ".pre-migrate." in str(target) and str(target).endswith(".tmp"):
            raise sqlite3.OperationalError("unable to open database file (disk full)")
        return orig_connect(target, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(db.sqlite3, "connect", _fail_tmp_backup)
        mp.setattr(db, "_migrate", lambda _c: (_ for _ in ()).throw(AssertionError("should not migrate up-to-date DB")))
        db.init_db()

    # 3. Old-version DB needing migration (missing ops_calendar_tasks.version & no signature)
    old_db = config.DB_PATH
    for p in old_db.parent.glob("moltskin.db*"):
        p.unlink()
    conn = sqlite3.connect(str(old_db))
    conn.execute("CREATE TABLE legacy_marker (id INTEGER PRIMARY KEY, note TEXT)")
    conn.execute("INSERT INTO legacy_marker(note) VALUES ('keep-me')")
    conn.commit()
    conn.close()
    before_bytes = old_db.read_bytes()

    assert db._inspect_db_state(old_db) == "needs_migration"
    with monkeypatch.context() as mp:
        mp.setattr(db.sqlite3, "connect", _fail_tmp_backup)
        with pytest.raises(db.DatabaseBackupError):
            db.init_db()

    # Zero backups created AND original DB untouched byte-for-byte
    assert list(old_db.parent.glob("moltskin.db.pre-migrate.*")) == []
    assert old_db.read_bytes() == before_bytes

    # 4. Once backup succeeds, migration proceeds and creates a verified restore point
    db.init_db()
    rotated = list(old_db.parent.glob("moltskin.db.pre-migrate.*.bak"))
    assert len(rotated) == 1
    assert db.check_db_integrity(rotated[0], quick=True, allow_empty=False)[0] is True
    assert db._inspect_db_state(old_db) == "up_to_date"
    with db.session() as c2:
        assert c2.execute("SELECT note FROM legacy_marker").fetchone()["note"] == "keep-me"
        cal_cols = {r["name"] for r in c2.execute("PRAGMA table_info(ops_calendar_tasks)")}
        assert "version" in cal_cols

    # 5. Corrupt DB still raises DatabaseCorruptionError (not DatabaseBackupError)
    old_db.write_bytes(b"NOT A SQLITE DATABASE" * 100)
    with pytest.raises(db.DatabaseCorruptionError):
        db.init_db()
