"""Tests for the Open-Core extension loader, slot expansion, and static asset serving."""

from __future__ import annotations

import json
from pathlib import Path
import re

from fastapi import APIRouter
from fastapi.testclient import TestClient

from moltskin.services.core import agent_tools_schema, extensions_loader, web_templates
from moltskin.services.core.main import app


def test_core_runs_cleanly_with_extensions_disabled(data_dir: Path, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
    assert extensions_loader.discover_extensions(force_reload=True) == ()

    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text
        assert "@extensions" not in html
        assert 'data-ws-group="sales"' not in html
        assert 'id="page-sales-outreach"' not in html
        assert '<option value="sales">' not in html
        assert "/ext/sales_pro/" not in html
        assert client.get("/ext/sales_pro/styles/sales.css").status_code == 404

    cp_tool = next(t for t in agent_tools_schema.get_active_agent_tools() if t["function"]["name"] == "create_profile")
    assert "sales" not in cp_tool["function"]["parameters"]["properties"]["module"]["enum"]


def test_directory_extension_discovery_slots_and_static_routes(data_dir: Path, tmp_path: Path, monkeypatch):
    ext_dir = tmp_path / "demo_ext"
    (ext_dir / "web" / "styles").mkdir(parents=True)
    (ext_dir / "web" / "js").mkdir(parents=True)
    (ext_dir / "web" / "partials").mkdir(parents=True)
    (ext_dir / "web" / "styles" / "demo.css").write_text(".demo-ext{color:red}", encoding="utf-8")
    (ext_dir / "web" / "js" / "demo.js").write_text("window.__demoExt = 1;", encoding="utf-8")
    (ext_dir / "web" / "partials" / "sprites.html").write_text(
        '<symbol id="i-demo-ext" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/></symbol>',
        encoding="utf-8",
    )
    (ext_dir / "web" / "partials" / "sidebar.html").write_text(
        '<div class="nav-group" data-ws-group="demo"><a class="nav-item" href="#/demo-page" data-page="demo-page"><span>Demo</span></a></div>',
        encoding="utf-8",
    )
    (ext_dir / "web" / "partials" / "page.html").write_text(
        '<section class="page" id="page-demo-page" data-page="demo-page"><h1>Demo</h1></section>',
        encoding="utf-8",
    )
    (ext_dir / "moltskin_extension.py").write_text(
        """
from pathlib import Path
from fastapi import APIRouter
from moltskin.services.core.extensions_loader import MoltskinExtension

router = APIRouter()

@router.get("/api/v1/demo-ext/ping")
def ping():
    return {"data": {"ok": True}}

def register():
    return MoltskinExtension(
        id="demo_ext",
        name="Demo Extension",
        version="0.2.0",
        routers=(router,),
        web_dir=Path(__file__).resolve().parent / "web",
        stylesheets=("demo",),
        scripts=("demo",),
        svg_partials=("partials/sprites.html",),
        sidebar_partials=("partials/sidebar.html",),
        page_partials=("partials/page.html",),
        workspace_modes=({"key": "demo", "label": "Demo WS", "defaultPage": "demo-page", "pages": ["demo-page"]},),
        profile_modules=({"key": "demo", "label": "Demo Mod", "hint": "demo"},),
    )
""",
        encoding="utf-8",
    )

    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setenv("MOLTSKIN_EXTENSION_DIRS", str(ext_dir))
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kwargs: ())
    # Isolate test from any local private extensions placed under <repo>/extensions/
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: [ext_dir])
    try:
        exts = extensions_loader.discover_extensions(force_reload=True)
        assert [e.id for e in exts] == ["demo_ext"]

        html = web_templates.render_index_html()
        assert 'href="/ext/demo_ext/styles/demo.css?v=' in html
        assert 'src="/ext/demo_ext/js/demo.js?v=' in html
        assert 'id="i-demo-ext"' in html
        assert 'data-ws-group="demo"' in html
        assert 'id="page-demo-page"' in html

        meta_match = re.search(r'<meta name="moltskin-extensions" content="([^"]*)"', html)
        assert meta_match is not None
        manifest = json.loads(meta_match.group(1).replace("&quot;", '"'))
        assert manifest[0]["id"] == "demo_ext"
        assert manifest[0]["workspace_modes"][0]["key"] == "demo"

        cp_tool = next(t for t in agent_tools_schema.get_active_agent_tools() if t["function"]["name"] == "create_profile")
        assert "demo" in cp_tool["function"]["parameters"]["properties"]["module"]["enum"]

        with TestClient(app) as client:
            css = client.get("/ext/demo_ext/styles/demo.css")
            assert css.status_code == 200
            assert ".demo-ext" in css.text

            js = client.get("/ext/demo_ext/js/demo.js")
            assert js.status_code == 200
            assert "window.__demoExt" in js.text

            # Unlisted assets & traversal attempts return 404
            assert client.get("/ext/demo_ext/js/secret.js").status_code == 404
            assert client.get("/ext/demo_ext/styles/../moltskin_extension.py").status_code == 404
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_extensions(force_reload=True)


