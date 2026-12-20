"""Offline regression tests for modernized web panel behavior (IME safety, dialog light-dismiss, profileSeq cache, CSS/JS primitives)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"


def _extract_js_function(source: str, name: str) -> str:
    """Extract a top-level function declaration by brace matching."""
    match = re.search(rf"^function\s+{re.escape(name)}\s*\([^)]*\)\s*\{{", source, re.M)
    assert match is not None, f"Could not find function {name}"
    idx = match.end() - 1
    depth = 0
    for pos in range(idx, len(source)):
        ch = source[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[match.start() : pos + 1]
    raise AssertionError(f"Unclosed braces in function {name}")


def test_ime_enter_handlers_guard_is_composing_and_key_code_229():
    scraper_js = ROOT / "moltskin" / "plugins" / "scraper" / "web" / "js" / "ws-scraper.js"
    targets = [
        (WEB_DIR / "js" / "live-view.js", '$("liveUrlInput").addEventListener("keydown"'),
        (WEB_DIR / "js" / "settings.js", '$("extStoreInput").addEventListener("keydown"'),
        (scraper_js, '$("scraperTargetUrl")?.addEventListener("keydown"'),
        (scraper_js, '$("scraperTaskPrompt")?.addEventListener("keydown"'),
        (scraper_js, '$("sjAddCustomFieldInput")?.addEventListener("keydown"'),
        (WEB_DIR / "workbench.html", 'element("quickUrl").addEventListener("keydown"'),
        (WEB_DIR / "js" / "core.js", '$("promptInput").addEventListener("keydown"'),
        (WEB_DIR / "js" / "agent.js", '$("agentInput").addEventListener("keydown"'),
        (WEB_DIR / "js" / "proxies.js", '$("quickTagsInput")?.addEventListener("keydown"'),
        (WEB_DIR / "js" / "proxies.js", '$("quickGroupNewInput")?.addEventListener("keydown"'),
    ]
    for path, anchor in targets:
        text = path.read_text(encoding="utf-8")
        pos = text.find(anchor)
        assert pos != -1, f"Missing listener anchor {anchor!r} in {path}"
        snippet = text[pos : pos + 260]
        assert "isComposing" in snippet, f"Missing isComposing guard for {anchor} in {path}"
        assert "229" in snippet, f"Missing keyCode 229 Safari IME guard for {anchor} in {path}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required to execute JS regression checks")
def test_profile_seq_ordering_cache_and_invalidation():
    core_js = (WEB_DIR / "js" / "core.js").read_text(encoding="utf-8")
    seq_block_start = core_js.index("let _profileSeqCacheList = null;")
    seq_block_end = core_js.index("\nlet toastTimer;", seq_block_start)
    seq_block = core_js[seq_block_start:seq_block_end]

    script = f"""
const state = {{ profiles: [] }};
{seq_block}

const original = [
  {{ id: "b", sort_order: 0, created_at: "2026-01-02T00:00:00Z" }},
  {{ id: "a", sort_order: 2, created_at: "2026-01-03T00:00:00Z" }},
  {{ id: "c", sort_order: 1, created_at: "2026-01-04T00:00:00Z" }},
  {{ id: "d", sort_order: 0, created_at: "2026-01-01T00:00:00Z" }},
];
state.profiles = original;
const ordered = orderedProfilesList();
if (original[0].id !== "b") throw new Error("orderedProfilesList mutated source array");
const initialIds = ordered.map(p => p.id);
const initialSeqs = {{ a: profileSeq("a"), b: profileSeq("b"), c: profileSeq("c"), d: profileSeq("d"), missing: profileSeq("z") }};

// Mutate sort_order in place and invalidate explicitly (matches drag-reorder path)
state.profiles[1].sort_order = 1;
state.profiles[2].sort_order = 2;
invalidateProfileSeqCache();
const reorderedSeqs = {{ a: profileSeq("a"), c: profileSeq("c") }};

// Replace state.profiles reference without explicit invalidation (matches refresh path)
state.profiles = [
  {{ id: "x", sort_order: 0, created_at: "2026-01-05T00:00:00Z" }},
  {{ id: "y", sort_order: 1, created_at: "2026-01-06T00:00:00Z" }},
];
const refreshedSeqs = {{ x: profileSeq("x"), y: profileSeq("y"), old: profileSeq("a") }};

