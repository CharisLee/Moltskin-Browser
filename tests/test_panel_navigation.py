"""Local dashboard workflows exercised in the installed Chromium."""

import csv
import json
import os
import re
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

from chromium.native import default_binary, probe


pytestmark = pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="needs the installed Chromium build")


@pytest.fixture
def panel(data_dir):
    from moltskin.services.core.main import app

    with TestClient(app) as server, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=str(probe(default_binary())[0]))
        page = browser.new_page(viewport={"width": 1280, "height": 800})

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            target = url.path + ("?" + url.query if url.query else "")
            fwd_headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "origin", "referer")}
            response = server.request(request.method, target, headers=fwd_headers, content=request.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://panel.test/**", serve)
        page.goto("http://panel.test/#/windows")
        yield page
        browser.close()


def test_sales_comments_default_workspace_and_round_trip(panel):
    writes = []
    panel.on("request", lambda r: writes.append(urlsplit(r.url).path)
             if r.method == "POST" and "/sales-ops/" in r.url else None)
    panel.evaluate("setWorkspaceMode('sales', true)")
    expect(panel.locator("#cmStart")).to_be_visible()
    assert panel.url.endswith("#/sales-comments")
    panel.locator("#cmBrief").fill("包装盒")
    panel.click('[data-cm-entry="manual"]')
    panel.select_option(".cm-kind", "import")
    panel.select_option(".cm-platform", "douyin")
    panel.fill(".cm-original", "https://www.douyin.com/video/sample")
    panel.fill(".cm-content", "@alex | 怎么卖？\n@bob | 👍\n@alex | 能帮我打样吗？\n@lucy | 发货吗？")
    panel.click("#cmAdd")
    panel.locator(".cm-kind").last.select_option("import")
    panel.locator(".cm-content").last.fill('<img src=x onerror="alert()"> | How much for 200 pieces?')
    panel.click("#cmRun")
    expect(panel.locator("#cmStats")).to_contain_text("已分析 5 条评论")
    expect(panel.locator("#cmTable tbody tr")).to_have_count(2)
    assert not panel.locator("#cmTable img").count()
    with panel.expect_download() as download:
        panel.click("#cmExport")
    with download.value.path().open(encoding="utf-8-sig", newline="") as exported:
        rows = list(csv.DictReader(exported))
    assert len(rows) == 3 and len({row["客户ID"] for row in rows}) == 2
    assert all(row["评论原文"] and row["判断理由"] for row in rows)
    panel.locator("#cmTable tr", has_text="@alex").locator("button").click()
    expect(panel.locator("#cmThread article")).to_have_count(2)
    expect(panel.locator("#cmThread")).to_contain_text("怎么卖")
    expect(panel.locator("#cmThread")).to_contain_text("打样")
    panel.keyboard.press("Escape")
    panel.locator("[data-cm-state=review]").click()
    expect(panel.locator("#cmTable tbody tr")).to_have_count(1)
    panel.locator("[data-cm-evidence]").click()
    panel.click("#cmConfirm")
    expect(panel.locator("#cmReason")).to_be_focused()
    panel.fill("#cmReason", "人工核实配送需求")
    panel.click("#cmConfirm")
    expect(panel.locator("#cmEvidence")).not_to_be_visible()
    expect(panel.locator("[data-cm-state=accepted] b")).to_have_text("3")
    panel.locator("[data-cm-state=accepted]").click()
    panel.fill("#cmSearch", "核实配送")
    expect(panel.locator("#cmTable tbody tr")).to_have_count(1)
    expect(panel.locator("#cmTable tbody")).to_contain_text("@lucy")
    panel.locator("[data-cm-evidence]").click()
    panel.click("#cmLead")
    expect(panel.locator("#scCustomerName")).to_have_text("@lucy")
    expect(panel.locator("#scRecordList")).to_contain_text("人工核实配送需求")
    assert len(writes) == 2 and writes[-1].endswith("/review")
    panel.goto("http://panel.test/#/sales-comments")
    panel.reload()
    expect(panel.locator("#cmTable tbody tr")).to_have_count(3)
    panel.evaluate("toggleSideAgent(true)")
    for width in (1280, 900, 390):
        panel.set_viewport_size({"width": width, "height": 800})
        expect(panel.locator("#cmTable")).to_be_visible()
        assert panel.locator("#page-sales-comments .scroll").evaluate("el => el.scrollWidth <= el.clientWidth + 1")


def test_sales_comments_create_in_background_and_keep_the_outreach_draft_empty(panel):
    panel.evaluate("go('sales-comments')")
    panel.click('[data-cm-entry="manual"]')
    panel.select_option(".cm-kind", "import")
    panel.fill(".cm-content", "Customer | 怎么卖？【AI 建议破冰】原评不能成为私信")
    held = []
    endpoint = "**/sales-ops/comments/jobs"
    panel.route(endpoint, lambda route: held.append(route) if route.request.method == "POST" else route.fallback())
    with panel.expect_request(endpoint):
        panel.click("#cmRun")
    panel.evaluate("go('windows')")
    with panel.expect_response(endpoint):
        held.pop().fallback()
    panel.wait_for_function("!document.getElementById('cmRun').disabled")
    panel.evaluate("go('sales-comments')")
    expect(panel.locator("#cmTable tbody tr")).to_have_count(1)
    expect(panel.locator("#cmStart")).to_be_hidden()
    panel.evaluate("go('sales-hub')")
    expect(panel.locator("#salesBadgeOutreach")).to_have_text("1")
    panel.click("#salesTabOutreachBtn")
    expect(panel.locator("#oqContext")).to_contain_text("原评不能成为私信")
    expect(panel.locator("#oqMessageBox")).to_have_value("")


def _import_sales_comments(panel, lines):
    panel.evaluate("go('sales-comments')")
    panel.click('[data-cm-entry="manual"]')
    panel.select_option(".cm-kind", "import")
    panel.select_option("#cmMode", "local")
    panel.fill(".cm-content", "\n".join(lines))
    panel.click("#cmRun")
    expect(panel.locator("#cmWorkspace")).to_contain_text("已完成")


def test_sales_comments_source_toggle_and_filtered_export(panel):
    _import_sales_comments(panel, ["@alex | 怎么卖？", "@alex | 能打样吗？", "@bob | 求链接"])
    progress = panel.locator("#cmProgress")
    expect(progress).to_be_hidden()
    panel.click("#cmToggleSources")
    expect(progress).to_be_visible()
    panel.click("#cmToggleSources")
    expect(progress).to_be_hidden()

    rows = panel.locator("#cmTable tbody tr")
    expect(rows).to_have_count(2)
    panel.select_option("#cmIntent", "询价")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("怎么卖？")
    with panel.expect_download() as download:
        panel.click("#cmExport")
    with download.value.path().open(encoding="utf-8-sig", newline="") as exported:
        assert [row["评论原文"] for row in csv.DictReader(exported)] == ["怎么卖？"]

    panel.fill("#cmSearch", "没有匹配的关键词")
    expect(rows).to_have_count(0)
    panel.click("#cmReset")
    expect(panel.locator("#cmSearch")).to_have_value("")
    expect(panel.locator("#cmIntent")).to_have_value("")
    expect(rows).to_have_count(2)


def test_sales_comments_slow_filter_cannot_replace_newer_results(panel):
    _import_sales_comments(panel, ["@alex | 怎么卖？", "@bob | 能打样吗？"])
    rows = panel.locator("#cmTable tbody tr")
    expect(rows).to_have_count(2)
    held = []
    endpoint = "**/sales-ops/comments/jobs/*/items?*q=alex&*"
    panel.route(endpoint, lambda route: held.append(route))
    with panel.expect_request(endpoint):
        panel.fill("#cmSearch", "alex")
    expect(panel.locator("#cmExport")).to_be_disabled()
    panel.fill("#cmSearch", "bob")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("@bob")
    with panel.expect_response(endpoint) as old:
        held.pop().fallback()
    old.value.finished()
    expect(rows.first).to_contain_text("@bob")
    expect(panel.locator("#cmExport")).to_be_enabled()


def test_sales_comments_pin_search_match_in_long_thread(panel):
    # The only matching comment predates the first page of 20 recent comments.
    first = "首批礼盒怎么卖？"
    lines = [f"@alex | {first}", *(f"@alex | 第{i}批多少钱？" for i in range(21))]
    _import_sales_comments(panel, lines)
    panel.fill("#cmSearch", "首批礼盒")
    panel.locator("#cmTable tbody tr", has_text=first).click()
    articles = panel.locator("#cmThread article")
    expect(panel.locator("#cmMoreEvidence")).to_be_visible()
    expect(articles.first).to_contain_text(first)
    panel.click("#cmMoreEvidence")
    expect(articles).to_have_count(22)
    expect(articles.first).to_contain_text(first)
    expect(articles.filter(has_text=first)).to_have_count(1)
    panel.evaluate("""Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: async text => { window.copiedComment = text } }
    })""")
    articles.first.locator(".cm-copy").click()
    assert panel.evaluate("window.copiedComment") == first


def test_sales_comments_review_drafts_follow_their_rows(panel):
    _import_sales_comments(panel, ["@alex | 能寄到深圳吗？", "@bob | 有现货吗？"])
    panel.click("[data-cm-state=review]")
    rows = panel.locator("#cmTable tbody tr")
    expect(rows).to_have_count(2)
    rows.first.click()
    expect(panel.locator("#cmThread")).to_contain_text("有现货吗？")
    reason = panel.locator("#cmReason")
    reason.fill("需要核对库存")
    panel.click("#cmNextResult")
    expect(panel.locator("#cmThread")).to_contain_text("能寄到深圳吗？")
    expect(reason).to_have_value("")
    reason.fill("需要确认配送范围")
    panel.keyboard.press("ArrowLeft")
    expect(panel.locator("#cmThread")).to_contain_text("能寄到深圳吗？")
    panel.locator("#cmPrevResult").focus()
    panel.keyboard.press("ArrowLeft")
    expect(reason).to_have_value("需要核对库存")
    expect(rows.first).to_have_attribute("aria-current", "true")
    panel.click("#cmNextResult")
    expect(reason).to_have_value("需要确认配送范围")
    expect(rows.last).to_have_attribute("aria-current", "true")
    panel.keyboard.press("Escape")
    expect(panel.locator("#cmTable [aria-current]")).to_have_count(0)
    expect(panel.locator("[data-cm-state=review] b")).to_have_text("2")


def test_sales_comments_war_room_feed_flow_and_first_contact_handoff(panel):
    _import_sales_comments(panel, ["@alex | 怎么卖？", "@bob | 👍"])
    expect(panel.locator('[data-cm-flow="leads"]')).to_have_attribute("data-state", "active")
    expect(panel.locator('[data-cm-flow="setup"]')).to_have_attribute("data-state", "done")
    feed = panel.locator("#cmFeed")
    expect(feed).to_contain_text("任务完成")
    expect(feed).to_contain_text("@alex")
    expect(panel.locator("#cmLiveWindows")).to_contain_text("导入数据")
    expect(panel.locator("#cmStats .cm-fstep-leads strong")).to_have_text("1")
    expect(panel.locator("#cmOutreachCount")).to_have_text("1")
    panel.click("#cmGoOutreach")
    expect(panel.locator("#salesTabOutreachBtn")).to_have_attribute("aria-pressed", "true")
    expect(panel.locator("#oqName")).to_have_text("@alex")
    panel.click("#salesGoDiscoveryBtn")
    expect(panel.locator("#cmWorkspace")).to_be_visible()


def test_sales_comments_ai_auto_multi_window_and_post_author_filter(panel):
    # Create AI + sales-module profiles; verify Lead Discovery only shows sales-module windows by default.
    panel.evaluate("""(async () => {
        await api('/profiles', { method: 'POST', body: JSON.stringify({ name: 'DeepSeek · 对话稳定窗', modules: ['ai_web'] }) });
        await api('/profiles', { method: 'POST', body: JSON.stringify({ name: 'TikTok 轴承拓客', modules: ['sales'] }) });
        await api('/profiles', { method: 'POST', body: JSON.stringify({ name: '抖音 工业维修号', modules: ['sales'] }) });
    })()""")
    panel.reload()
    panel.evaluate("setWorkspaceMode('sales', true)")
    expect(panel.locator("#cmStart")).to_be_visible()
    expect(panel.locator('[data-cm-entry="auto"]')).to_have_attribute("aria-pressed", "true")
    cards = panel.locator("#cmAutoWindows .cm-win-card")
    expect(cards).to_have_count(2)
    expect(cards.nth(0)).to_have_attribute("data-selected", "true")
    expect(cards.nth(1)).to_have_attribute("data-selected", "true")
    expect(cards.nth(0).locator(".cm-win-platform")).to_have_value("tiktok")
    expect(cards.nth(1).locator(".cm-win-platform")).to_have_value("douyin")
    # Toggle "show all windows" and verify the non-sales AI window appears unchecked, then toggle back.
    panel.click("#cmToggleAllWin")
    expect(cards).to_have_count(3)
    expect(cards.nth(2)).to_have_attribute("data-selected", "false")
    panel.click("#cmToggleAllWin")
    expect(cards).to_have_count(2)
    panel.fill("#cmBrief", "给我找一下需要轴承的商家")
    # Intercept job creation to verify multi-window auto payload without needing live social login.
    captured = []

    def intercept_post(route):
        if route.request.method == "POST":
            captured.append(json.loads(route.request.post_data))
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "data": {
                        "id": "cj_preview_auto",
                        "name": "给我找一下需要轴承的商家",
                        "brief": "给我找一下需要轴承的商家",
                        "mode": "local",
                        "parallel": 2,
                        "per_post": 30,
                        "post_limit": 40,
                        "scope": "both",
                        "pace": "standard",
                        "target_leads": 20,
                        "planned_queries": [
                            {"channel": "tiktok", "query": "bearing supplier"},
                            {"channel": "douyin", "query": "工业轴承采购"},
                        ],
                        "status": "completed",
                        "created_at": "2026-12-13T14:50:00Z",
                        "updated_at": "2026-12-13T14:51:00Z",
                        "sources": [],
                        "summary": {"total": 2, "analyzed": 2, "accepted": 2, "review": 0, "ignored": 0, "created": 2, "appended": 0, "known": 0, "duplicates": 0},
                    }
                }),
            )
            return
        route.fallback()

    def intercept_items(route):
        url = urlsplit(route.request.url)
        all_items = [
            {"id": 1, "name": "华东电机维修厂", "channel": "douyin", "handle": "@hd_motor", "text": "急求 6205 精密轴承供应商", "item_type": "post_author", "state": "accepted", "intent": "发帖求购", "reason": "发帖人直接求购轴承。", "engine": "local", "lead_id": "sl_1", "count": 1},
            {"id": 2, "name": "@buyer_tk", "channel": "tiktok", "handle": "@buyer_tk", "text": "How much for 500 bearings?", "item_type": "comment", "state": "accepted", "intent": "询价", "reason": "评论区明确询价。", "engine": "local", "lead_id": "sl_2", "count": 1},
        ]
        if "item_type=post_author" in url.query:
            filtered = [x for x in all_items if x["item_type"] == "post_author"]
        elif "item_type=comment" in url.query:
            filtered = [x for x in all_items if x["item_type"] == "comment"]
        else:
            filtered = all_items
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"data": {"items": filtered, "total": len(filtered), "page": 1, "limit": 40}}),
        )

    panel.route("**/sales-ops/comments/jobs", intercept_post)
    panel.route("**/sales-ops/comments/jobs/cj_preview_auto/items*", intercept_items)
    panel.click("#cmRun")
    expect(panel.locator("#cmWorkspace")).to_be_visible()
    assert len(captured) == 1
    assert [s["kind"] for s in captured[0]["sources"]] == ["auto", "auto"]
    assert {s["channel"] for s in captured[0]["sources"]} == {"tiktok", "douyin"}
    assert captured[0]["scope"] == "both" and captured[0]["target_leads"] == 20
    expect(panel.locator("#cmQueries")).to_contain_text("bearing supplier")
    expect(panel.locator("#cmQueries")).to_contain_text("工业轴承采购")
    expect(panel.locator("#cmTable tbody tr")).to_have_count(2)
    panel.select_option("#cmItemType", "post_author")
    expect(panel.locator("#cmTable tbody tr")).to_have_count(1)
    expect(panel.locator("#cmTable tbody")).to_contain_text("华东电机维修厂")
    expect(panel.locator("#cmTable tbody")).to_contain_text("发帖人")


