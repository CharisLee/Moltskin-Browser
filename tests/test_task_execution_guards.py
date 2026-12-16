"""Fail-closed dispatch and durable results. All external actions are simulated."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import (
    cdp, config, db, launcher, main, memory_governor as governor, scheduler, social_ops,
    social_publishers, task_state,
)
from moltskin.services.core.security import get_token
from moltskin.services.core.social_ops import calendar

SCHEDULES = "/api/v1/schedules"
CALENDAR = "/api/v1/social-ops/calendar"


@pytest.fixture
def env(data_dir, monkeypatch):
    db.init_db()
    client = TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"})
    pid = client.post("/api/v1/profiles", json={"name": "isolated"}).raise_for_status().json()["data"]["id"]
    clock = SimpleNamespace(time=time.time, sleep=lambda s: None)
    monkeypatch.setattr(scheduler, "time", clock)
    monkeypatch.setattr(calendar, "time", clock)
    monkeypatch.setattr(launcher, "launch", Mock(return_value={}))
    monkeypatch.setattr(governor, "ensure_capacity_for_launch", Mock())
    monkeypatch.setattr(calendar, "_capture_task_evidence_screenshot", Mock(return_value=""))
    monkeypatch.setattr(calendar, "dispatch_social_notification", Mock())
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    yield client, pid
    client.close()
    assert not governor.has_active_lease(pid)


def _schedule(env, label="first", **kwargs):
    client, pid = env
    payload = {
        "name": label, "action": "custom_flow", "mode": "once", "target_type": "ids", "target_ids": [pid],
        "task_config": {
            "run_at": (datetime.now().astimezone() - timedelta(seconds=5)).isoformat(),
            "custom_urls": [f"https://example.invalid/{label}"], "scroll_rounds": 0, "post_action": "keep",
        },
    }
    return client.post(SCHEDULES, json={**payload, **kwargs}).raise_for_status().json()["data"]


def _post(pid, title="test", minutes=1):
    return social_ops.create_calendar_task({
        "profile_id": pid, "title": title, "platform": "X", "jitter_minutes": 0, "swap_out_after": False,
        "scheduled_at": (datetime.now().astimezone() - timedelta(minutes=minutes)).isoformat(),
    })


def _published():
    return social_publishers.PublishResult(platform="X", studio_url="https://example.invalid", published=True)


def test_manual_and_automatic_claims_and_stale_queue(env, monkeypatch):
    client, pid = env
    entered, release = threading.Event(), threading.Event()
    calls = []

    def navigate(_directory, url, **kwargs):
        assert governor.has_active_lease(pid)
        calls.append(url)
        entered.set()
        assert release.wait(timeout=8)

    monkeypatch.setattr(cdp, "navigate", navigate)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(20):
            entered.clear()
            release.clear()
            first = _schedule(env)
            second = _schedule(env, "second")
            path = f"{SCHEDULES}/{first['id']}"
            other = f"{SCHEDULES}/{second['id']}"
            worker = pool.submit(scheduler._tick)
            try:
                assert entered.wait(timeout=8)
                assert client.post(path + "/run").status_code == 409
                assert client.delete(path).status_code == 409
                assert client.patch(path, json={"enabled": False}).status_code == 409
                assert client.patch(other, json={"enabled": False}).status_code == 200
                assert client.post(other + "/run?version=1").status_code == 409
                assert governor.has_active_lease(pid)
            finally:
                release.set()
            worker.result(timeout=8)
            assert len(calls) == i + 1
            assert calls[-1].endswith("/first")
            assert not governor.has_active_lease(pid)
            assert client.post(path + "/run?version=1").status_code == 409
            assert client.delete(path).status_code == 200
            assert client.delete(other).status_code == 200


def test_busy_window_preserves_once_and_first_interval_runs(env, monkeypatch):
    client, pid = env
    navigate = Mock()
    monkeypatch.setattr(cdp, "navigate", navigate)
    _schedule(env)
    with governor.WindowLease(pid, "foreign"):
        for _ in range(20):
            scheduler._tick()
            assert governor.has_active_lease(pid)
    assert not navigate.called
    row = client.get(SCHEDULES).json()["data"][0]
    assert row["enabled"] and not row["running"] and row["last_run_at"] is None
    assert row["last_result"]["reason"] == "profile_busy"
    scheduler._tick()
    scheduler._tick()
    assert navigate.call_count == 1
    interval = _schedule(env, mode="interval", interval_minutes=1)
    assert not scheduler._due(interval)
    with db.session() as conn:
        conn.execute("UPDATE schedules SET created_at=? WHERE id=?",
                     ((datetime.now().astimezone() - timedelta(minutes=2)).isoformat(), interval["id"]))
    scheduler._tick()
    scheduler._tick()
    assert navigate.call_count == 2


def test_schedule_launch_failure_restores_window_settings(env, monkeypatch):
    client, pid = env
    with db.session() as conn:
        conn.execute("UPDATE profiles SET headless=0,status='stopped' WHERE id=?", (pid,))
        conn.execute("CREATE TRIGGER persistent_setting BEFORE UPDATE OF headless ON profiles "
                     "BEGIN SELECT RAISE(ABORT, 'must not change headless'); END")
    monkeypatch.setattr(launcher, "launch", Mock(side_effect=RuntimeError("unavailable")))
    schedule = _schedule(env)
    response = client.post(f"{SCHEDULES}/{schedule['id']}/run").raise_for_status().json()["data"]
    assert response["failed"] == 1 and "unavailable" in response["errors"][0]
    assert launcher.launch.call_args.kwargs["temporary_headless"]
    with db.session() as conn:
        assert conn.execute("SELECT headless FROM profiles WHERE id=?", (pid,)).fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["ABORT,'simulated I/O'", "IGNORE"])
def test_post_sent_but_result_not_saved_is_never_automatically_retried(env, monkeypatch, fault):
    client, pid = env
    publish = Mock(return_value=_published())
    monkeypatch.setattr(social_publishers, "publish_to_platform", publish)
    with db.session() as conn:
        conn.execute(f"""
            CREATE TRIGGER fail_result BEFORE UPDATE ON ops_calendar_tasks
            WHEN OLD.status='running' AND NEW.status='completed'
            BEGIN SELECT RAISE({fault}); END
        """)
    for i in range(10):
        task = _post(pid, f"post-{i}")
        path = f"{CALENDAR}/{task['id']}"
        result = client.post(path + "/run").raise_for_status().json()["data"]
        assert result["review_required"] and result["status"] == "pending_approval"
        current = next(t for t in social_ops.list_calendar_tasks() if t["id"] == task["id"])
        assert current["attention_kind"] == "post_review"
        assert client.post(path + "/run").status_code == 409
        assert client.patch(path, json={"status": "scheduled"}).status_code == 409
        assert client.delete(path).status_code == 409
        assert client.post(path + "/review", json={"published": False, "version": 1}).status_code == 409
        assert client.post(path + "/review", json={"published": "no", "version": current["version"]}).status_code == 422
        seen = bool(i % 2)
        payload = {"version": current["version"], "published": seen}
        reviewed = client.post(path + "/review", json=payload).raise_for_status().json()["data"]
        assert reviewed["status"] == ("completed" if seen else "draft")
        assert client.post(path + "/review", json=payload).status_code == 409
        if seen:
            assert client.post(path + "/run").status_code == 409
        assert social_ops.tick_due_timeslice_tasks() == 0
        assert publish.call_count == i + 1
    assert not calendar.dispatch_social_notification.called


def test_running_guard_and_double_write_failure_restore_review(env, monkeypatch):
    client, pid = env
    task = _post(pid)
    path = f"{CALENDAR}/{task['id']}"
    entered, release = threading.Event(), threading.Event()

    def publish(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=8)
        return _published()

    monkeypatch.setattr(social_publishers, "publish_to_platform", publish)
    with db.session() as conn:
        conn.execute("""
            CREATE TRIGGER fail_all BEFORE UPDATE ON ops_calendar_tasks WHEN OLD.status='running'
            BEGIN SELECT RAISE(ABORT,'simulated disk outage'); END
        """)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(social_ops.execute_calendar_task, task["id"])
        try:
            assert entered.wait(timeout=8)
            assert client.patch(path, json={"title": "other"}).status_code == 409
            assert client.delete(path).status_code == 409
            task_state.recover_interrupted()
            assert social_ops.list_calendar_tasks()[0]["status"] == "running"
        finally:
            release.set()
        assert worker.result(timeout=8)["review_required"]
    marker, = (config.DATA_DIR / "pending-post-reviews").glob("*.json")
    assert client.post(path + "/run").status_code == 409
    with db.session() as conn:
        conn.execute("DROP TRIGGER fail_all")
    attention = social_ops.list_social_notifications()["attention_tasks"]
    assert len(attention) == 1 and attention[0]["review_required"]
    assert not marker.exists()
    assert client.post(path + "/run").status_code == 409


def test_interrupted_run_recovery_skips_live_owners(env):
    client, pid = env
    current = _schedule(env)
    stale = _schedule(env)
    _post(pid)
    with db.session() as conn:
        conn.execute("UPDATE schedules SET run_owner=? WHERE id=?", (os.getpid(), current["id"]))
        conn.execute("UPDATE schedules SET run_owner=-1 WHERE id=?", (stale["id"],))
        conn.execute("UPDATE ops_calendar_tasks SET status='running',run_owner=0")
    task_state.recover_interrupted()
    task_state.recover_interrupted()
    rows = {t["id"]: t for t in client.get(SCHEDULES).json()["data"]}
    assert rows[current["id"]]["running"]
    assert not rows[stale["id"]]["running"] and not rows[stale["id"]]["enabled"]
    assert social_ops.list_calendar_tasks()[0]["review_required"]


def test_dispatch_continues_past_a_page_of_busy_windows(env, monkeypatch):
    _, pid = env
    for i in range(65):
        _post(pid, f"busy-{i}", 2)
    free = _post(None)
    submitted = []
    monkeypatch.setattr(calendar._slice_executor, "submit", lambda fn, tid: submitted.append(tid))
    with governor.WindowLease(pid, "held"):
        assert social_ops.tick_due_timeslice_tasks() == 1
    assert submitted == [free["id"]]


def test_uncertain_submission_and_notification_failure_are_distinct(env, monkeypatch):
    _, pid = env
    uncertain = _post(pid)
    monkeypatch.setattr(social_publishers, "publish_to_platform", Mock(side_effect=TimeoutError()))
    assert social_ops.execute_calendar_task(uncertain["id"])["review_required"]
    task = _post(pid)
    monkeypatch.setattr(social_publishers, "publish_to_platform", Mock(return_value=_published()))
    monkeypatch.setattr(calendar, "dispatch_social_notification", Mock(side_effect=OSError("notification failed")))
    assert social_ops.execute_calendar_task(task["id"])["status"] == "completed"
    assert next(t for t in social_ops.list_calendar_tasks() if t["id"] == task["id"])["status"] == "completed"

@pytest.mark.parametrize("failure_at", ["click", "text_confirmation", "after_click", "write_back"])
def test_lost_button_acknowledgement_never_retries_alternate_button(env, monkeypatch, failure_at):
    client, pid = env
    task = _post(pid)
    path = f"{CALENDAR}/{task['id']}"
    monkeypatch.setattr(social_publishers, "time", SimpleNamespace(time=time.time, sleep=lambda _: None))
    monkeypatch.setattr(social_publishers, "_check_login_required", lambda _: False)
    monkeypatch.setattr(social_publishers, "_fill_first", Mock(return_value=True))
    monkeypatch.setattr(social_publishers, "_is_selector_enabled", Mock(return_value=failure_at != "text_confirmation"))
    monkeypatch.setattr(cdp, "navigate", Mock())
    clicks = Mock(side_effect=TimeoutError("no reply") if failure_at == "click" else None)
    evals = Mock(side_effect=TimeoutError("disconnected"))
    monkeypatch.setattr(cdp, "click", clicks)
    monkeypatch.setattr(cdp, "evaluate", evals)
    if failure_at == "write_back":
        monkeypatch.setattr(social_publishers, "_detect_post_publish_blocker", lambda _: (False, "unclear"))
        with db.session() as conn:
            conn.execute("""
                CREATE TRIGGER lost_status BEFORE UPDATE ON ops_calendar_tasks
                WHEN OLD.status='running' AND NEW.status='pending_approval' AND NEW.review_required=0
                BEGIN SELECT RAISE(IGNORE); END
            """)
    result = client.post(path + "/run").raise_for_status().json()["data"]
    assert result["review_required"] and result["status"] == "pending_approval"
    assert client.post(path + "/run").status_code == 409
    assert clicks.call_count == (0 if failure_at == "text_confirmation" else 1)
    assert evals.call_count == (1 if failure_at in ("text_confirmation", "after_click") else 0)


def test_warmup_uses_exclusive_window_and_only_closes_its_own_session(env, monkeypatch):
    from moltskin.services.core import bookmarks_warmup, profile_helpers
    from moltskin.services.routers import social_suite

    client, pid = env
    path = f"/api/v1/profiles/{pid}/warmup"
    report = Mock(return_value={"visited_total": 2, "succeeded": 0})
    monkeypatch.setattr(bookmarks_warmup, "run_cookie_robot_on_directory", report)
    monkeypatch.setattr(social_suite, "_resolve_running_dir_if_alive", lambda _: None)
    monkeypatch.setattr(profile_helpers, "_running_chromium_dir", lambda _: config.profile_directory(pid))
    monkeypatch.setattr(launcher, "stop", Mock())
    launcher.launch.return_value = {"session_id": "temporary"}
    with governor.WindowLease(pid, "other"):
        assert client.post(path, json={}).status_code == 409
    launcher.launch.assert_not_called()
    failure = client.post(path, json={})
    assert failure.status_code == 409 and failure.json()["error"]["code"] == "WARMUP_FAILED"
    assert launcher.launch.call_args.kwargs["temporary_headless"]
    launcher.stop.assert_called_once_with("temporary")
    schedule = _schedule(env, action="warmup")
    assert client.post(f"{SCHEDULES}/{schedule['id']}/run").json()["data"]["failed"] == 1
    task = social_ops.create_calendar_task({"profile_id": pid, "task_type": "warmup", "title": "unsuccessful",
                                           "swap_out_after": False})
    assert social_ops.execute_calendar_task(task["id"])["status"] == "failed"
    with db.session() as conn:
        assert not conn.execute("SELECT cookie_robot_warmed_at FROM profiles WHERE id=?", (pid,)).fetchone()[0]
    monkeypatch.setattr(social_suite, "_resolve_running_dir_if_alive", lambda _: config.profile_directory(pid))
    report.return_value = {"visited_total": 2, "succeeded": 1}
    assert client.post(path, json={}).raise_for_status().json()["data"]["warmed_at"]
    launcher.stop.assert_called_once_with("temporary")
