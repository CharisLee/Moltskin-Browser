"""Global Memory Pool Governor, Idle Auto-Hibernation & Time-Sliced Wave Scheduler.

Allows running 50–200+ isolated social/e-commerce/scraper browser environments on a
single 16GB/32GB machine by:
1. Enforcing a resident Chromium concurrency budget (`max_concurrent`), automatically
   swapping out the longest-idle unpinned window when capacity is needed.
2. Hibernating idle browser windows after `idle_hibernate_minutes` — snapshotting open
   HTTP(S) tabs + flushing live Cookies to encrypted storage before closing the OS
   Chromium process tree (0 MB RAM while hibernated), and restoring exact tabs on wake.
3. Orchestrating background Time-Slice leases (`acquire_lease` / `release_lease`) so
   scheduled operations execute in bounded waves and immediately swap out afterward.
"""

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait as wait_futures
import ctypes
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

from . import cdp, config, db

TICK_INTERVAL_SEC = 15.0
MIN_EVICT_IDLE_SEC = 20.0
ESTIMATED_BASE_MB = 420
ESTIMATED_PER_EXTRA_TAB_MB = 55
_PROBE_TIMEOUT_SEC = 0.35
_PROBE_BUDGET_SEC = 1.2
_PROBE_BACKOFF_BASE_SEC = 15.0
_PROBE_BACKOFF_MAX_SEC = 60.0

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_last_activity: dict[str, float] = {}
_automation_activity: dict[str, float] = {}
_last_tab_signatures: dict[str, tuple[tuple[str, str], ...]] = {}
_probe_failures: dict[str, int] = {}
_probe_backoff_until: dict[str, float] = {}
_active_leases: dict[str, dict[str, Any]] = {}
_agent_controls: dict[str, dict[str, Any]] = {}
_recent_events: deque[dict[str, Any]] = deque(maxlen=20)
_event_seq = 0
_UNSET: Any = object()
AGENT_ACTIVE_WINDOW_SEC = 30.0
AUTOMATION_ACTIVE_WINDOW_SEC = 6.0
_PASSIVE_AGENT_ACTIONS = frozenset({
    "status", "pages", "cdp", "cookies", "live", "live/session", "live/input", "live/control",
})
_KNOWN_AGENTS = frozenset({"antigravity", "claude", "codex", "cursor", "moltskin", "cli"})
_stats: dict[str, Any] = {
    "total_hibernations": 0,
    "auto_swaps": 0,
    "idle_reclaims": 0,
    "timeslice_runs": 0,
    "last_reclaim_at": None,
}
_stop_event = threading.Event()
_worker_thread: threading.Thread | None = None
_dispatch_thread: threading.Thread | None = None
_probe_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="moltskin-probe")


def touch_activity(profile_id: str | None) -> None:
    if not profile_id:
        return
    with _lock:
        _last_activity[profile_id] = time.time()
        _probe_failures.pop(profile_id, None)
        _probe_backoff_until.pop(profile_id, None)


def touch_activity_by_dir(profile_dir: str | Path) -> None:
    try:
        name = Path(profile_dir).name
        if name.startswith("pf_"):
            touch_activity(name)
    except Exception:  # noqa: BLE001
        pass


def touch_automation(profile_id: str | None) -> None:
    if not profile_id:
        return
    with _lock:
        _automation_activity[profile_id] = time.monotonic()
        _last_activity[profile_id] = time.time()


def touch_automation_by_dir(profile_dir: str | Path) -> None:
    try:
        name = Path(profile_dir).name
        if name.startswith("pf_"):
            touch_automation(name)
    except Exception:  # noqa: BLE001
        pass


def clear_automation_activity(profile_id: str | None) -> None:
    if not profile_id:
        return
    with _lock:
        _automation_activity.pop(profile_id, None)


def is_automation_active(profile_id: str | None, *, window_sec: float = AUTOMATION_ACTIVE_WINDOW_SEC) -> bool:
    if not profile_id:
        return False
    now_mono = time.monotonic()
    with _lock:
        ts = _automation_activity.get(profile_id)
        if ts is None:
            return False
        if (now_mono - ts) <= window_sec:
            return True
        _automation_activity.pop(profile_id, None)
        return False


def active_automation_profile_ids(*, window_sec: float = AUTOMATION_ACTIVE_WINDOW_SEC) -> list[str]:
    now_mono = time.monotonic()
    active: list[str] = []
    with _lock:
        expired: list[str] = []
        for pid, ts in _automation_activity.items():
            if (now_mono - ts) <= window_sec:
                active.append(pid)
            else:
                expired.append(pid)
        for pid in expired:
            _automation_activity.pop(pid, None)
    return active


