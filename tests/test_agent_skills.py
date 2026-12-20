"""Agent skill catalog: index, load_skill tool, tool-name integrity, and scrape endpoint search."""

from __future__ import annotations

from moltskin.services.core import agent as side_agent
from moltskin.services.core import agent_skills, db


def _tool_names() -> set[str]:
    return {t["function"]["name"] for t in side_agent.AGENT_TOOLS}


def test_every_skill_is_well_formed_and_references_real_tools():
    skills = agent_skills.load_all()
    assert {"base-env", "social-ops", "ai-web", "ecommerce", "data-scrape", "memory"} <= set(skills)
    names = _tool_names()
    for s in skills.values():
        assert s.title and s.summary and s.body, s.name
        unknown = set(s.tools) - names
        assert not unknown, f"{s.name} references unknown tools: {unknown}"


def test_index_prompt_is_compact_and_lists_all_skills():
    text = agent_skills.index_prompt()
    for name in agent_skills.load_all():
        assert f"`{name}`" in text
    # index must stay small: it ships in every request
    assert len(text) < 1800


def test_load_skill_tool_returns_playbook_and_handles_unknown():
    res = side_agent.execute_agent_tool("load_skill", {"name": "data-scrape"})
    assert res["result"]["found"] is True
    assert "search_scrape_endpoints" in res["result"]["tools"]
    assert "红线" in res["result"]["playbook"]
    miss = side_agent.execute_agent_tool("load_skill", {"name": "nope"})
    assert miss["result"]["found"] is False and "data-scrape" in miss["result"]["error"]


def test_new_tools_are_registered_read_only_and_described():
    for name in ("load_skill", "search_scrape_endpoints", "run_scrape"):
        assert name in _tool_names()
        assert name in side_agent.READ_ONLY_TOOLS
        title, _detail, _prof = side_agent.describe_tool_call(name, {"name": "x", "platform": "hn", "action": "top"})
        assert title and title != name


def test_search_scrape_endpoints_filters_and_caps(data_dir):
    db.init_db()
    res = side_agent.execute_agent_tool("search_scrape_endpoints", {"platform": "tiktok", "limit": 5})["result"]
    assert res["shown"] == 5 and res["total_matched"] >= 30
    assert all(e["platform"] == "tiktok" for e in res["endpoints"])

    sub = side_agent.execute_agent_tool("search_scrape_endpoints", {"platform": "yt", "query": "rss"})["result"]
    assert {e["action"] for e in sub["endpoints"]} >= {"channel_rss", "playlist_rss"}
    assert all(e["route"] == "api" for e in sub["endpoints"])

    huge = side_agent.execute_agent_tool("search_scrape_endpoints", {"limit": 999})["result"]
    assert huge["shown"] == 15 and huge["total_matched"] >= 190


def test_run_scrape_compacts_result_and_reports_block(data_dir, monkeypatch):
    from moltskin.services.core import scraper_ops

    monkeypatch.setattr(
        scraper_ops,
        "execute_site_cli_action",
        lambda payload: {
            "platform": payload["platform"], "action": payload["action"], "mode": "fast_api", "elapsed_ms": 120,
            "count": 2, "markdown_preview": "x" * 5000,
            "items": [{"title": "t" * 400, "url": "https://e.com/1"}, {"title": "b", "url": "https://e.com/2"}],
        },
    )
    out = side_agent.execute_agent_tool("run_scrape", {"platform": "hn", "action": "top", "limit": 2})
    assert "markdown_preview" not in out["result"]
    assert len(out["result"]["items"][0]["title"]) == 160
    assert "采集完成" in out["summary"]

    monkeypatch.setattr(scraper_ops, "execute_site_cli_action", lambda p: {"login_required": True, "hint": "stop", "count": 0, "items": []})
    blocked = side_agent.execute_agent_tool("run_scrape", {"platform": "hn", "action": "top"})
    assert "已停止" in blocked["summary"]

    def boom(_):
        raise AssertionError("must not run for an unknown endpoint")

    monkeypatch.setattr(scraper_ops, "execute_site_cli_action", boom)
    bad = side_agent.execute_agent_tool("run_scrape", {"platform": "x", "action": "zzz"})
    assert bad["result"]["ok"] is False and "search_scrape_endpoints" in bad["result"]["next"]


