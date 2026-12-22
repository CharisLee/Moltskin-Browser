"""Tests for the built-in DeepSeek Side Agent (encrypted config, 3 modes, SSE confirm loop & UI)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import shutil
import subprocess
import threading
from typing import Any, Iterator
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import pytest

from chromium.native import CDP_STEALTH_CAPABILITY, default_binary, probe_capabilities
from moltskin.services.core import agent as side_agent
from moltskin.services.core import db, main
from moltskin.services.core.security import get_token


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in raw_text.split("\n\n"):
        line = block.strip()
        if line.startswith("data:"):
            events.append(json.loads(line[5:].strip()))
    return events


def _native_ready() -> bool:
    if os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1":
        return False
    try:
        binary, _, caps = probe_capabilities(default_binary())
    except Exception:  # noqa: BLE001
        return False
    return bool(binary and CDP_STEALTH_CAPABILITY in caps)


def test_read_window_pages_preserves_evidence_and_counts_screenshots_separately(monkeypatch):
    names = ["one", "two", "three", "four"]
    body = "常" * 3900 + "末尾字段"
    barrier = threading.Barrier(4)
    monkeypatch.setattr(side_agent, "_profile_brief", lambda pid: {"name": pid, "seq": names.index(pid) + 1})
    monkeypatch.setattr(side_agent, "_running_profile_dir", lambda pid: pid)
    monkeypatch.setattr(side_agent, "upsert_window_memory", lambda *a, **kw: None)

    def read_page(pid, *, max_elements, text_offset, requested_fields, target_id="", scope="all"):
        if max_elements == 20:
            barrier.wait(timeout=5)
        else:
            assert target_id == "tab-one"
        if pid == "four":
            raise RuntimeError("页面已关闭")
        fields = [{"label": label, "excerpt": label if label in body else None} for label in (requested_fields or [])]
        return {
            "target_id": "tab-" + pid, "title": pid, "url": f"https://{pid}.test/",
            "text": body, "text_offset": text_offset, "next_text_offset": None, "elements": [],
            "field_matches": fields,
        }

    def capture(pid, *, target_id):
        assert target_id == ("" if pid == "four" else "tab-" + pid)
        return "preview" if pid in ("one", "four") else None

    monkeypatch.setattr(side_agent.cdp, "snapshot", read_page)
    monkeypatch.setattr(side_agent, "_capture_preview_jpeg", capture)
    multi = side_agent.execute_agent_tool("compare_windows_snapshots", {
        "profile_ids": [" one ", "two", "one", "three", "four", " two "],
        "text_offset": 4000, "requested_fields": ["末尾字段", "缺失标签"],
    })
    result = multi["result"]
    single = side_agent.execute_agent_tool("snapshot_page", {
        "profile_id": "one", "text_offset": 4000, "target_id": result["windows"][0]["target_id"],
    })
    assert (result["pages_read"], result["screenshots"]) == (3, 2)
    assert [w["name"] for w in result["windows"]] == names
    for window in result["windows"][:3]:
        assert window["text_excerpt"] == single["result"]["text"] == body
        assert window["text_offset"] == 4000 and window["next_text_offset"] is None
        assert window["url"] == f"https://{window['title']}.test/"
    assert result["windows"][3]["error"] == "页面已关闭"
    assert [item["has_preview"] for item in multi["card"]["items"]] == [True, False, False, True]
    assert multi["card"]["card_type"] == "snapshot_report"
    assert multi["card"]["requested_fields"] == ["末尾字段", "缺失标签"]
    assert multi["card"]["items"][0]["missing_fields"] == ["缺失标签"]
    assert multi["card"]["items"][0]["matched_fields"] == ["末尾字段"]
    assert "missing_fields" not in multi["card"]["items"][3]
    assert all("text_excerpt" not in item and "elements" not in item for item in multi["card"]["items"])
    assert all("target_id" not in item for item in multi["card"]["items"])


def test_compare_window_limit_counts_distinct_windows_before_reading(monkeypatch):
    ids = [f"window-{i}" for i in range(8)]
    reads = []
    monkeypatch.setattr(side_agent, "_profile_brief", lambda pid: None)

    def offline_window(pid):
        reads.append(pid)
        raise side_agent.AgentError("测试窗口已关闭")

    monkeypatch.setattr(side_agent, "_running_profile_dir", offline_window)
    tool = "compare_windows_snapshots"
    args = {"profile_ids": [ids[0], *ids, ids[-1]]}
    outcome = side_agent.execute_agent_tool(tool, args)
    assert [item["profile_id"] for item in outcome["card"]["items"]] == ids
    assert sorted(reads) == sorted(ids)
    assert "8 个窗口" in side_agent.describe_tool_call(tool, args)[0]

    reads.clear()
    with pytest.raises(side_agent.AgentError, match="9 个不同窗口.*每批最多 8"):
        side_agent.execute_agent_tool(tool, {"profile_ids": [*ids, "window-9"]})
    assert not reads


@pytest.mark.skipif(not shutil.which("node"), reason="JavaScript runtime required")
def test_snapshot_text_cursor_reads_past_the_first_page_without_scrolling(monkeypatch):
    body = "İ" * 3999 + "🙂" + "末尾字段: MODE[A+B] = ACTIVE"

    class DocumentSession:
        def __init__(self, path):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def attach_page(self, target_id):
            return "session", {"target_id": "tab"}

        def eval_isolated(self, sid, script):
            globals_js = (
                "const location = {href: 'https://local.test/'};"
                "const window = {innerWidth: 800, innerHeight: 600, scrollX: 0, scrollY: 0};"
                "const document = {title: 'Test', readyState: 'complete', querySelectorAll: () => [],"
                f"body: {{innerText: {json.dumps(body)}}}}};"
            )
            result = subprocess.run(["node", "-"], input=globals_js + "console.log(JSON.stringify(" + script + "));",
                                    text=True, capture_output=True, check=True)
            return json.loads(result.stdout)

    monkeypatch.setattr(side_agent.cdp, "CDPBrowserSession", DocumentSession)
    first = side_agent.cdp.snapshot("unused", requested_fields=["mode[a+b]", "不存在", " MODE[A+B] "])
    second = side_agent.cdp.snapshot("unused", text_offset=first["next_text_offset"])
    assert first["text_offset"] == 0 and first["next_text_offset"] == 3999
    assert second["text_offset"] == 3999 and second["next_text_offset"] is None
    assert first["text"] + second["text"] == body
    assert len(first["field_matches"]) == 2
    assert "MODE[A+B] = ACTIVE" in first["field_matches"][0]["excerpt"]
    assert first["field_matches"][1] == {"label": "不存在", "excerpt": None}
    assert "field_matches" not in second
    assert second["viewport"]["scroll_y"] == 0
    beyond = side_agent.cdp.snapshot("unused", text_offset=9000)
    assert beyond["text"] == "" and beyond["next_text_offset"] is None
    with pytest.raises(side_agent.cdp.CDPError, match="text_offset"):
        side_agent.cdp.snapshot("unused", text_offset=-1)
    with pytest.raises(side_agent.cdp.CDPError, match="12"):
        side_agent.cdp.snapshot("unused", requested_fields=["标签"] * 13)


def test_deepseek_config_encryption_and_settings_isolation(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        init_cfg = client.get("/api/v1/agent/config").raise_for_status().json()["data"]
        assert init_cfg["has_api_key"] is False
        assert init_cfg["provider"] == "deepseek"
        assert init_cfg["model"] == "deepseek-chat"
        assert init_cfg["mode"] == "confirm_account"

        saved = (
            client.put(
                "/api/v1/agent/config",
                json={
                    "api_key": "sk-deepseek-prod-secret-8899",
                    "model": "deepseek-reasoner",
                    "mode": "confirm_publish",
                },
            )
            .raise_for_status()
            .json()["data"]
        )
        assert saved["has_api_key"] is True
        assert saved["masked_key"] == "sk-d••••8899"
        assert saved["model"] == "deepseek-reasoner"
        assert saved["mode"] == "confirm_publish"

        # Ciphertext stored in SQLite and never leaked in GET /settings
        raw_stored = db.get_setting(side_agent.SETTING_API_KEY)
        assert str(raw_stored).startswith("enc:v1:")
        public_settings = client.get("/api/v1/settings").raise_for_status().json()["data"]
        assert side_agent.SETTING_API_KEY not in public_settings


def test_confirmation_modes_unit_logic():
    approved: set[str] = set()
    # Read-only never needs confirmation
    assert side_agent._needs_confirmation("confirm_account", "list_profiles", {}, approved) is None

    # confirm_account pauses on first profile action, then allows non-publish actions on approved profile, then pauses on publish
    assert side_agent._needs_confirmation("confirm_account", "launch_profile", {"profile_id": "pf_1"}, approved) == "account"
    approved.add("pf_1")
    assert side_agent._needs_confirmation("confirm_account", "navigate_page", {"profile_id": "pf_1", "url": "https://x.com"}, approved) is None
    assert side_agent._needs_confirmation("confirm_account", "type_text_human", {"profile_id": "pf_1", "text": "draft"}, approved) is None
    assert (
        side_agent._needs_confirmation(
            "confirm_account",
            "click_element",
            {"profile_id": "pf_1", "selector": "#post-btn", "purpose": "publish_or_submit"},
            approved,
        )
        == "publish"
    )

    # confirm_publish allows launch/drafting automatically and only pauses on publish
    assert side_agent._needs_confirmation("confirm_publish", "launch_profile", {"profile_id": "pf_2"}, set()) is None
    assert side_agent._needs_confirmation("confirm_publish", "type_text_human", {"profile_id": "pf_2", "text": "draft"}, set()) is None
    assert (
        side_agent._needs_confirmation(
            "confirm_publish",
            "click_element",
            {"profile_id": "pf_2", "selector": "button[data-testid='tweetButton']"},
            set(),
        )
        == "publish"
    )

    # auto never pauses
    assert (
        side_agent._needs_confirmation(
            "auto",
            "click_element",
            {"profile_id": "pf_2", "selector": "#submit", "purpose": "publish_or_submit"},
            set(),
        )
        is None
    )


@pytest.mark.skipif(not _native_ready(), reason="Native Moltskin Chromium required")
def test_side_agent_confirm_flow_and_ui_drawer_with_native_chromium(data_dir, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    class MockSocialServer(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            return

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            html = """<!doctype html>
<html><body style="padding:28px;font-family:sans-serif">
  <h2>X Post Composer</h2>
  <textarea id="post-input" style="width:320px;height:90px;display:block;margin-bottom:12px"></textarea>
  <button id="publish-btn" onclick="window.__publishedText = document.getElementById('post-input').value; this.textContent='Published!';">Post</button>
  <script>
    window.__pasteCount = 0;
    window.__publishedText = '';
    document.addEventListener('paste', () => { window.__pasteCount++; }, true);
  </script>