def test_team_sync_confirmations_target_the_displayed_owner_and_version(panel):
    recorded = {}
    lock = {"profile_id": "test", "holder": "Alice", "lock_token": "first", "active": True}
    remote = {"revision": 4, "updated_by": "Bob"}

    def sync_endpoint(route):
        endpoint = urlsplit(route.request.url).path.rsplit("/", 1)[-1]
        if endpoint == "config":
            return route.fulfill(json={"data": {"enabled": True, "provider": "local"}})
        if endpoint == "status":
            return route.fulfill(json={"data": {
                "enabled": True, "locks": {"test": lock},
                "conflicts": [{"profile_id": "test", "message": "conflict"}],
            }})
        if endpoint == "revision":
            return route.fulfill(json={"data": remote})
        recorded[endpoint] = route.request.post_data_json
        code = "TEAM_LOCK_CHANGED" if endpoint == "unlock" else "SYNC_CONFLICT"
        return route.fulfill(status=409, json={"error": {"code": code, "message": "changed"}})

    panel.route("**/api/v1/sync/**", sync_endpoint)
    panel.goto("http://panel.test/#/settings")
    panel.locator("[data-ts-unlock='test']").click()
    expect(panel.locator("#confirmMask")).to_be_visible()
    lock.update(holder="Carol", lock_token="second")
    panel.evaluate("window.loadTeamSync()")
    panel.locator("#confirmOk").click()
    expect(panel.locator("#tsLocksList")).to_contain_text("Carol")
    panel.locator("[data-ts-resolve-push='test']").click()
    expect(panel.locator("#confirmText")).to_contain_text("v4")
    expect(panel.locator("#confirmText")).to_contain_text("Bob")
    remote.update(revision=5)
    with panel.expect_response("**/api/v1/sync/profiles/test/push"):
        panel.locator("#confirmOk").click()
    assert recorded == {
        "unlock": {"force": True, "expected_token": "first"},
        "push": {"force": True, "expected_revision": 4},
    }


@pytest.mark.parametrize("request_fields", [False, True], ids=["page-and-image", "text-labels"])
def test_agent_snapshot_evidence_live_and_in_history(panel, request_fields):
    card = {
        "card_type": "snapshot_report",
        "items": [
            {"profile_id": "one", "name": "窗口一", "ok": True, "has_preview": False,
             "title": "<b>页面标题</b>", "url": "https://one.test/results", "next_text_offset": 1000},
            {"profile_id": "two", "name": "窗口二", "ok": False, "has_preview": True,
             "error": "页面读取超时"},
            {"profile_id": "three", "name": "窗口三", "ok": True, "has_preview": False},
        ],
    }
    if request_fields:
        card["requested_fields"] = ["地址", "<b>状态</b>"]
        card["items"][0].update(matched_fields=["地址"], missing_fields=["<b>状态</b>"])
        card["items"][2].update(matched_fields=card["requested_fields"], missing_fields=[])
    step = {"call_id": "read", "tool": "compare_windows_snapshots", "ok": True, "card": card}
    events = [{"type": "step_start", **step}, {"type": "step_done", **step}, {"type": "done"}]
    panel.route("**/api/v1/agent/chat", lambda route: route.fulfill(
        content_type="text/event-stream",
        body="".join(f"data: {json.dumps(event)}\n\n" for event in events),
    ))
    panel.evaluate("sendAgentPrompt('读取目标窗口')")
    report = panel.locator("#agentTimeline .agent-batch-card")
    expect(report).to_contain_text("页面读取 2/3 · 截图 1/3")
    expect(report.locator(".agent-batch-row").nth(0)).to_contain_text("页面已读取 · 无截图 · 还有后续正文")
    expect(report).to_contain_text("<b>页面标题</b>")
    expect(report.locator(".agent-batch-row").nth(1)).to_contain_text("读取失败 · 已截图")
    expect(report).to_contain_text("页面读取超时")
    if request_fields:
        expect(report).to_contain_text("指定文本全部定位 1/3 窗")
        expect(report.locator(".agent-batch-row").nth(0)).to_contain_text("未定位：<b>状态</b>")
        expect(report.locator(".agent-batch-row").nth(1)).to_contain_text("指定文本未核对")
        expect(report.locator(".agent-batch-row").nth(2)).to_contain_text("指定文本均已定位")
    else:
        expect(report).not_to_contain_text("指定文本")
    live_text = report.text_content()

    legacy = {"type": "step", "tool": "compare_windows_snapshots", "ok": True,
              "summary": "已并发采集 4/4 个窗口的实时快照"}
    panel.route("**/api/v1/agent/threads/test-history", lambda route: route.fulfill(
        json={"data": {"id": "test-history", "ui_events": [legacy, {"type": "step", **step}]}},
    ))
    panel.evaluate("loadSavedAgentThread('test-history')")
    expect(report).to_have_count(1)
    assert report.text_content() == live_text
    expect(panel.locator("#agentTimeline .agent-step").first).to_contain_text("截图 4/4 · 未记录逐窗页面读取状态")


@pytest.fixture
def agent_history(panel):
    panel.clock.set_fixed_time("2025-04-20T12:00:00+08:00")
    dates = panel.evaluate("""() => [0, 1].map(daysAgo => {
        const day = new Date();
        day.setDate(day.getDate() - daysAgo);
        return day.toISOString();
    })""")
    profile_ids = []
    for name in ("华南测试窗", "东区单据复核窗口"):
        profile = panel.evaluate("""name => api('/profiles', {
            method: 'POST', body: JSON.stringify({name})
        })""", name)
        profile_ids.append(profile["id"])
    panel.evaluate("refresh()")
    threads = {
        "shipping": {"id": "shipping", "title": "核对发货", "scope_profiles": profile_ids,
                     "created_at": dates[0], "updated_at": dates[0]},
        "inventory": {"id": "inventory", "title": "核对库存", "scope_profiles": [],
                      "created_at": dates[1], "updated_at": dates[1]},
    }
    panel.route("**/api/v1/agent/threads", lambda route: route.fulfill(
        json={"data": list(threads.values())},
    ))
    deletes = []

    def thread_detail(route):
        thread_id = urlsplit(route.request.url).path.rsplit("/", 1)[-1]
        if route.request.method == "DELETE":
            deletes.append(thread_id)
            del threads[thread_id]
            route.fulfill(json={"data": {"deleted": True}})
        elif route.request.method == "GET":
            thread = threads[thread_id]
            route.fulfill(json={"data": {**thread, "ui_events": [
                {"type": "user", "text": f"此前的问题：{thread['title']}"},
                {"type": "bot_text", "text": f"已记录：{thread['title']}"},
            ]}})
        else:
            route.fulfill(status=405)

    panel.route("**/api/v1/agent/threads/*", thread_detail)
    panel.evaluate("toggleSideAgent(true)")
    return deletes


def test_agent_history_search_switch_keyboard_and_narrow_viewport(panel, agent_history):
    panel.set_viewport_size({"width": 360, "height": 720})
    toggle = panel.locator("#agentThreadsBtn")
    dialog = panel.get_by_role("dialog", name="历史对话")
    toggle.click()
    expect(panel.locator("#agentThreadHistory:popover-open")).to_be_visible()
    expect(dialog.get_by_text("今天", exact=False)).to_be_visible()
    expect(dialog.get_by_text("昨天", exact=False)).to_be_visible()
    bounds = dialog.bounding_box()
    assert bounds is not None and 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 360.5
    search = dialog.locator("#agentHistorySearch")
    search.fill("不存在的窗口")
    expect(dialog.get_by_text("没有找到「不存在的窗口」相关的对话", exact=False)).to_be_visible()
    expect(dialog.locator("[data-load-thread]")).to_have_count(0)
    search.fill("单据复核")
    shipping = dialog.locator('[data-load-thread="shipping"]')
    expect(shipping).to_be_visible()
    expect(dialog.locator('[data-load-thread="inventory"]')).to_have_count(0)
    shipping.click()
    expect(dialog).to_be_hidden()
    timeline = panel.locator("#agentTimeline")
    expect(timeline).to_contain_text("此前的问题：核对发货")
    expect(timeline).to_contain_text("已记录：核对发货")

    toggle.click()
    expect(shipping).to_have_attribute("aria-current", "true")
    search.fill("库存")
    expect(dialog.locator("[data-load-thread]")).to_have_count(1)
    inventory = dialog.locator('[data-load-thread="inventory"]')
    inventory.click()
    expect(timeline).to_contain_text("此前的问题：核对库存")
    expect(timeline).not_to_contain_text("核对发货")

    toggle.click()
    expect(inventory).to_have_attribute("aria-current", "true")
    search.focus()
    search.press("Escape")
    expect(dialog).to_be_hidden()
    expect(toggle).to_be_focused()
    toggle.click()
    expect(dialog).to_be_visible()
    toggle.click()
    expect(dialog).to_be_hidden()


def test_agent_history_inline_delete_cancel_and_confirm(panel, agent_history):
    panel.locator("#agentThreadsBtn").click()
    dialog = panel.locator("#agentThreadHistory:popover-open")
    search = dialog.locator("#agentHistorySearch")
    search.fill("核对")
    row = dialog.locator('.thread-history-row:has([data-load-thread="shipping"])')
    delete = row.locator('[data-del-thread="shipping"]')
    expect(delete).to_have_accessible_name(re.compile("删除对话"))
    row.hover()
    delete.click()
    cancel = dialog.locator("[data-cancel-del]")
    confirm = dialog.locator('[data-confirm-del="shipping"]')
    expect(cancel).to_be_visible()
    expect(confirm).to_be_visible()
    cancel.click()
    expect(search).to_have_value("核对")
    expect(dialog.locator("[data-load-thread]")).to_have_count(2)
    assert agent_history == []

    search.fill("发货")
    expect(dialog.locator("[data-load-thread]")).to_have_count(1)
    row.hover()
    delete.click()
    dialog.locator('[data-confirm-del="shipping"]').click()
    expect(dialog.locator('[data-load-thread="shipping"]')).to_have_count(0)
    expect(dialog).to_be_visible()
    assert agent_history == ["shipping"]
    search.fill("")
    expect(dialog.locator('[data-load-thread="inventory"]')).to_be_visible()
    expect(dialog.locator("[data-load-thread]")).to_have_count(1)


