"""Shared CDP DOM snapshot, JS evaluation & tiled full-page screenshot operations."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from .. import frame_controls
from ..cdp_common import CDPError, _SNAPSHOT_JS, normalize_snapshot_fields, remember_snapshot_refs
from ..full_screenshot import FullPageCapture
from .runner import attach_page, call, eval_isolated, eval_main, frame_op, profile_dir, sleep


def snapshot_op(
    *,
    target_id: str = "",
    max_elements: int = 120,
    include_text: bool = True,
    text_offset: int = 0,
    requested_fields: list[str] | None = None,
    scope: str = "all",
):
    cap = max(1, min(int(max_elements), 500))
    if scope not in ("all", "viewport"):
        raise CDPError("INVALID_SNAPSHOT_SCOPE", "scope 须为 all 或 viewport")
    if type(text_offset) is not int or not 0 <= text_offset <= 2**53 - 1:
        raise CDPError("INVALID_TEXT_OFFSET", "text_offset 必须为非负安全整数")
    fields = normalize_snapshot_fields(requested_fields)
    if fields and not include_text:
        raise CDPError("INVALID_SNAPSHOT_FIELDS", "核对正文字段需要开启 include_text")
    script = (
        _SNAPSHOT_JS.replace("__MAX_ELEMENTS__", str(cap))
        .replace("__VIEWPORT_ONLY__", "true" if scope == "viewport" else "false")
        .replace("__INCLUDE_TEXT__", "true" if include_text else "false")
        .replace("__TEXT_OFFSET__", str(text_offset))
        .replace("__REQUESTED_FIELDS__", json.dumps(fields))
    )
    sid, target = yield attach_page(target_id)
    data = yield eval_isolated(sid, script)
    if not isinstance(data, dict) or not isinstance(data.get("text"), str) or not data.get("url"):
        raise CDPError("SNAPSHOT_UNAVAILABLE", "页面未返回正文快照和 URL")
    hosts = data.pop("opaque_frames", [])
    if scope == "viewport":
        data["scope"] = scope
    if hosts and len(data["elements"]) < cap:
        viewport = data["viewport"] if scope == "viewport" else None
        yield frame_op(frame_controls.append_widgets(sid, target["target_id"], hosts, data["elements"], cap, viewport))
    remember_snapshot_refs(data.get("elements") or [])
    return {"target_id": target["target_id"], **data}


def evaluate_op(
    expression: str,
    *,
    target_id: str = "",
    isolated: bool = False,
    await_promise: bool = True,
):
    sid, target = yield attach_page(target_id)
    if isolated:
        result = yield eval_isolated(sid, expression, await_promise=await_promise)
    else:
        result = yield eval_main(sid, expression, await_promise=await_promise)
    return {"target_id": target["target_id"], "result": result}


def screenshot_op(*, target_id: str = "", full_page: bool = False, image_format: str = "png"):
    fmt = "jpeg" if image_format == "jpeg" else "png"
    sid, target = yield attach_page(target_id)
    # On macOS Cocoa, miniaturized NSWindows suspend ui::Compositor; restore to hidden-normal
    # so frames render immediately without popping the Chromium window in front of Moltskin.
    try:
        win = yield call("Browser.getWindowForTarget", {"targetId": target["target_id"]})
        if (win.get("bounds") or {}).get("windowState") == "minimized":
            yield call(
                "Browser.setWindowBounds",
                {"windowId": win["windowId"], "bounds": {"windowState": "normal"}},
            )
            if sys.platform == "darwin" and not os.environ.get("PYTEST_CURRENT_TEST"):
                pdir = yield profile_dir()
                if pdir:
                    from .. import launcher as _launcher

                    _launcher.hide_profile_window_fast(Path(pdir))
                    _launcher.activate_panel_window_fast()
            yield sleep(0.05)
    except Exception:
        pass
    try:
        yield call("Emulation.setFocusEmulationEnabled", {"enabled": True}, session_id=sid)
        yield sleep(0.03)
    except Exception:
        pass
    if full_page:
        metrics = yield call("Page.getLayoutMetrics", session_id=sid)
        plan = FullPageCapture(metrics, fmt)
        loader = ""
        if plan.tiled:
            tree = yield call("Page.getFrameTree", session_id=sid)
            loader = tree["frameTree"]["frame"]["loaderId"]
        captured = None
        for params in plan.requests():
            captured = yield call("Page.captureScreenshot", params, session_id=sid)
            if plan.tiled:
                plan.add(params["clip"], captured["data"])
        if plan.tiled:
            tree = yield call("Page.getFrameTree", session_id=sid)
            if tree["frameTree"]["frame"]["loaderId"] != loader:
                raise CDPError("SCREENSHOT_NAVIGATED", "分块截图期间标签页已导航，请重新截图", 409)
            data = plan.encode()
        else:
            data = captured["data"]
    else:
        captured = yield call("Page.captureScreenshot", {"format": fmt}, session_id=sid)
        data = captured["data"]
    return {
        "target_id": target["target_id"],
        "format": fmt,
        "mime_type": f"image/{fmt}",
        "data_base64": data,
    }
