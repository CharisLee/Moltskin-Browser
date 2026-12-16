"""Tests for Global Smart Memory Pool (Idle Swap-Out & Time-Slice) and Social Operations Shell."""

from __future__ import annotations

import time
from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import db, launcher, main, memory_governor, social_ops
from moltskin.services.core.security import get_token


@pytest.fixture
def api(data_dir):
    db.init_db()
    with TestClient(
        main.app,
        headers={"Authorization": f"Bearer {get_token()}"},
        raise_server_exceptions=True,
    ) as client:
        yield client


def test_timeout_skips_automatic_hibernation_and_keeps_previous_tabs(api, monkeypatch, tmp_path):
    pid = api.post("/api/v1/profiles", json={"name": "Active"}).json()["data"]["id"]
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sessions(id,profile_id,state,started_at) VALUES ('test',?,'running',?)", (pid, db.now())
        )
        conn.execute("UPDATE profiles SET hibernated_tabs=? WHERE id=?", ('[{"url":"https://old.test/"}]', pid))

    def timeout(path, *, timeout):
        assert timeout == 1.8
        raise TimeoutError()

    monkeypatch.setattr(memory_governor.cdp, "list_pages", timeout)
    monkeypatch.setattr(launcher, "stop", lambda *args, **kwargs: pytest.fail("must keep window open"))
    with pytest.raises(launcher.LaunchError) as exc:
        memory_governor.hibernate_profile(pid, reason="idle_timeout")
    assert exc.value.code == "TAB_CAPTURE_FAILED"
    with db.session() as conn:
        row = conn.execute("SELECT hibernated_tabs, hibernated_at FROM profiles WHERE id=?", (pid,)).fetchone()
    assert "old.test" in row["hibernated_tabs"]
    assert row["hibernated_at"] is None
    monkeypatch.setattr(memory_governor.cdp, "list_pages", lambda *args, **kwargs: [])
    assert memory_governor.capture_open_tabs(tmp_path) == []


@pytest.mark.parametrize("transient_failure", [False, True])
def test_hibernate_snapshot_retries_only_on_failure(monkeypatch, tmp_path, transient_failure):
    attempts = []
    writes = []

    def snapshot(path):
        attempts.append(path)
        if transient_failure and len(attempts) == 1:
            raise TimeoutError
        return [{"expires": -1}, {"expires": 2000000000}]

    monkeypatch.setattr(launcher.cdp, "export_live_cookies", snapshot)
    monkeypatch.setattr(launcher.cookie_store, "save_portable_chromium_cookies", lambda path, batch: writes.append(batch))
    launcher._save_portable_snapshot(tmp_path, retry=True)
    assert attempts == [tmp_path] * (2 if transient_failure else 1)
    assert writes == [[{"expires": 2000000000}]]


def test_restart_during_hibernation_does_not_close_new_session(api, monkeypatch):
    pid = api.post("/api/v1/profiles", json={"name": "Restarted"}).json()["data"]["id"]
    with db.session() as conn:
        conn.execute("INSERT INTO sessions(id,profile_id,state,started_at) VALUES ('old',?,'running',?)", (pid, db.now()))
        conn.execute("UPDATE profiles SET status='running', last_session_id='old' WHERE id=?", (pid,))

    def restart(path):
        with db.session() as conn:
            conn.execute("UPDATE sessions SET state='stopped' WHERE id='old'")
            conn.execute("INSERT INTO sessions(id,profile_id,state,started_at) VALUES ('new',?,'running',?)", (pid, db.now()))
            conn.execute("UPDATE profiles SET last_session_id='new' WHERE id=?", (pid,))
        return [{"url": "https://old.test/"}]

    monkeypatch.setattr(memory_governor, "capture_open_tabs", restart)
    with pytest.raises(launcher.LaunchError) as exc:
        memory_governor.hibernate_profile(pid)
    assert exc.value.code == "SESSION_CHANGED"
    with db.session() as conn:
        assert conn.execute("SELECT state FROM sessions WHERE id='new'").fetchone()[0] == "running"
        assert conn.execute("SELECT hibernated_at FROM profiles WHERE id=?", (pid,)).fetchone()[0] is None


def test_memory_pool_pin_hibernate_and_lru_eviction(api, monkeypatch):
    p1 = api.post("/api/v1/profiles", json={"name": "Win-1-Main", "social_platform": "TikTok"}).json()["data"]
    p2 = api.post("/api/v1/profiles", json={"name": "Win-2-Idle", "social_platform": "X"}).json()["data"]
    p3 = api.post("/api/v1/profiles", json={"name": "Win-3-Incoming", "social_platform": "Instagram"}).json()["data"]

    # Simulate p1 and p2 actively running
    now_iso = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES (?, ?, ?, 'running', ?)",
            ("ss_mock_1", p1["id"], 999901, now_iso),
        )
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES (?, ?, ?, 'running', ?)",
            ("ss_mock_2", p2["id"], 999902, now_iso),
        )
        conn.execute("UPDATE profiles SET status='running', last_session_id='ss_mock_1' WHERE id=?", (p1["id"],))
        conn.execute("UPDATE profiles SET status='running', last_session_id='ss_mock_2' WHERE id=?", (p2["id"],))

    # Pin p1 as resident; make p2 look idle for 120 seconds
    pin_res = api.post(f"/api/v1/profiles/{p1['id']}/pin-resident", json={"pinned_resident": True})
    assert pin_res.status_code == 200
    assert pin_res.json()["data"]["pinned_resident"] is True

    with memory_governor._lock:
        memory_governor._last_activity[p1["id"]] = time.time() - 300
        memory_governor._last_activity[p2["id"]] = time.time() - 120

    # Mock capture_open_tabs & launcher.stop so hibernate works without real OS PIDs
    monkeypatch.setattr(
        memory_governor,
        "capture_open_tabs",
        lambda _dir: [
            {"url": "https://x.com/home", "title": "Home / X"},
            {"url": "https://x.com/notifications", "title": "Notifications / X"},
        ],
    )

    def _fake_stop(session_id: str, actor: str = "local", *, retry_snapshot=False):
        assert retry_snapshot and session_id == "ss_mock_2"
        with db.session() as conn:
            pid = conn.execute("SELECT profile_id FROM sessions WHERE id=?", (session_id,)).fetchone()[0]
            conn.execute("UPDATE sessions SET state='stopped', ended_at=? WHERE profile_id=?", (db.now(), pid))
            conn.execute("UPDATE profiles SET status='ready' WHERE id=?", (pid,))
        return {"profile_id": pid, "state": "stopped"}

    monkeypatch.setattr(launcher, "stop", _fake_stop)
    monkeypatch.setattr(launcher, "reap_stale", lambda: 0)

    # Cap max_concurrent to 2 -> launching p3 should automatically swap out unpinned p2 (and spare pinned p1!)
    api.put("/api/v1/settings", json={"max_concurrent": 2, "memory_governor_enabled": True, "auto_swap_on_cap": True})
    # Ensure p2 started_at is also in the past so idle_seconds_for >= 20s
    with db.session() as conn:
        conn.execute("UPDATE sessions SET started_at='2026-01-01T00:00:00+00:00' WHERE profile_id=?", (p2["id"],))

    evicted = memory_governor.ensure_capacity_for_launch(p3["id"], min_idle_sec=20.0)
    assert evicted == p2["id"]

    pool = api.get("/api/v1/memory-pool").json()["data"]
    assert pool["resident_count"] == 1
    assert pool["resident_windows"][0]["profile_id"] == p1["id"]
    assert pool["hibernated_count"] == 1
    assert pool["hibernated_windows"][0]["profile_id"] == p2["id"]
    assert pool["hibernated_windows"][0]["tabs_count"] == 2
    assert pool["estimated_saved_mb"] >= 420

    # Verify profile list exposes hibernated_tabs & pinned_resident
    profs = {r["id"]: r for r in api.get("/api/v1/profiles").json()["data"]["items"]}
    assert profs[p1["id"]]["pinned_resident"] is True
    assert profs[p2["id"]]["hibernated_at"] is not None
    assert len(profs[p2["id"]]["hibernated_tabs"]) == 2


