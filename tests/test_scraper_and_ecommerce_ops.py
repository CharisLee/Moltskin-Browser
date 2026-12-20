"""Tests for Scraper Hub (Pool Rotation, Circuit Breaker & Social Bridge) and E-Commerce Ops (Store Guard & Patrol)."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import cdp, db, ecommerce_ops, launcher, main, memory_governor, scraper_ops
from moltskin.services.core.security import get_token


@pytest.fixture
def api(builtin_plugins):
    scraper_ops._window_cooldown_until.clear()
    with TestClient(
        main.app,
        headers={"Authorization": f"Bearer {get_token()}"},
        raise_server_exceptions=True,
    ) as client:
        yield client


def _insert_proxy(px_id: str, name: str, host: str, port: int, exit_ip: str, country: str = "US") -> str:
    now_iso = db.now()
    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO proxies (
              id, name, protocol, host, port, exit_ip, country, timezone, latency_ms, status, created_at, updated_at
            ) VALUES (?, ?, 'http', ?, ?, ?, ?, 'America/New_York', 42, 'ok', ?, ?)
            """,
            (px_id, name, host, port, exit_ip, country, now_iso, now_iso),
        )
    return px_id


def test_store_guard_pre_launch_iron_gate(api):
    s1 = api.post("/api/v1/profiles", json={"name": "Amazon-US-Flagship", "social_platform": "amazon"}).json()["data"]
    s2 = api.post("/api/v1/profiles", json={"name": "Amazon-US-SubStore", "social_platform": "amazon"}).json()["data"]

    # 1. Enable Store Guard on s1 with NO proxy bound -> must block launch with STORE_GUARD_NO_PROXY
    g1 = api.post(f"/api/v1/ecommerce-ops/profiles/{s1['id']}/store-guard", json={"store_guard_enabled": True}).json()["data"]
    assert g1["store_guard_enabled"] is True
    assert g1["isolation_ok"] is False

    res_no_px = api.post(f"/api/v1/profiles/{s1['id']}/launch")
    assert res_no_px.status_code == 409
    assert res_no_px.json()["error"]["code"] == "STORE_GUARD_NO_PROXY"

    # 2. Bind dedicated static ISP proxy and lock its exit IP -> isolation check passes
    px1 = _insert_proxy("px_shop_1", "US Static ISP #1", "198.51.100.10", 8001, "48.45.79.140")
    with db.session() as conn:
        conn.execute("UPDATE profiles SET proxy_id=? WHERE id=?", (px1, s1["id"]))
    g_locked = api.post(
        f"/api/v1/ecommerce-ops/profiles/{s1['id']}/store-guard",
        json={"store_guard_enabled": True, "lock_current_ip": True},
    ).json()["data"]
    assert g_locked["bound_exit_ip"] == "48.45.79.140"
    assert g_locked["isolation_ok"] is True

    with db.session() as conn:
        prof_row = conn.execute("SELECT * FROM profiles WHERE id=?", (s1["id"],)).fetchone()
        px_row = conn.execute("SELECT * FROM proxies WHERE id=?", (px1,)).fetchone()
        ecommerce_ops.check_pre_launch_store_guard(conn, prof_row, px_row)

    # 3. Assign another proxy with the SAME exit_ip to s2 -> must block launch with STORE_GUARD_IP_CONFLICT
    px_dup = _insert_proxy("px_shop_dup", "Accidental Shared IP", "198.51.100.99", 8002, "48.45.79.140")
    with db.session() as conn:
        conn.execute("UPDATE profiles SET proxy_id=? WHERE id=?", (px_dup, s2["id"]))

    res_conflict = api.post(f"/api/v1/profiles/{s1['id']}/launch")
    assert res_conflict.status_code == 409
    assert res_conflict.json()["error"]["code"] == "STORE_GUARD_IP_CONFLICT"

    # 4. Fix s2 onto a distinct IP, then simulate IP drift on px1 -> must block with STORE_GUARD_IP_DRIFT
    px2 = _insert_proxy("px_shop_2", "US Static ISP #2", "203.0.113.20", 8003, "203.0.113.55")
    with db.session() as conn:
        conn.execute("UPDATE profiles SET proxy_id=? WHERE id=?", (px2, s2["id"]))
        conn.execute("UPDATE proxies SET exit_ip='203.0.113.88' WHERE id=?", (px1,))

    res_drift = api.post(f"/api/v1/profiles/{s1['id']}/launch")
    assert res_drift.status_code == 409
    assert res_drift.json()["error"]["code"] == "STORE_GUARD_IP_DRIFT"