class ProfileBusy(RuntimeError):
    """A background operation already controls this local window."""


def acquire_lease(profile_id: str, reason: str = "timeslice", *, owner: str | None = None) -> str:
    token = owner or uuid.uuid4().hex
    if not try_acquire_lease(profile_id, reason, owner=token):
        raise ProfileBusy("该窗口正在执行其他任务，请稍后重试")
    return token


class WindowLease:
    """Exclusive scope for a background action, including startup and cleanup.

    A nested step may borrow its caller's explicit token. Only the original
    owner can release the window or request hibernation of a temporary session.
    """

    def __init__(self, profile_id: str, reason: str, *, parent_owner: str | None = None):
        self.profile_id = profile_id
        self.reason = reason
        self.owner = parent_owner or ""
        self._borrowed = bool(parent_owner)
        self.hibernate_after = ""
        self.hibernated = False

    def __enter__(self) -> WindowLease:
        if self._borrowed:
            with _lock:
                if _active_leases.get(self.profile_id, {}).get("owner") != self.owner:
                    raise ProfileBusy("任务已失去窗口占用，请刷新后重试")
        else:
            self.owner = acquire_lease(self.profile_id, self.reason)
        return self

    def __exit__(self, *exc) -> None:
        if self._borrowed or not self.owner:
            return
        released = release_lease(self.profile_id, owner=self.owner)
        self.owner = ""
        if released and self.hibernate_after:
            try:
                result = hibernate_profile(self.profile_id, reason=self.hibernate_after, force=False)
                self.hibernated = bool(result.get("hibernated") and not result.get("already_stopped"))
            except Exception:  # A newer owner, manual use or a replaced session may prevent cleanup.
                pass


def try_acquire_lease(profile_id: str, reason: str = "timeslice", *, owner: str | None = None) -> bool:
    """Atomically acquire a background lease only if no other lease currently owns this profile."""
    now_ts = time.time()
    token = owner or reason
    with _lock:
        if profile_id in _active_leases:
            return False
        _active_leases[profile_id] = {"reason": reason, "owner": token, "acquired_at": now_ts}
        _last_activity[profile_id] = now_ts
        return True


def has_active_lease(profile_id: str) -> bool:
    """Return True when any exclusive background lease currently owns `profile_id`."""
    if not profile_id:
        return False
    with _lock:
        return profile_id in _active_leases


def release_lease(profile_id: str, *, reason: str | None = None, owner: str | None = None) -> bool:
    """Reason-only compatibility is restricted to leases created without a unique owner."""
    with _lock:
        current = _active_leases.get(profile_id)
        if not current:
            return False
        if not (owner or reason) or current.get("owner") != (owner or reason):
            return False
        if reason is not None and current.get("reason") != reason:
            return False
        _active_leases.pop(profile_id, None)
        _last_activity[profile_id] = time.time()
        return True


def active_leases_snapshot() -> dict[str, dict[str, Any]]:
    with _lock:
        return {k: dict(v) for k, v in _active_leases.items()}


