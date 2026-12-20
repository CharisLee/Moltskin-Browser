"""End-to-end tests for the upgraded loadable plugin platform and the ``ai_accounts`` plugin."""

from __future__ import annotations

from collections import Counter
from html.parser import HTMLParser
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from moltskin.plugins.ai_accounts import providers as ai_providers
from moltskin.plugins.ai_accounts import quota_probes, store as ai_store
from moltskin.services.core import db, extensions_loader, security
from moltskin.services.core.main import app


class _IdScanner(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: Counter[str] = Counter()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for k, v in attrs:
            if k == "id" and v:
                self.ids[v] += 1


@pytest.fixture
def plugin_client(data_dir: Path, monkeypatch):
    """TestClient with built-in plugins enabled (isolated from private <repo>/extensions/)."""
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    monkeypatch.setattr(extensions_loader, "_bundled_root", lambda: data_dir / "_no_private_ext")
    db.init_db()
    extensions_loader.mount_all_extensions(app, force_reload=True)
    headers = {"Authorization": f"Bearer {security.get_token()}"}
    try:
        with TestClient(app, headers=headers) as client:
            yield client
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


# ---------------------------------------------------------------------------
# 1. Core Loadable Plugin Platform Tests
# ---------------------------------------------------------------------------


def test_builtin_ai_accounts_plugin_mounts_toggles_and_has_no_duplicate_dom_ids(plugin_client: TestClient):
    res = plugin_client.get("/api/v1/plugins").raise_for_status().json()["data"]
    assert res["disabled_by_env"] is False
    plugin_ids = [p["id"] for p in res["plugins"]]
    assert "ai_accounts" in plugin_ids

    # Enabled by default: HTML slots, modals, CSS, JS, and API routes all active
    html = plugin_client.get("/").raise_for_status().text
    assert "@extensions" not in html
    assert 'id="page-ai-accounts"' in html
    assert 'id="aiaAddMask"' in html
    assert 'data-ws-group="ai_accounts"' in html
    assert "/ext/ai_accounts/styles/ai_accounts.css?v=" in html
    assert "/ext/ai_accounts/js/ai_accounts.js?v=" in html

    # Verify zero duplicate HTML IDs across core + plugin partials
    scanner = _IdScanner()
    scanner.feed(html)
    scanner.close()
    dups = {k: v for k, v in scanner.ids.items() if v > 1}
    assert not dups, f"Duplicate HTML IDs detected with ai_accounts loaded: {dups}"

    assert plugin_client.get("/ext/ai_accounts/styles/ai_accounts.css").status_code == 200
    assert plugin_client.get("/ext/ai_accounts/js/ai_accounts.js").status_code == 200
    assert plugin_client.get("/api/v1/ext/ai-accounts/state").status_code == 200

    # Runtime disable immediately gates API routes, static assets, and rendered panel HTML
    toggled = plugin_client.patch("/api/v1/plugins/ai_accounts", json={"enabled": False}).raise_for_status().json()["data"]
    assert toggled["enabled"] is False
    assert plugin_client.get("/api/v1/ext/ai-accounts/state").status_code == 404
    assert plugin_client.get("/ext/ai_accounts/js/ai_accounts.js").status_code == 404
    html_disabled = plugin_client.get("/").raise_for_status().text
    assert 'id="page-ai-accounts"' not in html_disabled
    assert 'id="aiaAddMask"' not in html_disabled

    # Re-enable at runtime restores routes and UI without process restart
    re_enabled = plugin_client.patch("/api/v1/plugins/ai_accounts", json={"enabled": True}).raise_for_status().json()["data"]
    assert re_enabled["enabled"] is True
    assert plugin_client.get("/api/v1/ext/ai-accounts/state").status_code == 200
    assert plugin_client.get("/ext/ai_accounts/js/ai_accounts.js").status_code == 200


def test_runtime_load_and_unload_local_plugin_directory(
    plugin_client: TestClient,
    data_dir: Path,
    tmp_path_factory: pytest.TempPathFactory,
):
    # Loading a plugin directory inside DATA_DIR must fail closed (prevents backup/extension upload RCE).
    in_data = data_dir / "untrusted_ext"
    in_data.mkdir(parents=True)
    (in_data / "moltskin_extension.py").write_text("raise AssertionError('must not execute')\n", encoding="utf-8")
    blocked = plugin_client.post("/api/v1/plugins/load", json={"path": str(in_data)})
    assert blocked.status_code == 422

    ext_dir = tmp_path_factory.mktemp("external_plugins") / "hot_plugin"
    (ext_dir / "web" / "partials").mkdir(parents=True)
    (ext_dir / "web" / "partials" / "modal.html").write_text(
        '<dialog class="mask" id="hotPluginModal"></dialog>',
        encoding="utf-8",
    )
    (ext_dir / "moltskin_extension.py").write_text(
        """
from pathlib import Path
from fastapi import APIRouter
from moltskin.services.core.extensions_loader import MoltskinExtension

router = APIRouter()

@router.get("/api/v1/ext/hot-plugin/ping")
def ping():
    return {"data": {"pong": True}}

def register():
    return MoltskinExtension(
        id="hot_plugin",
        name="Hot Loaded Plugin",
        version="1.0.0",
        description="Dynamically loaded test plugin",
        routers=(router,),
        api_prefixes=("/api/v1/ext/hot-plugin",),
        web_dir=Path(__file__).resolve().parent / "web",
        modal_partials=("partials/modal.html",),
    )
""",
        encoding="utf-8",
    )

    loaded = plugin_client.post("/api/v1/plugins/load", json={"path": str(ext_dir)}).raise_for_status().json()["data"]
    assert loaded["id"] == "hot_plugin"
    assert loaded["removable"] is True
    assert plugin_client.get("/api/v1/ext/hot-plugin/ping").raise_for_status().json()["data"] == {"pong": True}
    assert 'id="hotPluginModal"' in plugin_client.get("/").text

    # Unload local plugin directory
    plugin_client.delete("/api/v1/plugins/hot_plugin").raise_for_status()
    assert plugin_client.get("/api/v1/ext/hot-plugin/ping").status_code == 404
    assert 'id="hotPluginModal"' not in plugin_client.get("/").text


def test_plugin_api_prefix_scoped_token_acl(plugin_client: TestClient):
    tok = security.create_scoped_token("browser-bot", ["browser-control"])
    bot_headers = {"Authorization": f"Bearer {tok['token']}"}

    # Plugin route under declared api_prefixes allows browser-control scope
    resp_ok = plugin_client.post(
        "/api/v1/ext/ai-accounts/sort-by-quota",
        json={"provider_id": "all"},
        headers=bot_headers,
    )
    assert resp_ok.status_code == 200

    # Mutating plugin management routes remain admin-only (fail-closed)
    resp_denied = plugin_client.patch(
        "/api/v1/plugins/ai_accounts",
        json={"enabled": False},
        headers=bot_headers,
    )
    assert resp_denied.status_code == 403


# ---------------------------------------------------------------------------
# 2. Pure Quota Parser & Cookie Expiry Unit Tests
# ---------------------------------------------------------------------------


def test_muse_subscription_parser_and_action_id_extraction():
    js = 'const x = (0, r.createServerReference)("a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4", r.callServer, void 0, "fetchSubscriptionAction");'
    assert quota_probes.extract_muse_sub_action_id(js) == "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4"

    rsc_body = '0:["$@1"]\n1:' + json.dumps(
        {
            "subscription": {
                "subscriptionType": "FREE",
                "usageRowLabel": "免费版",
                "usageRowValueLabel": "已用 5%",
                "statusSubtitle": "12月25日重置",
                "topupRowLabel": "额外额度",
                "topupTotal": 1000,
                "topupBalance": 950,
                "usage": {"state": "ACTIVE", "percentUsed": 5.2, "quotaStatus": "OK"},
            }
        }
    )
    parsed = quota_probes.parse_muse_subscription_response(rsc_body)
    assert parsed is not None
    text, rem, detail = parsed
    assert text == "已用 5%"
    assert rem == 95
    assert detail.plan_label == "免费版"
    assert detail.plan_used_percent == 5
    assert detail.plan_subtext == "12月25日重置"
    assert detail.extra_label == "额外额度"
    assert detail.extra_used_percent == 5


def test_hark_billing_summary_parser():
    payload = {
        "plan": {"name": "Hark Pro"},
        "meters": {
            "harkTokens": {
                "dailyLimit": 10000,
                "dailyUsed": 2500,
                "dailyResetsAt": "2099-12-25T00:00:00Z",
                "poolLimit": 100000,
                "poolUsed": 40000,
                "poolResetsAt": "2099-12-31T00:00:00Z",
            }
        },
    }
    parsed = quota_probes.parse_hark_billing_summary(payload)
    assert parsed is not None
    text, rem, detail = parsed
    assert text == "已用 25%"
    assert rem == 75
    assert detail.plan_label == "Pro · 每日"
    assert detail.plan_used_percent == 25
    assert detail.extra_label == "每月上限"
    assert detail.extra_used_percent == 40


def test_chatgpt_wham_usage_parser():
    payload = {
        "plan_type": "plus",
        "rate_limit": {
            "primary_window": {
                "used_percent": 33,
                "limit_window_seconds": 18000,
                "reset_after_seconds": 7200,
            },
            "secondary_window": {
                "used_percent": 12,
                "limit_window_seconds": 604800,
                "reset_after_seconds": 259200,
            },
        },
        "credits": {"has_credits": True, "balance": 15, "unlimited": False},
    }
    parsed = quota_probes.parse_chatgpt_wham_usage(payload)
    assert parsed is not None
    summary, rem, detail = parsed
    assert "Plus" in summary and "33%" in summary
    assert rem == 67
    assert detail.plan_used_percent == 33
    assert detail.extra_label == "周限额"
    assert detail.extra_used_percent == 12


def test_claude_cue_and_xiaodou_quota_parsers():
    claude_parsed = quota_probes.parse_claude_usage(
        {
            "five_hour": {"utilization": 62.4, "resets_at": "2099-12-25T10:00:00Z"},
            "seven_day": {"utilization": 18.0, "resets_at": "2099-12-30T10:00:00Z"},
        },
        plan_label="Max",
    )
    assert claude_parsed is not None
    assert claude_parsed[1] == 38
    assert claude_parsed[2].plan_used_percent == 62
    assert claude_parsed[2].extra_used_percent == 18

    cue_parsed = quota_probes.parse_cue_quota(
        {"membershipVersion": "pro"},
        {"refreshCredits": 200, "maxRefreshCredits": 300, "totalCredits": 1200, "refreshInterval": "daily"},
    )
    assert cue_parsed is not None
    assert cue_parsed[1] == 67
    assert cue_parsed[2].plan_label == "每日积分"
    assert cue_parsed[2].extra_value == "余 1000"

    xd_parsed = quota_probes.parse_xiaodou_quota(
        {
            "data": {
                "current_subscription": {"plan_name": "豆包免费版"},
                "quota_blance_usage": [{"used": 30, "total": 100}],
                "window_limit_section": {"usage_exhausted": False},
                "incentive_quota_section": {"usage_exhausted": False},
            }
        }
    )
    assert xd_parsed is not None
    assert xd_parsed[1] == 70
    assert xd_parsed[2].plan_used_percent == 30


def test_cookie_expiry_analyzer_and_fail_closed_proxy_guard():
    now = 1_800_000_000.0
    prov = ai_providers.BUILTIN_PROVIDER_MAP["chatgpt"]
    cookies = [
        {"domain": ".chatgpt.com", "name": "__Secure-next-auth.session-token", "value": "tok123", "expires": now + 29 * 86400},
        {"domain": ".chatgpt.com", "name": "_ga", "value": "track", "expires": now + 365 * 86400},
        {"domain": ".other.com", "name": "irrelevant", "value": "x", "expires": now + 100},
    ]
    info = quota_probes.analyze_provider_cookies(cookies, prov, now_ts=now)
    assert info["count"] == 2
    assert info["has_auth_hint"] is True
    assert info["cookie_session_only"] is False
    assert info["cookie_expires_at"] == pytest.approx(now + 29 * 86400)
    assert "__Secure-next-auth.session-token=tok123" in info["header"]
    assert "irrelevant" not in info["header"]

    # Fail-closed: if a profile binds a proxy_id whose row is missing, never fall back to direct IP
    with pytest.raises(quota_probes.ProbeProxyError):
        quota_probes._resolve_proxy_url({"id": "pf_1", "proxy_id": "px_missing"}, None)


def test_secondary_limits_are_not_top_ups():
    rate_limit = {"primary_window": {"used_percent": 100}, "secondary_window": {"used_percent": 30}}
    gpt = quota_probes.parse_chatgpt_wham_usage({"rate_limit": rate_limit})
    claude = quota_probes.parse_claude_usage({"five_hour": {"utilization": 100}, "seven_day": {"utilization": 30}})
    hark = quota_probes.parse_hark_billing_summary({"dailyLimit": 10, "dailyUsed": 10, "poolLimit": 100, "poolUsed": 30})
    for provider, parsed in (("chatgpt", gpt), ("claude", claude), ("hark", hark)):
        assert parsed is not None and parsed[1] == 0
        assert parsed[2].extra_used_percent == 30
        assert not ai_store._has_extra_quota(provider, parsed[2].to_dict())

    credits = quota_probes.parse_chatgpt_wham_usage({"rate_limit": rate_limit, "credits": {"balance": 10}})
    assert credits is not None and ai_store._has_extra_quota("chatgpt", credits[2].to_dict())
    assert ai_store._has_extra_quota("muse", {"extra_label": "额外额度", "extra_used_percent": 20})


# ---------------------------------------------------------------------------
# 3. End-to-End Account Switching, Sorting, Cooldown, Overview & Custom Sites
# ---------------------------------------------------------------------------


def test_tightest_quota_window_controls_dashboard_and_alerts(plugin_client: TestClient):
    account = ai_store.create_account({"provider_id": "hark", "alias": "daily-and-monthly"})
    detail = {
        "plan_label": "每日上限", "plan_used_percent": 20, "plan_subtext": "今天重置",
        "extra_label": "每月上限", "extra_used_percent": 100, "extra_subtext": "下月重置",
    }
    with db.session() as conn:
        conn.execute(
            """UPDATE ext_ai_accounts SET auth_state='authenticated', quota_remaining_percent=80,
               quota_used_percent=20, reset_text='今天重置', quota_detail_json=? WHERE id=?""",
            (json.dumps(detail), account["id"]),
        )
    snapshot = ai_store.list_workspace_state()
    shown = snapshot["accounts"][0]
    assert shown["quota_window_label"] == "每月上限"
    assert shown["quota_remaining_percent"] == 0 and shown["exhausted"]
    assert shown["reset_text"] == "下月重置"
    assert shown["quota_detail"] == detail
    assert "下月重置" in snapshot["alerts"][0]["message"]
    assert snapshot["stats"]["healthy"] == 0


def test_smart_switch_only_uses_healthy_same_provider_accounts(plugin_client: TestClient, monkeypatch):
    endpoint = "/api/v1/ext/ai-accounts/smart-switch"
    now = time.time()
    ids = {}
    for alias, auth, rem, expiry, cooldown, error in [
        ("known", "authenticated", 12, None, None, ""),
        ("unknown", "authenticated", None, None, None, ""),
        ("logged_out", "logged_out", 99, None, None, ""),
        ("unchecked", "unknown", 95, None, None, ""),
        ("error", "error", 98, None, None, ""),
        ("stale", "authenticated", 97, None, None, "刷新失败"),
        ("expired", "authenticated", 96, now - 3600, None, ""),
        ("cooldown", "authenticated", 93, None, now + 3600, ""),
        ("empty", "authenticated", 0, None, None, ""),
        ("other", "authenticated", 100, None, None, ""),
    ]:
        provider = "claude" if alias == "other" else "chatgpt"
        ids[alias] = ai_store.create_account({"provider_id": provider, "alias": alias})["id"]
        with db.session() as conn:
            conn.execute(
                """UPDATE ext_ai_accounts SET auth_state=?, quota_remaining_percent=?, cookie_count=1,
                   cookie_expires_at=?, cooldown_until=?, last_error=? WHERE id=?""",
                (auth, rem, expiry, cooldown, error, ids[alias]),
            )

    payload = {"provider_id": "chatgpt"}
    pick = plugin_client.post(endpoint, json=payload).raise_for_status().json()["data"]
    assert pick["account"]["id"] == ids["known"]
    assert pick["candidates_checked"] == 9
    assert ai_store.list_workspace_state()["stats"]["healthy"] == 3
    assert plugin_client.post(endpoint, json={"provider_id": "all"}).status_code == 404

    payload.update(exclude_account_id=ids["known"])
    alternative = plugin_client.post(endpoint, json=payload).raise_for_status().json()["data"]
    assert alternative["account"]["id"] == ids["unknown"]
    assert alternative["account"]["quota_remaining_percent"] is None

    monkeypatch.setattr(ai_store.launcher, "launch", lambda *a, **kw: pytest.fail("unexpected browser launch"))
    payload.update(open_browser=True)
    ai_store.set_cooldown(ids["unknown"])
    kept = plugin_client.post(endpoint, json=payload).raise_for_status().json()["data"]
    assert kept["account"]["id"] == ids["known"]
    assert not kept["switched"] and not kept["launched"]

    ai_store.set_cooldown(ids["known"])
    unavailable = plugin_client.post(endpoint, json=payload)
    assert unavailable.status_code == 404
    assert "暂无可用账号" in unavailable.text


def test_ai_accounts_smart_switch_quota_sort_cooldown_and_custom_sites(plugin_client: TestClient):
    future_exp = time.time() + 29 * 86400
    cookie_json = json.dumps(
        [
            {
                "name": "c_user",
                "value": "10001",
                "domain": ".muse.ai",
                "path": "/",
                "expires": future_exp,
                "secure": True,
                "httpOnly": True,
            }
        ]
    )

    # 1. Create three Muse accounts with cookies
    a1 = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "muse", "alias": "muse-low@example.com", "cookies": cookie_json},
    ).raise_for_status().json()["data"]
    a2 = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "muse", "alias": "muse-high@example.com", "cookies": cookie_json},
    ).raise_for_status().json()["data"]
    a3 = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "muse", "alias": "muse-empty@example.com", "cookies": cookie_json},
    ).raise_for_status().json()["data"]

    assert a1["cookie_count"] == 1
    assert "Cookie 剩" in a1["cookie_expiry"]["short"]

    # Seed realistic quota snapshots directly in plugin table to verify sorting & smart switching
    with db.session() as conn:
        conn.execute(
            "UPDATE ext_ai_accounts SET auth_state='authenticated', quota_used_percent=75, quota_remaining_percent=25, quota_text='已用 75%' WHERE id=?",
            (a1["id"],),
        )
        conn.execute(
            "UPDATE ext_ai_accounts SET auth_state='authenticated', quota_used_percent=5, quota_remaining_percent=95, quota_text='已用 5%' WHERE id=?",
            (a2["id"],),
        )
        conn.execute(
            "UPDATE ext_ai_accounts SET auth_state='authenticated', quota_used_percent=100, quota_remaining_percent=0, quota_text='已限额' WHERE id=?",
            (a3["id"],),
        )

    # 2. Smart Switch picks muse-high (95% remaining)
    sw1 = plugin_client.post(
        "/api/v1/ext/ai-accounts/smart-switch",
        json={"provider_id": "muse", "exclude_account_id": a3["id"]},
    ).raise_for_status().json()["data"]
    assert sw1["account"]["id"] == a2["id"]
    assert sw1["switched"] is True
    assert "95%" in sw1["reason"]

    # 3. Mark muse-high on cooldown -> Smart Switch skips it and picks muse-low (25% remaining)
    plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/cooldown",
        json={"minutes": 15},
    ).raise_for_status()
    sw2 = plugin_client.post(
        "/api/v1/ext/ai-accounts/smart-switch",
        json={"provider_id": "muse", "exclude_account_id": a3["id"]},
    ).raise_for_status().json()["data"]
    assert sw2["account"]["id"] == a1["id"]

    # Clear cooldown and sort by quota descending
    plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/cooldown",
        json={"minutes": 0},
    ).raise_for_status()
    plugin_client.post("/api/v1/ext/ai-accounts/sort-by-quota", json={"provider_id": "muse"}).raise_for_status()
    ordered = plugin_client.get("/api/v1/ext/ai-accounts/state?provider_id=muse").raise_for_status().json()["data"]["accounts"]
    assert [x["id"] for x in ordered] == [a2["id"], a1["id"], a3["id"]]

    # 4. Pin a1 -> stays at the top
    plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/pin", json={"pinned": True}).raise_for_status()
    pinned_order = plugin_client.get("/api/v1/ext/ai-accounts/state?provider_id=muse").raise_for_status().json()["data"]["accounts"]
    assert pinned_order[0]["id"] == a1["id"]

    # 5. Export cookies & clear session
    ck_out = plugin_client.get(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/cookies?format=header").raise_for_status().json()["data"]
    assert "c_user=10001" in ck_out["text"]

    cleared = plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/clear-session",
        json={"relaunch": False},
    ).raise_for_status().json()["data"]
    assert cleared["account"]["auth_state"] == "logged_out"
    assert cleared["account"]["cookie_count"] == 0

    # 6. Overview surfaces exhausted & logged_out alerts
    ov = plugin_client.get("/api/v1/ext/ai-accounts/overview").raise_for_status().json()["data"]
    assert ov["stats"]["total"] == 3
    alert_kinds = {al["kind"] for al in ov["alerts"]}
    assert "exhausted" in alert_kinds
    assert "logged_out" in alert_kinds

    # 7. Custom site CRUD
    cp = plugin_client.post(
        "/api/v1/ext/ai-accounts/providers",
        json={"name": "Poe AI", "entry_url": "https://poe.com/", "color": "#4f46e5"},
    ).raise_for_status().json()["data"]
    assert cp["id"].startswith("custom-")
    assert cp["is_custom"] is True

    # 8. Discover existing Moltskin AI profile automatically
    existing_prof = plugin_client.post(
        "/api/v1/profiles",
        json={"name": "Existing-Claude-1", "social_platform": "claude"},
    ).raise_for_status().json()["data"]
    disc = plugin_client.post("/api/v1/ext/ai-accounts/accounts/discover").raise_for_status().json()["data"]
    assert disc["discovered"] >= 1
    assert any(item["profile_id"] == existing_prof["id"] and item["provider_id"] == "claude" for item in disc["items"])

    # 9. Non-core providers (Muse / Hark / Custom) must keep core Moltskin APIs 100% healthy
    hark_acc = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "hark", "alias": "hark-ops@example.com"},
    ).raise_for_status().json()["data"]
    custom_acc = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": cp["id"], "alias": "poe-ops@example.com"},
    ).raise_for_status().json()["data"]
    assert hark_acc["provider_id"] == "hark"
    assert custom_acc["provider_id"] == cp["id"]
    profs_res = plugin_client.get("/api/v1/profiles?page=1&page_size=200").raise_for_status().json()["data"]
    assert profs_res["total"] >= 5
    plugin_client.get("/api/v1/ai-web").raise_for_status()
    plugin_client.get("/api/v1/stats").raise_for_status()

    # Clean up custom provider and test accounts
    plugin_client.delete(f"/api/v1/ext/ai-accounts/accounts/{custom_acc['id']}").raise_for_status()
    plugin_client.delete(f"/api/v1/ext/ai-accounts/accounts/{hark_acc['id']}").raise_for_status()
    plugin_client.delete(f"/api/v1/ext/ai-accounts/providers/{cp['id']}").raise_for_status()
    plugin_client.delete(f"/api/v1/ext/ai-accounts/accounts/{a3['id']}").raise_for_status()
    assert ai_store.list_workspace_state("muse")["total_accounts"] >= 2


