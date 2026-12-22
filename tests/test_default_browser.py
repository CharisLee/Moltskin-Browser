"""Tests for the Default Main Browser ('个人浏览器'): lifecycle, protection guards, CLI, and MCP."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from moltskin.browser_cli import MoltskinBrowserSession
from moltskin.services.core import default_browser, launcher, main, mcp_server, security


@pytest.fixture
def api(builtin_plugins):
    with TestClient(
        main.app,
        headers={"Authorization": f"Bearer {security.get_token()}"},
        raise_server_exceptions=True,
    ) as client:
        yield client


def test_default_browser_auto_creation_protection_switching_and_settings(api):
    # 1. GET /api/v1/default-browser auto-creates canonical pure-native '个人浏览器'
    state = api.get("/api/v1/default-browser").raise_for_status().json()["data"]
    prof = state["profile"]
    assert prof["id"] == default_browser.DEFAULT_BROWSER_ID
    assert prof["name"] == default_browser.DEFAULT_BROWSER_NAME
    assert prof["is_default_browser"] is True
    assert prof["pinned_resident"] is True
    assert prof["startup_page"] == "blank"
    assert state["auto_open_on_launch"] is False

    # 2. Protected against accidental trash and hard delete
    tr = api.post(f"/api/v1/profiles/{prof['id']}/trash")
    assert tr.status_code == 409
    assert tr.json()["error"]["code"] == "DEFAULT_BROWSER_PROTECTED"

    dl = api.delete(f"/api/v1/profiles/{prof['id']}")
    assert dl.status_code == 409
    assert dl.json()["error"]["code"] == "DEFAULT_BROWSER_PROTECTED"

    # 3. Store-guarded e-commerce window cannot be designated as Default Main Browser
    shop = api.post("/api/v1/profiles", json={"name": "Amazon-Flagship", "social_platform": "amazon"}).raise_for_status().json()["data"]
    api.post(f"/api/v1/ecommerce-ops/profiles/{shop['id']}/store-guard", json={"store_guard_enabled": True}).raise_for_status()
    bad_set = api.put("/api/v1/default-browser", json={"profile_id": shop["id"]})
    assert bad_set.status_code == 422
    assert bad_set.json()["error"]["code"] == "INVALID_DEFAULT_BROWSER"

    # 4. Normal window can become Default Main Browser (auto-pins resident & releases old default)
    personal2 = api.post("/api/v1/profiles", json={"name": "Work-Personal"}).raise_for_status().json()["data"]
    switched = api.put("/api/v1/default-browser", json={"profile_id": personal2["id"]}).raise_for_status().json()["data"]
    assert switched["profile"]["id"] == personal2["id"]
    assert switched["profile"]["is_default_browser"] is True
    assert switched["profile"]["pinned_resident"] is True

    # The canonical Personal Browser stays undeletable even when no longer the CLI/MCP default
    old_row = api.get(f"/api/v1/profiles/{prof['id']}").raise_for_status().json()["data"]
    assert old_row["is_default_browser"] is False
    assert api.post(f"/api/v1/profiles/{prof['id']}/trash").status_code == 409
    assert api.delete(f"/api/v1/profiles/{prof['id']}").status_code == 409

    # 5. auto_open_default_browser setting persists cleanly
    saved = api.put("/api/v1/settings", json={"auto_open_default_browser": True}).raise_for_status().json()["data"]
    assert saved["auto_open_default_browser"] is True
    assert api.get("/api/v1/default-browser").raise_for_status().json()["data"]["auto_open_on_launch"] is True


def test_default_browser_is_isolated_from_scraper_pool_and_collect_window(api):
    def_prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]
    scout = api.post("/api/v1/profiles", json={"name": "Scout-Clean", "module": "scraper"}).raise_for_status().json()["data"]

    # Explicit pool containing Default Main Browser must be rejected with 422
    rejected = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "name": "Should Reject Default Browser",
            "template_key": "kol_contact",
            "target_urls": ["https://example.com"],
            "pool_profile_ids": [def_prof["id"]],
        },
    )
    assert rejected.status_code == 422

    # Auto-pool excludes Default Main Browser and selects scout instead
    auto_job = api.post(
        "/api/v1/scraper-ops/jobs",
        json={
            "name": "Auto Pool Excludes Default",
            "template_key": "kol_contact",
            "target_urls": ["https://example.com"],
            "pool_profile_ids": [],
        },
    ).raise_for_status().json()["data"]
    assert def_prof["id"] not in auto_job["pool_profile_ids"]
    assert scout["id"] in auto_job["pool_profile_ids"]

    # Collect window candidates never include Default Main Browser even if tagged scraper
    api.patch(f"/api/v1/profiles/{def_prof['id']}", json={"modules": ["scraper"]}).raise_for_status()
    cw = api.get("/api/v1/scraper-ops/collect-window").raise_for_status().json()["data"]
    cand_ids = {c["id"] for c in cw["candidates"]}
    assert def_prof["id"] not in cand_ids
    assert scout["id"] in cand_ids


def test_default_browser_scoped_token_acl_and_zero_arg_cli_and_mcp(api, monkeypatch):
    def_prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]

    # 1. Scoped Token ACLs: read-only -> GET ok, launch/PUT 403; browser-control -> launch ok, PUT 403
    ro = security.create_scoped_token("ro-db", ["read-only"])
    bc = security.create_scoped_token("bc-db", ["browser-control"])
    raw_client = TestClient(main.app)

    assert raw_client.get("/api/v1/default-browser", headers={"Authorization": f"Bearer {ro['token']}"}).status_code == 200
    assert raw_client.post("/api/v1/default-browser/launch", headers={"Authorization": f"Bearer {ro['token']}"}, json={}).status_code == 403
    assert raw_client.put("/api/v1/default-browser", headers={"Authorization": f"Bearer {ro['token']}"}, json={"profile_id": def_prof["id"]}).status_code == 403
    assert raw_client.put("/api/v1/default-browser", headers={"Authorization": f"Bearer {bc['token']}"}, json={"profile_id": def_prof["id"]}).status_code == 403

    monkeypatch.setattr(launcher, "launch", lambda pid, **kw: {"profile_id": pid, "state": "running"})
    assert raw_client.post("/api/v1/default-browser/launch", headers={"Authorization": f"Bearer {bc['token']}"}, json={"focus": False}).status_code == 200

    # 2. MoltskinBrowserSession omits --profile -> auto-attaches to Default Main Browser!
    launched_calls: list[dict] = []

    class _StubClient:
        def launch_default_browser(self, *, url="", focus=True, actor="cli"):
            launched_calls.append({"url": url, "focus": focus, "actor": actor})
            return {"profile": {"id": def_prof["id"], "name": def_prof["name"]}, "profile_id": def_prof["id"]}

        def list_pages(self, pid: str):
            return [{"target_id": "t1", "url": "https://example.com", "title": "Example"}]

    sess = MoltskinBrowserSession(_StubClient())
    tabs = sess.list_tabs()
    assert sess.active_profile_id == def_prof["id"]
    assert len(launched_calls) == 1
    assert tabs[0]["target_id"] == "t1"

    # 3. MCP page tools with omitted profile_id="" auto-resolve to Default Main Browser
    mcp_calls: list[tuple[str, str]] = []

    def _fake_mcp_req(method: str, path: str, **kw):
        mcp_calls.append((method, path))
        if path == "/default-browser/launch":
            return {"profile": {"id": def_prof["id"], "name": def_prof["name"]}, "profile_id": def_prof["id"]}
        if path.endswith("/pages"):
            return {"pages": [{"target_id": "t1", "url": "https://example.com"}]}
        return {"ok": True, "url": kw.get("json", {}).get("url", "")}

    monkeypatch.setattr(mcp_server, "_request", _fake_mcp_req)
    pages = mcp_server.list_pages()
    assert pages[0]["target_id"] == "t1"
    assert mcp_calls[0] == ("POST", "/default-browser/launch")
    assert mcp_calls[1] == ("GET", f"/profiles/{def_prof['id']}/pages")

    nav = mcp_server.navigate_page(url="https://moltskin.dev")
    assert nav["url"] == "https://moltskin.dev"
    assert mcp_calls[-1] == ("POST", f"/profiles/{def_prof['id']}/pages/navigate")


def test_legacy_default_browser_name_is_migrated_to_personal_browser(api):
    from moltskin.services.core import db

    api.get("/api/v1/default-browser").raise_for_status()
    with db.session() as conn:
        conn.execute(
            "UPDATE profiles SET name=?, tags=?, remark=? WHERE id=?",
            (
                "我的主浏览器",
                '["默认主浏览器", "日常"]',
                "默认主浏览器 · 人机共用日常上网，同时作为 CLI / MCP / AI 零参数默认目标",
                default_browser.DEFAULT_BROWSER_ID,
            ),
        )
    prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]
    assert prof["name"] == "个人浏览器"
    assert prof["tags"] == ["个人浏览器", "日常"]
    assert prof["remark"] == default_browser.DEFAULT_BROWSER_REMARK

    # User-customized names are never overwritten
    api.patch(f"/api/v1/profiles/{prof['id']}", json={"name": "Orlando 日常"}).raise_for_status()
    prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]
    assert prof["name"] == "Orlando 日常"


def test_personal_browser_uses_native_system_locale_and_refuses_fingerprint_presets(api):
    from moltskin.services.core import db

    prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]
    with db.session() as conn:
        row = conn.execute(
            "SELECT locale_auto, browser_language, browser_timezone FROM profiles WHERE id=?", (prof["id"],)
        ).fetchone()
    assert int(row["locale_auto"]) == 0
    assert row["browser_language"] == "" and row["browser_timezone"] == ""

    rnd = api.post(f"/api/v1/profiles/{prof['id']}/randomize-chromium", json={})
    assert rnd.status_code == 422
    assert rnd.json()["error"]["code"] == "PERSONAL_BROWSER_NATIVE"


def test_legacy_ip_aligned_personal_browser_is_reset_to_system_locale_once(api):
    from moltskin.services.core import db

    prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]
    with db.session() as conn:
        conn.execute(
            "UPDATE profiles SET locale_auto=1, browser_language='en-US', browser_timezone='America/Phoenix' WHERE id=?",
            (prof["id"],),
        )
        conn.execute("DELETE FROM settings WHERE key=?", (default_browser.SETTING_LOCALE_MIGRATED,))
    api.get("/api/v1/default-browser").raise_for_status()
    with db.session() as conn:
        row = conn.execute(
            "SELECT locale_auto, browser_language, browser_timezone FROM profiles WHERE id=?", (prof["id"],)
        ).fetchone()
    assert (int(row["locale_auto"]), row["browser_language"], row["browser_timezone"]) == (0, "", "")

    # A deliberate later opt-in to IP alignment is respected (migration runs only once)
    with db.session() as conn:
        conn.execute("UPDATE profiles SET locale_auto=1, browser_language='ja-JP' WHERE id=?", (prof["id"],))
    api.get("/api/v1/default-browser").raise_for_status()
    with db.session() as conn:
        row = conn.execute("SELECT locale_auto, browser_language FROM profiles WHERE id=?", (prof["id"],)).fetchone()
    assert (int(row["locale_auto"]), row["browser_language"]) == (1, "ja-JP")


def test_personal_browser_is_hidden_from_lists_stats_tags_and_excluded_from_quota(api, monkeypatch):
    from moltskin.browser_cli import _find_profile_by_ref
    from moltskin.services.core import bitbrowser_compat, db

    # 1. Startup hook does NOT eagerly create pf_default_personal when never requested
    with monkeypatch.context() as mp:
        mp.delenv("PYTEST_CURRENT_TEST", raising=False)
        mp.delenv("MOLTSKIN_DISABLE_STARTER_GROUPS", raising=False)
        assert default_browser.seed_default_browser_on_startup() is False
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] == 0

    # 2. Lazy creation via /default-browser still works, while remaining hidden from standard listings/stats/tags/export
    def_prof = api.get("/api/v1/default-browser").raise_for_status().json()["data"]["profile"]
    assert def_prof["id"] == default_browser.DEFAULT_BROWSER_ID

    listed = api.get("/api/v1/profiles").raise_for_status().json()["data"]
    assert listed["total"] == 0 and listed["items"] == []

    listed_with_personal = api.get("/api/v1/profiles", params={"include_personal": "true"}).raise_for_status().json()["data"]
    assert listed_with_personal["total"] == 1
    assert listed_with_personal["items"][0]["id"] == default_browser.DEFAULT_BROWSER_ID

    st = api.get("/api/v1/stats").raise_for_status().json()["data"]
    assert st["profiles_total"] == 0
    assert st["tags_total"] == 0
    assert api.get("/api/v1/tags").raise_for_status().json()["data"] == []

    exported = api.get("/api/v1/export/profiles").raise_for_status().json()
    assert exported["profiles"] == []

    bb_list = bitbrowser_compat.op_browser_list({"page": 0, "pageSize": 20})
    assert bb_list["success"] is True
    assert bb_list["data"]["totalNum"] == 0

    # 3. pf_default_personal does NOT consume profile_limit quota (create / trash+restore / BitBrowser compat)
    api.put("/api/v1/settings", json={"profile_limit": 1}).raise_for_status()
    u1 = api.post("/api/v1/profiles", json={"name": "Account-1"}).raise_for_status().json()["data"]
    assert api.get("/api/v1/stats").raise_for_status().json()["data"]["profiles_total"] == 1
    assert api.get("/api/v1/profiles").raise_for_status().json()["data"]["total"] == 1

    # 2nd user profile hits profile_limit=1
    u2 = api.post("/api/v1/profiles", json={"name": "Account-2"})
    assert u2.status_code == 409
    assert u2.json()["error"]["code"] == "PROFILE_LIMIT"

    # BitBrowser compat create also enforces limit=1 without counting pf_default_personal
    bb_over = bitbrowser_compat.op_browser_update({"name": "Bit-Over"})
    assert bb_over["success"] is False

    # Trash u1 -> restore u1 must succeed even though pf_default_personal row exists in DB
    api.post(f"/api/v1/profiles/{u1['id']}/trash").raise_for_status()
    api.post(f"/api/v1/trash/profiles/{u1['id']}/restore").raise_for_status()

    # 4. Direct access & explicit CLI ref resolution for pf_default_personal keep working
    direct = api.get(f"/api/v1/profiles/{default_browser.DEFAULT_BROWSER_ID}").raise_for_status().json()["data"]
    assert direct["id"] == default_browser.DEFAULT_BROWSER_ID

    class _CliStub:
        def list_profiles(self, **kw):
            return api.get("/api/v1/profiles", params={"identity_only": "true"}).raise_for_status().json()["data"]["items"]

        def get_default_browser(self):
            return api.get("/api/v1/default-browser").raise_for_status().json()["data"]

    assert _find_profile_by_ref(_CliStub(), "pf_default_personal")["id"] == default_browser.DEFAULT_BROWSER_ID
    assert _find_profile_by_ref(_CliStub(), "个人浏览器")["id"] == default_browser.DEFAULT_BROWSER_ID
    assert _find_profile_by_ref(_CliStub(), "Account-1")["id"] == u1["id"]
    assert _find_profile_by_ref(_CliStub(), "NonExistent-Window") is None
