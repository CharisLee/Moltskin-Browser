"""Shared CDP pointer, keyboard, click, hover, drag, scroll & control-locator operations."""

from __future__ import annotations

import time
from typing import Any

from moltskin.input_mode import InputModeDecision, resolve_input_mode

from .. import frame_controls, humanize
from ..cdp_common import (
    CDPError,
    _KEY_DEFS,
    _button_mask,
    _emit_cursor,
    _locate_selector_js,
)
from .runner import (
    attach_page,
    call,
    eval_isolated,
    frame_op,
    page_targets,
    profile_dir,
    send_async,
    sleep,
    watch_input_dialogs,
)


def resolve_target_input_mode(target: dict[str, Any] | None, humanize_input: bool | str | None) -> InputModeDecision:
    """Resolve explicit/auto input mode against the attached CDP target URL."""
    url = str(target.get("url") or "") if isinstance(target, dict) else ""
    try:
        return resolve_input_mode(url, mode=humanize_input, default="auto")
    except ValueError as exc:
        raise CDPError("INVALID_INPUT_MODE", str(exc), 422) from exc


def locate_control_op(
    sid: str,
    target_id: str,
    selector: str,
    *,
    jitter: bool,
    check_occlusion: bool = True,
    check_disabled: bool = True,
    check_readonly: bool = False,
):
    if selector.startswith(frame_controls.PREFIX):
        return (yield frame_op(frame_controls.locate(sid, target_id, selector)))
    return (
        yield eval_isolated(
            sid,
            _locate_selector_js(
                selector,
                jitter=jitter,
                check_occlusion=check_occlusion,
                check_disabled=check_disabled,
                check_readonly=check_readonly,
            ),
        )
    )


def raise_if_locate_invalid(pos: dict[str, Any] | None, selector: str, *, kind: str = "目标元素") -> dict[str, Any]:
    if pos is None:
        raise CDPError("ELEMENT_NOT_FOUND", f"未找到匹配{kind}：{selector}", 404)
    if pos.get("stale"):
        raise CDPError("STALE_ELEMENT_REF", f"页面已变化或{kind}引用已失效（{selector}），请重新获取快照后再操作", 409)
    if pos.get("hidden"):
        raise CDPError("ELEMENT_HIDDEN", f"{kind}不可见：{selector}", 422)
    if pos.get("disabled"):
        raise CDPError("ELEMENT_DISABLED", f"{kind}已禁用，无法操作：{selector}", 422)
    if pos.get("readonly"):
        raise CDPError("NOT_EDITABLE", f"{kind}为只读状态：{selector}", 422)
    if pos.get("occluded"):
        raise CDPError("ELEMENT_OCCLUDED", f"{kind}被其他元素或弹窗遮挡（{selector}），请先处理遮挡或重新获取快照", 409)
    return pos


def move_cursor_op(
    sid: str,
    target_id: str,
    end_x: float,
    end_y: float,
    *,
    humanized: bool = True,
    speed: float = 1.0,
    target_width: float = 36.0,
    viewport_w: float = 1280.0,
    viewport_h: float = 800.0,
    buttons: int = 0,
    button_name: str = "none",
):
    """Move cursor to `(end_x, end_y)`, optionally streaming a humanized Bézier/Fitts trajectory."""
    pdir = yield profile_dir()
    profile_key = str(pdir)
    if not humanized:
        yield call(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": end_x, "y": end_y, "button": button_name, "buttons": buttons},
            session_id=sid,
        )
        humanize.update_cursor(profile_key, target_id, end_x, end_y)
        _emit_cursor(profile_key, end_x, end_y, viewport_w, viewport_h, pressed=(buttons != 0))
        return 1

    start_x, start_y = humanize.get_or_seed_cursor(profile_key, target_id, viewport_w, viewport_h)
    samples = humanize.generate_mouse_trajectory(
        (start_x, start_y),
        (end_x, end_y),
        target_width=target_width,
        speed=speed,
        allow_overshoot=(buttons == 0),
    )
    yield send_async(
        "Input.dispatchMouseEvent",
        {"type": "mouseMoved", "x": start_x, "y": start_y, "button": button_name, "buttons": buttons},
        session_id=sid,
    )
    _emit_cursor(profile_key, start_x, start_y, viewport_w, viewport_h, pressed=(buttons != 0))
    last_idx = len(samples) - 1
    for idx, sample in enumerate(samples):
        if sample.dt > 0:
            yield sleep(sample.dt)
        params = {"type": "mouseMoved", "x": sample.x, "y": sample.y, "button": button_name, "buttons": buttons}
        if idx < last_idx:
            yield send_async("Input.dispatchMouseEvent", params, session_id=sid)
        else:
            yield call("Input.dispatchMouseEvent", params, session_id=sid)
        _emit_cursor(profile_key, sample.x, sample.y, viewport_w, viewport_h, pressed=(buttons != 0))
    humanize.update_cursor(profile_key, target_id, end_x, end_y)
    return len(samples) + 1