def test_invalid_extension_id_is_rejected():
    bad = extensions_loader.MoltskinExtension(id="../evil", name="Bad", routers=(APIRouter(),))
    assert extensions_loader._validate_extension(bad, "test") is None


def test_builtin_ecommerce_plugin_toggle_routes_mcp_agent_and_two_tab_ui(data_dir: Path, monkeypatch):
    """Ecommerce workbench mounts cleanly as a toggleable built-in plugin with MCP, Agent, and two-tab UI."""
    from moltskin.plugins.ecommerce import moltskin_extension as ecom_ext
    from moltskin.services.core import agent_tools, db, mcp_server, scheduler, security

    # 1. Pure Open-Core mode excludes ecommerce pages, JS, and agent tools
    monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
    extensions_loader.discover_all_records(force_reload=True)
    pure_html = web_templates.render_index_html()
    assert 'id="extTabChrome"' in pure_html and 'id="extTabPlugins"' in pure_html
    assert 'id="page-ecommerce-hub"' not in pure_html
    assert "/ext/ecommerce/js/ws-ecommerce.js" not in pure_html
    pure_tool_names = {t["function"]["name"] for t in agent_tools_schema.get_active_agent_tools()}
    assert "ecommerce_dashboard" not in pure_tool_names

    # 2. Enable built-in ecommerce plugin: routes, UI slots, Agent tools, and MCP tools all activate
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: [Path(ecom_ext.__file__).parent])
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    db.init_db()
    extensions_loader.mount_all_extensions(app, force_reload=True)
    headers = {"Authorization": f"Bearer {security.get_token()}"}
    try:
        with TestClient(app, headers=headers) as client:
            html = client.get("/").raise_for_status().text
            assert 'id="page-ecommerce-hub"' in html
            assert 'data-ws-group="ecommerce"' in html
            assert 'id="ecomStoreMask"' in html
            assert "/ext/ecommerce/js/ws-ecommerce.js?v=" in html

            dash = client.get("/api/v1/ecommerce-ops/dashboard")
            assert dash.status_code == 200
            assert "stores" in dash.json()["data"]

            # Agent tools schema & runtime execution resolve ecommerce tools cleanly
            active_tool_names = {t["function"]["name"] for t in agent_tools_schema.get_active_agent_tools()}
            assert {"ecommerce_dashboard", "ecommerce_preflight_store"}.issubset(active_tool_names)
            tool_out = agent_tools.execute_agent_tool("ecommerce_dashboard", {"platform": "all"})
            assert "data" in tool_out and "stores" in tool_out["data"]

            # MCP dynamic plugin tool registration picks up ecommerce tools cleanly
            class _FakeMCP:
                def __init__(self):
                    self.registered_tools: dict[str, object] = {}

                def tool(self):
                    def _dec(fn):
                        self.registered_tools[fn.__name__] = fn
                        return fn
                    return _dec

            fake_mcp = _FakeMCP()
            calls: list[tuple[str, str]] = []
            added = mcp_server.register_plugin_mcp_tools(
                server=fake_mcp,
                request_fn=lambda m, p, **kw: calls.append((m, p)) or {"ok": True},
                query_remote=False,
            )
            assert "ecommerce" in added
            assert {"ecommerce_dashboard", "ecommerce_preflight_store"}.issubset(fake_mcp.registered_tools)
            fake_mcp.registered_tools["ecommerce_dashboard"]("Amazon")
            assert calls[-1] == ("GET", "/ecommerce-ops/dashboard")

            # Disable ecommerce plugin at runtime -> API gates cleanly with 404 PLUGIN_DISABLED & removes agent tools
            toggled = client.patch("/api/v1/plugins/ecommerce", json={"enabled": False}).raise_for_status().json()["data"]
            assert toggled["enabled"] is False
            blocked = client.get("/api/v1/ecommerce-ops/dashboard")
            assert blocked.status_code == 404
            assert blocked.json()["error"]["code"] == "PLUGIN_DISABLED"
            disabled_tool_names = {t["function"]["name"] for t in agent_tools_schema.get_active_agent_tools()}
            assert "ecommerce_dashboard" not in disabled_tool_names

            # Re-enable restores immediately
            client.patch("/api/v1/plugins/ecommerce", json={"enabled": True}).raise_for_status()
            assert client.get("/api/v1/ecommerce-ops/dashboard").status_code == 200

            # Scheduler action plugin registry works cleanly
            scheduler.register_action("demo_plugin_action", lambda *a: "ok")
            assert "demo_plugin_action" in scheduler.valid_schedule_actions()
            scheduler.unregister_action("demo_plugin_action")
            assert "demo_plugin_action" not in scheduler.valid_schedule_actions()
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


