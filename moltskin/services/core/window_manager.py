"""Multi-window screen arrangement and Master->Followers real-time Synchronizer."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any, Callable

from . import cdp, config, social_accounts


def compute_window_bounds(
    count: int,
    *,
    layout: str = "grid",
    screen_x: int = 0,
    screen_y: int = 28,
    screen_width: int = 1728,
    screen_height: int = 1040,
    gap: int = 8,
    columns: int = 0,
) -> list[dict[str, int]]:
    """Compute `(left, top, width, height)` rectangles for `count` browser windows."""
    n = max(1, int(count))
    sx, sy = int(screen_x), int(screen_y)
    sw = max(640, int(screen_width))
    sh = max(480, int(screen_height))
    g = max(0, min(40, int(gap)))
    mode = (layout or "grid").strip().lower()

    if mode == "cascade":
        win_w = max(520, min(1280, int(sw * 0.68)))
        win_h = max(420, min(860, int(sh * 0.74)))
        step_x = 38
        step_y = 32
        rects = []
        for idx in range(n):
            ox = (idx * step_x) % max(40, sw - win_w)
            oy = (idx * step_y) % max(40, sh - win_h)
            rects.append({"left": sx + ox, "top": sy + oy, "width": win_w, "height": win_h})
        return rects

    if mode == "horizontal":
        cols = n
        rows = 1
    else:
        cols = int(columns) if columns and columns > 0 else math.ceil(math.sqrt(n))
        cols = max(1, min(cols, n))
        rows = math.ceil(n / cols)

    cell_w = max(360, (sw - g * (cols + 1)) // cols)
    cell_h = max(300, (sh - g * (rows + 1)) // rows)
    rects = []
    for idx in range(n):
        r = idx // cols
        c = idx % cols
        rects.append(
            {
                "left": sx + g + c * (cell_w + g),
                "top": sy + g + r * (cell_h + g),
                "width": cell_w,
                "height": cell_h,
            }
        )
    return rects


def _read_profile_pid(profile_dir: Path) -> int | None:
    if sys.platform == "win32":
        return _windows_profile_pid(profile_dir)
    lock_path = profile_dir / "SingletonLock"
    try:
        target = os.readlink(lock_path)
        pid_str = target.rsplit("-", 1)[-1]
        pid = int(pid_str)
        return pid if pid > 0 else None
    except Exception:  # noqa: BLE001
        return None


def _windows_profile_pid(profile_dir: Path) -> int | None:
    """Windows has no SingletonLock symlink; match the live command line."""
    from moltskin._platforms import current as host_platform

    try:
        processes = host_platform.process_list()
    except OSError:
        return None
    candidates = [
        pid
        for pid, command in processes
        if "--user-data-dir=" in command and " --type=" not in command
        and host_platform.matches_process(profile_dir, pid)
    ]
    return min(candidates) if candidates else None


def _raise_macos_browser_pids(pids: list[int]) -> None:
    if sys.platform != "darwin" or not pids:
        return
    pid_list = ",".join(str(int(p)) for p in pids if int(p) > 0)
    if not pid_list:
        return
    jxa = (
        'ObjC.import("AppKit");'
        f"var pids=[{pid_list}];"
        "for(var i=0;i<pids.length;i++){"
        "var app=$.NSRunningApplication.runningApplicationWithProcessIdentifier(pids[i]);"
        "if(app&&!app.isTerminated){app.unhide();app.activateWithOptions(3);}"
        "}"
    )
    try:
        subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4.0,
        )
    except Exception:  # noqa: BLE001
        pass


def _raise_windows_browser_pids(pids: list[int]) -> None:
    if sys.platform != "win32" or not pids:
        return
    from moltskin._platforms.windows import bring_process_windows_to_front

    try:
        bring_process_windows_to_front(pids)
    except OSError:
        pass


def bring_profile_to_front(profile_dir: Path) -> bool:
    """Activate and bring the running Chromium desktop window for ``profile_dir`` to the foreground."""
    pid = _windows_profile_pid(profile_dir) if sys.platform == "win32" else _read_profile_pid(profile_dir)
    if not pid:
        return False
    if sys.platform == "darwin":
        from . import launcher

        if launcher.activate_pid_fast(pid):
            return True
        _raise_macos_browser_pids([pid])
        return True
    if sys.platform == "win32":
        _raise_windows_browser_pids([pid])
        return True
    return False


def position_and_focus_profile_window(
    profile_dir: Path,
    bounds: dict[str, int] | None = None,
    *,
    apply_bounds: bool = True,
    focus: bool = True,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Optionally snap a running profile's Chromium window to ``bounds`` and raise it fast.

    When ``apply_bounds`` is False (e.g. switching between warm-pooled windows already positioned
    at the same docked rectangle), skips CDP entirely and runs in-process OS activation (<5ms on
    the main thread on macOS).
    """
    bounds_applied = False
    actual_bounds: dict[str, int] | None = None
    error = ""

    if apply_bounds and bounds:
        target = {
            "left": int(bounds["left"]),
            "top": int(bounds["top"]),
            "width": int(bounds["width"]),
            "height": int(bounds["height"]),
        }
        try:
            with cdp.CDPBrowserSession(profile_dir, timeout=timeout) as session:
                page = session.resolve_page_target(create_if_empty=False)
                win = session.call("Browser.getWindowForTarget", {"targetId": page["target_id"]})
                win_id = win["windowId"]
                cur = win.get("bounds") if isinstance(win, dict) else None
                cur_state = str(cur.get("windowState") or "") if isinstance(cur, dict) else ""
                if cur_state and cur_state != "normal":
                    session.call(
                        "Browser.setWindowBounds",
                        {"windowId": win_id, "bounds": {"windowState": "normal"}},
                    )
                session.call(
                    "Browser.setWindowBounds",
                    {"windowId": win_id, "bounds": target},
                )
                bounds_applied = True
                actual_bounds = target
        except Exception as exc:  # noqa: BLE001
            error = str(exc)

    focused = bring_profile_to_front(profile_dir) if focus else False
    return {
        "bounds_applied": bounds_applied,
        "focused": focused,
        "bounds": actual_bounds,
        "error": error,
    }