def test_ecommerce_dashboard_patrol_and_anti_hijack_monitor(api):
    px = _insert_proxy("px_tk_1", "US TikTok Shop IP", "192.0.2.15", 9000, "192.0.2.15")
    shop_win = api.post(
        "/api/v1/profiles",
        json={"name": "TikTokShop-US-Beauty", "social_platform": "tiktok", "proxy_id": px},
    ).json()["data"]
    buyer_win = api.post(
        "/api/v1/profiles",
        json={"name": "US-Buyer-Scout-01", "social_platform": "reddit"},
    ).json()["data"]

    store = api.post(
        "/api/v1/ecommerce-ops/stores",
        json={
            "profile_id": shop_win["id"],
            "platform": "TikTok Shop",
            "store_name": "GlowBeauty US Shop",
            "region": "US",
            "store_guard_enabled": True,
            "account_health_score": 96.5,
            "orders_today": 38,
            "gmv_today": 2890.40,
            "unshipped_urgent": 4,
            "low_stock_skus": 1,
        },
    )
    assert store.status_code == 201
    st_data = store.json()["data"]
    assert st_data["store_guard_enabled"] is True
    assert st_data["bound_exit_ip"] == "192.0.2.15"
    assert st_data["health_status"] == "urgent_action"

    # Guarded store window must NOT be allowed as a buyer scout for competitor/hijack scraping
    bad_listing = api.post(
        "/api/v1/ecommerce-ops/listings",
        json={
            "platform": "Amazon",
            "sku_or_asin": "B0CX92M8LP",
            "product_title": "Thunderbolt 4 Dock",
            "scout_profile_id": shop_win["id"],
            "our_price": 129.99,
            "buybox_price": 129.99,
            "seller_count": 1,
        },
    )
    assert bad_listing.status_code == 422

    # Valid buyer scout window + co-seller hijack (`seller_count=3`, `buybox_price=109.99`) -> hijack_alert=True
    ok_listing = api.post(
        "/api/v1/ecommerce-ops/listings",
        json={
            "platform": "Amazon",
            "sku_or_asin": "B0CX92M8LP",
            "product_title": "Thunderbolt 4 Dock",
            "scout_profile_id": buyer_win["id"],
            "our_price": 129.99,
            "buybox_price": 109.99,
            "seller_count": 3,
            "bsr_rank": 312,
            "rating": 4.8,
        },
    )
    assert ok_listing.status_code == 201
    lst = ok_listing.json()["data"]
    assert lst["hijack_alert"] is True
    assert lst["product_url"] == "https://www.amazon.com/dp/B0CX92M8LP"

    dash = api.get("/api/v1/ecommerce-ops/dashboard").json()["data"]
    assert dash["summary"]["total_stores"] >= 1
    assert dash["summary"]["guarded_stores"] >= 1
    assert dash["summary"]["hijack_alerts"] == 1
    assert dash["summary"]["total_orders_today"] == 38

    patrol_res = api.post("/api/v1/ecommerce-ops/stores/patrol-all", json={"auto_launch_slice": False}).json()["data"]
    assert patrol_res["patrolled_count"] >= 1

    csv_res = api.get("/api/v1/ecommerce-ops/stores/export.csv")
    assert csv_res.status_code == 200
    assert "GlowBeauty US Shop" in csv_res.text


def test_scraper_store_isolation_template_extraction_and_social_bridge(api):
    guarded_shop = api.post("/api/v1/profiles", json={"name": "Shopify-Main-Store", "social_platform": "shopify"}).json()["data"]
    scout = api.post("/api/v1/profiles", json={"name": "Scraper-Scout-01", "social_platform": "tiktok"}).json()["data"]
    api.post(f"/api/v1/ecommerce-ops/profiles/{guarded_shop['id']}/store-guard", json={"store_guard_enabled": True})

    # Guarded store profile must be rejected from scraper rotation pool
    rejected = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "name": "Bad Pool Job",
            "template_key": "kol_contact",
            "target_urls": ["https://www.tiktok.com/@creator1"],
            "pool_profile_ids": [guarded_shop["id"]],
        },
    )
    assert rejected.status_code == 422

    # Valid KOL job
    job = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "name": "US Desk Setup KOL Discovery",
            "template_key": "kol_contact",
            "target_urls": ["https://www.tiktok.com/@minimal_mac_desk", "https://www.tiktok.com/@ergoworkflow"],
            "pool_profile_ids": [scout["id"]],
            "rotate_every_n_urls": 2,
            "swap_out_after": True,
        },
    ).json()["data"]
    assert job["progress_total"] == 2

    rec = api.post(
        f"/api/v1/scraper-ops/jobs/{job['id']}/records",
        json={
            "source_url": "https://www.tiktok.com/@minimal_mac_desk",
            "profile_id": scout["id"],
            "title": "Minimal Mac Desk (@minimal_mac_desk) | TikTok",
            "text": "215.4K Followers · 3.8M Likes\nBusiness & sponsorships: partnerships@minimalmacdesk.io\nDaily studio setups & Thunderbolt dock reviews.",
        },
    ).json()["data"]
    assert rec["data"]["handle"] == "@minimal_mac_desk"
    assert rec["data"]["followers"] == "215.4K"
    assert rec["data"]["email"] == "partnerships@minimalmacdesk.io"
    assert rec["exported_to_social"] is False

    # Export CSV & JSONL
    csv_text = api.get("/api/v1/scraper-ops/records/export.csv").text
    jsonl_text = api.get("/api/v1/scraper-ops/records/export.jsonl").text
    assert "partnerships@minimalmacdesk.io" in csv_text
    assert "@minimal_mac_desk" in jsonl_text

    # Push scraped KOL directly into Social Ops `#page-social-radar`
    pushed = api.post(
        "/api/v1/scraper-ops/records/push-to-social",
        json={"record_ids": [rec["id"]]},
    ).json()["data"]
    assert pushed["pushed_count"] == 1

    # Duplicate push should skip cleanly
    pushed_again = api.post(
        "/api/v1/scraper-ops/records/push-to-social",
        json={"record_ids": [rec["id"]]},
    ).json()["data"]
    assert pushed_again["pushed_count"] == 0
    assert pushed_again["skipped_already"] == 1

    signals = api.get("/api/v1/social-ops/signals?sentiment=high_intent").json()["data"]
    assert any(s["author_handle"] == "@minimal_mac_desk" and "partnerships@minimalmacdesk.io" in s["content"] for s in signals)


