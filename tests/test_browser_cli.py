"""Tests for moltskin.browser_cli (external agent heredoc runtime & skill installer)."""

from __future__ import annotations

import base64
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
import io
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from moltskin.browser_cli import (
    BrowserCLIError,
    MoltskinBrowserSession,
    _RefCacheStore,
    detect_agent_skills,
    execute_steps,
    format_api_help,
    install_skills,
    run_script,
)
from moltskin.client import MoltskinError


class _FakeClient:
    def __init__(self) -> None:
        self.base_url = "http://127.0.0.1:8765"
        self.profiles: dict[str, dict[str, Any]] = {
            "p1": {
                "id": "p1",
                "name": "research-us",
                "running": True,
                "proxy_id": "",
                "fingerprint": {"chromium_kernel_version": "159.0.8154.59"},
            }
        }
        self.pages: dict[str, list[dict[str, Any]]] = {
            "p1": [
                {"target_id": "tab-1", "url": "https://example.com/", "title": "Example Domain"},
            ]
        }
        self.calls: list[tuple[str, Any]] = []
        self.fail_click_times = 0

    def list_profiles(self, *, identity_only: bool = False, page: int = 1, page_size: int = 200) -> list[dict[str, Any]]:
        if identity_only:
            rows = list(self.profiles.values())[(page - 1) * page_size:page * page_size]
            return [{"id": p["id"], "name": p["name"]} for p in rows]
        return list(self.profiles.values())

    def create_profile(self, **kwargs: Any) -> dict[str, Any]:
        pid = f"p{len(self.profiles) + 1}"
        p = {
            "id": pid,
            "name": kwargs.get("name", pid),
            "running": False,
            "proxy_id": "",
            "fingerprint": {"chromium_kernel_version": kwargs.get("chromium_kernel_version", "")},
        }
        self.profiles[pid] = p
        self.pages[pid] = [{"target_id": f"tab-{pid}-1", "url": "about:blank", "title": ""}]
        self.calls.append(("create_profile", kwargs))
        return p

    def status(self, profile_id: str) -> dict[str, Any]:
        return {"running": bool(self.profiles[profile_id]["running"])}

    def launch(self, profile_id: str, *, background: bool = False) -> dict[str, Any]:
        self.profiles[profile_id]["running"] = True
        self.last_launch_background = background
        self.calls.append(("launch", profile_id))
        return {"running": True}

    def stop(self, profile_id: str) -> dict[str, Any]:
        self.profiles[profile_id]["running"] = False
        self.calls.append(("stop", profile_id))
        return {"running": False}

    def list_pages(self, profile_id: str) -> list[dict[str, Any]]:
        return list(self.pages.get(profile_id, []))

    def new_page(self, profile_id: str, url: str = "about:blank") -> dict[str, Any]:
        tid = f"tab-{len(self.pages.get(profile_id, [])) + 1}"
        tab = {"target_id": tid, "url": url, "title": ""}
        self.pages.setdefault(profile_id, []).append(tab)
        self.calls.append(("new_page", (profile_id, url)))
        return tab

    def close_page(self, profile_id: str, target_id: str) -> dict[str, Any]:
        self.pages[profile_id] = [t for t in self.pages.get(profile_id, []) if t["target_id"] != target_id]
        return {"closed": target_id}

    def navigate(self, profile_id: str, url: str, **kwargs: Any) -> dict[str, Any]:
        tid = kwargs.get("target_id") or self.pages[profile_id][0]["target_id"]
        for t in self.pages[profile_id]:
            if t["target_id"] == tid:
                t["url"] = url
        self.calls.append(("navigate", (profile_id, tid, url)))
        return {"target_id": tid, "url": url, "title": "Loaded"}

    def snapshot(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        tid = kwargs.get("target_id") or self.pages[profile_id][0]["target_id"]
        return {
            "target_id": tid,
            "url": "https://example.com/",
            "title": "Example Domain",
            "elements": [
                {"selector": "a#more", "tag": "a", "role": "link", "label": "More information", "href": "https://iana.org"},
                {"selector": "input[name='q']", "tag": "input", "type": "text", "role": "textbox", "label": "Search"},
                {"selector": "button.go", "tag": "button", "role": "button", "label": "Submit"},
            ],
            "text": "Example Domain\nThis domain is for use in illustrative examples.",
        }

    def click(self, profile_id: str, selector: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("click", selector))
        self.last_kwargs = dict(kwargs)
        if self.fail_click_times > 0:
            self.fail_click_times -= 1
            raise MoltskinError("ELEMENT_NOT_FOUND", "Element temporarily detached", status=422)
        return {"ok": True, "selector": selector}

    def fill(self, profile_id: str, selector: str, value: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("fill", (selector, value)))
        self.last_kwargs = dict(kwargs)
        return {"ok": True, "selector": selector, "value": value}

    def hover(self, profile_id: str, selector: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("hover", selector))
        self.last_kwargs = dict(kwargs)
        return {"ok": True, "selector": selector}

    def scroll(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("scroll", kwargs.get("delta_y")))
        self.last_kwargs = dict(kwargs)
        return {"ok": True}

    def press_key(self, profile_id: str, key: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("press", key))
        self.last_kwargs = dict(kwargs)
        return {"ok": True}

    def evaluate(self, profile_id: str, expression: str, **kwargs: Any) -> Any:
        self.calls.append(("evaluate", (expression, kwargs.get("isolated"))))
        return "ok"

    def screenshot(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        png_bytes = b"\x89PNG\r\n\x1a\nFAKE"
        return {"data_base64": base64.b64encode(png_bytes).decode("ascii")}


def test_use_profile_existing_and_autocreate() -> None:
    client = _FakeClient()
    sess = MoltskinBrowserSession(client)  # type: ignore[arg-type]

    p = sess.use_profile("research-us")
    assert p["id"] == "p1"
    assert sess.active_profile_id == "p1"

    p2 = sess.use_profile("shop-eu", kernel="158.0.8127.88", proxy="socks5://127.0.0.1:1080")
    assert p2["id"] == "p2"
    assert ("launch", "p2") in client.calls
    assert client.last_launch_background is True
    assert ("create_profile", {
        "name": "shop-eu",
        "chromium_kernel_version": "158.0.8127.88",
        "proxy_text": "socks5://127.0.0.1:1080",
    }) in client.calls

    p3 = sess.create_profile("pool-jp", os_family="macos", proxy="px_abc123", tags=["shop"], remark="cli")
    assert p3["id"] == "p3"
    assert ("create_profile", {
        "name": "pool-jp",
        "os_family": "macos",
        "proxy_id": "px_abc123",
        "tags": ["shop"],
        "remark": "cli",
    }) in client.calls

    with pytest.raises(BrowserCLIError) as exc_info:
        sess.use_profile("nonexistent", create=False)
    assert exc_info.value.code == "PROFILE_NOT_FOUND"
    assert exc_info.value.transient is False


def test_profile_lookup_finds_existing_window_past_first_page() -> None:
    client = _FakeClient()
    client.profiles["p1"]["name"] = "design"
    for index in range(2, 204):
        client.profiles[f"p{index}"] = {"id": f"p{index}", "name": f"profile {index}", "running": True}
    client.profiles["p203"]["name"] = "Design"
    session = MoltskinBrowserSession(client)
    assert session.use_profile("Design")["id"] == "p203"
    assert session.use_profile("p202")["id"] == "p202"
    assert session.use_profile("PROFILE 201")["id"] == "p201"
    assert client.calls == []


@pytest.mark.parametrize("other_launched", [False, True])
def test_joining_concurrent_launch_requires_a_running_profile(monkeypatch, other_launched):
    client = _FakeClient()
    client.profiles["p1"]["running"] = False

    def locked(pid, **_kwargs):
        client.profiles[pid]["running"] = other_launched
        raise MoltskinError("PROFILE_LOCKED", "in use", 409)

    monkeypatch.setattr(client, "launch", locked)
    session = MoltskinBrowserSession(client)
    if other_launched:
        assert session.use_profile("p1")["running"]
    else:
        with pytest.raises(MoltskinError, match="PROFILE_LOCKED"):
            session.use_profile("p1")
        assert not session.active_profile_id


def test_joining_profile_in_startup_waits_without_another_launch(monkeypatch):
    client = _FakeClient()
    states = iter([{"status": "stopped", "state": "starting"}, {"state": "running"}])
    monkeypatch.setattr(client, "status", lambda pid: next(states))
    monkeypatch.setattr(time, "sleep", lambda _: None)
    assert MoltskinBrowserSession(client).use_profile("p1")["running"]
    assert client.calls == []


def test_open_or_reuse_tab_idempotency() -> None:
    client = _FakeClient()
    sess = MoltskinBrowserSession(client, profile_id="p1")  # type: ignore[arg-type]

    res = sess.open_or_reuse_tab("https://example.com/")
    assert res["target_id"] == "tab-1"
    assert res.get("reused") is True

    res2 = sess.open_or_reuse_tab("https://github.com/yushui2022/Moltskin-Browser")
    assert res2["target_id"] == "tab-2"
    assert len(client.pages["p1"]) == 2


def test_reuse_preserves_other_queries_and_does_not_strip_hash_or_query_slashes():
    client = _FakeClient()
    session = MoltskinBrowserSession(client, profile_id="p1")
    urls = ["https://example.com/?p=1", "https://example.com/?p=2"]
    client.pages["p1"] = [{"target_id": str(n), "url": url} for n, url in enumerate(urls)]
    selected = session.open_or_reuse_tab(urls[1])
    assert selected["target_id"] == "1" and not selected["navigated"]
    assert [tab["url"] for tab in client.pages["p1"]] == urls
    selected = session.open_or_reuse_tab("https://example.com?p=2")
    assert selected["target_id"] == "1" and not selected["navigated"]
    assert [tab["url"] for tab in client.pages["p1"]] == urls
    for url in (urls[0] + "/", "https://example.com/#item", "https://example.com/#item/"):
        assert session.open_or_reuse_tab(url)["navigated"]
    session.open_or_reuse_tab("http://example.com/")
    assert len(client.pages["p1"]) == 3


def test_choose_tab_prefers_exact_match_when_trailing_slash_variants_coexist():
    client = _FakeClient()
    session = MoltskinBrowserSession(client, profile_id="p1")
    client.pages["p1"] = [
        {"target_id": "t-noslash", "url": "https://example.com/docs"},
        {"target_id": "t-slash", "url": "https://example.com/docs/"},
        {"target_id": "t-query", "url": "https://example.com/?p=2"},
    ]
    assert session.open_or_reuse_tab("https://example.com/docs/")["target_id"] == "t-slash"
    assert session.open_or_reuse_tab("https://example.com/docs")["target_id"] == "t-noslash"
    # Case-insensitive scheme/host still matches normalized bare-origin query tab
    reused = session.open_or_reuse_tab("HTTPS://Example.COM?p=2")
    assert reused["target_id"] == "t-query" and not reused["navigated"]


def test_input_modes_auto_fast_human_and_cli_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    from moltskin import browser_cli

    client = _FakeClient()
    sleeps: list[float] = []
    monkeypatch.setattr("moltskin.browser_cli.time.sleep", sleeps.append)

    # 1. Fast mode disables BOTH pacing AND humanize across all interaction helpers
    fast_sess = MoltskinBrowserSession(client, profile_id="p1", input_mode="fast")  # type: ignore[arg-type]
    fast_sess.snapshot_text()
    fast_sess.fill("@2", "hello")
    assert client.last_kwargs["humanize"] is False
    fast_sess.select_option("@2", "de")
    assert client.last_kwargs["humanize"] is False
    fast_sess.click("@1")
    assert client.last_kwargs["humanize"] is False
    fast_sess.hover("@1")
    assert client.last_kwargs["humanize"] is False
    fast_sess.scroll(300)
    assert client.last_kwargs["humanize"] is False
    fast_sess.press("Enter")
    assert client.last_kwargs["humanize"] is False
    assert sleeps == []
    # Explicit per-call override still works inside fast session
    fast_sess.click("@1", humanize=True)
    assert client.last_kwargs["humanize"] is True

    # 2. Auto mode: normal URL -> sends "auto" & no pacing; social URL -> sends "auto" & paces
    sleeps.clear()
    auto_sess = MoltskinBrowserSession(client, profile_id="p1", input_mode="auto")  # type: ignore[arg-type]
    auto_sess.open_or_reuse_tab("https://example.com/")
    auto_sess.click("#a")
    assert client.last_kwargs["humanize"] == "auto"
    auto_sess.press("Enter")
    assert sleeps == []

    auto_sess.open_or_reuse_tab("https://x.com/home")
    auto_sess.click("#post")
    assert client.last_kwargs["humanize"] == "auto"
    auto_sess.press("Enter")
    assert len(sleeps) >= 1
    assert all(0.2 <= s <= 0.75 for s in sleeps)

    # 3. Switching mode at runtime with set_input_mode updates both biometrics & pacing
    sleeps.clear()
    assert auto_sess.set_input_mode("fast") == "fast"
    auto_sess.click("#post")
    assert client.last_kwargs["humanize"] is False
    auto_sess.press("Enter")
    assert sleeps == []

    # 4. execute_steps inherits session mode, supports select_option and per-step overrides
    execute_steps(
        fast_sess,
        [
            {"action": "select_option", "target": "#country", "value": "de"},
            {"action": "click", "target": "#save", "input_mode": "human"},
        ],
    )
    assert client.last_kwargs["humanize"] is True

    # 5. CLI flag parsing: --fast, --human, --mode, and mutually exclusive --fast --human
    class _CtxClient(_FakeClient):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen_modes: list[str] = []
    monkeypatch.setattr(browser_cli, "MoltskinClient", lambda **kw: _CtxClient())
    orig_run = browser_cli.run_script
    monkeypatch.setattr(browser_cli, "run_script", lambda code, sess: (seen_modes.append(sess.input_mode), orig_run(code, sess))[1])
    assert browser_cli.main(["run", "--fast", "-c", "pass"]) == 0
    assert browser_cli.main(["run", "--human", "-c", "pass"]) == 0
    assert browser_cli.main(["run", "-c", "pass"]) == 0
    assert seen_modes == ["fast", "human", "auto"]
    assert browser_cli.main(["run", "--fast", "--human", "-c", "pass"]) == 1


def test_click_does_not_repeat_an_unacknowledged_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient()
    error = MoltskinError("CDP_TIMEOUT", "等待浏览器调试响应超时", status=504)

    def unacknowledged_click(_pid: str, *, selector: str, **_kwargs: Any) -> None:
        client.calls.append(("dispatched", selector))
        raise error

    monkeypatch.setattr(client, "click", unacknowledged_click)
    session = MoltskinBrowserSession(client, profile_id="p1")  # type: ignore[arg-type]
    with pytest.raises(MoltskinError) as raised:
        session.click("#submit")
    assert raised.value is error
    assert client.calls == [("dispatched", "#submit")]


@pytest.mark.parametrize(
    ("submit", "error", "expected_calls"),
    [
        (True, MoltskinError("CDP_TIMEOUT", "no acknowledgement", status=504), 1),
        (False, MoltskinError("CDP_TIMEOUT", "no acknowledgement", status=504), 2),
        (True, MoltskinError("ELEMENT_NOT_FOUND", "missing field", status=404), 2),
    ],
)
def test_fill_retries_depend_on_submission_and_error(monkeypatch, submit, error, expected_calls):
    client = _FakeClient()
    requests = []

    def fill(_pid, *, selector, value, **kwargs):
        requests.append((selector, value, kwargs["submit"]))
        if len(requests) == 1:
            raise error
        return {"filled": True}

    monkeypatch.setattr(client, "fill", fill)
    session = MoltskinBrowserSession(client, profile_id="p1")  # type: ignore[arg-type]
    if expected_calls == 1:
        with pytest.raises(MoltskinError) as raised:
            session.fill("#name", "test", submit=submit)
        assert raised.value is error
    else:
        assert session.fill("#name", "test", submit=submit)["filled"]
    assert requests == [("#name", "test", submit)] * expected_calls


def test_snapshot_refs_and_locators_with_retry(tmp_path: Path) -> None:
    client = _FakeClient()
    client.fail_click_times = 1
    buf = io.StringIO()
    sess = MoltskinBrowserSession(client, profile_id="p1", pace=False, output_stream=buf)  # type: ignore[arg-type]

    shot_path = tmp_path / "shot.png"
    script = f"""
text = snapshot_text()
log(text)
click("@1")
fill("loc=role:textbox:Search", "moltskin")
click("loc=text:Submit")
saved = screenshot({str(shot_path)!r})
log("SAVED", saved)
"""
    run_script(script, sess)

    out = buf.getvalue()
    assert "@1 a[link]" in out
    assert "@2 input[textbox](text)" in out
    assert shot_path.exists()
    assert shot_path.read_bytes().startswith(b"\x89PNG")
    # First click failed transiently and retried automatically
    assert client.calls.count(("click", "a#more")) == 2
    assert ("fill", ("input[name='q']", "moltskin")) in client.calls
    assert ("click", "button.go") in client.calls

    # Unknown ref fails fast as permanent error
    with pytest.raises(BrowserCLIError) as exc_info:
        sess.click("@99")
    assert exc_info.value.code == "INVALID_REF"
    assert exc_info.value.transient is False


@pytest.mark.parametrize("method,args", [
    ("click", ("loc=text:unknown",)),
    ("fill", ("loc=role:textbox:unknown", "text")),
    ("hover", ("loc=text:unknown",)),
])
def test_missing_snapshot_locator_does_not_retry_unchanged_refs(monkeypatch, method, args):
    client = _FakeClient()
    session = MoltskinBrowserSession(client, profile_id="p1")
    session.snapshot_text()
    monkeypatch.setattr("moltskin.browser_cli.time.sleep", lambda _: pytest.fail("unnecessary retry"))
    with pytest.raises(BrowserCLIError) as error:
        getattr(session, method)(*args)
    assert error.value.code == "ELEMENT_NOT_FOUND"


@pytest.mark.parametrize("replacement", [False, True])
def test_missing_ref_does_not_retry_or_renumber_other_refs(tmp_path, monkeypatch, replacement):
    client = _FakeClient()
    cache = tmp_path / "refs.json"
    session = MoltskinBrowserSession(client, profile_id="p1", refs_store_path=cache)
    session.snapshot_text()
    snapshot = client.snapshot

    def changed(*args, **kwargs):
        data = snapshot(*args, **kwargs)
        if replacement:
            data["elements"][0]["label"] = "Different action"
        else:
            data["elements"].pop(0)
        return data

    monkeypatch.setattr(client, "snapshot", changed)
    monkeypatch.setattr(time, "sleep", lambda _: pytest.fail("should not wait on stale ref"))
    client.fail_click_times = 1
    with pytest.raises(BrowserCLIError, match="snapshot_text") as error:
        session.click("@e1")
    assert error.value.code == "ELEMENT_NOT_FOUND"
    assert client.calls.count(("click", "a#more")) == 1
    resumed = MoltskinBrowserSession(client, profile_id="p1", refs_store_path=cache)
    for s in (session, resumed):
        with pytest.raises(BrowserCLIError, match="Unknown ref"):
            s.resolve_target("@1")
        assert s.resolve_target("@3") == "button.go"


def test_wait_states_and_viewport_apply_to_batch_steps(monkeypatch):
    client = _FakeClient()
    snapshot = client.snapshot
    received = []

    def scoped(pid, **kwargs):
        received.append(kwargs["scope"])
        return {**snapshot(pid, **kwargs), "scope": "viewport"}

    def wait(pid, **kwargs):
        received.append((kwargs["state"], kwargs["selector"]))
        return {"matched": True}

    monkeypatch.setattr(client, "snapshot", scoped)
    monkeypatch.setattr(client, "wait_for", wait, raising=False)
    session = MoltskinBrowserSession(client, profile_id="p1")
    execute_steps(session, [
        {"action": "snapshot_text", "scope": "viewport"},
        {"action": "wait_for", "target": "@3", "state": "hidden"},
    ])
    session.wait_for("#hidden", state="attached")
    assert received == ["viewport", ("hidden", "button.go"), ("attached", "#hidden")]


def test_api_help_and_install_skills(tmp_path: Path) -> None:
    assert "open_or_reuse_tab" in format_api_help()
    assert "[profiles]" in format_api_help("profiles")

    (tmp_path / ".cursor").mkdir()
    res = install_skills(home=tmp_path, install_bin=True)
    for agent in ("claude", "codex", "antigravity", "cursor"):
        dest = Path(res["installed"][agent])
        if sys.platform != "win32":
            assert dest.is_symlink()
        else:
            assert dest.is_dir() and not dest.is_symlink()
        assert (dest / "SKILL.md").exists()
    bin_path = Path(res["bin"])
    assert bin_path.exists()
    assert "moltskin.browser_cli" in bin_path.read_text(encoding="utf-8")


def test_stealth_defaults_isolated_js_and_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient()
    sleeps: list[float] = []
    monkeypatch.setattr("moltskin.browser_cli.time.sleep", lambda s: sleeps.append(s))

    sess = MoltskinBrowserSession(client, profile_id="p1", pace=True)  # type: ignore[arg-type]
    sess.js("document.title")
    sess.js("window.__app", isolated=False)
    assert ("evaluate", ("document.title", True)) in client.calls
    assert ("evaluate", ("window.__app", False)) in client.calls

    sess.snapshot_text()
    sess.click("@1")
    sess.press("Enter")
    # Second sequential interaction triggers randomized human pacing (0.25..0.72s)
    assert len(sleeps) == 1
    assert 0.2 <= sleeps[0] <= 0.75

    sleeps.clear()
    sess.set_pace(False)
    sess.click("@1")
    sess.press("Enter")
    assert sleeps == []


def test_wait_for_human_auto_resume_and_detect_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _FakeClient()
    snaps = [
        {"target_id": "tab-1", "url": "https://app.example.com/2fa", "elements": [], "text": "Enter OTP"},
        {"target_id": "tab-1", "url": "https://app.example.com/dashboard", "elements": [], "text": "Welcome"},
    ]
    monkeypatch.setattr(client, "snapshot", lambda *_a, **_kw: snaps.pop(0))
    monkeypatch.setattr("moltskin.browser_cli._notify_desktop", lambda *_a: None)
    monkeypatch.setattr("moltskin.browser_cli.time.sleep", lambda _s: None)

    buf = io.StringIO()
    sess = MoltskinBrowserSession(client, profile_id="p1", pace=False, output_stream=buf)  # type: ignore[arg-type]
    res = sess.wait_for_human("请完成 2FA 验证", url_contains="/dashboard", timeout=10.0, poll_interval=0.1)
    assert res["resumed"] is True
    assert "/dashboard" in res["url"]
    assert "[HANDOFF]" in buf.getvalue()
    assert "[HANDOFF_RESUMED]" in buf.getvalue()

    (tmp_path / ".claude").mkdir()
    before = detect_agent_skills(home=tmp_path)
    claude_before = next(a for a in before["agents"] if a["id"] == "claude")
    assert claude_before["detected"] is True
    assert claude_before["installed"] is False

    install_skills(targets=["claude"], home=tmp_path, install_bin=True)
    after = detect_agent_skills(home=tmp_path)
    claude_after = next(a for a in after["agents"] if a["id"] == "claude")
    assert claude_after["installed"] is True
    assert after["bin_installed"] is True


def test_execute_steps_whitelist_and_agent_gate() -> None:
    from moltskin.services.core import agent as agent_mod

    client = _FakeClient()
    sess = MoltskinBrowserSession(client, profile_id="p1", pace=False)  # type: ignore[arg-type]

    rep = execute_steps(
        sess,
        [
            {"action": "open_or_reuse_tab", "url": "https://example.com/"},
            {"action": "snapshot_text"},
            {"action": "click", "target": "@1"},
            {"action": "fill", "target": "loc=role:textbox:Search", "value": "moltskin"},
            {"action": "press", "key": "Enter"},
        ],
    )
    assert rep["ok"] is True
    assert rep["steps_executed"] == 5
    assert "@1 a[link]" in rep["last_snapshot"]

    with pytest.raises(BrowserCLIError) as exc_info:
        execute_steps(sess, [{"action": "exec_shell", "cmd": "rm -rf /"}])
    assert exc_info.value.code == "DISALLOWED_ACTION"

    # Built-in Agent approval gate classifies publish/submit steps properly
    assert agent_mod._is_high_impact_or_publish(
        "run_browser_steps",
        {"profile_id": "p1", "steps": [{"action": "snapshot_text"}, {"action": "click", "target": "@1"}]},
    ) is False
    assert agent_mod._is_high_impact_or_publish(
        "run_browser_steps",
        {"profile_id": "p1", "steps": [{"action": "press", "key": "Enter"}]},
    ) is True
    assert agent_mod._is_high_impact_or_publish(
        "run_browser_steps",
        {"profile_id": "p1", "steps": [{"action": "click", "target": "button.publish", "purpose": "publish_or_submit"}]},
    ) is True


def test_detect_caller_agent_and_memory_governor_tracking(monkeypatch: pytest.MonkeyPatch) -> None:
    from moltskin.client import detect_caller_agent
    from moltskin.services.core import memory_governor

    for var in (
        "MOLTSKIN_AGENT_CLIENT",
        "ANTIGRAVITY_AGENT",
        "GEMINI_CLI",
        "CLAUDECODE",
        "CLAUDE_CODE_ENTRYPOINT",
        "CODEX_CI",
        "CODEX_SANDBOX",
        "OPENAI_CODEX",
        "CURSOR_AGENT",
        "CURSOR_TRACE_ID",
    ):
        monkeypatch.delenv(var, raising=False)

    assert detect_caller_agent() == ""
    assert detect_caller_agent("codex") == "codex"
    monkeypatch.setenv("ANTIGRAVITY_AGENT", "1")
    assert detect_caller_agent() == "antigravity"
    monkeypatch.delenv("ANTIGRAVITY_AGENT")
    monkeypatch.setenv("CLAUDECODE", "1")
    assert detect_caller_agent() == "claude"

    pid = "pf_test_badge"
    memory_governor.clear_agent_control(pid)
    assert memory_governor.get_agent_control(pid) is None
    memory_governor.record_agent_control(pid, "antigravity", "pages/snapshot")
    ctrl = memory_governor.get_agent_control(pid)
    assert ctrl is not None
    assert ctrl["agent"] == "antigravity"
    assert ctrl["active"] is True
    assert ctrl["last_action"] == "pages/snapshot"
    memory_governor.clear_agent_control(pid)
    assert memory_governor.get_agent_control(pid) is None


def test_persistent_refs_across_sessions_and_new_primitives(tmp_path: Path) -> None:
    client = _FakeClient()
    client.upload_files = lambda pid, files, **kw: (client.calls.append(("upload", (kw.get("selector"), files))), {"uploaded_count": len(files)})[1]  # type: ignore[attr-defined]
    client.navigate_history = lambda pid, action, **kw: (client.calls.append(("history", action)), {"action": action, "navigated": True})[1]  # type: ignore[attr-defined]
    client.handle_dialog = lambda pid, **kw: (client.calls.append(("dialog", kw.get("accept"))), {"handled": True})[1]  # type: ignore[attr-defined]
    client.raw_cdp = lambda pid, method, **kw: (client.calls.append(("cdp", method)), {"method": method, "result": {}})[1]  # type: ignore[attr-defined]
    client.move_mouse = lambda pid, x, y, **kw: (client.calls.append(("move_mouse", (x, y))), {"moved": True})[1]  # type: ignore[attr-defined]
    client.drag = lambda pid, **kw: (client.calls.append(("drag", (kw.get("source_selector"), kw.get("target_selector")))), {"dragged": True})[1]  # type: ignore[attr-defined]
    client.download_scope = lambda pid, dl_dir, **kwargs: nullcontext(True)  # type: ignore[attr-defined]

    ref_file = tmp_path / "refs.json"
    # Turn 1: snapshot persists @1..@3 + active tab
    sess1 = MoltskinBrowserSession(client, profile_id="p1", pace=False, persist_refs=True, refs_store_path=ref_file)  # type: ignore[arg-type]
    snap = sess1.snapshot_text()
    assert "@1 a[link]" in snap
    assert ref_file.exists()

    # Turn 2: fresh session restores active tab and @1..@3 without re-snapshotting!
    sess2 = MoltskinBrowserSession(client, pace=False, persist_refs=True, refs_store_path=ref_file)  # type: ignore[arg-type]
    sess2.use_profile("research-us")
    assert sess2.active_target_id == "tab-1"
    sess2.click("@1")
    assert ("click", "a#more") in client.calls

    # New primitives work cleanly via run_script namespace
    f = tmp_path / "demo.txt"
    f.write_text("hi", encoding="utf-8")
    dl_dir = tmp_path / "dl"
    run_script(
        f"""
select_option("@2", "val-1")
upload("@2", {str(f)!r})
move_mouse(100, 200)
drag("@1", "@3")
handle_dialog(accept=False)
cdp("Page.getLayoutMetrics")
dl = wait_for_download(lambda: ({str(dl_dir / 'report.csv')!r} and open({str(dl_dir / 'report.csv')!r}, 'w').write('a,b')), save_dir={str(dl_dir)!r}, timeout=5)
assert dl["name"] == "report.csv"
go_back()
""",
        sess2,
    )
    assert ("fill", ("input[name='q']", "val-1")) in client.calls
    assert ("upload", ("input[name='q']", [str(f)])) in client.calls
    assert ("move_mouse", (100.0, 200.0)) in client.calls
    assert ("drag", ("a#more", "button.go")) in client.calls
    assert ("dialog", False) in client.calls
    assert ("cdp", "Page.getLayoutMetrics") in client.calls
    assert ("history", "back") in client.calls

    # Navigation clears cached refs for that tab
    with pytest.raises(BrowserCLIError) as exc_info:
        sess2.click("@1")
    assert exc_info.value.code == "INVALID_REF"





def test_last_selected_tab_and_document_refs_survive_separate_commands(tmp_path):
    client = _FakeClient()
    cache = tmp_path / "refs.json"

    def resume():
        return MoltskinBrowserSession(client, profile_id="p1", refs_store_path=cache)

    session = resume()
    session.snapshot_text()
    second = session.new_tab("https://example.org/b")["target_id"]
    next_round = resume()
    assert next_round.active_target_id == second
    with pytest.raises(BrowserCLIError, match="Unknown ref"):
        next_round.resolve_target("@1")
    next_round.use_tab("tab-1")
    assert resume().resolve_target("@1") == "a#more"

    # A navigation that outlives the CLI timeout can still replace the document.
    def slow(*args, **kwargs):
        raise TimeoutError("navigation pending")

    client.navigate = slow
    with pytest.raises(TimeoutError):
        next_round.open_or_reuse_tab("https://example.com/?next=1")
    following = resume()
    assert following.active_target_id == "tab-1"
    with pytest.raises(BrowserCLIError, match="Unknown ref"):
        following.resolve_target("@1")
    following.close_tab()
    assert resume().active_target_id == ""


def test_cache_preserves_legacy_ttl_and_rejects_changed_document(tmp_path):
    client = _FakeClient()
    cache = tmp_path / "refs.json"
    old = {"last_target_id": "tab-1", "targets": {"tab-1": {"refs": {"@1": {"selector": "#old"}}, "ts": time.time()}}}
    cache.write_text(json.dumps({"p1": old}))

    def resume():
        return MoltskinBrowserSession(client, profile_id="p1", refs_store_path=cache)

    assert resume().resolve_target("@1") == "#old"
    old["targets"]["tab-1"]["ts"] -= 2000
    cache.write_text(json.dumps({"p1": old}))
    with pytest.raises(BrowserCLIError, match="Unknown ref"):
        resume().resolve_target("@1")
    snapshot = client.snapshot
    url = "https://example.com/?private=test-fragment"
    client.snapshot = lambda *a, **kw: {**snapshot(*a, **kw), "url": url}
    client.pages["p1"][0]["url"] = url
    resume().snapshot_text()
    assert "private=test-fragment" not in cache.read_text()
    client.pages["p1"][0]["url"] = "https://example.com/after-login"
    restored = resume()
    assert restored.active_target_id == "tab-1"
    with pytest.raises(BrowserCLIError, match="Unknown ref"):
        restored.resolve_target("@1")


def test_ref_cache_write_failure_keeps_current_memory_but_not_other_tabs(tmp_path):
    store_path = tmp_path / "cache" / "refs.json"
    store_path.parent.touch()  # parent cannot be a directory
    session = MoltskinBrowserSession(_FakeClient(), profile_id="p1", refs_store_path=store_path)
    session.snapshot_text()
    session.use_tab("tab-1")
    assert session.resolve_target("@1") == "a#more"
    session.use_tab("tab-2")
    with pytest.raises(BrowserCLIError, match="Unknown ref"):
        session.resolve_target("@1")


def test_concurrent_ref_updates_keep_unrelated_targets_and_profiles(tmp_path):
    path = tmp_path / "refs.json"
    path.write_text(json.dumps({"p0": "damaged", "p1": {"targets": {"other": 19, "older": {"ts": "invalid"}}}}))
    def save(index):
        _RefCacheStore(path).select_target(f"p{index % 2}", str(index), refs={"@1": {"selector": f"#{index}"}})
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(save, range(32)))
    result = json.loads(path.read_text())
    for index in range(32):
        assert result[f"p{index % 2}"]["targets"][str(index)]["refs"]["@1"]["selector"] == f"#{index}"

def test_implicit_navigation_keeps_receipt_target_and_discards_old_refs(tmp_path):
    client = _FakeClient()
    store = tmp_path / "refs.json"
    client.navigate_history = lambda pid, action, **kw: {"target_id": "tab-1", "navigated": True}
    session = MoltskinBrowserSession(client, profile_id="p1", refs_store_path=store)
    assert session.active_target_id == ""
    session.go_back()
    assert session.active_target_id == "tab-1"
    session.snapshot_text()
    second = session.new_tab("https://example.org/b")["target_id"]
    client.activate_page = lambda pid, tid: {"target_id": tid}
    session.activate_tab("tab-1")
    assert session.resolve_target("@1") == "a#more"
    session.activate_tab(second)
    with pytest.raises(BrowserCLIError, match="Unknown ref"):
        session.resolve_target("@1")
    assert MoltskinBrowserSession(client, profile_id="p1", refs_store_path=store).active_target_id == second