def _resolve_macos_panel_app(data_dir: Path | None = None) -> Path | None:
    """Resolve the running Moltskin desktop panel ``.app`` bundle for ``data_dir``."""
    base = data_dir or config.DATA_DIR
    pid = _read_profile_pid(base / "manager-desktop")
    if not pid:
        return None
    try:
        proc = subprocess.run(
            ["/bin/ps", "-ww", "-p", str(pid), "-o", "comm="],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        comm = (proc.stdout or "").strip()
        if proc.returncode == 0 and comm:
            exe = Path(comm)
            for parent in exe.parents:
                if parent.suffix == ".app" and (parent / "Contents/MacOS").is_dir():
                    return parent
    except Exception:  # noqa: BLE001
        pass
    for cand in sorted(base.glob("*.app")):
        if (cand / "Contents/MacOS").is_dir():
            return cand
    return None


def set_panel_window_bounds(bounds: dict[str, Any]) -> dict[str, Any]:
    """Move and resize the local Moltskin desktop control-panel window cleanly.

    Returns ``{"ok": True, "bounds": {left, top, width, height}}`` with the actual
    OS-clamped panel bounds, or ``{"ok": False, "reason": ...}`` when opened in a
    standalone browser tab rather than the desktop panel app.
    """
    try:
        left = max(-7680, min(7680, int(round(float(bounds["left"])))))
        top = max(-4320, min(4320, int(round(float(bounds["top"])))))
        width = max(320, min(3840, int(round(float(bounds["width"])))))
        height = max(400, min(2560, int(round(float(bounds["height"])))))
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "reason": "invalid_bounds"}

    if sys.platform == "darwin":
        panel_app = _resolve_macos_panel_app()
        if panel_app is None:
            return {"ok": False, "reason": "panel_window_not_found"}
        script = (
            "on run argv\n"
            "  set appPath to item 1 of argv\n"
            "  set l to (item 2 of argv) as integer\n"
            "  set t to (item 3 of argv) as integer\n"
            "  set r to (item 4 of argv) as integer\n"
            "  set b to (item 5 of argv) as integer\n"
            "  tell application appPath\n"
            "    if (count of windows) > 0 then\n"
            "      set bounds of window 1 to {l, t, r, b}\n"
            "      return bounds of window 1\n"
            "    end if\n"
            "  end tell\n"
            "  return \"\"\n"
            "end run\n"
        )
        try:
            proc = subprocess.run(
                [
                    "/usr/bin/osascript",
                    "-e",
                    script,
                    "--",
                    str(panel_app),
                    str(left),
                    str(top),
                    str(left + width),
                    str(top + height),
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": str(exc)}
        if proc.returncode != 0:
            return {"ok": False, "reason": (proc.stderr or "").strip() or "osascript_failed"}
        parts = [p.strip() for p in (proc.stdout or "").strip().split(",") if p.strip()]
        if len(parts) == 4:
            try:
                al, at, ar, ab = (int(p) for p in parts)
                return {
                    "ok": True,
                    "bounds": {
                        "left": al,
                        "top": at,
                        "width": max(1, ar - al),
                        "height": max(1, ab - at),
                    },
                }
            except ValueError:
                pass
        return {"ok": True, "bounds": {"left": left, "top": top, "width": width, "height": height}}

    if sys.platform == "win32":
        from moltskin._platforms.windows import WindowsPlatform, set_process_window_bounds

        pid = WindowsPlatform().find_profile_process(config.DATA_DIR / "manager-desktop")
        if pid is None:
            return {"ok": False, "reason": "panel_window_not_found"}
        actual = set_process_window_bounds(pid, left, top, width, height)
        if actual is None:
            return {"ok": False, "reason": "panel_window_not_found"}
        return {"ok": True, "bounds": actual}

    return {"ok": False, "reason": "unsupported_platform"}


def arrange_browser_windows(
    targets: list[tuple[str, Path]],
    *,
    layout: str = "grid",
    screen_x: int = 0,
    screen_y: int = 28,
    screen_width: int = 1728,
    screen_height: int = 1040,
    gap: int = 8,
    columns: int = 0,
) -> list[dict[str, Any]]:
    """Position, resize, and raise running browser windows via CDP + native OS activation."""
    if not targets:
        return []
    rects = compute_window_bounds(
        len(targets),
        layout=layout,
        screen_x=screen_x,
        screen_y=screen_y,
        screen_width=screen_width,
        screen_height=screen_height,
        gap=gap,
        columns=columns,
    )
    results: list[dict[str, Any]] = []
    pids_to_raise: list[int] = []
    for (profile_id, profile_dir), bounds in zip(targets, rects):
        try:
            with cdp.CDPBrowserSession(profile_dir, timeout=5.0) as session:
                page = session.resolve_page_target(create_if_empty=False)
                win = session.call("Browser.getWindowForTarget", {"targetId": page["target_id"]})
                win_id = win["windowId"]
                # Unmaximize/unminimize first so bounds take effect cleanly across platforms
                session.call(
                    "Browser.setWindowBounds",
                    {"windowId": win_id, "bounds": {"windowState": "normal"}},
                )
                session.call(
                    "Browser.setWindowBounds",
                    {"windowId": win_id, "bounds": bounds},
                )
                try:
                    attached = session.call(
                        "Target.attachToTarget",
                        {"targetId": page["target_id"], "flatten": True},
                    )
                    sid = attached.get("sessionId")
                    if sid:
                        session.call("Page.bringToFront", session_id=sid)
                except Exception:  # noqa: BLE001
                    pass
                pid = _read_profile_pid(profile_dir)
                if pid:
                    pids_to_raise.append(pid)
                results.append({"profile_id": profile_id, "ok": True, "window_id": win_id, "bounds": bounds})
        except Exception as exc:  # noqa: BLE001
            results.append({"profile_id": profile_id, "ok": False, "error": str(exc), "bounds": bounds})
    _raise_macos_browser_pids(pids_to_raise)
    _raise_windows_browser_pids(pids_to_raise)
    return results


# ---------------------------------------------------------------------------
# Stealth Isolated-World Multi-Window Synchronizer (Master -> Followers)
# ---------------------------------------------------------------------------

_MASTER_CAPTURE_JS = """
(() => {
  if (!globalThis.__moltskinSyncInstalled) {
    globalThis.__moltskinSyncInstalled = true;
    globalThis.__moltskinSyncQueue = [];
    const push = (ev) => {
      if (globalThis.__moltskinSyncQueue.length > 40) globalThis.__moltskinSyncQueue.shift();
      globalThis.__moltskinSyncQueue.push(ev);
    };
    const quickSelector = (el) => {
      if (!el || el.nodeType !== 1) return '';
      if (el.id && /^[A-Za-z_][A-Za-z0-9_\\-:.]*$/.test(el.id)) return '#' + CSS.escape(el.id);
      for (const attr of ['data-testid', 'name', 'aria-label', 'placeholder']) {
        const v = el.getAttribute(attr);
        if (v && v.length <= 64) {
          const c = `${el.tagName.toLowerCase()}[${attr}="${CSS.escape(v)}"]`;
          try { if (document.querySelectorAll(c).length === 1) return c; } catch (_) {}
        }
      }
      return '';
    };
    document.addEventListener('click', (e) => {
      if (!e.isTrusted) return;
      const target = e.target && e.target.closest ? (e.target.closest('button,a,input,textarea,select,[role="button"],label') || e.target) : e.target;
      push({
        type: 'click',
        selector: quickSelector(target),
        rx: e.clientX / Math.max(1, window.innerWidth),
        ry: e.clientY / Math.max(1, window.innerHeight),
      });
    }, true);

    let scrollTimer = null;
    window.addEventListener('scroll', () => {
      clearTimeout(scrollTimer);
      scrollTimer = setTimeout(() => {
        push({
          type: 'scroll_to',
          rx: window.scrollX / Math.max(1, document.documentElement.scrollWidth - window.innerWidth),
          ry: window.scrollY / Math.max(1, document.documentElement.scrollHeight - window.innerHeight),
          y: Math.round(window.scrollY),
        });
      }, 110);
    }, { capture: true, passive: true });

    let inputTimer = null;
    document.addEventListener('input', (e) => {
      if (!e.isTrusted || !e.target) return;
      const el = e.target;
      if (!('value' in el)) return;
      const sel = quickSelector(el);
      clearTimeout(inputTimer);
      inputTimer = setTimeout(() => {
        push({
          type: 'fill',
          selector: sel,
          value: String(el.value || ''),
          rx: (el.getBoundingClientRect().left + el.getBoundingClientRect().width * 0.4) / Math.max(1, window.innerWidth),
          ry: (el.getBoundingClientRect().top + el.getBoundingClientRect().height * 0.5) / Math.max(1, window.innerHeight),
        });
      }, 180);
    }, true);

    document.addEventListener('keydown', (e) => {
      if (!e.isTrusted) return;
      if (['Enter', 'Escape', 'Tab'].includes(e.key)) {
        push({ type: 'key', key: e.key });
      }
    }, true);
  }
  const drained = globalThis.__moltskinSyncQueue.splice(0, 20);
  return { url: location.href, events: drained };
})()
"""


class SynchronizerManager:
    """Replicates Master window actions or broadcasts multi-window actions across Followers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = False
        self._master_id: str = ""
        self._follower_ids: list[str] = []
        self._sync_url: bool = True
        self._sync_clicks: bool = True
        self._sync_scroll: bool = True
        self._sync_keyboard: bool = True
        self._replicated_count: int = 0
        self._last_url: str = ""
        self._last_error: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._dir_resolver: Callable[[str], Path | None] | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "master_profile_id": self._master_id,
                "follower_profile_ids": list(self._follower_ids),
                "sync_url": self._sync_url,
                "sync_clicks": self._sync_clicks,
                "sync_scroll": self._sync_scroll,
                "sync_keyboard": self._sync_keyboard,
                "replicated_events": self._replicated_count,
                "last_url": self._last_url,
                "last_error": self._last_error,
            }

    def start(
        self,
        master_id: str,
        follower_ids: list[str],
        dir_resolver: Callable[[str], Path | None],
        *,
        sync_url: bool = True,
        sync_clicks: bool = True,
        sync_scroll: bool = True,
        sync_keyboard: bool = True,
    ) -> dict[str, Any]:
        clean_followers = [fid for fid in dict.fromkeys(follower_ids) if fid and fid != master_id]
        if not master_id or not clean_followers:
            raise ValueError("开启同步器需要指定 1 个主控窗口和至少 1 个被控窗口")
        self.stop()
        with self._lock:
            self._active = True
            self._master_id = master_id
            self._follower_ids = clean_followers
            self._sync_url = sync_url
            self._sync_clicks = sync_clicks
            self._sync_scroll = sync_scroll
            self._sync_keyboard = sync_keyboard
            self._replicated_count = 0
            self._last_url = ""
            self._last_error = None
            self._dir_resolver = dir_resolver
            self._stop_event = threading.Event()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="moltskin-synchronizer")
            self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._active = False
            ev = self._stop_event
            th = self._thread
            self._thread = None
        ev.set()
        if th is not None and th.is_alive():
            th.join(timeout=1.5)
        return self.status()

    def _poll_master_isolated(self, master_dir: Path) -> dict[str, Any] | None:
        with cdp.CDPBrowserSession(master_dir, timeout=3.0) as session:
            sid, _ = session.attach_page()
            tree = session.call("Page.getFrameTree", session_id=sid)
            frame_id = tree["frameTree"]["frame"]["id"]
            world = session.call(
                "Page.createIsolatedWorld",
                {"frameId": frame_id, "worldName": "moltskin_sync", "grantUniveralAccess": True},
                session_id=sid,
            )
            return session._evaluate_in_context(
                sid, _MASTER_CAPTURE_JS, context_id=world["executionContextId"], await_promise=False
            )

    def _apply_event_to_follower(self, follower_dir: Path, ev: dict[str, Any]) -> None:
        kind = ev.get("type")
        if kind == "url":
            url = str(ev.get("url") or "")
            if url.startswith(("http://", "https://")):
                cdp.navigate(follower_dir, url, wait_until="domcontentloaded", timeout=15.0)
        elif kind == "click":
            sel = str(ev.get("selector") or "")
            if sel:
                try:
                    cdp.click(follower_dir, sel, humanize_input=True, speed=1.6)
                    return
                except cdp.CDPError:
                    pass
            with cdp.CDPBrowserSession(follower_dir, timeout=4.0) as s:
                sid, _ = s.attach_page()
                vp = s.eval_isolated(sid, "({w: window.innerWidth || 1280, h: window.innerHeight || 800})") or {"w": 1280, "h": 800}
            cdp.click(
                follower_dir,
                x=float(ev.get("rx", 0.5)) * float(vp["w"]),
                y=float(ev.get("ry", 0.5)) * float(vp["h"]),
                humanize_input=True,
                speed=1.6,
            )
        elif kind == "scroll_to":
            y = float(ev.get("y", 0))
            with cdp.CDPBrowserSession(follower_dir, timeout=4.0) as s:
                sid, _ = s.attach_page()
                s.eval_isolated(sid, f"window.scrollTo({{ top: {y}, behavior: 'smooth' }})")
        elif kind == "fill":
            sel = str(ev.get("selector") or "")
            val = str(ev.get("value") or "")
            if sel:
                cdp.fill(follower_dir, sel, val, clear=True, humanize_input=True, speed=1.8)
        elif kind == "key":
            cdp.press_key(follower_dir, str(ev.get("key") or "Enter"), humanize_input=True, speed=1.6)

    def _loop(self) -> None:
        while not self._stop_event.wait(0.22):
            with self._lock:
                if not self._active or self._dir_resolver is None:
                    break
                master_id = self._master_id
                followers = list(self._follower_ids)
                resolver = self._dir_resolver
                sync_url = self._sync_url
                sync_clicks = self._sync_clicks
                sync_scroll = self._sync_scroll
                sync_kb = self._sync_keyboard

            master_dir = resolver(master_id)
            if master_dir is None:
                with self._lock:
                    self._last_error = "主控窗口已关闭，同步自动暂停"
                    self._active = False
                break

            try:
                polled = self._poll_master_isolated(master_dir) or {}
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._last_error = str(exc)
                continue

            batch: list[dict[str, Any]] = []
            cur_url = str(polled.get("url") or "")
            if sync_url and cur_url.startswith(("http://", "https://")) and "/workbench/" not in cur_url:
                with self._lock:
                    prev_url = self._last_url
                    if cur_url != prev_url:
                        self._last_url = cur_url
                        if prev_url:
                            batch.append({"type": "url", "url": cur_url})

            for ev in polled.get("events") or []:
                t = ev.get("type")
                if t == "click" and sync_clicks:
                    batch.append(ev)
                elif t == "scroll_to" and sync_scroll:
                    batch.append(ev)
                elif t in ("fill", "key") and sync_kb:
                    batch.append(ev)

            if not batch:
                continue

            follower_dirs = [(fid, resolver(fid)) for fid in followers]
            active_followers = [d for _, d in follower_dirs if d is not None]
            if not active_followers:
                continue

            with ThreadPoolExecutor(max_workers=min(8, len(active_followers))) as pool:
                for ev in batch:
                    futs = [pool.submit(self._apply_event_to_follower, fdir, ev) for fdir in active_followers]
                    for f in futs:
                        try:
                            f.result(timeout=12.0)
                        except Exception:  # noqa: BLE001
                            pass
            with self._lock:
                self._replicated_count += len(batch)


def broadcast_action(
    targets: list[tuple[str, Path]],
    *,
    action: str,
    url: str = "",
    text: str = "",
    texts_per_window: list[str] | None = None,
    selector: str = "",
    delta_y: float = 500.0,
    clear: bool = False,
    submit: bool = False,
    speed: float = 1.3,
) -> list[dict[str, Any]]:
    """Execute a synchronized broadcast action across multiple running windows concurrently.

    Actions:
    - `navigate`: Open `url` in all selected windows.
    - `paste_same`: Human-type identical `text` into all selected windows.
    - `paste_unique`: Distribute `texts_per_window[i]` (one distinct line/caption per window!) via humanized typing.
    - `scroll`: Momentum-scroll all selected windows by `delta_y`.
    """
    if not targets:
        return []

    def _worker(idx_item: tuple[int, tuple[str, Path]]) -> dict[str, Any]:
        idx, (pid, pdir) = idx_item
        try:
            if action == "navigate":
                res = cdp.navigate(pdir, url, wait_until="domcontentloaded", timeout=20.0)
                return {"profile_id": pid, "ok": True, "url": res.get("url")}
            if action == "paste_same":
                res = social_accounts.paste_as_human_typing(
                    str(pdir), text, selector=selector, clear=clear, submit=submit, speed=speed
                )
                return {"profile_id": pid, "ok": True, "typed": res.get("length", len(text))}
            if action == "paste_unique":
                lines = texts_per_window or []
                chosen = lines[idx % len(lines)] if lines else ""
                if not chosen:
                    return {"profile_id": pid, "ok": False, "error": "未分配对应文本"}
                res = social_accounts.paste_as_human_typing(
                    str(pdir), chosen, selector=selector, clear=clear, submit=submit, speed=speed
                )
                return {"profile_id": pid, "ok": True, "typed": res.get("length", len(chosen)), "preview": chosen[:32]}
            if action == "scroll":
                res = cdp.scroll(pdir, delta_y=delta_y, humanize_input=True, speed=speed)
                return {"profile_id": pid, "ok": True, "scroll_y": res.get("scroll_y")}
            raise ValueError(f"不支持的群控动作：{action}")
        except Exception as exc:  # noqa: BLE001
            return {"profile_id": pid, "ok": False, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        return list(pool.map(_worker, enumerate(targets)))


synchronizer = SynchronizerManager()
