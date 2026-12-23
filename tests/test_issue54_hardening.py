"""Regression tests for GitHub Issue #54:
1. Email OAuth token exchange & inbox fetch route through the profile's bound proxy (fail-closed).
2. Vault credential & mailbox sync deduplicates by (profile_id, platform, username).
3. Scheduler retries transiently busy profiles within a wave without re-running completed ones.
4. Stale run_owner / owner_pid recovery guards against OS PID reuse by unrelated processes.
5. Cross-process file lock serializes db.init_db() migrations.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import httpx
import pytest

from moltskin.services.core import (
    cdp,
    config,
    db,
    email_oauth,
    launcher,
    main,
    memory_governor as governor,
    proxy_checker,
    scheduler,
    secret_store,
    social_ops,
    task_state,
    vault,
)
from moltskin.services.core.security import get_token

FAKE_CID = "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
FAKE_TOKEN = "M.C521_BAY.0.U.MsaArtifacts.-" + ("AbCd1234._!*" * 8)


def _master_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {get_token()}"}


# ---------------------------------------------------------------------------
# 1. Email OAuth routes through profile's bound proxy (fail-closed)
# ---------------------------------------------------------------------------


def test_issue54_email_oauth_routes_through_profile_proxy_and_fails_closed(data_dir: Path, monkeypatch):
    db.init_db()
    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers=_master_headers()) as client:
        px = client.post(
            "/api/v1/proxies",
            json={
                "name": "US Resi",
                "protocol": "socks5",
                "host": "198.51.100.10",
                "port": 1080,
                "username": "u1",
                "password": "p1",
            },
        ).raise_for_status().json()["data"]
        prof = client.post(
            "/api/v1/profiles",
            json={"name": "Proxy Mail Profile", "proxy_id": px["id"]},
        ).raise_for_status().json()["data"]
        pid = prof["id"]

        client.put(
            f"/api/v1/profiles/{pid}/email-oauth",
            json={"email": "demo@hotmail.com", "client_id": FAKE_CID, "refresh_token": FAKE_TOKEN},
        ).raise_for_status()

        resolved = email_oauth.resolve_profile_proxy_url(pid)
        assert resolved == "socks5://u1:p1@198.51.100.10:1080"

        seen_proxies: list[str] = []
        seen_trust_env: list[bool] = []
        seen_urls: list[str] = []

        @contextmanager
        def fake_routed(url: str | None):
            seen_proxies.append(str(url))
            yield "http://127.0.0.1:54321"

        class _FakeHttpxClient:
            def __init__(self, *, proxy=None, trust_env=True, **_kw):
                seen_proxies.append(f"client:{proxy}")
                seen_trust_env.append(bool(trust_env))

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def request(self, method, url, content=None, headers=None):
                seen_urls.append(f"{method} {url}")
                if "oauth2/v2.0/token" in url:
                    body = json.dumps({"access_token": "tok_via_proxy"}).encode("utf-8")
                else:
                    body = json.dumps({
                        "value": [{
                            "id": "m1",
                            "subject": "Your code is 654321",
                            "bodyPreview": "654321",
                            "body": {"contentType": "text", "content": "654321"},
                            "isRead": False,
                            "receivedDateTime": "2026-12-23T12:00:00Z",
                            "from": {"emailAddress": {"address": "noreply@example.com"}},
                        }]
                    }).encode("utf-8")
                return httpx.Response(200, content=body)

        monkeypatch.setattr(proxy_checker, "routed_proxy_url", fake_routed)
        monkeypatch.setattr(email_oauth.httpx, "Client", _FakeHttpxClient)
        monkeypatch.setattr(
            email_oauth.urlrequest,
            "urlopen",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("Bound-proxy profile must NOT call direct urlopen!")),
        )

        res = client.post(f"/api/v1/profiles/{pid}/email-oauth/test", json={}).raise_for_status().json()["data"]
        assert res["ok"] is True
        assert res["via_proxy"] is True
        assert res["checked_messages"] == 1
        assert all(t is False for t in seen_trust_env)
        assert "socks5://u1:p1@198.51.100.10:1080" in seen_proxies
        assert "client:http://127.0.0.1:54321" in seen_proxies
        assert len(seen_urls) == 2

        # Fail closed when bound proxy is unreachable (never falls back to direct urlopen)
        class _FailingHttpxClient(_FakeHttpxClient):
            def request(self, method, url, content=None, headers=None):
                raise httpx.ConnectError("proxy unreachable")

        monkeypatch.setattr(email_oauth.httpx, "Client", _FailingHttpxClient)
        fail_res = client.post(f"/api/v1/profiles/{pid}/email-oauth/test", json={})
        assert fail_res.status_code == 502
        assert "未回退直连" in fail_res.json()["error"]["message"]


# ---------------------------------------------------------------------------
# 2. Vault deduplication on repeated mailbox / account sync
# ---------------------------------------------------------------------------


def test_issue54_vault_upsert_deduplicates_mailbox_and_preserves_distinct_platforms(data_dir: Path):
    db.init_db()
    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers=_master_headers()) as client:
        pid = client.post("/api/v1/profiles", json={"name": "Dedup Win"}).raise_for_status().json()["data"]["id"]

        with db.session() as conn:
            id1, created1 = vault.upsert_vault_item(
                conn,
                profile_id=pid,
                platform="outlook",
                username="Demo.User@hotmail.com",
                title="Outlook · Demo.User@hotmail.com",
                site_url="https://outlook.live.com/mail/",
                password_enc=secret_store.encrypt("OldMailPass1") or "",
                notes="v1",
            )
            # Re-importing same mailbox with different case & updated password updates in place
            id2, created2 = vault.upsert_vault_item(
                conn,
                profile_id=pid,
                platform="email",
                username="demo.user@hotmail.com",
                title="Outlook · demo.user@hotmail.com",
                site_url="https://outlook.live.com/mail/",
                password_enc=secret_store.encrypt("NewMailPass2") or "",
                notes="v2",
            )
            # Same username on a distinct social platform (tiktok) stays separate
            id3, created3 = vault.upsert_vault_item(
                conn,
                profile_id=pid,
                platform="tiktok",
                username="demo.user@hotmail.com",
                title="TikTok · demo.user@hotmail.com",
                password_enc=secret_store.encrypt("TikTokPass1") or "",
            )
            # Re-importing the same tiktok account also deduplicates
            id4, created4 = vault.upsert_vault_item(
                conn,
                profile_id=pid,
                platform="tiktok",
                username="DEMO.USER@HOTMAIL.COM",
                title="TikTok · updated",
                password_enc=secret_store.encrypt("TikTokPass2") or "",
            )

        assert created1 is True
        assert created2 is False and id2 == id1
        assert created3 is True and id3 != id1
        assert created4 is False and id4 == id3

        items = client.get(f"/api/v1/vault?profile_id={pid}").raise_for_status().json()["data"]
        assert len(items) == 2
        revealed_mail = client.post(f"/api/v1/vault/{id1}/reveal").raise_for_status().json()["data"]
        assert revealed_mail["password"] == "NewMailPass2"
        revealed_tt = client.post(f"/api/v1/vault/{id3}/reveal").raise_for_status().json()["data"]
        assert revealed_tt["password"] == "TikTokPass2"


# ---------------------------------------------------------------------------
# 3. Scheduler partial-busy retry without re-running completed profiles
# ---------------------------------------------------------------------------


def test_issue54_scheduler_retries_transient_busy_profiles_without_rerunning_completed(data_dir: Path, monkeypatch):
    db.init_db()
    clock = SimpleNamespace(time=time.time, sleep=lambda _s: None)
    monkeypatch.setattr(scheduler, "time", clock)
    monkeypatch.setattr(launcher, "launch", Mock(return_value={}))
    monkeypatch.setattr(governor, "ensure_capacity_for_launch", Mock())

    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers=_master_headers()) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "BusyFirst"}).raise_for_status().json()["data"]["id"]
        p2 = client.post("/api/v1/profiles", json={"name": "FreeSecond"}).raise_for_status().json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='running' WHERE id IN (?,?)", (p1, p2))

        sch = client.post(
            "/api/v1/schedules",
            json={
                "name": "PartialBusyWave",
                "action": "custom_flow",
                "mode": "once",
                "target_type": "ids",
                "target_ids": [p1, p2],
                "task_config": {
                    "run_at": (datetime.now().astimezone() - timedelta(seconds=5)).isoformat(),
                    "custom_urls": ["https://example.invalid/ping"],
                    "scroll_rounds": 0,
                    "post_action": "keep",
                },
            },
        ).raise_for_status().json()["data"]

        # Hold the FIRST resolved profile with a foreign lease until the second runs,
        # forcing pass 1 to encounter ProfileBusy and the retry round to complete it.
        ordered = scheduler.resolve_profiles(sch)
        first_id, first_name = ordered[0]["id"], ordered[0]["name"]
        second_id = ordered[1]["id"]

        first_lease = governor.acquire_lease(first_id, "transient-holder")
        ran_dirs: list[str] = []

        def fake_navigate(directory, _url, **_kw):
            ran_dirs.append(Path(directory).name)
            if Path(directory).name == second_id:
                governor.release_lease(first_id, owner=first_lease)

        monkeypatch.setattr(cdp, "navigate", fake_navigate)
        try:
            res = client.post(f"/api/v1/schedules/{sch['id']}/run").raise_for_status().json()["data"]
        finally:
            governor.release_lease(first_id, owner=first_lease)

        assert res["ok"] == 2
        assert res["failed"] == 0
        assert res.get("retried_busy_ok") == 1
        assert "busy" not in res
        # second_id ran in pass 1, then first_id ran on retry; second_id was NEVER executed twice!
        assert ran_dirs == [second_id, first_id]

        # When first_id stays permanently busy while second_id succeeds, first_id is reported in busy_profiles
        sch2 = client.post(
            "/api/v1/schedules",
            json={
                "name": "PersistentBusyWave",
                "action": "custom_flow",
                "mode": "daily",
                "target_type": "ids",
                "target_ids": [p1, p2],
                "task_config": {
                    "custom_urls": ["https://example.invalid/ping2"],
                    "scroll_rounds": 0,
                    "post_action": "keep",
                },
            },
        ).raise_for_status().json()["data"]
        ran_dirs.clear()
        with governor.WindowLease(first_id, "stuck-holder"):
            res2 = client.post(f"/api/v1/schedules/{sch2['id']}/run").raise_for_status().json()["data"]
        assert res2["ok"] == 1
        assert res2["busy"] == 1
        assert res2["busy_profiles"] == [{"id": first_id, "name": first_name}]
        assert first_name in res2["summary"]
        assert ran_dirs == [second_id]


# ---------------------------------------------------------------------------
# 4. PID reuse guard prevents wedged schedules / calendar tasks / sessions
# ---------------------------------------------------------------------------


def test_issue54_pid_reuse_by_unrelated_process_does_not_wedge_recovery(builtin_plugins, monkeypatch):
    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers=_master_headers()) as client:
        pid = client.post("/api/v1/profiles", json={"name": "PID Reuse Profile"}).raise_for_status().json()["data"]["id"]
        sch_recycled = client.post(
            "/api/v1/schedules",
            json={"name": "RecycledPID", "action": "launch", "mode": "daily", "target_type": "ids", "target_ids": [pid]},
        ).raise_for_status().json()["data"]
        sch_real_moltskin = client.post(
            "/api/v1/schedules",
            json={"name": "RealMoltskinPID", "action": "launch", "mode": "daily", "target_type": "ids", "target_ids": [pid]},
        ).raise_for_status().json()["data"]
        cal = social_ops.create_calendar_task({
            "profile_id": pid,
            "title": "RecycledCal",
            "platform": "X",
            "scheduled_at": (datetime.now().astimezone() - timedelta(minutes=2)).isoformat(),
        })

        recycled_pid = 999991
        other_moltskin_pid = 999992

        with db.session() as conn:
            conn.execute("UPDATE schedules SET run_owner=? WHERE id=?", (recycled_pid, sch_recycled["id"]))
            conn.execute("UPDATE schedules SET run_owner=? WHERE id=?", (other_moltskin_pid, sch_real_moltskin["id"]))
            conn.execute(
                "UPDATE ops_calendar_tasks SET status='running', run_owner=? WHERE id=?",
                (recycled_pid, cal["id"]),
            )

        monkeypatch.setattr(
            task_state.host_platform,
            "pid_alive",
            lambda p: p in (recycled_pid, other_moltskin_pid, os.getpid()),
        )
        monkeypatch.setattr(
            task_state.host_platform,
            "process_command",
            lambda p: (
                "/Applications/WeChat.app/Contents/MacOS/WeChat"
                if p == recycled_pid
                else "/usr/local/bin/python -m moltskin.services.core.main"
                if p == other_moltskin_pid
                else None
            ),
        )

        assert task_state.is_moltskin_owner_alive(os.getpid()) is True
        assert task_state.is_moltskin_owner_alive(other_moltskin_pid) is True
        assert task_state.is_moltskin_owner_alive(recycled_pid) is False

        task_state.recover_interrupted()

        rows = {s["id"]: s for s in client.get("/api/v1/schedules").raise_for_status().json()["data"]}
        assert rows[sch_recycled["id"]]["running"] is False
        assert rows[sch_recycled["id"]]["enabled"] is False
        assert rows[sch_real_moltskin["id"]]["running"] is True

        cal_row = next(t for t in social_ops.list_calendar_tasks() if t["id"] == cal["id"])
        assert cal_row["review_required"] is True
        assert cal_row["status"] == "pending_approval"


# ---------------------------------------------------------------------------
# 5. Cross-process file lock serializes db.init_db()
# ---------------------------------------------------------------------------


def test_issue54_db_migration_lock_blocks_other_process_and_serializes_init(data_dir: Path):
    lock_path = config.DB_PATH.with_name(f"{config.DB_PATH.name}.init.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    # Spawn a separate process holding the OS-level exclusive lock on the same lock file
    if sys.platform != "win32":
        holder_code = (
            "import fcntl, sys; "
            "fh = open(sys.argv[1], 'a+b'); "
            "fcntl.flock(fh.fileno(), fcntl.LOCK_EX); "
            "print('LOCKED', flush=True); "
            "sys.stdin.readline(); "
            "fcntl.flock(fh.fileno(), fcntl.LOCK_UN)"
        )
    else:
        holder_code = (
            "import msvcrt, sys; "
            "fh = open(sys.argv[1], 'a+b'); "
            "fh.write(b'0'); fh.flush(); fh.seek(0); "
            "msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1); "
            "print('LOCKED', flush=True); "
            "sys.stdin.readline(); "
            "fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)"
        )

    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "LOCKED"
        with pytest.raises(TimeoutError):
            with db._db_migration_lock(config.DB_PATH, timeout_seconds=0.35):
                pytest.fail("Should not acquire DB migration lock while another process holds it")
    finally:
        if proc.stdin is not None:
            proc.stdin.write("release\n")
            proc.stdin.flush()
        proc.wait(timeout=5)

    # Once released, concurrent init_db() calls serialize cleanly without errors
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(db.init_db) for _ in range(4)]
        for f in futs:
            f.result(timeout=15)
    assert db._inspect_db_state(config.DB_PATH) == "up_to_date"