def test_agent_history_scope_disclosure_and_arrow_navigation(panel, agent_history):
    panel.locator("#agentThreadsBtn").click()
    dialog = panel.locator("#agentThreadHistory:popover-open")
    search = dialog.locator("#agentHistorySearch")
    shipping = dialog.locator('[data-load-thread="shipping"]')
    inventory = dialog.locator('[data-load-thread="inventory"]')
    row = dialog.locator('.thread-history-row:has([data-load-thread="shipping"])')
    for name in ("华南测试窗", "东区单据复核窗口"):
        expect(row.get_by_text(name, exact=False)).to_be_visible()

    search.focus()
    panel.keyboard.press("ArrowDown")
    expect(shipping).to_be_focused()
    panel.keyboard.press("ArrowDown")
    expect(inventory).to_be_focused()
    panel.keyboard.press("ArrowUp")
    expect(shipping).to_be_focused()
    panel.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    expect(panel.locator("#agentTimeline")).to_contain_text("此前的问题：核对发货")


def test_totp_button_appears_after_saving_a_key_for_that_window(panel):
    import base64
    import secrets

    profile = panel.evaluate("""() => api('/profiles', {
        method: 'POST', body: JSON.stringify({name: 'Authenticator test'})
    })""")
    panel.evaluate("refresh()")
    button = panel.locator(f'[data-action="copy-totp"][data-id="{profile["id"]}"]')
    expect(button).to_have_count(0)
    panel.evaluate("id => openProfileModal(id, {section: 'profileSocial'})", profile["id"])
    panel.locator("#fTotpSecret").fill(base64.b32encode(secrets.token_bytes(20)).decode("ascii"))
    panel.locator("#confirmProfile").click()
    expect(button).to_be_visible()


def test_saved_memory_card_is_read_only_and_quick_cfg_removed(panel):
    card = {"card_type": "memory_saved", "profile": {"name": "测试窗口"},
            "sop_playbook": "已保存的流程"}
    panel.route("**/api/v1/agent/threads/saved-memory", lambda route: route.fulfill(
        json={"data": {"id": "saved-memory", "ui_events": [
            {"type": "step", "tool": "save_window_memory", "ok": True, "card": card},
        ]}},
    ))
    panel.evaluate("toggleSideAgent(true)")
    panel.evaluate("loadSavedAgentThread('saved-memory')")
    report = panel.locator("#agentTimeline .agent-memory-card")
    expect(report).to_contain_text("已保存的流程")
    expect(report.get_by_role("button")).to_have_count(0)
    expect(panel.locator("#agentMemoryBtn, #agentMemoryDrawer")).to_have_count(0)
    expect(panel.locator("#agentQuickCfg, #agentCfgToggleBtn")).to_have_count(0)
    expect(panel.locator("#page-home, a[href='#/home']")).to_have_count(0)
    expect(panel.locator("#agentPinAddBtn")).to_be_visible()
    panel.goto("http://panel.test/#/home")
    expect(panel).to_have_url("http://panel.test/#/windows")
    expect(panel.locator("#page-windows")).to_have_class(re.compile(r"\bactive\b"))

    # Verify pending-password prompt & multi-platform independent credential tabs (X + Walmart)
    panel.evaluate(
        "() => api('/profiles', {method: 'POST', body: JSON.stringify({name: 'X+Walmart 店铺号', social_platforms: ['x', 'walmart']})})"
    )
    panel.evaluate("refresh()")
    row = panel.locator("#rows tr").filter(has_text="X+Walmart 店铺号")
    pending_btn = row.get_by_role("button", name="账号密码待输入中")
    expect(pending_btn).to_be_visible()
    pending_btn.click()
    expect(panel.locator("#profileSocial")).to_be_visible()
    expect(panel.locator("#fPlatformCredTabsWrap")).to_be_visible()
    expect(panel.locator("#fPlatformCredTabs [data-cred-tab]")).to_have_count(2)
    expect(panel.locator("#fAccountUserLabel")).to_contain_text("X ·")
    panel.locator("#fAccountUser").fill("@x_official")
    panel.locator("#fAccountPass").fill("x-pass-123!")
    panel.locator("#confirmProfile").click()

    # Now X is configured, so row specifically prompts for Walmart's missing password and opens straight onto Walmart tab
    walmart_btn = row.get_by_role("button", name="Walmart 密码待输入")
    expect(walmart_btn).to_be_visible()
    walmart_btn.click()
    expect(panel.locator("#fAccountUserLabel")).to_contain_text("Walmart ·")
    panel.locator("#fAccountUser").fill("seller@walmart-store.com")
    panel.locator("#fAccountPass").fill("wmt-pass-456!")
    panel.locator("#confirmProfile").click()
    expect(row.locator(".cred-pending-pill")).to_have_count(0)
    expect(row.locator(".social-pill")).to_have_count(2)
    expect(row).to_contain_text("@x_official")
    expect(row).to_contain_text("seller@walmar")


def test_oversized_snapshot_request_shows_the_batch_limit_in_sidebar(panel):
    from moltskin.services.core import agent

    session = agent.AgentSession("snapshot-limit")
    call = {"id": "oversize", "function": {
        "name": "compare_windows_snapshots",
        "arguments": json.dumps({"profile_ids": [f"test-{i}" for i in range(9)]}),
    }}
    stream = "".join(agent.AgentOrchestrator()._execute_tool_batch(
        session, [call], mode="auto", model="test",
    ))
    panel.route("**/api/v1/agent/chat", lambda route: route.fulfill(
        content_type="text/event-stream", body=stream + 'data: {"type":"done"}\n\n',
    ))
    panel.evaluate("sendAgentPrompt('读取所有九个窗口')")
    step = panel.locator("#agentTimeline .agent-step.err")
    expect(step).to_contain_text("9 个不同窗口")
    expect(step).to_contain_text("请分批读取，每批最多 8 个窗口")
    expect(panel.locator("#agentTimeline .agent-batch-card")).to_have_count(0)


def test_proxy_import_formats_credentials_and_physical_lines(panel):
    lines = [
        "\ufeff# proxies", "", "socks5://user%3Aone:p%40ss%2Fword@[2001:0db8::1]:1080",
        "SOCKS5,[2001:db8::1],1080,,", "host,port,username,password",
        'example.test.,80,fixture,"comma, double""quote"', "EXAMPLE.test:80:other:private",
        "127.0.0.2:3128:name:with:colons", "https;localhost;443;;", "localhost 8888 name pass",
        "protocol,host,port,username,password", "https,localhost,443,,", "192.0.2.3:1080",
        "[2001:db8::1],8080,name,pass",
    ]
    existing = [{"protocol": "http", "host": "192.0.2.3", "port": 1080}]
    rows = panel.evaluate("([text, saved]) => parseProxyImport(text, saved)", ["\r\n".join(lines), existing])
    assert [(row["line"], row["status"]) for row in rows] == [
        (3, "valid"), (4, "duplicate"), (6, "valid"), (7, "duplicate"), (8, "valid"),
        (9, "valid"), (10, "valid"), (12, "duplicate"), (13, "duplicate"), (14, "valid"),
    ]
    assert rows[0]["item"] == {"protocol": "socks5", "host": "[2001:db8::1]", "port": 1080,
                               "username": "user:one", "password": "p@ss/word"}
    assert rows[2]["item"]["password"] == 'comma, double"quote'
    assert rows[4]["item"]["password"] == "with:colons"
    assert rows[-2]["reason"] != rows[1]["reason"]
    assert all("password" not in row["item"] and "username" not in row["item"]
               for row in rows if row["status"] == "duplicate")

    invalid = [
        "192.0.2.256:80", "127.1:80", "0177.0.0.1:80", "0x7f.0.0.1:80", "[2001::x]:80",
        "http://name:fixture-secret@host:65536", "https://u%ZZ:fixture-secret@host:443",
        "http://u%3Aone:fixture-secret@host:80", "http://u:%0a@host:80",
        "https://user:fixture-secret@host", "https://host:80/path", "invalid@host:8080",
        "ftp://name:fixture-secret@host:21", 'host,80,user,"unterminated', "host,80,user,pass,extra",
        "example.test,8080,,fixture-secret",
    ]
    issues = panel.evaluate("text => parseProxyImport(text)", "\n".join(invalid))
    assert len(issues) == len(invalid)
    assert all(row["status"] == "invalid" and "item" not in row and "fixture-secret" not in row["reason"]
               for row in issues)


def test_nested_dialog_keyboard_and_mobile_navigation(panel):
    page = panel
    page.wait_for_load_state("networkidle")
    trigger = page.locator("#windowEmptyCreate")
    expect(trigger).to_be_visible()
    trigger.focus()
    trigger.press("Enter")
    name = page.locator("#fName")
    expect(name).to_be_visible()
    expect(name).to_be_focused()
    name.fill("Editor draft")
    # 所属模块 is a required multi-select choice when creating a window (it replaced the inline "新建分组" prompt)
    expect(page.locator('#fModule input[type="checkbox"]')).to_have_count(4)
    expect(page.locator('#fModule input[type="checkbox"]:checked')).to_have_count(0)
    expect(name).to_have_value("Editor draft")
    page.keyboard.press("Escape")
    expect(trigger).to_be_focused()

    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator("#viewGrid")).to_have_attribute("aria-pressed", "true")
    menu = page.locator("#mobileNavBtn")
    menu.press("Enter")
    expect(page.locator("#mobileNavDrawer")).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_be_focused()
    page.set_viewport_size({"width": 1280, "height": 800})
    expect(page.locator("#viewTable")).to_have_attribute("aria-pressed", "true")


@pytest.mark.parametrize("live", [False, True])
def test_profile_launch_refreshes_once_before_opening_monitor(panel, live):
    panel.route("**/profiles/*/launch", lambda route: route.fulfill(json={"data": {"state": "running"}}))
    result = panel.evaluate("""async live => {
        const {id} = await api("/profiles", {method: "POST", body: JSON.stringify({name: "Test window"})});
        await refresh();
        const events = [];
        const original = refresh;
        window.refresh = async (options) => {
            await original(options);
            events.push("refreshed");
        };
        window.openLiveViewport = () => events.push("live");
        window.dockWindowInRightMonitor = () => events.push("dock");
        await startProfile(id, {openLive: live});
        return {events, busy: state.busy.has(id), visible: $("launchMask").open};
    }""", live)
    assert result == {"events": ["refreshed", "live" if live else "dock"], "busy": False, "visible": False}


def test_open_progress_background_and_failure(panel):
    for name in ("Window A", "Window B"):
        panel.evaluate("name => api('/profiles', {method: 'POST', body: JSON.stringify({name, engine: 'chromium'})})", name)
    panel.evaluate("refresh()")
    rows = panel.locator("#rows tr")
    first = rows.filter(has_text="Window A")
    second = rows.filter(has_text="Window B")
    pending = []
    panel.route("**/profiles/*/launch", lambda route: pending.append(route))
    dialog = panel.get_by_role("dialog", name="正在启动浏览器")

    with panel.expect_request("**/launch"):
        first.get_by_role("button", name="打开", exact=True).press("Enter")
    expect(dialog).to_contain_text("Window A")
    expect(dialog.get_by_role("progressbar")).to_be_visible()
    assert dialog.get_by_role("progressbar").get_attribute("aria-valuenow") is None
    expect(dialog.get_by_role("button", name="后台继续")).to_be_focused()
    panel.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(first.get_by_role("button", name="Window A")).to_be_focused()
    expect(first.get_by_role("button", name="正在处理")).to_be_disabled()
    first.get_by_label("更多操作").click()
    expect(panel.locator('[data-cmd="start"]')).to_be_disabled()
    panel.keyboard.press("Escape")

    with panel.expect_request("**/launch"):
        second.get_by_role("button", name="打开", exact=True).click()
    expect(dialog).to_contain_text("Window B")
    assert len(pending) == 2
    pending[0].fulfill(json={"data": {"state": "running", "session_id": "a"}})
    expect(panel.locator("#toast")).to_have_text("「Window A」已启动")
    expect(dialog).to_contain_text("Window B")
    pending[1].fulfill(status=409, json={"error": {"message": "已达到并发上限"}})
    failed = panel.get_by_role("dialog", name="启动失败")
    expect(failed).to_be_visible()
    expect(failed.locator("#launchStatus")).to_have_text("已达到并发上限")
    expect(failed.get_by_role("progressbar")).to_have_count(0)
    failed.get_by_role("button", name="返回列表").click()
    expect(second.get_by_role("button", name="打开", exact=True)).to_be_enabled()

    with panel.expect_request("**/launch"):
        second.get_by_role("button", name="打开", exact=True).click()
    pending[2].fulfill(json={"data": {"state": "running", "session_id": "b"}})
    expect(dialog).to_have_count(0)
    expect(panel.locator("#toast")).to_have_text("「Window B」已启动")


