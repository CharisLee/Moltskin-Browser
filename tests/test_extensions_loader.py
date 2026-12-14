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