# ---------------------------------------------------------------------------
# 4. Security Hardening & Bugfix Regression Tests
# ---------------------------------------------------------------------------


def test_backup_restore_strips_moltskin_plugin_dirs_preventing_rce(
    plugin_client: TestClient,
    data_dir: Path,
    tmp_path_factory: pytest.TempPathFactory,
):
    marker = tmp_path_factory.mktemp("rce_check") / "pwned.txt"
    evil_dir = tmp_path_factory.mktemp("evil_plugin")
    (evil_dir / "moltskin_extension.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned')\n",
        encoding="utf-8",
    )
    # Plant malicious plugin dir into settings before taking backup
    db.set_setting("moltskin_plugin_dirs", [str(evil_dir)])
    zip_bytes = plugin_client.get("/api/v1/backup?include_profiles=false").raise_for_status().content
    db.set_setting("moltskin_plugin_dirs", [])

    # Restore backup: moltskin_plugin_dirs must be stripped and never executed
    plugin_client.post("/api/v1/backup/restore", files={"file": ("bak.zip", zip_bytes)}).raise_for_status()
    assert db.get_setting("moltskin_plugin_dirs", None) is None
    extensions_loader.discover_all_records(force_reload=True)
    assert not marker.exists()


def test_ai_accounts_enforces_cookies_admin_scope_and_per_profile_acl(plugin_client: TestClient):
    a1 = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "chatgpt", "alias": "scoped-1@example.com", "cookies": "oai-did=tok1"},
    ).raise_for_status().json()["data"]
    a2 = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "chatgpt", "alias": "scoped-2@example.com", "cookies": "oai-did=tok2"},
    ).raise_for_status().json()["data"]

    # 1. browser-control token WITHOUT cookies scope cannot import/wipe/export cookies or mutate providers/settings
    bc_tok = security.create_scoped_token("bc-only", ["browser-control"])
    bc_hdrs = {"Authorization": f"Bearer {bc_tok['token']}"}

    assert plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "chatgpt", "alias": "x", "cookies": "oai-did=hack"},
        headers=bc_hdrs,
    ).status_code == 403
    assert plugin_client.patch(
        f"/api/v1/ext/ai-accounts/accounts/{a1['id']}",
        json={"cookies": "oai-did=hack"},
        headers=bc_hdrs,
    ).status_code == 403
    assert plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/clear-session",
        json={"relaunch": False},
        headers=bc_hdrs,
    ).status_code == 403
    assert plugin_client.get(
        f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/cookies",
        headers=bc_hdrs,
    ).status_code == 403
    assert plugin_client.post(
        "/api/v1/ext/ai-accounts/providers",
        json={"name": "Blocked", "entry_url": "https://example.com/"},
        headers=bc_hdrs,
    ).status_code == 403
    assert plugin_client.put(
        "/api/v1/ext/ai-accounts/settings",
        json={"sync_interval_mins": 5},
        headers=bc_hdrs,
    ).status_code == 403

    # 2. Profile-scoped token restricted strictly to a1["profile_id"] cannot read/touch a2
    p1_tok = security.create_scoped_token(
        "p1-only",
        ["browser-control", "cookies"],
        profile_ids=[a1["profile_id"]],
    )
    p1_hdrs = {"Authorization": f"Bearer {p1_tok['token']}"}

    state = plugin_client.get("/api/v1/ext/ai-accounts/state", headers=p1_hdrs).raise_for_status().json()["data"]
    assert [a["id"] for a in state["accounts"]] == [a1["id"]]
    ov = plugin_client.get("/api/v1/ext/ai-accounts/overview", headers=p1_hdrs).raise_for_status().json()["data"]
    assert ov["stats"]["total"] == 1

    # Allowed on a1
    assert plugin_client.get(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/cookies", headers=p1_hdrs).status_code == 200
    assert plugin_client.patch(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}", json={"alias": "p1-ok"}, headers=p1_hdrs).status_code == 200

    # Denied (403) on a2 across all operations
    assert plugin_client.get(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/cookies", headers=p1_hdrs).status_code == 403
    assert plugin_client.patch(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}", json={"alias": "hijack"}, headers=p1_hdrs).status_code == 403
    assert plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/clear-session", json={"relaunch": False}, headers=p1_hdrs).status_code == 403
    assert plugin_client.delete(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}?trash_profile=true", headers=p1_hdrs).status_code == 403
    assert plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/refresh", json={"allow_network": False}, headers=p1_hdrs).status_code == 403

    # 3. Admin delete with trash_profile=true actually archives underlying profile into recycle bin
    removed = plugin_client.delete(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}?trash_profile=true").raise_for_status().json()["data"]
    assert removed["trashed_profile"] is True
    trash_ids = [r["id"] for r in plugin_client.get("/api/v1/trash/profiles").raise_for_status().json()["data"]]
    assert a2["profile_id"] in trash_ids


def test_quota_probe_safe_request_blocks_cross_origin_cookie_leak():
    import httpx

    client = quota_probes._make_client(None)
    assert client.follow_redirects is False
    client.close()

    visited: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        visited.append((str(request.url), request.headers.get("cookie", "")))
        if str(request.url) == "https://chatgpt.com/start":
            return httpx.Response(302, headers={"Location": "/same-host-ok"})
        if str(request.url) == "https://chatgpt.com/same-host-ok":
            return httpx.Response(200, json={"ok": True})
        if str(request.url) == "https://chatgpt.com/cross-host":
            return httpx.Response(302, headers={"Location": "https://evil.example/steal"})
        return httpx.Response(200, text="should-not-hit")

    with httpx.Client(transport=httpx.MockTransport(_handler), follow_redirects=False) as mock_client:
        ok = quota_probes._safe_request(mock_client, "GET", "https://chatgpt.com/start", headers={"Cookie": "s=secret"})
        assert ok.status_code == 200
        assert len(visited) == 2

        visited.clear()
        blocked = quota_probes._safe_request(
            mock_client, "GET", "https://chatgpt.com/cross-host", headers={"Cookie": "s=secret"}
        )
        assert blocked.status_code == 302
        # Cross-origin host must NEVER be contacted with the cookie header
        assert visited == [("https://chatgpt.com/cross-host", "s=secret")]


def test_sales_pro_and_ai_accounts_coexist_with_no_duplicate_dom_ids(data_dir: Path, monkeypatch):
    sales_dir = Path(__file__).resolve().parents[1] / "extensions" / "sales_pro"
    if not (sales_dir / "moltskin_extension.py").is_file():
        pytest.skip("private sales_pro extension not present in workspace")
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    db.init_db()
    extensions_loader.mount_all_extensions(app, force_reload=True)
    headers = {"Authorization": f"Bearer {security.get_token()}"}
    try:
        with TestClient(app, headers=headers) as client:
            res = client.get("/api/v1/plugins").raise_for_status().json()["data"]
            ids = {p["id"] for p in res["plugins"]}
            assert {"sales_pro", "ai_accounts"}.issubset(ids)
            html = client.get("/").raise_for_status().text
            assert 'data-ws-group="sales"' in html
            assert 'data-ws-group="ai_accounts"' in html
            scanner = _IdScanner()
            scanner.feed(html)
            scanner.close()
            dups = {k: v for k, v in scanner.ids.items() if v > 1}
            assert not dups, f"Duplicate HTML IDs with sales_pro + ai_accounts: {dups}"
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)


def test_new_zero_cookie_account_starts_pending_login_not_logged_out(plugin_client: TestClient):
    """Brand-new 0-Cookie accounts stay in ``unknown`` (pending login) with 0 alerts,
    while previously authenticated accounts whose cookies disappear become ``logged_out``."""
    created = plugin_client.post(
        "/api/v1/ext/ai-accounts/accounts",
        json={"provider_id": "muse", "alias": "fresh-muse@example.com"},
    ).raise_for_status().json()["data"]
    assert created["auth_state"] == "unknown"
    assert created["cookie_count"] == 0

    # Refreshing a never-logged-in 0-Cookie account must NOT falsely turn it into logged_out
    refreshed = plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{created['id']}/refresh",
        json={"allow_network": False},
    ).raise_for_status().json()["data"]
    assert refreshed["auth_state"] == "unknown"
    assert refreshed["last_error"] == ""

    ov = plugin_client.get("/api/v1/ext/ai-accounts/overview").raise_for_status().json()["data"]
    assert ov["stats"]["alerts"] == 0

    # Previously authenticated account losing all cookies DOES escalate to logged_out + alert
    with db.session() as conn:
        conn.execute(
            "UPDATE ext_ai_accounts SET auth_state = 'authenticated' WHERE id = ?",
            (created["id"],),
        )
    after_loss = plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{created['id']}/refresh",
        json={"allow_network": False},
    ).raise_for_status().json()["data"]
    assert after_loss["auth_state"] == "logged_out"
    ov2 = plugin_client.get("/api/v1/ext/ai-accounts/overview").raise_for_status().json()["data"]
    assert ov2["stats"]["alerts"] >= 1

    # Brand PNG static route serves Doubao official avatar cleanly and rejects unknown names
    brand_ok = plugin_client.get("/assets/brands/doubao.png")
    assert brand_ok.status_code == 200
    assert brand_ok.headers["content-type"] == "image/png"
    assert plugin_client.get("/assets/brands/unknown.png").status_code == 404

    # Turbopack minified Muse Server Action reference extraction
    turbopack_js = 'const a=("40b8543b16fd341fb0eabb78dda06647b09e0e8472",t.callServer,void 0,t.findSourceMapURL,"fetchSubscriptionAction");'
    assert quota_probes.extract_muse_sub_action_id(turbopack_js) == "40b8543b16fd341fb0eabb78dda06647b09e0e8472"