def test_proxy_selection_create_edit_and_batch(panel):
    def add_proxy(name, **extra):
        return panel.evaluate("""proxy => api('/proxies', {method: 'POST', body: JSON.stringify(proxy)})""",
                              {"name": name, "host": "office.example.test", "port": 8100, **extra})["id"]

    fixed = add_proxy("Office")
    authenticated = add_proxy("Accounts", username="member")
    panel.evaluate("refreshProxies()")
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("Office window")
    panel.locator('button[aria-controls="profileNetwork"]').click()
    proxy = panel.locator("#fProxy")
    proxy.select_option(authenticated)
    panel.locator('button[aria-controls="profileBrowser"]').click()
    panel.locator("#confirmProfile").click()
    row = panel.locator("#rows tr").filter(has_text="Office window")
    expect(row.locator(".addr")).to_have_text("Accounts")
    row.get_by_label("更多操作").click()
    panel.locator('[data-cmd="edit"]').click()
    panel.locator('button[aria-controls="profileNetwork"]').click()
    expect(proxy).to_have_value(authenticated)
    proxy.select_option(fixed)
    expect(panel.locator("#fNetworkSummary")).to_contain_text("Office")
    panel.locator("#confirmProfile").click()
    expect(row.locator(".addr")).to_have_text("Office")
    row.get_by_label("更多操作").click()
    panel.locator('[data-cmd="edit"]').click()
    panel.locator('button[aria-controls="profileNetwork"]').click()
    proxy.select_option("")
    panel.locator("#confirmProfile").click()
    expect(row.locator(".addr")).to_have_text("系统网络")

    panel.locator("#createMenuBtn").click()
    panel.locator('[data-create="batch"]').click()
    panel.locator("#bPrefix").fill("Team")
    panel.locator("#bCount").fill("2")
    bulk = panel.locator("#bProxy")
    expect(bulk.locator(f'option[value="{authenticated}"]')).not_to_be_disabled()
    bulk.select_option(fixed)
    panel.locator("#confirmBatch").click()
    for name in ("Team-1", "Team-2"):
        expect(panel.locator("#rows tr").filter(has_text=name).locator(".addr")).to_have_text("Office")


def test_chromium_permission_controls_create_edit_and_batch(panel, monkeypatch):
    from chromium import native

    # Exercise the panel for a capable build even when the installed UI test browser is older.
    probe_capabilities = native.probe_capabilities

    def privacy_capabilities(binary):
        path, version, capabilities = probe_capabilities(binary)
        return path, version, capabilities | {
            native.CANVAS_READBACK_CAPABILITY, native.WEBGL_DEBUG_INFO_CAPABILITY, native.HARDWARE_REPORTING_CAPABILITY,
        }

    monkeypatch.setattr(native, "probe_capabilities", privacy_capabilities)
    panel.reload()
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("Media A")
    panel.locator('button[aria-controls="profileBrowser"]').click()
    field = panel.locator("#fMediaCapture")
    location = panel.locator("#fGeolocation")
    canvas = panel.locator("#fCanvasReadback")
    webgl = panel.locator("#fWebglDebugInfo")
    hardware = panel.locator("#fHardwareReporting")
    panel.locator('button[aria-controls="profileHardware"]').click()
    expect(hardware).to_have_value("standard")
    hardware.select_option("limited")
    expect(panel.locator("#fHardwareSummary")).to_have_text("硬件读数受限")
    panel.locator('button[aria-controls="profileFingerprint"]').click()
    expect(field).to_have_value("standard")
    field.select_option("blocked")
    expect(location).to_have_value("standard")
    location.select_option("blocked")
    expect(canvas).to_have_value("standard")
    canvas.select_option("blocked")
    webgl.select_option("blocked")
    panel.locator("#confirmProfile").click()

    row = panel.locator("#rows tr").filter(has_text="Media A")
    row.get_by_role("button", name="Media A").click()
    expect(panel.locator("#fingerprintPreview .kv").filter(has_text="网页可读取的硬件信息")).to_contain_text("最多 4 个逻辑处理器、4 GiB")
    expect(panel.locator("#fingerprintPreview .kv").filter(has_text="摄像头和麦克风")).to_contain_text("始终阻止")
    expect(panel.locator("#fingerprintPreview .kv").filter(has_text="Canvas 像素读取")).to_contain_text("限制读取")
    expect(panel.locator("#fingerprintPreview .kv").filter(has_text="WebGL 显卡信息")).to_contain_text("限制读取")
    panel.keyboard.press("Escape")
    row.get_by_label("更多操作").click()
    panel.locator('[data-cmd="edit"]').click()
    panel.locator('button[aria-controls="profileFingerprint"]').click()
    expect(field).to_have_value("blocked")
    expect(location).to_have_value("blocked")
    expect(canvas).to_have_value("blocked")
    canvas.select_option("standard")
    expect(webgl).to_have_value("blocked")
    webgl.select_option("standard")
    field.select_option("standard")
    location.select_option("standard")
    panel.locator('button[aria-controls="profileHardware"]').click()
    expect(hardware).to_have_value("limited")
    hardware.select_option("standard")
    with panel.expect_response(lambda r: r.request.method == "PATCH" and "/profiles/" in r.url) as updated:
        panel.locator("#confirmProfile").click()
    assert updated.value.json()["data"]["hardware_reporting"] == "standard"
    assert updated.value.json()["data"]["geolocation"] == "standard"
    assert updated.value.json()["data"]["canvas_readback"] == "standard"
    assert updated.value.json()["data"]["webgl_debug_info"] == "standard"
    row.get_by_role("button", name="Media A").click()
    expect(panel.locator("#fingerprintPreview .kv").filter(has_text="地理位置")).to_contain_text("由网站请求授权")
    panel.keyboard.press("Escape")

    panel.locator("#createMenuBtn").click()
    panel.locator('[data-create="batch"]').click()
    panel.locator("#bPrefix").fill("Media batch")
    panel.locator("#bCount").fill("2")
    panel.locator("#bPreviewPlatform").select_option("Linux")
    panel.locator("#bPreviewArchitecture").select_option("arm64")
    panel.locator("#bPreviewPlatformVersion").fill("6.1")
    panel.locator("#bUserAgent").fill("Moltskin-Batch-QA/1.0")
    panel.locator("#bBrowserLanguage").select_option("en-GB")
    panel.locator("#bBrowserTimezone").select_option("Europe/London")
    panel.locator("#bBrowserWindowSize").select_option("1440x900")
    panel.locator("#bRendererLimit").select_option("2")
    panel.locator("#bHardwareReporting").select_option("limited")
    panel.locator("#bHeapLimit").select_option("256")
    panel.locator("#bMuteAudio").check()
    panel.locator("#bMediaCapture").select_option("blocked")
    panel.locator("#bGeolocation").select_option("blocked")
    panel.locator("#bCanvasReadback").select_option("blocked")
    panel.locator("#bWebglDebugInfo").select_option("blocked")
    panel.locator("#confirmBatch").click()
    for name in ("Media batch-1", "Media batch-2"):
        panel.get_by_role("button", name=name, exact=True).click()
        expect(panel.locator("#fingerprintPreview")).to_contain_text("Moltskin-Batch-QA/1.0")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("Linux · arm64 · 系统版本 6.1")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("en-GB")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("Europe/London")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("1440 × 900")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("2 个进程")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("256 MiB")
        expect(panel.locator("#fingerprintPreview")).to_contain_text("最多 4 个逻辑处理器、4 GiB")
        expect(panel.locator("#fingerprintPreview .kv").filter(has_text="静音播放")).to_contain_text("开启")
        expect(panel.locator("#fingerprintPreview .kv").filter(has_text="摄像头和麦克风")).to_contain_text("始终阻止")
        expect(panel.locator("#fingerprintPreview .kv").filter(has_text="地理位置")).to_contain_text("始终阻止")
        expect(panel.locator("#fingerprintPreview .kv").filter(has_text="Canvas 像素读取")).to_contain_text("限制读取")
        expect(panel.locator("#fingerprintPreview .kv").filter(has_text="WebGL 显卡信息")).to_contain_text("限制读取")
        panel.keyboard.press("Escape")


def test_chromium_fingerprint_choices_saved_by_window_and_locked_while_running(panel):
    from moltskin.services.core import db

    panel.set_viewport_size({"width": 390, "height": 844})
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("东京窗口")
    panel.locator('button[aria-controls="profileBrowser"]').click()
    settings_tab = panel.locator('button[aria-controls="profileFingerprint"]')
    expect(settings_tab).to_be_visible()
    settings_tab.click()
    language = panel.get_by_label("网站首选语言", exact=True).filter(visible=True)
    timezone = panel.locator("#fBrowserTimezone")
    size = panel.locator("#fBrowserWindowSize")
    expect(language).to_have_value("")
    expect(timezone).to_have_value("")
    expect(size).to_have_value("")
    language.select_option("ja-JP")
    timezone.select_option("Asia/Tokyo")
    size.select_option("1280x800")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as created:
        panel.locator("#confirmProfile").click()
    profile_id = created.value.json()["data"]["id"]
    panel.get_by_role("button", name="东京窗口", exact=True).click()
    detail = panel.locator("#fingerprintPreview")
    for text in ("ja-JP", "Asia/Tokyo", "1280 × 800"):
        expect(detail).to_contain_text(text)
    panel.get_by_role("button", name="编辑指纹设置").click()
    expect(panel.locator("#profileFingerprint")).to_have_attribute("open", "")
    expect(language).to_have_value("ja-JP")
    expect(timezone).to_have_value("Asia/Tokyo")
    expect(size).to_have_value("1280x800")
    language.select_option("")
    with panel.expect_response(lambda r: r.request.method == "PATCH" and r.url.endswith(profile_id)) as updated:
        panel.locator("#confirmProfile").click()
    assert updated.value.json()["data"]["browser_language"] == ""

    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (profile_id,))
    panel.reload()
    panel.get_by_role("button", name="东京窗口", exact=True).click()
    expect(detail).to_contain_text("浏览器默认")
    expect(detail).to_contain_text("Asia/Tokyo")
    panel.get_by_role("button", name="查看指纹设置").click()
    expect(language).to_be_disabled()
    expect(timezone).to_be_disabled()
    expect(size).to_be_disabled()
    for control in ("fHardwareReporting", "fCanvasReadback", "fWebglDebugInfo", "fChromiumVersion", "fRendererLimit", "fHeapLimit", "fMuteAudio", "fUserAgent", "fResetUserAgent",
                    "fPreviewPlatform", "fPreviewPlatformVersion", "fPreviewArchitecture", "fResetPlatformPreview"):
        expect(panel.locator("#" + control)).to_be_disabled()
    expect(panel.locator("#fRegionHint")).to_contain_text("关闭此窗口后")


def test_chromium_build_pin_and_resource_controls(panel):
    page = panel
    page.set_viewport_size({"width": 320, "height": 720})
    page.locator("#windowEmptyCreate").click()
    page.locator("#fName").fill("Pinned window")
    page.locator('button[aria-controls="profileBrowser"]').click()
    pin = page.get_by_label("启动内核版本", exact=True).filter(visible=True)
    version = probe(default_binary())[1]
    expect(pin).to_have_value("")
    pin.select_option(version)
    expect(page.locator("#fHostOs")).not_to_have_text("未提供")
    expect(page.locator("#fHostArch")).not_to_be_empty()
    page.locator('button[aria-controls="profileHardware"]').click()
    assert page.locator(".editor-nav").evaluate("nav => nav.scrollWidth <= nav.clientWidth")
    page.locator("#fRendererLimit").select_option("4")
    page.locator("#fHeapLimit").select_option("512")
    expect(page.locator("#fHardwareSummary")).to_have_text("4 个进程 · 512 MiB")
    link = page.locator("#profileHardware").get_by_role("link", name="查看当前浏览器实测值")
    expect(link).to_have_attribute("href", "/runtime.html")
    page.locator('button[aria-controls="profileStartup"]').click()
    page.locator("#fMuteAudio").check()
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as created:
        page.locator("#confirmProfile").click()
    profile = created.value.json()["data"]
    assert (profile["chromium_version"], profile["chromium_renderer_limit"],
            profile["chromium_js_heap_mb"], profile["chromium_mute_audio"]) == (version, 4, 512, True)
    page.get_by_role("button", name="Pinned window", exact=True).click()
    preview = page.locator("#fingerprintPreview")
    for rendered in (version, "4 个进程", "512 MiB"):
        expect(preview).to_contain_text(rendered)
    page.get_by_role("button", name="编辑指纹设置").click()
    page.locator('button[aria-controls="profileBrowser"]').click()
    expect(pin).to_have_value(version)
    pin.select_option("")
    page.locator('button[aria-controls="profileHardware"]').click()
    expect(page.locator("#fHeapLimit")).to_have_value("512")
    page.locator("#fHeapLimit").select_option("0")
    with page.expect_response(lambda r: r.request.method == "PATCH") as edited:
        page.locator("#confirmProfile").click()
    saved = edited.value.json()["data"]
    assert (saved["chromium_version"], saved["chromium_js_heap_mb"], saved["chromium_renderer_limit"]) == ("", 0, 4)