def test_system_prompt_contains_skill_index(data_dir):
    db.init_db()
    msgs = side_agent.build_scoped_llm_messages(
        [{"role": "user", "content": "hi"}], pinned_profile_ids=[], touched_profile_ids=set()
    )
    assert msgs[0]["role"] == "system"
    assert "可用技能目录" in msgs[0]["content"] and "load_skill" in msgs[0]["content"]


def test_skill_files_hot_reload(tmp_path, monkeypatch):
    d = tmp_path / "skills"
    d.mkdir()
    (d / "demo.md").write_text("---\nname: demo\ntitle: D\nsummary: s\ntools: list_profiles\n---\nbody\n", encoding="utf-8")
    monkeypatch.setattr(agent_skills, "SKILLS_DIR", d)
    monkeypatch.setattr(agent_skills, "_CACHE", None)
    assert set(agent_skills.load_all()) == {"demo"}
    (d / "second.md").write_text("---\nname: second\ntitle: S\nsummary: s2\n---\nb2\n", encoding="utf-8")
    assert set(agent_skills.load_all()) == {"demo", "second"}


def test_workspace_hint_names_workspace_and_skill_and_single_window_rule():
    hint = agent_skills.workspace_hint("social")
    assert "社媒运营" in hint and "`social-ops`" in hint and "卡片" in hint and "数据采集" in hint
    scraper_hint = agent_skills.workspace_hint("scraper")
    assert "数据采集" in scraper_hint and "`data-scrape`" in scraper_hint
    assert agent_skills.workspace_hint("") == "" and agent_skills.workspace_hint("bogus") == ""


def test_system_prompt_includes_current_workspace(data_dir):
    db.init_db()
    msgs = side_agent.build_scoped_llm_messages(
        [{"role": "user", "content": "hi"}], pinned_profile_ids=[], touched_profile_ids=set(), workspace="social"
    )
    assert "当前所在工作台：社媒运营" in msgs[0]["content"]


def _capture_scrape(monkeypatch, profiles, policies=None):
    from moltskin.services.core import scraper_ops

    seen: dict[str, str] = {}
    pol = dict(policies or {})

    def fake_collect():
        cands = [
            {"id": p["id"], "seq": i, "name": p["name"], "running": p.get("status") == "running",
             "ops_account": bool(p.get("social_platform") or p.get("account_username")), "policy": pol.get(p["id"], "ask")}
            for i, p in enumerate(profiles, start=1)
        ]
        allowed = [c for c in cands if c["policy"] == "allow"]
        return {"candidates": cands, "allowed": allowed, "selected": allowed[0] if allowed else None,
                "shared_name": "数据采集", "shared_exists": any(c["name"] == "数据采集" for c in cands)}

    def fake(payload):
        seen.update(payload)
        name = payload.get("profile")
        if name and not any(p["name"] == name for p in profiles):  # site_cli creates the window on first use
            profiles.append({"id": f"id-{name}", "name": name, "social_platform": "", "account_username": "", "status": "running"})
        return {"count": 0, "items": [], "mode": "fast_api"}

    monkeypatch.setattr(scraper_ops, "execute_site_cli_action", fake)
    monkeypatch.setattr(scraper_ops, "get_collect_window", fake_collect)
    return seen


_OPS = {"id": "p1", "name": "TikTok · 短视频主号", "social_platform": "tiktok", "account_username": "me", "status": "stopped"}
_PLAIN = {"id": "p2", "name": "我的采集号", "social_platform": "", "account_username": "", "status": "running"}