</body></html>"""
            self.wfile.write(html.encode("utf-8"))

    social_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockSocialServer)
    port = social_srv.server_address[1]
    threading.Thread(target=social_srv.serve_forever, daemon=True).start()

    try:
        with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
            client.put(
                "/api/v1/agent/config",
                json={"api_key": "sk-test-mock-deepseek", "model": "deepseek-reasoner", "mode": "confirm_account"},
            ).raise_for_status()

            prof = (
                client.post(
                    "/api/v1/profiles",
                    json={
                        "name": "X 创作者矩阵 #01",
                        "headless": True,
                        "social_platform": "x",
                        "account_username": "@moltskin_ai",
                    },
                )
                .raise_for_status()
                .json()["data"]
            )
            pid = prof["id"]

            round_counter = {"n": 0}

            def fake_deepseek_stream(
                messages: list[dict[str, Any]],
                *,
                model: str,
                api_key: str,
                cancel_event: threading.Event,
            ) -> Iterator[dict[str, Any]]:
                round_counter["n"] += 1
                n = round_counter["n"]
                if n == 1:
                    yield {"type": "reasoning", "delta": "先查询用户的 X 账号环境列表…"}
                    msg = {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": "先查询用户的 X 账号环境列表…",
                        "tool_calls": [
                            {
                                "id": "call_r1",
                                "type": "function",
                                "function": {"name": "list_profiles", "arguments": json.dumps({"platform": "x"})},
                            }
                        ],
                    }
                    yield {"type": "_assistant_done", "message": msg}
                elif n == 2:
                    yield {"type": "text", "delta": "已定位到您的 X 账号，准备打开窗口并输入贴文草稿。"}
                    msg = {
                        "role": "assistant",
                        "content": "已定位到您的 X 账号，准备打开窗口并输入贴文草稿。",
                        "tool_calls": [
                            {
                                "id": "call_r2_launch",
                                "type": "function",
                                "function": {"name": "launch_profile", "arguments": json.dumps({"profile_id": pid})},
                            },
                            {
                                "id": "call_r2_nav",
                                "type": "function",
                                "function": {
                                    "name": "navigate_page",
                                    "arguments": json.dumps({"profile_id": pid, "url": f"http://127.0.0.1:{port}/compose"}),
                                },
                            },
                            {
                                "id": "call_r2_type",
                                "type": "function",
                                "function": {
                                    "name": "type_text_human",
                                    "arguments": json.dumps(
                                        {"profile_id": pid, "selector": "#post-input", "text": "Hello DeepSeek 中控!"}
                                    ),
                                },
                            },
                        ],
                    }
                    yield {"type": "_assistant_done", "message": msg}
                elif n == 3:
                    yield {"type": "text", "delta": "草稿已输入完毕，请确认是否点击发布按钮："}
                    msg = {
                        "role": "assistant",
                        "content": "草稿已输入完毕，请确认是否点击发布按钮：",
                        "tool_calls": [
                            {
                                "id": "call_r3_pub",
                                "type": "function",
                                "function": {
                                    "name": "click_element",
                                    "arguments": json.dumps(
                                        {
                                            "profile_id": pid,
                                            "selector": "#publish-btn",
                                            "purpose": "publish_or_submit",
                                        }
                                    ),
                                },
                            }
                        ],
                    }
                    yield {"type": "_assistant_done", "message": msg}
                else:
                    yield {"type": "text", "delta": "✓ 推文已成功为您发布！"}
                    yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "✓ 推文已成功为您发布！"}}

            monkeypatch.setattr(side_agent, "stream_deepseek_completion", fake_deepseek_stream)
            # Rebind default parameter reference via orchestrator methods using monkeypatched function
            orig_turn = side_agent.orchestrator.stream_user_turn
            orig_cfm = side_agent.orchestrator.stream_confirmation
            monkeypatch.setattr(
                side_agent.orchestrator,
                "stream_user_turn",
                lambda **kw: orig_turn(**{**kw, "completion_fn": fake_deepseek_stream}),
            )
            monkeypatch.setattr(
                side_agent.orchestrator,
                "stream_confirmation",
                lambda **kw: orig_cfm(**{**kw, "completion_fn": fake_deepseek_stream}),
            )

            binary, _, _ = probe_capabilities(default_binary())
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=str(binary), headless=True)
                    page = browser.new_page(viewport={"width": 1360, "height": 820})

                    def serve(route):
                        req = route.request
                        u = urlsplit(req.url)
                        target = u.path + ("?" + u.query if u.query else "")
                        fwd_headers = {k: v for k, v in req.headers.items() if k.lower() not in ("host", "origin", "referer")}
                        resp = client.request(req.method, target, headers=fwd_headers, content=req.post_data_buffer)
                        route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

                    page.route("http://panel.test/**", serve)
                    page.goto("http://panel.test/#/windows", wait_until="networkidle")

                    # Pull out the right-hand Side Agent column!
                    page.locator("#openSideAgentBtn").click()
                    expect(page.locator("#agentDock")).to_have_class(re.compile(r"\bopen\b"))

                    # Send user instruction
                    page.locator("#agentInput").fill("给我的 X 账号发一条贴文：Hello DeepSeek 中控!")
                    page.locator("#agentSendBtn").click()

                    # 1st pause: Account Confirmation Card appears with @moltskin_ai
                    first_card = page.locator(".agent-confirm-card").first
                    expect(first_card).to_be_visible(timeout=15000)
                    expect(first_card).to_contain_text("@moltskin_ai")
                    expect(first_card).to_contain_text("确认执行窗口操作")

                    # Click confirm -> launches window, navigates, human-types draft, updates Live Monitor, and pauses at Publish!
                    first_card.locator('[data-cfm="yes"]').click()
                    pub_card = page.locator(".agent-confirm-card.publish")
                    expect(pub_card).to_be_visible(timeout=25000)
                    expect(page.locator("#agentLiveMonitor")).to_be_visible()

                    # Click confirm publish -> clicks #publish-btn and finishes!
                    pub_card.locator('[data-cfm="yes"]').click()
                    expect(page.locator("#agentTimeline")).to_contain_text("推文已成功为您发布", timeout=20000)

                    browser.close()

                # Verify inside the actual target Moltskin Chromium profile that text was human-typed (0 paste) & published!
                check = (
                    client.post(
                        f"/api/v1/profiles/{pid}/pages/evaluate",
                        json={"expression": "({pub: window.__publishedText, paste: window.__pasteCount})"},
                    )
                    .raise_for_status()
                    .json()["data"]["result"]
                )
                assert check["pub"] == "Hello DeepSeek 中控!"
                assert check["paste"] == 0
            finally:
                client.post(f"/api/v1/profiles/{pid}/stop")
    finally:
        social_srv.shutdown()


def test_per_window_memory_isolation_and_context_compaction(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        pa = (
            client.post(
                "/api/v1/profiles",
                json={"name": "TikTok 美妆号", "social_platform": "tiktok", "account_username": "@glow_us"},
            )
            .raise_for_status()
            .json()["data"]["id"]
        )
        pb = (
            client.post(
                "/api/v1/profiles",
                json={"name": "X 极客评测号", "social_platform": "x", "account_username": "@dev_bench"},
            )
            .raise_for_status()
            .json()["data"]["id"]
        )

        # Save independent personas & facts on Window A and Window B
        mem_a = (
            client.put(
                f"/api/v1/agent/memories/{pa}",
                json={
                    "persona": "热情活泼的北美 Gen-Z 美妆博主，全英文口语化表达",
                    "key": "禁用词",
                    "value": "严禁出现硬广折扣码",
                },
            )
            .raise_for_status()
            .json()["data"]
        )
        mem_b = (
            client.put(
                f"/api/v1/agent/memories/{pb}",
                json={
                    "persona": "冷静客观的 AI 基础设施工程师，中文硬核技术流",
                    "key": "固定标签",
                    "value": "#DeepSeek #BrowserInfra",
                },
            )
            .raise_for_status()
            .json()["data"]
        )
        assert "美妆博主" in mem_a["persona"]
        assert mem_a["facts"] == [{"key": "禁用词", "value": "严禁出现硬广折扣码"}]
        assert "基础设施工程师" in mem_b["persona"]
        assert mem_b["facts"] == [{"key": "固定标签", "value": "#DeepSeek #BrowserInfra"}]

        all_mems = {m["profile_id"]: m for m in client.get("/api/v1/agent/memories").raise_for_status().json()["data"]}
        assert all_mems[pa]["persona"] != all_mems[pb]["persona"]
        assert all_mems[pa]["facts"] != all_mems[pb]["facts"]

        # Build scoped LLM context with @Pin on Window A and 6 historical snapshot tool outputs
        raw_msgs: list[dict[str, Any]] = [{"role": "user", "content": "巡检页面"}]
        for idx in range(6):
            raw_msgs.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call_{idx}",
                            "type": "function",
                            "function": {"name": "snapshot_page", "arguments": "{}"},
                        }
                    ],
                }
            )
            raw_msgs.append(
                {
                    "role": "tool",
                    "tool_call_id": f"call_{idx}",
                    "content": json.dumps(
                        {
                            "url": f"https://example.com/step-{idx}",
                            "title": f"Step {idx}",
                            "text": "page body text",
                            "elements": [{"selector": f"#btn-{idx}", "text": "Click"}],
                        },
                        ensure_ascii=False,
                    ),
                }
            )

        scoped = side_agent.build_scoped_llm_messages(
            raw_msgs,
            pinned_profile_ids=[pa],
            touched_profile_ids={pb},
        )
        sys_prompt = scoped[0]["content"]
        assert "当前用户在输入框显式绑定（@Pin）的目标窗口" in sys_prompt
        assert "@glow_us" in sys_prompt
        assert "美妆博主" in sys_prompt
        assert "基础设施工程师" in sys_prompt

        tool_msgs = [m for m in scoped if m["role"] == "tool"]
        assert len(tool_msgs) == 6
        # Oldest 2 tool outputs (> 4 tool turns ago) have their `elements` compacted
        older_0 = json.loads(tool_msgs[0]["content"])
        older_1 = json.loads(tool_msgs[1]["content"])
        assert "elements" not in older_0 and "elements_compacted" in older_0
        assert "elements" not in older_1 and "elements_compacted" in older_1
        # Latest 4 tool outputs keep full interactive `elements` intact
        for recent_msg in tool_msgs[2:]:
            parsed = json.loads(recent_msg["content"])
            assert "elements" in parsed and len(parsed["elements"]) == 1

        # A long comparison can need multiple follow-up reads in the same user request.
        late_text = "前" * 3700 + "末尾字段"
        old_batch = {"windows": [{"title": "示例", "text_excerpt": late_text, "elements": [],
                                   "field_matches": [{"label": "末尾字段", "excerpt": "末尾字段 = 12"}]}]}
        raw_msgs[1]["tool_calls"][0]["function"]["name"] = "compare_windows_snapshots"
        raw_msgs[2]["content"] = json.dumps(old_batch, ensure_ascii=False)
        same_turn = side_agent.build_scoped_llm_messages(raw_msgs, pinned_profile_ids=[], touched_profile_ids=set())
        current_page = json.loads(next(m["content"] for m in same_turn if m["role"] == "tool"))["windows"][0]
        assert current_page["text_excerpt"] == late_text and "elements" not in current_page
        raw_msgs.append({"role": "user", "content": "新的请求"})
        later = side_agent.build_scoped_llm_messages(raw_msgs, pinned_profile_ids=[], touched_profile_ids=set())
        historical = json.loads(next(m["content"] for m in later if m["role"] == "tool"))["windows"][0]
        assert len(historical["text_excerpt"]) == 260
        assert historical["field_matches"] == current_page["field_matches"]

        # Clear Window A memory and verify Window B memory remains untouched
        client.delete(f"/api/v1/agent/memories/{pa}").raise_for_status()
        assert client.get(f"/api/v1/agent/memories/{pa}").raise_for_status().json()["data"]["persona"] == ""
        assert "基础设施工程师" in client.get(f"/api/v1/agent/memories/{pb}").raise_for_status().json()["data"]["persona"]


@pytest.mark.skipif(not _native_ready(), reason="Native Moltskin Chromium required")
def test_multi_window_picker_editable_drafts_batch_dispatch_and_threads(data_dir, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    class MultiComposerServer(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            return

        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            html = """<!doctype html>