def normalize_agent_name(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if not val:
        return ""
    if "antigravity" in val or "gemini" in val:
        return "antigravity"
    if "claude" in val:
        return "claude"
    if "codex" in val or "openai" in val:
        return "codex"
    if "cursor" in val:
        return "cursor"
    if "moltskin" in val:
        return "moltskin"
    if val in _KNOWN_AGENTS:
        return val
    return "cli"


def record_agent_control(profile_id: str | None, agent: str, action: str = "") -> None:
    if not profile_id:
        return
    norm = normalize_agent_name(agent)
    if not norm:
        return
    now_ts = time.time()
    with _lock:
        existing = _agent_controls.get(profile_id)
        if existing and existing.get("agent") == norm:
            existing["last_active_at"] = now_ts
            if action:
                existing["last_action"] = action[:48]
        else:
            _agent_controls[profile_id] = {
                "agent": norm,
                "started_at": now_ts,
                "last_active_at": now_ts,
                "last_action": action[:48] if action else "",
            }
        _last_activity[profile_id] = now_ts
        if action not in _PASSIVE_AGENT_ACTIONS:
            _automation_activity[profile_id] = time.monotonic()


def clear_agent_control(profile_id: str | None) -> None:
    if not profile_id:
        return
    with _lock:
        _agent_controls.pop(profile_id, None)
        _automation_activity.pop(profile_id, None)


def get_agent_control(profile_id: str | None) -> dict[str, Any] | None:
    if not profile_id:
        return None
    with _lock:
        entry = _agent_controls.get(profile_id)
        if not entry:
            return None
        now_ts = time.time()
        idle_sec = max(0, int(now_ts - float(entry["last_active_at"])))
        dur_sec = max(0, int(now_ts - float(entry["started_at"])))
        return {
            "agent": entry["agent"],
            "started_at": entry["started_at"],
            "last_active_at": entry["last_active_at"],
            "last_action": entry.get("last_action", ""),
            "active": idle_sec < AGENT_ACTIVE_WINDOW_SEC,
            "idle_seconds": idle_sec,
            "duration_seconds": dur_sec,
        }


def _parse_iso_epoch(raw: str | None) -> float:
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        return 0.0


def idle_seconds_for(profile_id: str, started_at_iso: str | None = None) -> float:
    now_ts = time.time()
    with _lock:
        last_ts = _last_activity.get(profile_id, 0.0)
    started_ts = _parse_iso_epoch(started_at_iso)
    anchor = max(last_ts, started_ts)
    if anchor <= 0:
        return 0.0
    return max(0.0, now_ts - anchor)


def _frontmost_os_pid() -> int | None:
    """Return the PID of the currently focused OS foreground application/window, or None.

    Uses native OS APIs with zero Accessibility permissions and zero browser JS injection.
    """
    try:
        if sys.platform == "darwin":
            front = subprocess.check_output(
                ["lsappinfo", "front"],
                text=True,
                timeout=0.6,
                stderr=subprocess.DEVNULL,
            ).strip()
            if not front:
                return None
            info = subprocess.check_output(
                ["lsappinfo", "info", "-only", "pid", front],
                text=True,
                timeout=0.6,
                stderr=subprocess.DEVNULL,
            )
            match = re.search(r"\bpid\s*=\s*(\d+)", info)
            return int(match.group(1)) if match else None
        if sys.platform == "win32":
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return None
            pid_val = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            return int(pid_val.value) or None
        if sys.platform.startswith("linux"):
            out = subprocess.check_output(
                ["xdotool", "getactivewindow", "getwindowpid"],
                text=True,
                timeout=0.5,
                stderr=subprocess.DEVNULL,
            ).strip()
            return int(out) if out.isdigit() else None
    except Exception:  # noqa: BLE001
        return None
    return None


def _pid_ancestors(front_pid: int | None) -> frozenset[int]:
    """Collect front_pid and up to 4 parent PIDs once per patrol tick."""
    if not front_pid or front_pid <= 0:
        return frozenset()
    seen = {front_pid}
    if sys.platform in ("darwin", "linux"):
        try:
            cur = front_pid
            for _ in range(4):
                out = subprocess.check_output(
                    ["ps", "-o", "ppid=", "-p", str(cur)],
                    text=True,
                    timeout=0.4,
                    stderr=subprocess.DEVNULL,
                ).strip()
                if not out.isdigit():
                    break
                parent = int(out)
                if parent <= 1 or parent in seen:
                    break
                seen.add(parent)
                cur = parent
        except Exception:  # noqa: BLE001
            pass
    return frozenset(seen)


def _is_foreground_session(
    session_pid: int | None,
    front_pid: int | None,
    *,
    front_ancestors: frozenset[int] | None = None,
) -> bool:
    if not session_pid or session_pid <= 0:
        return False
    if front_ancestors is not None:
        return session_pid in front_ancestors
    if not front_pid or front_pid <= 0:
        return False
    if front_pid == session_pid:
        return True
    return session_pid in _pid_ancestors(front_pid)


def _tab_activity_signature(profile_dir: Path, *, timeout: float = _PROBE_TIMEOUT_SEC) -> tuple[tuple[str, str], ...] | None:
    """Stealth local ``/json/list`` snapshot used only to detect manual navigation/title changes."""
    try:
        pages = cdp.list_pages(profile_dir, timeout=timeout)
    except Exception:  # noqa: BLE001
        return None
    items: list[tuple[str, str]] = []
    for p in pages:
        url = str(p.get("url") or "").strip()
        title = str(p.get("title") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if "/workbench/" in url and ("127.0.0.1" in url or "localhost" in url):
            continue
        items.append((url, title[:160]))
    items.sort()
    return tuple(items)


def _record_probe_failure(pid: str, now_mono: float) -> None:
    with _lock:
        fails = _probe_failures.get(pid, 0) + 1
        _probe_failures[pid] = fails
        delay = min(_PROBE_BACKOFF_MAX_SEC, _PROBE_BACKOFF_BASE_SEC * (2 ** min(fails - 1, 2)))
        _probe_backoff_until[pid] = now_mono + delay


def observe_manual_activity(
    running_rows: list[dict[str, Any]],
    *,
    front_pid: int | None = _UNSET,
    front_ancestors: frozenset[int] | None = None,
    probe_tabs: bool = True,
    probe_budget_sec: float = _PROBE_BUDGET_SEC,
) -> set[str]:
    """Refresh activity timestamps for manually-operated windows (foreground focus or tab changes)."""
    if front_pid is _UNSET:
        has_pids = any(int(r.get("pid") or 0) > 0 for r in running_rows)
        front_pid = _frontmost_os_pid() if has_pids else None
    if front_ancestors is None and front_pid:
        front_ancestors = _pid_ancestors(front_pid)

    active_ids: set[str] = set()
    live_ids: set[str] = set()
    to_probe: list[tuple[str, Path]] = []
    now_mono = time.monotonic()

    with _lock:
        backoff_snapshot = dict(_probe_backoff_until)

    for row in running_rows:
        pid = str(row.get("profile_id") or row.get("id") or "")
        if not pid:
            continue
        live_ids.add(pid)

        sess_pid_raw = row.get("pid")
        sess_pid = int(sess_pid_raw) if sess_pid_raw else None
        if _is_foreground_session(sess_pid, front_pid, front_ancestors=front_ancestors):
            touch_activity(pid)
            active_ids.add(pid)
            continue

        if not probe_tabs or backoff_snapshot.get(pid, 0.0) > now_mono:
            continue
        try:
            profile_dir = config.stored_profile_directory(pid, row.get("user_data_dir"))
        except Exception:  # noqa: BLE001
            continue
        to_probe.append((pid, profile_dir))

    if to_probe:
        futures = {
            _probe_pool.submit(_tab_activity_signature, pdir, timeout=min(_PROBE_TIMEOUT_SEC, max(0.05, probe_budget_sec))): pid
            for pid, pdir in to_probe
        }
        done, not_done = wait_futures(futures, timeout=max(0.05, probe_budget_sec))
        finish_mono = time.monotonic()
        for fut in done:
            pid = futures[fut]
            try:
                sig = fut.result()
            except Exception:  # noqa: BLE001
                sig = None
            if sig is None:
                _record_probe_failure(pid, finish_mono)
                continue
            with _lock:
                _probe_failures.pop(pid, None)
                _probe_backoff_until.pop(pid, None)
                prev = _last_tab_signatures.get(pid)
                _last_tab_signatures[pid] = sig
            if prev is not None and sig != prev:
                touch_activity(pid)
                active_ids.add(pid)
        for fut in not_done:
            fut.cancel()
            _record_probe_failure(futures[fut], finish_mono)

    with _lock:
        for stale in list(_last_tab_signatures.keys()):
            if stale not in live_ids:
                _last_tab_signatures.pop(stale, None)
        for stale in list(_probe_failures.keys()):
            if stale not in live_ids:
                _probe_failures.pop(stale, None)
        for stale in list(_probe_backoff_until.keys()):
            if stale not in live_ids:
                _probe_backoff_until.pop(stale, None)
    return active_ids


def recent_events_snapshot() -> list[dict[str, Any]]:
    with _lock:
        return [dict(ev) for ev in _recent_events]


def protection_reason(
    profile_row: dict[str, Any],
    *,
    front_pid: int | None | object = _UNSET,
    front_ancestors: frozenset[int] | None = None,
    owner: str | None = None,
) -> str | None:
    """Return non-empty reason if this running window must not be auto-swapped out."""
    pid = str(profile_row.get("id") or profile_row.get("profile_id") or "")
    if int(profile_row.get("pinned_resident") or 0) == 1:
        return "常驻锁定"
    with _lock:
        lease = _active_leases.get(pid)
        probe_failed = pid in _probe_failures
    if lease and lease["owner"] != owner:
        return f"时间片执行中 ({lease.get('reason', 'task')})"
    if probe_failed:
        return "调试通道未就绪"
    sess_pid_raw = profile_row.get("pid")
    sess_pid = int(sess_pid_raw) if sess_pid_raw else None
    if sess_pid and sess_pid > 0:
        if front_ancestors is not None:
            if sess_pid in front_ancestors:
                return "前台使用中"
        else:
            resolved_front = _frontmost_os_pid() if front_pid is _UNSET else front_pid
            if _is_foreground_session(sess_pid, resolved_front):
                return "前台使用中"
    try:
        from . import live_view

        relay = live_view.live_manager.get(pid)
        if relay is not None and relay.is_alive and relay.has_ws_clients:
            return "实时同屏操控中"
        if live_view.live_manager.get_last_cursor(pid, max_age_s=30.0) is not None:
            return "近期光标交互"
    except Exception:  # noqa: BLE001
        pass
    return None


def _measure_posix_tree_rss_mb(root_pids: dict[str, int]) -> dict[str, int]:
    """Sum RSS (in MB) for each root Chromium PID and all its child helper processes."""
    if not root_pids:
        return {}
    try:
        out = subprocess.check_output(
            ["ps", "-axo", "pid=,ppid=,rss="],
            text=True,
            timeout=1.5,
            stderr=subprocess.DEVNULL,
        )
    except Exception:  # noqa: BLE001
        return {prof_id: ESTIMATED_BASE_MB for prof_id in root_pids}

    children_map: dict[int, list[int]] = {}
    rss_kb: dict[int, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        try:
            pid, ppid, rss = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        rss_kb[pid] = max(0, rss)
        children_map.setdefault(ppid, []).append(pid)

    result: dict[str, int] = {}
    for prof_id, rpid in root_pids.items():
        if not rpid or rpid not in rss_kb:
            result[prof_id] = ESTIMATED_BASE_MB
            continue
        total_kb = 0
        stack = [rpid]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            total_kb += rss_kb.get(cur, 0)
            stack.extend(children_map.get(cur, ()))
        result[prof_id] = max(48, round(total_kb / 1024))
    return result


def measure_running_memory_mb(session_rows: list[dict[str, Any]]) -> dict[str, int]:
    root_pids = {
        str(r["profile_id"]): int(r["pid"])
        for r in session_rows
        if r.get("profile_id") and r.get("pid")
    }
    if not root_pids:
        return {}
    if sys.platform in ("darwin", "linux"):
        return _measure_posix_tree_rss_mb(root_pids)
    return {prof_id: ESTIMATED_BASE_MB for prof_id in root_pids}


def capture_open_tabs(profile_dir: Path) -> list[dict[str, str]]:
    """Snapshot open HTTP/HTTPS tabs via stealth CDP before hibernating."""
    tabs: list[dict[str, str]] = []
    pages = cdp.list_pages(profile_dir, timeout=1.8)
    seen_urls: set[str] = set()
    for p in pages:
        url = str(p.get("url") or "").strip()
        title = str(p.get("title") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if "/workbench/" in url and ("127.0.0.1" in url or "localhost" in url):
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        tabs.append({"url": url, "title": title[:140]})
        if len(tabs) >= 12:
            break
    return tabs


def hibernate_profile(
    profile_id: str,
    *,
    reason: str = "manual",
    force: bool = False,
) -> dict[str, Any]:
    """Snapshot tabs + Cookies and gracefully stop the browser to reclaim RAM."""
    from . import launcher

    if force:
        return _hibernate(profile_id, reason, force=True)
    # Prevent new background writers between checking protections and stopping.
    try:
        with WindowLease(profile_id, "hibernate") as lease:
            return _hibernate(profile_id, reason, owner=lease.owner)
    except ProfileBusy as exc:
        raise launcher.LaunchError("WINDOW_PROTECTED", str(exc), 409) from exc


def _hibernate(profile_id: str, reason: str, *, force: bool = False, owner: str | None = None) -> dict[str, Any]:
    from . import launcher

    with db.session() as conn:
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        sess = conn.execute(
            "SELECT * FROM sessions WHERE profile_id=? AND state IN ('starting','running') "
            "ORDER BY started_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
    if prof is None:
        raise launcher.LaunchError("PROFILE_NOT_FOUND", "环境不存在", 404)
    if sess is None:
        return {
            "profile_id": profile_id,
            "hibernated": bool(prof["hibernated_at"]),
            "saved_tabs": json.loads(prof["hibernated_tabs"] or "[]"),
            "already_stopped": True,
        }

    prof_dict = dict(prof)
    prof_dict["pid"] = sess["pid"]
    if not force:
        prot = protection_reason(prof_dict, owner=owner)
        if prot:
            raise launcher.LaunchError("WINDOW_PROTECTED", f"该窗口当前不可自动休眠：{prot}", 409)

    profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
    try:
        tabs = capture_open_tabs(profile_dir)
    except (cdp.CDPError, OSError) as exc:
        # An unavailable browser is different from one with no restorable tabs.
        if not force:
            raise launcher.LaunchError("TAB_CAPTURE_FAILED", "暂时无法读取标签页，已跳过本次休眠", 409) from exc
        tabs = json.loads(prof["hibernated_tabs"] or "[]")

    # A restart while reading tabs must not close or mark the replacement browser.
    stopped = launcher.stop(sess["id"], actor="memory_governor", retry_snapshot=True)
    if stopped["state"] in launcher.ACTIVE_STATES:
        raise launcher.LaunchError("PROFILE_STOPPING", "窗口还在关闭中，暂未休眠", 409)
    hib_time = db.now()
    with db.session() as conn:
        saved = conn.execute(
            "UPDATE profiles SET hibernated_tabs=?, hibernated_at=?, updated_at=? WHERE id=? AND last_session_id=?",
            (json.dumps(tabs, ensure_ascii=False), hib_time, hib_time, profile_id, sess["id"]),
        ).rowcount
        if not saved:
            raise launcher.LaunchError("SESSION_CHANGED", "窗口已切换会话，已跳过本次休眠", 409)

    global _event_seq
    with _lock:
        _stats["total_hibernations"] += 1
        if reason == "auto_swap":
            _stats["auto_swaps"] += 1
        elif reason == "idle_timeout":
            _stats["idle_reclaims"] += 1
        _stats["last_reclaim_at"] = hib_time
        _last_activity.pop(profile_id, None)
        _last_tab_signatures.pop(profile_id, None)
        if reason in ("idle_timeout", "auto_swap"):
            _event_seq += 1
            _recent_events.append(
                {
                    "seq": _event_seq,
                    "profile_id": profile_id,
                    "profile_name": str(prof["name"] or profile_id),
                    "reason": reason,
                    "tabs_saved": len(tabs),
                    "hibernated_at": hib_time,
                }
            )

    db.log(
        "memory.hibernate",
        profile_id,
        {"reason": reason, "tabs_saved": len(tabs)},
        actor="memory_governor",
    )
    return {
        "profile_id": profile_id,
        "hibernated": True,
        "hibernated_at": hib_time,
        "saved_tabs": tabs,
        "reason": reason,
    }


def set_pinned_resident(profile_id: str, pinned: bool) -> dict[str, Any]:
    with db.session() as conn:
        row = conn.execute("SELECT id, name FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if row is None:
            from . import launcher
            raise launcher.LaunchError("PROFILE_NOT_FOUND", "环境不存在", 404)
        conn.execute(
            "UPDATE profiles SET pinned_resident=?, updated_at=? WHERE id=?",
            (1 if pinned else 0, db.now(), profile_id),
        )
    db.log("memory.pin", profile_id, {"pinned_resident": bool(pinned)})
    return {"profile_id": profile_id, "pinned_resident": bool(pinned)}


def ensure_capacity_for_launch(
    launching_profile_id: str,
    *,
    min_idle_sec: float = MIN_EVICT_IDLE_SEC,
    force_evict_idle: bool = False,
) -> str | None:
    """If resident windows reached `max_concurrent`, swap out the longest-idle unpinned window."""
    with db.session() as conn:
        settings = db.get_settings({
            "memory_governor_enabled": True, "auto_swap_on_cap": True, "max_concurrent": 10,
        }, conn=conn)
        if not force_evict_idle and not (settings["memory_governor_enabled"] and settings["auto_swap_on_cap"]):
            return None
        max_conc = max(1, int(settings["max_concurrent"]))
        active_rows = conn.execute(
            "SELECT s.profile_id, s.pid, s.started_at, p.* FROM sessions s "
            "JOIN profiles p ON p.id = s.profile_id "
            "WHERE s.state IN ('starting','running','stopping') "
            "ORDER BY s.started_at ASC"
        ).fetchall()

    if len(active_rows) < max_conc:
        return None

    has_pids = any(int(r["pid"] or 0) > 0 for r in active_rows)
    front_pid = _frontmost_os_pid() if has_pids else None
    candidates: list[tuple[float, str]] = []
    threshold = 0.0 if force_evict_idle else min_idle_sec
    for row in active_rows:
        pid = row["profile_id"]
        if pid == launching_profile_id:
            continue
        rdict = dict(row)
        if protection_reason(rdict, front_pid=front_pid) is not None:
            continue
        idle_s = idle_seconds_for(pid, row["started_at"])
        if idle_s >= threshold:
            candidates.append((idle_s, pid))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    victim_id = candidates[0][1]
    try:
        hibernate_profile(victim_id, reason="auto_swap", force=False)
        return victim_id
    except Exception:  # noqa: BLE001
        return None


def reclaim_all_idle(*, min_idle_sec: float = 0.0) -> dict[str, Any]:
    """One-click hibernate all running windows that are not pinned or actively operated."""
    with db.session() as conn:
        active_rows = conn.execute(
            "SELECT s.profile_id, s.pid, s.started_at, p.* FROM sessions s "
            "JOIN profiles p ON p.id = s.profile_id "
            "WHERE s.state = 'running' ORDER BY s.started_at ASC"
        ).fetchall()

    reclaimed: list[str] = []
    skipped: list[dict[str, str]] = []
    reclaimed_mb = 0
    mem_map = measure_running_memory_mb([dict(r) for r in active_rows])
    has_pids = any(int(r["pid"] or 0) > 0 for r in active_rows)
    front_pid = _frontmost_os_pid() if has_pids else None

    for row in active_rows:
        pid = row["profile_id"]
        rdict = dict(row)
        prot = protection_reason(rdict, front_pid=front_pid)
        if prot:
            skipped.append({"profile_id": pid, "reason": prot})
            continue
        idle_s = idle_seconds_for(pid, row["started_at"])
        if idle_s < min_idle_sec:
            skipped.append({"profile_id": pid, "reason": "刚活跃"})
            continue
        try:
            est_mb = mem_map.get(pid, ESTIMATED_BASE_MB)
            hibernate_profile(pid, reason="manual_reclaim", force=False)
            reclaimed.append(pid)
            reclaimed_mb += est_mb
        except Exception as exc:  # noqa: BLE001
            skipped.append({"profile_id": pid, "reason": str(exc)})

    return {
        "reclaimed_count": len(reclaimed),
        "reclaimed_profile_ids": reclaimed,
        "reclaimed_mb": reclaimed_mb,
        "skipped": skipped,
    }


def pool_status() -> dict[str, Any]:
    """Return full telemetry for the Global Memory Pool & Time-Slice Governor UI."""
    with db.session() as conn:
        settings = db.get_settings({
            "max_concurrent": 10, "memory_governor_enabled": True, "idle_hibernate_minutes": 20,
            "auto_swap_on_cap": True, "timeslice_concurrency": 3,
        }, conn=conn)
        max_conc = max(1, int(settings["max_concurrent"]))
        gov_enabled = bool(settings["memory_governor_enabled"])
        idle_min = int(settings["idle_hibernate_minutes"])
        auto_swap = bool(settings["auto_swap_on_cap"])
        slice_conc = max(1, int(settings["timeslice_concurrency"]))
        running_rows = conn.execute(
            "SELECT s.id AS session_id, s.profile_id, s.pid, s.started_at, "
            "p.name, p.social_platform, p.account_username, p.pinned_resident "
            "FROM sessions s JOIN profiles p ON p.id = s.profile_id "
            "WHERE s.state IN ('starting','running') ORDER BY s.started_at ASC"
        ).fetchall()
        hibernated_rows = conn.execute(
            "SELECT id, name, social_platform, account_username, pinned_resident, "
            "hibernated_tabs, hibernated_at FROM profiles "
            "WHERE hibernated_at IS NOT NULL AND status != 'running' "
            "ORDER BY hibernated_at DESC"
        ).fetchall()
        queued_tasks = conn.execute(
            "SELECT COUNT(*) AS n FROM ops_calendar_tasks WHERE status IN ('scheduled','running')"
        ).fetchone()["n"]

    mem_map = measure_running_memory_mb([dict(r) for r in running_rows])
    leases = active_leases_snapshot()
    has_pids = any(int(r["pid"] or 0) > 0 for r in running_rows)
    front_pid = _frontmost_os_pid() if has_pids else None

    resident_items: list[dict[str, Any]] = []
    total_resident_mb = 0
    for r in running_rows:
        pid = r["profile_id"]
        mb = mem_map.get(pid, ESTIMATED_BASE_MB)
        total_resident_mb += mb
        idle_s = round(idle_seconds_for(pid, r["started_at"]))
        rdict = dict(r)
        rdict["id"] = pid
        prot = protection_reason(rdict, front_pid=front_pid)
        resident_items.append(
            {
                "profile_id": pid,
                "name": r["name"],
                "social_platform": r["social_platform"] or "",
                "account_username": r["account_username"] or "",
                "pid": r["pid"],
                "memory_mb": mb,
                "idle_seconds": idle_s,
                "pinned_resident": bool(r["pinned_resident"]),
                "protected_reason": prot or "",
                "lease": leases.get(pid),
                "started_at": r["started_at"],
            }
        )

    hibernated_items: list[dict[str, Any]] = []
    estimated_saved_mb = 0
    for h in hibernated_rows:
        tabs = json.loads(h["hibernated_tabs"] or "[]")
        saved_mb = ESTIMATED_BASE_MB + max(0, len(tabs) - 1) * ESTIMATED_PER_EXTRA_TAB_MB
        estimated_saved_mb += saved_mb
        hibernated_items.append(
            {
                "profile_id": h["id"],
                "name": h["name"],
                "social_platform": h["social_platform"] or "",
                "account_username": h["account_username"] or "",
                "pinned_resident": bool(h["pinned_resident"]),
                "tabs_count": len(tabs),
                "tabs": tabs[:5],
                "saved_mb": saved_mb,
                "hibernated_at": h["hibernated_at"],
            }
        )

    with _lock:
        stats_copy = dict(_stats)

    return {
        "config": {
            "memory_governor_enabled": gov_enabled,
            "max_concurrent": max_conc,
            "idle_hibernate_minutes": idle_min,
            "auto_swap_on_cap": auto_swap,
            "timeslice_concurrency": slice_conc,
        },
        "resident_count": len(resident_items),
        "resident_mb": total_resident_mb,
        "hibernated_count": len(hibernated_items),
        "estimated_saved_mb": estimated_saved_mb,
        "active_leases_count": len(leases),
        "queued_calendar_tasks": int(queued_tasks or 0),
        "resident_windows": resident_items,
        "hibernated_windows": hibernated_items,
        "stats": stats_copy,
        "recent_events": recent_events_snapshot(),
    }


def dispatch_once() -> int:
    """Trigger due time-slice tasks independently of slow window health probes."""
    try:
        from . import social_ops

        dispatched = int(social_ops.tick_due_timeslice_tasks() or 0)
        if dispatched:
            with _lock:
                _stats["timeslice_runs"] += dispatched
        return dispatched
    except Exception:  # noqa: BLE001
        _log.warning("Failed to dispatch due time-slice tasks", exc_info=True)
        return 0


def patrol_once() -> list[str]:
    """Observe manual activity (bounded concurrent probes) and hibernate genuinely idle windows."""
    reclaimed_ids: list[str] = []
    settings = db.get_settings({"memory_governor_enabled": True, "idle_hibernate_minutes": 20})
    gov_enabled = bool(settings["memory_governor_enabled"])
    with db.session() as conn:
        running_rows = conn.execute(
            "SELECT s.profile_id, s.pid, s.started_at, p.* FROM sessions s "
            "JOIN profiles p ON p.id = s.profile_id "
            "WHERE s.state = 'running'"
        ).fetchall()
    running_dicts = [dict(r) for r in running_rows]
    has_pids = any(int(r.get("pid") or 0) > 0 for r in running_dicts)
    front_pid = _frontmost_os_pid() if has_pids else None
    front_ancestors = _pid_ancestors(front_pid)
    observe_manual_activity(
        running_dicts,
        front_pid=front_pid,
        front_ancestors=front_ancestors,
        probe_tabs=gov_enabled,
    )

    if gov_enabled:
        idle_min = int(settings["idle_hibernate_minutes"])
        if idle_min > 0:
            threshold_s = idle_min * 60.0
            for rdict in running_dicts:
                pid = rdict["profile_id"]
                if protection_reason(rdict, front_pid=front_pid, front_ancestors=front_ancestors) is not None:
                    continue
                if idle_seconds_for(pid, rdict["started_at"]) >= threshold_s:
                    try:
                        hibernate_profile(pid, reason="idle_timeout", force=False)
                        reclaimed_ids.append(pid)
                    except Exception:  # noqa: BLE001
                        _log.warning("Failed to hibernate idle profile %s", pid, exc_info=True)
    return reclaimed_ids


def tick_once() -> dict[str, Any]:
    """Single governor cycle: dispatch due tasks first so unreachable windows cannot stall them."""
    dispatched = dispatch_once()
    reclaimed_ids = patrol_once()
    return {"idle_hibernated": reclaimed_ids, "timeslice_dispatched": dispatched}


def _patrol_loop() -> None:
    while not _stop_event.wait(TICK_INTERVAL_SEC):
        try:
            patrol_once()
        except Exception:  # noqa: BLE001
            _log.warning("Memory governor patrol cycle failed", exc_info=True)


def _dispatch_loop() -> None:
    while not _stop_event.wait(TICK_INTERVAL_SEC):
        try:
            dispatch_once()
        except Exception:  # noqa: BLE001
            _log.warning("Memory governor dispatch cycle failed", exc_info=True)


def start() -> None:
    global _worker_thread, _dispatch_thread
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    with _lock:
        _stop_event.clear()
        if _worker_thread is None or not _worker_thread.is_alive():
            _worker_thread = threading.Thread(target=_patrol_loop, name="moltskin-memory-governor", daemon=True)
            _worker_thread.start()
        if _dispatch_thread is None or not _dispatch_thread.is_alive():
            _dispatch_thread = threading.Thread(target=_dispatch_loop, name="moltskin-timeslice-dispatcher", daemon=True)
            _dispatch_thread.start()


def stop() -> None:
    _stop_event.set()


cdp.register_cursor_listener(lambda d, *_: touch_automation_by_dir(d))
cdp.register_activity_listener(lambda d, *_: touch_automation_by_dir(d))
