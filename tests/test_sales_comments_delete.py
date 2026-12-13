"""Regression tests for deleting Lead Discovery jobs without losing customer table data."""
from __future__ import annotations

import threading
import time

from fastapi.testclient import TestClient

from moltskin.services.core import agent_providers, db, security
from moltskin.services.core.main import app
from moltskin.services.core.sales_ops import comment_jobs, comment_store, store as sales_store


def _wait_terminal(client, jid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/v1/sales-ops/comments/jobs/{jid}")
        assert res.status_code == 200
        data = res.json()["data"]
        if data["status"] != "running":
            return data
        time.sleep(0.05)
    raise AssertionError(f"job {jid} did not finish in time")


def test_delete_comment_job_preserves_leads_and_provenance(data_dir, monkeypatch):
    monkeypatch.setattr(agent_providers, "resolve_model_target", lambda: {})
    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer " + security.get_token()})
        create = client.post(
            "/api/v1/sales-ops/comments/jobs",
            json={
                "name": "皮鞋批发商",
                "brief": "找批发皮鞋的买家",
                "mode": "local",
                "sources": [{
                    "kind": "import",
                    "channel": "tiktok",
                    "title": "测试帖子",
                    "url": "https://www.tiktok.com/@shop/video/123",
                    "content": "@buyer1 | how much in usd for 50 pairs?\n@idle2 | nice video",
                }],
            },
        )
        assert create.status_code == 200
        jid = create.json()["data"]["id"]
        done = _wait_terminal(client, jid)
        assert done["status"] == "completed"
        assert done["summary"]["accepted"] == 1

        # Customer table should see the lead and its discovery job before delete.
        hub_before = sales_store.list_leads()
        assert hub_before["summary"]["total"] == 1
        assert any(j["id"] == jid for j in hub_before["discovery_jobs"])
        lead_before = hub_before["items"][0]
        assert lead_before["discovery_excerpt"]
        assert lead_before["discovery_post_url"] == "https://www.tiktok.com/@shop/video/123"

        # Delete the discovery task.
        deleted = client.delete(f"/api/v1/sales-ops/comments/jobs/{jid}")
        assert deleted.status_code == 200
        assert deleted.json()["data"] == {"id": jid, "deleted": True}

        # Job is gone from history and direct lookup returns 404.
        jobs = client.get("/api/v1/sales-ops/comments/jobs").json()["data"]["jobs"]
        assert all(j["id"] != jid for j in jobs)
        assert client.get(f"/api/v1/sales-ops/comments/jobs/{jid}").status_code == 404

        # Lead + structured provenance survive in customer table, while deleted job drops from filter dropdown.
        hub_after = sales_store.list_leads()
        assert hub_after["summary"]["total"] == 1
        assert all(j["id"] != jid for j in hub_after["discovery_jobs"])
        lead_after = hub_after["items"][0]
        assert lead_after["id"] == lead_before["id"]
        assert lead_after["discovery_excerpt"] == lead_before["discovery_excerpt"]
        assert lead_after["discovery_post_url"] == "https://www.tiktok.com/@shop/video/123"
        assert lead_after["discovery_job_id"] == ""

        # Sources, events, and ignored/unaccepted items were cascaded; only detached accepted item remains.
        with db.session() as conn:
            assert conn.execute("SELECT COUNT(*) FROM sales_comment_sources WHERE job_id=?", (jid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM sales_comment_events WHERE job_id=?", (jid,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM sales_comment_items WHERE job_id=?", (jid,)).fetchone()[0] == 0
            detached = conn.execute(
                "SELECT job_id, source_id, state, lead_id FROM sales_comment_items WHERE lead_id=?",
                (lead_after["id"],),
            ).fetchall()
            assert len(detached) == 1
            assert detached[0]["job_id"] is None
            assert detached[0]["source_id"] is None
            assert detached[0]["state"] == "accepted"

        # Re-importing the exact same buyer comment in a new task deduplicates against the preserved lead.
        again = client.post(
            "/api/v1/sales-ops/comments/jobs",
            json={
                "name": "皮鞋批发商-复测",
                "brief": "找批发皮鞋的买家",
                "mode": "local",
                "sources": [{
                    "kind": "import",
                    "channel": "tiktok",
                    "title": "测试帖子",
                    "url": "https://www.tiktok.com/@shop/video/123",
                    "content": "@buyer1 | how much in usd for 50 pairs?",
                }],
            },
        )
        assert again.status_code == 200
        _wait_terminal(client, again.json()["data"]["id"])
        assert sales_store.list_leads()["summary"]["total"] == 1


def test_delete_running_comment_job_stops_worker_and_cleans_up(data_dir, monkeypatch):
    monkeypatch.setattr(agent_providers, "resolve_model_target", lambda: {})
    started = threading.Event()

    def slow_work(job, source, stopped, release_window):
        started.set()
        for _ in range(100):
            if stopped():
                return "queued"
            time.sleep(0.02)
        return "completed"

    monkeypatch.setattr(comment_jobs, "_work", slow_work)

    with TestClient(app) as client:
        client.headers.update({"Authorization": "Bearer " + security.get_token()})
        create = client.post(
            "/api/v1/sales-ops/comments/jobs",
            json={
                "name": "运行中的任务",
                "brief": "找买家",
                "mode": "local",
                "sources": [{
                    "kind": "import",
                    "channel": "tiktok",
                    "title": "运行中来源",
                    "content": "@buyer2 | price?",
                }],
            },
        )
        assert create.status_code == 200
        jid = create.json()["data"]["id"]
        assert started.wait(timeout=3.0)

        deleted = client.delete(f"/api/v1/sales-ops/comments/jobs/{jid}")
        assert deleted.status_code == 200
        assert deleted.json()["data"]["deleted"] is True
        assert client.get(f"/api/v1/sales-ops/comments/jobs/{jid}").status_code == 404


def test_delete_comment_job_respects_scoped_token_acl(data_dir, monkeypatch):
    monkeypatch.setattr(agent_providers, "resolve_model_target", lambda: {})
    with TestClient(app) as client:
        admin_headers = {"Authorization": "Bearer " + security.get_token()}
        create = client.post(
            "/api/v1/sales-ops/comments/jobs",
            headers=admin_headers,
            json={
                "name": "管理员任务",
                "brief": "找买家",
                "mode": "local",
                "sources": [{
                    "kind": "import",
                    "channel": "tiktok",
                    "title": "导入",
                    "content": "@buyer3 | how much?",
                }],
            },
        )
        assert create.status_code == 200
        jid = create.json()["data"]["id"]
        client.headers.update(admin_headers)
        _wait_terminal(client, jid)

        scoped = security.create_scoped_token(name="sales-limited", scopes=["browser-control"], profile_ids=["pf_other"])
        scoped_headers = {"Authorization": f"Bearer {scoped['token']}"}
        denied = client.delete(f"/api/v1/sales-ops/comments/jobs/{jid}", headers=scoped_headers)
        assert denied.status_code == 403
        with db.session() as conn:
            assert comment_store.get_job(conn, jid)["id"] == jid