def test_scraper_pool_rotation_swap_out_and_cooldown_circuit_breaker(api, monkeypatch):
    w1 = api.post("/api/v1/profiles", json={"name": "Scout-A", "social_platform": "reddit"}).json()["data"]
    w2 = api.post("/api/v1/profiles", json={"name": "Scout-B", "social_platform": "reddit"}).json()["data"]

    launched_pids: list[str] = []
    hibernated_pids: list[str] = []

    def _fake_launch(pid: str, actor: str = "local", background: bool = False):
        launched_pids.append(pid)
        with db.session() as conn:
            conn.execute(
                "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES (?, ?, 999950, 'running', ?)",
                (f"ss_{len(launched_pids)}", pid, db.now()),
            )
            conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
        return {"profile_id": pid, "state": "running"}

    def _fake_hibernate(pid: str, *, reason: str = "idle", force: bool = False):
        hibernated_pids.append(pid)
        with db.session() as conn:
            conn.execute("UPDATE sessions SET state='stopped', ended_at=? WHERE profile_id=?", (db.now(), pid))
            conn.execute("UPDATE profiles SET status='ready', hibernated_at=? WHERE id=?", (db.now(), pid))
        return {"hibernated": True}

    current_url = {"val": ""}

    def _fake_navigate(_dir, url: str, **_kw):
        current_url["val"] = url
        return {"url": url, "title": "Thread", "ready_state": "complete"}

    call_counter = {"n": 0}

    def _fake_snapshot(_dir, **_kw):
        call_counter["n"] += 1
        # Simulate Scout-B hitting a 429 rate-limit on its first attempt -> must enter cooldown & rotate back to Scout-A!
        if call_counter["n"] == 2:
            return {
                "url": current_url["val"],
                "title": "429 Too Many Requests",
                "text": "429 Too Many Requests - rate limit exceeded, please wait.",
                "elements": [],
            }
        return {
            "url": current_url["val"],
            "title": "Looking for multi-account social browser | Reddit",
            "text": "Posted by u/saas_founder · 1.2K upvotes\nCurrent tool is too expensive and wish it had lower RAM usage. How much is enterprise pricing?",
            "elements": [],
        }

    monkeypatch.setattr(launcher, "launch", _fake_launch)
    monkeypatch.setattr(memory_governor, "hibernate_profile", _fake_hibernate)
    monkeypatch.setattr(cdp, "navigate", _fake_navigate)
    monkeypatch.setattr(cdp, "scroll", lambda *_a, **_k: {})
    monkeypatch.setattr(cdp, "snapshot", _fake_snapshot)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    job = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "name": "Reddit Pain Point Wave",
            "template_key": "social_pain_points",
            "target_urls": [
                "https://www.reddit.com/r/saas/comments/1",
                "https://www.reddit.com/r/saas/comments/2",
                "https://www.reddit.com/r/saas/comments/3",
            ],
            "pool_profile_ids": [w1["id"], w2["id"]],
            "rotate_every_n_urls": 1,
            "scroll_rounds": 1,
            "swap_out_after": True,
        },
    ).json()["data"]

    res = api.post(f"/api/v1/scraper-ops/jobs/{job['id']}/run", json={"async_run": False}).json()["data"]
    assert res["status"] == "completed"
    assert res["captured_count"] == 3
    assert res["progress_done"] == 3
    assert w1["id"] in launched_pids and w2["id"] in launched_pids
    assert len(hibernated_pids) >= 3

    # Now test full pool cooldown pause when every window encounters a verification gate (never bypassing CAPTCHAs!)
    monkeypatch.setattr(
        cdp,
        "snapshot",
        lambda *_a, **_k: {
            "url": "https://example.com/challenge",
            "title": "Security Check",
            "text": "Verify you are human before continuing",
            "elements": [],
        },
    )
    scraper_ops._window_cooldown_until.clear()
    job2 = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "name": "Gated Target Test",
            "template_key": "b2b_lead_directory",
            "target_urls": ["https://example.com/directory"],
            "pool_profile_ids": [w1["id"]],
            "scroll_rounds": 0,
        },
    ).json()["data"]
    res2 = api.post(f"/api/v1/scraper-ops/jobs/{job2['id']}/run", json={"async_run": False}).json()["data"]
    assert res2["status"] == "paused_cooldown"
    assert "验证" in res2["cooldown_reason"] or "冷却" in res2["cooldown_reason"]


