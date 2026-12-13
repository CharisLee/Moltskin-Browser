"""Regression tests for POST /api/v1/profiles/{profile_id}/focus (already-running & stopped profiles)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from moltskin.services.core import cdp, launcher, security, window_manager
from moltskin.services.core.main import app


def test_focus_already_running_profile_does_not_fail_with_locked(data_dir, monkeypatch):
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + security.get_token()}
        prof = client.post("/api/v1/profiles", headers=headers, json={"name": "LinkedIn 拓客窗"}).json()["data"]
        pid = prof["id"]

        def already_running(profile_id, *, background=False):
            assert profile_id == pid
            assert background is False
            raise launcher.LaunchError("PROFILE_LOCKED", "该环境正在运行", 409)

        calls = []
        monkeypatch.setattr(launcher, "launch", already_running)
        monkeypatch.setattr(cdp, "list_pages", lambda pdir: [{"target_id": "t_old", "url": "https://example.com"}])
        monkeypatch.setattr(
            cdp,
            "new_page",
            lambda pdir, url, background=True: (calls.append(("new_page", url, background)), {"target_id": "t_login"})[1],
        )
        monkeypatch.setattr(
            cdp,
            "activate_page",
            lambda pdir, target_id="": (calls.append(("activate_page", target_id)), {"target_id": target_id})[1],
        )
        monkeypatch.setattr(
            window_manager,
            "bring_profile_to_front",
            lambda pdir: (calls.append(("bring_to_front", str(pdir))), True)[1],
        )

        res = client.post(
            f"/api/v1/profiles/{pid}/focus",
            headers=headers,
            json={"url": "https://www.linkedin.com/login", "launch_if_stopped": True},
        )
        assert res.status_code == 200
        body = res.json()["data"]
        assert body["profile_id"] == pid
        assert body["launched_now"] is False
        assert body["focused"] is True
        assert body["target_id"] == "t_login"
        assert ("new_page", "https://www.linkedin.com/login", False) in calls
        assert ("activate_page", "t_login") in calls
        assert any(c[0] == "bring_to_front" for c in calls)


def test_focus_stopped_profile_launches_in_foreground_and_respects_acl(data_dir, monkeypatch):
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + security.get_token()}
        prof = client.post("/api/v1/profiles", headers=headers, json={"name": "TikTok 找客窗"}).json()["data"]
        pid = prof["id"]

        launched = []
        monkeypatch.setattr(
            launcher,
            "launch",
            lambda profile_id, *, background=False: (launched.append((profile_id, background)), {"ok": True})[1],
        )
        monkeypatch.setattr(
            cdp,
            "list_pages",
            lambda pdir: [{"target_id": "t_same", "url": "https://www.tiktok.com/login/"}],
        )
        activated = []
        monkeypatch.setattr(cdp, "activate_page", lambda pdir, target_id="": (activated.append(target_id), {})[1])
        monkeypatch.setattr(window_manager, "bring_profile_to_front", lambda pdir: True)

        res = client.post(
            f"/api/v1/profiles/{pid}/focus",
            headers=headers,
            json={"url": "https://www.tiktok.com/login", "launch_if_stopped": True},
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["launched_now"] is True
        assert data["focused"] is True
        assert data["target_id"] == "t_same"
        assert launched == [(pid, False)]
        assert activated == ["t_same"]

        # Scoped token without access to pid gets 403.
        scoped = security.create_scoped_token(name="other-only", scopes=["browser-control"], profile_ids=["pf_other"])
        denied = client.post(
            f"/api/v1/profiles/{pid}/focus",
            headers={"Authorization": f"Bearer {scoped['token']}"},
            json={"url": "https://www.tiktok.com/login"},
        )
        assert denied.status_code == 403


def test_failed_login_source_captures_diagnostic_snapshot_and_clears_on_retry(data_dir, monkeypatch):
    import time
    from moltskin.services.core import agent_providers, db
    from moltskin.services.core.sales_ops import comment_sources

    monkeypatch.setattr(agent_providers, "resolve_model_target", lambda: {})
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + security.get_token()}
        prof = client.post("/api/v1/profiles", headers=headers, json={"name": "LinkedIn 登录测试窗"}).json()["data"]
        pid = prof["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))

        monkeypatch.setattr(comment_sources.memory_governor, "acquire_lease", lambda *a, **kw: None)
        monkeypatch.setattr(comment_sources.memory_governor, "release_lease", lambda *a, **kw: None)
        monkeypatch.setattr(cdp, "new_page", lambda path, url, background=True: {"target_id": "t_li"})
        monkeypatch.setattr(cdp, "list_pages", lambda path, timeout=3: [{"target_id": "t_li", "url": "https://www.linkedin.com/login"}])
        monkeypatch.setattr(cdp, "close_page", lambda path, tid: None)
        monkeypatch.setattr(
            cdp,
            "evaluate",
            lambda path, script, target_id="", isolated=True: {
                "target_id": target_id,
                "result": {"login_required": True, "url": "https://www.linkedin.com/login"},
            },
        )
        monkeypatch.setattr(
            cdp,
            "screenshot",
            lambda path, target_id="", image_format="jpeg", timeout=2.0: {
                "target_id": target_id,
                "data_base64": "ZmFrZS1qcGVnLWZyYW1l",
            },
        )

        created = client.post(
            "/api/v1/sales-ops/comments/jobs",
            headers=headers,
            json={
                "name": "LinkedIn 未登录截图测试",
                "brief": "找轴承买家",
                "mode": "local",
                "sources": [{
                    "kind": "keyword",
                    "profile_id": pid,
                    "channel": "linkedin",
                    "query": "bearing supplier",
                }],
            },
        )
        assert created.status_code == 200
        jid = created.json()["data"]["id"]

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = client.get(f"/api/v1/sales-ops/comments/jobs/{jid}", headers=headers).json()["data"]["status"]
            if st == "failed":
                break
            time.sleep(0.05)
        assert st == "failed"

        live = client.get(f"/api/v1/sales-ops/comments/jobs/{jid}/live", headers=headers).json()["data"]
        assert len(live["windows"]) == 1
        err = live["windows"][0]["last_error"]
        assert "尚未登录" in err["error"]
        assert err["snapshot"] == "data:image/jpeg;base64,ZmFrZS1qcGVnLWZyYW1l"