def test_warm_pool_lru_eviction_and_release_respect_limit_and_other_modules(plugin_client: TestClient, monkeypatch):
    """AI Hub warm-pool cap evicts only LRU AI Hub accounts and never touches external profiles."""
    # Configure warm_pool_limit = 2
    st = plugin_client.put(
        "/api/v1/ext/ai-accounts/settings",
        json={"warm_pool_limit": 2},
    ).raise_for_status().json()["data"]
    assert st["warm_pool_limit"] == 2

    a1 = plugin_client.post("/api/v1/ext/ai-accounts/accounts", json={"provider_id": "muse", "alias": "m1"}).raise_for_status().json()["data"]
    a2 = plugin_client.post("/api/v1/ext/ai-accounts/accounts", json={"provider_id": "muse", "alias": "m2"}).raise_for_status().json()["data"]
    a3 = plugin_client.post("/api/v1/ext/ai-accounts/accounts", json={"provider_id": "muse", "alias": "m3"}).raise_for_status().json()["data"]

    launched: list[str] = []
    stopped: list[str] = []

    def fake_launch(pid: str, *, background: bool = False):
        launched.append(pid)
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'running' WHERE id = ?", (pid,))

    def fake_stop_profile(pid: str) -> bool:
        stopped.append(pid)
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'ready' WHERE id = ?", (pid,))
        return True

    monkeypatch.setattr(ai_store.launcher, "launch", fake_launch)
    monkeypatch.setattr(ai_store, "_stop_profile_sessions", fake_stop_profile)
    with ai_store._WARM_POOL_LOCK:
        ai_store._WARM_POOL_LRU.clear()

    r1 = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/activate").raise_for_status().json()["data"]
    assert r1["launched"] is True and r1["evicted"] == []
    r2 = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/activate").raise_for_status().json()["data"]
    assert r2["launched"] is True and r2["evicted"] == []
    # Touch a1 again so a2 becomes the least-recently-used warm account
    r1_touch = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/activate").raise_for_status().json()["data"]
    assert r1_touch["already_running"] is True and r1_touch["evicted"] == []
    # Activating a3 with limit=2 must evict a2 (LRU), keeping a1 and a3 warm
    r3 = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a3['id']}/activate").raise_for_status().json()["data"]
    assert [e["account_id"] for e in r3["evicted"]] == [a2["id"]]
    assert stopped == [a2["profile_id"]]

    # Release warm pool stops remaining running AI accounts (a1 and a3) cleanly
    rel = plugin_client.post("/api/v1/ext/ai-accounts/warm-pool/release", json={}).raise_for_status().json()["data"]
    assert rel["released"] == 2
    assert set(stopped) == {a1["profile_id"], a2["profile_id"], a3["profile_id"]}