def dispatch_click_op(
    sid: str,
    target_id: str,
    x: float,
    y: float,
    *,
    button: str = "left",
    click_count: int = 1,
    humanized: bool = True,
    speed: float = 1.0,
    target_width: float = 36.0,
    viewport_w: float = 1280.0,
    viewport_h: float = 800.0,
):
    btn, mask = _button_mask(button)
    moves = yield from move_cursor_op(
        sid,
        target_id,
        x,
        y,
        humanized=humanized,
        speed=speed,
        target_width=target_width,
        viewport_w=viewport_w,
        viewport_h=viewport_h,
    )
    clicks = max(1, min(int(click_count), 3))
    if not humanized:
        pdir = yield profile_dir()
        _emit_cursor(pdir, x, y, viewport_w, viewport_h, pressed=True)
        try:
            yield call(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": x, "y": y, "button": btn, "buttons": mask, "clickCount": clicks},
                session_id=sid,
            )
            yield call(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": x, "y": y, "button": btn, "buttons": 0, "clickCount": clicks},
                session_id=sid,
            )
        finally:
            _emit_cursor(pdir, x, y, viewport_w, viewport_h, pressed=False)
        return moves

    pdir = yield profile_dir()
    timings = humanize.sample_click_timings(speed=speed)
    yield sleep(timings["pre_press_sec"])
    cur_x, cur_y = x, y
    for idx in range(1, clicks + 1):
        _emit_cursor(pdir, cur_x, cur_y, viewport_w, viewport_h, pressed=True)
        try:
            yield call(
                "Input.dispatchMouseEvent",
                {"type": "mousePressed", "x": cur_x, "y": cur_y, "button": btn, "buttons": mask, "clickCount": idx},
                session_id=sid,
            )
            if idx == 1 and (timings["slip_dx"] or timings["slip_dy"]):
                yield sleep(timings["hold_sec"] * 0.45)
                cur_x = round(cur_x + timings["slip_dx"], 1)
                cur_y = round(cur_y + timings["slip_dy"], 1)
                yield call(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": cur_x, "y": cur_y, "button": btn, "buttons": mask},
                    session_id=sid,
                )
                _emit_cursor(pdir, cur_x, cur_y, viewport_w, viewport_h, pressed=True)
                moves += 1
                yield sleep(timings["hold_sec"] * 0.55)
            else:
                yield sleep(timings["hold_sec"])
            yield call(
                "Input.dispatchMouseEvent",
                {"type": "mouseReleased", "x": cur_x, "y": cur_y, "button": btn, "buttons": 0, "clickCount": idx},
                session_id=sid,
            )
        finally:
            _emit_cursor(pdir, cur_x, cur_y, viewport_w, viewport_h, pressed=False)
        if idx < clicks:
            yield sleep(timings["inter_click_sec"])
    humanize.update_cursor(str(pdir), target_id, cur_x, cur_y)
    return moves