def test_run_scrape_tool_requires_explicit_window_for_browser_routes(data_dir, monkeypatch):
    db.init_db()
    seen = _capture_scrape(monkeypatch, [dict(_OPS), dict(_PLAIN)])

    first = side_agent.execute_agent_tool("run_scrape", {"platform": "tiktok", "action": "search", "query": "ai"})["result"]
    assert first["needs_window_choice"] is True and not seen  # nothing ran, no silent default
    names = {c["name"]: c for c in first["candidates"]}
    assert names["TikTok · 短视频主号"]["ops_account"] is True and names["我的采集号"]["ops_account"] is False

    side_agent.execute_agent_tool("run_scrape", {"platform": "tiktok", "action": "search", "query": "ai", "profile": "我的采集号"})
    assert seen["profile"] == "我的采集号"
    assert db.get_setting(side_agent.SETTING_SCRAPE_WINDOW) == "我的采集号"  # only used to preselect the next card

    seen.clear()
    side_agent.execute_agent_tool("run_scrape", {"platform": "x", "action": "search", "query": "q", "new_window": True})
    assert seen["profile"] == "数据采集"


def test_run_scrape_blocks_ops_windows_unless_user_allowed(data_dir, monkeypatch):
    db.init_db()
    seen = _capture_scrape(monkeypatch, [dict(_OPS), dict(_PLAIN)])
    blocked = side_agent.execute_agent_tool(
        "run_scrape", {"platform": "tiktok", "action": "profile", "query": "@x", "profile": "TikTok · 短视频主号"}
    )
    assert blocked["result"]["ok"] is False and "allow_account_window" in blocked["result"]["next"] and not seen
    side_agent.execute_agent_tool(
        "run_scrape",
        {"platform": "tiktok", "action": "profile", "query": "@x", "profile": "p1", "allow_account_window": True},
    )
    assert seen["profile"] == "p1"


def test_run_scrape_public_api_needs_no_window_and_never_asks(data_dir, monkeypatch):
    db.init_db()
    seen = _capture_scrape(monkeypatch, [dict(_OPS), dict(_PLAIN)])
    out = side_agent.execute_agent_tool("run_scrape", {"platform": "hn", "action": "top"})
    assert "needs_window_choice" not in out["result"]
    assert seen["profile"] == ""  # keeps the sub-second fast path


def _parse_sse(raw: str) -> list[dict]:
    import json

    out = []
    for block in raw.split("\n\n"):
        line = block.strip()
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


def test_chat_shows_window_card_before_scraping_and_reuses_choice_in_conversation(data_dir, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from moltskin.services.core import main, scraper_ops
    from moltskin.services.core.security import get_token

    ran: list[dict] = []
    monkeypatch.setattr(
        scraper_ops,
        "execute_site_cli_action",
        lambda payload: ran.append(dict(payload)) or {"count": 1, "items": [{"title": "t"}], "mode": "isolated_browser", "elapsed_ms": 5},
    )

    def call(call_id, **args):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "run_scrape", "arguments": json.dumps(args, ensure_ascii=False)}}],
        }

    script = iter([
        call("c1", platform="tiktok", action="search", query="ai"),
        call("c2", platform="instagram", action="profile", query="@a"),
        {"role": "assistant", "content": "done"},
    ])

    def fake_stream(messages, *, model, api_key, cancel_event):
        yield {"type": "_assistant_done", "message": next(script)}

    monkeypatch.setattr(side_agent, "stream_deepseek_completion", fake_stream)
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        client.put("/api/v1/agent/config", json={"api_key": "sk-scrape-card-test-0001", "model": "deepseek-chat", "mode": "auto"}).raise_for_status()
        pid = client.post("/api/v1/profiles", json={"name": "我的采集号", "headless": True, "module": "scraper"}).raise_for_status().json()["data"]["id"]

        chat = client.post("/api/v1/agent/chat", json={"message": "采集 tiktok ai", "mode": "auto", "workspace": "social"})
        events = _parse_sse(chat.text)
        card = next(e for e in events if e.get("type") == "confirm_required")
        assert card["confirm_kind"] == "scrape_window" and card["allow_multiple"] is False
        ids = [p["id"] for p in card["profiles"]]
        assert "__new__" in ids and pid in ids
        assert card["default_id"] == "__new__"  # no shared window yet -> recommend creating it
        assert not ran  # nothing scraped before the user chose
        session_id = next(e["session_id"] for e in events if e.get("type") == "session")

        # user picks the existing window; the second scrape in the same conversation must NOT ask again
        confirm = client.post("/api/v1/agent/confirm", json={"session_id": session_id, "confirm_id": card["confirm_id"], "approved": True, "selected_profile_ids": [pid]})
        later = _parse_sse(confirm.text)
        assert not any(e.get("confirm_kind") == "scrape_window" for e in later)
        assert [r["profile"] for r in ran] == ["我的采集号", "我的采集号"]
        assert [r["platform"] for r in ran] == ["tiktok", "instagram"]


