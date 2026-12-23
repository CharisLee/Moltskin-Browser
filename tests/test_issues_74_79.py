"""Regression tests for GitHub Issues #74 (disabled plugins never exec top-level code)
and #79 (unified per-profile ACL enforcement across social, ecommerce, scraper, and ai_web plugins).
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from moltskin.services.core import db, extensions_loader, security
from moltskin.services.core.main import app


# ---------------------------------------------------------------------------
# Issue #74: Disabled plugins must NOT import or execute top-level code
# ---------------------------------------------------------------------------


def test_issue74_disabled_directory_plugin_never_executes_top_level_code(
    data_dir: Path, tmp_path: Path, monkeypatch
):
    marker = tmp_path / "executed.flag"
    ext_dir = tmp_path / "lazy_ext"
    ext_dir.mkdir(parents=True)
    (ext_dir / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('init_ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    (ext_dir / "moltskin_extension.py").write_text(
        f"""
from pathlib import Path
from fastapi import APIRouter
from moltskin.services.core.extensions_loader import MoltskinExtension

Path({str(marker)!r}).write_text("top_level_ran", encoding="utf-8")

router = APIRouter()

@router.get("/api/v1/lazy-ext/ping")
def ping():
    return {{"data": {{"ok": True}}}}

def register():
    return MoltskinExtension(
        id="lazy_ext",
        name="Lazy Extension",
        version="1.2.3",
        description="Should not execute when disabled",
        author="Audit",
        default_enabled=True,
        routers=(router,),
        api_prefixes=("/api/v1/lazy-ext",),
    )
""",
        encoding="utf-8",
    )

    db.init_db()
    # Mark lazy_ext as disabled BEFORE discovery runs (simulating restart with plugin disabled).
    db.set_setting(extensions_loader._PLUGIN_STATES_SETTING, {"lazy_ext": False})

    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: [ext_dir])
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    try:
        records = extensions_loader.discover_all_records(force_reload=True)
        assert "lazy_ext" in records
        assert records["lazy_ext"].ext is None
        assert records["lazy_ext"].name == "Lazy Extension"
        assert records["lazy_ext"].version == "1.2.3"
        assert not marker.exists(), "Disabled plugin executed top-level Python code!"

        # Mounting & listing status also must NOT execute the disabled plugin.
        extensions_loader.mount_all_extensions(app, force_reload=False)
        status = extensions_loader.list_extensions_status()
        entry = next(p for p in status["plugins"] if p["id"] == "lazy_ext")
        assert entry["enabled"] is False
        assert entry["name"] == "Lazy Extension"
        assert not marker.exists(), "Listing or mounting disabled plugin executed top-level code!"

        # Explicitly enabling at runtime materializes the plugin on demand and mounts its routes.
        headers = {"Authorization": f"Bearer {security.get_token()}"}
        with TestClient(app, headers=headers) as client:
            assert client.get("/api/v1/lazy-ext/ping").status_code == 404
            toggled = client.patch("/api/v1/plugins/lazy_ext", json={"enabled": True}).raise_for_status().json()["data"]
            assert toggled["enabled"] is True
            assert marker.exists(), "Enabling plugin at runtime should materialize and load it"
            assert client.get("/api/v1/lazy-ext/ping").status_code == 200
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


def test_issue74_default_disabled_plugin_skips_execution_on_startup(
    data_dir: Path, tmp_path: Path, monkeypatch
):
    marker = tmp_path / "default_off.flag"
    ext_dir = tmp_path / "opt_in_ext"
    ext_dir.mkdir(parents=True)
    (ext_dir / "moltskin_extension.py").write_text(
        f"""
from pathlib import Path
from moltskin.services.core.extensions_loader import MoltskinExtension

Path({str(marker)!r}).write_text("ran", encoding="utf-8")

def register():
    return MoltskinExtension(
        id="opt_in_ext",
        name="Opt-In Plugin",
        default_enabled=False,
    )