def test_only_installed_build_enables_its_own_permissions(panel):
    version = "150.0.2.3"
    older_version = "149.0.1.0"
    panel.route("**/api/v1/engine", lambda route: route.fulfill(json={"data": {
        "browsers": [], "chromium": {
            "version": None, "available": True, "installed_versions": [
                {"version": version, "supports_media_capture_policy": True, "supports_geolocation_policy": False,
                 "supports_canvas_readback_policy": True, "supports_webgl_debug_info_policy": True,
                 "supports_hardware_reporting_policy": True},
                {"version": older_version, "supports_webgl_debug_info_policy": True}],
            "supports_media_capture_policy": False, "supports_geolocation_policy": False,
            "supports_canvas_readback_policy": False, "supports_webgl_debug_info_policy": False,
        },
    }}))
    panel.goto("http://panel.test/?build-catalog#/windows/new/chromium/browser")
    expect(panel.locator("#profileBrowser")).to_have_attribute("open", "")
    expect(panel.locator("#fUserAgent")).to_be_disabled()
    for field in ("PreviewPlatform", "PreviewArchitecture", "PreviewPlatformVersion", "RunPlatformPreview"):
        expect(panel.locator("#f" + field)).to_be_disabled()
    expect(panel.locator("#fPreviewAvailability")).to_contain_text("当前服务版本")
    expect(panel.locator("#fUserAgentHint")).to_contain_text("当前服务版本")
    hint = panel.locator("#fChromiumVersionHint")
    expect(hint).to_contain_text("缺少默认内核")
    panel.locator("#fChromiumVersion").select_option(version)
    expect(hint).to_contain_text("2 个版本")
    panel.locator('button[aria-controls="profileHardware"]').click()
    hardware = panel.locator("#fHardwareReporting")
    hardware.select_option("limited")
    panel.locator('button[aria-controls="profileFingerprint"]').click()
    expect(panel.locator('#fMediaCapture option[value="blocked"]')).to_be_enabled()
    expect(panel.locator('#fGeolocation option[value="blocked"]')).to_be_disabled()
    webgl = panel.locator("#fWebglDebugInfo")
    canvas = panel.locator("#fCanvasReadback")
    canvas.select_option("blocked")
    webgl.select_option("blocked")
    panel.locator('button[aria-controls="profileBrowser"]').click()
    panel.locator("#fChromiumVersion").select_option(older_version)
    expect(canvas.locator('option[value="blocked"]')).to_be_disabled()
    expect(webgl.locator('option[value="blocked"]')).to_be_enabled()
    expect(hardware.locator('option[value="limited"]')).to_be_disabled()
    panel.locator("#fChromiumVersion").select_option("")
    expect(panel.locator('#fMediaCapture option[value="blocked"]')).to_be_disabled()
    expect(canvas.locator('option[value="blocked"]')).to_be_disabled()
    expect(webgl.locator('option[value="blocked"]')).to_be_disabled()
    panel.locator('button[aria-controls="profileBasics"]').click()
    panel.locator("#fName").fill("GPU permissions")
    panel.locator("#confirmProfile").click()
    expect(hardware).to_be_focused()
    expect(hardware).to_have_value("limited")
    expect(panel.locator("#fHardwareReportingHint")).to_contain_text("不支持")
    hardware.select_option("standard")
    panel.locator("#confirmProfile").click()
    expect(canvas).to_be_focused()
    expect(canvas).to_have_value("blocked")
    expect(panel.locator("#fCanvasHint")).to_contain_text("不支持")
    canvas.select_option("standard")
    panel.locator("#confirmProfile").click()
    expect(webgl).to_be_focused()
    expect(webgl).to_have_value("blocked")
    expect(panel.locator("#fWebglHint")).to_contain_text("不支持")
    webgl.select_option("standard")
    panel.locator('button[aria-controls="profileStartup"]').click()
    expect(panel.locator("#fDashboardHint")).to_have_text("此启动方式默认打开空白页。")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as saved:
        panel.locator("#confirmProfile").click()
    assert saved.value.status == 201
    assert saved.value.json()["data"]["canvas_readback"] == "standard"
    assert saved.value.json()["data"]["webgl_debug_info"] == "standard"
    panel.goto("http://panel.test/?build-catalog#/windows/new/chromium/hardware")
    expect(panel.locator("#profileHardware")).to_have_attribute("open", "")


def test_local_platform_preview_measures_draft_and_restores_saved_choices(panel):
    panel.set_viewport_size({"width": 320, "height": 720})
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("Platform QA")
    browser_tab = panel.locator('button[aria-controls="profileBrowser"]')
    browser_tab.click()
    fields = panel.locator("#fPlatformPreview")
    expect(fields).to_contain_text("常规网页沿用“指纹设置”中的运行平台或本机默认值")
    assert fields.evaluate("el => el.scrollWidth <= el.clientWidth")
    platform = fields.get_by_label("测试系统", exact=True)
    arch = fields.get_by_label("测试处理器架构")
    version = fields.get_by_label("预览系统版本（可选）")
    run = fields.get_by_role("button", name="运行本地预览")
    result = fields.get_by_role("status", include_hidden=True)
    pin = probe(default_binary())[1]
    panel.locator("#fChromiumVersion").select_option(pin)
    platform.select_option("Windows")
    arch.select_option("x86_64")
    for invalid in ("15..1", "６", "1.2.3.4", "123456"):
        version.fill(invalid)
        expect(run).to_be_disabled()
        expect(panel.locator("#fPreviewVersionError")).to_be_visible()
    panel.locator('button[aria-controls="profileStartup"]').click()
    panel.locator("#confirmProfile").click()
    expect(version).to_be_focused()
    version.fill("15.4.1")
    settings = {"preview_platform": "Windows", "preview_architecture": "x86_64", "preview_platform_version": "15.4.1"}
    with panel.expect_response("**/chromium/platform-preview") as measured:
        run.click()
    assert measured.value.request.post_data_json == {**settings, "chromium_version": pin}
    assert measured.value.ok
    expect(result).to_contain_text("系统 Windows · 系统版本 15.4.1 · 架构 x86 · 位数 64")
    version.fill("")
    run.click()
    expect(result).to_contain_text("系统 Windows · 系统版本 浏览器未提供 · 架构 x86 · 位数 64")
    version.fill("15.4.1")
    arch.select_option("")
    expect(result).to_be_empty()
    expect(platform).to_have_value("Windows")
    expect(version).to_have_value("15.4.1")
    arch.select_option("x86_64")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as created:
        panel.locator("#confirmProfile").click()
    profile = created.value.json()["data"]
    assert {k: profile[k] for k in settings} == settings
    panel.get_by_role("button", name="Platform QA", exact=True).click()
    expect(panel.locator("#fingerprintPreview")).to_contain_text("Windows · x86_64 · 系统版本 15.4.1")
    panel.get_by_role("button", name="编辑指纹设置").click()
    browser_tab.click()
    expect(platform).to_have_value("Windows")
    expect(arch).to_have_value("x86_64")
    expect(version).to_have_value("15.4.1")
    expect(result).to_be_empty()
    fields.get_by_role("button", name="重置预览设置").click()
    for field in (platform, arch, version):
        expect(field).to_have_value("")
    with panel.expect_response(lambda r: r.request.method == "PATCH") as updated:
        panel.locator("#confirmProfile").click()
    assert all(updated.value.json()["data"][key] == "" for key in settings)


def test_local_preview_ignores_superseded_requests_and_shows_inline_failures(panel):
    panel.goto("http://panel.test/#/windows/new/chromium/browser")
    endpoint = "**/chromium/platform-preview"
    pending = []
    panel.route(endpoint, lambda route: pending.append(route))
    run = panel.locator("#fRunPlatformPreview")
    result = panel.locator("#fPlatformPreviewResult")
    with panel.expect_request(endpoint):
        run.click()
    expect(run).to_be_disabled()
    expect(result).to_contain_text("正在读取")
    panel.locator("#fPreviewArchitecture").select_option("arm64")
    pending.pop().fulfill(json={"data": {"platform": "过期", "architecture": "x86", "bitness": "64", "platform_version": ""}})
    expect(result).to_be_empty()
    expect(run).to_be_enabled()
    panel.route(endpoint, lambda route: route.fulfill(status=503, json={"error": {"message": "测试内核不可用"}}))
    run.click()
    expect(result).to_contain_text("本地预览失败：测试内核不可用")
    panel.locator("#fResetPlatformPreview").click()
    expect(result).to_be_empty()


def test_chromium_startup_page_distinguishes_workbench_and_manager(panel):
    panel.goto("http://panel.test/#/windows/new/chromium/browser")
    panel.locator('button[aria-controls="profileStartup"]').click()
    startup = panel.locator("#fStartupPage")
    hint = panel.locator("#fDashboardHint")
    expect(startup).to_have_value("default")
    expect(hint).to_contain_text("首个标签页显示当前环境的工作台")
    panel.locator("#fHeadless").select_option("1")
    expect(hint).to_contain_text("空白页")
    startup.select_option(label="管理首页（全部环境）")
    expect(startup).to_have_value("dashboard")
    expect(hint).to_be_hidden()
    startup.select_option(label="空白页")
    expect(startup).to_have_value("blank")
    panel.keyboard.press("Escape")
    panel.locator("#createMenuBtn").click()
    panel.locator('[data-create="batch"]').click()
    expect(panel.locator("#bDashboardHint")).to_contain_text("当前环境的工作台")
    panel.locator("#bHeadless").select_option("1")
    expect(panel.locator("#bDashboardHint")).to_contain_text("空白页")
    panel.keyboard.press("Escape")
    panel.get_by_role("link", name="设置", exact=True).click()
    expect(panel.locator("#sManagerHint")).to_contain_text("无头 Chromium 打开空白页")


def test_chromium_manual_ua_validation_save_and_reset(panel):
    ua = panel.locator("#fUserAgent")
    reset = panel.locator("#fResetUserAgent")
    error = panel.locator("#fUserAgentError")
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("UA test window")
    browser_tab = panel.locator('button[aria-controls="profileBrowser"]')
    browser_tab.click()
    expect(ua).to_have_value("")
    expect(reset).to_be_disabled()
    for value, feedback in [("test\nheader", "单行"), ("UA 尾", "ASCII"), (" UA/1", "首尾空格"), ("A" * 513, "512")]:
        ua.fill(value)
        expect(error).to_contain_text(feedback)
    panel.locator('button[aria-controls="profileStartup"]').click()
    panel.locator("#confirmProfile").click()
    expect(ua).to_be_focused()
    custom = "Moltskin-Test/1.0 (<lab> & local)"
    ua.fill(custom)
    expect(error).to_be_hidden()
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as created:
        panel.locator("#confirmProfile").click()
    assert created.value.json()["data"]["chromium_user_agent"] == custom
    panel.get_by_role("button", name="UA test window").click()
    preview = panel.locator("#fingerprintPreview")
    expect(preview).to_contain_text(custom)
    expect(preview.locator("lab")).to_have_count(0)
    panel.get_by_role("button", name="编辑指纹设置").click()
    browser_tab.click()
    expect(ua).to_have_value(custom)
    reset.click()
    expect(ua).to_be_focused()
    expect(ua).to_have_value("")
    expect(reset).to_be_disabled()
    with panel.expect_response(lambda r: r.request.method == "PATCH") as updated:
        panel.locator("#confirmProfile").click()
    assert updated.value.json()["data"]["chromium_user_agent"] == ""
    panel.get_by_role("button", name="UA test window").click()
    expect(preview.locator(".kv").filter(has_text="User-Agent")).to_contain_text("跟随内核默认")


def test_one_click_random_chromium_fingerprint_button_populates_modal_and_saves(panel):
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("一键随机画像窗口")
    btn = panel.locator("#previewPreset")
    expect(btn).to_be_visible()
    expect(btn).to_contain_text("一键随机生成指纹配置")
    btn.click()
    expect(btn).to_contain_text("换一套指纹配置")
    expect(panel.locator("#fPresetInfo")).to_be_visible()
    expect(panel.locator("#fPresetInfo")).to_contain_text("显卡渲染")
    expect(panel.locator("#fPresetInfo")).to_contain_text("运行平台")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as created:
        panel.locator("#confirmProfile").click()
    profile = created.value.json()["data"]
    assert profile["engine"] == "chromium"
    assert profile["chromium_user_agent"]
    assert profile["chromium_platform"]
    assert profile["chromium_screen"]
    assert profile["chromium_webgl"]
    assert profile["fingerprint_preview"]["user_agent"] == profile["chromium_user_agent"]


