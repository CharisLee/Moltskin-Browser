"""Shared CDP download management and passive zero-Runtime.enable Network JSON capture."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import time
from typing import Any

from ..cdp_common import CDPError
from .input_ops import dispatch_click_op, locate_control_op, raise_if_locate_invalid, resolve_target_input_mode
from .runner import attach_page, call, recv_event, send_async


def _match_url_patterns(url: str, patterns: list[str] | tuple[str, ...]) -> bool:
    if not url:
        return False
    low = url.lower()
    return any(p.lower() in low for p in patterns if p)


def set_download_dir_op(resolved: Path, *, behavior: str = "allow"):
    yield call(
        "Browser.setDownloadBehavior",
        {"behavior": behavior, "downloadPath": str(resolved), "eventsEnabled": True},
    )
    return {"behavior": behavior, "download_dir": str(resolved)}


def download_click_op(
    selector: str | None = None,
    *,
    dl_dir: Path,
    before: dict[str, tuple[int, int]],
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
    wait_sec: float = 30.0,
):
    """Keep a single CDP WebSocket open across setDownloadBehavior -> click -> downloadProgress(completed)."""
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    yield call(
        "Browser.setDownloadBehavior",
        {"behavior": "allow", "downloadPath": str(dl_dir), "eventsEnabled": True},
    )
    tw, vw, vh = 36.0, 1280.0, 800.0
    if selector:
        pos = raise_if_locate_invalid(
            (yield from locate_control_op(sid, target["target_id"], selector, jitter=use_human)),
            selector,
            kind="下载触发元素",
        )
        cx, cy = float(pos["x"]), float(pos["y"])
        tw = min(float(pos.get("width") or 36.0), float(pos.get("height") or 36.0))
        vw = float(pos.get("viewport_w") or 1280.0)
        vh = float(pos.get("viewport_h") or 800.0)
    elif x is not None and y is not None:
        cx, cy = float(x), float(y)
    else:
        raise CDPError("MISSING_TARGET", "download_click 需要提供 selector 或 (x, y) 坐标", 422)

    yield from dispatch_click_op(
        sid,
        target["target_id"],
        cx,
        cy,
        humanized=use_human,
        speed=speed,
        target_width=tw,
        viewport_w=vw,
        viewport_h=vh,
    )

    suggested = ""
    completed = False
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        rem = max(0.05, min(0.25, deadline - time.monotonic()))
        ev = yield recv_event(rem)
        if isinstance(ev, dict):
            m = ev.get("method")
            p = ev.get("params") or {}
            if m == "Browser.downloadWillBegin":
                suggested = str(p.get("suggestedFilename") or suggested)
            elif m == "Browser.downloadProgress":
                st = str(p.get("state") or "")
                if st == "completed":
                    completed = True
                elif st == "canceled":
                    raise CDPError("DOWNLOAD_CANCELED", "下载已取消", 422)

        candidates = [
            f
            for f in dl_dir.iterdir()
            if f.is_file()
            and not f.name.endswith((".crdownload", ".tmp", ".part"))
            and (f.name not in before or (f.stat().st_mtime_ns, f.stat().st_size) != before[f.name])
        ]
        in_prog = any(f.name.endswith((".crdownload", ".part")) for f in dl_dir.iterdir() if f.is_file())
        if candidates and (completed or not in_prog):
            chosen = (
                (dl_dir / suggested)
                if (suggested and (dl_dir / suggested).is_file())
                else max(candidates, key=lambda f: f.stat().st_mtime_ns)
            )
            return {
                "target_id": target["target_id"],
                "path": str(chosen),
                "name": chosen.name,
                "size": chosen.stat().st_size,
                "dir": str(dl_dir),
                "humanized": use_human,
                "input_mode": decision.mode,
                "input_mode_reason": decision.reason,
            }
    raise CDPError("DOWNLOAD_TIMEOUT", f"等待文件下载超时（{wait_sec:.1f}s）：{dl_dir}", 408)


def capture_network_json_op(
    clean_url: str,
    pats: list[str],
    *,
    target_id: str = "",
    wait_sec: float = 8.0,
    min_c: int = 1,
    max_c: int = 6,
    settle: float = 0.35,
):
    """Passively observe JSON responses during navigation without enabling Runtime/Debugger/Console."""
    sid, target = yield attach_page(target_id)
    pending_events: list[dict[str, Any]] = []

    def _call_preserving_events(method: str, params: dict[str, Any] | None = None, *, op_timeout: float | None = None):
        call_id = yield send_async(method, params, session_id=sid)
        call_deadline = (time.monotonic() + op_timeout) if op_timeout is not None else None
        while True:
            rem = max(0.05, call_deadline - time.monotonic()) if call_deadline is not None else None
            incoming = yield recv_event(rem)
            if incoming is None:
                raise CDPError("CDP_TIMEOUT", f"{method} 调用超时", 504)
            if incoming.get("id") == call_id:
                if "error" in incoming:
                    err = incoming["error"] or {}
                    raise CDPError("CDP_COMMAND_ERROR", f"{method} 调用失败：{err.get('message', err)}", 422)
                return incoming.get("result") or {}
            if "method" in incoming:
                pending_events.append(incoming)

    yield from _call_preserving_events(
        "Network.enable",
        {"maxTotalBufferSize": 10_000_000, "maxResourceBufferSize": 5_000_000},
    )
    tracked: dict[str, dict[str, Any]] = {}
    captured: list[dict[str, Any]] = []
    started = time.monotonic()
    deadline = started + wait_sec
    first_hit_at: float | None = None

    try:
        nav = yield from _call_preserving_events("Page.navigate", {"url": clean_url})
        if nav.get("errorText"):
            raise CDPError("NAVIGATION_FAILED", f"页面加载失败：{nav['errorText']}", 502)

        while time.monotonic() < deadline and len(captured) < max_c:
            if first_hit_at is not None and len(captured) >= min_c and (time.monotonic() - first_hit_at) >= settle:
                break
            if pending_events:
                ev = pending_events.pop(0)
            else:
                rem = max(0.05, min(0.25, deadline - time.monotonic()))
                try:
                    ev = yield recv_event(rem)
                except (CDPError, OSError):
                    break
                if ev is None:
                    continue

            if ev.get("sessionId") and ev.get("sessionId") != sid:
                continue
            method = ev.get("method")
            params = ev.get("params") or {}
            if method == "Network.responseReceived":
                resp = params.get("response") or {}
                r_url = str(resp.get("url") or "")
                status = int(resp.get("status") or 0)
                req_id = str(params.get("requestId") or "")
                if req_id and 200 <= status < 300 and _match_url_patterns(r_url, pats):
                    tracked[req_id] = {
                        "url": r_url,
                        "status": status,
                        "mime_type": str(resp.get("mimeType") or ""),
                    }
            elif method == "Network.loadingFinished":
                req_id = str(params.get("requestId") or "")
                meta = tracked.pop(req_id, None)
                if not meta:
                    continue
                try:
                    body_res = yield from _call_preserving_events(
                        "Network.getResponseBody", {"requestId": req_id}, op_timeout=3.0
                    )
                except (CDPError, OSError):
                    continue
                raw_body = body_res.get("body") or ""
                if body_res.get("base64Encoded"):
                    try:
                        raw_body = base64.b64decode(raw_body).decode("utf-8", errors="replace")
                    except Exception:
                        continue
                try:
                    parsed = json.loads(raw_body)
                except (ValueError, TypeError):
                    continue
                captured.append({**meta, "data": parsed})
                if first_hit_at is None:
                    first_hit_at = time.monotonic()
    finally:
        try:
            yield from _call_preserving_events("Network.disable", op_timeout=2.0)
        except Exception:
            pass

    return {
        "target_id": target["target_id"],
        "url": clean_url,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "captured_count": len(captured),
        "captures": captured,
    }