""",
        encoding="utf-8",
    )

    db.init_db()
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: [ext_dir])
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    try:
        records = extensions_loader.discover_all_records(force_reload=True)
        assert "opt_in_ext" in records
        assert records["opt_in_ext"].ext is None
        assert records["opt_in_ext"].default_enabled is False
        assert not marker.exists()
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


def test_issue74_disabled_entry_point_plugin_never_calls_load(data_dir: Path, monkeypatch):
    load_calls = []

    class _FakeEP:
        name = "ep_disabled"

        def load(self):
            load_calls.append(self.name)
            raise AssertionError("Disabled entry point must never be loaded")

    db.init_db()
    db.set_setting(extensions_loader._PLUGIN_STATES_SETTING, {"ep_disabled": False})
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: [])
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: [_FakeEP()])
    try:
        records = extensions_loader.discover_all_records(force_reload=True)
        assert "ep_disabled" in records
        assert records["ep_disabled"].ext is None
        assert load_calls == []
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


# ---------------------------------------------------------------------------
# Issue #79: Unified profile ACL across social, ecommerce, scraper, and ai_web
# ---------------------------------------------------------------------------


def _mint_scoped_headers(profile_ids: list[str], scopes: list[str] | None = None) -> dict[str, str]:
    tok = security.create_scoped_token(
        "acl-test",
        scopes or ["browser-control", "read-only"],
        profile_ids=profile_ids,
    )
    return {"Authorization": f"Bearer {tok['token']}"}


def test_issue79_social_plugin_enforces_profile_acl(builtin_plugins):
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=master_headers) as admin:
        p1 = admin.post("/api/v1/profiles", json={"name": "Soc Allowed", "social_platform": "x"}).raise_for_status().json()["data"]["id"]
        p2 = admin.post("/api/v1/profiles", json={"name": "Soc Denied", "social_platform": "x"}).raise_for_status().json()["data"]["id"]

        t1 = admin.post("/api/v1/social-ops/calendar", json={
            "profile_id": p1, "title": "Allowed Post", "task_type": "post", "scheduled_at": "2027-01-01T10:00:00Z",
        }).raise_for_status().json()["data"]["id"]
        t2 = admin.post("/api/v1/social-ops/calendar", json={
            "profile_id": p2, "title": "Secret Post", "task_type": "post", "scheduled_at": "2027-01-01T11:00:00Z",
        }).raise_for_status().json()["data"]["id"]

        w1 = admin.post("/api/v1/social-ops/warmup", json={"profile_ids": [p1], "template_key": "tiktok_7d"}).raise_for_status().json()["data"]["plans"][0]["id"]
        w2 = admin.post("/api/v1/social-ops/warmup", json={"profile_ids": [p2], "template_key": "tiktok_7d"}).raise_for_status().json()["data"]["plans"][0]["id"]

        c2 = admin.post("/api/v1/social-ops/competitors", json={
            "platform": "x", "handle": "@rival", "scout_profile_id": p2,
        }).raise_for_status().json()["data"]["id"]
        s2 = admin.post("/api/v1/social-ops/signals", json={
            "platform": "x", "profile_id": p2, "content": "secret lead",
        }).raise_for_status().json()["data"]["id"]

    scoped_headers = _mint_scoped_headers([p1])
    with TestClient(app, headers=scoped_headers) as client:
        # Lists filter strictly to p1
        tasks = client.get("/api/v1/social-ops/calendar").raise_for_status().json()["data"]
        assert [t["id"] for t in tasks] == [t1]
        analytics = client.get("/api/v1/social-ops/analytics").raise_for_status().json()["data"]
        assert {a["profile_id"] for a in analytics["accounts"]} <= {p1}
        csv_body = client.get("/api/v1/social-ops/analytics/export.csv").raise_for_status().text
        assert "Soc Denied" not in csv_body
        plans = client.get("/api/v1/social-ops/warmup").raise_for_status().json()["data"]["plans"]
        assert [p["id"] for p in plans] == [w1]
        assert client.get("/api/v1/social-ops/competitors").raise_for_status().json()["data"] == []
        assert client.get("/api/v1/social-ops/signals").raise_for_status().json()["data"] == []

        # Indirect IDOR mutations on p2's task/warmup/competitor/signal are denied (403)
        for method, path, body in (
            ("PATCH", f"/api/v1/social-ops/calendar/{t2}", {"title": "hijacked"}),
            ("DELETE", f"/api/v1/social-ops/calendar/{t2}", None),
            ("POST", f"/api/v1/social-ops/calendar/{t2}/run", None),
            ("POST", f"/api/v1/social-ops/calendar/{t2}/focus-window", None),
            ("POST", f"/api/v1/social-ops/calendar/{t2}/open-manage", None),
            ("PATCH", f"/api/v1/social-ops/warmup/{w2}", {"daily_minutes": 99}),
            ("DELETE", f"/api/v1/social-ops/warmup/{w2}", None),
            ("DELETE", f"/api/v1/social-ops/competitors/{c2}", None),
            ("PATCH", f"/api/v1/social-ops/signals/{s2}", {"status": "archived"}),
            ("POST", "/api/v1/social-ops/calendar", {"title": "unbound", "task_type": "post", "scheduled_at": "2027-01-01T12:00:00Z"}),
            ("GET", "/api/v1/social-ops/notifications", None),
            ("DELETE", "/api/v1/social-ops/notifications", None),
            ("POST", "/api/v1/social-ops/warmup/templates", {"label": "global", "platform": "x"}),
        ):
            res = client.request(method, path, json=body) if body is not None else client.request(method, path)
            assert res.status_code == 403, f"{method} {path} returned {res.status_code}: {res.text}"
            assert res.json()["error"]["code"] == "PROFILE_ACL_DENIED"

        # Emergency pause without profile_id only pauses p1's task, leaving p2 untouched
        paused = client.post("/api/v1/social-ops/calendar/emergency-pause", json={"domain": "social"}).raise_for_status().json()["data"]
        assert paused["paused_count"] == 1
        # Allowed mutation on p1's task succeeds
        assert client.patch(f"/api/v1/social-ops/calendar/{t1}", json={"title": "Updated Allowed"}).status_code == 200

    with TestClient(app, headers=master_headers) as admin:
        all_tasks = {t["id"]: t for t in admin.get("/api/v1/social-ops/calendar").raise_for_status().json()["data"]}
        assert all_tasks[t2]["status"] == "scheduled"
        assert all_tasks[t2]["title"] == "Secret Post"


def test_issue79_ecommerce_plugin_enforces_profile_acl(builtin_plugins):
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=master_headers) as admin:
        p1 = admin.post("/api/v1/profiles", json={"name": "Shop Allowed"}).raise_for_status().json()["data"]["id"]
        p2 = admin.post("/api/v1/profiles", json={"name": "Shop Secret"}).raise_for_status().json()["data"]["id"]

        st1 = admin.post("/api/v1/ecommerce-ops/stores", json={
            "profile_id": p1, "platform": "Amazon", "store_name": "Allowed Store",
        }).raise_for_status().json()["data"]["id"]
        st2 = admin.post("/api/v1/ecommerce-ops/stores", json={
            "profile_id": p2, "platform": "Amazon", "store_name": "Secret Store",
        }).raise_for_status().json()["data"]["id"]
        item2 = admin.post("/api/v1/ecommerce-ops/listings", json={
            "platform": "Amazon", "sku_or_asin": "B00SECRET", "product_title": "Secret SKU", "scout_profile_id": p2,
        }).raise_for_status().json()["data"]["id"]
        voc2 = admin.post("/api/v1/ecommerce-ops/voc", json={
            "profile_id": p2, "platform": "Amazon", "content": "Secret complaint",
        }).raise_for_status().json()["data"]["id"]
        aff2 = admin.post("/api/v1/ecommerce-ops/affiliates", json={
            "store_profile_id": p2, "platform": "TikTok Shop", "creator_handle": "@secret", "product_sku": "SKU2",
        }).raise_for_status().json()["data"]["id"]

    scoped_headers = _mint_scoped_headers([p1])
    with TestClient(app, headers=scoped_headers) as client:
        dash = client.get("/api/v1/ecommerce-ops/dashboard").raise_for_status().json()["data"]
        assert [s["id"] for s in dash["stores"]] == [st1]
        assert [p["id"] for p in dash["profiles"]] == [p1]
        assert dash["listings"] == []
        assert dash["voc_tickets"] == []
        assert dash["affiliates"] == []
        csv_body = client.get("/api/v1/ecommerce-ops/stores/export.csv").raise_for_status().text
        assert "Allowed Store" in csv_body and "Secret Store" not in csv_body

        # Indirect IDOR mutations on p2's store, listing, voc, affiliate & global profit models denied
        for method, path, body in (
            ("DELETE", f"/api/v1/ecommerce-ops/stores/{st2}", None),
            ("POST", f"/api/v1/ecommerce-ops/stores/{p2}/preflight", {}),
            ("PATCH", f"/api/v1/ecommerce-ops/listings/{item2}", {"our_price": 1.0}),
            ("DELETE", f"/api/v1/ecommerce-ops/listings/{item2}", None),
            ("POST", f"/api/v1/ecommerce-ops/listings/{item2}/warning-letter", {}),
            ("PATCH", f"/api/v1/ecommerce-ops/voc/{voc2}", {"status": "resolved"}),
            ("DELETE", f"/api/v1/ecommerce-ops/voc/{voc2}", None),
            ("PATCH", f"/api/v1/ecommerce-ops/affiliates/{aff2}", {"stage": "posted"}),
            ("DELETE", f"/api/v1/ecommerce-ops/affiliates/{aff2}", None),
            ("POST", "/api/v1/ecommerce-ops/profit-models", {"sku_name": "Global SKU", "sale_price": 30}),
        ):
            res = client.request(method, path, json=body) if body is not None else client.request(method, path)
            assert res.status_code == 403, f"{method} {path} returned {res.status_code}: {res.text}"
            assert res.json()["error"]["code"] == "PROFILE_ACL_DENIED"

        # preflight-all scopes strictly to p1
        preflight = client.post("/api/v1/ecommerce-ops/stores/preflight-all").raise_for_status().json()["data"]
        assert preflight["checked_count"] == 1
        assert preflight["results"][0]["profile_id"] == p1
        # Allowed store op on p1 works
        assert client.post(f"/api/v1/ecommerce-ops/profiles/{p1}/store-guard", json={"enabled": True}).status_code == 200


def test_issue79_scraper_plugin_enforces_profile_acl(builtin_plugins):
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=master_headers) as admin:
        p1 = admin.post("/api/v1/profiles", json={"name": "Scrape Allowed"}).raise_for_status().json()["data"]["id"]
        p2 = admin.post("/api/v1/profiles", json={"name": "Scrape Secret"}).raise_for_status().json()["data"]["id"]

        j1 = admin.post("/api/v1/scraper-ops/jobs", json={
            "name": "Allowed Job", "target_urls": ["https://example.com/1"], "pool_profile_ids": [p1],
        }).raise_for_status().json()["data"]["id"]
        j2 = admin.post("/api/v1/scraper-ops/jobs", json={
            "name": "Secret Job", "target_urls": ["https://example.com/2"], "pool_profile_ids": [p2],
        }).raise_for_status().json()["data"]["id"]
        j_all = admin.post("/api/v1/scraper-ops/jobs", json={
            "name": "Global Pool Job", "target_urls": ["https://example.com/3"], "pool_profile_ids": [],
        }).raise_for_status().json()["data"]["id"]

        r1 = admin.post(f"/api/v1/scraper-ops/jobs/{j1}/records", json={
            "source_url": "https://example.com/1", "profile_id": p1, "data": {"email": "ok@example.com"},
        }).raise_for_status().json()["data"]["id"]
        r2 = admin.post(f"/api/v1/scraper-ops/jobs/{j2}/records", json={
            "source_url": "https://example.com/2", "profile_id": p2, "data": {"email": "secret@example.com"},
        }).raise_for_status().json()["data"]["id"]

    scoped_headers = _mint_scoped_headers([p1])
    with TestClient(app, headers=scoped_headers) as client:
        dash = client.get("/api/v1/scraper-ops/dashboard").raise_for_status().json()["data"]
        assert [j["id"] for j in dash["jobs"]] == [j1]
        assert [r["id"] for r in dash["records"]] == [r1]
        assert {p["id"] for p in dash["eligible_profiles"]} <= {p1}

        csv_out = client.get("/api/v1/scraper-ops/records/export.csv").raise_for_status().text
        assert "ok@example.com" in csv_out and "secret@example.com" not in csv_out

        # Creating global-pool or foreign-pool job, accessing foreign/global jobs or records, or omitting profile_id on live actions are denied
        for method, path, body in (
            ("POST", "/api/v1/scraper-ops/jobs", {"name": "Empty Pool", "target_urls": ["https://a.test"], "pool_profile_ids": []}),
            ("POST", "/api/v1/scraper-ops/jobs", {"name": "Mixed Pool", "target_urls": ["https://a.test"], "pool_profile_ids": [p1, p2]}),
            ("DELETE", f"/api/v1/scraper-ops/jobs/{j2}", None),
            ("DELETE", f"/api/v1/scraper-ops/jobs/{j_all}", None),
            ("POST", f"/api/v1/scraper-ops/jobs/{j2}/run", {}),
            ("POST", f"/api/v1/scraper-ops/jobs/{j_all}/run", {}),
            ("GET", f"/api/v1/scraper-ops/records?job_id={j2}", None),
            ("DELETE", f"/api/v1/scraper-ops/records/{r2}", None),
            ("POST", "/api/v1/scraper-ops/records/push-to-social", {"record_ids": [r2], "target_profile_id": p1}),
            ("POST", "/api/v1/scraper-ops/capture-live", {"url": "https://example.com"}),
            ("POST", "/api/v1/scraper-ops/site-cli/run", {"platform": "hn", "action": "top"}),
            ("PUT", "/api/v1/scraper-ops/collect-window", {"profile_id": p1}),
            ("GET", "/api/v1/scraper-ops/screenshots/shot_000000000000.png", None),
        ):
            res = client.request(method, path, json=body) if body is not None else client.request(method, path)
            assert res.status_code == 403, f"{method} {path} returned {res.status_code}: {res.text}"
            assert res.json()["error"]["code"] == "PROFILE_ACL_DENIED"

        # Allowed operations on p1 succeed
        assert client.delete(f"/api/v1/scraper-ops/records/{r1}").status_code == 200


def test_issue79_ai_web_plugin_enforces_profile_acl(builtin_plugins):
    master_headers = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=master_headers) as admin:
        p1 = admin.post("/api/v1/profiles", json={"name": "Claude Allowed", "social_platform": "claude"}).raise_for_status().json()["data"]["id"]
        p2 = admin.post("/api/v1/profiles", json={"name": "Claude Secret", "social_platform": "claude"}).raise_for_status().json()["data"]["id"]

    scoped_headers = _mint_scoped_headers([p1])
    with TestClient(app, headers=scoped_headers) as client:
        dash = client.get("/api/v1/ai-web").raise_for_status().json()["data"]
        assert [w["profile_id"] for w in dash["windows"]] == [p1]
        assert dash["total_count"] == 1

        # Creating a brand-new profile, importing profiles, or touching p2 are denied
        for method, path, body in (
            ("POST", "/api/v1/ai-web", {"platform": "claude", "name": "New Unscoped"}),
            ("POST", "/api/v1/ai-web/import", {"environments": []}),
            ("PATCH", f"/api/v1/ai-web/{p2}", {"ip_lock": True}),
            ("POST", f"/api/v1/ai-web/{p2}/check", None),
            ("POST", f"/api/v1/ai-web/{p2}/harden", {}),
            ("DELETE", f"/api/v1/ai-web/{p2}", None),
            ("POST", "/api/v1/ai-web/export", {"profile_ids": [p2], "include_cookies": False, "include_proxy_secret": False}),
        ):
            res = client.request(method, path, json=body) if body is not None else client.request(method, path)
            assert res.status_code == 403, f"{method} {path} returned {res.status_code}: {res.text}"
            assert res.json()["error"]["code"] == "PROFILE_ACL_DENIED"

        # Export with cookies/proxy secrets requires cookies/vault scope
        exp_secret = client.post("/api/v1/ai-web/export", json={"profile_ids": [p1], "include_cookies": True})
        assert exp_secret.status_code == 403
        assert exp_secret.json()["error"]["code"] == "SCOPE_DENIED"

        # Allowed ops on p1 work, and check-all only checks p1
        assert client.post(f"/api/v1/ai-web/{p1}/check").status_code == 200
        chk_all = client.post("/api/v1/ai-web/check-all", json={"platform": "all"}).raise_for_status().json()["data"]
        assert chk_all["checked_count"] == 1
        assert chk_all["reports"][0]["profile_id"] == p1

        exp_ok = client.post("/api/v1/ai-web/export", json={"include_cookies": False, "include_proxy_secret": False}).raise_for_status().json()["data"]
        exported_pids = [item.get("profile_id") or item.get("id") for item in (exp_ok.get("environments") or exp_ok.get("profiles") or [])]
        assert p2 not in exported_pids