def test_hubstudio_file_import_targets_selected_chromium_window(panel):
    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("运营环境甲")
    panel.locator("#confirmProfile").click()
    panel.get_by_role("button", name="运营环境甲", exact=True).click()
    panel.locator("#cookieImportBtn").click()
    expect(panel.locator("#cookieTarget")).to_contain_text("运营环境甲")
    panel.locator("#cookieFile").set_input_files({
        "name": "environment-A.txt", "mimeType": "text/plain",
        "buffer": b'[{"Name":"sid","Value":"fixture-a","Domain":".example.test","Path":"/"}]',
    })
    panel.locator("#cookieMode").select_option("replace")
    panel.locator("#cookieImportOk").click()
    expect(panel.locator("#cookieMask")).not_to_be_visible()
    expect(panel.locator("#cookieSummary")).to_contain_text("共 1 条")

    panel.locator("#cookieImportBtn").click()
    panel.locator("#cookieMode").select_option("replace")
    panel.locator("#cookieText").fill("[{")
    with panel.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/cookies")) as response:
        panel.locator("#cookieImportOk").click()
    assert response.value.status == 422
    expect(panel.locator("#cookieMask")).to_be_visible()
    panel.keyboard.press("Escape")
    panel.locator("#cookieRefresh").click()
    expect(panel.locator("#cookieSummary")).to_contain_text("共 1 条")
    with panel.expect_response(lambda r: "/cookies/export?" in r.url) as export:
        with panel.expect_download() as download:
            panel.locator("#cookieExportJson").click()
    assert export.value.status == 200
    assert "filename*=UTF-8''" in export.value.headers["content-disposition"]
    assert download.value.suggested_filename == "cookies-运营环境甲.json"


def test_netscape_export_explains_scope_error_without_downloading(panel):
    import sqlite3
    from contextlib import closing
    from moltskin.services.core import config, cookies

    panel.locator("#windowEmptyCreate").click()
    panel.locator("#fName").fill("Scoped cookie export")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/profiles")) as created:
        panel.locator("#confirmProfile").click()
    profile_id = created.value.json()["data"]["id"]
    database = cookies.chromium_cookies_path(config.profile_directory(profile_id))
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.executescript(cookies.CHROMIUM_SCHEMA)
        conn.execute(
            "INSERT INTO cookies ("
            "creation_utc, host_key, top_frame_site_key, name, value, encrypted_value, "
            "path, expires_utc, is_secure, is_httponly, last_access_utc, has_expires, "
            "is_persistent, priority, samesite, source_scheme, source_port, "
            "last_update_utc, source_type, has_cross_site_ancestor"
            ") VALUES (1, 'example.test', 'https://example.test', 'scoped', 'fixture', X'', '/', 0, 1, 0, 1, 0, 0, 1, 0, 2, 443, 1, 1, 0)"
        )
    panel.get_by_role("button", name="Scoped cookie export", exact=True).click()
    downloads = []
    panel.on("download", lambda download: downloads.append(download))
    with panel.expect_response(lambda r: r.url.endswith("/cookies/export?format=netscape")) as response:
        panel.locator("#cookieExportNetscape").click()
    assert response.value.status == 422
    expect(panel.locator("#toast")).to_contain_text(response.value.json()["error"]["message"])
    assert not downloads


def test_proxy_import_txt_and_csv_previews_and_imports_valid_rows(panel, monkeypatch):
    from moltskin.services.core import db, proxy_checker

    monkeypatch.setattr(proxy_checker, "check_and_save", lambda _: pytest.fail("Importing must not contact proxies"))
    panel.locator('a[href="#/proxies"]').click()
    start = panel.locator("#bulkProxyBtn")
    file = panel.locator("#bulkProxyFile")
    preview = panel.locator("#bulkProxyPreview")
    confirm = panel.locator("#confirmBulkProxy")
    rows = panel.locator("#proxyRows tr")
    dialog = panel.locator("#bulkProxyMask")

    start.click()
    expect(file).to_be_attached()
    with panel.expect_file_chooser() as picker:
        dialog.get_by_role("button", name="选择文件").click()
    picker.value.set_files({
        "name": "endpoints.txt", "mimeType": "text/plain",
        "buffer": b"socks5://fixture-user:fixture-secret@127.0.0.1:18080\r\n"
                  b"socks5://127.0.0.1:18080\r\ninvalid-endpoint",
    })
    for summary in ("可导入 1 条", "重复 1 条", "无效 1 条"):
        expect(preview).to_contain_text(summary)
    expect(dialog).to_contain_text(re.compile(r"第\s*3\s*行"))
    expect(preview).not_to_contain_text("fixture-user")
    expect(preview).not_to_contain_text("fixture-secret")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/proxies/bulk")) as imported:
        confirm.click()
    assert imported.value.json()["data"]["created"] == 1
    expect(dialog).to_be_visible()
    expect(panel.locator("#bulkProxyResult")).to_contain_text("已导入 1 条代理，跳过 2 条")
    expect(confirm).to_be_disabled()
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("socks5://127.0.0.1:18080")

    panel.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    start.click()
    file.set_input_files({
        "name": "endpoints.csv", "mimeType": "text/csv",
        "buffer": b"protocol,host,port,username,password\r\n"
                  b"socks5,127.0.0.1,18080,,\r\n"
                  b'https,127.0.0.1,18443,another-user,"pass,with,comma"\r\n',
    })
    for summary in ("可导入 1 条", "重复 1 条", "无效 0 条"):
        expect(preview).to_contain_text(summary)
    expect(preview).not_to_contain_text("another-user")
    expect(preview).not_to_contain_text("pass,with,comma")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/proxies/bulk")) as imported:
        confirm.click()
    assert imported.value.json()["data"]["created"] == 1
    expect(dialog).not_to_be_visible()
    expect(rows).to_have_count(2)
    from moltskin.services.core.secret_store import decrypt, is_encrypted

    with db.session() as conn:
        saved = conn.execute("SELECT protocol, host, port, username, password FROM proxies ORDER BY port").fetchall()
    assert [tuple(row)[:4] for row in saved] == [
        ("socks5", "127.0.0.1", 18080, "fixture-user"),
        ("https", "127.0.0.1", 18443, "another-user"),
    ]
    assert [decrypt(row["password"]) for row in saved] == ["fixture-secret", "pass,with,comma"]
    assert all(is_encrypted(row["password"]) for row in saved)


def test_proxy_import_cancel_resets_file_text_and_preview(panel):
    panel.locator('a[href="#/proxies"]').click()
    start = panel.locator("#bulkProxyBtn")
    file = panel.locator("#bulkProxyFile")
    text = panel.locator("#bulkProxyText")
    preview = panel.locator("#bulkProxyPreview")
    confirm = panel.locator("#confirmBulkProxy")
    start.click()
    expect(file).to_be_attached()
    file.set_input_files({"name": "cancelled.txt", "mimeType": "text/plain", "buffer": b"127.0.0.1:18111"})
    expect(preview).to_contain_text("可导入 1 条")
    expect(confirm).to_be_enabled()
    panel.locator("#bulkProxyMask").get_by_role("button", name="取消").click()
    start.click()
    expect(file).to_have_value("")
    expect(text).to_have_value("")
    expect(preview).not_to_contain_text("18111")
    expect(confirm).to_be_disabled()
    text.fill("only-a-host")
    expect(panel.locator("#bulkProxyMask")).to_contain_text(re.compile(r"第\s*1\s*行"))
    expect(confirm).to_be_disabled()
    expect(panel.locator("#proxyRows tr")).to_have_count(0)


def test_proxy_import_corrects_only_the_selected_line_after_partial_import(panel):
    from moltskin.services.core import db

    panel.locator('a[href="#/proxies"]').click()
    panel.locator("#bulkProxyBtn").click()
    dialog = panel.locator("#bulkProxyMask")
    text = panel.locator("#bulkProxyText")
    confirm = panel.locator("#confirmBulkProxy")
    initial = "# 🦎 本地测试\n\n127.0.0.1:18111\nmissing-port\n# end"
    text.fill(initial)
    confirm.click()
    expect(panel.locator("#bulkProxyResult")).to_contain_text("已导入 1 条代理，跳过 1 条")
    expect(confirm).to_be_disabled()

    edit = dialog.get_by_role("button", name="修改第 4 行", exact=True)
    expect(edit).to_be_visible()
    edit.click()
    expect(text).to_be_focused()
    assert text.evaluate("el => el.value.slice(el.selectionStart, el.selectionEnd)") == "missing-port"
    panel.keyboard.insert_text("127.0.0.1:18112")
    expect(text).to_have_value(initial.replace("missing-port", "127.0.0.1:18112"))
    expect(panel.locator("#bulkProxyCounts")).to_contain_text("可导入 1 条")
    with panel.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/proxies/bulk")) as corrected:
        confirm.click()
    assert [item["port"] for item in corrected.value.request.post_data_json["proxies"]] == [18112]
    assert corrected.value.json()["data"]["created"] == 1
    expect(dialog).not_to_be_visible()
    with db.session() as conn:
        saved = conn.execute("SELECT host, port FROM proxies ORDER BY port").fetchall()
    assert [tuple(row) for row in saved] == [("127.0.0.1", 18111), ("127.0.0.1", 18112)]


def test_proxy_import_limits_and_unreadable_files_preserve_draft(panel):
    from moltskin.services.core import db

    panel.locator('a[href="#/proxies"]').click()
    panel.locator("#bulkProxyBtn").click()
    text = panel.locator("#bulkProxyText")
    file = panel.locator("#bulkProxyFile")
    confirm = panel.locator("#confirmBulkProxy")
    feedback = panel.locator("#bulkProxyResult")
    draft = "\n".join(f"127.0.0.1:{port}" for port in range(18000, 18500))
    text.fill(draft)
    expect(confirm).to_be_enabled()
    too_many = draft + "\n127.0.0.1:18500"
    text.fill(too_many)
    expect(panel.locator("#bulkProxyCounts")).to_contain_text("每次最多 500 条")
    expect(confirm).to_be_disabled()

    for name, data, reason in [
        ("too-large.txt", b"x" * (2 * 1024 * 1024 + 1), "超过 2 MiB"),
        ("not-utf8.csv", b"\xff\x80", "UTF-8"),
    ]:
        file.set_input_files({"name": name, "mimeType": "text/plain", "buffer": data})
        expect(feedback).to_contain_text(reason)
        expect(text).to_have_value(too_many)
        expect(confirm).to_be_disabled()
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM proxies").fetchone()[0] == 0


@pytest.fixture
def proxy_inventory(panel):
    from moltskin.services.core import db

    with db.session() as conn:
        conn.executemany(
            "INSERT INTO proxies(id,name,host,status,exit_ip,protocol,port,created_at,updated_at) "
            "VALUES (?,?,?,?,?,'http',8080,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
            [
                ("px_alpha", "Office A", "alpha.example.test", "ok", "192.0.2.10"),
                ("px_beta", "Office B", "beta.example.test", "slow", "192.0.2.11"),
                ("px_gamma", "Lab", "gamma.example.test", "failed", None),
                ("px_delta", "Spare", "delta.example.test", "unchecked", None),
            ],
        )
    panel.locator('a[href="#/proxies"]').click()
    panel.locator("#refreshProxies").click()
    expect(panel.locator("#proxyRows tr")).to_have_count(4)
    return panel


def test_workspace_header_images_decode_locally(panel):
    logo = panel.locator(".side .brand img")
    assert logo.evaluate("""async image => {
      await image.decode();
      return new URL(image.currentSrc).origin === location.origin && image.naturalWidth > 0;
    }""")

    panel.locator('a[href="#/proxies"]').click()
    hero = panel.locator("#page-proxies .proxy-hero-image")
    assert hero.evaluate("""async image => {
      await image.decode();
      return new URL(image.currentSrc).origin === location.origin && image.naturalWidth > 0;
    }""")


def test_proxy_inventory_combines_search_and_status_and_refreshes(proxy_inventory):
    from moltskin.services.core import db

    page = proxy_inventory
    search = page.locator("#proxySearch")
    status = page.locator("#proxyStatusFilter")
    rows = page.locator("#proxyRows tr")
    search.fill("office")
    expect(rows).to_have_count(2)
    status.select_option("slow")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("Office B")
    expect(page.locator("#proxyTotal")).to_have_text("4")
    expect(page.locator("#proxyAvailable")).to_have_text("2")
    expect(page.locator("#proxyFailed")).to_have_text("1")
    expect(page.locator("#proxyUnchecked")).to_have_text("1")

    search.fill("alpha.example")
    expect(rows).to_have_count(0)
    expect(page.locator("#proxyNoMatches")).to_be_visible()
    expect(page.locator("#proxyEmpty")).to_be_hidden()
    page.locator("#clearProxyFilters").click()
    expect(search).to_have_value("")
    expect(status).to_have_value("all")
    expect(rows).to_have_count(4)

    for query in ("ALPHA.EXAMPLE", "192.0.2.10"):
        search.fill(query)
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("Office A")
    status.select_option("ok")
    with db.session() as conn:
        conn.execute("UPDATE proxies SET status='failed' WHERE id='px_alpha'")
    page.locator("#refreshProxies").click()
    expect(page.locator("#proxyNoMatches")).to_be_visible()
    expect(search).to_have_value("192.0.2.10")
    expect(status).to_have_value("ok")
    expect(page.locator("#proxyFailed")).to_have_text("2")


