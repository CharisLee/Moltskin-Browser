"""Regression tests for unified auto/human/fast input mode across CDP, API, SDK, MCP, and Side Agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from moltskin.client import MoltskinClient
from moltskin.input_mode import normalize_input_mode, parse_request_input_mode, resolve_input_mode
from moltskin.services.core import agent as side_agent
from moltskin.services.core import cdp, cdp_async, cdp_ops, main, mcp_server
from moltskin.services.core.cdp_ops import runner
from moltskin.services.core.security import get_token


@pytest.mark.parametrize(
    ("url", "expected_mode", "reason_prefix"),
    [
        # Social media -> biometric human
        ("https://x.com/home", "human", "social_domain:x.com"),
        ("https://mobile.twitter.com/compose/tweet", "human", "social_domain:twitter.com"),
        ("https://www.tiktok.com/creator-center/upload", "human", "social_domain:tiktok.com"),
        ("https://www.instagram.com/direct/inbox/", "human", "social_domain:instagram.com"),
        ("https://creator.xiaohongshu.com/publish/publish", "human", "social_domain:xiaohongshu.com"),
        ("https://www.douyin.com/user/self", "human", "social_domain:douyin.com"),
        ("https://www.linkedin.com/feed/", "human", "social_domain:linkedin.com"),
        ("https://studio.youtube.com/channel/UC123", "human", "social_domain:youtube.com"),
        ("https://www.facebook.com/groups/feed/", "human", "social_domain:facebook.com"),
        ("https://www.reddit.com/r/python/", "human", "social_domain:reddit.com"),
        ("https://www.threads.net/@demo", "human", "social_domain:threads.net"),
        ("https://member.bilibili.com/platform/home", "human", "social_domain:bilibili.com"),
        ("https://discord.com/channels/@me", "human", "social_domain:discord.com"),
        # High-risk e-commerce / payments / auth / consumer AI -> biometric human
        ("https://sellercentral.amazon.co.uk/orders-v3", "human", "high_risk_domain:"),
        ("https://www.amazon.de/dp/B001", "human", "high_risk_domain:amazon"),
        ("https://shopee.tw/cart", "human", "high_risk_domain:shopee"),
        ("https://www.ebay.co.uk/sh/ovw", "human", "high_risk_domain:ebay"),
        ("https://admin.shopify.com/store/demo", "human", "high_risk_domain:shopify.com"),
        ("https://www.paypal.com/myaccount/summary", "human", "high_risk_domain:paypal.com"),
        ("https://dashboard.stripe.com/payments", "human", "high_risk_domain:stripe.com"),
        ("https://accounts.google.com/v3/signin", "human", "high_risk_domain:accounts.google.com"),
        ("https://chatgpt.com/", "human", "high_risk_domain:chatgpt.com"),
        ("https://claude.ai/new", "human", "high_risk_domain:claude.ai"),
        ("https://github.com/login", "human", "high_risk_path:/login"),
        ("https://custom-store.example/checkout", "human", "high_risk_path:/checkout"),
        ("https://auth.custom-saas.example/welcome", "human", "high_risk_subdomain:auth"),
        # Normal tasks, documentation & loopback QA -> fast
        ("https://example.com/", "fast", "normal_task"),
        ("https://docs.python.org/3/library/json.html", "fast", "normal_task"),
        ("https://docs.stripe.com/api/charges", "fast", "normal_task"),
        ("https://github.com/yushui2022/Moltskin-Browser/issues", "fast", "normal_task"),
        ("https://en.wikipedia.org/wiki/Account", "fast", "normal_task"),
        ("https://news.ycombinator.com/", "fast", "normal_task"),
        ("http://127.0.0.1:8765/login", "fast", "local_host"),
        ("http://localhost:3000/checkout", "fast", "local_host"),
        ("http://[::1]:8080/form", "fast", "local_host"),
        ("http://192.168.1.50/login", "fast", "local_host"),
        ("about:blank", "fast", "non_http"),
        ("", "fast", "empty_url"),
    ],
)
def test_resolve_input_mode_auto_classification(url: str, expected_mode: str, reason_prefix: str) -> None:
    decision = resolve_input_mode(url, mode="auto")
    assert decision.mode == expected_mode
    assert decision.humanized is (expected_mode == "human")
    assert decision.reason.startswith(reason_prefix)


def test_resolve_input_mode_overrides_and_precedence() -> None:
    assert resolve_input_mode("https://x.com/home", mode="fast").mode == "fast"
    assert resolve_input_mode("https://x.com/home", mode=False).mode == "fast"
    assert resolve_input_mode("http://127.0.0.1:8080/form", mode="human").mode == "human"
    assert resolve_input_mode("http://127.0.0.1:8080/form", mode=True).mode == "human"
    assert normalize_input_mode("biometric") == "human"
    assert normalize_input_mode("direct") == "fast"

    with pytest.raises(ValueError, match="Unsupported input_mode"):
        normalize_input_mode("turbo")

    assert parse_request_input_mode({"input_mode": "fast", "humanize": True}) == "fast"
    assert parse_request_input_mode({"fast": True, "humanize": True}) == "fast"
    assert parse_request_input_mode({"fast": False, "humanize": False}) == "human"
    assert parse_request_input_mode({"humanize": False}) == "fast"
    assert parse_request_input_mode({"humanize": True}) == "human"
    assert parse_request_input_mode({}) == "auto"


@pytest.mark.parametrize(
    ("url", "mode", "expect_human"),
    [
        ("https://x.com/home", "auto", True),
        ("https://example.com/form", "auto", False),
        ("http://127.0.0.1:8080/form", "auto", False),
        ("https://x.com/home", "fast", False),
        ("http://127.0.0.1:8080/form", "human", True),
    ],
)
def test_cdp_ops_resolve_auto_human_and_fast_from_live_tab_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    url: str,
    mode: str,
    expect_human: bool,
) -> None:
    class _FakeCDPSession:
        def __init__(self) -> None:
            self.profile_dir = tmp_path
            self.events: list[tuple[str, dict[str, Any]]] = []

        def attach_page(self, target_id: str = "", *, activate: bool = False):
            return "sid-1", {"target_id": target_id or "tab-1", "url": url, "title": "Test"}

        def page_targets(self):
            return [{"target_id": "tab-1", "url": url, "title": "Test"}]

        def watch_input_dialogs(self, sid: str, dialog_mode: str | None = None, prompt_text: str = ""):
            class _NoDialogs:
                handled: list[Any] = []

            return _NoDialogs()

        def eval_isolated(self, sid: str, expression: str):
            if "getBoundingClientRect" in expression or "scrollIntoView" in expression:
                return {
                    "x": 240.0,
                    "y": 180.0,
                    "width": 120.0,
                    "height": 36.0,
                    "viewport_w": 1280.0,
                    "viewport_h": 800.0,
                    "tag": "input",
                    "has_value": False,
                }
            if "is_text_like" in expression:
                return {"is_text_like": True, "length": 5}
            return None

        def call(self, method: str, params: dict[str, Any] | None = None, *, session_id: str | None = None):
            self.events.append((method, dict(params or {})))
            return {}

        def send_async(self, method: str, params: dict[str, Any] | None = None, *, session_id: str | None = None):
            self.events.append((method, dict(params or {})))
            return len(self.events)

    monkeypatch.setattr(runner.time, "sleep", lambda _: None)

    click_session = _FakeCDPSession()
    clicked = cdp_ops.run_sync(click_session, cdp_ops.click_op("#submit", humanize_input=mode))
    assert clicked["humanized"] is expect_human
    assert clicked["input_mode"] == ("human" if expect_human else "fast")
    if expect_human:
        assert clicked["trajectory_steps"] >= 5
    else:
        assert clicked["trajectory_steps"] == 1

    fill_session = _FakeCDPSession()
    filled = cdp_ops.run_sync(fill_session, cdp_ops.fill_op("#name", "Hello", humanize_input=mode))
    assert filled["humanized"] is expect_human
    assert filled["input_mode"] == ("human" if expect_human else "fast")
    if expect_human:
        assert filled["keystrokes"] == len("Hello")
        assert any(m == "Input.dispatchKeyEvent" for m, _ in fill_session.events)
    else:
        assert filled["keystrokes"] == 1
        assert any(m == "Input.insertText" and p.get("text") == "Hello" for m, p in fill_session.events)


def test_side_agent_tools_forward_scope_state_and_unified_input_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    sleeps: list[float] = []
    current_url = {"value": "https://example.com/form"}

    monkeypatch.setattr(side_agent, "_running_profile_dir", lambda pid: Path("/tmp") / pid)
    monkeypatch.setattr(side_agent, "_capture_preview_jpeg", lambda pid, target_id="": None)
    monkeypatch.setattr(side_agent, "_profile_brief", lambda pid: {"id": pid, "name": "Demo", "seq": 1, "social_platform": ""})
    monkeypatch.setattr(side_agent, "upsert_window_memory", lambda *a, **kw: None)
    monkeypatch.setattr("moltskin.services.core.agent_tools.page_tools.live_view.live_manager.ensure_passive_ready", lambda *a, **kw: None)
    monkeypatch.setattr("moltskin.services.core.agent_tools.page_tools.live_view.live_manager.get_last_cursor", lambda pid: None)
    monkeypatch.setattr("moltskin.browser_cli.time.sleep", sleeps.append)

    monkeypatch.setattr(cdp, "list_pages", lambda pdir: [{"target_id": "t1", "url": current_url["value"], "title": "Page"}])
    monkeypatch.setattr(cdp, "new_page", lambda pdir, url="about:blank": {"target_id": "t2", "url": url, "title": ""})
    monkeypatch.setattr(cdp, "activate_page", lambda pdir, target_id="": (calls.append(("activate_page", {"target_id": target_id})) or {"target_id": target_id}))

    def fake_navigate(pdir, url, **kw):
        current_url["value"] = url
        calls.append(("navigate", {"url": url, **kw}))
        return {"target_id": kw.get("target_id") or "t1", "url": url, "title": "Loaded"}

    def fake_snapshot(pdir, **kw):
        calls.append(("snapshot", dict(kw)))
        return {
            "target_id": kw.get("target_id") or "t1",
            "url": current_url["value"],
            "title": "Loaded",
            "scope": kw.get("scope", "all"),
            "elements": [
                {"selector": "#name", "tag": "input", "type": "text", "role": "textbox", "label": "Name"},
                {"selector": "#country", "tag": "select", "role": "combobox", "label": "Country"},
                {"selector": "#save", "tag": "button", "role": "button", "label": "Save"},
            ],
            "text": "Loaded form",
            "text_offset": 0,
            "next_text_offset": None,
        }

    def fake_wait_for(pdir, **kw):
        calls.append(("wait_for", dict(kw)))
        return {"target_id": kw.get("target_id") or "t1", "matched": True}

    def fake_click(pdir, selector=None, **kw):
        dec = resolve_input_mode(current_url["value"], mode=kw.get("humanize_input", "auto"))
        calls.append(("click", {"selector": selector, "req": kw.get("humanize_input"), "resolved": dec.mode}))
        return {"target_id": "t1", "clicked": True, "selector": selector, "humanized": dec.humanized, "input_mode": dec.mode}

    def fake_fill(pdir, selector, value, **kw):
        dec = resolve_input_mode(current_url["value"], mode=kw.get("humanize_input", "auto"))
        calls.append(("fill", {"selector": selector, "value": value, "req": kw.get("humanize_input"), "resolved": dec.mode}))
        return {"target_id": "t1", "filled": True, "verified": True, "humanized": dec.humanized, "input_mode": dec.mode}

    def fake_scroll(pdir, **kw):
        dec = resolve_input_mode(current_url["value"], mode=kw.get("humanize_input", "auto"))
        calls.append(("scroll", {"req": kw.get("humanize_input"), "resolved": dec.mode}))
        return {"target_id": "t1", "scrolled": True, "scroll_y": 500, "humanized": dec.humanized, "input_mode": dec.mode}

    def fake_press(pdir, key, **kw):
        dec = resolve_input_mode(current_url["value"], mode=kw.get("humanize_input", "auto"))
        calls.append(("press", {"key": key, "req": kw.get("humanize_input"), "resolved": dec.mode}))
        return {"target_id": "t1", "pressed": key, "humanized": dec.humanized, "input_mode": dec.mode}

    monkeypatch.setattr(cdp, "navigate", fake_navigate)
    monkeypatch.setattr(cdp, "snapshot", fake_snapshot)
    monkeypatch.setattr(cdp, "wait_for", fake_wait_for)
    monkeypatch.setattr(cdp, "click", fake_click)
    monkeypatch.setattr(cdp, "fill", fake_fill)
    monkeypatch.setattr(cdp, "scroll", fake_scroll)
    monkeypatch.setattr(cdp, "press_key", fake_press)

    # 1. Single-step Side Agent tools forward scope, state, and auto/override input modes
    side_agent.execute_agent_tool("snapshot_page", {"profile_id": "pf_1", "scope": "viewport"})
    assert calls[-1] == ("snapshot", {"max_elements": 60, "target_id": "", "text_offset": 0, "requested_fields": None, "scope": "viewport"})

    side_agent.execute_agent_tool("wait_for_page", {"profile_id": "pf_1", "selector": "#spinner", "state": "hidden", "url_contains": "/form"})
    assert calls[-1][0] == "wait_for"
    assert calls[-1][1]["state"] == "hidden"
    assert calls[-1][1]["url_contains"] == "/form"

    # Normal URL under default auto -> fast; explicit human -> human
    click_normal = side_agent.execute_agent_tool("click_element", {"profile_id": "pf_1", "selector": "#save"})
    assert click_normal["result"]["input_mode"] == "fast"
    assert "快速点击" in click_normal["summary"]

    click_human = side_agent.execute_agent_tool("click_element", {"profile_id": "pf_1", "selector": "#save", "input_mode": "human"})
    assert click_human["result"]["input_mode"] == "human"
    assert "拟人点击" in click_human["summary"]

    # 2. Batch run_browser_steps forwards scope="viewport", state="hidden", select_option, and auto mode!
    calls.clear()
    sleeps.clear()
    side_agent.execute_agent_tool(
        "run_browser_steps",
        {
            "profile_id": "pf_1",
            "steps": [
                {"action": "open_or_reuse_tab", "url": "https://example.com/form"},
                {"action": "snapshot_text", "scope": "viewport", "max_elements": 12, "include_text": False},
                {"action": "fill", "target": "@1", "value": "Case"},
                {"action": "select_option", "target": "@2", "value": "de"},
                {"action": "click", "target": "@3"},
                {"action": "wait_for", "selector": "#spinner", "state": "hidden", "timeout": 3},
            ],
        },
    )
    assert any(name == "activate_page" for name, _ in calls)
    snap_call = next(payload for name, payload in calls if name == "snapshot")
    assert snap_call["scope"] == "viewport"
    assert snap_call["max_elements"] == 12
    assert snap_call["include_text"] is False
    wait_call = next(payload for name, payload in calls if name == "wait_for")
    assert wait_call["state"] == "hidden"
    # On normal URL under auto mode: all actions resolve to fast AND zero inter-step sleeps
    assert all(payload["resolved"] == "fast" for name, payload in calls if name in ("click", "fill"))
    assert sleeps == []

    # 3. Same run_browser_steps on social media auto-engages biometric input AND inter-step pacing!
    calls.clear()
    sleeps.clear()
    side_agent.execute_agent_tool(
        "run_browser_steps",
        {
            "profile_id": "pf_1",
            "steps": [
                {"action": "open_or_reuse_tab", "url": "https://x.com/home"},
                {"action": "snapshot_text"},
                {"action": "fill", "target": "@1", "value": "Hello X"},
                {"action": "click", "target": "@3"},
            ],
        },
    )
    assert all(payload["resolved"] == "human" for name, payload in calls if name in ("click", "fill"))
    assert len(sleeps) == 1
    assert 0.2 <= sleeps[0] <= 0.75


def test_http_api_sdk_and_mcp_input_mode_forwarding_and_validation(data_dir, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, Any]] = []

    async def fake_dispatch(name: str, directory, *args, **kwargs):
        seen.append((name, kwargs.get("humanize_input")))
        return {"target_id": "t1", "ok": True, "humanized": kwargs.get("humanize_input") == "human"}

    from moltskin.services.core import profile_helpers

    monkeypatch.setattr(profile_helpers, "_running_chromium_dir", lambda pid: data_dir)
    monkeypatch.setattr(cdp_async, "dispatch", fake_dispatch)

    token = get_token()
    with TestClient(main.app, headers={"Authorization": f"Bearer {token}"}) as api:
        def request(method: str, path: str, **kwargs):
            response = api.request(method, f"/api/v1{path}", **kwargs)
            response.raise_for_status()
            return response.json()["data"]

        monkeypatch.setattr(mcp_server, "_request", request)
        with MoltskinClient(base_url="http://testserver", token=token) as sdk:
            monkeypatch.setattr(sdk, "_request", request)
            # Defaults send "auto" across SDK and MCP
            sdk.click("pf_1", "#btn")
            mcp_server.click_page("pf_1", selector="#btn")
            sdk.fill("pf_1", "#name", "Ada", input_mode="fast")
            mcp_server.fill_page("pf_1", selector="#name", value="Ada", humanize=False)
            sdk.press_key("pf_1", "Enter", input_mode="human")
            mcp_server.scroll_page("pf_1", delta_y=300, input_mode="human")

        bad = api.post("/api/v1/profiles/pf_1/pages/click", json={"selector": "#btn", "input_mode": "turbo"})
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "INVALID_INPUT_MODE"

    assert seen == [
        ("click", "auto"),
        ("click", "auto"),
        ("fill", "fast"),
        ("fill", "fast"),
        ("press_key", "human"),
        ("scroll", "human"),
    ]