def test_ecommerce_profit_calculator_cease_desist_voc_compliance_and_affiliates(api):
    # 1. Live unit-economics & break-even ROAS calculator + saved SKU pipeline
    calc = api.post(
        "/api/v1/ecommerce-ops/profit/calculate",
        json={
            "fx_rate": 7.20,
            "sale_price": 49.99,
            "cogs_cny": 54.0,
            "first_leg_cny": 18.0,
            "fulfillment_fee": 5.60,
            "platform_fee_pct": 15.0,
            "affiliate_or_ad_pct": 12.0,
            "return_rate_pct": 4.0,
            "other_cost": 0.50,
        },
    ).json()["data"]
    assert calc["landed_cogs_usd"] == 10.0
    assert calc["net_profit_usd"] > 15.0
    assert calc["margin_pct"] > 30.0
    assert calc["breakeven_roas"] > 1.0

    saved_sku = api.post(
        "/api/v1/ecommerce-ops/profit-models",
        json={
            "sku_name": "MagSafe Aluminum Charging Stand",
            "platform": "Amazon",
            "fx_rate": 7.20,
            "sale_price": 49.99,
            "cogs_cny": 54.0,
            "first_leg_cny": 18.0,
            "fulfillment_fee": 5.60,
            "platform_fee_pct": 15.0,
            "affiliate_or_ad_pct": 12.0,
            "return_rate_pct": 4.0,
            "stage": "evaluating",
        },
    )
    assert saved_sku.status_code == 201
    sku_id = saved_sku.json()["data"]["id"]
    moved = api.patch(f"/api/v1/ecommerce-ops/profit-models/{sku_id}", json={"stage": "sampling"}).json()["data"]
    assert moved["stage"] == "sampling"

    # 2. Hijack Cease & Desist warning letter + 1-click dispatch to Scraper Hub review job
    lst = api.post(
        "/api/v1/ecommerce-ops/listings",
        json={
            "platform": "Amazon",
            "sku_or_asin": "B0DK99X123",
            "product_title": "GaN 140W Desktop Charger",
            "our_price": 89.99,
            "buybox_price": 76.00,
            "seller_count": 4,
            "hijacker_names": "FastDealZ Store",
        },
    ).json()["data"]
    letter_res = api.post(
        f"/api/v1/ecommerce-ops/listings/{lst['id']}/warning-letter",
        json={"brand_name": "VoltCraft"},
    ).json()["data"]
    assert "FastDealZ Store" in letter_res["letter"]
    assert "VoltCraft" in letter_res["letter"]
    assert len(letter_res["checklist"]) == 3

    rev_job = api.post(f"/api/v1/ecommerce-ops/listings/{lst['id']}/scrape-reviews")
    assert rev_job.status_code == 201
    assert rev_job.json()["data"]["template_key"] == "ecommerce_product_reviews"

    # 3. VOC After-Sales SLA + Platform Compliance Red-Line Blocker (no review manipulation!)
    voc = api.post(
        "/api/v1/ecommerce-ops/voc",
        json={
            "platform": "Amazon",
            "store_name": "VoltCraft US",
            "ticket_type": "return_dispute",
            "order_or_asin": "114-8829100-1234567",
            "buyer_handle": "Jordan K.",
            "rating": 1,
            "content": "One USB-C port arrived broken out of the box.",
        },
    )
    assert voc.status_code == 201
    voc_data = voc.json()["data"]
    assert voc_data["severity"] == "urgent_sla"
    assert "replacement" in voc_data["compliant_reply"].lower()

    # Attempting to save a ToS-violating "change your review / 5-star review" bribe MUST be rejected!
    illegal = api.patch(
        f"/api/v1/ecommerce-ops/voc/{voc_data['id']}",
        json={"compliant_reply": "We will send $20 if you change your review to a 5-star review."},
    )
    assert illegal.status_code == 422

    resolved = api.patch(
        f"/api/v1/ecommerce-ops/voc/{voc_data['id']}",
        json={"status": "resolved"},
    ).json()["data"]
    assert resolved["status"] == "resolved"

    # 4. TikTok Shop Affiliate Sample Seeding Tracker
    aff = api.post(
        "/api/v1/ecommerce-ops/affiliates",
        json={
            "platform": "TikTok Shop",
            "creator_handle": "desk_guru_us",
            "product_sku": "GaN 140W Charger",
            "commission_pct": 18.0,
            "sample_tracking_no": "940011189922001",
            "stage": "shipped",
            "orders_driven": 64,
            "gmv_driven": 5120.0,
        },
    )
    assert aff.status_code == 201
    aff_data = aff.json()["data"]
    assert aff_data["creator_handle"] == "@desk_guru_us"

    dash = api.get("/api/v1/ecommerce-ops/dashboard").json()["data"]
    assert dash["summary"]["saved_profit_skus"] == 1
    assert dash["summary"]["active_affiliates"] == 1
    assert dash["summary"]["affiliate_gmv_total"] == 5120.0


def test_ecommerce_quick_create_store_and_prune_false_positive_social_windows(api):
    # Social profile whose secondary tag mentions walmart must NOT be auto-discovered as a store
    social_win = api.post(
        "/api/v1/profiles",
        json={"name": "X · 推文运营号", "social_platform": "x,walmart"},
    ).json()["data"]

    # 1-click quick-create store without passing an existing profile_id
    px = _insert_proxy("px_amz_uk", "UK Amazon Dedicated", "198.51.100.77", 8080, "198.51.100.77", country="GB")
    created = api.post(
        "/api/v1/ecommerce-ops/stores",
        json={"platform": "Amazon", "region": "UK", "proxy_id": px},
    )
    assert created.status_code == 201
    st = created.json()["data"]
    assert st["platform"] == "Amazon"
    assert st["region"] == "UK"
    assert st["store_guard_enabled"] is True
    assert st["bound_exit_ip"] == "198.51.100.77"
    assert st["profile_id"] != social_win["id"]

    dash = api.get("/api/v1/ecommerce-ops/dashboard").json()["data"]
    store_pids = {s["profile_id"] for s in dash["stores"]}
    assert st["profile_id"] in store_pids
    assert social_win["id"] not in store_pids
    my_store = next(s for s in dash["stores"] if s["profile_id"] == st["profile_id"])
    assert my_store["isolation_state"] == "locked_safe"
    assert my_store["platform_slug"] == "amazon"
    assert any(c["key"] == "amazon" and c["count"] >= 1 for c in dash["catalog"])

    # Dismissing a store removes it permanently from auto-discovery while keeping the profile
    rm = api.delete(f"/api/v1/ecommerce-ops/stores/{st['id']}")
    assert rm.status_code == 200
    dash_after = api.get("/api/v1/ecommerce-ops/dashboard").json()["data"]
    assert st["profile_id"] not in {s["profile_id"] for s in dash_after["stores"]}