console.log(JSON.stringify({{ initialIds, initialSeqs, reorderedSeqs, refreshedSeqs }}));
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    assert data["initialIds"] == ["c", "a", "d", "b"]
    assert data["initialSeqs"] == {"a": 2, "b": 4, "c": 1, "d": 3, "missing": ""}
    assert data["reorderedSeqs"] == {"a": 1, "c": 2}
    assert data["refreshedSeqs"] == {"x": 2, "y": 1, "old": ""}


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required to execute JS regression checks")
def test_dialog_light_dismiss_fallback_and_declarative_markup(builtin_plugins):
    from moltskin.services.core.web_templates import render_index_html

    rendered = render_index_html(WEB_DIR)
    assert 'id="mobileNavDrawer" closedby="any"' in rendered
    assert 'id="mobileNavClose" type="button" commandfor="mobileNavDrawer" command="close"' in rendered
    assert 'id="scliDrawer" closedby="any"' in rendered

    modals_css = (WEB_DIR / "styles" / "modals.css").read_text(encoding="utf-8")
    assert "dialog::backdrop { overflow: hidden; overscroll-behavior: contain; }" in modals_css

    core_js = (WEB_DIR / "js" / "core.js").read_text(encoding="utf-8")
    fn_src = _extract_js_function(core_js, "bindDialogLightDismissFallback")

    script = f"""
{fn_src}

function makeDialog() {{
  const listeners = {{}};
  let closed = 0;
  return {{
    closedCount: () => closed,
    listenerTypes: () => Object.keys(listeners),
    getBoundingClientRect: () => ({{ left: 100, right: 300, top: 100, bottom: 300 }}),
    addEventListener(type, fn) {{ listeners[type] = fn; }},
    emit(type, ev) {{ listeners[type]?.(ev); }},
    close() {{ closed += 1; }},
  }};
}}

// 1. Native closedBy present -> no fallback listeners attached
globalThis.HTMLDialogElement = {{ prototype: {{ closedBy: "any" }} }};
const nativeDlg = makeDialog();
bindDialogLightDismissFallback(nativeDlg);
if (nativeDlg.listenerTypes().length !== 0) throw new Error("attached listeners despite native closedBy");

// 2. Native closedBy absent (Safari) -> outside press+release closes, drag-out and inside clicks do not
globalThis.HTMLDialogElement = {{ prototype: {{}} }};
const safariDlg = makeDialog();
bindDialogLightDismissFallback(safariDlg);

// Inside click
safariDlg.emit("pointerdown", {{ clientX: 150, clientY: 150 }});
safariDlg.emit("pointerup", {{ clientX: 150, clientY: 150 }});
if (safariDlg.closedCount() !== 0) throw new Error("inside click closed dialog");

// Drag starting inside and releasing on backdrop
safariDlg.emit("pointerdown", {{ clientX: 150, clientY: 150 }});
safariDlg.emit("pointerup", {{ clientX: 20, clientY: 20 }});
if (safariDlg.closedCount() !== 0) throw new Error("text-selection drag to backdrop closed dialog");

// True outside click (press and release outside)
safariDlg.emit("pointerdown", {{ clientX: 20, clientY: 20 }});
safariDlg.emit("pointerup", {{ clientX: 25, clientY: 25 }});
if (safariDlg.closedCount() !== 1) throw new Error("outside click did not close dialog");
"""
    subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required to check JS syntax")
def test_modern_css_and_workbench_timeout_primitives():
    layout_css = (WEB_DIR / "styles" / "layout.css").read_text(encoding="utf-8")
    tokens_css = (WEB_DIR / "styles" / "tokens.css").read_text(encoding="utf-8")
    agent_css = (WEB_DIR / "styles" / "agent.css").read_text(encoding="utf-8")
    agent_js = (WEB_DIR / "js" / "agent.js").read_text(encoding="utf-8")
    workbench_html = (WEB_DIR / "workbench.html").read_text(encoding="utf-8")

    assert ".choose-multi-item:has(input:checked)" in layout_css
    assert ".module-check-item:has(input:checked)" in layout_css
    assert ".gmem-row:has(input:checked)" in tokens_css
    assert "field-sizing: content;" in agent_css
    assert 'CSS.supports("field-sizing", "content")' in agent_js
    assert "AbortSignal.timeout(8000)" in workbench_html

    js_blocks = [
        m.group(2)
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", workbench_html, re.S)
        if "application/json" not in m.group(1)
    ]
    assert len(js_blocks) == 1
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=True) as tmp:
        tmp.write(js_blocks[0])
        tmp.flush()
        subprocess.run(["node", "--check", tmp.name], check=True)