def dispatch_key_op(sid: str, key: str, *, humanized: bool = True, speed: float = 1.0):
    dwell = (0.048 / max(0.25, min(float(speed or 1.0), 4.0))) if humanized else 0.0
    if key in _KEY_DEFS:
        vk, k_val, code = _KEY_DEFS[key]
        down_params: dict[str, Any] = {
            "type": "keyDown" if key in ("Enter", "Space") else "rawKeyDown",
            "windowsVirtualKeyCode": vk,
            "key": k_val,
            "code": code,
        }
        if key == "Enter":
            down_params["text"] = "\r"
            down_params["unmodifiedText"] = "\r"
        elif key == "Space":
            down_params["text"] = " "
            down_params["unmodifiedText"] = " "
        yield call("Input.dispatchKeyEvent", down_params, session_id=sid)
        if dwell > 0:
            yield sleep(dwell)
        yield call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "windowsVirtualKeyCode": vk, "key": k_val, "code": code},
            session_id=sid,
        )
    elif len(key) == 1:
        vk = ord(key.upper())
        yield call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "text": key, "unmodifiedText": key, "key": key, "windowsVirtualKeyCode": vk},
            session_id=sid,
        )
        if dwell > 0:
            yield sleep(dwell)
        yield call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": key, "windowsVirtualKeyCode": vk},
            session_id=sid,
        )
    else:
        raise CDPError("UNSUPPORTED_KEY", f"不支持的按键名称：{key}", 422)


def trusted_clear_focused_op(sid: str, *, humanized: bool = True):
    """Clear the focused input/textarea/contenteditable using trusted hardware key commands."""
    yield call(
        "Input.dispatchKeyEvent",
        {
            "type": "rawKeyDown",
            "windowsVirtualKeyCode": 65,
            "key": "a",
            "code": "KeyA",
            "commands": ["selectAll"],
        },
        session_id=sid,
    )
    yield call(
        "Input.dispatchKeyEvent",
        {"type": "keyUp", "windowsVirtualKeyCode": 65, "key": "a", "code": "KeyA"},
        session_id=sid,
    )
    if humanized:
        yield sleep(0.025)
    yield from dispatch_key_op(sid, "Backspace", humanized=humanized)


def dispatch_typing_plan_op(sid: str, value: str, *, speed: float = 1.0):
    plan = humanize.generate_typing_plan(str(value), speed=speed)
    for step in plan:
        if step.flight_sec > 0:
            yield sleep(step.flight_sec)
        if step.kind == "key":
            modifiers = 8 if step.shift else 0
            if step.shift:
                yield call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "rawKeyDown",
                        "windowsVirtualKeyCode": 16,
                        "key": "Shift",
                        "code": "ShiftLeft",
                        "modifiers": 8,
                    },
                    session_id=sid,
                )
            down_type = "rawKeyDown" if step.key == "Tab" else "keyDown"
            down_params: dict[str, Any] = {
                "type": down_type,
                "windowsVirtualKeyCode": step.vk,
                "key": step.key,
                "code": step.code,
                "modifiers": modifiers,
            }
            if step.key != "Tab":
                down_params["text"] = step.text
                down_params["unmodifiedText"] = step.text.lower() if step.shift and step.text.isalpha() else step.text
            yield call("Input.dispatchKeyEvent", down_params, session_id=sid)
            if step.dwell_sec > 0:
                yield sleep(step.dwell_sec)
            yield call(
                "Input.dispatchKeyEvent",
                {
                    "type": "keyUp",
                    "windowsVirtualKeyCode": step.vk,
                    "key": step.key,
                    "code": step.code,
                    "modifiers": modifiers,
                },
                session_id=sid,
            )
            if step.shift:
                yield call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "windowsVirtualKeyCode": 16,
                        "key": "Shift",
                        "code": "ShiftLeft",
                        "modifiers": 0,
                    },
                    session_id=sid,
                )
        else:
            yield call("Input.insertText", {"text": step.text}, session_id=sid)
    return len(plan)