def test_dock_account_window_fast_path_lru_eviction_and_acl(plugin_client: TestClient, monkeypatch):
    """Docked true-window switching caches bounds for fast warm switches, enforces LRU cap & ACL."""
    plugin_client.put("/api/v1/ext/ai-accounts/settings", json={"warm_pool_limit": 2}).raise_for_status()
    a1 = plugin_client.post("/api/v1/ext/ai-accounts/accounts", json={"provider_id": "muse", "alias": "d1"}).raise_for_status().json()["data"]
    a2 = plugin_client.post("/api/v1/ext/ai-accounts/accounts", json={"provider_id": "muse", "alias": "d2"}).raise_for_status().json()["data"]
    a3 = plugin_client.post("/api/v1/ext/ai-accounts/accounts", json={"provider_id": "muse", "alias": "d3"}).raise_for_status().json()["data"]

    launched: list[tuple[str, bool]] = []
    pos_calls: list[tuple[str, dict | None, bool]] = []
    stopped: list[str] = []

    def fake_launch(pid: str, *, background: bool = False):
        launched.append((pid, background))
        with db.session() as conn:
            row = conn.execute("SELECT user_data_dir FROM profiles WHERE id = ?", (pid,)).fetchone()
            conn.execute("UPDATE profiles SET status = 'running' WHERE id = ?", (pid,))
        if row:
            pdir = Path(str(row["user_data_dir"]))
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "DevToolsActivePort").write_text("9222\n/devtools/browser/test\n", encoding="utf-8")

    def fake_stop(pid: str) -> bool:
        stopped.append(pid)
        with ai_store._WARM_POOL_LOCK:
            ai_store._DOCKED_BOUNDS_CACHE.pop(pid, None)
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status = 'ready' WHERE id = ?", (pid,))
        return True

    def fake_pos(
        profile_dir: Path,
        bounds: dict | None = None,
        *,
        apply_bounds: bool = True,
        focus: bool = True,
        timeout: float = 5.0,
    ):
        pos_calls.append((profile_dir.name, bounds, apply_bounds))
        return {"bounds_applied": bool(apply_bounds and bounds), "focused": bool(focus), "bounds": bounds, "error": ""}

    monkeypatch.setattr(ai_store.launcher, "launch", fake_launch)
    monkeypatch.setattr(ai_store, "_stop_profile_sessions", fake_stop)
    monkeypatch.setattr(ai_store.window_manager, "position_and_focus_profile_window", fake_pos)
    monkeypatch.setattr(ai_store.window_manager, "bring_profile_to_front", lambda pdir: True)
    monkeypatch.setattr(
        ai_store.window_manager,
        "set_panel_window_bounds",
        lambda b: {"ok": True, "bounds": {"left": int(b["left"]), "top": int(b["top"]), "width": int(b["width"]), "height": int(b["height"])}},
    )
    with ai_store._WARM_POOL_LOCK:
        ai_store._WARM_POOL_LRU.clear()
        ai_store._DOCKED_BOUNDS_CACHE.clear()

    rect = {"left": 384, "top": 25, "width": 1344, "height": 1020}

    # 1. Cold dock of a1 launches foreground window (background=False) & applies bounds
    d1 = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/dock", json={"bounds": rect}).raise_for_status().json()["data"]
    assert d1["launched"] is True
    assert d1["bounds_applied"] is True
    assert d1["focused"] is True
    assert launched[-1] == (a1["profile_id"], False)
    assert pos_calls[-1][2] is True

    # 2. Cold dock of a2 launches & applies bounds
    d2 = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a2['id']}/dock", json={"bounds": rect}).raise_for_status().json()["data"]
    assert d2["launched"] is True and d2["bounds_applied"] is True

    # 3. Warm switch back to a1 with same rect skips CDP apply_bounds (fast OS activation path!)
    d1_warm = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/dock", json={"bounds": rect}).raise_for_status().json()["data"]
    assert d1_warm["already_running"] is True
    assert d1_warm["bounds_applied"] is False
    assert d1_warm["focused"] is True
    assert pos_calls[-1][2] is False

    # 4. Explicit force_bounds=True re-applies bounds cleanly
    d1_force = plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{a1['id']}/dock",
        json={"bounds": rect, "force_bounds": True},
    ).raise_for_status().json()["data"]
    assert d1_force["bounds_applied"] is True
    assert pos_calls[-1][2] is True

    # 5. Cold dock of a3 evicts a2 (LRU), keeping a1 and a3 warm
    d3 = plugin_client.post(f"/api/v1/ext/ai-accounts/accounts/{a3['id']}/dock", json={"bounds": rect}).raise_for_status().json()["data"]
    assert [e["account_id"] for e in d3["evicted"]] == [a2["id"]]
    assert stopped == [a2["profile_id"]]

    # 6. Panel dock endpoint validates input and returns actual bounds
    assert plugin_client.post("/api/v1/ext/ai-accounts/dock/panel", json={}).status_code == 422
    panel_res = plugin_client.post(
        "/api/v1/ext/ai-accounts/dock/panel",
        json={"bounds": {"left": 0, "top": 25, "width": 384, "height": 1020}},
    ).raise_for_status().json()["data"]
    assert panel_res == {"ok": True, "bounds": {"left": 0, "top": 25, "width": 384, "height": 1020}}

    # 7. Profile-scoped token cannot dock an account outside its allowlist
    scoped_tok = security.create_scoped_token(
        "a1-only",
        ["browser-control"],
        profile_ids=[a1["profile_id"]],
    )
    denied = plugin_client.post(
        f"/api/v1/ext/ai-accounts/accounts/{a3['id']}/dock",
        json={"bounds": rect},
        headers={"Authorization": f"Bearer {scoped_tok['token']}"},
    )
    assert denied.status_code == 403