def test_social_calendar_crud_jitter_and_multi_domain(api):
    prof = api.post(
        "/api/v1/profiles",
        json={"name": "TikTok-US-01", "social_platform": "TikTok", "browser_timezone": "America/New_York"},
    ).json()["data"]

    created = api.post(
        "/api/v1/social-ops/calendar",
        json={
            "domain": "social",
            "profile_id": prof["id"],
            "task_type": "post",
            "title": "US Evening Product Reel",
            "content_body": "Desk setup breakdown #desksetup",
            "scheduled_at": "2026-12-15T20:00",
            "jitter_minutes": 15,
            "slice_duration_min": 8,
            "swap_out_after": True,
        },
    )
    assert created.status_code == 201
    task = created.json()["data"]
    assert task["platform"] == "TikTok"
    assert task["timezone"] == "America/New_York"
    assert task["swap_out_after"] is True

    # Deterministic jitter stays within ±15 minutes of base schedule
    t1 = social_ops.effective_due_timestamp(task["id"], "2026-12-15T20:00", 15)
    t2 = social_ops.effective_due_timestamp(task["id"], "2026-12-15T20:00", 15)
    base_ts = social_ops.effective_due_timestamp(task["id"], "2026-12-15T20:00", 0)
    assert t1 == t2
    assert abs(t1 - base_ts) <= 15 * 60

    # Domain isolation for future ecommerce / scraper verticals
    api.post(
        "/api/v1/social-ops/calendar",
        json={"domain": "ecommerce", "task_type": "inspect", "title": "Shopify Order Patrol", "scheduled_at": "2026-12-15T09:00"},
    )
    social_list = api.get("/api/v1/social-ops/calendar?domain=social&month=2026-12").json()["data"]
    ecom_list = api.get("/api/v1/social-ops/calendar?domain=ecommerce&month=2026-12").json()["data"]
    assert len(social_list) == 1
    assert len(ecom_list) == 1


def test_social_analytics_shadowban_detection_and_csv_export(api):
    px = api.post(
        "/api/v1/proxies",
        json={"name": "US-ISP", "protocol": "http", "host": "127.0.0.1", "port": 18080},
    ).json()["data"]
    with db.session() as conn:
        conn.execute("UPDATE proxies SET status='ok', country='US', exit_ip='48.45.79.140', latency_ms=39 WHERE id=?", (px["id"],))

    p_healthy = api.post(
        "/api/v1/profiles",
        json={"name": "Healthy-Creator", "proxy_id": px["id"], "social_platform": "TikTok", "account_username": "@healthy_acc"},
    ).json()["data"]
    p_shadow = api.post(
        "/api/v1/profiles",
        json={"name": "Shadowban-Risk-Acc", "proxy_id": px["id"], "social_platform": "TikTok", "account_username": "@throttled_acc"},
    ).json()["data"]

    r1 = api.post(
        f"/api/v1/social-ops/accounts/{p_healthy['id']}/snapshot",
        json={"followers": 12800, "posts_count": 24, "views_7d": 86400, "likes_7d": 5200, "comments_7d": 340, "zero_view_streak": 0},
    )
    assert r1.status_code == 201
    assert r1.json()["data"]["health_status"] == "healthy"

    r2 = api.post(
        f"/api/v1/social-ops/accounts/{p_shadow['id']}/snapshot",
        json={"followers": 420, "posts_count": 6, "views_7d": 12, "likes_7d": 0, "comments_7d": 0, "zero_view_streak": 4},
    )
    assert r2.status_code == 201
    assert r2.json()["data"]["health_status"] == "shadowban_risk"
    assert any("0 播" in note or "限流" in note for note in r2.json()["data"]["health_notes"])

    dash = api.get("/api/v1/social-ops/analytics").json()["data"]
    assert dash["summary"]["total_followers"] == 13220
    assert dash["summary"]["shadowban_risk_count"] == 1

    csv_resp = api.get("/api/v1/social-ops/analytics/export.csv")
    assert csv_resp.status_code == 200
    assert "Shadowban-Risk-Acc" in csv_resp.text