def click_op(
    selector: str | None = None,
    *,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    button: str = "left",
    click_count: int = 1,
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
    dialog: str | None = None,
    prompt_text: str = "",
):
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    tw, vw, vh = 36.0, 1280.0, 800.0
    opens_new_tab = False
    is_combobox = False
    if selector:
        pos = raise_if_locate_invalid(
            (yield from locate_control_op(sid, target["target_id"], selector, jitter=use_human)),
            selector,
            kind="元素",
        )
        cx, cy = float(pos["x"]), float(pos["y"])
        tw = min(float(pos.get("width") or 36.0), float(pos.get("height") or 36.0))
        vw = float(pos.get("viewport_w") or 1280.0)
        vh = float(pos.get("viewport_h") or 800.0)
        opens_new_tab = bool(pos.get("opens_new_tab"))
        is_combobox = bool(pos.get("is_combobox"))
    elif x is not None and y is not None:
        cx, cy = float(x), float(y)
    else:
        raise CDPError("MISSING_TARGET", "click 需要提供 selector 或 (x, y) 坐标", 422)
    before_pages = yield page_targets()
    before_ids = {p["target_id"] for p in before_pages}
    dialogs = yield watch_input_dialogs(sid, dialog, str(prompt_text or ""))
    moves = yield from dispatch_click_op(
        sid,
        target["target_id"],
        cx,
        cy,
        button=button,
        click_count=max(1, int(click_count)),
        humanized=use_human,
        speed=speed,
        target_width=tw,
        viewport_w=vw,
        viewport_h=vh,
    )
    after_pages = yield page_targets()
    popups = [p for p in after_pages if p["target_id"] not in before_ids]
    if opens_new_tab and not popups:
        yield sleep(0.1)
        after_pages = yield page_targets()
        popups = [p for p in after_pages if p["target_id"] not in before_ids]
    result: dict[str, Any] = {
        "target_id": target["target_id"],
        "clicked": True,
        "x": round(cx, 1),
        "y": round(cy, 1),
        "humanized": use_human,
        "input_mode": decision.mode,
        "input_mode_reason": decision.reason,
        "trajectory_steps": moves,
    }
    if is_combobox:
        result["is_combobox"] = True
    if popups:
        result["popups"] = popups
    if dialogs.handled:
        result["dialogs"] = dialogs.handled
    return result


def move_mouse_op(
    x: float,
    y: float,
    *,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
):
    cx, cy = float(x), float(y)
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    vp = (
        yield eval_isolated(
            sid, "({w: Math.max(1, window.innerWidth || 1280), h: Math.max(1, window.innerHeight || 800)})"
        )
    ) or {"w": 1280, "h": 800}
    steps = yield from move_cursor_op(
        sid,
        target["target_id"],
        cx,
        cy,
        humanized=use_human,
        speed=speed,
        viewport_w=float(vp["w"]),
        viewport_h=float(vp["h"]),
    )
    return {
        "target_id": target["target_id"],
        "moved": True,
        "x": round(cx, 1),
        "y": round(cy, 1),
        "humanized": use_human,
        "input_mode": decision.mode,
        "input_mode_reason": decision.reason,
        "trajectory_steps": steps,
    }