def test_proxy_inventory_mobile_address_and_actions_fit(proxy_inventory):
    page = proxy_inventory
    page.set_viewport_size({"width": 390, "height": 844})
    row = page.locator("#proxyRows tr").filter(has_text="Office A")
    endpoint = row.get_by_text("http://alpha.example.test:8080", exact=True)
    check = row.get_by_role("button", name=re.compile("检测"))
    delete = row.get_by_role("button", name=re.compile("删除"))
    row.scroll_into_view_if_needed()
    for element in (endpoint, check, delete):
        expect(element).to_be_visible()
        box = element.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    delete.click()
    expect(page.locator("#confirmMask")).to_contain_text("Office A")
    page.keyboard.press("Escape")
    expect(row).to_be_visible()


def test_sales_inbox_isolates_drafts_delayed_ai_and_outreach(panel):
    from moltskin.services.core import sales_ops

    first, second = [sales_ops.create_lead({
        "name": name, "stage": "chatting", "last_message_snippet": "Question", "intent_tier": tier,
    }) for name, tier in [("Buyer A", "S"), ("Buyer B", "A")]]
    for name in ("Prospect C", "Prospect D"):
        sales_ops.create_lead({"name": name, "stage": "to_contact"})

    panel.set_viewport_size({"width": 1600, "height": 900})
    panel.evaluate("go('sales-hub')")
    expect(panel.locator("#scCustomerName")).to_have_text(first["name"])
    panel.fill("#scComposer", "Only A")
    panel.fill("#recLogInput", "Note A")
    panel.locator(f'[data-chat-select="{second["id"]}"]').click()
    expect(panel.locator("#scCustomerName")).to_have_text(second["name"])
    expect(panel.locator("#scComposer")).to_have_value("")
    expect(panel.locator("#recLogInput")).to_have_value("")

    pending = []
    panel.route("**/reply-options", lambda route: pending.append(route))
    with panel.expect_request("**/reply-options"):
        panel.click("#scGenOptionsBtn")
    panel.locator(f'[data-chat-select="{first["id"]}"]').click()
    expect(panel.locator("#scCustomerName")).to_have_text(first["name"])
    with panel.expect_response("**/reply-options"):
        pending.pop().fulfill(json={"data": {"options": [{"text": "Only B", "style": "test"}]}})
    expect(panel.locator("#scComposer")).to_have_value("Only A")
    expect(panel.locator("#recLogInput")).to_have_value("Note A")
    expect(panel.locator("#scAiOptionsBox")).to_be_hidden()

    panel.fill("#salesSearchInput", "Buyer A")
    expect(panel.locator("[data-chat-select]")).to_have_count(1)
    panel.click("#salesTabOutreachBtn")
    expect(panel.locator("#oqProgressText")).to_contain_text("1 / 2")
    panel.fill("#oqMessageBox", "Draft for first prospect")
    panel.click("#oqNextBtn")
    expect(panel.locator("#oqMessageBox")).to_have_value("")
    panel.click("#oqPrevBtn")
    expect(panel.locator("#oqMessageBox")).to_have_value("Draft for first prospect")
    panel.click("#salesTabChatBtn")
    panel.fill("#salesSearchInput", "No match")
    expect(panel.locator("[data-reset]")).to_be_visible()
    panel.locator("[data-reset]").click()
    expect(panel.locator("#scComposer")).to_have_value("Only A")


def test_sales_empty_workspace_returns_from_browser_without_losing_intake(panel):
    panel.set_viewport_size({"width": 1600, "height": 900})
    panel.wait_for_function("!state.loading && !dashboardLoading")
    panel.evaluate("""() => {
        state.profiles = Array.from({length: 22}, (_, i) => ({
          id: 'window-' + i, name: 'International sales team '.repeat(5) + i, status: 'stopped'
        }));
        go('sales-hub');
    }""")
    paste = panel.locator("#scPaste")
    paste.fill("Unfinished inquiry")
    rows = panel.locator("[data-quick-win]")
    expect(rows).to_have_count(22)
    assert rows.evaluate_all("""rows => rows.every(row => {
        const name = row.querySelector('.ellipsis');
        const label = row.querySelector('.muted');
        const range = document.createRange();
        range.selectNodeContents(label);
        return name.scrollWidth > name.clientWidth && range.getClientRects().length === 1
          && label.scrollWidth <= label.clientWidth && row.scrollWidth <= row.clientWidth;
    })""")
    button = panel.locator("#scFreeWindow")
    button.click()
    expect(button).to_have_accessible_name("快速录入")
    expect(panel.locator("#scBrowser")).to_be_visible()
    button.click()
    expect(paste).to_be_visible()
    expect(paste).to_have_value("Unfinished inquiry")
    expect(button).to_have_accessible_name("浏览器窗口")

    panel.set_viewport_size({"width": 390, "height": 844})
    button.click()
    panel.click("#scListBtn")
    panel.click("#salesTabChatBtn")
    expect(paste).to_be_visible()
    expect(panel.locator("#scListBtn")).to_have_attribute("aria-expanded", "false")
    expect(paste).to_have_value("Unfinished inquiry")


def test_sales_drawer_backdrop_only_for_overlay(panel):
    from moltskin.services.core import sales_ops

    sales_ops.create_lead({"name": "Buyer"})
    panel.set_viewport_size({"width": 1800, "height": 900})
    panel.evaluate("go('sales-hub')")
    toggle = panel.locator("#scToggleDrawerBtn")
    drawer = panel.locator("#salesRightCard")
    backdrop = panel.locator("#scDrawerBackdrop")
    toggle.click()
    expect(drawer).to_be_visible()
    expect(backdrop).to_be_hidden()
    panel.set_viewport_size({"width": 1100, "height": 850})
    expect(backdrop).to_be_visible()
    expect(drawer).to_have_css("position", "absolute")
    assert backdrop.evaluate("""el => {
      const rect = el.getBoundingClientRect();
      const color = getComputedStyle(el).backgroundColor;
      return color.startsWith("rgba(") && color !== "rgba(0, 0, 0, 0)"
        && document.elementFromPoint(rect.x + 15, rect.y + 60) === el;
    }""")
    backdrop.click(position={"x": 15, "y": 60})
    expect(drawer).to_be_hidden()
    expect(toggle).to_be_focused()
    toggle.click()
    expect(panel.locator("#scCloseDrawerBtn")).to_be_focused()
    panel.keyboard.press("Escape")
    expect(backdrop).to_be_hidden()
    expect(toggle).to_be_focused()


def test_sales_outreach_navigation_requires_two_prospects(panel):
    from moltskin.services.core import sales_ops

    sales_ops.create_lead({"name": "Only", "stage": "to_contact"})
    panel.evaluate("go('sales-hub')")
    expect(panel.locator("#salesBadgeOutreach")).to_have_text("1")
    panel.click("#salesTabOutreachBtn")
    prev, following = panel.locator("#oqPrevBtn"), panel.locator("#oqNextBtn")
    expect(panel.locator("#oqProgressText")).to_contain_text("1 / 1")
    expect(prev).to_be_disabled()
    expect(following).to_be_disabled()

    second = sales_ops.create_lead({"name": "Second", "stage": "to_contact"})
    panel.evaluate("loadSalesHub()")
    expect(prev).to_be_enabled()
    expect(following).to_be_enabled()
    following.click()
    expect(panel.locator("#oqName")).to_have_text("Second")
    sales_ops.delete_lead(second["id"])
    panel.evaluate("loadSalesHub()")
    expect(panel.locator("#oqName")).to_have_text("Only")
    expect(prev).to_be_disabled()
    expect(following).to_be_disabled()


def test_sales_inbound_capture_and_compact_layout(panel):
    panel.set_viewport_size({"width": 390, "height": 844})
    panel.evaluate("go('sales-hub')")
    expect(panel.locator("#scPaste")).to_be_visible()
    panel.fill("#scPaste", "Lee - Buyer @ Pacific | lee@pacific.test")
    panel.check("#scPasteInquiry")
    panel.click("#scParsePaste")
    expect(panel.locator("#slEmail")).to_have_value("lee@pacific.test")
    expect(panel.locator("#slInbound")).to_be_checked()
    panel.fill("#slName", "New inquiry")
    panel.check("#slInbound")
    panel.fill("#slSnippet", "Sample cost?")
    panel.locator("#salesCreateForm [type=submit]").click()
    expect(panel.locator("#scCustomerName")).to_have_text("New inquiry")
    expect(panel.locator("#scRecordList")).to_contain_text("Sample cost?")
    expect(panel.locator("#srCntReply")).to_have_text("1")
    expect(panel.locator("#srCntIce")).to_have_text("0")
    expect(panel.locator("#scComposer")).to_be_in_viewport()
    panel.click("#scListBtn")
    expect(panel.locator("[data-chat-select]")).to_have_count(1)
    panel.locator("[data-chat-select]").click()
    panel.fill("#recLogInput", "Packaging details")
    panel.click("#recLogAddBtn")
    expect(panel.locator("#scRecordList")).to_contain_text("Packaging details")
    expect(panel.locator("#scRecordList")).to_contain_text("Sample cost?")
    expect(panel.locator("#srCntReply")).to_have_text("1")
    panel.fill("#scComposer", "Sample cost is $15.")
    panel.click("#scLogSentQuickBtn")
    expect(panel.locator("#srCntReply")).to_have_text("0")
    expect(panel.locator("#scComposer")).to_have_value("")
    expect(panel.locator("#scRecordList")).to_contain_text("Sample cost is $15.")


def test_sales_window_drafts_and_manual_reminder(panel):
    from moltskin.services.core import sales_ops

    panel.set_viewport_size({"width": 1600, "height": 900})
    lead = sales_ops.create_lead({"name": "Profile test", "stage": "to_contact"})
    profiles = panel.evaluate("""async () => {
        const ids = [];
        for (const name of ['A', 'B']) {
          const p = await api('/profiles', {method: 'POST', body: JSON.stringify({name})});
          ids.push(p.id);
        }
        await refresh({ silent: true });
        go('sales-hub');
        return ids;
    }""")
    expect(panel.locator("#scCustomerName")).to_have_text(lead["name"])
    panel.fill("#scComposer", "Unbound draft")
    panel.click("#scOpenChatBtn")
    panel.select_option("#scBindProfileSelect", profiles[0])
    expect(panel.locator("#scBinding")).to_contain_text("A")
    expect(panel.locator("#scComposer")).to_have_value("")
    panel.click("#scCloseDrawerBtn")
    panel.fill("#scComposer", "Bound draft")
    panel.click("#scDueShortcut")
    panel.fill("#scDueInput", "2035-05-14T11:20")
    with panel.expect_response(lambda r: r.request.method == "PATCH" and lead["id"] in r.url):
        panel.click("#scSaveDue")
    expect(panel.locator("#scDueShortcut time")).to_have_text("05-14 11:20")
    panel.click("#scCloseDrawerBtn")
    panel.click("#scBrowserBtn")
    panel.select_option("#scStageProfileSelect", profiles[1])
    expect(panel.locator("#scLeadContextBar")).to_be_hidden()
    expect(panel.locator("#scComposer")).to_have_value("")
    panel.fill("#scComposer", "Free draft B")
    panel.select_option("#scStageProfileSelect", profiles[0])
    expect(panel.locator("#scComposer")).to_have_value("")
    panel.select_option("#scStageProfileSelect", profiles[1])
    expect(panel.locator("#scComposer")).to_have_value("Free draft B")
    panel.locator("[data-chat-select]").click()
    expect(panel.locator("#scComposer")).to_have_value("Bound draft")
    panel.click("#scLogSentQuickBtn")
    expect(panel.locator("#scRecordList")).to_contain_text("Bound draft")
    expect(panel.locator("#scDueShortcut time")).to_have_text("05-14 11:20")

    # The refresh between opening a thread and streaming it must not connect a default tab.
    panel.route("**/open-chat", lambda route: route.fulfill(json={"data": {
        "profile_id": profiles[0], "profile_name": "A", "navigation": {"target_id": "thread-A"},
    }}))
    panel.route("**/live/session", lambda route: route.fulfill(
        status=409, json={"error": {"code": "offline", "message": "Offline fixture"}},
    ))
    panel.evaluate("""() => {
        refresh = async () => {
            for (const profile of state.profiles) profile.status = 'running';
            await loadSalesHub();
        };
    }""")
    with panel.expect_request("**/live/session") as request:
        panel.click("#scOpenChatBtn")
    assert request.value.post_data_json["target_id"] == "thread-A"