def test_chat_scrape_card_cancel_does_not_scrape(data_dir, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from moltskin.services.core import main, scraper_ops
    from moltskin.services.core.security import get_token

    ran: list[dict] = []
    monkeypatch.setattr(scraper_ops, "execute_site_cli_action", lambda payload: ran.append(payload) or {"count": 0, "items": []})
    script = iter([
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "run_scrape", "arguments": json.dumps({"platform": "tiktok", "action": "search", "query": "x"})}}]},
        {"role": "assistant", "content": "ok"},
    ])
    monkeypatch.setattr(side_agent, "stream_deepseek_completion", lambda messages, *, model, api_key, cancel_event: iter([{"type": "_assistant_done", "message": next(script)}]))
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        client.put("/api/v1/agent/config", json={"api_key": "sk-scrape-card-test-0002", "model": "deepseek-chat", "mode": "auto"}).raise_for_status()
        events = _parse_sse(client.post("/api/v1/agent/chat", json={"message": "采集", "mode": "auto"}).text)
        card = next(e for e in events if e.get("type") == "confirm_required")
        sid = next(e["session_id"] for e in events if e.get("type") == "session")
        client.post("/api/v1/agent/confirm", json={"session_id": sid, "confirm_id": card["confirm_id"], "approved": False})
        assert ran == []


def test_run_scrape_honours_per_window_policy(data_dir, monkeypatch):
    db.init_db()
    # deny: never used, not even when explicitly requested
    seen = _capture_scrape(monkeypatch, [dict(_OPS), dict(_PLAIN)], {"p2": "deny"})
    denied = side_agent.execute_agent_tool("run_scrape", {"platform": "tiktok", "action": "search", "query": "q", "profile": "我的采集号"})
    assert denied["result"]["ok"] is False and "拒绝" in denied["result"]["error"] and not seen
    assert [c["id"] for c in side_agent._scrape_window_candidates()] == ["p1"]  # denied window is absent from the card

    # allow on an ops window: runs without the allow_account_window flag and without any question
    seen = _capture_scrape(monkeypatch, [dict(_OPS), dict(_PLAIN)], {"p1": "allow"})
    out = side_agent.execute_agent_tool("run_scrape", {"platform": "tiktok", "action": "search", "query": "q"})
    assert "needs_window_choice" not in out["result"] and seen["profile"] == "TikTok · 短视频主号"
    seen.clear()
    side_agent.execute_agent_tool("run_scrape", {"platform": "tiktok", "action": "search", "query": "q", "profile": "p1"})
    assert seen["profile"] == "p1"  # ops window allowed -> no block

    # ask (default) on an ops window still needs the explicit flag
    seen = _capture_scrape(monkeypatch, [dict(_OPS)], {})
    blocked = side_agent.execute_agent_tool("run_scrape", {"platform": "tiktok", "action": "search", "query": "q", "profile": "p1"})
    assert blocked["result"]["ok"] is False and not seen


