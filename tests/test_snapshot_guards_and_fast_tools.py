"""Tests for isolated-world snapshot refs, freshness/occlusion guards, rAF settle, and viewport defaults."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
from threading import Thread
from typing import Any

import pytest

from chromium.native import default_binary
from moltskin._platforms import current
from moltskin.services.core import agent as side_agent, cdp, cdp_async, cdp_common
from moltskin.services.core.agent_tools import gates, page_tools


def test_snap_ref_hint_preserves_publish_gate_and_bounds_size():
    ref = "snap-ref:deadbeef:1:1:12345678"
    cdp_common.remember_snapshot_refs([
        {"ref": ref, "selector": "#btn-publish-post", "label": "立即发布"},
    ])
    assert gates._is_high_impact_or_publish("click_element", {"selector": ref}) is True
    assert gates._is_high_impact_or_publish(
        "run_browser_steps",
        {"steps": [{"action": "click", "target": ref}]},
    ) is True

    # Evicts oldest entries once above _SNAP_REF_HINT_MAX.
    bulk = [
        {"ref": f"snap-ref:deadbeef:2:{i}:abcdef01", "selector": f"#b{i}", "label": f"Item {i}"}
        for i in range(cdp_common._SNAP_REF_HINT_MAX + 32)
    ]
    cdp_common.remember_snapshot_refs(bulk)
    assert cdp_common.lookup_snapshot_ref_hint(ref) == ""
    assert "Item 543" in cdp_common.lookup_snapshot_ref_hint(bulk[-1]["ref"])


def test_page_tools_default_viewport_preview_skip_and_settle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    snap_calls: list[dict[str, Any]] = []
    settle_calls: list[dict[str, Any]] = []
    shot_calls: list[tuple[str, str]] = []
    live_active = {"value": False}

    class _Relay:
        is_alive = True

        @property
        def has_ws_clients(self) -> bool:
            return live_active["value"]

    monkeypatch.setattr(side_agent, "_running_profile_dir", lambda pid: tmp_path)
    monkeypatch.setattr(side_agent, "_profile_brief", lambda pid: {"id": pid, "name": "Demo", "seq": 1})
    monkeypatch.setattr(side_agent, "upsert_window_memory", lambda *a, **kw: {"profile": {"id": "pf_1", "seq": 1}})
    monkeypatch.setattr(
        side_agent,
        "_capture_preview_jpeg",
        lambda pid, target_id="": (shot_calls.append((pid, target_id)) or "data:image/jpeg;base64,ok"),
    )
    monkeypatch.setattr(page_tools.live_view.live_manager, "ensure_passive_ready", lambda *a, **kw: None)
    monkeypatch.setattr(page_tools.live_view.live_manager, "get_last_cursor", lambda pid: None)
    monkeypatch.setattr(page_tools.live_view.live_manager, "get", lambda pid: _Relay())
    monkeypatch.setattr(
        cdp,
        "snapshot",
        lambda pdir, **kw: (
            snap_calls.append(dict(kw))
            or {"target_id": "t1", "url": "https://x.com/home", "title": "Home", "elements": [], "text": "hi"}
        ),
    )
    monkeypatch.setattr(
        cdp,
        "click",
        lambda pdir, selector=None, **kw: {
            "target_id": "t1",
            "clicked": True,
            "humanized": kw.get("humanize_input") != "fast",
            "is_combobox": selector == "#combo",
        },
    )
    monkeypatch.setattr(
        cdp,
        "press_key",
        lambda pdir, key, **kw: {"target_id": "t1", "pressed": key, "humanized": kw.get("humanize_input") != "fast"},
    )
    monkeypatch.setattr(
        page_tools.social_accounts,
        "paste_as_human_typing",
        lambda pdir, text, **kw: {
            "target_id": "t1",
            "typed": True,
            "humanized": kw.get("humanize_input") != "fast",
            "is_combobox": kw.get("selector") == "#combo",
        },
    )
    monkeypatch.setattr(
        cdp,
        "wait_settle",
        lambda pdir, **kw: (settle_calls.append(dict(kw)) or True),
    )

    # Default snapshot_page passes scope="viewport"; explicit "all" omits scope override.
    page_tools._tool_snapshot_page({"profile_id": "pf_1"})
    assert snap_calls[-1]["scope"] == "viewport"
    assert len(shot_calls) == 1  # x.com resolves to human + live inactive -> captures preview

    page_tools._tool_snapshot_page({"profile_id": "pf_1", "scope": "all"})
    assert "scope" not in snap_calls[-1]

    # Fast mode skips redundant screenshot even when Live View is inactive.
    shot_calls.clear()
    out_fast = page_tools._tool_click_element({"profile_id": "pf_1", "selector": "#ok", "input_mode": "fast"})
    assert out_fast["preview_image"] is None
    assert shot_calls == []
    assert settle_calls[-1] == {"target_id": "t1", "max_ms": 50}

    # Human mode without Live View still captures preview, and uses rAF settle (50ms normal / 200ms combobox).
    out_human = page_tools._tool_press_key({"profile_id": "pf_1", "key": "Tab", "input_mode": "human"})
    assert out_human["preview_image"] == "data:image/jpeg;base64,ok"
    assert settle_calls[-1] == {"target_id": "t1", "max_ms": 50}

    page_tools._tool_type_text_human({"profile_id": "pf_1", "selector": "#combo", "text": "NYC", "input_mode": "human"})
    assert settle_calls[-1] == {"target_id": "t1", "max_ms": 200, "combobox_selector": "#combo"}

    # When Live View is active, even human mode skips per-step synchronous screenshots; explicit screenshot_page still runs.
    live_active["value"] = True
    shot_calls.clear()
    assert page_tools._tool_snapshot_page({"profile_id": "pf_1"})["preview_image"] is None
    assert page_tools._tool_click_element({"profile_id": "pf_1", "selector": "#ok", "input_mode": "human"})["preview_image"] is None
    assert shot_calls == []
    explicit = page_tools._tool_screenshot_page({"profile_id": "pf_1"})
    assert explicit["preview_image"] == "data:image/jpeg;base64,ok"
    assert len(shot_calls) == 1


@contextmanager
def _serve_page():
    html = b"""<!doctype html><html><head><meta charset="utf-8"><title>Guards</title>
    <style>#ov{display:none;position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.4)}#ov.on{display:block}</style>
    </head><body>
      <div id="wrap"><button id="act">Save</button></div>
      <input id="inp" type="text" aria-label="Note">
      <input id="ro" type="text" readonly value="fixed">
      <button id="dis" disabled>Locked</button>
      <select id="sel"><option value="a">A</option><option value="b">B</option><option value="x" disabled>X</option></select>
      <div id="sh"></div>
      <div id="ov"></div>
      <script>
        window.__hit = { act: 0, sh: 0, ov: 0 };
        document.getElementById('act').addEventListener('click', () => window.__hit.act++);
        document.getElementById('ov').addEventListener('click', () => window.__hit.ov++);
        const sr = document.getElementById('sh').attachShadow({ mode: 'open' });
        sr.innerHTML = '<button id="sbtn">Inner</button>';
        sr.getElementById('sbtn').addEventListener('click', () => window.__hit.sh++);
      </script>
    </body></html>"""

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), H) as srv:
        t = Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            yield srv.server_port
        finally:
            srv.shutdown()
            t.join()


@pytest.mark.skipif(os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1", reason="requires native Chromium")
@pytest.mark.parametrize("use_async", [False, True], ids=["sync", "async"])
def test_native_snap_ref_guards_and_zero_main_world_pollution(tmp_path: Path, use_async: bool):
    binary = current.resolve_chromium_binary(Path(os.getenv("MOLTSKIN_CHROMIUM_BINARY") or default_binary()))
    with _serve_page() as port:
        url = f"http://127.0.0.1:{port}/"
        proc = subprocess.Popen(
            [
                str(binary),
                f"--user-data-dir={tmp_path}",
                "--remote-debugging-port=0",
                "--headless=new",
                "--window-size=1280,720",
                "--no-first-run",
                "--no-default-browser-check",
                *current.disposable_keychain_args(),
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            def inv(name: str, *args: Any, **kw: Any) -> Any:
                fn = getattr(cdp_async if use_async else cdp, name)
                return asyncio.run(fn(tmp_path, *args, **kw)) if use_async else fn(tmp_path, *args, **kw)

            tab = inv("navigate", url, wait_until="load")["target_id"]
            keys_before = set(inv("evaluate", "Object.getOwnPropertyNames(window)", target_id=tab)["result"])

            snap = inv("snapshot", target_id=tab, scope="viewport")
            by_sel = {e["selector"]: e for e in snap["elements"]}
            assert snap["page_key"]
            assert by_sel["#act"]["ref"].startswith("snap-ref:")

            # Normal click + fill (twice on same ref: value change must NOT invalidate ref) + select + shadow click.
            inv("click", by_sel["#act"]["ref"], target_id=tab, humanize_input="fast")
            inv("fill", by_sel["#inp"]["ref"], "hello", target_id=tab, humanize_input="fast")
            inv("fill", by_sel["#inp"]["ref"], "world", target_id=tab, humanize_input="fast")
            sel_res = inv("fill", by_sel["#sel"]["ref"], "b", target_id=tab, humanize_input="fast")
            assert sel_res["verified"] is True
            sh_el = next(e for e in snap["elements"] if e["label"] == "Inner")
            inv("click", sh_el["ref"], target_id=tab, humanize_input="fast")
            assert inv("evaluate", "window.__hit", target_id=tab)["result"] == {"act": 1, "sh": 1, "ov": 0}

            # Zero main-world pollution.
            keys_after = set(inv("evaluate", "Object.getOwnPropertyNames(window)", target_id=tab)["result"])
            assert keys_after - keys_before == set()

            # Disabled & readonly via raw CSS selector.
            with pytest.raises(cdp.CDPError) as e_dis:
                inv("click", "#dis", target_id=tab, humanize_input="fast")
            assert e_dis.value.code == "ELEMENT_DISABLED"

            with pytest.raises(cdp.CDPError) as e_ro:
                inv("fill", "#ro", "nope", target_id=tab, humanize_input="fast")
            assert e_ro.value.code == "NOT_EDITABLE"

            # Modal occlusion blocks both normal ref and shadow DOM ref without hitting overlay.
            inv("evaluate", "document.getElementById('ov').classList.add('on')", target_id=tab)
            for tgt in (by_sel["#act"]["ref"], "#act", sh_el["ref"]):
                with pytest.raises(cdp.CDPError) as e_occ:
                    inv("click", tgt, target_id=tab, humanize_input="fast")
                assert e_occ.value.code == "ELEMENT_OCCLUDED"
            assert inv("evaluate", "window.__hit.ov", target_id=tab)["result"] == 0
            inv("evaluate", "document.getElementById('ov').classList.remove('on')", target_id=tab)

            # Label mutation -> STALE_ELEMENT_REF.
            inv("evaluate", "document.getElementById('act').textContent = 'Delete'", target_id=tab)
            with pytest.raises(cdp.CDPError) as e_lbl:
                inv("click", by_sel["#act"]["ref"], target_id=tab, humanize_input="fast")
            assert e_lbl.value.code == "STALE_ELEMENT_REF"

            # DOM detach/replacement with identical id & text -> STALE_ELEMENT_REF.
            snap2 = inv("snapshot", target_id=tab, scope="viewport")
            ref2 = next(e["ref"] for e in snap2["elements"] if e["selector"] == "#act")
            inv("evaluate", "document.getElementById('wrap').innerHTML = '<button id=\"act\">Delete</button>'", target_id=tab)
            with pytest.raises(cdp.CDPError) as e_det:
                inv("click", ref2, target_id=tab, humanize_input="fast")
            assert e_det.value.code == "STALE_ELEMENT_REF"

            # SPA pushState invalidates ref -> STALE_ELEMENT_REF.
            snap3 = inv("snapshot", target_id=tab, scope="viewport")
            ref3 = next(e["ref"] for e in snap3["elements"] if e["selector"] == "#act")
            inv("evaluate", "history.pushState({}, '', '/next')", target_id=tab)
            with pytest.raises(cdp.CDPError) as e_spa:
                inv("click", ref3, target_id=tab, humanize_input="fast")
            assert e_spa.value.code == "STALE_ELEMENT_REF"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