def test_all_five_builtin_plugins_mount_toggle_mcp_scheduler_and_media_boundary(builtin_plugins):
    """All 5 built-in workbench plugins mount with zero DOM ID collisions, full MCP/Agent/scheduler hooks, and clean disable boundaries."""
    from collections import Counter

    from moltskin.services.core import agent_tools, mcp_server, scheduler, security

    headers = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app, headers=headers) as client:
        # 1. All 5 built-in plugins discovered & enabled by default
        plugins_data = client.get("/api/v1/plugins").raise_for_status().json()["data"]["plugins"]
        by_id = {p["id"]: p for p in plugins_data}
        assert {"ai_accounts", "ai_web", "ecommerce", "scraper", "social"}.issubset(by_id)
        for pid in ("ai_accounts", "ai_web", "ecommerce", "scraper", "social"):
            assert by_id[pid]["enabled"] is True

        # 2. Assembled index HTML injects all 5 workbenches with zero duplicate id="..."
        html = client.get("/").raise_for_status().text
        for needle in (
            'id="page-ai-accounts"',
            'id="page-ai-web-hub"',
            'id="aiWebAddMask"',
            'id="aiWebIoMask"',
            'id="page-ecommerce-hub"',
            'id="page-scraper-hub"',
            'id="page-scraper-cli"',
            'id="page-social-accounts"',
            'id="page-social-calendar"',
            'id="scraperJobMask"',
            'id="calendarTaskMask"',
            "/ext/ai_web/js/ws-ai-web.js?v=",
            "/ext/scraper/js/ws-scraper.js?v=",
            "/ext/social/js/ws-social.js?v=",
        ):
            assert needle in html, f"missing {needle} in rendered index HTML"

        ids = re.findall(r'\bid="([^"]+)"', html)
        dupes = {k: v for k, v in Counter(ids).items() if v > 1}
        assert not dupes, f"duplicate DOM IDs across assembled core + 5 plugins: {dupes}"

        # 3. AI Web, Scraper & Social APIs, Agent tools, MCP tools, and dynamic scheduler action are active
        assert client.get("/api/v1/ai-web").status_code == 200
        assert client.get("/api/v1/scraper-ops/dashboard").status_code == 200
        assert client.get("/api/v1/social-ops/analytics").status_code == 200
        assert "social_warmup" in scheduler.valid_schedule_actions()

        active_agent_tools = {t["function"]["name"] for t in agent_tools_schema.get_active_agent_tools()}
        assert {
            "ai_web_dashboard",
            "ai_web_check_window",
            "ecommerce_dashboard",
            "scraper_dashboard",
            "scraper_site_cli_directory",
            "social_analytics_summary",
            "social_list_warmup_plans",
        }.issubset(active_agent_tools)

        assert "data" in agent_tools.execute_agent_tool("ai_web_dashboard", {})
        assert "data" in agent_tools.execute_agent_tool("scraper_dashboard", {})
        assert "data" in agent_tools.execute_agent_tool("social_list_warmup_plans", {})

        class _FakeMCP:
            def __init__(self):
                self.tools: dict[str, object] = {}

            def tool(self):
                def _dec(fn):
                    self.tools[fn.__name__] = fn
                    return fn
                return _dec

        fake_mcp = _FakeMCP()
        calls: list[tuple[str, str]] = []
        added = mcp_server.register_plugin_mcp_tools(
            server=fake_mcp,
            request_fn=lambda m, p, **kw: calls.append((m, p)) or {"ok": True},
            query_remote=False,
        )
        assert {"ai_web", "ecommerce", "scraper", "social"}.issubset(set(added))
        assert {
            "ai_web_dashboard",
            "ai_web_check_window",
            "scraper_dashboard",
            "scraper_site_cli_directory",
            "scraper_run_site_cli",
            "social_analytics_summary",
            "social_list_warmup_plans",
        }.issubset(fake_mcp.tools)
        fake_mcp.tools["ai_web_dashboard"]("claude", "all")
        assert calls[-1] == ("GET", "/ai-web")
        fake_mcp.tools["scraper_site_cli_directory"]()
        assert calls[-1] == ("GET", "/scraper-ops/site-cli/directory")
        fake_mcp.tools["social_analytics_summary"]("x")
        assert calls[-1] == ("GET", "/social-ops/analytics")

        # 4. Disabling ai_web plugin gates /api/v1/ai-web cleanly
        client.patch("/api/v1/plugins/ai_web", json={"enabled": False}).raise_for_status()
        blocked_aw = client.get("/api/v1/ai-web")
        assert blocked_aw.status_code == 404
        assert blocked_aw.json()["error"]["code"] == "PLUGIN_DISABLED"
        client.patch("/api/v1/plugins/ai_web", json={"enabled": True}).raise_for_status()
        assert client.get("/api/v1/ai-web").status_code == 200

        # 4. Disabling social plugin gates /social-ops/calendar & removes social_warmup scheduler action,
        #    keeps core /social-ops/media working (AI vision), and shows friendly 422 on scraper push-to-social
        client.patch("/api/v1/plugins/social", json={"enabled": False}).raise_for_status()
        assert "social_warmup" not in scheduler.valid_schedule_actions()
        blocked_cal = client.get("/api/v1/social-ops/calendar")
        assert blocked_cal.status_code == 404
        assert blocked_cal.json()["error"]["code"] == "PLUGIN_DISABLED"

        # Core shared media endpoint still works when social plugin is off
        png_stub = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        up = client.post(
            "/api/v1/social-ops/media?filename=vision_core_ok.png",
            content=png_stub,
            headers={"Content-Type": "image/png"},
        )
        assert up.status_code == 201

        # Cross-plugin bridge returns friendly 422 instead of silently writing into hidden social plugin
        bridge = client.post("/api/v1/scraper-ops/records/push-to-social", json={"record_ids": []})
        assert bridge.status_code == 422
        assert bridge.json()["error"]["code"] == "PLUGIN_DEPENDENCY_DISABLED"

        # 5. Disabling scraper plugin gates /scraper-ops/* cleanly
        client.patch("/api/v1/plugins/scraper", json={"enabled": False}).raise_for_status()
        blocked_scr = client.get("/api/v1/scraper-ops/dashboard")
        assert blocked_scr.status_code == 404
        assert blocked_scr.json()["error"]["code"] == "PLUGIN_DISABLED"

        # Re-enabling restores both routes and social_warmup scheduler action
        client.patch("/api/v1/plugins/social", json={"enabled": True}).raise_for_status()
        client.patch("/api/v1/plugins/scraper", json={"enabled": True}).raise_for_status()
        assert "social_warmup" in scheduler.valid_schedule_actions()
        assert client.get("/api/v1/social-ops/calendar").status_code == 200
        assert client.get("/api/v1/scraper-ops/dashboard").status_code == 200

        # 6. Disabling ALL 5 plugins must never break GET /api/v1/profiles even when profiles hold
        #    plugin module tags (e.g. ai_accounts or a previously unloaded third-party plugin)
        from moltskin.services.core import db as _db

        p_ai = client.post("/api/v1/profiles", json={"name": "Muse-Tag-Win", "module": "ai_accounts"}).raise_for_status().json()["data"]
        p_ext = client.post("/api/v1/profiles", json={"name": "Custom-Ext-Win"}).raise_for_status().json()["data"]
        with _db.session() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO profile_modules (profile_id, module) VALUES (?, ?)",
                (p_ext["id"], "unloaded_third_party_crm"),
            )
        for pid in ("ai_accounts", "ai_web", "ecommerce", "scraper", "social"):
            client.patch(f"/api/v1/plugins/{pid}", json={"enabled": False}).raise_for_status()
        listed = client.get("/api/v1/profiles?page=1&page_size=200").raise_for_status().json()["data"]["items"]
        by_pid = {it["id"]: it["modules"] for it in listed}
        assert by_pid[p_ai["id"]] == ["ai_accounts"]
        assert by_pid[p_ext["id"]] == ["unloaded_third_party_crm"]
        for pid in ("ai_accounts", "ai_web", "ecommerce", "scraper", "social"):
            client.patch(f"/api/v1/plugins/{pid}", json={"enabled": True}).raise_for_status()

        # 7. MCP remote query mode (`query_remote=True`) strictly follows live /api/v1/plugins state
        def _remote_req(method: str, path: str, **kw):
            r = client.request(method, f"/api/v1{path}", params=kw.get("params"), json=kw.get("json"))
            r.raise_for_status()
            return r.json().get("data")

        client.patch("/api/v1/plugins/ecommerce", json={"enabled": False}).raise_for_status()
        client.patch("/api/v1/plugins/social", json={"enabled": False}).raise_for_status()
        client.patch("/api/v1/plugins/ai_web", json={"enabled": False}).raise_for_status()
        remote_mcp = _FakeMCP()
        added_remote = mcp_server.register_plugin_mcp_tools(
            server=remote_mcp,
            request_fn=_remote_req,
            query_remote=True,
        )
        assert added_remote == ["scraper"]
        assert "scraper_dashboard" in remote_mcp.tools
        assert "ecommerce_dashboard" not in remote_mcp.tools
        assert "social_analytics_summary" not in remote_mcp.tools
        assert "ai_web_dashboard" not in remote_mcp.tools

        # Re-enable all 5
        for pid in ("ai_accounts", "ai_web", "ecommerce", "scraper", "social"):
            client.patch(f"/api/v1/plugins/{pid}", json={"enabled": True}).raise_for_status()