def test_ecommerce_preflight_isp_purity_live_2fa_and_workbench_gate(api, monkeypatch):
    from moltskin.services.core import proxy_checker
    from moltskin.services.core.security import workbench_signature

    px = _insert_proxy("px_amz_isp", "US Comcast Static", "198.51.100.88", 8080, "198.51.100.88", country="US")
    store_res = api.post(
        "/api/v1/ecommerce-ops/stores",
        json={
            "platform": "Amazon",
            "store_name": "PrimeGear 北美主店",
            "region": "US",
            "account_role": "master",
            "proxy_id": px,
            "store_guard_enabled": True,
            "preflight_gate": True,
        },
    )
    assert store_res.status_code == 201
    st = store_res.json()["data"]
    pid = st["profile_id"]
    assert st["account_role"] == "master"
    assert st["preflight_gate"] is True

    # Attach seller credentials + RFC 6238 TOTP secret
    upd = api.patch(
        f"/api/v1/profiles/{pid}",
        json={"account_username": "seller@primegear.us", "totp_secret": "JBSWY3DPEHPK3PXP"},
    )
    assert upd.status_code == 200

    dash = api.get("/api/v1/ecommerce-ops/dashboard").json()["data"]
    row = next(s for s in dash["stores"] if s["profile_id"] == pid)
    assert row["has_totp"] is True
    assert len(row["totp_code"]) == 6 and row["totp_code"].isdigit()
    assert 1 <= row["totp_remaining"] <= 30
    assert len(row["seller_bookmarks"]) >= 3

    # 1) Residential ISP preflight -> pass
    monkeypatch.setattr(
        proxy_checker,
        "check_proxy",
        lambda *_a, **_k: {
            "status": "ok",
            "exit_ip": "198.51.100.88",
            "country": "US",
            "region": "Virginia",
            "city": "Ashburn",
            "timezone": "America/New_York",
            "locale": "en-US",
            "latitude": 39.04,
            "longitude": -77.49,
            "latency_ms": 132,
            "isp_org": "AS7922 Comcast Cable Communications, LLC",
            "ip_type": "residential_isp",
            "ip_type_label": "本土宽带 / ISP",
            "error": None,
        },
    )
    pf_ok = api.post(f"/api/v1/ecommerce-ops/stores/{pid}/preflight", json={}).json()["data"]
    assert pf_ok["verdict"] == "pass"
    assert pf_ok["can_open"] is True
    assert pf_ok["ip_type"] == "residential_isp"
    assert len(pf_ok["checks"]) == 5

    # 2) Datacenter ASN preflight -> warn on ISP purity
    dc_type, dc_label = proxy_checker.classify_ip_org("AS20473 The Constant Company / Vultr")
    assert dc_type == "datacenter"
    monkeypatch.setattr(
        proxy_checker,
        "check_proxy",
        lambda *_a, **_k: {
            "status": "ok",
            "exit_ip": "198.51.100.88",
            "country": "US",
            "region": "New Jersey",
            "city": "Newark",
            "timezone": "America/New_York",
            "locale": "en-US",
            "latitude": 40.73,
            "longitude": -74.17,
            "latency_ms": 95,
            "isp_org": "AS20473 The Constant Company / Vultr",
            "ip_type": dc_type,
            "ip_type_label": dc_label,
            "error": None,
        },
    )
    pf_dc = api.post(f"/api/v1/ecommerce-ops/stores/{pid}/preflight", json={}).json()["data"]
    assert pf_dc["verdict"] == "warn"
    assert pf_dc["ip_type"] == "datacenter"

    # 3) Workbench Store Security Gate page + live session TOTP endpoint
    sid = "ss_a1b2c3d4e5f6"
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at, browser_version) VALUES (?, ?, 999991, 'running', ?, '158.0')",
            (sid, pid, db.now()),
        )
        conn.execute("UPDATE profiles SET status='running', last_session_id=? WHERE id=?", (sid, pid))
    sig = workbench_signature(sid)
    wb_html = api.get(f"/workbench/{sid}/{sig}")
    assert wb_html.status_code == 200
    assert "storeGateCard" in wb_html.text
    assert "PrimeGear" in wb_html.text or "\\u5317\\u7f8e" in wb_html.text
    wb_totp = api.get(f"/workbench/{sid}/{sig}/totp")
    assert wb_totp.status_code == 200
    assert len(wb_totp.json()["data"]["code"]) == 6

    # 4) Paste proxy string -> live purity & collision probe -> 1-click bind to store
    probe_res = api.post(
        "/api/v1/ecommerce-ops/proxy-probe",
        json={"text": "socks5://user1:pass1@198.51.100.88:1080"},
    )
    assert probe_res.status_code == 200
    pr_data = probe_res.json()["data"]
    assert pr_data["has_collision"] is True  # collides with PrimeGear's 198.51.100.88!

    new_store = api.post(
        "/api/v1/ecommerce-ops/stores",
        json={"platform": "Shopify", "region": "US"},
    ).json()["data"]
    monkeypatch.setattr(
        proxy_checker,
        "check_proxy",
        lambda *_a, **_k: {
            "status": "ok",
            "exit_ip": "203.0.113.55",
            "country": "US",
            "region": "California",
            "city": "Los Angeles",
            "timezone": "America/Los_Angeles",
            "locale": "en-US",
            "latitude": 34.05,
            "longitude": -118.24,
            "latency_ms": 118,
            "isp_org": "AS7018 AT&T Services, Inc.",
            "ip_type": "residential_isp",
            "ip_type_label": "本土宽带 / ISP",
            "error": None,
        },
    )
    bound_rep = api.post(
        f"/api/v1/ecommerce-ops/stores/{new_store['profile_id']}/bind-proxy",
        json={"text": "socks5://att_u:att_p@203.0.113.55:1080"},
    )
    assert bound_rep.status_code == 200
    assert bound_rep.json()["data"]["verdict"] == "pass"
    assert bound_rep.json()["data"]["exit_ip"] == "203.0.113.55"