def test_social_radar_competitors_and_b2b_lead_intent_classifier(api):
    comp = api.post(
        "/api/v1/social-ops/competitors",
        json={
            "platform": "TikTok",
            "handle": "anker_official",
            "category": "Consumer Tech",
            "followers": 850000,
            "avg_views": 25000,
            "latest_viral_views": 180000,
            "latest_viral_title": "3-in-1 Qi2 Foldable Travel Charger Test",
        },
    )
    assert comp.status_code == 201
    assert comp.json()["data"]["viral_alert"] is True
    assert comp.json()["data"]["handle"] == "@anker_official"

    lead = api.post(
        "/api/v1/social-ops/signals",
        json={
            "platform": "LinkedIn",
            "author_handle": "@eu_distributor",
            "keyword_matched": "wholesale",
            "content": "Hi team, could you send your B2B wholesale pricing and MOQ for Germany?",
        },
    ).json()["data"]
    assert lead["sentiment"] == "high_intent"
    assert lead["signal_type"] == "lead"
    assert "pricing" in lead["ai_suggested_reply"].lower() or "catalog" in lead["ai_suggested_reply"].lower()

    neg = api.post(
        "/api/v1/social-ops/signals",
        json={
            "platform": "Reddit",
            "author_handle": "u/angry_buyer",
            "content": "Order arrived broken and refund link is not working!",
        },
    ).json()["data"]
    assert neg["sentiment"] == "negative"
    assert neg["signal_type"] == "negative_alert"

    patched = api.patch(f"/api/v1/social-ops/signals/{lead['id']}", json={"status": "followed_up"})
    assert patched.status_code == 200
    assert patched.json()["data"]["status"] == "followed_up"


def test_social_warmup_cold_start_lock_and_graduation(api):
    rd_win = api.post("/api/v1/profiles", json={"name": "Reddit-Baby-US", "social_platform": "reddit"}).json()["data"]

    # 1. Enroll Reddit baby account into 14-day Karma Playbook (Day 1 -> post_lock=True)
    enr = api.post(
        "/api/v1/social-ops/warmup",
        json={
            "profile_ids": [rd_win["id"]],
            "template_key": "reddit_karma_14d",
            "niche_keywords": "selfhosted, homelab",
            "daily_minutes": 14,
            "current_day": 1,
        },
    )
    assert enr.status_code == 201
    plan = enr.json()["data"]["plans"][0]
    assert plan["post_lock"] is True
    assert plan["stage"] == "cold_start"

    # Premature `post` task on Day-1 locked account MUST be blocked!
    blocked_post = api.post(
        "/api/v1/social-ops/calendar",
        json={
            "domain": "social",
            "profile_id": rd_win["id"],
            "task_type": "post",
            "title": "Premature Promo Post",
            "scheduled_at": "2026-12-20T15:00",
        },
    )
    assert blocked_post.status_code == 422
    assert "冷启动防呆锁" in blocked_post.json()["error"]["message"]

    # Scheduling `warmup` tasks IS allowed even while post_lock is active
    wk = api.post(f"/api/v1/social-ops/warmup/{plan['id']}/schedule-week", json={"days_ahead": 3})
    assert wk.status_code == 201
    assert wk.json()["data"]["created_count"] == 3

    # Advance rd_win 4 times -> reaches Day 5/14 (`engagement_build`), auto-releasing `post_lock`!
    for _ in range(4):
        adv = api.post(f"/api/v1/social-ops/warmup/{plan['id']}/advance").json()["data"]
    assert adv["current_day"] == 5
    assert adv["post_lock"] is False
    assert adv["stage"] == "engagement_build"

    # Now `post` task schedules cleanly!
    allowed_post = api.post(
        "/api/v1/social-ops/calendar",
        json={
            "domain": "social",
            "profile_id": rd_win["id"],
            "task_type": "post",
            "title": "Mature Community Discussion",
            "scheduled_at": "2026-12-22T20:30",
        },
    )
    assert allowed_post.status_code == 201