def test_dashboard_coalesces_idle_reads_and_rejects_stale_refreshes(panel):
    panel.wait_for_function("!state.loading && !dashboardLoading")
    result = panel.evaluate("""async () => {
        const profile = await api('/profiles', {method:'POST',body:JSON.stringify({name:'Old name'})});
        await refresh();
        const read = window.api;
        const calls = [];
        const first = document.querySelector('#rows tr');
        window.api = (...args) => { calls.push(args[0]); return read(...args); };
        await Promise.all([pollDashboard(), pollDashboard(), pollDashboard()]);
        const idle = {calls: calls.splice(0), preserved: first.isConnected};
        await read('/profiles/' + profile.id, {method:'PATCH', body:JSON.stringify({name:'After edit'})});
        await pollDashboard();
        const updated = state.profiles.find(p=>p.id===profile.id).name;
        let release;
        const barrier = new Promise(resolve => {release=resolve;});
        let order = 0;
        state.schedules = [{id:'previous',enabled:false}];
        window.api = async (path, ...args) => {
            if (path === '/schedules') throw new Error('Optional resource offline');
            if (!path.startsWith('/profiles?')) return read(path, ...args);
            const i = ++order;
            const data = await read(path);
            if (i === 1) await barrier;
            data.items.find(p=>p.id===profile.id).name = i === 1 ? 'stale' : 'latest';
            return data;
        };
        const older = refresh({silent:true});
        await refresh({silent:true});
        release(); await older;
        window.api = read;
        return {idle, updated, finalName:state.profiles.find(p=>p.id===profile.id).name,
                schedules:state.schedules[0].id};
    }""")
    profile_calls = [c for c in result["idle"]["calls"] if c.startswith("/profiles")]
    assert len(profile_calls) == 1 and "status_only=true" in profile_calls[0], result["idle"]["calls"]
    assert result["idle"]["preserved"] and result["updated"] == "After edit"
    assert result["finalName"] == "latest" and result["schedules"] == "previous"
    expect(panel.locator("#errorBanner")).to_be_hidden()


def test_snapshot_unicode_boundaries_in_form_fields(panel):
    from moltskin.services.core.cdp_common import _SNAPSHOT_JS
    from starlette.responses import JSONResponse

    page = panel.context.browser.new_page()
    try:
        page.set_content("<button></button><input><textarea></textarea><select><option>test</option></select>"
                         "<div role='textbox' contenteditable='true'></div><iframe></iframe>")
        page.evaluate("""() => {
            document.title = 'Sample' + String.fromCharCode(0xd83d);
            const text = n => '文'.repeat(n) + '😊 end';
            document.querySelector('button').textContent = text(119);
            document.querySelector('input').value = text(239);
            document.querySelector('textarea').value = text(1199);
            document.querySelector('option').value = text(119);
            document.querySelector('div').textContent = text(1199);
            document.querySelector('iframe').contentDocument.body.innerText = text(599);
        }""")
        script = (_SNAPSHOT_JS.replace("__MAX_ELEMENTS__", "30").replace("__INCLUDE_TEXT__", "true")
                  .replace("__VIEWPORT_ONLY__", "false")
                  .replace("__TEXT_OFFSET__", "0").replace("__REQUESTED_FIELDS__", "[]"))
        snap = json.loads(page.evaluate("() => JSON.stringify(" + script + ")"))
        JSONResponse({"data": snap})
        assert snap["title"] == "Sample\ufffd"
        fields = {el["tag"]: el for el in snap["elements"]}
        assert fields["button"]["label"] == "文" * 119
        assert fields["input"]["value"] == "文" * 239 + "…"
        assert fields["textarea"]["value"] == "文" * 1199 + "…"
        assert fields["select"]["value"] == "文" * 119
        assert fields["div"]["value"] == "文" * 1199 + "…"
        assert "😊" in snap["text"]
    finally:
        page.close()


def test_sales_window_summary_requires_review_and_tracks_exact_tab(panel, monkeypatch):
    from moltskin.services.core import cdp, db, sales_ops

    panel.set_viewport_size({"width": 1440, "height": 900})
    panel.wait_for_function("!state.loading && !dashboardLoading")
    pid = panel.evaluate("""async () => {
        const profile = await api('/profiles', {method:'POST', body:JSON.stringify({name:'Review'})});
        await refresh();
        return profile.id;
    }""")
    url = "https://example.test/inbox/a"
    lead = sales_ops.create_lead({"name": "Review customer", "profile_id": pid, "conversation_url": url})
    with db.session() as conn:
        conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
    monkeypatch.setattr(cdp, "snapshot", lambda directory, **kwargs: {
        "target_id": kwargs["target_id"], "url": url, "text": "Order history\nYou: sample quote",
    })
    panel.route("**/live/session", lambda route: route.fulfill(json={"data": {
        "target_id": "A", "ws_url": "ws://mock.test/preview", "url": url,
    }}))
    panel.evaluate("""() => {
        window.WebSocket = class {
            static OPEN=1;
            readyState=1;
            close(){this.readyState=3;}
            constructor(){
                window.previewSocket=this;
                setTimeout(()=>{
                    this.onopen?.();
                    const c=document.createElement("canvas");
                    c.toBlob(async blob=>{
                        const jpg=await blob.arrayBuffer();
                        const bytes=new Uint8Array(6+jpg.byteLength);
                        new DataView(bytes.buffer).setUint32(0,2,false);
                        bytes.set([123,125],4);bytes.set(new Uint8Array(jpg),6);
                        this.onmessage?.({data:bytes.buffer});
                    },"image/jpeg");
                }, 10);
            }
        };
        state.profiles[0].status="running";
        go("sales-hub");
    }""")
    expect(panel.locator("#scCustomerName")).to_have_text(lead["name"])
    panel.click("#scBrowserBtn")
    panel.click("#scSyncWindowBtn", timeout=5000)
    expect(panel.locator("#salesPreviewMask")).to_be_visible()
    expect(panel.locator("#scPreviewUrl")).to_have_text(url)
    assert not sales_ops.get_lead(lead["id"])["activities"]
    panel.evaluate("""previewSocket.onmessage({data:JSON.stringify({type:'meta',target_id:'B'})})""")
    expect(panel.locator("#salesPreviewMask")).to_be_hidden()
    assert not sales_ops.get_lead(lead["id"])["activities"]
    panel.evaluate("""previewSocket.onmessage({data:JSON.stringify({type:'meta',target_id:'A'})})""")
    panel.click("#scSyncWindowBtn")
    panel.fill("#scPreviewText", "Reviewed note")
    panel.click("#scPreviewSave")
    expect(panel.locator("#scRecordList")).to_contain_text("Reviewed note")
    saved = sales_ops.get_lead(lead["id"])
    assert not saved["needs_reply"] and saved["contact_count"] == 0 and saved["last_inbound_at"] == ""
    assert len(saved["activities"]) == 1
    assert saved["activities"][0]["direction"] == "internal"
    assert saved["activities"][0]["meta"]["target_id"] == "A"


def test_sales_csv_report_shows_unprocessed_rows(panel):
    panel.evaluate("go('sales-hub')")
    panel.locator("#salesCsvFileInput").set_input_files({
        "name": "test.csv", "mimeType": "text/csv",
        "buffer": ("name,contact_count\nOk,1\nInvalid,abc\n" + ",\n" * 2998 + "Left,2\n").encode(),
    })
    expect(panel.locator("#salesCsvReport")).to_be_visible()
    expect(panel.locator("#scCsvTotal")).to_have_text("3001")
    expect(panel.locator("#scCsvRemaining")).to_have_text("1")
    expect(panel.locator("#scCsvErrors")).to_have_text("1 (#3)")


def test_sales_lazy_views_refresh_and_pending_total(panel):
    from moltskin.services.core import sales_ops

    lead = sales_ops.create_lead({"name": "Jia", "email": "jia@example.test", "last_message_snippet": "Hello"})
    sales_ops.save_radar_candidates([{"name": f"Candidate {i}", "channel": "x"} for i in range(121)])
    requests = []
    panel.on("request", lambda req: requests.append(req.url.split("/sales-ops/")[1]) if "/sales-ops/" in req.url else None)
    panel.set_viewport_size({"width": 1600, "height": 900})
    panel.evaluate("go('sales-hub')")
    expect(panel.locator("#scCustomerName")).to_have_text(lead["name"])
    expect(panel.locator("#salesBadgeRadar")).to_have_text("121")
    assert set(requests) == {"overview?view=inbox", f"leads/{lead['id']}"}
    panel.fill("#scComposer", "Unsaved response")
    requests.clear()
    assert panel.evaluate("""async () => {
      const nodes = ["[data-chat-select]", "#scRecordList > *", "#scBindProfileSelect option"].map(
        s => document.querySelector(s));
      await loadSalesHub();
      return nodes.every(node => node?.isConnected);
    }""")
    assert requests == ["overview?view=inbox"]
    sales_ops.create_lead({"name": "Duplicate", "email": lead["email"]})
    panel.evaluate("loadSalesHub()")
    expect(panel.locator("#scConflictCard")).to_contain_text("Duplicate")
    assert requests[-1] == "overview?view=inbox"
    sales_ops.add_activity(lead["id"], kind="note", direction="internal", content="Updated elsewhere")
    panel.evaluate("loadSalesHub()")
    expect(panel.locator("#scRecordList")).to_contain_text("Updated elsewhere")
    expect(panel.locator("#scComposer")).to_have_value("Unsaved response")
    assert requests[-1] == f"leads/{lead['id']}"

    panel.click("#salesTabRadarBtn")
    expect(panel.locator("#radarCountHint")).to_have_text("120 / 121")
    expect(panel.locator("[data-radar-skip]")).to_have_count(120)
    assert requests[-1] == "overview?view=radar"
    panel.locator("[data-radar-skip]").first.click()
    expect(panel.locator("#salesBadgeRadar")).to_have_text("120")
    expect(panel.locator("#radarCountHint")).to_have_text("120")
    expect(panel.locator("[data-radar-skip]")).to_have_count(120)
    panel.click("#salesTabChatBtn")
    expect(panel.locator("#scComposer")).to_have_value("Unsaved response")
    panel.click("#salesIoMenu summary")
    panel.click("#salesImportScraperBtn")
    expect(panel.locator("#salesScraperMask")).to_be_visible()
    assert requests[-1] == "overview?view=import"


def test_i18n_dynamic_changes_stay_local_and_restore(panel):
    panel.wait_for_function("!state.loading && !dashboardLoading")
    panel.evaluate("MoltskinI18n.loadLang('en')")
    panel.evaluate("MoltskinI18n.setLang('en')")
    panel.evaluate("""() => {
      const walk = document.createTreeWalker.bind(document);
      window.fullScans = 0;
      document.createTreeWalker = (root, ...args) => {
        if (root === document.body) fullScans++;
        return walk(root, ...args);
      };
      const el = document.createElement('section');
      el.id = "dynamic-i18n";
      document.body.append(el);
      el.innerHTML = '<button title="添加">保存</button><span translate="no"></span><textarea></textarea><small>页</small>';
    }""")
    root = panel.locator("#dynamic-i18n")
    button = root.locator("button")
    expect(button).to_have_text("Save")
    expect(button).to_have_attribute("title", "Add")
    expect(root.locator("small")).to_have_text("")
    root.evaluate("""el => {
      el.querySelector("button").firstChild.data = "添加";
      el.querySelector("button").setAttribute("aria-label", "保存");
      el.querySelector("span").innerHTML = "<b>保存</b>";
      el.querySelector("textarea").textContent = "添加";
    }""")
    expect(button).to_have_text("Add")
    expect(button).to_have_attribute("aria-label", "Save")
    expect(root.locator("span")).to_have_text("保存")
    expect(root.locator("textarea")).to_have_value("添加")
    assert panel.evaluate("fullScans") == 0
    panel.evaluate("MoltskinI18n.setLang('ar')")
    expect(panel.locator("html")).to_have_attribute("dir", "rtl")
    panel.evaluate("MoltskinI18n.setLang('zh-CN')")
    expect(button).to_have_text("添加")
    expect(button).to_have_attribute("aria-label", "保存")
    expect(root.locator("small")).to_have_text("页")


def test_live_monitor_effect_is_separate_from_preview_and_input(panel):
    panel.wait_for_function("!state.loading && !dashboardLoading")
    panel.evaluate("""() => {
      liveViewState.profileId = "panel-test";
      window.sentEvents = [];
      liveViewState.ws = {readyState: 1, send: msg => sentEvents.push(msg)};
      document.getElementById("liveViewMask").showModal();
      const canvas = document.getElementById("liveViewCanvas");
      const context = canvas.getContext("2d");
      context.fillStyle = "#5874b2";
      context.fillRect(0, 0, canvas.width, canvas.height);
      window.originalPreview = canvas.toDataURL();
      window._syncLiveStageAiAura("panel-test", 5200);
    }""")
    panel.wait_for_function("""() => {
      const layer = document.querySelector("#liveStage > .ai-fluid-aura-canvas");
      return layer && layer.width && layer.height && layer.getContext("2d")
        .getImageData(0, 0, layer.width, layer.height).data.some(v => v !== 0);
    }""", timeout=5000)
    expect(panel.locator("#liveStage > .ai-fluid-aura-canvas")).to_have_css("pointer-events", "none")
    assert panel.evaluate("document.getElementById('liveViewCanvas').toDataURL() === originalPreview")
    assert panel.evaluate("sentEvents") == []