def test_scraper_capture_live_window_and_store_protection(api, monkeypatch):
    shop_win = api.post(
        "/api/v1/ecommerce-ops/stores",
        json={"platform": "Amazon", "region": "US", "store_guard_enabled": True},
    ).json()["data"]
    scout_win = api.post(
        "/api/v1/profiles",
        json={"name": "TikTok 找达人小号 #1", "social_platform": "tiktok"},
    ).json()["data"]

    # 1. Store-guarded window must be rejected
    rej_shop = api.post("/api/v1/scraper-ops/capture-live", json={"profile_id": shop_win["profile_id"]})
    assert rej_shop.status_code == 422

    # 2. Stopped window must prompt operator to open window first
    rej_stopped = api.post("/api/v1/scraper-ops/capture-live", json={"profile_id": scout_win["id"]})
    assert rej_stopped.status_code == 422

    # 3. Mark scout_win running and mock cdp.snapshot -> extracts creator handle, followers & email
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (scout_win["id"],))

    monkeypatch.setattr(
        cdp,
        "snapshot",
        lambda *_a, **_k: {
            "url": "https://www.tiktok.com/@techdesk_studio",
            "title": "TechDesk Studio (@techdesk_studio) | TikTok",
            "text": "@techdesk_studio · 245.8K Followers · Business inquiries: partner@techdesk.io · Minimalist Mac desk setups.",
            "elements": [{"href": "https://www.youtube.com/@techdesk_studio"}],
        },
    )
    ok_res = api.post(
        "/api/v1/scraper-ops/capture-live",
        json={"profile_id": scout_win["id"], "template_key": "kol_contact", "save_record": True},
    )
    assert ok_res.status_code == 200
    cap = ok_res.json()["data"]
    assert cap["saved"] is True
    assert cap["blocked_by_verification"] is False
    assert "partner@techdesk.io" in cap["emails"]
    assert cap["extracted"]["followers"] == "245.8K"
    assert cap["extracted"]["handle"] == "@techdesk_studio"

    dash = api.get("/api/v1/scraper-ops/dashboard").json()["data"]
    assert dash["summary"]["total_records"] >= 1
    assert dash["summary"]["email_records_count"] >= 1
    assert dash["summary"]["running_pool_windows"] >= 1

    # 4. Verification / rate-limit page triggers circuit breaker without saving garbage
    monkeypatch.setattr(
        cdp,
        "snapshot",
        lambda *_a, **_k: {
            "url": "https://www.tiktok.com/verify/challenge",
            "title": "Security Check",
            "text": "Please verify you are a human to continue.",
            "elements": [],
        },
    )
    blocked_res = api.post(
        "/api/v1/scraper-ops/capture-live",
        json={"profile_id": scout_win["id"], "template_key": "kol_contact", "save_record": True},
    ).json()["data"]
    assert blocked_res["blocked_by_verification"] is True
    assert blocked_res["saved"] is False

    # 5. AI chat window & brand-name normalization + single-URL capture
    ai_win = api.post(
        "/api/v1/profiles",
        json={"name": "ChatGPT · 防封稳定窗", "social_platform": "chatgpt"},
    ).json()["data"]
    li_win = api.post(
        "/api/v1/profiles",
        json={"name": "LinkedIn · B2B 品牌号", "social_platform": "shopify"},
    ).json()["data"]

    dash2 = api.get("/api/v1/scraper-ops/dashboard").json()["data"]
    elig_ids = {p["id"] for p in dash2["eligible_profiles"]}
    assert ai_win["id"] not in elig_ids
    li_entry = next(p for p in dash2["eligible_profiles"] if p["id"] == li_win["id"])
    assert li_entry["social_platform"] == "linkedin"

    monkeypatch.setattr(cdp, "navigate", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(
        cdp,
        "snapshot",
        lambda *_a, **_k: {
            "url": "https://acme-hardware.io/contact",
            "title": "Acme Hardware | Contact Us",
            "text": "Wholesale & OEM inquiries: sales@acme-hardware.io · Tel +1 415-555-0199",
            "elements": [],
        },
    )
    url_cap = api.post(
        "/api/v1/scraper-ops/capture-live",
        json={"profile_id": scout_win["id"], "target_url": "acme-hardware.io/contact", "template_key": "b2b_lead_directory"},
    ).json()["data"]
    assert url_cap["saved"] is True
    assert "sales@acme-hardware.io" in url_cap["emails"]

    # 6. Auto-named single/batch job creation + pagination expansion + keyword search + AI/Markdown/Screenshot
    paged_job = api.post(
        "/api/v1/scraper-ops/jobs",
        json={"template_key": "list_table_items", "target_urls": "https://example.com/list?page={1..4}"},
    ).json()["data"]
    assert len(paged_job["target_urls"]) == 4
    assert paged_job["target_urls"][-1] == "https://example.com/list?page=4"

    kw_job = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "source_mode": "search",
            "search_platform": "google",
            "keywords": "portable monitor wholesale\ndesk dock supplier",
            "template_key": "ai_prompt",
            "ai_prompt": "提取套餐价格和合作邮箱",
            "follow_sublinks": True,
            "max_sublinks": 2,
            "save_markdown": True,
            "save_screenshot": True,
        },
    )
    assert kw_job.status_code == 201
    kw_data = kw_job.json()["data"]
    assert len(kw_data["target_urls"]) == 2
    assert "google.com/search" in kw_data["target_urls"][0]

    import base64
    tiny_png = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").decode("ascii")
    monkeypatch.setattr(cdp, "screenshot", lambda *_a, **_k: {"data_base64": tiny_png, "mime_type": "image/png"})
    monkeypatch.setattr(
        launcher,
        "launch",
        lambda pid, **_k: {"profile_id": pid, "session_id": f"sess_{pid}", "state": "running"},
    )
    monkeypatch.setattr(
        cdp,
        "snapshot",
        lambda *_a, **_k: {
            "url": "https://supplier-demo.io/pricing",
            "title": "Supplier Demo Pricing",
            "text": "套餐价格：$49/mo · 商务邮箱：hi@supplier-demo.io · 支持全球一件代发。",
            "elements": [{"href": "https://supplier-demo.io/about"}],
        },
    )
    run_kw = api.post(f"/api/v1/scraper-ops/jobs/{kw_data['id']}/run", json={}).json()["data"]
    assert run_kw["status"] == "completed"
    assert run_kw["captured_count"] >= 2  # search page + followed sublink!

    md_exp = api.get(f"/api/v1/scraper-ops/records/export.md?job_id={kw_data['id']}")
    assert md_exp.status_code == 200
    assert "hi@supplier-demo.io" in md_exp.text

    recs_kw = api.get(f"/api/v1/scraper-ops/records?job_id={kw_data['id']}").json()["data"]
    shot_file = recs_kw[0]["data"].get("screenshot_file")
    assert shot_file and shot_file.startswith("shot_")
    shot_resp = api.get(f"/api/v1/scraper-ops/screenshots/{shot_file}")
    assert shot_resp.status_code == 200

    html = api.get("/").text
    tokens_css = api.get("/styles/tokens.css").text
    assert "/styles/tokens.css" in html
    assert "[hidden] { display: none !important; }" in tokens_css
    for expected in (
        'id="page-scraper-hub"',
        'id="page-scraper-results"',
        'id="sjSourceModeTabs"',
        "按关键词搜索",
        "抓目录子链接",
        "AI 按要求自由提取",
        "导出全部 Excel",
    ):
        assert expected in html
    for forbidden in ("零 Runtime.enable", "无痕隔离域", "运行波次", "轮转数据采集工作台", "提取网页快照", 'id="page-scraper-live"'):
        assert forbidden not in html