def test_chat_with_allowed_window_scrapes_without_card(builtin_plugins, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from moltskin.services.core import main, scraper_ops
    from moltskin.services.core.security import get_token

    ran: list[dict] = []
    monkeypatch.setattr(scraper_ops, "execute_site_cli_action", lambda payload: ran.append(dict(payload)) or {"count": 0, "items": [], "mode": "isolated_browser"})
    script = iter([
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "run_scrape", "arguments": json.dumps({"platform": "tiktok", "action": "search", "query": "x"})}}]},
        {"role": "assistant", "content": "ok"},
    ])
    monkeypatch.setattr(side_agent, "stream_deepseek_completion", lambda messages, *, model, api_key, cancel_event: iter([{"type": "_assistant_done", "message": next(script)}]))
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        client.put("/api/v1/agent/config", json={"api_key": "sk-scrape-card-test-0003", "model": "deepseek-chat", "mode": "auto"}).raise_for_status()
        pid = client.post("/api/v1/profiles", json={"name": "放心用", "headless": True, "module": "scraper"}).raise_for_status().json()["data"]["id"]
        client.put("/api/v1/scraper-ops/collect-window", json={"profile_id": pid, "policy": "allow"}).raise_for_status()
        events = _parse_sse(client.post("/api/v1/agent/chat", json={"message": "采集", "mode": "auto"}).text)
        assert not any(e.get("confirm_kind") == "scrape_window" for e in events)
        assert [r["profile"] for r in ran] == ["放心用"]


def test_collect_window_api_policies_create_clear_and_guard(builtin_plugins):
    from fastapi.testclient import TestClient

    from moltskin.services.core import main, scraper_ops
    from moltskin.services.core.security import get_token

    assert scraper_ops.COLLECT_WINDOW_SETTING == side_agent.SETTING_SCRAPE_WINDOW
    with TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"}) as client:
        put = lambda body: client.put("/api/v1/scraper-ops/collect-window", json=body)  # noqa: E731
        base = client.get("/api/v1/scraper-ops/collect-window").json()["data"]
        assert base["selected"] is None and base["shared_exists"] is False and base["allowed"] == []

        ops = client.post("/api/v1/profiles", json={"name": "运营号A", "headless": True, "social_platform": "x", "account_username": "@a", "module": "scraper"}).json()["data"]["id"]
        plain = client.post("/api/v1/profiles", json={"name": "普通窗口", "headless": True, "module": "scraper"}).json()["data"]["id"]
        shop = client.post("/api/v1/profiles", json={"name": "店铺窗口", "headless": True, "module": "scraper"}).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE profiles SET store_guard_enabled=1 WHERE id=?", (shop,))

        cands = {c["name"]: c for c in client.get("/api/v1/scraper-ops/collect-window").json()["data"]["candidates"]}
        assert "店铺窗口" not in cands and cands["运营号A"]["ops_account"] is True
        assert {c["policy"] for c in cands.values()} == {"ask"}  # default
        assert put({"profile_id": shop, "policy": "allow"}).status_code == 422  # guarded window never selectable
        assert put({"profile_id": plain, "policy": "bogus"}).status_code == 422

        data = put({"profile_id": plain, "policy": "allow"}).json()["data"]
        assert data["selected"]["name"] == "普通窗口" and [a["id"] for a in data["allowed"]] == [plain]
        assert db.get_setting(side_agent.SETTING_SCRAPE_WINDOW) == "普通窗口"
        data = put({"profile_id": ops, "policy": "deny"}).json()["data"]
        assert next(c for c in data["candidates"] if c["id"] == ops)["policy"] == "deny"
        data = put({"profile_id": ops, "policy": "ask"}).json()["data"]  # back to default
        assert next(c for c in data["candidates"] if c["id"] == ops)["policy"] == "ask"

        made = put({"create_shared": True}).json()["data"]
        shared = next(c for c in made["candidates"] if c["name"] == "数据采集")
        assert shared["policy"] == "allow" and made["shared_exists"] is True
        again = put({"create_shared": True}).json()["data"]
        assert [c["name"] for c in again["candidates"]].count("数据采集") == 1  # reused

        directory = client.get("/api/v1/scraper-ops/site-cli/directory").json()["data"]
        assert directory["collect_window"] == "数据采集"  # drawer default follows the last allowed window

        cleared = put({"clear": True}).json()["data"]
        assert cleared["selected"] is None and {c["policy"] for c in cleared["candidates"]} == {"ask"}
        assert client.get("/api/v1/scraper-ops/site-cli/directory").json()["data"]["collect_window"] == ""
