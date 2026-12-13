"""Exercise real collection decisions with simulated wall time and synthetic snapshots."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from moltskin.services.core.sales_ops import comment_sources as sources

POST = "https://www.tiktok.com/@demo/video/12345678"
SEARCH = "https://www.tiktok.com/search?q=demo"
AUTHOR = {"author": "Publisher", "text": "custom shoes"}
COMMENT = {"author": "Buyer", "text": "price?"}


@pytest.fixture
def reader(monkeypatch):
    clock = SimpleNamespace(now=0.0, events=[], calls=0)

    def advance(seconds):
        clock.now += seconds
        assert clock.now < 140, "reader never returned"

    def run(render, *, kind="post", scope="both", limit=1, stop_at=140, pace="standard"):
        def evaluate(path, script, *, target_id, isolated):
            assert target_id == "T" and isolated
            clock.calls += 1
            snap = {"url": url, "ready": True, **render(clock.now)}
            return {"target_id": target_id, "result": snap}

        monkeypatch.setattr(sources.cdp, "evaluate", evaluate)
        url = SEARCH if kind == "keyword" else POST
        spec = dict(kind=kind, channel="tiktok", url=url, profile_id="p", scope=scope, pace=pace)
        return sources._snapshot(None, "T", spec, limit, kind != "tab", lambda: clock.now >= stop_at)[0]

    monkeypatch.setattr(sources, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=advance))
    monkeypatch.setattr(sources, "random", SimpleNamespace(uniform=lambda a, b: (a + b) / 2))
    monkeypatch.setattr(sources, "_report", lambda **event: clock.events.append(event))
    clock.run = run
    return clock


@pytest.mark.parametrize("pace", ["fast", "standard", "careful"])
def test_document_and_late_comments_have_separate_waits(reader, pace):
    def render(t):
        if t < 7:
            return {"url": "about:blank"}
        if t < 15:
            return {"ready": False, "post_author": AUTHOR, "items": [{"author": "Wrong", "text": "loading"}]}
        return {"post_author": AUTHOR, "items": [COMMENT] if t >= 28 else []}

    rows = reader.run(render, pace=pace)
    assert [r["name"] for r in rows] == ["Publisher", "Buyer"]
    assert 28 <= reader.now < 31
    assert reader.events == [{"stage": "waiting_comments", "found": 1}, {"stage": "reading", "found": 2}]


def test_search_waits_for_second_batch_but_stops_at_cap(reader):
    def render(t):
        return {"links": [{"url": POST}, {"url": POST + "1" if t >= 5.5 else POST}]}

    rows = reader.run(render, kind="keyword", limit=2)
    assert [r["url"] for r in rows] == [POST, POST + "1"]
    assert 5.5 <= reader.now < 6.5


def test_busy_list_resets_idle_without_losing_first_comment(reader):
    def render(t):
        if t < 12:
            return {"busy": True, "items": [COMMENT]}
        return {"items": [{"author": "Buyer2", "text": "How much?"}]}

    rows = reader.run(render, limit=2, pace="fast")
    assert [r["name"] for r in rows] == ["Buyer", "Buyer2"]
    assert 12 <= reader.now < 13


def test_slow_second_comment_without_loading_indicator(reader):
    def render(t):
        return {"items": [COMMENT] if t < 5 else [COMMENT, {"author": "Next", "text": "Samples?"}]}

    rows = reader.run(render, limit=2, pace="fast")
    assert [r["name"] for r in rows] == ["Buyer", "Next"]
    assert 5 <= reader.now < 6


@pytest.mark.parametrize(("snapshot", "reason"), [
    ({"ready": False, "post_author": AUTHOR}, "目标页面加载超时"),
    ({"busy": True}, "评论区加载超时"),
    ({"empty": True}, "暂无评论"),
])
def test_bounded_loading_and_explicit_empty(reader, snapshot, reason):
    with pytest.raises(ValueError, match=reason):
        reader.run(lambda t: snapshot, scope="comments")
    if snapshot.get("empty"):
        assert reader.now < 2
    else:
        assert 24 < reader.now < 27


def test_partial_results_are_reported_and_pause_discards_incomplete_page(reader):
    def render(t):
        return {"post_author": AUTHOR, "busy": True}

    assert reader.run(render, stop_at=2) == []
    assert reader.now < 3
    rows = reader.run(render)
    assert [r["name"] for r in rows] == ["Publisher"]
    assert reader.events[-1]["partial_reason"] == "评论区等待超时"


def test_author_only_waits_for_author_and_skips_comment_delay(reader):
    rows = reader.run(lambda t: {"post_author": AUTHOR} if t >= 6 else {}, scope="authors")
    assert [r["name"] for r in rows] == ["Publisher"]
    assert 6 <= reader.now < 7


def test_empty_comments_do_not_cancel_delayed_publisher(reader):
    rows = reader.run(lambda t: {"post_author": AUTHOR if t > 4 else None, "empty": True})
    assert [r["name"] for r in rows] == ["Publisher"]
    assert 4 < reader.now < 5


def test_reload_timeout_preserves_already_seen_rows(reader):
    rows = reader.run(lambda t: {"post_author": AUTHOR} if not t else {"ready": False})
    assert [r["name"] for r in rows] == ["Publisher"]
    assert reader.events[-1] == {"partial_reason": "目标页面加载超时"}


def test_login_wall_does_not_erase_visible_author(reader):
    rows = reader.run(lambda t: {"post_author": AUTHOR, "comments_login_required": True})
    assert [r["name"] for r in rows] == ["Publisher"]
    assert reader.events[-1] == {"partial_reason": "查看评论需要登录"}
    assert not reader.now
    with pytest.raises(ValueError, match="尚未登录"):
        reader.run(lambda t: {"comments_login_required": True}, scope="comments")


def test_selected_tab_stays_a_single_read(reader):
    rows = reader.run(lambda t: {"items": [COMMENT], "busy": True}, kind="tab", limit=30)
    assert len(rows) == reader.calls == 1
    assert reader.now == 0


def test_transient_navigation_error_does_not_drop_the_post(reader):
    def render(t):
        if reader.calls == 2:
            raise sources.cdp.CDPError("CDP_ERROR", "Execution context destroyed")
        return {"post_author": AUTHOR, "items": [COMMENT] if reader.calls >= 3 else []}

    assert len(reader.run(render)) == 2
    assert reader.calls == 3


def test_initial_navigation_can_replace_multiple_execution_contexts(reader):
    def render(t):
        if t < 3:
            raise sources.cdp.CDPError("CDP_ERROR", "Execution context destroyed")
        return {"items": [COMMENT]}

    assert reader.run(render)[0]["name"] == "Buyer"
    assert 3 <= reader.now < 4
