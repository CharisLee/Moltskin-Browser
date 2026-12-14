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