def test_email_window_platforms_credentials_and_isolation(api):
    from moltskin.services.core import social_accounts

    # 1. Domain matching & alias normalization for email providers
    assert social_accounts.parse_platforms("gmail,hotmail,proton,yahoo,webmail") == [
        "gmail",
        "outlook",
        "protonmail",
        "yahoo",
        "email",
    ]
    assert social_accounts.match_platform_for_url("https://mail.google.com/mail/u/0/#inbox") == "gmail"
    assert social_accounts.match_platform_for_url("https://outlook.live.com/mail/0/") == "outlook"
    assert social_accounts.match_platform_for_url("https://login.microsoftonline.com/common/oauth2") == "outlook"
    assert social_accounts.match_platform_for_url("https://mail.proton.me/u/0/inbox") == "protonmail"
    assert social_accounts.match_platform_for_url("https://mail.yahoo.com/d/folders/1") == "yahoo"
    assert social_accounts.match_platform_for_url("https://exmail.qq.com/login") == "email"

    # 2. Dedicated Gmail window + multi-platform window (TikTok + Outlook)
    gmail_win = api.post(
        "/api/v1/profiles",
        json={
            "name": "Gmail · 商务主邮箱",
            "social_platform": "gmail",
            "account_username": "ops@brand.io",
            "account_password": "SecretMailPassword!1",
        },
    )
    assert gmail_win.status_code == 201
    gp = gmail_win.json()["data"]
    assert gp["social_platform"] == "gmail"
    assert gp["social_platforms"] == ["gmail"]

    combo_win = api.post(
        "/api/v1/profiles",
        json={
            "name": "TikTok + Outlook 运营窗",
            "social_platform": "tiktok,outlook",
            "social_credentials": {
                "tiktok": {"username": "@desk_creator", "password": "TikTokPass!1"},
                "outlook": {"username": "creator@outlook.com", "password": "OutlookPass!2"},
            },
        },
    )
    assert combo_win.status_code == 201
    cp = combo_win.json()["data"]
    assert cp["social_platforms"] == ["tiktok", "outlook"]

    # 3. Dedicated email window is excluded from E-commerce stores AND auto-scraper pools
    ec_dash = api.get("/api/v1/ecommerce-ops/dashboard").json()["data"]
    ec_ids = {s["id"] for s in ec_dash["stores"]}
    assert gp["id"] not in ec_ids

    scr_dash = api.get("/api/v1/scraper-ops/dashboard").json()["data"]
    scr_pool_ids = {p["id"] for p in scr_dash["eligible_profiles"]}
    assert gp["id"] not in scr_pool_ids
    assert cp["id"] in scr_pool_ids  # multi-platform social+email window remains usable for social scraping

    # 4. Both panel shell + modular JS and workbench.html contain all 5 email vector icons & labels
    from pathlib import Path
    html = api.get("/").text
    social_js = api.get("/js/social-suite.js").text
    profiles_js = api.get("/js/profiles.js").text
    wb_html = (Path(__file__).resolve().parents[1] / "web" / "workbench.html").read_text(encoding="utf-8")
    for expected in ('id="b-gmail"', 'id="b-outlook"', 'id="b-protonmail"', 'id="b-yahoo"', 'id="b-email"'):
        assert expected in html
    assert "企业邮箱" in social_js
    assert "创建独立邮箱窗口" in profiles_js
    for wb_expected in ("gmail:", "outlook:", "protonmail:", "yahoo:", "email:", "https://mail.google.com/"):
        assert wb_expected in wb_html


