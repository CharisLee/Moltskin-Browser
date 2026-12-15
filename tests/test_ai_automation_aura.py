"""Regression tests ensuring all browser automation/AI actions emit glow/aura signals."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import time

import pytest
from fastapi.testclient import TestClient

from moltskin.services.core import cdp, cdp_common, db, live_view, main, memory_governor
from moltskin.services.core.agent_tools import common as agent_common, page_tools
from moltskin.services.core.cdp_ops import input_ops, runner
from moltskin.services.core.security import get_token


@pytest.fixture
def api(data_dir):
    db.init_db()
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        yield client


def test_agent_monitor_browser_tools_cover_all_page_and_automation_tools():
    src = Path("web/js/agent-monitor.js").read_text(encoding="utf-8")
    m = re.search(r"const _AI_BROWSER_TOOLS\s*=\s*new Set\(\[(.*?)\]\);", src, re.S)
    assert m, "_AI_BROWSER_TOOLS set not found in web/js/agent-monitor.js"
    listed = set(re.findall(r'"([a-zA-Z0-9_]+)"', m.group(1)))

    expected = (set(page_tools.HANDLERS.keys()) - {"get_profile_totp"}) | {
        "launch_profile",
        "batch_launch_profiles",
        "batch_dispatch_windows",
        "compare_windows_snapshots",
        "warmup_profile",
        "run_browser_steps",
        "run_scrape",
        "read_verification_code",
    }
    missing = sorted(expected - listed)
    assert not missing, f"Browser automation tools missing from _AI_BROWSER_TOOLS: {missing}"


def test_cdp_runner_emits_activity_only_for_automation_ops(tmp_path):
    events: list[tuple[str, str]] = []

    def listener(pdir: str, op_name: str) -> None:
        if Path(pdir) == tmp_path:
            events.append((pdir, op_name))

    cdp_common.register_activity_listener(listener)
    try:
        class _FakeSession:
            def __init__(self, d: Path):
                self.profile_dir = d

        sess = _FakeSession(tmp_path)

        def scroll_op():
            if False:
                yield
            return "ok"

        def press_key_op():
            if False:
                yield
            return "ok"

        def list_pages_op():
            if False:
                yield
            return []

        def screenshot_op():
            if False:
                yield
            return {}

        assert runner.run_sync(sess, scroll_op()) == "ok"
        assert runner.run_sync(sess, list_pages_op()) == []
        assert runner.run_sync(sess, screenshot_op()) == {}
        assert asyncio.run(runner.run_async(sess, press_key_op())) == "ok"

        assert [op for _, op in events] == ["scroll_op", "press_key_op"]
    finally:
        if listener in cdp_common._activity_listeners:
            cdp_common._activity_listeners.remove(listener)


def test_fast_click_and_default_scroll_emit_cursor_events(tmp_path):
    cursors: list[tuple[float, float, bool]] = []

    def listener(pdir: str, x: float, y: float, vw: float, vh: float, pressed: bool) -> None:
        if Path(pdir) == tmp_path:
            cursors.append((x, y, pressed))

    cdp.register_cursor_listener(listener)
    try:
        class _FakeSession:
            def __init__(self, d: Path):
                self.profile_dir = d

            def attach_page(self, target_id="", activate=False):
                return ("sid_1", {"target_id": "t_1", "url": "https://example.com"})

            def eval_isolated(self, sid, expr, await_promise=True):
                if "innerWidth" in expr:
                    return {"w": 1280, "h": 800}
                return {"x": 0, "y": 240}

            def call(self, method, params=None, session_id=None):
                return {}

            def send_async(self, method, params=None, session_id=None):
                return None

        sess = _FakeSession(tmp_path)
        runner.run_sync(
            sess,
            input_ops.dispatch_click_op("sid_1", "t_1", 320.0, 180.0, humanized=False),
        )
        assert (320.0, 180.0, True) in cursors
        assert cursors[-1] == (320.0, 180.0, False)

        cursors.clear()
        runner.run_sync(sess, input_ops.scroll_op(delta_y=400.0, humanize_input=False))
        assert len(cursors) >= 1
        assert cursors[0][2] is False
    finally:
        if listener in cdp_common._cursor_listeners:
            cdp_common._cursor_listeners.remove(listener)


def test_live_relay_activity_broadcast_and_replay_flags():
    relay = live_view.LiveViewportRelay.__new__(live_view.LiveViewportRelay)
    relay._closed = False
    relay._frame_cond = __import__("threading").Condition()
    relay._clients_lock = __import__("threading").Lock()
    relay._ws_clients = set()
    relay._latest_frame = None
    relay._latest_jpeg = b""
    relay._last_cursor = ({"type": "cursor", "x": 10.0, "y": 20.0, "vw": 1280, "vh": 800, "pressed": False}, time.monotonic())
    relay._last_activity_event = None
    relay._viewport_w = 1280
    relay._viewport_h = 800
    relay._current_url = "https://example.com"
    relay._current_title = "Example"
    relay._last_activity = time.monotonic()
    relay.snapshot_state = lambda: {"url": "https://example.com", "title": "Example", "viewport": {"width": 1280, "height": 800}, "tabs": []}

    sent: list[dict] = []

    class _FakeClient:
        def send_json(self, payload):
            sent.append(payload)

        def close(self):
            pass

    c1 = _FakeClient()
    relay.broadcast_activity("scroll_op")
    relay.add_ws_client(c1)

    types = [m["type"] for m in sent]
    assert "meta" in types and "cursor" in types and "activity" in types
    cur_msg = next(m for m in sent if m["type"] == "cursor")
    assert cur_msg["replay"] is True
    act_msg = next(m for m in sent if m["type"] == "activity")
    assert act_msg["op"] == "scroll_op"
    assert 500 <= act_msg["hold_ms"] <= 4000

    # Immediate duplicate op is throttled; distinct op broadcasts right away
    sent.clear()
    relay.broadcast_activity("scroll_op")
    assert sent == []
    relay.broadcast_activity("click_op")
    assert sent == [{"type": "activity", "op": "click_op"}]


def test_automation_active_status_only_and_passive_exclusions(api):
    prof = api.post("/api/v1/profiles", json={"name": "Aura-Test-Win"}).json()["data"]
    pid = prof["id"]
    memory_governor.clear_agent_control(pid)
    try:
        assert memory_governor.is_automation_active(pid) is False
        # Passive actions must not mark automation active
        memory_governor.record_agent_control(pid, "cli", "status")
        memory_governor.record_agent_control(pid, "cli", "live/input")
        assert memory_governor.is_automation_active(pid) is False

        # Active action marks automation active
        memory_governor.record_agent_control(pid, "cli", "click")
        assert memory_governor.is_automation_active(pid) is True
        assert pid in memory_governor.active_automation_profile_ids()

        # Stopped profile must NOT appear in status_only automation_active_ids,
        # and status_only items must keep their exact lightweight 3 keys.
        res = api.get("/api/v1/profiles?status_only=true&q=Aura-Test-Win").json()["data"]
        assert res["items"] == [{k: prof[k] for k in ("id", "status", "updated_at")}]
        assert res["automation_active_ids"] == []

        # When running, automation_active_ids includes pid while items stay 3-key lightweight
        with db.session() as conn:
            conn.execute("UPDATE profiles SET status='running' WHERE id=?", (pid,))
        res_run = api.get("/api/v1/profiles?status_only=true&q=Aura-Test-Win").json()["data"]
        assert set(res_run["items"][0].keys()) == {"id", "status", "updated_at"}
        assert res_run["automation_active_ids"] == [pid]

        # run_scrape resolves profile by ID and by exact name
        assert agent_common._extract_target_profile_ids("run_scrape", {"profile": pid}) == [pid]
        assert agent_common._extract_target_profile_ids("run_scrape", {"profile": "Aura-Test-Win"}) == [pid]
        assert agent_common._extract_target_profile_ids("run_scrape", {"platform": "x", "action": "search"}) == []
    finally:
        memory_governor.clear_agent_control(pid)