def test_media_vault_batch_calendar_and_mcp_tools(api, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import time
    from moltskin.services.core import cdp, launcher, mcp_server, security, social_publishers

    # 1. Stage local .mp4 via file_path (Claude Code / Codex path) and raw stream upload (UI drag-drop path)
    vid_file = tmp_path / "codex_hook_01.mp4"
    vid_file.write_bytes(b"\x00\x00\x00\x18ftypmp42codex-demo-video")

    staged = api.post("/api/v1/social-ops/media", json={"file_path": str(vid_file)})
    assert staged.status_code == 201
    vid_asset = staged.json()["data"]
    assert vid_asset["kind"] == "video"
    assert vid_asset["url"].startswith("/api/v1/social-ops/media/med_")

    # Streamed binary upload (browser drag-and-drop)
    streamed = api.post(
        "/api/v1/social-ops/media?filename=cover_slide.png",
        content=b"\x89PNG\r\n\x1a\ndemo-cover",
        headers={"Content-Type": "image/png"},
    )
    assert streamed.status_code == 201
    img_asset = streamed.json()["data"]
    assert img_asset["kind"] == "image"

    # Query-token preview URL works for <video>/<img> while unauthenticated requests get 401
    raw_client = TestClient(main.app)
    assert raw_client.get(vid_asset["url"]).status_code == 401
    assert raw_client.get(f"{vid_asset['url']}?token={security.get_token()}").status_code == 200

    # 2. Batch schedule staggered posts with media_paths + captions
    win = api.post(
        "/api/v1/profiles",
        json={"name": "Creator US", "social_platform": "tiktok", "account_username": "@creator_us"},
    ).json()["data"]

    batch = api.post(
        "/api/v1/social-ops/calendar/batch",
        json={
            "profile_id": win["id"],
            "platform": "TikTok",
            "start_at": "2026-12-15T20:00",
            "interval_minutes": 720,
            "items": [
                {
                    "title": "Hook Video 1",
                    "content_body": "Wait until the end! #tiktokmade",
                    "media_paths": [str(vid_file)],
                },
                {
                    "title": "Carousel 2",
                    "content_body": "Swipe for breakdown #growth",
                    "media_urls": [img_asset["url"]],
                },
            ],
        },
    )
    assert batch.status_code == 201
    created_tasks = batch.json()["data"]["tasks"]
    assert len(created_tasks) == 2
    assert created_tasks[0]["media_items"][0]["kind"] == "video"
    assert created_tasks[1]["scheduled_at"] == "2026-12-16T08:00"

    # 3. Verify time-sliced post execution injects staged media via cdp.set_file_input + types caption
    uploaded_calls: list[list[str]] = []
    submitted: list[str] = []
    monkeypatch.setattr(social_publishers, "time", SimpleNamespace(time=time.time, sleep=lambda _: None))
    monkeypatch.setattr(social_publishers, "_wait_any_selector", lambda _d, selectors, **kw: selectors[0])
    monkeypatch.setattr(social_publishers, "_is_selector_enabled", lambda *_: True)
    monkeypatch.setattr(cdp, "evaluate", lambda *a, **kw: {"result": None})
    monkeypatch.setattr(cdp, "click", lambda _d, selector, **kw: submitted.append(selector))
    monkeypatch.setattr(cdp, "screenshot", lambda *a, **kw: {})
    monkeypatch.setattr(launcher, "launch", lambda *a, **kw: {"session_id": "s_mock"})
    monkeypatch.setattr(cdp, "navigate", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(cdp, "set_file_input", lambda _d, files, **kw: (uploaded_calls.append(list(files)) or {"uploaded_count": len(files)}))
    monkeypatch.setattr(cdp, "fill", lambda *a, **kw: {"typed": 10})

    ran = api.post(f"/api/v1/social-ops/calendar/{created_tasks[0]['id']}/run", json={}).json()["data"]
    assert "上传 1 个素材" in ran["summary"]
    assert ran["status"] == "completed" and len(submitted) == 1
    assert len(uploaded_calls) == 1
    assert uploaded_calls[0][0].endswith("codex_hook_01.mp4")

    # 4. Verify MCP server registers all Claude Code / Codex media & calendar tools
    for fn_name in (
        "upload_file_to_page",
        "stage_social_media",
        "schedule_social_post",
        "batch_schedule_social_posts",
        "list_social_calendar",
        "run_social_calendar_task",
    ):
        assert callable(getattr(mcp_server, fn_name, None))


def test_ai_stable_window_generator_audit_harden_and_ip_drift_guard(api, monkeypatch):
    from moltskin.services.core import db, proxy_checker

    init_dash = api.get("/api/v1/ai-web").json()["data"]
    cat_keys = [c["key"] for c in init_dash["catalog"]]
    assert cat_keys == ["claude", "chatgpt", "gemini", "grok", "perplexity", "deepseek"]
    assert init_dash["total_count"] == 0

    # Seed a clean US residential proxy
    px = api.post(
        "/api/v1/proxies",
        json={"name": "US Static ISP", "protocol": "socks5", "host": "127.0.0.1", "port": 10808},
    ).json()["data"]
    with db.session() as conn:
        conn.execute(
            "UPDATE proxies SET exit_ip = '154.12.34.56', country = 'US', timezone = 'America/Los_Angeles', status = 'ok' WHERE id = ?",
            (px["id"],),
        )

    created = api.post(
        "/api/v1/ai-web",
        json={
            "platform": "claude",
            "fp_mode": "pure_native",
            "proxy_id": px["id"],
            "ip_lock": True,
        },
    )
    assert created.status_code == 201
    item = created.json()["data"]
    pid = item["profile_id"]
    assert item["platform"] == "claude"
    assert item["fp_mode"] == "pure_native"
    assert item["webrtc_ok"] is True
    assert item["persona_ok"] is True
    assert item["locale_ok"] is True
    assert item["ip_lock"] is True
    assert item["locked_exit_ip"] == "154.12.34.56"
    assert item["stability_grade"] == "hardened"
    assert item["stability_score"] >= 90
    assert item["group_name"] == "AI · 防封稳定环境"

    # Verify underlying profile really has zero canvas/audio noise and WebRTC locked to proxy
    prof = api.get(f"/api/v1/profiles/{pid}").json()["data"]
    assert prof["webrtc_policy"] == "proxy"
    assert prof["chromium_canvas_noise"] is False
    assert prof["chromium_audio_noise"] is False
    assert prof["browser_language"] == "en-US"
    assert prof["browser_timezone"] == "America/Los_Angeles"

    # Simulate proxy exit-IP drift -> launch MUST be blocked by `AI_GUARD_IP_DRIFT`
    with db.session() as conn:
        conn.execute("UPDATE proxies SET exit_ip = '45.99.88.77' WHERE id = ?", (px["id"],))
    blocked = api.post(f"/api/v1/profiles/{pid}/launch", json={})
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "AI_GUARD_IP_DRIFT"

    # Legacy unhardened profile with WebRTC leak -> `at_risk` -> 1-click harden repairs it
    legacy = api.post(
        "/api/v1/profiles",
        json={"name": "Legacy ChatGPT Win", "social_platform": "chatgpt", "webrtc_policy": "standard"},
    ).json()["data"]
    at_risk_list = api.get("/api/v1/ai-web?grade=at_risk").json()["data"]["windows"]
    assert any(w["profile_id"] == legacy["id"] and w["needs_harden"] is True for w in at_risk_list)

    hardened = api.post(f"/api/v1/ai-web/{legacy['id']}/harden", json={}).json()["data"]
    assert hardened["webrtc_ok"] is True
    assert hardened["persona_ok"] is True
    assert hardened["needs_harden"] is False

    # Live 5-gate environment check (`POST /api/v1/ai-web/{id}/check` and `check-all`)
    monkeypatch.setattr(
        proxy_checker,
        "check_and_save",
        lambda px_dict, **_kw: {
            "status": "ok",
            "exit_ip": "154.12.34.56",
            "country": "US",
            "timezone": "America/Los_Angeles",
            "latency_ms": 48,
            "isp_org": "AS7922 Comcast Cable Communications",
            "ip_type": "residential_isp",
            "ip_type_label": "本土宽带 / ISP",
        },
    )
    monkeypatch.setattr(
        proxy_checker,
        "check_direct_ip",
        lambda **_kw: {
            "status": "ok",
            "exit_ip": "101.88.12.34",
            "country": "CN",
            "timezone": "Asia/Shanghai",
            "latency_ms": 22,
            "isp_org": "China Telecom",
            "ip_type": "residential_isp",
            "ip_type_label": "本土宽带 / ISP",
        },
    )
    with db.session() as conn:
        conn.execute("UPDATE proxies SET exit_ip = '154.12.34.56' WHERE id = ?", (px["id"],))

    rep_ok = api.post(f"/api/v1/ai-web/{pid}/check").json()["data"]
    assert rep_ok["verdict"] == "pass"
    assert rep_ok["can_open"] is True
    assert rep_ok["exit_ip"] == "154.12.34.56"
    assert len(rep_ok["checks"]) == 5
    assert rep_ok["ip_score"] >= 90
    assert rep_ok["fp_score"] >= 90
    assert rep_ok["total_score"] >= 90
    assert len(rep_ok["external_verify_links"]) == 4

    rep_legacy = api.post(f"/api/v1/ai-web/{legacy['id']}/check").json()["data"]
    assert rep_legacy["verdict"] == "warn"
    assert rep_legacy["has_proxy"] is False
    assert rep_legacy["ip_score"] < rep_ok["ip_score"]

    batch_rep = api.post("/api/v1/ai-web/check-all", json={"platform": "all"}).json()["data"]
    assert batch_rep["checked_count"] == 2
    assert batch_rep["pass_count"] == 1
    assert batch_rep["warn_count"] == 1

    # Remove from AI guard list while preserving underlying profile
    rm = api.delete(f"/api/v1/ai-web/{pid}")
    assert rm.status_code == 200
    assert api.get(f"/api/v1/profiles/{pid}").status_code == 200


def test_ai_web_cross_machine_export_and_import_preserves_fingerprint_proxy_and_cookies(api):
    from moltskin.services.core import db
    from moltskin.services.core.secret_store import decrypt

    px = api.post(
        "/api/v1/proxies",
        json={
            "name": "SG Static ISP",
            "protocol": "http",
            "host": "isp.decodo.example",
            "port": 10001,
            "username": "sg_user",
            "password": "sg_secret_password_99",
        },
    ).json()["data"]
    with db.session() as conn:
        conn.execute(
            "UPDATE proxies SET exit_ip='144.225.200.9', country='SG', timezone='Asia/Singapore', status='ok' WHERE id=?",
            (px["id"],),
        )

    created = api.post(
        "/api/v1/ai-web",
        json={
            "platform": "gemini",
            "name": "Gemini · 新加坡主力窗",
            "fp_mode": "pure_native",
            "proxy_id": px["id"],
            "ip_lock": True,
        },
    ).json()["data"]
    src_pid = created["profile_id"]
    src_prof = api.get(f"/api/v1/profiles/{src_pid}").json()["data"]

    # Seed login session cookies on Machine A
    ck_put = api.put(
        f"/api/v1/profiles/{src_pid}/cookies",
        json={
            "mode": "replace",
            "cookies": [
                {
                    "name": "__Secure-1PSID",
                    "value": "gemini_live_session_tok_123",
                    "domain": ".google.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "expires": 1999999999,
                }
            ],
        },
    )
    assert ck_put.status_code == 200

    # Export portable cross-machine AI bundle
    bundle = api.post(
        "/api/v1/ai-web/export",
        json={"profile_ids": [src_pid], "include_proxy_secret": True, "include_cookies": True},
    ).json()["data"]
    assert bundle["kind"] == "moltskin_ai_env_bundle"
    assert bundle["count"] == 1
    assert bundle["environments"][0]["proxy"]["password"] == "sg_secret_password_99"
    assert len(bundle["environments"][0]["cookies"]) == 1

    # Simulate clean Machine B: delete both the profile and the proxy completely
    assert api.delete(f"/api/v1/profiles/{src_pid}?delete_data=true").status_code == 200
    assert api.delete(f"/api/v1/proxies/{px['id']}").status_code == 200

    # Import onto Machine B
    imp = api.post("/api/v1/ai-web/import", json={"bundle": bundle})
    assert imp.status_code == 200
    imp_data = imp.json()["data"]
    assert imp_data["created"] == 1
    assert imp_data["cookies_restored"] == 1
    dst_pid = imp_data["items"][0]["profile_id"]

    # Verify 1:1 fingerprint, AI guard IP lock, proxy password, and session cookies on Machine B
    dst_prof = api.get(f"/api/v1/profiles/{dst_pid}").json()["data"]
    for field in (
        "chromium_platform",
        "chromium_user_agent",
        "chromium_webgl",
        "chromium_screen",
        "browser_window_size",
        "browser_language",
        "browser_timezone",
        "webrtc_policy",
        "chromium_canvas_noise",
        "chromium_audio_noise",
    ):
        assert dst_prof[field] == src_prof[field]
    assert dst_prof["modules"] == ["ai_web"]

    dash = api.get("/api/v1/ai-web?platform=gemini").json()["data"]
    w = next(x for x in dash["windows"] if x["profile_id"] == dst_pid)
    assert w["ip_lock"] is True
    assert w["locked_exit_ip"] == "144.225.200.9"
    assert w["proxy_exit_ip"] == "144.225.200.9"
    assert w["stability_grade"] == "hardened"

    with db.session() as conn:
        restored_px = conn.execute("SELECT password FROM proxies WHERE id=?", (w["proxy_id"],)).fetchone()
        assert decrypt(restored_px["password"]) == "sg_secret_password_99"

    restored_cks = api.get(f"/api/v1/profiles/{dst_pid}/cookies").json()["data"]["cookies"]
    assert any(c["name"] == "__Secure-1PSID" and c["value"] == "gemini_live_session_tok_123" for c in restored_cks)

    # Now mutate dst_pid's fingerprint to simulate a different pre-existing starter fingerprint on Machine C,
    # then re-import the bundle with default `overwrite_existing=True`: imported fingerprint MUST take precedence!
    api.patch(
        f"/api/v1/profiles/{dst_pid}",
        json={
            "chromium_user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) OldStarter/1.0",
            "browser_language": "fr-FR",
            "browser_timezone": "Europe/Paris",
            "proxy_id": None,
        },
    )
    overwrite_res = api.post("/api/v1/ai-web/import", json={"bundle": bundle}).json()["data"]
    assert overwrite_res["updated"] == 1
    assert overwrite_res["created"] == 0
    assert overwrite_res["items"][0]["profile_id"] == dst_pid

    overwritten = api.get(f"/api/v1/profiles/{dst_pid}").json()["data"]
    assert overwritten["chromium_user_agent"] == src_prof["chromium_user_agent"]
    assert overwritten["browser_language"] == src_prof["browser_language"]
    assert overwritten["browser_timezone"] == src_prof["browser_timezone"]
    assert overwritten["proxy"]["exit_ip"] == "144.225.200.9"


def test_custom_warmup_templates_crud_and_execution(api, monkeypatch):
    from moltskin.services.core import cdp, launcher, memory_governor

    created = api.post(
        "/api/v1/social-ops/warmup/templates",
        json={
            "label": "Facebook 公共主页养号",
            "icon": "facebook",
            "target_urls": "https://www.facebook.com/\nhttps://www.wikipedia.org/",
            "total_days": 10,
            "cold_start_days": 0,
            "default_minutes": 8,
            "scroll_steps": 2,
            "default_keywords": "home decor",
        },
    )
    assert created.status_code == 201
    tpl = created.json()["data"]
    tpl_key = tpl["key"]
    assert tpl["custom"] is True
    assert tpl["platform"] == "Facebook"
    assert tpl["target_urls"] == ["https://www.facebook.com/", "https://www.wikipedia.org/"]
    assert tpl["cold_start_days"] == 0

    # Update custom template to 2 cold-start days
    updated = api.put(
        f"/api/v1/social-ops/warmup/templates/{tpl_key}",
        json={
            "label": "Facebook 公共主页深度养号",
            "icon": "facebook",
            "target_urls": ["https://www.facebook.com/", "https://www.wikipedia.org/"],
            "total_days": 12,
            "cold_start_days": 2,
            "default_minutes": 9,
            "scroll_steps": 2,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["total_days"] == 12

    # Built-in template cannot be deleted
    assert api.delete("/api/v1/social-ops/warmup/templates/tiktok_7d").status_code == 422

    # Enroll window and verify slice execution visits custom target_urls
    fb_win = api.post("/api/v1/profiles", json={"name": "FB Page Win", "social_platform": "facebook"}).json()["data"]
    enr = api.post(
        "/api/v1/social-ops/warmup",
        json={"profile_ids": [fb_win["id"]], "template_key": tpl_key},
    ).json()["data"]
    plan = enr["plans"][0]
    assert plan["template_label"] == "Facebook 公共主页深度养号"
    assert plan["post_lock"] is True

    visited_urls: list[str] = []
    monkeypatch.setattr(launcher, "launch", lambda *a, **kw: {"session_id": "s_wmp"})
    monkeypatch.setattr(memory_governor, "hibernate_profile", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(cdp, "navigate", lambda _d, url, **kw: (visited_urls.append(url) or {"ok": True}))
    monkeypatch.setattr(cdp, "scroll", lambda *a, **kw: {"ok": True})

    adv = api.post(f"/api/v1/social-ops/warmup/{plan['id']}/advance", json={"auto_launch_slice": True})
    assert adv.status_code == 200
    assert visited_urls == ["https://www.facebook.com/", "https://www.wikipedia.org/"]

    # Delete custom template; existing plan must still render gracefully
    assert api.delete(f"/api/v1/social-ops/warmup/templates/{tpl_key}").status_code == 200
    dash = api.get("/api/v1/social-ops/warmup").json()["data"]
    assert not any(p["key"] == tpl_key for p in dash["playbooks"])
    assert len(dash["plans"]) == 1


def test_customizable_schedules_permissions_and_actions(api, monkeypatch):
    from moltskin.services.core import agent as side_agent, cdp, launcher, memory_governor

    win = api.post("/api/v1/profiles", json={"name": "Scheduled Ops Win"}).json()["data"]

    # 1. Create custom_flow schedule WITHOUT `interact` permission -> click step must be blocked
    sch_resp = api.post(
        "/api/v1/schedules",
        json={
            "name": "每日多时段签到流",
            "action": "custom_flow",
            "mode": "multi_time",
            "time_of_day": "09:00",
            "weekdays": [1, 2, 3, 4, 5],
            "target_type": "ids",
            "target_ids": [win["id"]],
            "task_config": {
                "run_times": ["09:00", "15:30"],
                "custom_urls": ["https://example.com/dashboard"],
                "dwell_seconds": 0.5,
                "scroll_rounds": 1,
                "click_selector": "button.checkin",
                "post_action": "hibernate",
            },
            "permissions": {
                "window_lifecycle": True,
                "page_read": True,
                "interact": False,
                "publish": False,
            },
        },
    )
    assert sch_resp.status_code == 201
    sch = sch_resp.json()["data"]
    assert sch["task_config"]["run_times"] == ["09:00", "15:30"]
    assert sch["permissions"]["interact"] is False

    blocked_run = api.post(f"/api/v1/schedules/{sch['id']}/run").json()["data"]
    assert blocked_run["failed"] == 1
    assert any("页面点击与拟人输入" in err for err in blocked_run["errors"])

    # 2. Grant `interact=True` -> custom_flow executes navigate + scroll + click + hibernate
    clicked_selectors: list[str] = []
    hibernated_ids: list[str] = []
    monkeypatch.setattr(launcher, "launch", lambda *a, **kw: {"session_id": "s_sch"})
    monkeypatch.setattr(cdp, "navigate", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(cdp, "scroll", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(cdp, "click", lambda _d, selector, **kw: (clicked_selectors.append(selector) or {"ok": True}))
    monkeypatch.setattr(memory_governor, "hibernate_profile", lambda pid, **kw: (hibernated_ids.append(pid) or {"ok": True}))

    patched = api.patch(
        f"/api/v1/schedules/{sch['id']}",
        json={"permissions": {"window_lifecycle": True, "page_read": True, "interact": True, "publish": False}},
    )
    assert patched.status_code == 200
    ok_run = api.post(f"/api/v1/schedules/{sch['id']}/run").json()["data"]
    assert ok_run["ok"] == 1 and ok_run["failed"] == 0
    assert clicked_selectors == ["button.checkin"]
    assert hibernated_ids == [win["id"]]

    # 3. `ai_agent` with `mode='once'` and Solo `publish=True` maps to `mode='auto'` and auto-disables after run
    observed_modes: list[str] = []

    def fake_stream_user_turn(*, user_message, session_id="", mode="safe", pinned_profile_ids=None, **kw):
        observed_modes.append(mode)
        yield 'data: {"type": "delta", "content": "巡检完成，无未读异常"}\n\n'
        yield 'data: {"type": "done", "awaiting_confirm": false}\n\n'

    monkeypatch.setattr(side_agent.orchestrator, "stream_user_turn", fake_stream_user_turn)
    once_sch = api.post(
        "/api/v1/schedules",
        json={
            "name": "单次 Solo 智能体发布任务",
            "action": "ai_agent",
            "mode": "once",
            "target_type": "ids",
            "target_ids": [win["id"]],
            "task_config": {
                "run_at": "2026-12-03T10:00",
                "agent_prompt": "检查收件箱并自动回复标准欢迎语",
                "post_action": "hibernate",
            },
            "permissions": {
                "window_lifecycle": True,
                "page_read": True,
                "interact": True,
                "publish": True,
            },
        },
    ).json()["data"]

    agent_out = api.post(f"/api/v1/schedules/{once_sch['id']}/run").json()["data"]
    assert agent_out["ok"] == 1
    assert observed_modes == ["auto"]
    assert "巡检完成" in agent_out["summary"]

    # `once` schedule auto-disables after firing once
    refreshed = next(s for s in api.get("/api/v1/schedules").json()["data"] if s["id"] == once_sch["id"])
    assert refreshed["enabled"] is False


def test_calendar_circuit_breaker_emergency_pause_evidence_and_notifications(api, monkeypatch):
    import base64 as _b64
    from moltskin.services.core import cdp, launcher, security, social_ops, social_publishers

    # 1. Verify multi-platform Webhook payload formatting (Feishu, DingTalk, WeCom, Slack, Discord, Generic)
    assert social_ops.format_webhook_payload("https://open.feishu.cn/open-apis/bot/v2/hook/abc", "T", "M")["msg_type"] == "text"
    assert social_ops.format_webhook_payload("https://oapi.dingtalk.com/robot/send?access_token=1", "T", "M")["msgtype"] == "text"
    assert social_ops.format_webhook_payload("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=1", "T", "M")["msgtype"] == "text"
    assert "text" in social_ops.format_webhook_payload("https://hooks.slack.com/services/T/B/X", "T", "M")
    assert "content" in social_ops.format_webhook_payload("https://discord.com/api/webhooks/1/2", "T", "M")
    assert social_ops.format_webhook_payload("https://sctapi.ftqq.com/SCT123.send", "T", "M")["desp"] == "M"
    assert social_ops.format_webhook_payload("https://www.pushplus.plus/send?token=pp_tok", "T", "M")["token"] == "pp_tok"
    assert social_ops.format_webhook_payload("https://example.com/hook", "T", "M")["event"] == "moltskin.social_calendar"

    from moltskin.services.core import webhooks
    dt_url, dt_body = webhooks.build_webhook_request("https://oapi.dingtalk.com/robot/send?access_token=1#secret=SECdemo", "T", "M")
    assert "timestamp=" in dt_url and "sign=" in dt_url and "#secret" not in dt_url and dt_body["msgtype"] == "text"
    fs_url, fs_body = webhooks.build_webhook_request("https://open.feishu.cn/open-apis/bot/v2/hook/abc#secret=FSsec", "T", "M")
    assert "#secret" not in fs_url and "sign" in fs_body and "timestamp" in fs_body

    # Configure webhook notification setting via PUT /api/v1/settings
    webhook_sent_payloads: list[dict] = []
    monkeypatch.setattr(
        social_ops,
        "_post_webhook_notification",
        lambda url, payload: (webhook_sent_payloads.append({"url": url, "payload": payload}) or (True, "HTTP 200")),
    )
    api.put(
        "/api/v1/settings",
        json={
            "social_notify_desktop": True,
            "social_notify_on_success": False,
            "social_notify_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
        },
    )
    test_notif = api.post("/api/v1/social-ops/notifications/test", json={}).json()["data"]
    assert test_notif["webhook_sent"] is True
    assert len(webhook_sent_payloads) == 1

    # 2. Schedule 3 posts on the same account; when post #1 hits login_required/CAPTCHA, posts #2 & #3 auto-pause!
    win = api.post(
        "/api/v1/profiles",
        json={"name": "XHS Brand Matrix", "social_platform": "xiaohongshu", "account_username": "@xhs_brand"},
    ).json()["data"]
    tasks = api.post(
        "/api/v1/social-ops/calendar/batch",
        json={
            "profile_id": win["id"],
            "platform": "Xiaohongshu",
            "start_at": "2026-12-18T10:00",
            "interval_minutes": 180,
            "items": [
                {"title": "Note 1", "content_body": "Body 1"},
                {"title": "Note 2", "content_body": "Body 2"},
                {"title": "Note 3", "content_body": "Body 3"},
            ],
        },
    ).json()["data"]["tasks"]
    assert len(tasks) == 3

    png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    monkeypatch.setattr(launcher, "launch", lambda *a, **kw: {"session_id": "s_cb"})
    monkeypatch.setattr(cdp, "screenshot", lambda *a, **kw: {"data_base64": png_b64, "format": "png"})
    monkeypatch.setattr(
        social_publishers,
        "publish_to_platform",
        lambda *a, **kw: social_publishers.PublishResult(
            platform="Xiaohongshu",
            studio_url="https://creator.xiaohongshu.com/publish/publish",
            captcha_blocked=True,
            warning="检测到滑块验证码",
        ),
    )

    run_res = api.post(f"/api/v1/social-ops/calendar/{tasks[0]['id']}/run", json={}).json()["data"]
    assert run_res["status"] == "failed"
    assert "自动熔断同账号 2 条待发排期" in run_res["summary"]
    assert run_res["evidence_screenshot"].startswith("ev_")
    assert len(webhook_sent_payloads) == 2  # failure webhook fired automatically

    # Evidence screenshot serves with ?token= query auth and rejects unauthenticated requests
    raw_client = TestClient(main.app)
    assert raw_client.get(run_res["evidence_url"]).status_code == 401
    ev_resp = raw_client.get(f"{run_res['evidence_url']}?token={security.get_token()}")
    assert ev_resp.status_code == 200
    assert ev_resp.content == _b64.b64decode(png_b64)

    # Verify remaining 2 tasks were paused by circuit breaker, then resume them via API
    cal_after = api.get("/api/v1/social-ops/calendar?domain=social&month=2026-12").json()["data"]
    by_id = {t["id"]: t for t in cal_after}
    assert by_id[tasks[1]["id"]]["status"] == "cancelled"
    assert "[自动熔断]" in by_id[tasks[1]["id"]]["result_summary"]
    assert by_id[tasks[2]["id"]]["status"] == "cancelled"

    resumed = api.post("/api/v1/social-ops/calendar/resume-paused", json={}).json()["data"]
    assert resumed["resumed_count"] == 2

    # 3. Verify manual Emergency Pause ("发错了，一键叫停待发") and Post Recall Manager ("去删帖/管理")
    paused = api.post("/api/v1/social-ops/calendar/emergency-pause", json={}).json()["data"]
    assert paused["paused_count"] == 2

    navigated_urls: list[str] = []
    monkeypatch.setattr(cdp, "navigate", lambda _d, u, **kw: (navigated_urls.append(u) or {"ok": True}))
    mgr = api.post(f"/api/v1/social-ops/calendar/{tasks[0]['id']}/open-manage", json={}).json()["data"]
    assert mgr["opened"] is True
    assert mgr["manage_url"] == "https://creator.xiaohongshu.com/new/note-manager"
    assert navigated_urls[-1] == "https://creator.xiaohongshu.com/new/note-manager"


def test_calendar_multi_window_fanout_and_overdue_guard(api, monkeypatch):
    from datetime import datetime, timedelta
    from moltskin.services.core import db, social_ops

    w1 = api.post("/api/v1/profiles", json={"name": "Matrix TikTok 1", "social_platform": "tiktok"}).json()["data"]
    w2 = api.post("/api/v1/profiles", json={"name": "Matrix X 2", "social_platform": "x"}).json()["data"]
    w3 = api.post("/api/v1/profiles", json={"name": "Matrix XHS 3", "social_platform": "xiaohongshu"}).json()["data"]

    fan = api.post(
        "/api/v1/social-ops/calendar/fanout",
        json={
            "profile_ids": [w1["id"], w2["id"], w3["id"]],
            "title": "新品实测一稿多发",
            "content_body": "Full launch notes #launch",
            "scheduled_at": "2026-12-20T20:00",
            "stagger_minutes": 20,
            "auto_match_platform": True,
            "jitter_minutes": 0,
        },
    )
    assert fan.status_code == 201
    data = fan.json()["data"]
    assert data["created_count"] == 3
    tasks = data["tasks"]
    assert [t["platform"] for t in tasks] == ["TikTok", "X", "Xiaohongshu"]
    assert [t["scheduled_at"] for t in tasks] == [
        "2026-12-20T20:00",
        "2026-12-20T20:20",
        "2026-12-20T20:40",
    ]

    # Overdue anti-burst guard: a task > 60 min past due is marked failed instead of firing
    db.set_setting("social_missed_grace_minutes", 60)
    stale_dt = (datetime.now().astimezone() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
    stale = api.post(
        "/api/v1/social-ops/calendar",
        json={
            "profile_id": w1["id"],
            "platform": "TikTok",
            "title": "休眠错过的旧排期",
            "scheduled_at": stale_dt,
            "jitter_minutes": 0,
        },
    ).json()["data"]

    submitted: list[str] = []
    monkeypatch.setattr(social_ops._slice_executor, "submit", lambda fn, tid: submitted.append(tid))
    dispatched = social_ops.tick_due_timeslice_tasks()
    assert dispatched == 0
    assert stale["id"] not in submitted

    with db.session() as conn:
        row = conn.execute("SELECT status, result_summary FROM ops_calendar_tasks WHERE id=?", (stale["id"],)).fetchone()
    assert row["status"] == "failed"
    assert "错过预定发布时间" in row["result_summary"]


def test_foreground_window_and_manual_tab_navigation_prevent_idle_hibernation(api, monkeypatch):
    from datetime import datetime, timedelta, timezone

    p_fg = api.post("/api/v1/profiles", json={"name": "Foreground-Manual"}).json()["data"]
    p_nav = api.post("/api/v1/profiles", json={"name": "TabNav-Manual"}).json()["data"]
    p_idle = api.post("/api/v1/profiles", json={"name": "Truly-Idle"}).json()["data"]

    old_iso = (datetime.now(timezone.utc) - timedelta(minutes=35)).isoformat(timespec="seconds")
    with db.session() as conn:
        for sid, prof, os_pid in (
            ("ss_fg", p_fg, 424201),
            ("ss_nav", p_nav, 424202),
            ("ss_idle", p_idle, 424203),
        ):
            conn.execute(
                "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES (?, ?, ?, 'running', ?)",
                (sid, prof["id"], os_pid, old_iso),
            )
            conn.execute(
                "UPDATE profiles SET status='running', last_session_id=? WHERE id=?",
                (sid, prof["id"]),
            )
    db.set_setting("memory_governor_enabled", True)
    db.set_setting("idle_hibernate_minutes", 20)

    # 1) Baseline tick: p_nav is only 10 min idle so tick records its initial tab state without hibernating
    now_ts = time.time()
    with memory_governor._lock:
        memory_governor._last_activity[p_fg["id"]] = now_ts - 2100
        memory_governor._last_activity[p_nav["id"]] = now_ts - 600
        memory_governor._last_activity[p_idle["id"]] = now_ts - 600
        memory_governor._last_tab_signatures.clear()

    nav_url = {"url": "https://shop.example/items", "title": "Items"}

    def fake_list_pages(profile_dir, timeout=1.8):
        name = profile_dir.name
        if name == p_nav["id"]:
            return [dict(nav_url)]
        return [{"url": "https://idle.example/", "title": "Idle"}]

    def fake_stop(session_id, **kwargs):
        with db.session() as conn:
            conn.execute("UPDATE sessions SET state='stopped' WHERE id=?", (session_id,))
            conn.execute("UPDATE profiles SET status='ready' WHERE last_session_id=?", (session_id,))
        return {"id": session_id, "state": "stopped"}

    monkeypatch.setattr(memory_governor, "_frontmost_os_pid", lambda: 424201)
    monkeypatch.setattr(memory_governor.cdp, "list_pages", fake_list_pages)
    monkeypatch.setattr(launcher, "stop", fake_stop)
    monkeypatch.setattr(social_ops, "tick_due_timeslice_tasks", lambda: 0)

    res1 = memory_governor.tick_once()
    assert res1["idle_hibernated"] == []
    # Foreground window was both protected and refreshed
    assert memory_governor.idle_seconds_for(p_fg["id"], old_iso) < 10.0
    status1 = memory_governor.pool_status()
    fg_entry = next(w for w in status1["resident_windows"] if w["profile_id"] == p_fg["id"])
    assert fg_entry["protected_reason"] == "前台使用中"
    with pytest.raises(launcher.LaunchError) as prot_exc:
        memory_governor.hibernate_profile(p_fg["id"], reason="idle_timeout", force=False)
    assert prot_exc.value.code == "WINDOW_PROTECTED"
    assert "前台使用中" in prot_exc.value.message

    # 2) Advance all three past 20 min idle; user manually navigates in p_nav while p_fg stays foreground
    with memory_governor._lock:
        memory_governor._last_activity[p_fg["id"]] = time.time() - 2100
        memory_governor._last_activity[p_nav["id"]] = time.time() - 2100
        memory_governor._last_activity[p_idle["id"]] = time.time() - 2100
    nav_url["url"] = "https://shop.example/checkout"
    nav_url["title"] = "Checkout"

    res2 = memory_governor.tick_once()
    assert res2["idle_hibernated"] == [p_idle["id"]]
    assert memory_governor.idle_seconds_for(p_nav["id"], old_iso) < 10.0
    assert memory_governor.idle_seconds_for(p_fg["id"], old_iso) < 10.0

    # Auto-hibernation recorded a notification event for the control panel
    events = memory_governor.pool_status()["recent_events"]
    assert any(
        ev["profile_id"] == p_idle["id"]
        and ev["profile_name"] == "Truly-Idle"
        and ev["reason"] == "idle_timeout"
        and ev["tabs_saved"] == 1
        for ev in events
    )