def test_scraper_multi_platform_site_cli_hub_endpoints_and_ui(api, monkeypatch):
    from moltskin import site_cli

    # 1. Directory endpoint returns 12 platforms, 193 actions, and enriched Chinese metadata
    dir_resp = api.get("/api/v1/scraper-ops/site-cli/directory")
    assert dir_resp.status_code == 200
    dir_data = dir_resp.json()["data"]
    assert dir_data["platforms_count"] == 12
    assert dir_data["actions_count"] == 193
    site_keys = {s["platform"] for s in dir_data["sites"]}
    assert "xhs" not in site_keys and "bilibili" not in site_keys
    yt_site = next(s for s in dir_data["sites"] if s["platform"] == "youtube")
    assert any(m["key"] == "channel" and m["label"] == "频道作品与粉丝" for m in yt_site["actions_meta"])
    all_meta = [m for s in dir_data["sites"] for m in s["actions_meta"]]
    assert len(all_meta) == 193
    assert all(m["category"] in {c["key"] for c in dir_data["categories"]} for m in all_meta)
    assert all(m["route"] in ("api", "browser") and m["login"] in ("none", "recommended", "required") for m in all_meta)
    hn_top = next(m for s in dir_data["sites"] if s["platform"] == "hn" for m in s["actions_meta"] if m["key"] == "top")
    assert hn_top["route"] == "api" and hn_top["requires_query"] is False and hn_top["endpoint"] == "/site/hn/top"
    x_home = next(m for s in dir_data["sites"] if s["platform"] == "x" for m in s["actions_meta"] if m["key"] == "home")
    assert x_home["requires_query"] is False

    # 2. Run endpoint executes site_cli action and returns cli_command + markdown_preview
    monkeypatch.setattr(
        site_cli,
        "run_site_action",
        lambda _sess, platform, action, **kw: {
            "platform": platform,
            "action": action,
            "query": kw.get("query", ""),
            "mode": "isolated_browser",
            "elapsed_ms": 185,
            "profile": "YouTube · 频道主号",
            "url": "https://www.youtube.com/@JeffSu/videos",
            "title": "Jeff Su - YouTube",
            "profile_meta": {"name": "Jeff Su", "subscribers": "1.28M subscribers", "videos": "290 videos"},
            "count": 2,
            "items": [
                {"title": "Master AI Agents in 15 Minutes", "url": "https://www.youtube.com/watch?v=abc1", "views": "320K views"},
                {"title": "Prompt Engineering Workflow", "url": "https://www.youtube.com/watch?v=abc2", "views": "190K views"},
            ],
        },
    )
    run_resp = api.post(
        "/api/v1/scraper-ops/site-cli/run",
        json={"platform": "youtube", "action": "channel", "query": "@JeffSu", "limit": 8},
    )
    assert run_resp.status_code == 200
    run_data = run_resp.json()["data"]
    assert run_data["elapsed_ms"] == 185
    assert 'moltskin-browser site youtube channel "@JeffSu"' in run_data["cli_command"]
    assert "Master AI Agents in 15 Minutes" in run_data["markdown_preview"]

    # 3. Save-records endpoint persists creator meta + items into scraper_records for CSV/MD export
    save_resp = api.post("/api/v1/scraper-ops/site-cli/save-records", json=run_data)
    assert save_resp.status_code == 201
    save_data = save_resp.json()["data"]
    assert save_data["saved_count"] == 3  # 1 profile_meta + 2 video items
    assert "YouTube" in save_data["job_name"]

    csv_exp = api.get(f"/api/v1/scraper-ops/records/export.csv?job_id={save_data['job_id']}")
    assert csv_exp.status_code == 200
    assert "Master AI Agents in 15 Minutes" in csv_exp.text

    # 4. Panel shell + modular ws-scraper.js expose #page-scraper-cli without breaking CSP
    html = api.get("/").text
    ws_js = api.get("/ext/scraper/js/ws-scraper.js").text
    for expected in ('id="page-scraper-cli"', 'id="scliPlatformGrid"', 'id="scliEndpointGrid"', 'id="scliDrawer"', 'id="scliRunBtn"', "采集接口市场"):
        assert expected in html
    assert "loadScraperCliHub" in ws_js
    assert "onclick=" not in html







