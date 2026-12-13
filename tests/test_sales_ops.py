"""Offline unit, API, deduplication & security tests for Sales & High-Value Social Inquiry Workspace."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from moltskin.services.core import db, sales_ops, security
from moltskin.services.core.main import app


def test_parse_high_value_social_lead_text(data_dir: Path):
    db.init_db()
    sample = (
        "Alex Chen - Founder @ NovaAudio | 120K followers\n"
        "Looking for OEM supplier, MOQ 500, budget $15k\n"
        "WhatsApp +1 415-888-9000 | alex@novaaudio.io\n"
        "https://www.linkedin.com/in/alexchen-nova"
    )
    parsed = sales_ops.parse_lead_text(sample)
    assert parsed["name"] == "Alex Chen"
    assert parsed["role_title"] == "Founder"
    assert parsed["company"] == "NovaAudio"
    assert parsed["email"] == "alex@novaaudio.io"
    assert parsed["channel"] == "whatsapp"
    assert parsed["followers_count"] == 120_000
    assert parsed["estimated_value"] == 15_000.0
    assert parsed["intent_tier"] == "S"
    assert "高客单" in parsed["tags"]
    assert "决策人" in parsed["tags"]
    assert "明确询盘" in parsed["tags"]


def test_sales_ops_crud_cross_window_conflicts_scraper_csv_and_acl(data_dir: Path):
    db.init_db()
    master = security.get_token()
    hdr_admin = {"Authorization": f"Bearer {master}"}

    with TestClient(app) as client:
        # Create two distinct fingerprint windows
        p1 = client.post("/api/v1/profiles", json={"name": "LinkedIn-US-01"}, headers=hdr_admin).json()["data"]["id"]
        p2 = client.post("/api/v1/profiles", json={"name": "WhatsApp-EU-02"}, headers=hdr_admin).json()["data"]["id"]

        # 1. Create high-value lead bound to window p1 (also verify javascript: URL is rejected/stripped)
        r1 = client.post(
            "/api/v1/sales-ops/leads",
            json={
                "name": "Elena Rostova",
                "company": "Nordic Home",
                "role_title": "Head of Procurement",
                "channel": "linkedin",
                "social_handle": "@elena_nordic",
                "email": "elena@nordichome.se",
                "whatsapp": "+46 70 123 4567",
                "profile_id": p1,
                "intent_tier": "S",
                "estimated_value": 25000,
                "conversation_url": "javascript:alert(1)",
                "profile_url": "https://www.linkedin.com/in/elena-nordic",
                "next_followup_at": "2020-01-01T00:00:00Z",
                "last_message_snippet": "Interested in 1000 units custom packaging.",
            },
            headers=hdr_admin,
        )
        assert r1.status_code == 201
        lead1 = r1.json()["data"]
        assert lead1["profile_id"] == p1
        assert lead1["overdue"] is True
        # Unsafe javascript: URL stripped; falls back to validated profile_url
        assert lead1["conversation_url"] == "https://www.linkedin.com/in/elena-nordic"
        assert lead1["conflict_count"] == 0

        # 2. Create a second lead on window p2 with the same email -> triggers cross-window anti-duplicate alert
        r2 = client.post(
            "/api/v1/sales-ops/leads",
            json={
                "name": "Elena (WA)",
                "channel": "whatsapp",
                "email": "ELENA@nordichome.se",
                "profile_id": p2,
                "intent_tier": "A",
            },
            headers=hdr_admin,
        )
        assert r2.status_code == 201
        lead2 = r2.json()["data"]
        assert lead2["conflict_count"] == 1
        assert lead2["conflicts"][0]["lead_id"] == lead1["id"]
        assert lead2["conflicts"][0]["profile_id"] == p1

        # 3. Log outbound follow-up activity -> automatically advances stage from new -> chatting
        r_act = client.post(
            f"/api/v1/sales-ops/leads/{lead1['id']}/activities",
            json={"kind": "dm", "direction": "outbound", "content": "Sent MOQ 500 quote sheet."},
            headers=hdr_admin,
        )
        assert r_act.status_code == 201
        updated1 = r_act.json()["data"]
        assert updated1["stage"] == "chatting"
        assert updated1["contact_count"] == 1
        assert len(updated1["activities"]) >= 2

        # 4. Generate offline AI fallback drafts in EN and ZH
        r_draft_en = client.post(
            f"/api/v1/sales-ops/leads/{lead1['id']}/draft-reply",
            json={"scenario": "icebreaker", "language": "en", "offer_context": "7-day sample turnaround"},
            headers=hdr_admin,
        )
        assert r_draft_en.status_code == 200
        assert "Elena Rostova" in r_draft_en.json()["data"]["draft"]
        assert "7-day sample turnaround" in r_draft_en.json()["data"]["draft"]

        r_draft_zh = client.post(
            f"/api/v1/sales-ops/leads/{lead1['id']}/draft-reply",
            json={"scenario": "quote_offer", "language": "zh"},
            headers=hdr_admin,
        )
        assert r_draft_zh.status_code == 200
        assert "Elena Rostova" in r_draft_zh.json()["data"]["draft"]

        # 5. Seed scraper job + records and test 1-click deduplicated import
        now = db.now()
        with db.session() as conn:
            conn.execute(
                "INSERT INTO scraper_jobs(id, name, template_key, status, created_at, updated_at) VALUES (?, ?, 'kol_contact', 'completed', ?, ?)",
                ("sj_sales_test", "LinkedIn Founders Batch", now, now),
            )
            conn.execute(
                "INSERT INTO scraper_records(id, job_id, source_url, profile_id, data_json, captured_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "sr_1",
                    "sj_sales_test",
                    "https://www.linkedin.com/in/marcus-ceo",
                    p1,
                    json.dumps({"name": "Marcus Vance", "role": "CEO", "email": "marcus@vancebrand.io", "followers": "85K"}),
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO scraper_records(id, job_id, source_url, profile_id, data_json, captured_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "sr_2",
                    "sj_sales_test",
                    "https://www.instagram.com/tiny_no_contact",
                    p1,
                    json.dumps({"name": "Small Account", "followers": "500"}),
                    now,
                ),
            )

        r_imp = client.post(
            "/api/v1/sales-ops/import-scraper",
            json={"job_id": "sj_sales_test", "only_with_contact": True, "min_followers": 10000},
            headers=hdr_admin,
        )
        assert r_imp.status_code == 200
        assert r_imp.json()["data"]["created"] == 1
        assert r_imp.json()["data"]["skipped_filtered"] == 1

        # Re-importing the same scraper job skips duplicate cleanly
        r_imp2 = client.post(
            "/api/v1/sales-ops/import-scraper",
            json={"job_id": "sj_sales_test", "only_with_contact": True},
            headers=hdr_admin,
        )
        assert r_imp2.status_code == 200
        assert r_imp2.json()["data"]["created"] == 0
        assert r_imp2.json()["data"]["skipped_duplicate"] == 1

        # 6. CSV import & export roundtrip
        csv_bytes = (
            "\ufeffname,company,role_title,channel,email,estimated_value\n"
            "Kenji Sato,TokyoTech,Founder,x,kenji@tokyotech.jp,12000\n"
            "Elena Dup,Nordic,Buyer,email,elena@nordichome.se,5000\n"
        ).encode("utf-8")
        r_csv = client.post(
            "/api/v1/sales-ops/import-csv",
            files={"file": ("leads.csv", csv_bytes, "text/csv")},
            data={"profile_id": p1},
            headers=hdr_admin,
        )
        assert r_csv.status_code == 200
        assert r_csv.json()["data"]["created"] == 1
        assert r_csv.json()["data"]["skipped_duplicate"] == 1

        r_exp = client.get("/api/v1/sales-ops/export-csv", headers=hdr_admin)
        assert r_exp.status_code == 200
        assert "Kenji Sato" in r_exp.text
        assert "Elena Rostova" in r_exp.text

        # 7. Overview funnel metrics
        r_ov = client.get("/api/v1/sales-ops/overview", headers=hdr_admin)
        assert r_ov.status_code == 200
        summary = r_ov.json()["data"]["summary"]
        assert summary["total"] == 4
        assert summary["overdue"] == 1
        assert summary["conflict_leads"] == 2
        assert summary["tier_s"] >= 2

        # 8. Security: read-only cannot mutate; per-profile ACL blocks unallowed window actions
        tok_ro = client.post(
            "/api/v1/auth/tokens",
            json={"name": "ro", "scopes": ["read-only"]},
            headers=hdr_admin,
        ).json()["data"]["token"]
        assert client.get("/api/v1/sales-ops/overview", headers={"Authorization": f"Bearer {tok_ro}"}).status_code == 200
        assert client.post(
            "/api/v1/sales-ops/leads",
            json={"name": "Blocked"},
            headers={"Authorization": f"Bearer {tok_ro}"},
        ).status_code == 403

        tok_p2_only = client.post(
            "/api/v1/auth/tokens",
            json={"name": "p2-only", "scopes": ["browser-control"], "profile_ids": [p2]},
            headers=hdr_admin,
        ).json()["data"]["token"]
        assert client.post(
            f"/api/v1/sales-ops/leads/{lead1['id']}/open-chat",
            json={},
            headers={"Authorization": f"Bearer {tok_p2_only}"},
        ).status_code == 403
        assert client.post(
            "/api/v1/sales-ops/scan-window",
            json={"profile_id": p1},
            headers={"Authorization": f"Bearer {tok_p2_only}"},
        ).status_code == 403


def test_sales_ops_window_scan_open_chat_and_fill_reply_signatures(data_dir: Path, monkeypatch):
    """Verify scan_window_for_leads, open_lead_chat & fill_reply_to_window match real cdp.py signatures."""
    db.init_db()
    master = security.get_token()
    hdr_admin = {"Authorization": f"Bearer {master}"}

    with TestClient(app) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "LinkedIn-VIP"}, headers=hdr_admin).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'running' WHERE id = ?", (p1,))

        lead = client.post(
            "/api/v1/sales-ops/leads",
            json={
                "name": "Sophia Lin",
                "company": "Apex Labs",
                "channel": "linkedin",
                "profile_id": p1,
                "conversation_url": "https://www.linkedin.com/messaging/thread/abc123/",
            },
            headers=hdr_admin,
        ).json()["data"]

        calls: dict[str, list] = {"snapshot": [], "list_pages": [], "activate_page": [], "new_page": [], "fill": [], "focus": []}

        def fake_snapshot(profile_dir, *, target_id="", max_elements=120, include_text=True, text_offset=0, requested_fields=None):
            calls["snapshot"].append({"max_elements": max_elements, "include_text": include_text})
            return {
                "target_id": "t_live",
                "url": "https://www.linkedin.com/in/sophia-ceo/",
                "title": "Sophia Lin - CEO at Apex Labs | LinkedIn",
                "text": "Founder & CEO at Apex Labs. 95K followers. Email sophia@apexlabs.io or @sophia_apex",
                "elements": [
                    {"selector": 'input[placeholder="Search"]', "tag": "input", "type": "search", "role": "searchbox", "label": "Search", "value": ""},
                    {"selector": 'div[role="textbox"][aria-label="Write a message"]', "tag": "div", "role": "textbox", "label": "Write a message", "value": ""},
                ],
            }

        def fake_list_pages(profile_dir):
            calls["list_pages"].append(str(profile_dir))
            return [
                {"target_id": "different", "url": "https://www.linkedin.com/messaging/thread/abc1234/"},
                {"target_id": "t_chat_99", "url": "https://www.linkedin.com/messaging/thread/abc123/"},
            ]

        def fake_activate_page(profile_dir, target_id=""):
            calls["activate_page"].append(target_id)
            return {"target_id": target_id, "activated": True}

        def fake_new_page(profile_dir, url="about:blank", *, background=True):
            calls["new_page"].append((url, background))
            return {"target_id": "t_new_1", "url": url}

        def fake_fill(profile_dir, selector, value, *, target_id="", clear=True, submit=False, humanize_input=True, speed=1.0):
            calls["fill"].append({"selector": selector, "value": value, "clear": clear, "submit": submit})
            return {"filled": True}

        from moltskin.services.core import cdp, window_manager

        monkeypatch.setattr(cdp, "snapshot", fake_snapshot)
        monkeypatch.setattr(cdp, "list_pages", fake_list_pages)
        monkeypatch.setattr(cdp, "activate_page", fake_activate_page)
        monkeypatch.setattr(cdp, "new_page", fake_new_page)
        monkeypatch.setattr(cdp, "fill", fake_fill)
        monkeypatch.setattr(window_manager, "bring_profile_to_front", lambda d: calls["focus"].append(str(d)))

        # 1) Scan running window uses real cdp.snapshot kwargs & finds primary + extra email/handle
        r_scan = client.post("/api/v1/sales-ops/scan-window", json={"profile_id": p1}, headers=hdr_admin)
        assert r_scan.status_code == 200
        scan_data = r_scan.json()["data"]
        assert scan_data["channel"] == "linkedin"
        assert len(scan_data["candidates"]) >= 1
        assert scan_data["candidates"][0]["email"] == "sophia@apexlabs.io"

        # 2) Open lead chat reuses existing tab via target_id (not opening duplicate tab)
        r_open = client.post(f"/api/v1/sales-ops/leads/{lead['id']}/open-chat", json={}, headers=hdr_admin)
        assert r_open.status_code == 200
        open_data = r_open.json()["data"]
        assert open_data["navigation"]["reused_tab"] is True
        assert calls["activate_page"] == ["t_chat_99"]
        assert calls["new_page"] == []

        # 3) Fill reply skips the Search bar, targets the message textbox, and never auto-submits
        r_fill = client.post(
            f"/api/v1/sales-ops/leads/{lead['id']}/fill-reply",
            json={"text": "Hi Sophia, loved your recent post!"},
            headers=hdr_admin,
        )
        assert r_fill.status_code == 200
        fill_data = r_fill.json()["data"]
        assert fill_data["auto_sent"] is False
        assert fill_data["selector"] == 'div[role="textbox"][aria-label="Write a message"]'
        assert calls["fill"] == [{
            "selector": 'div[role="textbox"][aria-label="Write a message"]',
            "value": "Hi Sophia, loved your recent post!",
            "clear": False,
            "submit": False,
        }]


def test_social_radar_chat_sync_three_options_and_outreach_rhythm(data_dir: Path, monkeypatch):
    """End-to-end test for Social Radar, Multi-Window Chat Sync, 3-Style AI Replies, 48h Rhythm & ACL."""
    db.init_db()
    master = security.get_token()
    hdr = {"Authorization": f"Bearer {master}"}

    # Verify real platform radar URL generation for LinkedIn / X / IG / TikTok / YouTube
    assert "linkedin.com/search/results/people/" in sales_ops.build_platform_radar_url(
        "linkedin", "role_profiles", role="Founder", industry="skincare"
    )
    assert "x.com/search?" in sales_ops.build_platform_radar_url(
        "x", "keyword_comments", keywords="looking for OEM supplier"
    )
    assert "instagram.com/explore/search/" in sales_ops.build_platform_radar_url(
        "instagram", "keyword_comments", keywords="dtc brand"
    )
    assert "tiktok.com/search/user?" in sales_ops.build_platform_radar_url(
        "tiktok", "role_profiles", role="reviewer", industry="tech"
    )
    assert "youtube.com/results?" in sales_ops.build_platform_radar_url(
        "youtube", "role_profiles", role="channel", industry="smart home"
    )
    assert sales_ops.build_platform_radar_url(
        "x", "keyword_comments", target_url="https://x.com/competitor/status/12345"
    ) == "https://x.com/competitor/status/12345"

    with TestClient(app) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "X · 出海找客号"}, headers=hdr).json()["data"]["id"]
        p2 = client.post("/api/v1/profiles", json={"name": "IG · 红人合作号"}, headers=hdr).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'running' WHERE id = ?", (p1,))

        from moltskin.services.core import cdp, window_manager

        monkeypatch.setattr(
            cdp,
            "new_page",
            lambda profile_dir, url="about:blank", *, background=True: {"target_id": "t_radar", "url": url},
        )
        monkeypatch.setattr(
            cdp,
            "snapshot",
            lambda profile_dir, **kwargs: {
                "target_id": "t_radar",
                "url": "https://x.com/search?q=looking+for+OEM+supplier&f=live",
                "title": "looking for OEM supplier - X",
                "text": (
                    "Maya Brooks\nFounder at HaloHome · 85K followers\n"
                    "Looking for OEM supplier for smart lamps, MOQ 500, budget $20k, maya@halohome.co\n"
                    "Liam Carter\nHead of Procurement at VoltGear\n"
                    "Anyone recommend a reliable private label manufacturer?\n"
                ),
                "elements": [
                    {"href": "https://x.com/mayabrooks", "label": "Maya Brooks", "tag": "a"},
                    {"href": "https://x.com/liamcarter", "label": "Liam Carter", "tag": "a"},
                ],
            },
        )
        monkeypatch.setattr(window_manager, "bring_profile_to_front", lambda _d: None)
        # Skip sleep during unit test
        from moltskin.services.core.sales_ops import radar as radar_mod
        monkeypatch.setattr(radar_mod.time, "sleep", lambda _s: None)

        # 1) Launch Social Radar -> discovers 2 high-value candidates with explicit signal_reasons & suggested_opener
        r_rad = client.post(
            "/api/v1/sales-ops/radar/run",
            json={
                "profile_id": p1,
                "channel": "x",
                "mode": "keyword_comments",
                "keywords": "looking for OEM supplier",
                "only_high_value": True,
            },
            headers=hdr,
        )
        assert r_rad.status_code == 200
        rad = r_rad.json()["data"]
        assert rad["found"] >= 2
        assert rad["saved"] >= 2
        maya = next(c for c in rad["candidates"] if "Maya" in c["name"])
        assert maya["intent_tier"] == "S"
        assert maya["signal_reasons"]
        assert maya["suggested_opener"]

        # 2) Accept Maya into Outreach Queue; Skip Liam -> verify candidate pool updates cleanly
        r_acc = client.post(
            f"/api/v1/sales-ops/radar/candidates/{maya['id']}/accept",
            json={"profile_id": p1, "stage": "to_contact"},
            headers=hdr,
        )
        assert r_acc.status_code == 200
        lead = r_acc.json()["data"]
        assert lead["pending_icebreak"] is True
        assert lead["rhythm_bucket"] == "pending_icebreak"

        liam = next(c for c in rad["candidates"] if "Liam" in c["name"])
        assert client.post(f"/api/v1/sales-ops/radar/candidates/{liam['id']}/skip", json={}, headers=hdr).status_code == 200

        # 3) Generate 3 distinct AI reply options + translate fallback
        r_opts = client.post(
            f"/api/v1/sales-ops/leads/{lead['id']}/reply-options",
            json={"scenario": "icebreaker", "language": "en", "offer_context": "7-day sampling"},
            headers=hdr,
        )
        assert r_opts.status_code == 200
        opts = r_opts.json()["data"]["options"]
        assert len(opts) == 3
        assert all(o["style"] and o["text"] for o in opts)

        r_tr = client.post("/api/v1/sales-ops/translate", json={"text": "你好，方便发下样品吗？", "target_language": "en"}, headers=hdr)
        assert r_tr.status_code == 200
        assert r_tr.json()["data"]["translated"]

        # 4) Complete icebreak -> advances stage to chatting & arms automatic 48h follow-up
        r_ice = client.post(
            f"/api/v1/sales-ops/leads/{lead['id']}/complete-icebreak",
            json={"message": opts[0]["text"], "fill_window": False},
            headers=hdr,
        )
        assert r_ice.status_code == 200
        after_ice = r_ice.json()["data"]["lead"]
        assert after_ice["stage"] == "chatting"
        assert after_ice["pending_icebreak"] is False
        assert after_ice["last_outbound_at"]
        assert after_ice["next_followup_at"]

        # A page snapshot cannot tell a customer's message from our reply or a menu.
        url = "https://x.com/messages/thread-maya"
        before = sales_ops.update_lead(lead["id"], {"conversation_url": url})
        endpoint = f"/api/v1/sales-ops/leads/{lead['id']}/sync-messages"
        snap = {"target_id": "t_dm", "url": url, "text": "Home\nOrder history\nYou: I'll send a quote."}
        calls = []

        def snapshot(profile_dir, **kwargs):
            calls.append(kwargs["target_id"])
            return snap

        monkeypatch.setattr(cdp, "snapshot", snapshot)
        assert client.post(endpoint, json={}, headers=hdr).status_code == 422
        body = {"profile_id": p1, "target_id": "t_dm"}
        assert client.post(endpoint, json={**body, "profile_id": p2}, headers=hdr).status_code == 422
        assert not calls
        preview = client.post(endpoint, json=body, headers=hdr).json()["data"]
        assert calls == ["t_dm"]
        assert preview["synced_count"] == 0 and preview["preview"] == snap["text"]
        assert preview["lead"]["needs_reply"] is False
        term = client.post("/api/v1/sales-ops/terminal/exec", json={
            **body, "lead_id": lead["id"], "command": "sync",
        }, headers=hdr)
        assert term.status_code == 200 and "Order history" in term.json()["data"]["output"]
        snap["url"] = url + "-other"
        assert client.post(endpoint, json=body, headers=hdr).status_code == 422
        snap.update(url=url, target_id="other")
        assert client.post(endpoint, json=body, headers=hdr).status_code == 422
        after = sales_ops.get_lead(lead["id"])
        for field in ("activities", "contact_count", "last_inbound_at", "conversation_url", "updated_at"):
            assert after[field] == before[field]

        note_api = f"/api/v1/sales-ops/leads/{lead['id']}/activities"
        note = {"kind": "note", "direction": "internal", "content": "Reviewed", "profile_id": p1,
                "window_source": {"target_id": "t_dm", "url": url, "conversation_url": url}}
        assert client.post(note_api, json={**note, "direction": "inbound"}, headers=hdr).status_code == 422
        sales_ops.update_lead(lead["id"], {"conversation_url": url + "-changed"})
        assert client.post(note_api, json=note, headers=hdr).status_code == 422
        assert sales_ops.get_lead(lead["id"])["activities"] == before["activities"]

        # 6) Per-Profile ACL enforced on radar/run, sync-messages & complete-icebreak
        tok_p2_only = client.post(
            "/api/v1/auth/tokens",
            json={"name": "p2-restricted", "scopes": ["browser-control"], "profile_ids": [p2]},
            headers=hdr,
        ).json()["data"]["token"]
        h2 = {"Authorization": f"Bearer {tok_p2_only}"}
        assert client.post("/api/v1/sales-ops/radar/run", json={"profile_id": p1, "keywords": "oem"}, headers=h2).status_code == 403
        assert client.post(f"/api/v1/sales-ops/leads/{lead['id']}/sync-messages", json={}, headers=h2).status_code == 403
        assert client.post(f"/api/v1/sales-ops/leads/{lead['id']}/complete-icebreak", json={"message": "hi"}, headers=h2).status_code == 403


def test_sales_window_terminal_commands_refs_and_acl(data_dir: Path, monkeypatch):
    """Verify the integrated Window Terminal executes safe CDP commands, @N refs, grab --save, ai, note & ACL."""
    db.init_db()
    master = security.get_token()
    hdr = {"Authorization": f"Bearer {master}"}

    with TestClient(app) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "LinkedIn-Term"}, headers=hdr).json()["data"]["id"]
        p2 = client.post("/api/v1/profiles", json={"name": "Other-Win"}, headers=hdr).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'running' WHERE id = ?", (p1,))

        lead = client.post(
            "/api/v1/sales-ops/leads",
            json={"name": "Elena Term", "company": "Nordic", "channel": "linkedin", "profile_id": p1},
            headers=hdr,
        ).json()["data"]

        from moltskin.services.core import cdp

        ops_log: list[tuple] = []
        monkeypatch.setattr(cdp, "list_pages", lambda _d: [{"target_id": "t1", "title": "LinkedIn Messaging", "url": "https://www.linkedin.com/messaging/"}])
        monkeypatch.setattr(
            cdp,
            "snapshot",
            lambda _d, **kw: {
                "target_id": "t1",
                "title": "Elena Term | LinkedIn",
                "url": "https://www.linkedin.com/in/elena-term/",
                "text": "Elena Term\nHead of Procurement at Nordic · looking for OEM supplier · elena@nordic.se",
                "elements": [
                    {"selector": 'button[aria-label="Message"]', "tag": "button", "label": "Message"},
                    {"selector": 'div[role="textbox"]', "tag": "div", "label": "Write a message"},
                    {"href": "https://www.linkedin.com/in/elena-term", "tag": "a", "label": "Elena Term"},
                ],
            },
        )
        monkeypatch.setattr(cdp, "click", lambda _d, sel, **kw: ops_log.append(("click", sel)))
        monkeypatch.setattr(cdp, "fill", lambda _d, sel, val, **kw: ops_log.append(("fill", sel, val, kw.get("submit"))))
        monkeypatch.setattr(cdp, "scroll", lambda _d, **kw: ops_log.append(("scroll", kw.get("delta_y"))))

        # 1) help + status
        assert "snap" in client.post("/api/v1/sales-ops/terminal/exec", json={"command": "help"}, headers=hdr).json()["data"]["output"]
        st = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "status", "lead_id": lead["id"]}, headers=hdr)
        assert st.status_code == 200
        assert "LinkedIn Messaging" in st.json()["data"]["output"]

        # 2) snap -> populates @1 / @2 refs -> click @1 & fill @2 (never auto-submits)
        sn = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "snap", "lead_id": lead["id"]}, headers=hdr)
        assert sn.status_code == 200
        assert "@1" in sn.json()["data"]["output"]
        assert client.post("/api/v1/sales-ops/terminal/exec", json={"command": "click @1", "lead_id": lead["id"]}, headers=hdr).status_code == 200
        assert client.post("/api/v1/sales-ops/terminal/exec", json={"command": "fill @2 Hi Elena!", "lead_id": lead["id"]}, headers=hdr).status_code == 200
        assert client.post("/api/v1/sales-ops/terminal/exec", json={"command": "scroll down", "lead_id": lead["id"]}, headers=hdr).status_code == 200
        assert ops_log == [
            ("click", 'button[aria-label="Message"]'),
            ("fill", 'div[role="textbox"]', "Hi Elena!", False),
            ("scroll", 650.0),
        ]

        # 3) grab --save -> stores discovered candidate into Social Radar
        gr = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "grab --save", "lead_id": lead["id"]}, headers=hdr)
        assert gr.status_code == 200
        assert gr.json()["data"]["refresh_radar"] is True

        # 4) ai & note commands
        ai_r = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "ai 报价", "lead_id": lead["id"]}, headers=hdr)
        assert ai_r.status_code == 200
        assert len(ai_r.json()["data"]["ai_options"]) == 3

        nt = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "note 周五前发 1000 件阶梯报价", "lead_id": lead["id"]}, headers=hdr)
        assert nt.status_code == 200
        assert nt.json()["data"]["refresh_lead"] is True

        # 5) Unknown command -> clean 422; Per-profile ACL blocks unauthorized token
        assert client.post("/api/v1/sales-ops/terminal/exec", json={"command": "rm -rf /", "lead_id": lead["id"]}, headers=hdr).status_code == 422

        tok_p2 = client.post(
            "/api/v1/auth/tokens",
            json={"name": "p2-only", "scopes": ["browser-control"], "profile_ids": [p2]},
            headers=hdr,
        ).json()["data"]["token"]
        assert client.post(
            "/api/v1/sales-ops/terminal/exec",
            json={"command": "snap", "lead_id": lead["id"]},
            headers={"Authorization": f"Bearer {tok_p2}"},
        ).status_code == 403


def test_sales_window_first_inbox_capture_and_auto_save(data_dir: Path, monkeypatch):
    """Verify window-first terminal `inbox` / `capture` and `scan-window` auto_save deduplication."""
    db.init_db()
    master = security.get_token()
    hdr = {"Authorization": f"Bearer {master}"}

    with TestClient(app) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "LinkedIn-Sales-01"}, headers=hdr).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'running', social_platform = 'linkedin' WHERE id = ?", (p1,))

        from moltskin.services.core import cdp

        navigated: list[str] = []
        monkeypatch.setattr(cdp, "navigate", lambda _d, url, **kw: navigated.append(url))
        monkeypatch.setattr(
            cdp,
            "snapshot",
            lambda _d, **kw: {
                "target_id": "t_cap",
                "title": "Sophia Lin - Founder @ AuraPack | LinkedIn",
                "url": "https://www.linkedin.com/in/sophia-lin-aurapack/",
                "text": "Sophia Lin\nFounder @ AuraPack · 95K followers · looking for OEM packaging supplier, budget $20k · sophia@aurapack.com",
                "elements": [],
            },
        )

        # 1) `inbox` works with zero leads selected (window-first!)
        r_in = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "inbox", "profile_id": p1}, headers=hdr)
        assert r_in.status_code == 200
        assert navigated == ["https://www.linkedin.com/messaging/"]
        assert r_in.json()["data"]["refresh_live"] is True

        # 2) `scan-window` with auto_save=True creates a bound lead on first click and deduplicates on second
        r_cap1 = client.post("/api/v1/sales-ops/scan-window", json={"profile_id": p1, "auto_save": True}, headers=hdr)
        assert r_cap1.status_code == 200
        d1 = r_cap1.json()["data"]
        assert d1["created"] is True
        assert d1["duplicate"] is False
        assert d1["lead"]["profile_id"] == p1
        assert d1["lead"]["email"] == "sophia@aurapack.com"

        r_cap2 = client.post("/api/v1/sales-ops/scan-window", json={"profile_id": p1, "auto_save": True}, headers=hdr)
        assert r_cap2.status_code == 200
        d2 = r_cap2.json()["data"]
        assert d2["created"] is False
        assert d2["duplicate"] is True
        assert d2["lead"]["id"] == d1["lead"]["id"]

        # 3) Terminal `capture` also deduplicates cleanly against existing lead
        r_term_cap = client.post("/api/v1/sales-ops/terminal/exec", json={"command": "capture", "profile_id": p1}, headers=hdr)
        assert r_term_cap.status_code == 200
        assert r_term_cap.json()["data"]["created_lead_id"] == d1["lead"]["id"]


def test_inquiry_context_and_reminder_priority(data_dir: Path):
    from datetime import datetime, timedelta, timezone

    db.init_db()
    past = datetime.now(timezone.utc) - timedelta(days=4)
    lead = sales_ops.create_lead({
        "name": "Prospect", "stage": "to_contact", "last_message_snippet": "Public bio",
    })
    assert lead["pending_icebreak"] and not lead["needs_reply"]
    assert lead["activities"][0]["direction"] == "internal"
    inquiry = sales_ops.create_lead({
        "name": "Buyer", "channel": "email", "stage": "new",
        "last_inbound_at": past.isoformat(), "last_message_snippet": "Shipping time?",
    })
    assert inquiry["needs_reply"] and not inquiry["pending_icebreak"]
    assert inquiry["activities"][0]["kind"] == "email"
    assert sales_ops.list_leads()["items"][0]["id"] == inquiry["id"]
    sales_ops.create_lead({
        "name": "Archived", "stage": "won", "last_inbound_at": past.isoformat(),
    })
    due = sales_ops.create_lead({
        "name": "Follow up", "stage": "chatting", "last_outbound_at": past.isoformat(),
        "next_followup_at": (past + timedelta(hours=48)).isoformat(),
    })
    assert due["followup_48h"]
    updated = sales_ops.add_activity(due["id"], kind="dm", direction="outbound", content="Latest offer")
    assert not updated["followup_48h"] and not updated["overdue"]
    custom = (past + timedelta(days=9)).isoformat()
    sales_ops.update_lead(due["id"], {"next_followup_at": custom})
    updated = sales_ops.add_activity(due["id"], kind="email", direction="outbound", content="New offer")
    assert updated["next_followup_at"] == custom
    assert sales_ops.list_leads()["summary"]["needs_reply"] == 1


def test_same_company_contacts_do_not_collide_with_legacy_email_domains(data_dir: Path):
    db.init_db()
    sales_ops.create_lead({"name": "A", "email": "a@example.test"})
    sales_ops.create_lead({"name": "B", "email": "b@example.test"})
    with db.session() as conn:
        for row in conn.execute("SELECT id, dedupe_keys_json FROM sales_leads").fetchall():
            old_keys = [*json.loads(row["dedupe_keys_json"]), "domain:example.test"]
            conn.execute("UPDATE sales_leads SET dedupe_keys_json = ? WHERE id = ?", (json.dumps(old_keys), row["id"]))
    assert sales_ops.list_leads()["summary"]["conflict_leads"] == 0
    match = sales_ops.create_lead({"name": "A (second profile)", "email": "A@EXAMPLE.TEST"})
    assert [c["name"] for c in match["conflicts"]] == ["A"]


def test_sales_csv_roundtrip_and_country_codes(data_dir):
    db.init_db()
    original = sales_ops.create_lead({
        "name": "客户, 😊", "currency": "EUR", "estimated_value": 66.5,
        "followers_count": 812, "phone": "+1 (202) 555-0111", "tags": ["测试"],
        "next_followup_at": "2030-01-01T01:20:00Z", "notes": "first\nsecond",
    })
    original = sales_ops.add_activity(original["id"], kind="dm", direction="outbound", content="Test")
    exported = sales_ops.export_leads_csv()
    sales_ops.delete_lead(original["id"])
    assert sales_ops.import_leads_csv(exported.encode())["created"] == 1
    copy = sales_ops.list_leads()["items"][0]
    for key in ("name", "currency", "estimated_value", "followers_count", "phone", "tags", "next_followup_at",
                "contact_count", "last_contacted_at", "last_outbound_at", "rhythm_bucket", "notes"):
        assert original[key] == copy[key], key
    with db.session() as conn:
        conn.execute("UPDATE sales_leads SET dedupe_keys_json=?", (json.dumps(["tel:2025550111"]),))
    res = sales_ops.import_leads_csv(
        "name,phone\nOther,+44 2025550111\nAgain,0044 2025550111\nOriginal,+1 2025550111\n"
    )
    assert (res["created"], res["skipped_duplicate"], res["similar_phone"]) == (1, 2, 1)
    assert all(not item["conflict_count"] for item in sales_ops.list_leads()["items"])
    sales_ops.save_radar_candidates([{
        "name": "Same person", "whatsapp": "+12025550111", "channel": "whatsapp",
    }, {
        "name": "Same suffix", "whatsapp": "+332025550111", "channel": "whatsapp",
    }])
    hits = {row["name"]: row["conflict_count"] for row in sales_ops.list_radar_candidates()}
    assert hits == {"Same person": 1, "Same suffix": 0}
    res = sales_ops.import_leads_csv("name,estimated_value,currency\nEuro,€51,\nMismatch,€2,USD\n")
    assert res["created"] == 1 and res["invalid"] == 1
    assert next(item for item in sales_ops.list_leads()["items"] if item["name"] == "Euro")["currency"] == "EUR"


def test_sales_csv_reports_limit_and_bad_rows(data_dir):
    db.init_db()
    report = sales_ops.import_leads_csv(
        "name,contact_count\nBad,NaN\nTest,3\n" + ",\n" * 2998 + "Beyond,1\n"
    )
    assert report["total"] == 3001 and report["remaining"] == 1
    assert report["invalid"] == 1 and report["invalid_lines"] == [2]
    assert report["skipped_empty"] == 2998 and report["created"] == 1


def test_sales_candidate_filters_before_limiting(data_dir):
    db.init_db()
    sales_ops.save_radar_candidates([{"name": "Early", "channel": "instagram", "intent_tier": "S"}])
    sales_ops.save_radar_candidates([{"name": f"Later {n}", "channel": "x", "intent_tier": "A"} for n in range(120)])
    assert [item["name"] for item in sales_ops.list_radar_candidates(tier="S")] == ["Early"]
    assert sales_ops.list_radar_candidates()[0]["name"] == "Early"


def test_lead_conflicts_match_list_without_building_full_map(data_dir, monkeypatch):
    from moltskin.services.core.sales_ops import store

    db.init_db()
    phone = "+1 202 555 0111"
    email = "test@example.test"
    main = sales_ops.create_lead({"name": "Main", "phone": phone, "email": email})
    sales_ops.create_lead({"name": "Email", "email": email})
    same = sales_ops.create_lead({"name": "Both", "phone": phone, "email": email})
    legacy = sales_ops.create_lead({"name": "Legacy", "phone": phone})
    other = sales_ops.create_lead({"name": "Other prefix", "phone": "+44 2025550111"})
    with db.session() as conn:
        conn.execute("UPDATE sales_leads SET dedupe_keys_json=? WHERE id IN (?, ?)",
                     (json.dumps(["tel:2025550111"]), legacy["id"], other["id"]))
    expected = next(it for it in sales_ops.list_leads()["items"] if it["id"] == main["id"])
    assert [hit["name"] for hit in expected["conflicts"]] == ["Both", "Email", "Legacy"]

    def unexpected(*args, **kwargs):
        raise AssertionError("detail lookup built a global conflict map")

    monkeypatch.setattr(store, "_build_conflicts_map", unexpected)
    fresh = sales_ops.get_lead(main["id"])
    assert fresh["conflicts"] == expected["conflicts"]
    hits = sales_ops.find_conflicts_for_keys(main["dedupe_keys"], exclude_lead_id=main["id"])
    assert [hit["name"] for hit in hits] == ["Legacy", "Both", "Email"]
    assert hits[1]["matched_key"] == f"email:{email}"
    assert hits[1]["lead_id"] == same["id"]
    with db.session() as conn:
        conn.execute("UPDATE sales_leads SET dedupe_keys_json='invalid' WHERE id=?", (legacy["id"],))
    assert sales_ops.get_lead(main["id"])["conflicts"] == expected["conflicts"]


def test_sales_overview_views_load_only_requested_sections(data_dir, monkeypatch):
    db.init_db()
    headers = {"Authorization": f"Bearer {security.get_token()}"}
    endpoint = "/api/v1/sales-ops/overview"
    sales_ops.save_radar_candidates([{"name": f"Pending {n}", "channel": "x"} for n in range(121)])

    def unexpected(*args, **kwargs):
        raise AssertionError("unrequested section loaded")

    with TestClient(app, headers=headers) as client:
        full = client.get(endpoint).json()["data"]
        assert full == client.get(endpoint + "?view=full").json()["data"]
        assert client.get(endpoint + "?view=unknown").status_code == 422
        with monkeypatch.context() as patch:
            patch.setattr(sales_ops, "list_scraper_jobs_for_sales", unexpected)
            patch.setattr(sales_ops, "list_radar_candidates", unexpected)
            patch.setattr(sales_ops, "radar_page", unexpected)
            inbox = client.get(endpoint + "?view=inbox").json()["data"]
            assert inbox["summary"] == full["summary"]
            assert not {"radar_candidates", "scraper_jobs", "radar_presets"} & inbox.keys()
        monkeypatch.setattr(sales_ops, "list_leads", unexpected)
        with monkeypatch.context() as patch:
            patch.setattr(sales_ops, "list_scraper_jobs_for_sales", unexpected)
            radar = client.get(endpoint + "?view=radar").json()["data"]
            assert radar["summary"] == {"radar_pending": 121}
            assert len(radar["radar_candidates"]) == 120
            assert radar["radar_candidates"] == full["radar_candidates"]
        monkeypatch.setattr(sales_ops, "radar_page", unexpected)
        monkeypatch.setattr(sales_ops, "list_radar_candidates", unexpected)
        assert client.get(endpoint + "?view=import").json()["data"] == {"scraper_jobs": full["scraper_jobs"]}


def test_sales_discovery_provenance_batch_actions_and_post_target(data_dir, monkeypatch):
    import time
    from moltskin.services.core import cdp, window_manager

    db.init_db()
    headers = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=headers) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "TikTok Sales", "modules": ["sales"]}).json()["data"]
        p2 = client.post("/api/v1/profiles", json={"name": "LinkedIn Sales", "modules": ["sales"]}).json()["data"]

        # Create a Lead Discovery job so leads carry structured provenance.
        r_job = client.post("/api/v1/sales-ops/comments/jobs", json={
            "name": "轴承买家开发",
            "brief": "找需要工业轴承的采购商",
            "mode": "local",
            "sources": [{
                "kind": "import",
                "channel": "tiktok",
                "url": "https://www.tiktok.com/@buyer_shop/video/7660425104553355543",
                "content": "@buyer_shop | 这款轴承 500 套怎么卖？ #bearing #workshop",
            }],
        })
        assert r_job.status_code == 200, r_job.text
        job = r_job.json()["data"]
        for _ in range(60):
            cur = client.get(f"/api/v1/sales-ops/comments/jobs/{job['id']}").json()["data"]
            if cur["status"] == "completed":
                break
            time.sleep(0.05)

        manual = sales_ops.create_lead({"name": "Manual Buyer", "stage": "to_contact", "profile_id": p1["id"]})

        ov = client.get("/api/v1/sales-ops/overview?view=inbox").json()["data"]
        assert len(ov["discovery_jobs"]) == 1
        assert ov["discovery_jobs"][0]["id"] == job["id"]
        assert ov["discovery_jobs"][0]["name"] == "轴承买家开发"

        # Filter by discovery job_id
        by_job = client.get(f"/api/v1/sales-ops/overview?view=inbox&job_id={job['id']}").json()["data"]
        assert len(by_job["items"]) == 1
        disc_lead = by_job["items"][0]
        assert disc_lead["name"] == "@buyer_shop"
        assert disc_lead["discovery_job_id"] == job["id"]
        assert disc_lead["discovery_job_name"] == "轴承买家开发"
        assert disc_lead["discovery_post_url"] == "https://www.tiktok.com/@buyer_shop/video/7660425104553355543"
        assert "\n\n" not in disc_lead["discovery_excerpt"]

        # Batch update stage + assign window
        r_upd = client.post("/api/v1/sales-ops/leads/batch", json={
            "action": "update",
            "lead_ids": [disc_lead["id"], manual["id"]],
            "stage": "quoted",
            "profile_id": p2["id"],
        })
        assert r_upd.status_code == 200 and r_upd.json()["data"]["updated"] == 2
        refreshed = client.get(f"/api/v1/sales-ops/leads/{disc_lead['id']}").json()["data"]
        assert refreshed["stage"] == "quoted" and refreshed["profile_id"] == p2["id"]

        # Filtered CSV export includes only selected ID and discovery columns
        r_csv = client.get(f"/api/v1/sales-ops/export-csv?ids={disc_lead['id']}")
        assert r_csv.status_code == 200
        csv_text = r_csv.content.decode("utf-8-sig")
        assert "@buyer_shop" in csv_text and "Manual Buyer" not in csv_text
        assert "轴承买家开发" in csv_text and "7660425104553355543" in csv_text

        # open-chat target="post" navigates to the original post URL; target="profile" opens profile URL
        opened_urls = []
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='running' WHERE id=?", (p2["id"],))
        monkeypatch.setattr(cdp, "list_pages", lambda _dir: [])
        monkeypatch.setattr(cdp, "new_page", lambda _dir, url, background=False: opened_urls.append(url) or {"target_id": "t1"})
        monkeypatch.setattr(window_manager, "bring_profile_to_front", lambda _dir: None)

        r_post = client.post(f"/api/v1/sales-ops/leads/{disc_lead['id']}/open-chat", json={"target": "post"})
        assert r_post.status_code == 200
        assert r_post.json()["data"]["url"] == "https://www.tiktok.com/@buyer_shop/video/7660425104553355543"
        r_prof = client.post(f"/api/v1/sales-ops/leads/{disc_lead['id']}/open-chat", json={"target": "profile"})
        assert r_prof.status_code == 200
        assert r_prof.json()["data"]["url"] == "https://www.tiktok.com/@buyer_shop"
        assert opened_urls == [
            "https://www.tiktok.com/@buyer_shop/video/7660425104553355543",
            "https://www.tiktok.com/@buyer_shop",
        ]

        # Batch delete removes selected lead cleanly
        r_del = client.post("/api/v1/sales-ops/leads/batch", json={"action": "delete", "lead_ids": [manual["id"]]})
        assert r_del.status_code == 200 and r_del.json()["data"]["deleted"] == 1
        assert len(client.get("/api/v1/sales-ops/overview?view=inbox").json()["data"]["items"]) == 1