def hover_op(
    selector: str | None = None,
    *,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
):
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    tw, vw, vh = 36.0, 1280.0, 800.0
    if selector:
        pos = raise_if_locate_invalid(
            (
                yield from locate_control_op(
                    sid,
                    target["target_id"],
                    selector,
                    jitter=use_human,
                    check_occlusion=False,
                    check_disabled=False,
                )
            ),
            selector,
            kind="元素",
        )
        cx, cy = float(pos["x"]), float(pos["y"])
        tw = min(float(pos.get("width") or 36.0), float(pos.get("height") or 36.0))
        vw = float(pos.get("viewport_w") or 1280.0)
        vh = float(pos.get("viewport_h") or 800.0)
    elif x is not None and y is not None:
        cx, cy = float(x), float(y)
    else:
        raise CDPError("MISSING_TARGET", "hover 需要提供 selector 或 (x, y) 坐标", 422)
    steps = yield from move_cursor_op(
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
    return {
        "target_id": target["target_id"],
        "hovered": True,
        "x": round(cx, 1),
        "y": round(cy, 1),
        "humanized": use_human,
        "input_mode": decision.mode,
        "input_mode_reason": decision.reason,
        "trajectory_steps": steps,
    }


def drag_op(
    *,
    source_selector: str | None = None,
    target_selector: str | None = None,
    source_x: float | None = None,
    source_y: float | None = None,
    target_x: float | None = None,
    target_y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
):
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    vw, vh = 1280.0, 800.0
    if source_selector:
        s_pos = raise_if_locate_invalid(
            (
                yield from locate_control_op(
                    sid,
                    target["target_id"],
                    source_selector,
                    jitter=use_human,
                )
            ),
            source_selector,
            kind="拖拽起点元素",
        )
        sx, sy = float(s_pos["x"]), float(s_pos["y"])
        vw = float(s_pos.get("viewport_w") or 1280.0)
        vh = float(s_pos.get("viewport_h") or 800.0)
    elif source_x is not None and source_y is not None:
        sx, sy = float(source_x), float(source_y)
    else:
        raise CDPError("MISSING_SOURCE", "drag 需要提供 source_selector 或 (source_x, source_y)", 422)

    if target_selector:
        t_pos = raise_if_locate_invalid(
            (
                yield from locate_control_op(
                    sid,
                    target["target_id"],
                    target_selector,
                    jitter=use_human,
                    check_disabled=False,
                )
            ),
            target_selector,
            kind="拖拽目标元素",
        )
        tx, ty = float(t_pos["x"]), float(t_pos["y"])
    elif target_x is not None and target_y is not None:
        tx, ty = float(target_x), float(target_y)
    else:
        raise CDPError("MISSING_TARGET", "drag 需要提供 target_selector 或 (target_x, target_y)", 422)

    spd = max(0.25, min(float(speed or 1.0), 4.0))
    s1 = yield from move_cursor_op(
        sid, target["target_id"], sx, sy, humanized=use_human, speed=spd, viewport_w=vw, viewport_h=vh
    )
    if use_human:
        yield sleep(0.045 / spd)
    yield call(
        "Input.dispatchMouseEvent",
        {"type": "mousePressed", "x": sx, "y": sy, "button": "left", "buttons": 1, "clickCount": 1},
        session_id=sid,
    )
    if use_human:
        yield sleep(0.075 / spd)
    s2 = yield from move_cursor_op(
        sid,
        target["target_id"],
        tx,
        ty,
        humanized=use_human,
        speed=spd * 0.72,
        viewport_w=vw,
        viewport_h=vh,
        buttons=1,
        button_name="left",
    )
    if use_human:
        yield sleep(0.055 / spd)
    yield call(
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": tx, "y": ty, "button": "left", "buttons": 0, "clickCount": 1},
        session_id=sid,
    )
    return {
        "target_id": target["target_id"],
        "dragged": True,
        "from": {"x": round(sx, 1), "y": round(sy, 1)},
        "to": {"x": round(tx, 1), "y": round(ty, 1)},
        "humanized": use_human,
        "input_mode": decision.mode,
        "input_mode_reason": decision.reason,
        "trajectory_steps": s1 + s2,
    }


def scroll_op(
    *,
    delta_x: float = 0.0,
    delta_y: float = 600.0,
    selector: str | None = None,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
):
    dx, dy = float(delta_x), float(delta_y)
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    vp = (
        yield eval_isolated(
            sid,
            "({w: Math.max(1, window.innerWidth || 1280), h: Math.max(1, window.innerHeight || 800)})",
        )
    ) or {"w": 1280, "h": 800}
    vw, vh = float(vp["w"]), float(vp["h"])

    if selector:
        pos = raise_if_locate_invalid(
            (
                yield from locate_control_op(
                    sid,
                    target["target_id"],
                    selector,
                    jitter=use_human,
                    check_occlusion=False,
                    check_disabled=False,
                )
            ),
            selector,
            kind="滚动容器",
        )
        cx, cy = float(pos["x"]), float(pos["y"])
        yield from move_cursor_op(
            sid, target["target_id"], cx, cy, humanized=use_human, speed=speed, viewport_w=vw, viewport_h=vh
        )
    elif x is not None and y is not None:
        cx, cy = float(x), float(y)
        yield from move_cursor_op(
            sid, target["target_id"], cx, cy, humanized=use_human, speed=speed, viewport_w=vw, viewport_h=vh
        )
    else:
        pdir = yield profile_dir()
        cx, cy = humanize.get_or_seed_cursor(str(pdir), target["target_id"], vw, vh)
        if not (8.0 <= cx <= vw - 8.0 and 8.0 <= cy <= vh - 8.0):
            cx, cy = vw / 2.0, vh / 2.0
        humanize.update_cursor(str(pdir), target["target_id"], cx, cy)
        _emit_cursor(pdir, cx, cy, vw, vh, pressed=False)

    before = (
        yield eval_isolated(sid, "({x: Math.round(window.scrollX), y: Math.round(window.scrollY)})")
    ) or {"x": 0, "y": 0}

    if use_human:
        wheel_steps = humanize.generate_wheel_steps(dx, dy, speed=speed)
        last_w = len(wheel_steps) - 1
        for idx, (s_dx, s_dy, s_dt) in enumerate(wheel_steps):
            params = {"type": "mouseWheel", "x": cx, "y": cy, "deltaX": s_dx, "deltaY": s_dy}
            if idx < last_w:
                yield send_async("Input.dispatchMouseEvent", params, session_id=sid)
                yield sleep(s_dt)
            else:
                yield call("Input.dispatchMouseEvent", params, session_id=sid)
        ticks = len(wheel_steps)
    else:
        yield call(
            "Input.dispatchMouseEvent",
            {"type": "mouseWheel", "x": cx, "y": cy, "deltaX": dx, "deltaY": dy},
            session_id=sid,
        )
        ticks = 1

    after = before
    deadline = time.monotonic() + (0.22 if use_human else 0.14)
    poll_step = 0.035 if use_human else 0.015
    while time.monotonic() < deadline:
        yield sleep(poll_step)
        after = (
            yield eval_isolated(sid, "({x: Math.round(window.scrollX), y: Math.round(window.scrollY)})")
        ) or after
        if after.get("x") != before.get("x") or after.get("y") != before.get("y"):
            break
    return {
        "target_id": target["target_id"],
        "scrolled": True,
        "delta_x": dx,
        "delta_y": dy,
        "scroll_x": after.get("x", 0),
        "scroll_y": after.get("y", 0),
        "humanized": use_human,
        "input_mode": decision.mode,
        "input_mode_reason": decision.reason,
        "wheel_ticks": ticks,
    }


def require_origin_op(sid: str, expected_origin: str):
    if expected_origin and (yield eval_isolated(sid, "location.origin")) != expected_origin:
        raise CDPError("CREDENTIAL_ORIGIN_CHANGED", "页面已跳转，已停止填入。请检查当前网站。", 409)


def press_key_op(key: str, *, target_id: str = "", humanize_input: bool | str | None = True,
                 speed: float = 1.0, expected_origin: str = ""):
    sid, target = yield attach_page(target_id, activate=True)
    decision = resolve_target_input_mode(target, humanize_input)
    use_human = decision.humanized
    yield watch_input_dialogs(sid)
    yield from require_origin_op(sid, expected_origin)
    yield from dispatch_key_op(sid, key, humanized=use_human, speed=speed)
    return {
        "target_id": target["target_id"],
        "pressed": key,
        "humanized": use_human,
        "input_mode": decision.mode,
        "input_mode_reason": decision.reason,
    }