<html><body style="padding:24px;font-family:sans-serif;background:#f8fafc">
  <h3 id="hdr">Multi-Window Social Studio</h3>
  <textarea id="draft-box" style="width:300px;height:90px;display:block"></textarea>
  <script>
    window.__pasteEvents = 0;
    document.addEventListener('paste', () => { window.__pasteEvents++; }, true);
  </script>
</body></html>"""
            self.wfile.write(html.encode("utf-8"))

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MultiComposerServer)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
            client.put(
                "/api/v1/agent/config",
                json={"api_key": "sk-multi-window-test-9999", "model": "deepseek-chat", "mode": "confirm_account"},
            ).raise_for_status()

            p1 = (
                client.post(
                    "/api/v1/profiles",
                    json={
                        "name": "TikTok 美区种草 #01",
                        "headless": True,
                        "social_platform": "tiktok",
                        "account_username": "@tt_shop_us",
                    },
                )
                .raise_for_status()
                .json()["data"]["id"]
            )
            p2 = (
                client.post(
                    "/api/v1/profiles",
                    json={
                        "name": "X 出海技术号 #02",
                        "headless": True,
                        "social_platform": "x",
                        "account_username": "@x_builder_io",
                    },
                )
                .raise_for_status()
                .json()["data"]["id"]
            )

            seen_picker_selection: list[str] = []
            step_n = {"n": 0}

            def fake_multi_stream(
                messages: list[dict[str, Any]],
                *,
                model: str,
                api_key: str,
                cancel_event: threading.Event,
            ) -> Iterator[dict[str, Any]]:
                step_n["n"] += 1
                n = step_n["n"]
                if n == 1:
                    yield {"type": "text", "delta": "我先记录 1 号窗口人设，并请您勾选要同步发帖的矩阵窗口："}
                    msg = {
                        "role": "assistant",
                        "content": "我先记录 1 号窗口人设，并请您勾选要同步发帖的矩阵窗口：",
                        "tool_calls": [
                            {
                                "id": "call_mem_save",
                                "type": "function",
                                "function": {
                                    "name": "save_window_memory",
                                    "arguments": json.dumps(
                                        {
                                            "profile_id": p1,
                                            "persona": "美区数码好物测评口吻",
                                            "key": "语言",
                                            "value": "English",
                                        },
                                        ensure_ascii=False,
                                    ),
                                },
                            },
                            {
                                "id": "call_pick_accts",
                                "type": "function",
                                "function": {
                                    "name": "ask_account_choice",
                                    "arguments": json.dumps(
                                        {
                                            "question": "检测到 2 个社媒矩阵窗口，请勾选本次要并发拟稿的账号：",
                                            "candidate_profile_ids": [p1, p2],
                                            "allow_multiple": True,
                                        },
                                        ensure_ascii=False,
                                    ),
                                },
                            },
                        ],
                    }
                    yield {"type": "_assistant_done", "message": msg}
                elif n == 2:
                    # Verify ask_account_choice returned both user-checked profile IDs
                    last_tool = [m for m in messages if m.get("role") == "tool"][-1]
                    picked = json.loads(last_tool["content"]).get("selected_profile_ids") or []
                    seen_picker_selection.extend(picked)
                    yield {"type": "text", "delta": "已按各自窗口记忆生成差异化草稿，您可在线微调后点击确认并发执行："}
                    msg = {
                        "role": "assistant",
                        "content": "已按各自窗口记忆生成差异化草稿，您可在线微调后点击确认并发执行：",
                        "tool_calls": [
                            {
                                "id": "call_batch_1",
                                "type": "function",
                                "function": {
                                    "name": "batch_dispatch_windows",
                                    "arguments": json.dumps(
                                        {
                                            "tasks": [
                                                {
                                                    "profile_id": p1,
                                                    "url": f"http://127.0.0.1:{port}/tt",
                                                    "selector": "#draft-box",
                                                    "text": "Original TikTok Draft",
                                                },
                                                {
                                                    "profile_id": p2,
                                                    "url": f"http://127.0.0.1:{port}/x",
                                                    "selector": "#draft-box",
                                                    "text": "Original X Builder Thread",
                                                },
                                            ]
                                        },
                                        ensure_ascii=False,
                                    ),
                                },
                            }
                        ],
                    }
                    yield {"type": "_assistant_done", "message": msg}
                else:
                    yield {"type": "text", "delta": "✓ 两个窗口已完成差异化草稿并发输入，请查看上方同屏画面！"}
                    yield {
                        "type": "_assistant_done",
                        "message": {"role": "assistant", "content": "✓ 两个窗口已完成差异化草稿并发输入，请查看上方同屏画面！"},
                    }

            monkeypatch.setattr(side_agent, "stream_deepseek_completion", fake_multi_stream)
            orig_turn = side_agent.orchestrator.stream_user_turn
            orig_cfm = side_agent.orchestrator.stream_confirmation
            monkeypatch.setattr(
                side_agent.orchestrator,
                "stream_user_turn",
                lambda **kw: orig_turn(**{**kw, "completion_fn": fake_multi_stream}),
            )
            monkeypatch.setattr(
                side_agent.orchestrator,
                "stream_confirmation",
                lambda **kw: orig_cfm(**{**kw, "completion_fn": fake_multi_stream}),
            )

            binary, _, _ = probe_capabilities(default_binary())
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=str(binary), headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 860})

                    def serve(route):
                        req = route.request
                        u = urlsplit(req.url)
                        target = u.path + ("?" + u.query if u.query else "")
                        fwd_headers = {k: v for k, v in req.headers.items() if k.lower() not in ("host", "origin", "referer")}
                        resp = client.request(req.method, target, headers=fwd_headers, content=req.post_data_buffer)
                        route.fulfill(status=resp.status_code, headers=dict(resp.headers), body=resp.content)

                    page.route("http://panel.test/**", serve)
                    page.goto("http://panel.test/#/windows", wait_until="networkidle")

                    # Open Side Agent (defaults to wide multi-window studio workspace on >= 1220px)
                    page.locator("#openSideAgentBtn").click()
                    expect(page.locator("#agentDock")).to_have_class(re.compile(r"\bopen\b"))

                    # Send prompt -> triggers Memory Saved Card + Interactive Multi-Account Picker Card
                    page.locator("#agentInput").fill("记住 1 号是美区测评号，然后帮我给矩阵账号并发写两篇不同风格的草稿")
                    page.locator("#agentSendBtn").click()

                    expect(page.locator(".agent-memory-card")).to_be_visible(timeout=15000)
                    picker_card = page.locator(".agent-confirm-card.picker")
                    expect(picker_card).to_be_visible(timeout=15000)

                    # Check both candidate checkboxes in the picker card and confirm
                    checkboxes = picker_card.locator("input[type='checkbox']")
                    expect(checkboxes).to_have_count(2)
                    checkboxes.nth(0).check()
                    checkboxes.nth(1).check()
                    picker_card.locator('[data-cfm="yes"]').click()

                    # Wait for Multi-Window Confirmation Card with 2 inline editable draft textareas
                    batch_cfm_card = page.locator(".agent-confirm-card:not(.picker)").first
                    expect(batch_cfm_card).to_be_visible(timeout=15000)
                    draft_boxes = batch_cfm_card.locator("textarea[data-draft-key]")
                    expect(draft_boxes).to_have_count(2)

                    # Inline-edit Window 1's draft directly inside the card before approving!
                    draft_boxes.nth(0).fill("Edited Inline TikTok Draft #01!")
                    batch_cfm_card.locator('[data-cfm="yes"]').click()

                    # Verify Batch Execution Report Card + 2-Window Live Monitor Grid + real live screenshots!
                    expect(page.locator(".agent-batch-card")).to_be_visible(timeout=30000)
                    expect(page.locator("#agentMonitorGrid")).to_be_visible()
                    expect(page.locator("#agentMonitorGrid .agent-monitor-cell")).to_have_count(2)
                    expect(page.locator("#agentMonitorGrid .agent-monitor-cell img.mon-live-img").nth(0)).to_be_visible()
                    expect(page.locator("#agentMonitorGrid .agent-monitor-cell img.mon-live-img").nth(1)).to_be_visible()
                    expect(page.locator("#agentTimeline")).to_contain_text("两个窗口已完成差异化草稿并发输入", timeout=20000)

                    browser.close()

                assert set(seen_picker_selection) == {p1, p2}

                # Verify each real Chromium window received its own distinct draft (including inline user edit) with 0 paste events
                val1 = (
                    client.post(
                        f"/api/v1/profiles/{p1}/pages/evaluate",
                        json={"expression": "({val: document.getElementById('draft-box').value, paste: window.__pasteEvents})"},
                    )
                    .raise_for_status()
                    .json()["data"]["result"]
                )
                val2 = (
                    client.post(
                        f"/api/v1/profiles/{p2}/pages/evaluate",
                        json={"expression": "({val: document.getElementById('draft-box').value, paste: window.__pasteEvents})"},
                    )
                    .raise_for_status()
                    .json()["data"]["result"]
                )
                assert val1 == {"val": "Edited Inline TikTok Draft #01!", "paste": 0}
                assert val2 == {"val": "Original X Builder Thread", "paste": 0}

                # Verify independent window recent trails & persistent thread storage in SQLite
                m1 = client.get(f"/api/v1/agent/memories/{p1}").raise_for_status().json()["data"]
                m2 = client.get(f"/api/v1/agent/memories/{p2}").raise_for_status().json()["data"]
                assert any("Edited Inline TikTok Draft" in r for r in m1["recent"])
                assert any("Original X Builder Thread" in r for r in m2["recent"])

                threads = client.get("/api/v1/agent/threads").raise_for_status().json()["data"]
                assert len(threads) >= 1
                loaded_thread = client.get(f"/api/v1/agent/threads/{threads[0]['id']}").raise_for_status().json()["data"]
                assert any(ev.get("type") == "step" and ev.get("tool") == "batch_dispatch_windows" for ev in loaded_thread["ui_events"])
            finally:
                client.post(f"/api/v1/profiles/{p1}/stop")
                client.post(f"/api/v1/profiles/{p2}/stop")
    finally:
        srv.shutdown()


def test_sanitize_interleaved_and_unanswered_tool_calls():
    corrupted = [
        {"role": "user", "content": "打开 1 号窗口"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call_A", "type": "function", "function": {"name": "navigate_page", "arguments": "{}"}}],
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_B", "type": "function", "function": {"name": "navigate_page", "arguments": "{}"}},
                {"id": "call_MISSING", "type": "function", "function": {"name": "snapshot_page", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_A", "content": '{"url":"https://example.com"}'},
        {"role": "tool", "tool_call_id": "call_B", "content": '{"url":"https://example.org"}'},
        {"role": "tool", "tool_call_id": "call_ORPHAN", "content": '{"stale":true}'},
        {"role": "user", "content": "打不开吗？"},
    ]
    healed = side_agent._sanitize_tool_call_history(corrupted)
    roles_and_ids = [
        (m["role"], m.get("tool_call_id") or [tc["id"] for tc in (m.get("tool_calls") or [])])
        for m in healed
    ]
    assert roles_and_ids == [
        ("user", []),
        ("assistant", ["call_A"]),
        ("tool", "call_A"),
        ("assistant", ["call_B", "call_MISSING"]),
        ("tool", "call_B"),
        ("tool", "call_MISSING"),
        ("user", []),
    ]


def test_concurrent_dual_window_execution_and_batch_publish_gate(data_dir, monkeypatch):
    """Verify two distinct profile tool calls execute truly in parallel AND dual publish gate approves both at once."""
    import threading

    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        p1 = client.post(
            "/api/v1/profiles",
            json={"name": "TikTok 主号", "social_platform": "tiktok", "account_username": "@glow_us"},
        ).raise_for_status().json()["data"]["id"]
        p2 = client.post(
            "/api/v1/profiles",
            json={"name": "YouTube 频道", "social_platform": "youtube", "account_username": "@pixelforge"},
        ).raise_for_status().json()["data"]["id"]

    concurrency_barrier = threading.Barrier(2, timeout=3.0)

    def fake_exec(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        # Deterministically proves both per-window workers are in-flight simultaneously without wall-clock flakiness
        concurrency_barrier.wait()
        pid = args.get("profile_id", "")
        return {
            "result": {"ok": True, "profile_id": pid, "tool": tool_name},
            "summary": f"done {pid}",
            "preview_image": None,
            "window_frames": [],
            "cursors": {pid: {"type": "cursor", "x": 310, "y": 210, "vw": 960, "vh": 552, "pressed": False}},
            "card": None,
        }

    monkeypatch.setattr(side_agent, "execute_agent_tool", fake_exec)

    # Part A: Auto mode — 2 per-window calls must start upfront & overlap in parallel via Barrier(2)
    turn_idx = {"n": 0}

    def fake_llm_auto(messages, *, model, api_key, cancel_event):
        turn_idx["n"] += 1
        if turn_idx["n"] == 1:
            yield {
                "type": "_assistant_done",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c_nav_1",
                            "type": "function",
                            "function": {"name": "navigate_page", "arguments": json.dumps({"profile_id": p1, "url": "https://a.test"})},
                        },
                        {
                            "id": "c_nav_2",
                            "type": "function",
                            "function": {"name": "navigate_page", "arguments": json.dumps({"profile_id": p2, "url": "https://b.test"})},
                        },
                    ],
                },
            }
        else:
            yield {"type": "text", "delta": "双窗并发跳转已完成。"}
            yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "双窗并发跳转已完成。"}}

    raw_chunks = list(
        side_agent.orchestrator.stream_user_turn(
            user_message="同时在 1 号和 2 号窗口打开测试页",
            mode="auto",
            completion_fn=fake_llm_auto,
        )
    )
    evs = [json.loads(c[5:].strip()) for c in raw_chunks if c.startswith("data:")]
    types = [e["type"] for e in evs]
    first_done_pos = types.index("step_done")
    starts_before_first_done = [e["call_id"] for e in evs[:first_done_pos] if e["type"] == "step_start"]
    assert starts_before_first_done == ["c_nav_1", "c_nav_2"], f"Expected both step_starts before any step_done: {evs}"
    assert [e["ok"] for e in evs if e["type"] == "step_done"] == [True, True]

    # Part B: Approval mode — 2 publish clicks must pause ONCE and execute BOTH concurrently upon single approval
    pub_turn = {"n": 0}

    def fake_llm_pub(messages, *, model, api_key, cancel_event):
        pub_turn["n"] += 1
        if pub_turn["n"] == 1:
            yield {
                "type": "_assistant_done",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c_pub_1",
                            "type": "function",
                            "function": {
                                "name": "click_element",
                                "arguments": json.dumps({"profile_id": p1, "selector": "#post", "purpose": "publish_or_submit"}),
                            },
                        },
                        {
                            "id": "c_pub_2",
                            "type": "function",
                            "function": {
                                "name": "click_element",
                                "arguments": json.dumps({"profile_id": p2, "selector": "#publish", "purpose": "publish_or_submit"}),
                            },
                        },
                    ],
                },
            }
        else:
            yield {"type": "text", "delta": "双窗已同步批准并完成发布。"}
            yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "双窗已同步批准并完成发布。"}}

    gate_chunks = list(
        side_agent.orchestrator.stream_user_turn(
            user_message="同时点击两个窗口的发布按钮",
            mode="confirm_account",
            completion_fn=fake_llm_pub,
        )
    )
    gate_evs = [json.loads(c[5:].strip()) for c in gate_chunks if c.startswith("data:")]
    sess_id = next(e["session_id"] for e in gate_evs if e["type"] == "session")
    cfm_ev = next(e for e in gate_evs if e["type"] == "confirm_required")
    assert cfm_ev["confirm_kind"] == "publish"
    assert [p["id"] for p in cfm_ev["profiles"]] == [p1, p2]
    assert all(a.get("chip") for a in cfm_ev["actions"])

    resume_chunks = list(
        side_agent.orchestrator.stream_confirmation(
            session_id=sess_id,
            confirm_id=cfm_ev["confirm_id"],
            approved=True,
            completion_fn=fake_llm_pub,
        )
    )
    resume_evs = [json.loads(c[5:].strip()) for c in resume_chunks if c.startswith("data:")]
    assert not any(e["type"] == "confirm_required" for e in resume_evs), "Should NOT prompt a second confirm card!"
    done_cids = {e["call_id"] for e in resume_evs if e["type"] == "step_done" and e["ok"]}
    assert done_cids == {"c_pub_1", "c_pub_2"}


def test_window_sop_playbook_distillation_and_cooldown(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        pid = (
            client.post(
                "/api/v1/profiles",
                json={"name": "Amazon 北美主店", "social_platform": "amazon", "account_username": "prime_us"},
            )
            .raise_for_status()
            .json()["data"]["id"]
        )

        distill_calls: list[dict[str, Any]] = []

        def fake_distill(*, profile, user_goal, step_lines, existing_sop, api_key):
            distill_calls.append(
                {
                    "pid": profile["id"],
                    "goal": user_goal,
                    "steps": step_lines,
                    "existing": existing_sop,
                }
            )
            ver = len(distill_calls)
            return (
                f"常用入口：https://sellercentral.amazon.com/orders-v3\n"
                f"标准步骤：1. 打开订单后台 -> 2. 点击筛选未发货 -> 3. 输入备注（v{ver}）\n"
                f"元素与注意：需先点击 `#order-note` 激活输入框"
            )

        # 1) Trivial turn (< 3 RPA actions) must NOT trigger SOP distillation
        short_msgs = [
            {"role": "user", "content": "打开后台看看"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "t1",
                        "type": "function",
                        "function": {
                            "name": "navigate_page",
                            "arguments": json.dumps({"profile_id": pid, "url": "https://sellercentral.amazon.com"}),
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "t1", "content": json.dumps({"url": "https://sellercentral.amazon.com"})},
        ]
        assert side_agent.maybe_schedule_post_turn_sop_distill(short_msgs, distill_fn=fake_distill, run_async=False) == []
        assert len(distill_calls) == 0

        # 2) Multi-step successful RPA turn (>= 3 steps, >= 2 kinds) distills immediately on 1st run
        secret_body = "SENSITIVE_ONE_TIME_COUPON_9988"
        rpa_msgs = [
            {"role": "user", "content": "去亚马逊后台巡检未发货订单并登记备注"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "s1",
                        "type": "function",
                        "function": {
                            "name": "navigate_page",
                            "arguments": json.dumps({"profile_id": pid, "url": "https://sellercentral.amazon.com/orders-v3"}),
                        },
                    },
                    {
                        "id": "s2",
                        "type": "function",
                        "function": {
                            "name": "click_element",
                            "arguments": json.dumps({"profile_id": pid, "selector": "#unshipped-tab", "purpose": "navigate"}),
                        },
                    },
                    {
                        "id": "s3",
                        "type": "function",
                        "function": {
                            "name": "type_text_human",
                            "arguments": json.dumps({"profile_id": pid, "selector": "#order-note", "text": secret_body}),
                        },
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "s1", "content": json.dumps({"url": "https://sellercentral.amazon.com/orders-v3"})},
            {"role": "tool", "tool_call_id": "s2", "content": json.dumps({"clicked": True})},
            {"role": "tool", "tool_call_id": "s3", "content": json.dumps({"typed": True})},
        ]
        scheduled = side_agent.maybe_schedule_post_turn_sop_distill(rpa_msgs, distill_fn=fake_distill, run_async=False)
        assert scheduled == [pid]
        assert len(distill_calls) == 1
        # Raw one-time text must never be leaked into SOP step trace
        assert all(secret_body not in line for line in distill_calls[0]["steps"])

        mem1 = client.get(f"/api/v1/agent/memories/{pid}").raise_for_status().json()["data"]
        assert "（v1）" in mem1["sop_playbook"]
        assert mem1["sop_runs_since"] == 0

        # Verify scoped system prompt injects the SOP playbook cleanly
        scoped = side_agent.build_scoped_llm_messages(
            [{"role": "user", "content": "继续巡检"}],
            pinned_profile_ids=[pid],
            touched_profile_ids=set(),
        )
        assert "标准操作流程 (SOP)" in scoped[0]["content"]
        assert "sellercentral.amazon.com/orders-v3" in scoped[0]["content"]

        # 3) Runs 1..4 after distillation are throttled (no LLM call, only counter bump)
        for expected_runs in range(1, side_agent.SOP_COOLDOWN_RUNS):
            res = side_agent.maybe_schedule_post_turn_sop_distill(rpa_msgs, distill_fn=fake_distill, run_async=False)
            assert res == []
            assert len(distill_calls) == 1
            cur = side_agent.get_window_memory(pid)
            assert cur["sop_runs_since"] == expected_runs

        # 4) 5th run hits SOP_COOLDOWN_RUNS -> triggers incremental SOP refresh & resets counter to 0
        res5 = side_agent.maybe_schedule_post_turn_sop_distill(rpa_msgs, distill_fn=fake_distill, run_async=False)
        assert res5 == [pid]
        assert len(distill_calls) == 2
        assert "（v1）" in distill_calls[1]["existing"]
        mem2 = side_agent.get_window_memory(pid)
        assert "（v2）" in mem2["sop_playbook"]
        assert mem2["sop_runs_since"] == 0

        # 5) Manual PUT edit & distiller exception resilience
        updated = (
            client.put(
                f"/api/v1/agent/memories/{pid}",
                json={"persona": "北美主力店铺", "sop_playbook": "常用入口：https://sellercentral.amazon.com\n标准步骤：手动校准版"},
            )
            .raise_for_status()
            .json()["data"]
        )
        assert "手动校准版" in updated["sop_playbook"]

        def broken_distill(**_kwargs):
            raise RuntimeError("network timeout")

        # Force cooldown elapsed and confirm exceptions are swallowed silently
        side_agent.upsert_window_memory(pid, sop_runs_since=side_agent.SOP_COOLDOWN_RUNS)
        assert side_agent.maybe_schedule_post_turn_sop_distill(rpa_msgs, distill_fn=broken_distill, run_async=False) == [pid]
        assert "手动校准版" in side_agent.get_window_memory(pid)["sop_playbook"]


def test_multi_provider_vault_isolation_openai_and_anthropic_streaming(data_dir):
    captured_reqs: list[dict[str, Any]] = []

    class MockMultiLLMServer(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
            return

        def do_POST(self) -> None:  # noqa: N802
            raw_len = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            captured_reqs.append(
                {
                    "path": self.path,
                    "auth": self.headers.get("Authorization", ""),
                    "x_api_key": self.headers.get("x-api-key", ""),
                    "anthropic_version": self.headers.get("anthropic-version", ""),
                    "body": body,
                }
            )
            if self.path == "/v1/chat/completions":
                if not body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps({"model": body["model"], "choices": [{"message": {"content": "pong"}}]}).encode("utf-8")
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                frames = [
                    {"choices": [{"delta": {"content": "正在通过兼容接口查询…"}}]},
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_oai_1",
                                            "function": {"name": "list_profiles", "arguments": '{"plat'},
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "function": {"arguments": 'form":"x"}'},
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                ]
                for fr in frames:
                    self.wfile.write(f"data: {json.dumps(fr, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                return

            if self.path == "/v1/messages":
                if not body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps({"model": body["model"], "content": [{"type": "text", "text": "pong"}]}).encode("utf-8")
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                anth_events = [
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "thinking_delta", "thinking": "Claude 正在分析矩阵窗口状态…"},
                    },
                    {
                        "type": "content_block_delta",
                        "index": 1,
                        "delta": {"type": "text_delta", "text": "准备调用窗口查询工具。"},
                    },
                    {
                        "type": "content_block_start",
                        "index": 2,
                        "content_block": {"type": "tool_use", "id": "toolu_anth_1", "name": "list_profiles"},
                    },
                    {
                        "type": "content_block_delta",
                        "index": 2,
                        "delta": {"type": "input_json_delta", "partial_json": '{"platform":'},
                    },
                    {
                        "type": "content_block_delta",
                        "index": 2,
                        "delta": {"type": "input_json_delta", "partial_json": '"tiktok"}'},
                    },
                    {"type": "message_stop"},
                ]
                for ev in anth_events:
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8"))
                return

            self.send_response(404)
            self.end_headers()

    llm_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockMultiLLMServer)
    port = llm_srv.server_address[1]
    threading.Thread(target=llm_srv.serve_forever, daemon=True).start()
    base_v1 = f"http://127.0.0.1:{port}/v1"

    try:
        with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
            # 1) Save independent keys & models across 3 providers (DeepSeek, OpenAI custom relay, Anthropic Claude)
            client.put(
                "/api/v1/agent/config",
                json={"provider": "deepseek", "api_key": "sk-deepseek-vault-1111", "model": "deepseek-chat"},
            ).raise_for_status()
            client.put(
                "/api/v1/agent/config",
                json={
                    "provider": "openai",
                    "base_url": base_v1,
                    "api_key": "sk-openai-vault-2222",
                    "model": "gpt-4.1-enterprise-custom",
                },
            ).raise_for_status()
            cfg_anth = (
                client.put(
                    "/api/v1/agent/config",
                    json={
                        "provider": "anthropic",
                        "base_url": base_v1,
                        "api_key": "sk-ant-vault-3333",
                        "model": "claude-sonnet-4-20250514",
                    },
                )
                .raise_for_status()
                .json()["data"]
            )

            assert cfg_anth["provider"] == "anthropic"
            assert cfg_anth["masked_key"] == "sk-a••••3333"
            by_id = {p["id"]: p for p in cfg_anth["providers"]}
            assert len(by_id) >= 9
            assert by_id["deepseek"]["has_api_key"] and by_id["deepseek"]["masked_key"] == "sk-d••••1111"
            assert by_id["openai"]["has_api_key"] and by_id["openai"]["masked_key"] == "sk-o••••2222"
            assert by_id["openai"]["selected_model"] == "gpt-4.1-enterprise-custom"
            assert by_id["anthropic"]["has_api_key"] and by_id["anthropic"]["masked_key"] == "sk-a••••3333"

            # Verify Fernet ciphertext in vault & zero `agent_*` leakage in GET /api/v1/settings
            raw_vault = db.get_setting(side_agent.SETTING_PROVIDER_VAULT)
            for pid in ("deepseek", "openai", "anthropic"):
                assert str(raw_vault[pid]["api_key"]).startswith("enc:v1:")
            pub_settings = client.get("/api/v1/settings").raise_for_status().json()["data"]
            assert not any(k.startswith("agent_") for k in pub_settings)

            # Switch back to OpenAI via composer `provider::model` syntax without re-entering API key
            switched = (
                client.put("/api/v1/agent/config", json={"model": "openai::gpt-4.1-enterprise-custom"})
                .raise_for_status()
                .json()["data"]
            )
            assert switched["provider"] == "openai"
            assert switched["has_api_key"] is True
            assert switched["masked_key"] == "sk-o••••2222"
            assert switched["model"] == "gpt-4.1-enterprise-custom"

            # 2) Connectivity test endpoint works for both OpenAI-compatible and Anthropic protocols
            t_oai = (
                client.post("/api/v1/agent/test", json={"provider": "openai", "model": "gpt-4.1-enterprise-custom"})
                .raise_for_status()
                .json()["data"]
            )
            assert t_oai["ok"] is True and t_oai["provider"] == "openai"
            t_anth = (
                client.post("/api/v1/agent/test", json={"provider": "anthropic", "model": "claude-sonnet-4-20250514"})
                .raise_for_status()
                .json()["data"]
            )
            assert t_anth["ok"] is True and t_anth["provider"] == "anthropic"

            # 3) Stream OpenAI-compatible completion (plus verify reasoning-only o4-mini omits `temperature`)
            oai_events = list(
                side_agent.stream_deepseek_completion(
                    [{"role": "system", "content": "sys"}, {"role": "user", "content": "check x"}],
                    model="openai::o4-mini",
                    api_key="",
                    cancel_event=threading.Event(),
                )
            )
            assert any(e["type"] == "text" and "兼容接口" in e["delta"] for e in oai_events)
            oai_done = next(e["message"] for e in oai_events if e["type"] == "_assistant_done")
            assert oai_done["tool_calls"][0]["function"] == {"name": "list_profiles", "arguments": '{"platform":"x"}'}
            last_oai_req = [r for r in captured_reqs if r["path"] == "/v1/chat/completions" and r["body"].get("stream")][-1]
            assert last_oai_req["auth"] == "Bearer sk-openai-vault-2222"
            assert "temperature" not in last_oai_req["body"]

            # 4) Stream Anthropic native `/v1/messages` completion with prior tool_use + tool_result history
            anth_history = [
                {"role": "system", "content": "你是多窗口中控"},
                {"role": "user", "content": "先看 X 窗口"},
                {
                    "role": "assistant",
                    "content": "好的",
                    "tool_calls": [
                        {"id": "call_prev", "type": "function", "function": {"name": "list_profiles", "arguments": "{}"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "call_prev", "content": '{"count":1}'},
                {"role": "user", "content": "再看 TikTok 窗口"},
            ]
            anth_events = list(
                side_agent.stream_deepseek_completion(
                    anth_history,
                    model="anthropic::claude-sonnet-4-20250514",
                    api_key="",
                    cancel_event=threading.Event(),
                )
            )
            assert any(e["type"] == "reasoning" and "Claude" in e["delta"] for e in anth_events)
            assert any(e["type"] == "text" and "窗口查询工具" in e["delta"] for e in anth_events)
            anth_done = next(e["message"] for e in anth_events if e["type"] == "_assistant_done")
            assert anth_done["tool_calls"] == [
                {
                    "id": "toolu_anth_1",
                    "type": "function",
                    "function": {"name": "list_profiles", "arguments": '{"platform":"tiktok"}'},
                }
            ]
            last_anth_req = [r for r in captured_reqs if r["path"] == "/v1/messages" and r["body"].get("stream")][-1]
            assert last_anth_req["x_api_key"] == "sk-ant-vault-3333"
            assert last_anth_req["anthropic_version"] == "2023-06-01"
            assert last_anth_req["body"]["system"] == "你是多窗口中控"
    finally:
        llm_srv.shutdown()


def test_confirm_gate_session_trust_autofill_override_selective_and_reject_note(data_dir, monkeypatch):
    from moltskin.services.core import db, social_accounts
    from moltskin.services.core.secret_store import decrypt

    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        p1 = (
            client.post(
                "/api/v1/profiles",
                json={
                    "name": "DeepSeek · 对话稳定窗",
                    "social_platform": "deepseek",
                },
            )
            .raise_for_status()
            .json()["data"]["id"]
        )
        p2 = (
            client.post(
                "/api/v1/profiles",
                json={"name": "Grok · 洞察窗", "startup_urls": ["https://grok.com/"]},
            )
            .raise_for_status()
            .json()["data"]["id"]
        )

        autofill_calls: list[dict[str, Any]] = []
        monkeypatch.setattr(side_agent, "_running_profile_dir", lambda pid: data_dir / "profiles" / pid)
        monkeypatch.setattr(side_agent.live_view.live_manager, "ensure_passive_ready", lambda *a, **kw: None)
        monkeypatch.setattr(side_agent, "_capture_preview_jpeg", lambda pid: None)

        def fake_autofill(pdir, *, username, password, totp_secret, submit, **kw):
            autofill_calls.append(
                {"username": username, "password": password, "submit": submit}
            )
            return {"filled_fields": ["username", "password"], "submitted": submit}

        monkeypatch.setattr(social_accounts, "autofill_credentials", fake_autofill)

        # 1) Turn 1: autofill_login pauses for approval; user supplies local credentials + submit=True + trust_session=True
        turn1_step = {"n": 0}

        def fake_llm_turn1(messages, *, model, api_key, cancel_event):
            turn1_step["n"] += 1
            if turn1_step["n"] == 1:
                yield {
                    "type": "_assistant_done",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_af_1",
                                "type": "function",
                                "function": {
                                    "name": "autofill_login",
                                    "arguments": json.dumps({"profile_id": p1, "submit": False}),
                                },
                            }
                        ],
                    },
                }
            else:
                yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "已填入并提交登录"}}

        evs1 = [
            json.loads(c[5:].strip())
            for c in side_agent.orchestrator.stream_user_turn(
                user_message="打开第一个窗口填账密", mode="confirm_account", completion_fn=fake_llm_turn1
            )
            if c.startswith("data:")
        ]
        sess_id = next(e["session_id"] for e in evs1 if e["type"] == "session")
        cfm1 = next(e for e in evs1 if e["type"] == "confirm_required")
        assert cfm1["actions"][0]["tool"] == "autofill_login"
        assert cfm1["actions"][0]["submit"] is False

        secret_pw = "UltraSecret#LocalOnly99"
        res_evs1 = [
            json.loads(c[5:].strip())
            for c in side_agent.orchestrator.stream_confirmation(
                session_id=sess_id,
                confirm_id=cfm1["confirm_id"],
                approved=True,
                trust_session=True,
                autofill_overrides={
                    p1: {"username": "15069646518", "password": secret_pw, "save": True, "submit": True}
                },
                completion_fn=fake_llm_turn1,
            )
            if c.startswith("data:")
        ]
        assert any(e["type"] == "step_done" and e["ok"] for e in res_evs1), res_evs1
        assert autofill_calls == [{"username": "15069646518", "password": secret_pw, "submit": True}]

        # Verify encrypted persistence in SQLite and zero leak into LLM conversation messages
        with db.session() as conn:
            row = conn.execute("SELECT account_username, account_password FROM profiles WHERE id=?", (p1,)).fetchone()
        assert row["account_username"] == "15069646518"
        assert decrypt(row["account_password"]) == secret_pw
        sess_obj = side_agent.orchestrator.get_or_create_session(sess_id)
        assert secret_pw not in json.dumps(sess_obj.messages, ensure_ascii=False)

        # 2) Turn 2 in same session: p1 is session-trusted so account action runs WITHOUT confirm_required!
        turn2_step = {"n": 0}
        monkeypatch.setattr(side_agent.cdp, "navigate", lambda pdir, url, **kw: {"url": url, "title": "DeepSeek"})

        def fake_llm_turn2(messages, *, model, api_key, cancel_event):
            turn2_step["n"] += 1
            if turn2_step["n"] == 1:
                yield {
                    "type": "_assistant_done",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_nav_trusted",
                                "type": "function",
                                "function": {
                                    "name": "navigate_page",
                                    "arguments": json.dumps({"profile_id": p1, "url": "https://chat.deepseek.com/"}),
                                },
                            }
                        ],
                    },
                }
            else:
                yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "已跳转"}}

        evs2 = [
            json.loads(c[5:].strip())
            for c in side_agent.orchestrator.stream_user_turn(
                user_message="刷新首页", session_id=sess_id, mode="confirm_account", completion_fn=fake_llm_turn2
            )
            if c.startswith("data:")
        ]
        assert not any(e["type"] == "confirm_required" for e in evs2), "Session-trusted window must not re-prompt!"
        assert any(e["type"] == "step_done" and e["call_id"] == "call_nav_trusted" and e["ok"] for e in evs2)

        # 3) Turn 3: Reject with custom reject_note passes user_feedback directly to LLM
        turn3_step = {"n": 0}
        seen_feedback: list[str] = []

        def fake_llm_turn3(messages, *, model, api_key, cancel_event):
            turn3_step["n"] += 1
            if turn3_step["n"] == 1:
                yield {
                    "type": "_assistant_done",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_p2_nav",
                                "type": "function",
                                "function": {
                                    "name": "navigate_page",
                                    "arguments": json.dumps({"profile_id": p2, "url": "https://grok.com/"}),
                                },
                            }
                        ],
                    },
                }
            else:
                seen_feedback.append(json.dumps(messages[-1], ensure_ascii=False))
                yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "好的，改用扫码"}}

        evs3 = [
            json.loads(c[5:].strip())
            for c in side_agent.orchestrator.stream_user_turn(
                user_message="打开第二个窗口", session_id=sess_id, mode="confirm_account", completion_fn=fake_llm_turn3
            )
            if c.startswith("data:")
        ]
        cfm3 = next(e for e in evs3 if e["type"] == "confirm_required")
        list(
            side_agent.orchestrator.stream_confirmation(
                session_id=sess_id,
                confirm_id=cfm3["confirm_id"],
                approved=False,
                reject_note="改用微信扫码登录",
                completion_fn=fake_llm_turn3,
            )
        )
        assert seen_feedback and "改用微信扫码登录" in seen_feedback[0]


def test_agent_input_mode_config_and_forced_tool_override(data_dir, monkeypatch):
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        p1 = (
            client.post("/api/v1/profiles", json={"name": "Control Mode Win", "modules": ["sales"]})
            .raise_for_status()
            .json()["data"]["id"]
        )
        cfg0 = client.get("/api/v1/agent/config").raise_for_status().json()["data"]
        assert cfg0["input_mode"] == "auto"

        cfg_fast = client.put("/api/v1/agent/config", json={"input_mode": "fast"}).raise_for_status().json()["data"]
        assert cfg_fast["input_mode"] == "fast"
        cfg_human = client.put("/api/v1/agent/config", json={"input_mode": "human"}).raise_for_status().json()["data"]
        assert cfg_human["input_mode"] == "human"
        assert client.put("/api/v1/agent/config", json={"input_mode": "turbo_bad"}).status_code == 422

    captured: list[tuple[str, dict[str, Any]]] = []

    def fake_exec(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        captured.append((tool_name, dict(args)))
        return {"result": {"ok": True}, "summary": "ok", "preview_image": None, "window_frames": [], "card": None}

    monkeypatch.setattr(side_agent, "execute_agent_tool", fake_exec)

    for chosen in ("fast", "human"):
        turn = {"n": 0}

        def fake_llm(messages, *, model, api_key, cancel_event):
            turn["n"] += 1
            if turn["n"] == 1:
                yield {
                    "type": "_assistant_done",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": f"c_click_{chosen}",
                                "type": "function",
                                "function": {
                                    "name": "click_element",
                                    "arguments": json.dumps({
                                        "profile_id": p1, "selector": "#go", "input_mode": "auto",
                                    }),
                                },
                            },
                            {
                                "id": f"c_steps_{chosen}",
                                "type": "function",
                                "function": {
                                    "name": "run_browser_steps",
                                    "arguments": json.dumps({
                                        "profile_id": p1,
                                        "steps": [{"action": "click", "selector": "#ok", "humanize": True}],
                                    }),
                                },
                            },
                        ],
                    },
                }
            else:
                yield {"type": "_assistant_done", "message": {"role": "assistant", "content": "done"}}

        evs = [
            json.loads(c[5:].strip())
            for c in side_agent.orchestrator.stream_user_turn(
                user_message="点击按钮", mode="auto", input_mode=chosen, completion_fn=fake_llm
            )
            if c.startswith("data:")
        ]
        sess_ev = next(e for e in evs if e["type"] == "session")
        assert sess_ev["input_mode"] == chosen

    assert captured[0] == ("click_element", {"profile_id": p1, "selector": "#go", "input_mode": "fast"})
    assert captured[1][1]["input_mode"] == "fast"
    assert captured[1][1]["steps"][0] == {"action": "click", "selector": "#ok", "input_mode": "fast"}
    assert captured[2] == ("click_element", {"profile_id": p1, "selector": "#go", "input_mode": "human"})
    assert captured[3][1]["input_mode"] == "human"
    assert captured[3][1]["steps"][0] == {"action": "click", "selector": "#ok", "input_mode": "human"}


def test_cdp_attach_page_emulates_focus_without_os_activate_target():
    """attach_page(activate=True) must use Emulation.setFocusEmulationEnabled without Target.activateTarget."""
    import asyncio
    from moltskin.services.core import cdp, cdp_async

    sync_calls: list[tuple[str, dict[str, Any] | None, str | None]] = []

    class _FakeSyncSession(cdp.CDPBrowserSession):
        def __init__(self):
            pass

        def resolve_page_target(self, target_id: str = "", *, create_if_empty: bool = True):
            return {"target_id": target_id or "t1", "title": "Douyin", "url": "https://www.douyin.com/", "attached": False}

        def call(self, method: str, params=None, *, session_id=None, timeout=None):
            sync_calls.append((method, params, session_id))
            if method == "Target.attachToTarget":
                return {"sessionId": "sid_sync_1"}
            return {}

    sid, tgt = _FakeSyncSession().attach_page("t1", activate=True)
    assert sid == "sid_sync_1" and tgt["target_id"] == "t1"
    assert [m for m, _, _ in sync_calls] == ["Target.attachToTarget", "Emulation.setFocusEmulationEnabled"]
    assert sync_calls[1] == ("Emulation.setFocusEmulationEnabled", {"enabled": True}, "sid_sync_1")
    assert all(m != "Target.activateTarget" for m, _, _ in sync_calls)

    async_calls: list[tuple[str, dict[str, Any] | None, str | None]] = []

    class _FakeAsyncSession(cdp_async.AsyncCDPBrowserSession):
        def __init__(self):
            pass

        async def resolve_page_target(self, target_id: str = "", *, create_if_empty: bool = True):
            return {"target_id": target_id or "t2", "title": "Douyin", "url": "https://www.douyin.com/", "attached": False}

        async def call(self, method: str, params=None, *, session_id=None, timeout=None):
            async_calls.append((method, params, session_id))
            if method == "Target.attachToTarget":
                return {"sessionId": "sid_async_2"}
            return {}

    sid2, tgt2 = asyncio.run(_FakeAsyncSession().attach_page("t2", activate=True))
    assert sid2 == "sid_async_2" and tgt2["target_id"] == "t2"
    assert [m for m, _, _ in async_calls] == ["Target.attachToTarget", "Emulation.setFocusEmulationEnabled"]
    assert async_calls[1] == ("Emulation.setFocusEmulationEnabled", {"enabled": True}, "sid_async_2")
    assert all(m != "Target.activateTarget" for m, _, _ in async_calls)


def test_cdp_eval_defaults_user_gesture_false_and_new_page_defaults_visible():
    """Read-only evals must not forge userGesture=True (which trips popupBlocking) and new_page defaults visible."""
    import asyncio
    from moltskin.services.core import cdp, cdp_async, cdp_ops

    sync_calls: list[tuple[str, dict[str, Any] | None, str | None]] = []

    class _FakeSyncSession(cdp.CDPBrowserSession):
        def __init__(self):
            pass

        def call(self, method: str, params=None, *, session_id=None, timeout=None):
            sync_calls.append((method, params, session_id))
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "f1"}}}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 7}
            if method == "Target.createTarget":
                return {"targetId": "t_new"}
            return {"result": {"value": "ok"}}

    sess = _FakeSyncSession()
    assert sess.eval_isolated("s1", "document.readyState") == "ok"
    assert sess.eval_main("s1", "1 + 1") == "ok"
    assert sess.eval_isolated("s1", "window.focus()", user_gesture=True) == "ok"
    eval_calls = [p for m, p, _ in sync_calls if m == "Runtime.evaluate"]
    assert eval_calls[0]["userGesture"] is False
    assert eval_calls[1]["userGesture"] is False
    assert eval_calls[2]["userGesture"] is True

    sync_calls.clear()
    cdp_ops.run_sync(sess, cdp_ops.new_page_op("https://example.com"))
    cdp_ops.run_sync(sess, cdp_ops.new_page_op("https://example.com", background=True))
    create_calls = [p for m, p, _ in sync_calls if m == "Target.createTarget"]
    assert create_calls == [
        {"url": "https://example.com"},
        {"url": "https://example.com", "background": True},
    ]

    async_calls: list[tuple[str, dict[str, Any] | None, str | None]] = []

    class _FakeAsyncSession(cdp_async.AsyncCDPBrowserSession):
        def __init__(self):
            pass

        async def call(self, method: str, params=None, *, session_id=None, timeout=None):
            async_calls.append((method, params, session_id))
            if method == "Page.getFrameTree":
                return {"frameTree": {"frame": {"id": "f1"}}}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 9}
            if method == "Target.createTarget":
                return {"targetId": "t_async"}
            return {"result": {"value": "ok"}}

    async def _run_async_checks():
        asess = _FakeAsyncSession()
        assert await asess.eval_isolated("s2", "document.readyState") == "ok"
        assert await asess.eval_main("s2", "1 + 1", user_gesture=True) == "ok"
        await cdp_ops.run_async(asess, cdp_ops.new_page_op("https://example.com"))

    asyncio.run(_run_async_checks())
    async_evals = [p for m, p, _ in async_calls if m == "Runtime.evaluate"]
    assert async_evals[0]["userGesture"] is False
    assert async_evals[1]["userGesture"] is True
    async_creates = [p for m, p, _ in async_calls if m == "Target.createTarget"]
    assert async_creates == [{"url": "https://example.com"}]


def test_agent_live_tab_awareness_cn_platform_matching_and_duplicate_guard(data_dir, monkeypatch):
    """Side Agent discovers already-running windows via live open tabs, matches CN/EN aliases, and blocks duplicate creates."""
    from moltskin.services.core import cdp, config, db, launcher

    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        p_stopped = (
            client.post("/api/v1/profiles", json={"name": "备用抖音号", "social_platform": "douyin"})
            .raise_for_status()
            .json()["data"]["id"]
        )
        p_running = (
            client.post("/api/v1/profiles", json={"name": "11"})
            .raise_for_status()
            .json()["data"]["id"]
        )

    # Mark p_running as actively running with a live DevToolsActivePort browsing douyin.com
    p_run_dir = config.profile_directory(p_running)
    p_run_dir.mkdir(parents=True, exist_ok=True)
    (p_run_dir / "DevToolsActivePort").write_text("9222\n/devtools/browser/fake\n", encoding="utf-8")
    with db.session() as conn:
        conn.execute(
            "INSERT INTO sessions(id, profile_id, pid, state, started_at) VALUES (?, ?, ?, 'running', ?)",
            ("sess_dy_live", p_running, 42424, db.now()),
        )
        conn.execute("UPDATE profiles SET status='running', last_session_id='sess_dy_live' WHERE id=?", (p_running,))

    monkeypatch.setattr(launcher, "_session_alive", lambda row: row["profile_id"] == p_running)
    live_pages = [
        {"target_id": "tab_other", "title": "Google", "url": "https://www.google.com/", "attached": False},
        {"target_id": "tab_dy_1", "title": "抖音-记录美好生活", "url": "https://www.douyin.com/", "attached": False},
    ]
    monkeypatch.setattr(cdp, "list_pages", lambda pdir, timeout=5.0: live_pages if str(pdir) == str(p_run_dir) else [])

    # 1) Unpinned system prompt immediately surfaces the running window and its open Douyin tab
    scoped = side_agent.build_scoped_llm_messages(
        [{"role": "user", "content": "操控抖音窗口刷抖音"}],
        pinned_profile_ids=[],
        touched_profile_ids=set(),
    )
    sys_prompt = scoped[0]["content"]
    assert "当前已在运行中的浏览器窗口" in sys_prompt
    assert p_running in sys_prompt
    assert "https://www.douyin.com/" in sys_prompt
    assert "抖音-记录美好生活" in sys_prompt

    # 2) list_profiles matches CN/EN platform aliases & live open tabs and sorts running windows FIRST
    for args in ({"platform": "douyin"}, {"platform": "抖音"}, {"query": "抖音"}):
        res = side_agent.execute_agent_tool("list_profiles", args)["result"]
        assert res["running_count"] == 1
        assert res["profiles"][0]["id"] == p_running
        assert res["profiles"][0]["status"] == "running"
        assert "douyin" in res["profiles"][0]["inferred_platforms"]
        assert any(t["url"] == "https://www.douyin.com/" for t in res["profiles"][0]["open_tabs"])

    # 3) create_profile intercepts duplicate Douyin creation while a Douyin window is already running
    dup = side_agent.execute_agent_tool(
        "create_profile",
        {"name": "抖音窗口", "module": "social", "startup_url": "https://www.douyin.com/"},
    )["result"]
    assert dup["ok"] is False
    assert dup["reused_existing"] is True
    assert dup["recommended_profile_id"] == p_running

    # Passing force_new=True explicitly allows creating a second window when requested
    forced = side_agent.execute_agent_tool(
        "create_profile",
        {"name": "抖音窗口", "module": "social", "startup_url": "https://www.douyin.com/", "force_new": True},
    )["result"]
    assert forced["ok"] is True
    assert forced["profile"]["id"] not in (p_running, p_stopped)

    # 4) navigate_page reuses the already-open exact Douyin tab without clobbering Google or forcing a reload
    nav_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(cdp, "navigate", lambda pdir, url, **kw: (nav_calls.append((url, kw)) or {"target_id": kw.get("target_id", ""), "url": url, "title": "Douyin"}))
    monkeypatch.setattr(side_agent, "_capture_preview_jpeg", lambda pid, **kw: None)
    exact_nav = side_agent.execute_agent_tool(
        "navigate_page", {"profile_id": p_running, "url": "https://www.douyin.com"}
    )["result"]
    assert exact_nav["target_id"] == "tab_dy_1"
    assert nav_calls == []  # Already open at exact URL -> reused without reload

    # Navigating to a subpage on douyin.com targets tab_dy_1 rather than clobbering tab_other (Google)
    sub_nav = side_agent.execute_agent_tool(
        "navigate_page", {"profile_id": p_running, "url": "https://www.douyin.com/discover"}
    )["result"]
    assert sub_nav["target_id"] == "tab_dy_1"
    assert len(nav_calls) == 1 and nav_calls[0][1].get("target_id") == "tab_dy_1"








