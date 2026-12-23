"""Code-driven CLI & batch runtime for external AI agents (Claude Code, Codex, Antigravity, Cursor).

Design inspired by ego(lite)'s token-efficient heredoc + snapshot/@ref workflow,
extended with Moltskin's multi-profile isolation, per-profile proxy, and multi-version
open-source Chromium kernels (159 / 158 / 156). Completely decoupled from Moltskin's
built-in AI Agent (`/api/v1/agent/*`) so external and built-in agents never conflict.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import base64
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any
import unicodedata
from urllib.parse import urlparse

from moltskin.client import MoltskinClient, MoltskinError, detect_caller_agent
from moltskin.input_mode import InputMode, normalize_input_mode, parse_request_input_mode, resolve_input_mode

ROOT = Path(__file__).resolve().parents[1]
SKILL_SOURCE_DIR = ROOT / "skills" / "moltskin-browser"

_REF_RE = re.compile(r"^@e?(\d+)$")

_TRANSIENT_CODES = {
    "ELEMENT_NOT_FOUND",
    "ELEMENT_DETACHED",
    "ELEMENT_NOT_VISIBLE",
    "NODE_NOT_FOUND",
    "EXECUTION_CONTEXT_DESTROYED",
    "TARGET_BUSY",
    "TIMEOUT",
    "SNAPSHOT_UNAVAILABLE",
}

_TRANSIENT_HTTP_STATUSES = {408, 429, 502, 503, 504}


class BrowserCLIError(RuntimeError):
    """Structured error with transient vs. permanent classification."""

    def __init__(self, code: str, message: str, *, transient: bool = False):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.transient = transient


API_SCHEMA: dict[str, dict[str, str]] = {
    "profiles": {
        "use_default_browser(focus=False)": (
            "Select and launch the personal Default Main Browser ('个人浏览器'). Called automatically when --profile is omitted."
        ),
        "list_profiles()": "List isolated Moltskin panel profiles (id, name, running, is_default_browser, proxy_id, kernel_version).",
        "create_profile(name, os_family='auto', kernel='', proxy='', proxy_id=None, group_id=None, tags=None, remark='', startup_urls=None, launch=True)": (
            "Explicitly create a new fingerprint profile in the control panel (and optionally launch & select it)."
        ),
        "use_profile(name_or_id, create=True, kernel='', proxy='', os_family='auto')": (
            "Select an existing panel profile (or auto-create if create=True) and launch it. Never touches built-in Agent state."
        ),
        "stop_profile(profile_id=None)": "Stop the active or specified profile.",
    },
    "tabs": {
        "list_tabs()": "List open tabs in the active profile.",
        "open_or_reuse_tab(url, wait=True, timeout=20.0)": (
            "Reuse an existing tab matching url/origin (or about:blank), or open a new tab, activate it, and navigate."
        ),
        "new_tab(url='about:blank')": "Open a new tab and make it active.",
        "use_tab(target_id)": "Switch active tab handle by target_id and restore its cached @N refs.",
        "activate_tab(target_id=None)": "Bring the tab active inside Chromium (without stealing OS window focus).",
        "close_tab(target_id=None)": "Close the active or specified tab.",
        "go_back(timeout=15.0) / go_forward(timeout=15.0) / reload(timeout=15.0)": "Navigate browser history or reload the active tab.",
    },
    "inspect": {
        "snapshot_text(max_elements=80, include_text=True, text_limit=2400, scope='all')": (
            "Compact page digest with persistent @1/@2/... refs (pierces open Shadow DOM & same-origin iframes; scope='all'|'viewport')."
        ),
        "js(expression, isolated=True, await_promise=True)": (
            "Evaluate JavaScript in the active tab (defaults to isolated world to avoid main-world probes)."
        ),
        "screenshot(path=None, full_page=False)": "Save PNG screenshot to disk and return the file path.",
        "capture_network_json(url, url_patterns, timeout=8.0, min_captures=1, max_captures=6)": (
            "Navigate and passively capture matching JSON XHR/Fetch responses without Runtime.enable."
        ),
        "cdp(method, params=None, browser_level=False)": (
            "Raw safe CDP escape hatch (enforces stealth policy: blocks Runtime/Debugger/Console.enable)."
        ),
    },
    "interact": {
        "click(target=None, x=None, y=None, button='left', click_count=1, humanize=None, speed=1.0, dialog=None, prompt_text='', retries=3)": (
            "Click @N, a locator, selector, or (x, y). Follows session input_mode (default 'auto': biometric on social/high-risk sites, fast on normal tasks) unless humanize=True/False/'fast'/'human'. "
            "Returns new tabs in popups. Pass dialog='accept'|'dismiss' for an expected dialog."
        ),
        "fill(target, value, clear=True, submit=False, humanize=None, speed=1.0, retries=3)": (
            "Fill input/textarea/select resolved via @N, loc=..., or selector (with post-fill verification & recovery)."
        ),
        "select_option(target, value, humanize=None, retries=3)": "Select a <select> option by value or visible label.",
        "upload(target, files)": "Upload one or more local file paths into an <input type='file'>.",
        "hover(target=None, x=None, y=None, humanize=None, speed=1.0, retries=2)": "Hover over element or (x, y) coordinates.",
        "move_mouse(x, y, humanize=None, speed=1.0)": "Move mouse cursor to viewport (x, y) coordinates.",
        "drag(source=None, target=None, source_x=None, source_y=None, target_x=None, target_y=None, humanize=None, speed=1.0)": (
            "Drag and drop between two selectors/@N refs or (x, y) coordinate pairs."
        ),
        "press(key, humanize=None, speed=1.0)": "Press keyboard key (e.g. 'Enter', 'Escape', 'Tab', 'Backspace').",
        "scroll(delta_y=600, delta_x=0, target=None, x=None, y=None, humanize=None, speed=1.0)": "Scroll the active page or a specific container.",
        "handle_dialog(accept=True, prompt_text='')": "Accept or dismiss an already-open JS alert/confirm/prompt dialog.",
        "wait_for_download(action, save_dir=None, timeout=30.0, humanize=None)": (
            "Configure download directory, invoke action (callable or target to click), wait for completion, and return {path, name, size}."
        ),
        "wait_for(selector=None, text=None, url_contains=None, state='visible', timeout=15.0)": (
            "Wait for a selector (visible, attached or hidden), page text or URL substring."
        ),
        "wait_for_human(reason='请完成人工验证', url_contains=None, selector=None, text=None, timeout=180.0)": (
            "Notify user to handle 2FA/login/CAPTCHA in the visible window and auto-resume once condition is met."
        ),
    },
    "social": {
        "get_totp(platform='')": "Generate the current 6-digit RFC 6238 2FA TOTP code for the active profile.",
        "autofill(submit=False, platform='', speed=1.15)": "Detect visible login/2FA inputs on the active page and human-type saved credentials.",
        "autofill_email_otp(submit=False, timeout_sec=12.0)": "Fetch and fill the latest email verification code bound to the active profile.",
        "autofill_sms_otp(submit=False, timeout_sec=10.0)": "Fetch and fill the latest SMS verification code bound to the active profile.",
        "paste_human(text, target=None, clear=False, submit=False, speed=1.2)": "Type text character-by-character with biometric cadence (no Ctrl+V paste event).",
        "warmup(preset='social_global', urls=None, dwell_seconds=2.0, scroll_rounds=2)": "Run Cookie Robot warm-up ('social_global', 'ecommerce_us', 'tech_creator', or custom urls).",
        "broadcast(action='navigate', profiles=None, url='', text='', texts_per_window=None, selector='', delta_y=500.0, clear=False, submit=False, speed=1.3)": "Synchronize an action ('navigate', 'paste_same', 'paste_unique', 'scroll') across multiple open windows.",
        "arrange_windows(layout='grid', profiles=None, columns=0)": "Tile or cascade open browser windows ('grid', 'horizontal', or 'cascade').",
        "stage_social_media(file_path)": "Ingest a local video/image into Moltskin's media vault and return its /api/v1/social-ops/media/... URL.",
        "schedule_social_post(title, content_body='', media_paths=None, media_urls=None, profile='', platform='TikTok', scheduled_at='', target_url='', jitter_minutes=12, slice_duration_min=10, swap_out_after=True, publish_mode='auto', run_now=False)": "Push a video/image post into the Social Calendar (optional run_now=True to execute immediately).",
        "fanout_social_post(title, profiles, content_body='', media_paths=None, media_urls=None, platform='', scheduled_at='', target_url='', stagger_minutes=15, jitter_minutes=12, auto_match_platform=True, slice_duration_min=10, swap_out_after=True, publish_mode='auto')": "Fan out one post across multiple windows with automatic staggered scheduling.",
        "batch_schedule_social_posts(items, profile='', platform='TikTok', start_at='', interval_minutes=720, jitter_minutes=12, swap_out_after=True, publish_mode='auto')": "Batch-schedule multiple posts with staggered intervals (auto-stages media_paths).",
        "list_social_calendar(month='', profile='', status='all')": "List scheduled or completed Social Calendar tasks.",
        "run_social_calendar_task(task_id)": "Immediately execute a scheduled Social Calendar task inside a managed time-slice.",
    },
    "util": {
        "log(*args)": "Print structured message to stdout.",
        "help(topic='')": "Print API reference (topics: profiles, tabs, inspect, interact, social, util).",
        "sleep(seconds)": "Pause briefly between steps.",
        "set_input_mode(mode)": "Set input mode: 'auto' (social/high-risk biometric, normal fast), 'fast', or 'human'.",
        "set_pace(enabled)": "Override randomized inter-action human pacing on/off.",
    },
}


def format_api_help(topic: str = "") -> str:
    topic_norm = (topic or "").strip().lower()
    if topic_norm and topic_norm in API_SCHEMA:
        sections = {topic_norm: API_SCHEMA[topic_norm]}
    else:
        sections = API_SCHEMA
    lines = ["Moltskin Browser Batch API (stdin heredoc helpers):"]
    for sec, entries in sections.items():
        lines.append(f"\n[{sec}]")
        for sig, desc in entries.items():
            lines.append(f"  {sig}")
            lines.append(f"    {desc}")
    lines.append(
        "\nTarget locators: @1 (from snapshot_text), loc=css:..., loc=text:..., "
        "loc=role:button:Submit, loc=href:..., or raw CSS selector."
    )
    return "\n".join(lines)


def _find_profile_by_ref(client: MoltskinClient, needle: str) -> dict[str, Any] | None:
    """Paginated lookup of a profile by exact ID, exact name, or case-insensitive name."""
    clean = (needle or "").strip()
    if not clean:
        return None
    page = 1
    page_size = 200
    folded = clean.lower()
    fallback = None
    last_id = None
    while True:
        profiles = client.list_profiles(identity_only=True, page=page, page_size=page_size)
        for profile in profiles:
            if profile.get("id") == clean or profile.get("name") == clean:
                return profile
            if fallback is None and str(profile.get("name") or "").lower() == folded:
                fallback = profile
        if len(profiles) < page_size:
            if fallback is None and hasattr(client, "get_default_browser"):
                if clean == "pf_default_personal" or folded in ("个人浏览器", "personal browser"):
                    try:
                        db_state = client.get_default_browser()
                        db_prof = db_state.get("profile") if isinstance(db_state, dict) else None
                        if isinstance(db_prof, dict) and db_prof.get("id"):
                            return db_prof
                    except Exception:  # noqa: BLE001
                        pass
            return fallback
        if profiles[-1]["id"] == last_id:
            raise BrowserCLIError("PROFILE_LIST_CHANGED", "Unable to finish paging profiles.", transient=True)
        last_id = profiles[-1]["id"]
        page += 1


def _resolve_profile_id(client: MoltskinClient, name_or_id: str) -> str:
    clean = (name_or_id or "").strip()
    if not clean:
        raise BrowserCLIError("INVALID_PROFILE", "Profile name or ID must not be empty.", transient=False)
    matched = _find_profile_by_ref(client, clean)
    if matched is None:
        raise BrowserCLIError("PROFILE_NOT_FOUND", f"Profile '{clean}' not found.", transient=False)
    return str(matched["id"])


def _split_csv_args(raw_values: list[str] | None) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for raw in raw_values or []:
        for part in str(raw or "").split(","):
            val = part.strip()
            if val and val not in seen:
                seen.add(val)
                items.append(val)
    return items


def _resolve_profile_ids(client: MoltskinClient, refs: list[str] | None) -> list[str]:
    resolved: list[str] = []
    seen: set[str] = set()
    for ref in _split_csv_args(refs):
        pid = _resolve_profile_id(client, ref)
        if pid not in seen:
            seen.add(pid)
            resolved.append(pid)
    return resolved


def _call_social_calendar(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except MoltskinError as exc:
        if exc.status == 404 and (exc.code in ("HTTP_404", "PLUGIN_DISABLED") or exc.message == "Not Found"):
            raise BrowserCLIError(
                "SOCIAL_PLUGIN_DISABLED",
                "Social Operations workbench plugin ('social') is not enabled. "
                "Enable '社媒运营工作台' in Extensions Center (or POST /api/v1/plugins/social/enable).",
                transient=False,
            ) from exc
        raise


def _read_text_arg(inline: str | None, file_path: str | None, *, allow_stdin: bool = False) -> str:
    if inline is not None:
        return inline
    if file_path:
        return Path(file_path).expanduser().read_text(encoding="utf-8")
    if allow_stdin and not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad_cell(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _format_social_calendar_table(tasks: list[dict[str, Any]]) -> str:
    if not tasks:
        return "(no scheduled social tasks)"
    headers = ("ID", "STATUS", "PLATFORM", "SCHEDULED", "PROFILE", "TITLE")
    rows = [
        (
            str(t.get("id") or ""),
            str(t.get("status") or ""),
            str(t.get("platform") or ""),
            str(t.get("scheduled_at") or "")[:16],
            str(t.get("profile_name") or t.get("profile_id") or "")[:20],
            str(t.get("title") or "")[:40],
        )
        for t in tasks
    ]
    widths = [max(_display_width(h), *(_display_width(r[i]) for r in rows)) for i, h in enumerate(headers)]
    sep = "  ".join("-" * w for w in widths)
    out = ["  ".join(_pad_cell(h, widths[i]) for i, h in enumerate(headers)), sep]
    for r in rows:
        out.append("  ".join(_pad_cell(r[i], widths[i]) for i in range(len(headers))))
    return "\n".join(out)


def _is_transient_error(exc: Exception) -> bool:
    if isinstance(exc, BrowserCLIError):
        return exc.transient
    if isinstance(exc, MoltskinError):
        if exc.code == "UNEXPECTED_DIALOG":
            return False
        if exc.status in _TRANSIENT_HTTP_STATUSES:
            return True
        code = (exc.code or "").upper()
        if code in _TRANSIENT_CODES:
            return True
        msg = (exc.message or "").lower()
        return any(
            kw in msg
            for kw in (
                "not found",
                "detached",
                "not visible",
                "timed out",
                "timeout",
                "context was destroyed",
                "temporarily unavailable",
            )
        )
    return False


def _same_tab_url(url_a: str, url_b: str) -> bool:
    if url_a == url_b:
        return True
    a, b = urlparse(url_a), urlparse(url_b)
    if a.scheme.lower() in ("http", "https") and a.scheme.lower() == b.scheme.lower():
        if a.netloc.lower() != b.netloc.lower():
            return False
        if not any(c in url_a or c in url_b for c in "?#"):
            return (a.path.rstrip("/") or "/") == (b.path.rstrip("/") or "/")
        # Chromium inserts "/" before a query or fragment on a bare origin.
        # Never strip a slash from the query or fragment itself.
        return (
            (a.path or "/") == (b.path or "/")
            and a.params == b.params
            and a.query == b.query
            and a.fragment == b.fragment
        )
    if not any(c in url_a or c in url_b for c in "?#"):
        return url_a.rstrip("/") == url_b.rstrip("/")
    return False


def _normalize_url_match(url_a: str, url_b: str) -> bool:
    if not url_a or not url_b:
        return False
    if _same_tab_url(url_a, url_b):
        return True
    pa, pb = urlparse(url_a), urlparse(url_b)
    if pa.scheme and pa.scheme.lower() == pb.scheme.lower() and pa.netloc and pa.netloc.lower() == pb.netloc.lower():
        if (pa.path or "/").rstrip("/") == (pb.path or "/").rstrip("/"):
            return True
    return False


def _choose_tab(tabs: list[dict[str, Any]], url: str) -> tuple[dict[str, Any] | None, bool]:
    """Prefer an exact URL, then a trailing-slash normalized match, then same route, then a blank tab."""
    same = related = blank = None
    for tab in tabs:
        current = str(tab.get("url") or "")
        if current == url:
            return tab, True
        if same is None and current and _same_tab_url(current, url):
            same = tab
        if related is None and _normalize_url_match(current, url):
            related = tab
        if blank is None and current in ("", "about:blank", "chrome://newtab/", "chrome://new-tab-page/"):
            blank = tab
    chosen = same or related or blank
    return chosen, (same is not None or related is not None)


_REF_CACHE_TTL_SEC = 1800.0


def _default_ref_store_path() -> Path:
    try:
        cache_dir = Path.home() / ".cache" / "moltskin"
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir / "cli_refs.json"
    except OSError:
        return Path(tempfile.gettempdir()) / "moltskin-cli-refs.json"


class _RefCacheStore:
    """Lightweight JSON store persisting @N element refs and active tab across CLI invocations."""

    def __init__(self, path: Path | None = None):
        self.path = path or _default_ref_store_path()

    def _read(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (FileNotFoundError, ValueError):
            return {}

    def _update(self, change: Callable[[dict[str, Any]], bool]) -> bool:
        # Lock the whole read/modify/replace, including updates for unrelated profiles.
        from moltskin._platforms import locks as file_locks

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_name(self.path.name + ".lock").open("a+b") as handle, file_locks.exclusive(handle):
                data = self._read()
                if change(data):
                    fd, path = tempfile.mkstemp(dir=self.path.parent)
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as stream:
                            stream.write(json.dumps(data, ensure_ascii=False))
                        os.replace(path, self.path)
                    finally:
                        Path(path).unlink(missing_ok=True)
        except OSError:
            return False
        return True

    @staticmethod
    def document_key(url: str) -> str:
        # URLs can contain private query parameters; only equality matters for refs.
        return hashlib.sha256(url.encode()).hexdigest() if url else ""

    @staticmethod
    def _fresh(target: Any, now: float) -> bool:
        if not isinstance(target, dict):
            return False
        try:
            return now - float(target.get("ts") or 0) <= _REF_CACHE_TTL_SEC
        except (OverflowError, TypeError, ValueError):
            return False

    @classmethod
    def _fresh_refs(cls, target: dict[str, Any]) -> dict[str, dict[str, Any]]:
        if not cls._fresh(target, time.time()):
            return {}
        refs = target.get("refs")
        return refs if isinstance(refs, dict) else {}

    def load_profile_state(self, profile_id: str) -> tuple[str, dict[str, dict[str, Any]], str]:
        try:
            entry = self._read().get(profile_id)
        except OSError:
            return "", {}, ""
        if not isinstance(entry, dict):
            return "", {}, ""
        tid = str(entry.get("last_target_id") or "")
        targets = entry.get("targets")
        target = targets.get(tid) if isinstance(targets, dict) else None
        if not isinstance(target, dict):
            return tid, {}, ""
        return tid, self._fresh_refs(target), str(target.get("document_key") or "")

    def select_target(
        self, profile_id: str, target_id: str, *, url: str = "", refs: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]] | None:
        """Keep the selected tab separately from its optional document snapshot.

        Omitted refs restore a fresh snapshot. An empty dict invalidates it while
        retaining the tab, including when a requested navigation times out.
        """
        selected: dict[str, dict[str, Any]] = {}
        if not profile_id or not target_id:
            return selected

        def select(data: dict[str, Any]) -> bool:
            nonlocal selected
            entry = data.get(profile_id)
            if not isinstance(entry, dict):
                data[profile_id] = entry = {}
            targets = entry.get("targets")
            if not isinstance(targets, dict):
                entry["targets"] = targets = {}
            previous = targets.get(target_id)
            if not isinstance(previous, dict):
                previous = {}
            changed = entry.get("last_target_id") != target_id
            entry["last_target_id"] = target_id
            if refs:
                now = time.time()
                for key in list(targets):
                    if not self._fresh(targets[key], now):
                        del targets[key]
                targets[target_id] = {"ts": now, "refs": refs, "document_key": self.document_key(url)}
                return True
            if refs is None and (not previous.get("document_key") or not url or self.document_key(url) == previous["document_key"]):
                selected = self._fresh_refs(previous)
                return changed
            removed = targets.pop(target_id, None)
            return changed or removed is not None

        if self._update(select):
            return selected
        return None

    def discard_ref(self, profile_id: str, target_id: str, ref: str, expected: dict[str, Any]) -> None:
        def discard(data: dict[str, Any]) -> bool:
            entry = data.get(profile_id)
            targets = entry.get("targets") if isinstance(entry, dict) else None
            target = targets.get(target_id) if isinstance(targets, dict) else None
            refs = target.get("refs") if isinstance(target, dict) else None
            if not isinstance(refs, dict) or refs.get(ref) != expected:
                return False
            del refs[ref]
            return True

        self._update(discard)

    def clear_target(self, profile_id: str, target_id: str = "") -> None:
        def clear(data: dict[str, Any]) -> bool:
            if not target_id:
                return data.pop(profile_id, None) is not None
            entry = data.get(profile_id)
            if not isinstance(entry, dict):
                return False
            targets = entry.get("targets")
            removed = targets.pop(target_id, None) if isinstance(targets, dict) else None
            if entry.get("last_target_id") == target_id:
                entry["last_target_id"] = ""
                return True
            return removed is not None

        self._update(clear)


class MoltskinBrowserSession:
    """Stateful helper exposed to heredoc scripts, backed by MoltskinClient."""

    def __init__(
        self,
        client: MoltskinClient,
        *,
        profile_id: str = "",
        target_id: str = "",
        pace: bool | None = None,
        input_mode: str | None = None,
        output_stream: Any = None,
        persist_refs: bool = False,
        refs_store_path: Path | None = None,
    ):
        self.client = client
        self.active_profile_id = profile_id
        self.active_target_id = target_id
        self.active_url: str = ""
        if input_mode is not None and str(input_mode).strip():
            self.input_mode: InputMode = normalize_input_mode(input_mode, default="auto")
            self._pace_override: bool | None = bool(pace) if pace is not None else None
        elif pace is not None:
            self.input_mode = "human" if pace else "fast"
            self._pace_override = bool(pace)
        else:
            self.input_mode = "auto"
            self._pace_override = None
        self._last_action_humanized: bool | None = None
        self._last_action_at: float = 0.0
        self._refs: dict[str, dict[str, Any]] = {}
        self._last_snapshot: dict[str, Any] | None = None
        self._out = output_stream if output_stream is not None else sys.stdout
        self._ref_store: _RefCacheStore | None = _RefCacheStore(refs_store_path) if (persist_refs or refs_store_path) else None
        if self._ref_store is not None and self.active_profile_id:
            self._restore_persisted_state()

    @property
    def pace(self) -> bool:
        if self._pace_override is not None:
            return self._pace_override
        return self._should_pace_for_mode(self.input_mode)

    @pace.setter
    def pace(self, enabled: bool) -> None:
        self._pace_override = bool(enabled)

    def _should_pace_for_mode(self, mode: InputMode) -> bool:
        if mode == "fast":
            return False
        if mode == "human":
            return True
        if self.active_url:
            return resolve_input_mode(self.active_url, mode="auto").humanized
        return bool(self._last_action_humanized)

    def _resolve_action_input(
        self,
        humanize: bool | str | None = None,
        *,
        input_mode: str | None = None,
    ) -> tuple[bool | str, bool]:
        """Return (client_humanize_arg, should_pace) respecting per-call override and session input_mode."""
        if input_mode is not None and str(input_mode).strip():
            req_mode: InputMode = normalize_input_mode(input_mode, default=self.input_mode)
        elif humanize is not None:
            req_mode = normalize_input_mode(humanize, default=self.input_mode)
        else:
            req_mode = self.input_mode

        if self._pace_override is not None:
            should_pace = self._pace_override
        else:
            should_pace = self._should_pace_for_mode(req_mode)

        if req_mode == "human":
            return True, should_pace
        if req_mode == "fast":
            return False, should_pace
        return "auto", should_pace

    def _record_action_outcome(self, res: Any) -> None:
        if isinstance(res, dict) and isinstance(res.get("humanized"), bool):
            self._last_action_humanized = res["humanized"]
        self._last_action_at = time.monotonic()

    def _restore_persisted_state(self) -> None:
        if self._ref_store is None or not self.active_profile_id:
            return
        if self.active_target_id:
            self._select_tab(self.active_target_id)
            return
        last_tid, refs, saved_document = self._ref_store.load_profile_state(self.active_profile_id)
        if not last_tid:
            return
        try:
            pages = self.client.list_pages(self.active_profile_id)
        except Exception:  # noqa: BLE001
            return
        for page in pages:
            if str(page.get("target_id") or page.get("id") or "") == last_tid:
                self.active_target_id = last_tid
                current_url = str(page.get("url") or "")
                if current_url:
                    self.active_url = current_url
                if saved_document and current_url and self._ref_store.document_key(current_url) != saved_document:
                    self._select_tab(last_tid, url=current_url)
                else:
                    self._refs = refs
                return

    def _select_tab(self, target_id: str, *, invalidate: bool = False, url: str = "") -> None:
        if invalidate or target_id != self.active_target_id:
            self._refs.clear()
        if url:
            self.active_url = url
        elif target_id != self.active_target_id:
            self.active_url = ""
        if self._ref_store is not None and target_id:
            saved = self._ref_store.select_target(
                self.active_profile_id, target_id, refs={} if invalidate else None, url=url,
            )
            if saved is not None:
                self._refs = saved
        self.active_target_id = target_id

    def _pace_before_action(self, *, enabled: bool | None = None) -> None:
        should_pace = self.pace if enabled is None else enabled
        if not should_pace:
            return
        now = time.monotonic()
        if self._last_action_at > 0:
            target_gap = random.uniform(0.25, 0.72)
            elapsed = now - self._last_action_at
            if elapsed < target_gap:
                time.sleep(target_gap - elapsed)
        self._last_action_at = time.monotonic()

    def set_pace(self, enabled: bool) -> bool:
        self._pace_override = bool(enabled)
        return self._pace_override

    def set_input_mode(self, mode: str) -> str:
        self.input_mode = normalize_input_mode(mode, default="auto")
        self._pace_override = None
        return self.input_mode

    def _require_profile(self) -> str:
        if not self.active_profile_id and hasattr(self.client, "launch_default_browser"):
            self.use_default_browser(focus=False)
        if not self.active_profile_id:
            raise BrowserCLIError(
                "NO_ACTIVE_PROFILE",
                "No active profile selected. Call use_profile('name-or-id'), use_default_browser(), or pass --profile.",
                transient=False,
            )
        return self.active_profile_id

    def use_default_browser(self, *, focus: bool = False) -> dict[str, Any]:
        """Attach to (and launch if stopped) the personal Default Main Browser."""
        res = self.client.launch_default_browser(focus=focus, actor="cli")
        prof = res.get("profile") if isinstance(res, dict) else None
        pid = str((prof or {}).get("id") or res.get("profile_id") or "")
        if not pid:
            raise BrowserCLIError("DEFAULT_BROWSER_UNAVAILABLE", "Unable to resolve Default Main Browser.", transient=True)
        self.active_profile_id = pid
        self.active_target_id = ""
        self.active_url = ""
        self._refs.clear()
        if self._ref_store is not None:
            self._restore_persisted_state()
        return {
            "id": pid,
            "name": (prof or {}).get("name", "个人浏览器"),
            "running": True,
            "is_default_browser": True,
        }

    # ---- Profiles -----------------------------------------------------------

    def list_profiles(self) -> list[dict[str, Any]]:
        profiles = self.client.list_profiles()
        result: list[dict[str, Any]] = []
        for p in profiles:
            result.append(
                {
                    "id": p.get("id", ""),
                    "name": p.get("name", ""),
                    "running": bool(p.get("running", False)),
                    "is_default_browser": bool(p.get("is_default_browser", False)),
                    "proxy_id": p.get("proxy_id") or "",
                    "kernel_version": (p.get("fingerprint") or {}).get("chromium_kernel_version", "")
                    if isinstance(p.get("fingerprint"), dict)
                    else p.get("chromium_kernel_version", ""),
                }
            )
        return result

    def create_profile(
        self,
        name: str,
        *,
        os_family: str = "auto",
        kernel: str = "",
        proxy: str = "",
        proxy_id: str | None = None,
        group_id: str | None = None,
        tags: list[str] | None = None,
        remark: str = "",
        startup_urls: list[str] | None = None,
        launch: bool = True,
        background: bool = True,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise BrowserCLIError("INVALID_PROFILE", "Profile name must not be empty.", transient=False)
        create_kwargs: dict[str, Any] = {"name": clean_name}
        if os_family and os_family != "auto":
            create_kwargs["os_family"] = os_family
        if kernel:
            create_kwargs["chromium_kernel_version"] = kernel
        clean_proxy = (proxy or "").strip()
        if proxy_id:
            create_kwargs["proxy_id"] = proxy_id
        elif clean_proxy:
            if clean_proxy.startswith("px_"):
                create_kwargs["proxy_id"] = clean_proxy
            else:
                create_kwargs["proxy_text"] = clean_proxy
        if group_id:
            create_kwargs["group_id"] = group_id
        if tags:
            create_kwargs["tags"] = list(tags)
        if remark:
            create_kwargs["remark"] = remark
        if startup_urls:
            create_kwargs["startup_urls"] = list(startup_urls)
        created = self.client.create_profile(**create_kwargs)
        pid = str(created["id"])
        running = False
        if launch:
            self._launch_or_join(pid, background=background)
            running = True
            self.active_profile_id = pid
            self.active_target_id = ""
            self._refs.clear()
        return {
            "id": pid,
            "name": created.get("name", clean_name),
            "running": running,
            "proxy_id": created.get("proxy_id") or "",
        }

    def _profile_running(self, pid: str) -> bool:
        # A concurrent launch can own the lock before its CDP endpoints are usable.
        deadline = time.monotonic() + 5.0
        while True:
            status = self.client.status(pid)
            state = str(status.get("state") or status.get("status") or "").lower()
            if state != "starting":
                return state == "running" or (not state and bool(status.get("running")))
            if time.monotonic() >= deadline:
                raise BrowserCLIError("PROFILE_START_TIMEOUT", "The profile is still starting.", transient=True)
            time.sleep(0.05)

    def _launch_or_join(self, pid: str, *, background: bool) -> None:
        try:
            self.client.launch(pid, background=background)
        except (MoltskinError, BrowserCLIError) as exc:
            if exc.code != "PROFILE_LOCKED":
                raise
            # A second agent may have just launched it. A lock by itself is
            # not evidence that our service owns a usable browser.
            if not self._profile_running(pid):
                raise

    def _find_profile(self, needle: str) -> dict[str, Any] | None:
        return _find_profile_by_ref(self.client, needle)

    def use_profile(
        self,
        name_or_id: str,
        *,
        create: bool = True,
        kernel: str = "",
        proxy: str = "",
        os_family: str = "auto",
        background: bool = True,
    ) -> dict[str, Any]:
        needle = (name_or_id or "").strip()
        if not needle:
            raise BrowserCLIError("INVALID_PROFILE", "Profile name or id must not be empty.", transient=False)

        matched = self._find_profile(needle)

        if matched is None:
            if not create:
                raise BrowserCLIError(
                    "PROFILE_NOT_FOUND",
                    f"Profile '{needle}' not found (pass create=True to auto-create).",
                    transient=False,
                )
            create_kwargs: dict[str, Any] = {"name": needle}
            if os_family and os_family != "auto":
                create_kwargs["os_family"] = os_family
            if kernel:
                create_kwargs["chromium_kernel_version"] = kernel
            clean_proxy = (proxy or "").strip()
            if clean_proxy:
                if clean_proxy.startswith("px_"):
                    create_kwargs["proxy_id"] = clean_proxy
                else:
                    create_kwargs["proxy_text"] = clean_proxy
            matched = self.client.create_profile(**create_kwargs)

        pid = str(matched["id"])
        if not self._profile_running(pid):
            self._launch_or_join(pid, background=background)
        self.active_profile_id = pid
        self.active_target_id = ""
        self.active_url = ""
        self._refs.clear()
        if self._ref_store is not None:
            self._restore_persisted_state()
        return {"id": pid, "name": matched.get("name", needle), "running": True}

    def stop_profile(self, profile_id: str | None = None) -> dict[str, Any]:
        pid = profile_id or self._require_profile()
        res = self.client.stop(pid)
        if self._ref_store is not None:
            self._ref_store.clear_target(pid, "")
        if pid == self.active_profile_id:
            self.active_target_id = ""
            self.active_url = ""
            self._refs.clear()
        return res

    # ---- Tabs ---------------------------------------------------------------

    def list_tabs(self) -> list[dict[str, Any]]:
        pid = self._require_profile()
        return self.client.list_pages(pid)

    def use_tab(self, target_id: str) -> str:
        self._select_tab(target_id)
        return target_id

    def activate_tab(self, target_id: str | None = None) -> dict[str, Any]:
        pid = self._require_profile()
        tid = target_id or self.active_target_id
        if hasattr(self.client, "activate_page"):
            res = self.client.activate_page(pid, tid)
            if isinstance(res, dict) and res.get("target_id"):
                self._select_tab(str(res["target_id"]))
            return res
        return {"target_id": tid, "activated": False}

    def new_tab(self, url: str = "about:blank") -> dict[str, Any]:
        pid = self._require_profile()
        tab = self.client.new_page(pid, url=url)
        self._select_tab(str(tab.get("target_id") or tab.get("id") or ""), invalidate=True, url=str(tab.get("url") or url))
        if self.active_target_id and hasattr(self.client, "activate_page"):
            try:
                self.client.activate_page(pid, self.active_target_id)
            except Exception:  # noqa: BLE001
                pass
        return tab

    def close_tab(self, target_id: str | None = None) -> dict[str, Any]:
        pid = self._require_profile()
        tid = target_id or self.active_target_id
        if not tid:
            raise BrowserCLIError("NO_ACTIVE_TAB", "No target_id specified or active.", transient=False)
        res = self.client.close_page(pid, tid)
        if self._ref_store is not None:
            self._ref_store.clear_target(pid, tid)
        if tid == self.active_target_id:
            self.active_target_id = ""
            self.active_url = ""
            self._refs.clear()
        return res

    def _navigate_history(self, direction: str, timeout: float) -> dict[str, Any]:
        pid = self._require_profile()
        self._select_tab(self.active_target_id, invalidate=True)
        result = self.client.navigate_history(pid, direction, target_id=self.active_target_id, timeout=timeout)
        tid = result.get("target_id")
        final_url = str(result.get("url") or "") if isinstance(result, dict) else ""
        if tid and tid != self.active_target_id:
            self._select_tab(str(tid), invalidate=True, url=final_url)
        elif final_url:
            self.active_url = final_url
        return result

    def go_back(self, *, timeout: float = 15.0) -> dict[str, Any]:
        return self._navigate_history("back", timeout)

    def go_forward(self, *, timeout: float = 15.0) -> dict[str, Any]:
        return self._navigate_history("forward", timeout)

    def reload(self, *, timeout: float = 15.0) -> dict[str, Any]:
        return self._navigate_history("reload", timeout)

    def open_or_reuse_tab(self, url: str, *, wait: bool = True, timeout: float = 20.0) -> dict[str, Any]:
        pid = self._require_profile()
        tab, reused = _choose_tab(self.client.list_pages(pid), url)
        tab = tab or self.client.new_page(pid, url="about:blank")
        tid = str(tab.get("target_id") or tab.get("id") or "")
        previous_url = str(tab.get("url") or "")
        if reused and _same_tab_url(previous_url, url):
            self._select_tab(tid, url=previous_url)
            if hasattr(self.client, "activate_page"):
                try:
                    self.client.activate_page(pid, tid)
                except Exception:  # noqa: BLE001
                    pass
            return {
                "target_id": tid,
                "url": previous_url or url,
                "title": tab.get("title", ""),
                "reused": True,
                "navigated": False,
                "previous_url": "",
            }

        self._select_tab(tid, invalidate=True, url=url)
        nav = self.client.navigate(pid, url, target_id=tid, wait_until="load" if wait else "none", timeout=timeout)
        final_url = str(nav.get("url") or url) if isinstance(nav, dict) else url
        if isinstance(nav, dict) and nav.get("target_id") and nav["target_id"] != tid:
            self._select_tab(str(nav["target_id"]), invalidate=True, url=final_url)
        else:
            self.active_url = final_url
        if reused:
            details = nav if isinstance(nav, dict) else {"target_id": tid, "url": url}
            return {**details, "reused": True, "navigated": True, "previous_url": previous_url}
        return nav

    def capture_network_json(
        self,
        url: str,
        url_patterns: list[str] | tuple[str, ...],
        *,
        timeout: float = 8.0,
        min_captures: int = 1,
        max_captures: int = 6,
        settle_seconds: float = 0.35,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        tab, _ = _choose_tab(self.client.list_pages(pid), url)
        tab = tab or self.client.new_page(pid, url="about:blank")
        chosen_tid = str(tab.get("target_id") or tab.get("id") or "")
        self._select_tab(chosen_tid, invalidate=True, url=url)
        return self.client.capture_network_json(
            pid,
            url,
            url_patterns,
            target_id=chosen_tid,
            timeout=timeout,
            min_captures=min_captures,
            max_captures=max_captures,
            settle_seconds=settle_seconds,
        )

    # ---- Snapshot & Element Resolver ---------------------------------------

    def snapshot_text(
        self,
        *,
        max_elements: int = 80,
        include_text: bool = True,
        text_limit: int = 2400,
        scope: str = "all",
    ) -> str:
        pid = self._require_profile()
        viewport_only = str(scope or "all").strip().lower() == "viewport"
        data = self.client.snapshot(
            pid,
            target_id=self.active_target_id,
            max_elements=max_elements,
            include_text=include_text,
            scope="viewport" if viewport_only else "all",
        )
        if data.get("target_id"):
            self.active_target_id = str(data["target_id"])
        self._last_snapshot = data
        self._refs.clear()

        url = str(data.get("url") or "")
        if url:
            self.active_url = url
        title = str(data.get("title") or "")
        vp = data.get("viewport") or {}
        vp_h = float(vp.get("height") or 800)
        elements = list(data.get("elements") or [])
        if viewport_only and data.get("scope") != "viewport":
            # Older managers ignore scope and always return the full document.
            filtered: list[dict[str, Any]] = []
            for el in elements:
                r = el.get("rect") or {}
                top = float(r.get("y") or 0)
                h = float(r.get("height") or 0)
                if (top + h) >= 0 and top <= vp_h:
                    filtered.append(el)
            elements = filtered

        lines = [f"URL: {url}", f"Title: {title}", f"Tab: {self.active_target_id}"]

        if elements:
            lines.append("\nInteractive elements:")
            for idx, el in enumerate(elements, start=1):
                ref = f"@{idx}"
                self._refs[ref] = el
                tag = str(el.get("tag") or "el")
                role = str(el.get("role") or "")
                kind = f"{tag}[{role}]" if role and role != tag else tag
                if el.get("type"):
                    kind += f"({el['type']})"
                label = str(el.get("label") or "").replace("\n", " ").strip()
                parts = [f"  {ref} {kind}"]
                if label:
                    parts.append(f'"{label[:90]}"')
                if el.get("value"):
                    parts.append(f'val="{str(el["value"])[:40]}"')
                if el.get("checked") is True:
                    parts.append("[checked]")
                if el.get("options"):
                    opts_preview = ", ".join(str(o) for o in el["options"][:6])
                    parts.append(f"opts=[{opts_preview[:100]}]")
                if el.get("href"):
                    parts.append(f'href="{str(el["href"])[:80]}"')
                if el.get("in_shadow"):
                    parts.append("[shadow]")
                if el.get("in_iframe"):
                    origin = el.get("frame_origin")
                    parts.append(f"[iframe {origin}]" if origin else "[iframe]")
                if el.get("disabled"):
                    parts.append("[disabled]")
                lines.append(" ".join(parts))

        if self._ref_store is not None and self.active_target_id:
            self._ref_store.select_target(pid, self.active_target_id, refs=self._refs, url=url)

        if include_text and data.get("text"):
            body = str(data["text"]).strip()
            if len(body) > text_limit:
                body = body[:text_limit].rstrip() + "\n... [truncated]"
            lines.append("\nPage text:\n" + body)

        hints: list[str] = []
        if vp.get("more_above"):
            hints.append("more content above")
        if vp.get("more_below"):
            hints.append("more content below")
        if hints:
            sy = int(vp.get("scroll_y") or 0)
            sh = int(vp.get("scroll_height") or 0)
            lines.append(
                f"\n[Viewport: y={sy}..{sy + int(vp_h)} of {sh}px — {'; '.join(hints)}; call scroll() to inspect]"
            )

        return "\n".join(lines)

    def resolve_target(self, target: str) -> str:
        raw = (target or "").strip()
        if not raw:
            raise BrowserCLIError("INVALID_LOCATOR", "Target locator must not be empty.", transient=False)

        m = _REF_RE.match(raw)
        if m:
            norm_ref = f"@{m.group(1)}"
            el = self._refs.get(norm_ref)
            if not el:
                raise BrowserCLIError(
                    "INVALID_REF",
                    f"Unknown ref '{raw}'. Call snapshot_text() first to refresh @N refs.",
                    transient=False,
                )
            sel = str(el.get("ref") or el.get("selector") or "")
            if not sel:
                raise BrowserCLIError("INVALID_REF", f"Ref '{raw}' has no CSS selector.", transient=False)
            return sel

        if raw.startswith("loc=css:"):
            return raw[len("loc=css:") :].strip()

        if raw.startswith("loc=href:"):
            needle = raw[len("loc=href:") :].strip()
            for el in self._refs.values():
                if needle and needle in str(el.get("href") or ""):
                    return str(el["selector"])
            escaped = needle.replace('"', '\\"')
            return f'a[href*="{escaped}"]'

        if raw.startswith("loc=text:"):
            needle = raw[len("loc=text:") :].strip().lower()
            for el in self._refs.values():
                if needle and needle in str(el.get("label") or "").lower():
                    return str(el["selector"])
            raise BrowserCLIError(
                "ELEMENT_NOT_FOUND",
                f"No element matching '{raw}' in latest snapshot. Refresh with snapshot_text().",
                transient=True,
            )

        if raw.startswith("loc=role:"):
            rest = raw[len("loc=role:") :].strip()
            role_part, _, label_part = rest.partition(":")
            role_l = role_part.strip().lower()
            label_l = label_part.strip().lower()
            for el in self._refs.values():
                el_role = str(el.get("role") or el.get("tag") or "").lower()
                el_label = str(el.get("label") or "").lower()
                if el_role == role_l and (not label_l or label_l in el_label):
                    return str(el["selector"])
            raise BrowserCLIError(
                "ELEMENT_NOT_FOUND",
                f"No element matching '{raw}' in latest snapshot.",
                transient=True,
            )

        return raw

    def _check_missing_ref(self, ref: str) -> None:
        expected = self._refs.get(ref)
        if not expected:
            return
        # Only re-inspect after a miss. A new snapshot must never silently
        # renumber a script's existing @N handles or redirect a retry.
        current = self.client.snapshot(
            self.active_profile_id, target_id=self.active_target_id, max_elements=500, include_text=False,
        )
        keys = ("selector", "tag", "type", "role", "label", "href")
        if current.get("target_id") == self.active_target_id and any(
            all(item.get(key) == expected.get(key) for key in keys) for item in current.get("elements", [])
        ):
            return
        del self._refs[ref]
        if self._ref_store:
            self._ref_store.discard_ref(self.active_profile_id, self.active_target_id, ref, expected)
        raise BrowserCLIError(
            "ELEMENT_NOT_FOUND", f"{ref} disappeared or changed. Call snapshot_text() to refresh refs.", transient=False
        )

    def _with_retry(
        self, fn: Any, *, retries: int = 3, retry_cdp_timeout: bool = True, target: str | None = None,
    ) -> Any:
        attempts = max(1, int(retries))
        last_err: Exception | None = None
        for attempt in range(attempts):
            try:
                return fn()
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if not retry_cdp_timeout and isinstance(exc, MoltskinError) and exc.code == "CDP_TIMEOUT":
                    raise
                match = _REF_RE.fullmatch(target.strip()) if target else None
                if match and isinstance(exc, MoltskinError) and exc.code in ("ELEMENT_NOT_FOUND", "ELEMENT_DETACHED"):
                    self._check_missing_ref(f"@{match.group(1)}")
                    if attempt + 1 < attempts:
                        continue
                if attempt + 1 >= attempts or not _is_transient_error(exc):
                    raise
                time.sleep(0.35 * (attempt + 1))
        if last_err is not None:
            raise last_err
        return None

    # ---- Interactions -------------------------------------------------------

    def click(
        self,
        target: str | None = None,
        *,
        x: float | None = None,
        y: float | None = None,
        button: str = "left",
        click_count: int = 1,
        humanize: bool | str | None = None,
        speed: float = 1.0,
        dialog: str | None = None,
        prompt_text: str = "",
        retries: int = 3,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        sel = self.resolve_target(target) if target is not None else None

        def _do() -> dict[str, Any]:
            kw: dict[str, Any] = {
                "target_id": self.active_target_id,
                "button": button,
                "click_count": click_count,
                "humanize": hum_arg,
            }
            if x is not None and y is not None:
                kw["x"] = x
                kw["y"] = y
            if speed != 1.0:
                kw["speed"] = speed
            if dialog is not None:
                kw["dialog"] = dialog
                kw["prompt_text"] = prompt_text
            return self.client.click(pid, selector=sel, **kw)

        # A lost acknowledgement can follow the mouse release. Replaying the click could submit twice.
        res = self._with_retry(_do, retries=retries, retry_cdp_timeout=False, target=target)
        self._record_action_outcome(res)
        return res

    def fill(
        self,
        target: str,
        value: str,
        *,
        clear: bool = True,
        submit: bool = False,
        humanize: bool | str | None = None,
        speed: float = 1.0,
        retries: int = 3,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        sel = self.resolve_target(target)

        def _do() -> dict[str, Any]:
            kw: dict[str, Any] = {
                "target_id": self.active_target_id,
                "clear": clear,
                "submit": submit,
                "humanize": hum_arg,
            }
            if speed != 1.0:
                kw["speed"] = speed
            return self.client.fill(pid, selector=sel, value=value, **kw)

        # Enter can submit the form before Chromium acknowledges the key event.
        res = self._with_retry(_do, retries=retries, retry_cdp_timeout=not submit, target=target)
        self._record_action_outcome(res)
        return res

    def select_option(
        self,
        target: str,
        value: str,
        *,
        humanize: bool | str | None = None,
        retries: int = 3,
    ) -> dict[str, Any]:
        return self.fill(target, str(value), clear=False, submit=False, humanize=humanize, retries=retries)

    def upload(self, target: str, files: str | Path | list[str | Path]) -> dict[str, Any]:
        pid = self._require_profile()
        self._pace_before_action()
        sel = self.resolve_target(target)
        file_list = [str(Path(files).expanduser())] if isinstance(files, (str, Path)) else [str(Path(f).expanduser()) for f in files]
        res = self.client.upload_files(pid, file_list, selector=sel, target_id=self.active_target_id)
        self._last_action_at = time.monotonic()
        return res

    def hover(
        self,
        target: str | None = None,
        *,
        x: float | None = None,
        y: float | None = None,
        humanize: bool | str | None = None,
        speed: float = 1.0,
        retries: int = 2,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        sel = self.resolve_target(target) if target is not None else None

        def _do() -> dict[str, Any]:
            kw: dict[str, Any] = {"target_id": self.active_target_id, "humanize": hum_arg}
            if x is not None and y is not None:
                kw["x"] = x
                kw["y"] = y
            if speed != 1.0:
                kw["speed"] = speed
            return self.client.hover(pid, selector=sel, **kw)

        res = self._with_retry(_do, retries=retries, target=target)
        self._record_action_outcome(res)
        return res

    def move_mouse(self, x: float, y: float, *, humanize: bool | str | None = None, speed: float = 1.0) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        res = self.client.move_mouse(pid, float(x), float(y), target_id=self.active_target_id, humanize=hum_arg, speed=speed)
        self._record_action_outcome(res)
        return res

    def drag(
        self,
        source: str | None = None,
        target: str | None = None,
        *,
        source_x: float | None = None,
        source_y: float | None = None,
        target_x: float | None = None,
        target_y: float | None = None,
        humanize: bool | str | None = None,
        speed: float = 1.0,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        src_sel = self.resolve_target(source) if source is not None else None
        tgt_sel = self.resolve_target(target) if target is not None else None
        res = self.client.drag(
            pid,
            source_selector=src_sel,
            target_selector=tgt_sel,
            source_x=source_x,
            source_y=source_y,
            target_x=target_x,
            target_y=target_y,
            target_id=self.active_target_id,
            humanize=hum_arg,
            speed=speed,
        )
        self._record_action_outcome(res)
        return res

    def press(self, key: str, *, humanize: bool | str | None = None, speed: float = 1.0) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        kw: dict[str, Any] = {"target_id": self.active_target_id, "humanize": hum_arg}
        if speed != 1.0:
            kw["speed"] = speed
        res = self.client.press_key(pid, key, **kw)
        self._record_action_outcome(res)
        return res

    def scroll(
        self,
        delta_y: float = 600,
        *,
        delta_x: float = 0,
        target: str | None = None,
        x: float | None = None,
        y: float | None = None,
        humanize: bool | str | None = None,
        speed: float = 1.0,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        self._pace_before_action(enabled=should_pace)
        sel = self.resolve_target(target) if target is not None else None
        kw: dict[str, Any] = {
            "delta_y": delta_y,
            "delta_x": delta_x,
            "target_id": self.active_target_id,
            "humanize": hum_arg,
        }
        if sel is not None:
            kw["selector"] = sel
        if x is not None and y is not None:
            kw["x"] = x
            kw["y"] = y
        if speed != 1.0:
            kw["speed"] = speed
        res = self.client.scroll(pid, **kw)
        self._record_action_outcome(res)
        return res

    def handle_dialog(self, *, accept: bool = True, prompt_text: str = "") -> dict[str, Any]:
        pid = self._require_profile()
        return self.client.handle_dialog(pid, accept=accept, prompt_text=prompt_text, target_id=self.active_target_id)

    def wait_for_download(
        self,
        action: Any,
        *,
        save_dir: str | Path | None = None,
        timeout: float = 30.0,
        humanize: bool | str | None = None,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        hum_arg, should_pace = self._resolve_action_input(humanize)
        dl_dir = Path(save_dir).expanduser().resolve() if save_dir else Path(tempfile.mkdtemp(prefix="moltskin-dl-"))
        dl_dir.mkdir(parents=True, exist_ok=True)
        if isinstance(action, str) and action.strip() and hasattr(self.client, "download_click"):
            sel = self.resolve_target(action)
            self._pace_before_action(enabled=should_pace)
            res = self.client.download_click(
                pid,
                selector=sel,
                download_dir=str(dl_dir),
                target_id=self.active_target_id,
                humanize=hum_arg,
                timeout=timeout,
            )
            self._record_action_outcome(res)
            return res
        if not (callable(action) or isinstance(action, str) and action.strip()):
            raise BrowserCLIError("INVALID_ACTION", "wait_for_download expects a callable or click target.", transient=False)
        with self.client.download_scope(pid, str(dl_dir)) as held_scope:
            before = {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in dl_dir.iterdir() if p.is_file()}
            if callable(action):
                action()
            else:
                self.click(action, humanize=hum_arg)

            deadline = time.monotonic() + max(1.0, float(timeout))
            stable_candidate: tuple[Path, int, float] | None = None
            while time.monotonic() < deadline:
                candidates = [
                    p
                    for p in dl_dir.iterdir()
                    if p.is_file()
                    and not p.name.endswith((".crdownload", ".tmp", ".part"))
                    and (p.name not in before or (p.stat().st_mtime_ns, p.stat().st_size) != before[p.name])
                ]
                in_progress = any(p.name.endswith((".crdownload", ".part")) for p in dl_dir.iterdir() if p.is_file())
                if candidates and not in_progress:
                    newest = max(candidates, key=lambda p: p.stat().st_mtime_ns)
                    sz = newest.stat().st_size
                    if stable_candidate and stable_candidate[0] == newest and stable_candidate[1] == sz:
                        if (time.monotonic() - stable_candidate[2]) >= 0.2:
                            return {"path": str(newest), "name": newest.name, "size": sz, "dir": str(dl_dir)}
                    else:
                        stable_candidate = (newest, sz, time.monotonic())
                time.sleep(0.1)
            message = f"Timed out after {timeout:.1f}s waiting for download in {dl_dir}"
            if held_scope is False:
                message += ". This service cannot hold a callback download directory. Pass a click target or update the service."
            raise BrowserCLIError("DOWNLOAD_TIMEOUT", message, transient=True)

    def cdp(self, method: str, params: dict[str, Any] | None = None, *, browser_level: bool = False) -> Any:
        pid = self._require_profile()
        return self.client.raw_cdp(
            pid,
            method,
            params=params,
            target_id=self.active_target_id,
            browser_level=browser_level,
        )

    def wait_for(
        self,
        selector: str | None = None,
        *,
        text: str | None = None,
        url_contains: str | None = None,
        state: str = "visible",
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        resolved = self.resolve_target(selector) if selector else None
        return self.client.wait_for(
            pid,
            selector=resolved,
            text=text,
            url_contains=url_contains,
            state=state,
            target_id=self.active_target_id,
            timeout=timeout,
        )

    def wait_for_human(
        self,
        reason: str = "请完成人工验证后继续",
        *,
        url_contains: str | None = None,
        selector: str | None = None,
        text: str | None = None,
        timeout: float = 180.0,
        poll_interval: float = 1.5,
    ) -> dict[str, Any]:
        """Pause for human handoff (2FA / login / CAPTCHA) and auto-resume when condition is satisfied."""
        pid = self._require_profile()
        _notify_desktop("Moltskin 需要人工接管", reason)
        self.log(f"[HANDOFF] profile={pid} reason={reason}")

        has_condition = bool(url_contains or selector or text)
        if has_condition:
            deadline = time.monotonic() + max(1.0, float(timeout))
            while time.monotonic() < deadline:
                try:
                    snap = self.client.snapshot(
                        pid,
                        target_id=self.active_target_id,
                        max_elements=80,
                        include_text=bool(text),
                    )
                    cur_url = str(snap.get("url") or "")
                    if snap.get("target_id") and snap["target_id"] != self.active_target_id:
                        self._select_tab(str(snap["target_id"]), url=cur_url)
                    cur_text = str(snap.get("text") or "")
                    cur_els = snap.get("elements") or []
                    url_ok = (not url_contains) or (url_contains in cur_url)
                    text_ok = (not text) or (text in cur_text)
                    sel_ok = (not selector) or any(
                        str(el.get("selector") or "") == selector
                        or selector.lower() in str(el.get("label") or "").lower()
                        for el in cur_els
                    )
                    if url_ok and text_ok and sel_ok:
                        self.log(f"[HANDOFF_RESUMED] url={cur_url}")
                        return {"resumed": True, "url": cur_url, "target_id": self.active_target_id}
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(max(0.1, float(poll_interval)))
            raise BrowserCLIError(
                "HANDOFF_TIMEOUT",
                f"Timed out after {timeout:.0f}s waiting for human handoff: {reason}",
                transient=True,
            )

        if sys.stdin.isatty():
            print(f"[HANDOFF] {reason} — 完成后按 Enter 继续…", file=sys.stderr, flush=True)
            input()
            return {"resumed": True, "target_id": self.active_target_id}

        raise BrowserCLIError(
            "HANDOFF_REQUIRED",
            f"Human action required in Moltskin window: {reason}. "
            "Pass url_contains/text/selector to wait_for_human() for auto-resume.",
            transient=False,
        )

    def js(self, expression: str, *, isolated: bool = True, await_promise: bool = True) -> Any:
        pid = self._require_profile()
        return self.client.evaluate(
            pid, expression, target_id=self.active_target_id, isolated=isolated, await_promise=await_promise
        )

    def screenshot(self, path: str | None = None, *, full_page: bool = False) -> str:
        pid = self._require_profile()
        res = self.client.screenshot(pid, target_id=self.active_target_id, full_page=full_page, format="png")
        b64 = res.get("data_base64") or res.get("data") or ""
        if not b64:
            raise BrowserCLIError("SCREENSHOT_EMPTY", "Screenshot response contained no image data.", transient=True)
        out_path = Path(path).expanduser() if path else Path(tempfile.gettempdir()) / f"moltskin-shot-{int(time.time())}.png"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(b64))
        return str(out_path)

    def log(self, *args: Any) -> None:
        text = " ".join(
            json.dumps(a, ensure_ascii=False) if isinstance(a, (dict, list)) else str(a) for a in args
        )
        print(text, file=self._out, flush=True)

    def site(self, platform: str, action: str, query: str = "", *, profile: str = "", limit: int = 8) -> dict[str, Any]:
        from moltskin import site_cli
        return site_cli.run_site_action(self, platform, action, query=query, profile=profile, limit=limit)

    # ---- Social media operations, autofill, warmup & multi-window sync ------

    def get_totp(self, *, platform: str = "") -> dict[str, Any]:
        pid = self._require_profile()
        return self.client.get_totp(pid, platform=platform)

    def autofill(self, *, submit: bool = False, platform: str = "", speed: float = 1.15) -> dict[str, Any]:
        pid = self._require_profile()
        return self.client.autofill(pid, submit=submit, target_id=self.active_target_id, platform=platform, speed=speed)

    def autofill_email_otp(self, *, submit: bool = False, timeout_sec: float = 12.0) -> dict[str, Any]:
        pid = self._require_profile()
        return self.client.autofill_email_otp(pid, target_id=self.active_target_id, submit=submit, timeout_sec=timeout_sec)

    def autofill_sms_otp(self, *, submit: bool = False, timeout_sec: float = 10.0) -> dict[str, Any]:
        pid = self._require_profile()
        return self.client.autofill_sms_otp(pid, target_id=self.active_target_id, submit=submit, timeout_sec=timeout_sec)

    def paste_human(
        self,
        text: str,
        *,
        target: str | None = None,
        clear: bool = False,
        submit: bool = False,
        speed: float = 1.2,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        sel = self.resolve_target(target) if target else ""
        return self.client.paste_human(
            pid,
            text,
            selector=sel,
            clear=clear,
            submit=submit,
            target_id=self.active_target_id,
            speed=speed,
        )

    def warmup(
        self,
        *,
        preset: str = "social_global",
        urls: list[str] | None = None,
        dwell_seconds: float = 2.0,
        scroll_rounds: int = 2,
    ) -> dict[str, Any]:
        pid = self._require_profile()
        return self.client.warmup_profile(
            pid,
            preset=preset,
            urls=urls,
            dwell_seconds=dwell_seconds,
            scroll_rounds=scroll_rounds,
        )

    def broadcast(
        self,
        action: str = "navigate",
        *,
        profiles: list[str] | None = None,
        url: str = "",
        text: str = "",
        texts_per_window: list[str] | None = None,
        selector: str = "",
        delta_y: float = 500.0,
        clear: bool = False,
        submit: bool = False,
        speed: float = 1.3,
    ) -> dict[str, Any]:
        pids = _resolve_profile_ids(self.client, profiles) if profiles else None
        return self.client.broadcast_windows(
            action,
            profile_ids=pids,
            url=url,
            text=text,
            texts_per_window=texts_per_window,
            selector=selector,
            delta_y=delta_y,
            clear=clear,
            submit=submit,
            speed=speed,
        )

    def arrange_windows(
        self,
        *,
        layout: str = "grid",
        profiles: list[str] | None = None,
        screen_width: int = 1728,
        screen_height: int = 1040,
        columns: int = 0,
    ) -> dict[str, Any]:
        pids = _resolve_profile_ids(self.client, profiles) if profiles else None
        return self.client.arrange_windows(
            layout=layout,
            profile_ids=pids,
            screen_width=screen_width,
            screen_height=screen_height,
            columns=columns,
        )

    def stage_social_media(self, file_path: str) -> dict[str, Any]:
        return self.client.stage_social_media(file_path)

    def schedule_social_post(
        self,
        title: str,
        *,
        content_body: str = "",
        media_paths: list[str] | None = None,
        media_urls: list[str] | None = None,
        profile: str = "",
        platform: str = "TikTok",
        scheduled_at: str = "",
        target_url: str = "",
        jitter_minutes: int = 12,
        slice_duration_min: int = 10,
        swap_out_after: bool = True,
        publish_mode: str = "auto",
        run_now: bool = False,
    ) -> dict[str, Any]:
        pid = _resolve_profile_id(self.client, profile) if profile else (self.active_profile_id or None)
        return _call_social_calendar(
            lambda: self.client.schedule_social_post(
                title,
                content_body=content_body,
                media_paths=media_paths,
                media_urls=media_urls,
                profile_id=pid,
                platform=platform,
                scheduled_at=scheduled_at,
                target_url=target_url,
                jitter_minutes=jitter_minutes,
                slice_duration_min=slice_duration_min,
                swap_out_after=swap_out_after,
                publish_mode=publish_mode,
                run_now=run_now,
            )
        )

    def fanout_social_post(
        self,
        title: str,
        profiles: list[str],
        *,
        content_body: str = "",
        media_paths: list[str] | None = None,
        media_urls: list[str] | None = None,
        platform: str = "",
        scheduled_at: str = "",
        target_url: str = "",
        stagger_minutes: int = 15,
        jitter_minutes: int = 12,
        auto_match_platform: bool = True,
        slice_duration_min: int = 10,
        swap_out_after: bool = True,
        publish_mode: str = "auto",
    ) -> dict[str, Any]:
        pids = _resolve_profile_ids(self.client, profiles)
        if not pids:
            raise BrowserCLIError("INVALID_PROFILES", "fanout_social_post requires at least one profile.", transient=False)
        return _call_social_calendar(
            lambda: self.client.fanout_social_post(
                title,
                pids,
                content_body=content_body,
                media_paths=media_paths,
                media_urls=media_urls,
                platform=platform,
                scheduled_at=scheduled_at,
                target_url=target_url,
                stagger_minutes=stagger_minutes,
                jitter_minutes=jitter_minutes,
                auto_match_platform=auto_match_platform,
                slice_duration_min=slice_duration_min,
                swap_out_after=swap_out_after,
                publish_mode=publish_mode,
            )
        )

    def batch_schedule_social_posts(
        self,
        items: list[dict[str, Any]],
        *,
        profile: str = "",
        platform: str = "TikTok",
        start_at: str = "",
        interval_minutes: int = 720,
        jitter_minutes: int = 12,
        swap_out_after: bool = True,
        publish_mode: str = "auto",
    ) -> dict[str, Any]:
        default_pid = _resolve_profile_id(self.client, profile) if profile else (self.active_profile_id or None)
        resolved_items: list[dict[str, Any]] = []
        for raw in items:
            entry = dict(raw)
            prof_ref = str(entry.pop("profile", "") or "").strip()
            if prof_ref and not entry.get("profile_id"):
                entry["profile_id"] = _resolve_profile_id(self.client, prof_ref)
            resolved_items.append(entry)
        return _call_social_calendar(
            lambda: self.client.batch_schedule_social_posts(
                resolved_items,
                profile_id=default_pid,
                platform=platform,
                start_at=start_at,
                interval_minutes=interval_minutes,
                jitter_minutes=jitter_minutes,
                swap_out_after=swap_out_after,
                publish_mode=publish_mode,
            )
        )

    def list_social_calendar(self, *, month: str = "", profile: str = "", status: str = "all") -> list[dict[str, Any]]:
        pid = _resolve_profile_id(self.client, profile) if profile else ""
        return _call_social_calendar(lambda: self.client.list_social_calendar(month=month, profile_id=pid, status=status))

    def run_social_calendar_task(self, task_id: str) -> dict[str, Any]:
        return _call_social_calendar(lambda: self.client.run_social_calendar_task(task_id))

    def api_help(self, topic: str = "") -> str:
        text = format_api_help(topic)
        self.log(text)
        return text

    def build_namespace(self) -> dict[str, Any]:
        return {
            "session": self,
            "client": self.client,
            "list_profiles": self.list_profiles,
            "use_default_browser": self.use_default_browser,
            "create_profile": self.create_profile,
            "use_profile": self.use_profile,
            "stop_profile": self.stop_profile,
            "list_tabs": self.list_tabs,
            "use_tab": self.use_tab,
            "activate_tab": self.activate_tab,
            "new_tab": self.new_tab,
            "close_tab": self.close_tab,
            "open_or_reuse_tab": self.open_or_reuse_tab,
            "go_back": self.go_back,
            "go_forward": self.go_forward,
            "reload": self.reload,
            "snapshot_text": self.snapshot_text,
            "resolve_target": self.resolve_target,
            "capture_network_json": self.capture_network_json,
            "click": self.click,
            "fill": self.fill,
            "select_option": self.select_option,
            "upload": self.upload,
            "hover": self.hover,
            "move_mouse": self.move_mouse,
            "drag": self.drag,
            "press": self.press,
            "scroll": self.scroll,
            "handle_dialog": self.handle_dialog,
            "wait_for_download": self.wait_for_download,
            "wait_for": self.wait_for,
            "wait_for_human": self.wait_for_human,
            "js": self.js,
            "cdp": self.cdp,
            "screenshot": self.screenshot,
            "set_input_mode": self.set_input_mode,
            "set_pace": self.set_pace,
            "site": self.site,
            "get_totp": self.get_totp,
            "autofill": self.autofill,
            "autofill_email_otp": self.autofill_email_otp,
            "autofill_sms_otp": self.autofill_sms_otp,
            "paste_human": self.paste_human,
            "warmup": self.warmup,
            "broadcast": self.broadcast,
            "arrange_windows": self.arrange_windows,
            "stage_social_media": self.stage_social_media,
            "schedule_social_post": self.schedule_social_post,
            "fanout_social_post": self.fanout_social_post,
            "batch_schedule_social_posts": self.batch_schedule_social_posts,
            "list_social_calendar": self.list_social_calendar,
            "run_social_calendar_task": self.run_social_calendar_task,
            "log": self.log,
            "help": self.api_help,
            "sleep": time.sleep,
            "json": json,
        }


def run_script(code: str, session: MoltskinBrowserSession) -> dict[str, Any]:
    ns = session.build_namespace()
    compiled = compile(code, "<moltskin-browser>", "exec")
    exec(compiled, ns, ns)  # noqa: S102
    return ns


ALLOWED_BATCH_ACTIONS = frozenset(
    {
        "open_or_reuse_tab",
        "snapshot_text",
        "click",
        "fill",
        "select_option",
        "hover",
        "press",
        "scroll",
        "wait_for",
        "sleep",
    }
)


def _step_input_override(step: dict[str, Any], default: InputMode) -> InputMode | None:
    if any(key in step and step[key] is not None for key in ("input_mode", "fast", "humanize")):
        return parse_request_input_mode(step, default=default)
    return None


def execute_steps(
    session: MoltskinBrowserSession,
    steps: list[dict[str, Any]],
    *,
    max_steps: int = 20,
) -> dict[str, Any]:
    """Execute a whitelisted list of structured browser steps (no exec/shell, safe for built-in Agent)."""
    if not isinstance(steps, list) or not steps:
        raise BrowserCLIError("INVALID_STEPS", "steps must be a non-empty list.", transient=False)
    if len(steps) > max_steps:
        raise BrowserCLIError("TOO_MANY_STEPS", f"At most {max_steps} steps per batch.", transient=False)

    results: list[dict[str, Any]] = []
    last_snapshot = ""

    for idx, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise BrowserCLIError("INVALID_STEP", f"Step #{idx} must be an object.", transient=False)
        action = str(step.get("action") or "").strip().lower()
        if action not in ALLOWED_BATCH_ACTIONS:
            raise BrowserCLIError(
                "DISALLOWED_ACTION",
                f"Step #{idx} action '{action}' is not allowed. Allowed: {sorted(ALLOWED_BATCH_ACTIONS)}",
                transient=False,
            )

        if action == "open_or_reuse_tab":
            url = str(step.get("url") or "").strip()
            res = session.open_or_reuse_tab(
                url,
                wait=bool(step.get("wait", True)),
                timeout=float(step.get("timeout", 20.0)),
            )
            results.append({"step": idx, "action": action, "url": res.get("url", url), "reused": bool(res.get("reused"))})
        elif action == "snapshot_text":
            snap = session.snapshot_text(
                max_elements=int(step.get("max_elements", 80)),
                include_text=bool(step.get("include_text", True)),
                text_limit=int(step.get("text_limit", 2400)),
                scope=str(step.get("scope") or "all"),
            )
            last_snapshot = snap
            results.append({"step": idx, "action": action, "chars": len(snap)})
        elif action == "click":
            target = str(step.get("target") or step.get("selector") or "").strip()
            step_mode = _step_input_override(step, session.input_mode)
            res = session.click(
                target,
                button=str(step.get("button") or "left"),
                click_count=int(step.get("click_count", 1)),
                humanize=step_mode,
                speed=float(step.get("speed") or 1.0),
            )
            results.append({"step": idx, "action": action, "target": target, "ok": True, "selector": res.get("selector", "")})
        elif action == "fill":
            target = str(step.get("target") or step.get("selector") or "").strip()
            val = str(step.get("value") if step.get("value") is not None else step.get("text") or "")
            step_mode = _step_input_override(step, session.input_mode)
            res = session.fill(
                target,
                val,
                clear=bool(step.get("clear", True)),
                submit=bool(step.get("submit", False)),
                humanize=step_mode,
                speed=float(step.get("speed") or 1.0),
            )
            results.append({"step": idx, "action": action, "target": target, "chars": len(val), "ok": True})
        elif action == "select_option":
            target = str(step.get("target") or step.get("selector") or "").strip()
            val = str(step.get("value") if step.get("value") is not None else step.get("text") or "")
            step_mode = _step_input_override(step, session.input_mode)
            session.select_option(target, val, humanize=step_mode)
            results.append({"step": idx, "action": action, "target": target, "value": val, "ok": True})
        elif action == "hover":
            target = str(step.get("target") or step.get("selector") or "").strip()
            step_mode = _step_input_override(step, session.input_mode)
            session.hover(target, humanize=step_mode, speed=float(step.get("speed") or 1.0))
            results.append({"step": idx, "action": action, "target": target, "ok": True})
        elif action == "press":
            key = str(step.get("key") or "Enter")
            step_mode = _step_input_override(step, session.input_mode)
            session.press(key, humanize=step_mode, speed=float(step.get("speed") or 1.0))
            results.append({"step": idx, "action": action, "key": key, "ok": True})
        elif action == "scroll":
            dy = float(step.get("delta_y", 600))
            dx = float(step.get("delta_x", 0))
            step_mode = _step_input_override(step, session.input_mode)
            session.scroll(delta_y=dy, delta_x=dx, humanize=step_mode, speed=float(step.get("speed") or 1.0))
            results.append({"step": idx, "action": action, "delta_y": dy, "ok": True})
        elif action == "wait_for":
            res = session.wait_for(
                selector=step.get("selector") or step.get("target"),
                text=step.get("text"),
                url_contains=step.get("url_contains"),
                state=str(step.get("state") or "visible"),
                timeout=float(step.get("timeout", 15.0)),
            )
            results.append({"step": idx, "action": action, "ok": True, "matched": res})
        elif action == "sleep":
            secs = max(0.0, min(5.0, float(step.get("seconds", 0.5))))
            time.sleep(secs)
            results.append({"step": idx, "action": action, "seconds": secs})

    return {
        "ok": True,
        "steps_executed": len(results),
        "active_target_id": session.active_target_id,
        "results": results,
        "last_snapshot": last_snapshot,
    }


def _notify_desktop(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        safe_title = title.replace('"', '\\"')
        safe_msg = message.replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe_msg}" with title "{safe_title}"'],
            check=False,
            capture_output=True,
            timeout=2.0,
        )
    except Exception:  # noqa: BLE001
        pass


# ---- Skill & CLI installer --------------------------------------------------

AGENT_META: tuple[dict[str, str], ...] = (
    {"id": "claude", "name": "Claude Code", "home_dir": ".claude"},
    {"id": "codex", "name": "Codex CLI", "home_dir": ".codex"},
    {"id": "antigravity", "name": "Antigravity", "home_dir": ".gemini"},
    {"id": "cursor", "name": "Cursor", "home_dir": ".cursor"},
)


def default_skill_targets(home: Path | None = None) -> dict[str, Path]:
    h = home or Path.home()
    return {
        "claude": h / ".claude" / "skills" / "moltskin-browser",
        "codex": h / ".codex" / "skills" / "moltskin-browser",
        "antigravity": h / ".gemini" / "config" / "skills" / "moltskin-browser",
        "cursor": h / ".cursor" / "skills" / "moltskin-browser",
    }


def _skill_bin_path(home: Path) -> Path:
    name = "moltskin-browser.cmd" if sys.platform == "win32" else "moltskin-browser"
    return home / ".local" / "bin" / name


def detect_agent_skills(home: Path | None = None) -> dict[str, Any]:
    h = home or Path.home()
    targets = default_skill_targets(h)
    bin_path = _skill_bin_path(h)
    agents: list[dict[str, Any]] = []
    for meta in AGENT_META:
        aid = meta["id"]
        dest = targets[aid]
        detected = (h / meta["home_dir"]).exists()
        installed = (dest / "SKILL.md").exists()
        agents.append(
            {
                "id": aid,
                "name": meta["name"],
                "detected": detected,
                "installed": installed,
                "skill_path": str(dest),
            }
        )
    return {
        "skill_source": str(SKILL_SOURCE_DIR),
        "bin_path": str(bin_path),
        "bin_installed": bin_path.exists(),
        "agents": agents,
    }


def _find_python_executable() -> str:
    for rel in ((".venv", "bin", "python"), (".venv", "Scripts", "python.exe")):
        venv_py = ROOT.joinpath(*rel)
        if venv_py.exists():
            return str(venv_py)
    return sys.executable


def install_skills(
    *,
    targets: list[str] | None = None,
    home: Path | None = None,
    install_bin: bool = True,
) -> dict[str, Any]:
    if not (SKILL_SOURCE_DIR / "SKILL.md").exists():
        raise FileNotFoundError(f"Skill source not found: {SKILL_SOURCE_DIR / 'SKILL.md'}")

    all_targets = default_skill_targets(home)
    h = home or Path.home()
    if targets:
        selected = {k: all_targets[k] for k in targets if k in all_targets}
    else:
        # Always install for claude, codex, antigravity; include cursor if ~/.cursor exists
        selected = {
            k: v
            for k, v in all_targets.items()
            if k in ("claude", "codex", "antigravity") or (h / f".{k}").exists()
        }

    installed: dict[str, str] = {}
    for name, dest in selected.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink() or dest.exists():
            if dest.is_symlink():
                dest.unlink()
            elif dest.is_dir():
                # Keep user's custom directory intact if non-symlink; refresh bundled skill files inside.
                shutil.copytree(SKILL_SOURCE_DIR, dest, dirs_exist_ok=True)
                installed[name] = str(dest)
                continue
            else:
                dest.unlink()
        if sys.platform == "win32":
            # Creating symlinks on Windows needs Developer Mode / elevation; copy the skill directory instead.
            shutil.copytree(SKILL_SOURCE_DIR, dest, dirs_exist_ok=True)
        else:
            try:
                dest.symlink_to(SKILL_SOURCE_DIR)
            except OSError:
                shutil.copytree(SKILL_SOURCE_DIR, dest, dirs_exist_ok=True)
        installed[name] = str(dest)

    bin_path_str = ""
    if install_bin:
        bin_dir = h / ".local" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        bin_path = _skill_bin_path(h)
        py_exec = _find_python_executable()
        if sys.platform == "win32":
            wrapper = (
                "@echo off\r\n"
                f'set "PYTHONPATH={ROOT};%PYTHONPATH%"\r\n'
                f'"{py_exec}" -m moltskin.browser_cli %*\r\n'
            )
            bin_path.write_text(wrapper, encoding="utf-8", newline="")
        else:
            wrapper = (
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                f'export PYTHONPATH="{ROOT}:${{PYTHONPATH:-}}"\n'
                f'exec "{py_exec}" -m moltskin.browser_cli "$@"\n'
            )
            bin_path.write_text(wrapper, encoding="utf-8")
            bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        bin_path_str = str(bin_path)

    return {"skill_source": str(SKILL_SOURCE_DIR), "installed": installed, "bin": bin_path_str}


# ---- CLI entrypoint ---------------------------------------------------------

def _cmd_status(args: argparse.Namespace) -> int:
    with MoltskinClient(base_url=args.base_url, token=args.token) as client:
        engine = client.engine_info()
        profiles = client.list_profiles()
        kernels_info: list[dict[str, Any]] = []
        try:
            kdata = client._request("GET", "/kernels")
            kernels_info = [
                {
                    "version": k.get("version"),
                    "channel": k.get("channel"),
                    "installed": bool(k.get("installed")),
                    "is_default": bool(k.get("is_default")),
                }
                for k in (kdata.get("kernels") or [])
            ]
        except Exception:  # noqa: BLE001
            pass
        default_browser_info = None
        try:
            db_state = client.get_default_browser()
            db_prof = db_state.get("profile") if isinstance(db_state, dict) else None
            if isinstance(db_prof, dict):
                default_browser_info = {
                    "id": db_prof.get("id"),
                    "name": db_prof.get("name"),
                    "running": bool(db_prof.get("status") == "running" or db_prof.get("running")),
                }
        except Exception:  # noqa: BLE001
            pass
        payload = {
            "service_url": client.base_url,
            "engine": engine.get("mode") or engine.get("version") or "ready",
            "caller_agent": detect_caller_agent(getattr(args, "agent", None)) or "cli",
            "default_browser": default_browser_info,
            "profiles_total": len(profiles),
            "running_profiles": [
                {
                    "id": p.get("id"),
                    "name": p.get("name"),
                    "agent_control": p.get("agent_control"),
                }
                for p in profiles
                if p.get("running") or p.get("status") == "running"
            ],
            "kernels": kernels_info,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_profiles(args: argparse.Namespace) -> int:
    with MoltskinClient(base_url=args.base_url, token=args.token) as client:
        profiles = client.list_profiles()
        items = [
            {
                "id": p.get("id", ""),
                "name": p.get("name", ""),
                "running": bool(p.get("running") or p.get("status") == "running"),
                "is_default_browser": bool(p.get("is_default_browser", False)),
                "proxy_id": p.get("proxy_id") or "",
                "kernel_version": (p.get("fingerprint") or {}).get("chromium_kernel_version", "")
                if isinstance(p.get("fingerprint"), dict)
                else p.get("chromium_kernel_version", ""),
            }
            for p in profiles
        ]
        if getattr(args, "running", False):
            items = [item for item in items if item["running"]]
        print(json.dumps(items, ensure_ascii=False, indent=2))
    return 0


def _resolve_cli_input_mode(args: argparse.Namespace) -> InputMode:
    if getattr(args, "fast", False) and getattr(args, "human", False):
        raise ValueError("Cannot pass both --fast and --human.")
    if getattr(args, "fast", False):
        return "fast"
    if getattr(args, "human", False):
        return "human"
    return normalize_input_mode(getattr(args, "mode", "auto"), default="auto")


def _cmd_run(args: argparse.Namespace) -> int:
    if args.code is not None:
        code = args.code
    elif args.file:
        code = Path(args.file).read_text(encoding="utf-8")
    else:
        if sys.stdin.isatty():
            print("Reading script from stdin (or pass -c CODE / -f FILE). Use Ctrl-D to run.", file=sys.stderr)
        code = sys.stdin.read()

    if not code.strip():
        print("No script provided on stdin.", file=sys.stderr)
        return 2

    input_mode = _resolve_cli_input_mode(args)
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        session = MoltskinBrowserSession(client, input_mode=input_mode, persist_refs=True)
        if args.profile:
            session.use_profile(
                args.profile,
                create=not getattr(args, "no_create", False),
                kernel=args.kernel or "",
                proxy=args.proxy or "",
                os_family=getattr(args, "os_family", "auto") or "auto",
            )
        run_script(code, session)
    return 0


def _cmd_site(args: argparse.Namespace) -> int:
    from moltskin import site_cli

    fmt = getattr(args, "format", "json") or "json"
    if args.platform == "list" or not args.action:
        print(site_cli.format_site_output(site_cli.list_site_directory(), fmt))
        return 0

    query = " ".join(args.query or []).strip()
    # Try sub-second Tier-1 public API fast path before connecting to local daemon
    if not args.profile and not args.proxy:
        fast = site_cli._try_direct_fast_path(
            (args.platform or "").strip().lower(),
            (args.action or "").strip().lower(),
            query,
            args.limit,
            t0=time.monotonic(),
        )
        if fast is not None:
            print(site_cli.format_site_output(fast, fmt))
            return 0

    input_mode = _resolve_cli_input_mode(args)
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        session = MoltskinBrowserSession(client, input_mode=input_mode)
        res = site_cli.run_site_action(
            session,
            args.platform,
            args.action,
            query=query,
            profile=args.profile or "",
            limit=args.limit,
            kernel=args.kernel or "",
            proxy=args.proxy or "",
            wait_seconds=args.timeout,
        )
    print(site_cli.format_site_output(res, fmt))
    return 0


def _cmd_open(args: argparse.Namespace) -> int:
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        res = client.launch_default_browser(url=args.url or "", focus=not args.background, actor=agent_src)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_autofill(args: argparse.Namespace) -> int:
    if args.email_otp and args.sms_otp:
        raise ValueError("Cannot pass both --email-otp and --sms-otp.")
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        pid = _resolve_profile_id(client, args.profile)
        if args.email_otp:
            res = client.autofill_email_otp(
                pid,
                target_id=args.target_id or "",
                submit=args.submit,
                timeout_sec=args.timeout,
            )
        elif args.sms_otp:
            res = client.autofill_sms_otp(
                pid,
                target_id=args.target_id or "",
                submit=args.submit,
                timeout_sec=args.timeout,
            )
        else:
            res = client.autofill(
                pid,
                submit=args.submit,
                target_id=args.target_id or "",
                platform=args.platform or "",
                speed=args.speed,
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_totp(args: argparse.Namespace) -> int:
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        pid = _resolve_profile_id(client, args.profile)
        res = client.get_totp(pid, platform=args.platform or "")
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_paste_human(args: argparse.Namespace) -> int:
    text = _read_text_arg(args.text, args.text_file, allow_stdin=True)
    if not text:
        raise ValueError("Provide text via --text, --text-file, or stdin.")
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        pid = _resolve_profile_id(client, args.profile)
        res = client.paste_human(
            pid,
            text,
            selector=args.selector or "",
            clear=args.clear,
            submit=args.submit,
            target_id=args.target_id or "",
            speed=args.speed,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_warmup(args: argparse.Namespace) -> int:
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        pids = _resolve_profile_ids(client, args.profiles)
        if not pids:
            raise ValueError("Provide at least one profile via --profile / --profiles.")
        urls = [u.strip() for u in (args.urls or []) if u and u.strip()] or None
        if len(pids) == 1:
            res = client.warmup_profile(
                pids[0],
                preset=args.preset,
                urls=urls,
                dwell_seconds=args.dwell,
                scroll_rounds=args.scroll_rounds,
            )
        else:
            res = client.warmup_batch(
                pids,
                preset=args.preset,
                urls=urls,
                dwell_seconds=args.dwell,
                scroll_rounds=args.scroll_rounds,
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_broadcast(args: argparse.Namespace) -> int:
    texts: list[str] = list(args.window_text or [])
    if args.texts_file:
        raw_txt = Path(args.texts_file).expanduser().read_text(encoding="utf-8").strip()
        if raw_txt.startswith("["):
            parsed = json.loads(raw_txt)
            if not isinstance(parsed, list):
                raise ValueError("--texts-file JSON must be an array of strings.")
            texts.extend(str(item) for item in parsed if str(item).strip())
        else:
            texts.extend(line.strip() for line in raw_txt.splitlines() if line.strip())
    text = _read_text_arg(args.text, args.text_file, allow_stdin=False)
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        pids = _resolve_profile_ids(client, args.profiles) if args.profiles else None
        res = client.broadcast_windows(
            args.action,
            profile_ids=pids,
            url=args.url or "",
            text=text,
            texts_per_window=texts or None,
            selector=args.selector or "",
            delta_y=args.delta_y,
            clear=args.clear,
            submit=args.submit,
            speed=args.speed,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_arrange(args: argparse.Namespace) -> int:
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        pids = _resolve_profile_ids(client, args.profiles) if args.profiles else None
        res = client.arrange_windows(
            layout=args.layout,
            profile_ids=pids,
            screen_width=args.screen_width,
            screen_height=args.screen_height,
            columns=args.columns,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def _cmd_social(args: argparse.Namespace) -> int:
    agent_src = detect_caller_agent(getattr(args, "agent", None)) or "cli"
    action = args.social_action
    with MoltskinClient(base_url=args.base_url, token=args.token, agent_source=agent_src) as client:
        if action == "stage":
            res = client.stage_social_media(args.file_path)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "schedule":
            body = _read_text_arg(args.body, args.body_file, allow_stdin=False)
            pid = _resolve_profile_id(client, args.profile) if args.profile else None
            res = _call_social_calendar(
                lambda: client.schedule_social_post(
                    args.title,
                    content_body=body,
                    media_paths=args.media or None,
                    media_urls=args.media_url or None,
                    profile_id=pid,
                    platform=args.platform,
                    scheduled_at=args.at or "",
                    target_url=args.target_url or "",
                    jitter_minutes=args.jitter,
                    slice_duration_min=args.slice_min,
                    swap_out_after=not args.no_swap_out,
                    publish_mode="draft" if args.draft else "auto",
                    run_now=args.run_now,
                )
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "fanout":
            body = _read_text_arg(args.body, args.body_file, allow_stdin=False)
            pids = _resolve_profile_ids(client, args.profiles)
            if not pids:
                raise ValueError("Provide at least one profile via --profiles.")
            res = _call_social_calendar(
                lambda: client.fanout_social_post(
                    args.title,
                    pids,
                    content_body=body,
                    media_paths=args.media or None,
                    media_urls=args.media_url or None,
                    platform=args.platform or "",
                    scheduled_at=args.at or "",
                    target_url=args.target_url or "",
                    stagger_minutes=args.stagger,
                    jitter_minutes=args.jitter,
                    auto_match_platform=not args.no_auto_match,
                    slice_duration_min=args.slice_min,
                    swap_out_after=not args.no_swap_out,
                    publish_mode="draft" if args.draft else "auto",
                )
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "batch":
            raw_json = (
                Path(args.file).expanduser().read_text(encoding="utf-8")
                if args.file and args.file != "-"
                else sys.stdin.read()
            )
            if not raw_json.strip():
                raise ValueError("Provide a JSON array of items via --file or stdin.")
            parsed = json.loads(raw_json)
            raw_items = parsed.get("items") if isinstance(parsed, dict) else parsed
            if not isinstance(raw_items, list) or not raw_items:
                raise ValueError("Batch input must be a non-empty JSON array (or {\"items\": [...]}).")
            resolved_items: list[dict[str, Any]] = []
            for raw in raw_items:
                if not isinstance(raw, dict):
                    raise ValueError("Each batch item must be a JSON object.")
                entry = dict(raw)
                prof_ref = str(entry.pop("profile", "") or "").strip()
                if prof_ref and not entry.get("profile_id"):
                    entry["profile_id"] = _resolve_profile_id(client, prof_ref)
                resolved_items.append(entry)
            default_pid = _resolve_profile_id(client, args.profile) if args.profile else None
            res = _call_social_calendar(
                lambda: client.batch_schedule_social_posts(
                    resolved_items,
                    profile_id=default_pid,
                    platform=args.platform,
                    start_at=args.start_at or "",
                    interval_minutes=args.interval,
                    jitter_minutes=args.jitter,
                    swap_out_after=not args.no_swap_out,
                    publish_mode="draft" if args.draft else "auto",
                )
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "list":
            pid = _resolve_profile_id(client, args.profile) if args.profile else ""
            tasks = _call_social_calendar(
                lambda: client.list_social_calendar(month=args.month or "", profile_id=pid, status=args.status)
            )
            if args.format == "table":
                print(_format_social_calendar_table(tasks))
            else:
                print(json.dumps(tasks, ensure_ascii=False, indent=2))
            return 0

        if action == "run":
            res = _call_social_calendar(lambda: client.run_social_calendar_task(args.task_id))
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "delete":
            res = _call_social_calendar(lambda: client.delete_social_calendar_task(args.task_id))
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "pause":
            pid = _resolve_profile_id(client, args.profile) if args.profile else None
            res = _call_social_calendar(lambda: client.emergency_pause_social_calendar(profile_id=pid))
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if action == "resume":
            res = _call_social_calendar(lambda: client.resume_paused_social_calendar())
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        raise ValueError(f"Unsupported social subcommand: {action}")


def _cmd_install_skills(args: argparse.Namespace) -> int:
    targets = [t.strip().lower() for t in args.targets.split(",") if t.strip()] if args.targets else None
    result = install_skills(targets=targets, install_bin=not args.no_bin)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="moltskin-browser",
        description="Code-driven batch browser CLI for Claude Code, Codex, Antigravity & Cursor.",
    )
    parser.add_argument("--base-url", default=None, help="Override Moltskin Core API URL")
    parser.add_argument("--token", default=None, help="Override Moltskin API token")
    parser.add_argument("--agent", default=None, help="Override caller agent badge (antigravity|claude|codex|cursor|cli)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Check Moltskin daemon, default browser, kernels and running profiles")
    p_status.set_defaults(func=_cmd_status)

    p_open = sub.add_parser("open", help="Launch or focus the Default Main Browser (optionally opening a URL)")
    p_open.add_argument("url", nargs="?", default="", help="Optional http(s) URL to open in a new tab")
    p_open.add_argument("--background", action="store_true", help="Do not steal foreground focus")
    p_open.set_defaults(func=_cmd_open)

    p_profiles = sub.add_parser("profiles", help="List existing fingerprint profiles in the control panel")
    p_profiles.add_argument("--running", action="store_true", help="Only show currently running profiles")
    p_profiles.set_defaults(func=_cmd_profiles)

    p_help = sub.add_parser("help", help="Print the compact batch helper API reference")
    p_help.add_argument("topic", nargs="?", default="", help="Optional topic (profiles|tabs|inspect|interact|social|util)")
    p_help.set_defaults(func=lambda a: (print(format_api_help(a.topic)), 0)[1])

    p_run = sub.add_parser("run", help="Execute a batch browser script from stdin, -c, or -f")
    p_run.add_argument("--profile", "-p", default="", help="Profile name or ID to select/launch before running")
    p_run.add_argument("--no-create", action="store_true", help="Fail if --profile does not already exist in the control panel")
    p_run.add_argument("--os", dest="os_family", default="auto", choices=("auto", "macos", "windows", "linux"), help="OS fingerprint preset when auto-creating a profile")
    p_run.add_argument("--kernel", default="", help="Chromium kernel version when auto-creating a profile (e.g. 159.0.8154.59)")
    p_run.add_argument("--proxy", default="", help="Proxy URI or pool ID (px_...) when auto-creating a profile")
    p_run.add_argument(
        "--mode",
        default="auto",
        choices=("auto", "fast", "human"),
        help="Input mode: auto (biometric on social/high-risk sites, fast on normal tasks), fast, or human",
    )
    p_run.add_argument("--fast", action="store_true", help="Shorthand for --mode fast (direct CDP input + no inter-action pause)")
    p_run.add_argument("--human", action="store_true", help="Shorthand for --mode human (always use biometric trajectories, typing & pacing)")
    p_run.add_argument("-c", "--code", default=None, help="Inline Python snippet")
    p_run.add_argument("-f", "--file", default="", help="Path to Python script file")
    p_run.set_defaults(func=_cmd_run)

    p_site = sub.add_parser(
        "site",
        help="12-platform structured CLI (youtube|x|tiktok|instagram|linkedin|douyin|amazon|reddit|threads|facebook|github|hn|list)",
    )
    p_site.add_argument("platform", help="Platform key/alias (youtube|x|tiktok|ig|linkedin|dy|amazon|reddit|th|fb|github|hn) or 'list'")
    p_site.add_argument("action", nargs="?", default="", help="Platform action (e.g. search|trending|transcript|comments|product|thread|profile|hot|video|jobs|repo|top)")
    p_site.add_argument("query", nargs="*", help="Optional search query, URL, handle, or ASIN")
    p_site.add_argument("--profile", "-p", default="", help="Profile name or ID (auto-selects matching profile if omitted)")
    p_site.add_argument("--limit", "-n", type=int, default=8, help="Max structured items to return (default 8)")
    p_site.add_argument("--format", "-f", choices=("json", "md", "table"), default="json", help="Output format: json (default), md, or table")
    p_site.add_argument("--timeout", type=float, default=10.0, help="Max seconds to wait for results (default 10)")
    p_site.add_argument("--kernel", default="", help="Chromium kernel version when auto-creating a profile")
    p_site.add_argument("--proxy", default="", help="Proxy URL when auto-creating a profile")
    p_site.add_argument(
        "--mode",
        default="auto",
        choices=("auto", "fast", "human"),
        help="Input mode: auto (biometric on social/high-risk sites, fast on normal tasks), fast, or human",
    )
    p_site.add_argument("--fast", action="store_true", help="Shorthand for --mode fast (direct CDP input + no inter-action pause)")
    p_site.add_argument("--human", action="store_true", help="Shorthand for --mode human (always use biometric trajectories, typing & pacing)")
    p_site.set_defaults(func=_cmd_site)

    p_autofill = sub.add_parser("autofill", help="Human-type saved login credentials / 2FA / email or SMS OTP into the active page")
    p_autofill.add_argument("--profile", "-p", required=True, help="Profile name or ID (must be running on the target page)")
    p_autofill.add_argument("--submit", action="store_true", help="Press Enter / submit after filling")
    p_autofill.add_argument("--platform", default="", help="Optional platform key when a profile binds multiple accounts")
    p_autofill.add_argument("--target-id", default="", help="Optional specific tab target_id")
    p_autofill.add_argument("--speed", type=float, default=1.15, help="Typing speed multiplier (default 1.15)")
    p_autofill.add_argument("--email-otp", action="store_true", help="Fetch and fill the latest bound email OTP instead of password login")
    p_autofill.add_argument("--sms-otp", action="store_true", help="Fetch and fill the latest bound SMS OTP instead of password login")
    p_autofill.add_argument("--timeout", type=float, default=12.0, help="Seconds to wait for email/SMS OTP (default 12)")
    p_autofill.set_defaults(func=_cmd_autofill)

    p_totp = sub.add_parser("totp", help="Generate the current 6-digit RFC 6238 2FA TOTP code for a profile")
    p_totp.add_argument("--profile", "-p", required=True, help="Profile name or ID")
    p_totp.add_argument("--platform", default="", help="Optional platform key")
    p_totp.set_defaults(func=_cmd_totp)

    p_paste = sub.add_parser("paste-human", help="Type text character-by-character with biometric cadence (avoids Ctrl+V paste events)")
    p_paste.add_argument("--profile", "-p", required=True, help="Profile name or ID")
    p_paste.add_argument("--text", "-t", default=None, help="Text to type (or use --text-file / stdin)")
    p_paste.add_argument("--text-file", default="", help="Read text to type from a UTF-8 file")
    p_paste.add_argument("--selector", "-s", default="", help="Optional CSS selector to focus before typing")
    p_paste.add_argument("--clear", action="store_true", help="Clear existing field value before typing")
    p_paste.add_argument("--submit", action="store_true", help="Submit after typing")
    p_paste.add_argument("--target-id", default="", help="Optional specific tab target_id")
    p_paste.add_argument("--speed", type=float, default=1.2, help="Typing speed multiplier (default 1.2)")
    p_paste.set_defaults(func=_cmd_paste_human)

    p_warmup = sub.add_parser("warmup", help="Run Cookie Robot warm-up on one or more profiles to build organic browsing history")
    p_warmup.add_argument(
        "--profile",
        "--profiles",
        "-p",
        dest="profiles",
        action="append",
        required=True,
        help="Profile name(s) or ID(s) (repeatable or comma-separated)",
    )
    p_warmup.add_argument("--preset", default="social_global", help="Warm-up preset: social_global, ecommerce_us, tech_creator")
    p_warmup.add_argument("--url", dest="urls", action="append", default=[], help="Custom http(s) URL to visit (repeatable; overrides preset)")
    p_warmup.add_argument("--dwell", type=float, default=2.0, help="Seconds to dwell per URL (default 2.0)")
    p_warmup.add_argument("--scroll-rounds", type=int, default=2, help="Scroll rounds per URL (default 2)")
    p_warmup.set_defaults(func=_cmd_warmup)

    p_broadcast = sub.add_parser("broadcast", help="Synchronize an action across multiple open windows")
    p_broadcast.add_argument("action", choices=("navigate", "paste_same", "paste_unique", "scroll"), help="Synchronized action")
    p_broadcast.add_argument(
        "--profiles",
        "--profile",
        "-p",
        dest="profiles",
        action="append",
        default=[],
        help="Target profile name(s) or ID(s) (repeatable or comma-separated; defaults to all running windows)",
    )
    p_broadcast.add_argument("--url", default="", help="URL for action=navigate")
    p_broadcast.add_argument("--text", "-t", default=None, help="Shared text for action=paste_same")
    p_broadcast.add_argument("--text-file", default="", help="Read shared text from UTF-8 file for action=paste_same")
    p_broadcast.add_argument("--window-text", action="append", default=[], help="Per-window text for action=paste_unique (repeatable)")
    p_broadcast.add_argument("--texts-file", default="", help="JSON array or line-separated file of per-window texts for action=paste_unique")
    p_broadcast.add_argument("--selector", "-s", default="", help="Optional CSS selector to focus before typing/scrolling")
    p_broadcast.add_argument("--delta-y", type=float, default=500.0, help="Vertical scroll delta for action=scroll (default 500)")
    p_broadcast.add_argument("--clear", action="store_true", help="Clear existing field before typing")
    p_broadcast.add_argument("--submit", action="store_true", help="Submit after typing")
    p_broadcast.add_argument("--speed", type=float, default=1.3, help="Typing speed multiplier (default 1.3)")
    p_broadcast.set_defaults(func=_cmd_broadcast)

    p_arrange = sub.add_parser("arrange", help="Tile or cascade open browser windows on screen")
    p_arrange.add_argument("--layout", default="grid", choices=("grid", "horizontal", "cascade"), help="Window layout (default grid)")
    p_arrange.add_argument(
        "--profiles",
        "--profile",
        "-p",
        dest="profiles",
        action="append",
        default=[],
        help="Target profile name(s) or ID(s) (defaults to all running windows)",
    )
    p_arrange.add_argument("--screen-width", type=int, default=1728, help="Available screen width in px (default 1728)")
    p_arrange.add_argument("--screen-height", type=int, default=1040, help="Available screen height in px (default 1040)")
    p_arrange.add_argument("--columns", type=int, default=0, help="Grid column count (0 = auto)")
    p_arrange.set_defaults(func=_cmd_arrange)

    p_social = sub.add_parser("social", help="Social Operations Calendar: stage media, schedule, multi-window fanout, batch, list & run")
    social_sub = p_social.add_subparsers(dest="social_action", required=True)

    p_s_stage = social_sub.add_parser("stage", help="Ingest a local video/image into Moltskin's media vault")
    p_s_stage.add_argument("file_path", help="Local path to .mp4/.mov/.webm/.png/.jpg/.webp/.gif")
    p_s_stage.set_defaults(func=_cmd_social)

    p_s_sched = social_sub.add_parser("schedule", help="Schedule a single social post in the Social Calendar")
    p_s_sched.add_argument("--title", required=True, help="Post title / task summary")
    p_s_sched.add_argument("--body", default=None, help="Post caption / hashtags")
    p_s_sched.add_argument("--body-file", default="", help="Read caption / hashtags from UTF-8 file")
    p_s_sched.add_argument("--media", action="append", default=[], help="Local media path to auto-stage (repeatable)")
    p_s_sched.add_argument("--media-url", action="append", default=[], help="Already-staged /api/v1/social-ops/media/... URL (repeatable)")
    p_s_sched.add_argument("--profile", "-p", default="", help="Target profile name or ID")
    p_s_sched.add_argument("--platform", default="TikTok", help="Platform name (e.g. TikTok, Xiaohongshu, X, Instagram, YouTube, Douyin)")
    p_s_sched.add_argument("--at", default="", help="Scheduled local time YYYY-MM-DDTHH:MM (defaults to now)")
    p_s_sched.add_argument("--target-url", default="", help="Optional custom creator upload URL")
    p_s_sched.add_argument("--jitter", type=int, default=12, help="Random schedule jitter in minutes (default 12)")
    p_s_sched.add_argument("--slice-min", type=int, default=10, help="Time-slice duration in minutes (default 10)")
    p_s_sched.add_argument("--draft", action="store_true", help="Save as draft instead of auto-publishing")
    p_s_sched.add_argument("--no-swap-out", action="store_true", help="Keep window running after execution instead of swapping out")
    p_s_sched.add_argument("--run-now", action="store_true", help="Immediately execute the scheduled post after creating it")
    p_s_sched.set_defaults(func=_cmd_social)

    p_s_fanout = social_sub.add_parser("fanout", help="Fan out one post across multiple windows with staggered timing")
    p_s_fanout.add_argument("--title", required=True, help="Post title / task summary")
    p_s_fanout.add_argument(
        "--profiles",
        "--profile",
        "-p",
        dest="profiles",
        action="append",
        required=True,
        help="Target profile names or IDs (repeatable or comma-separated, max 30)",
    )
    p_s_fanout.add_argument("--body", default=None, help="Post caption / hashtags")
    p_s_fanout.add_argument("--body-file", default="", help="Read caption / hashtags from UTF-8 file")
    p_s_fanout.add_argument("--media", action="append", default=[], help="Local media path to auto-stage (repeatable)")
    p_s_fanout.add_argument("--media-url", action="append", default=[], help="Already-staged media URL (repeatable)")
    p_s_fanout.add_argument("--platform", default="", help="Fallback platform when a profile has no bound social_platform")
    p_s_fanout.add_argument("--at", default="", help="First window start time YYYY-MM-DDTHH:MM (defaults to now)")
    p_s_fanout.add_argument("--target-url", default="", help="Optional custom creator upload URL")
    p_s_fanout.add_argument("--stagger", type=int, default=15, help="Minutes between consecutive windows (default 15)")
    p_s_fanout.add_argument("--jitter", type=int, default=12, help="Random jitter in minutes (default 12)")
    p_s_fanout.add_argument("--no-auto-match", action="store_true", help="Do not auto-match each window's bound social platform")
    p_s_fanout.add_argument("--slice-min", type=int, default=10, help="Time-slice duration in minutes (default 10)")
    p_s_fanout.add_argument("--draft", action="store_true", help="Save as draft instead of auto-publishing")
    p_s_fanout.add_argument("--no-swap-out", action="store_true", help="Keep windows running after execution")
    p_s_fanout.set_defaults(func=_cmd_social)

    p_s_batch = social_sub.add_parser("batch", help="Batch-schedule up to 60 posts from a JSON file or stdin")
    p_s_batch.add_argument("--file", "-f", default="-", help="JSON file path (array or {items:[...]}); '-' reads stdin")
    p_s_batch.add_argument("--profile", "-p", default="", help="Default profile name or ID for items without profile/profile_id")
    p_s_batch.add_argument("--platform", default="TikTok", help="Default platform (default TikTok)")
    p_s_batch.add_argument("--start-at", default="", help="First slot time YYYY-MM-DDTHH:MM")
    p_s_batch.add_argument("--interval", type=int, default=720, help="Minutes between items without scheduled_at (default 720)")
    p_s_batch.add_argument("--jitter", type=int, default=12, help="Random jitter in minutes (default 12)")
    p_s_batch.add_argument("--draft", action="store_true", help="Save as draft instead of auto-publishing")
    p_s_batch.add_argument("--no-swap-out", action="store_true", help="Keep windows running after execution")
    p_s_batch.set_defaults(func=_cmd_social)

    p_s_list = social_sub.add_parser("list", help="List scheduled or completed Social Calendar tasks")
    p_s_list.add_argument("--month", default="", help="Filter by month YYYY-MM")
    p_s_list.add_argument("--profile", "-p", default="", help="Filter by profile name or ID")
    p_s_list.add_argument("--status", default="all", help="Filter by status (all|scheduled|completed|failed|paused|draft)")
    p_s_list.add_argument("--format", "-f", choices=("json", "table"), default="json", help="Output format (default json)")
    p_s_list.set_defaults(func=_cmd_social)

    p_s_run = social_sub.add_parser("run", help="Immediately execute a scheduled Social Calendar task")
    p_s_run.add_argument("task_id", help="Calendar task ID")
    p_s_run.set_defaults(func=_cmd_social)

    p_s_del = social_sub.add_parser("delete", help="Delete a Social Calendar task")
    p_s_del.add_argument("task_id", help="Calendar task ID")
    p_s_del.set_defaults(func=_cmd_social)

    p_s_pause = social_sub.add_parser("pause", help="Emergency-pause all scheduled posts (optionally for one profile)")
    p_s_pause.add_argument("--profile", "-p", default="", help="Optional profile name or ID to pause")
    p_s_pause.set_defaults(func=_cmd_social)

    p_s_resume = social_sub.add_parser("resume", help="Resume emergency-paused Social Calendar tasks")
    p_s_resume.set_defaults(func=_cmd_social)

    p_inst = sub.add_parser("install-skills", help="Install moltskin-browser skill for Claude Code, Codex, Antigravity & Cursor")
    p_inst.add_argument("--targets", default="", help="Comma-separated subset: claude,codex,antigravity,cursor")
    p_inst.add_argument("--no-bin", action="store_true", help="Skip installing ~/.local/bin/moltskin-browser wrapper")
    p_inst.set_defaults(func=_cmd_install_skills)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (BrowserCLIError, MoltskinError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
