"""Sans-I/O protocol driver shared by both sync ``cdp.py`` and asyncio ``cdp_async.py``.

Every high-level CDP operation yields lightweight effect descriptors (session RPC calls,
frame-control sub-generators, sleeps, deadline updates, raw event reads). Both transports
drive the exact same protocol logic without duplicating anti-detection or input code.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from dataclasses import dataclass
import time
from typing import Any

from .. import frame_controls
from ..cdp_common import AUTOMATION_ACTIVITY_OPS, _emit_activity


@dataclass(frozen=True)
class _SessionOp:
    method: str
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] | None = None


@dataclass(frozen=True)
class _Sleep:
    seconds: float


@dataclass(frozen=True)
class _FrameOp:
    steps: Generator[Any, Any, Any]


@dataclass(frozen=True)
class _SetDeadline:
    deadline: float | None


@dataclass(frozen=True)
class _RecvEvent:
    timeout: float | None = None


@dataclass(frozen=True)
class _ProfileDir:
    pass


def op(method: str, *args: Any, **kwargs: Any) -> _SessionOp:
    return _SessionOp(method, args, kwargs or None)


def call(method: str, params: dict[str, Any] | None = None, *, session_id: str | None = None) -> _SessionOp:
    return _SessionOp("call", (method, params), {"session_id": session_id} if session_id is not None else None)


def send_async(method: str, params: dict[str, Any] | None = None, *, session_id: str | None = None) -> _SessionOp:
    return _SessionOp("send_async", (method, params), {"session_id": session_id} if session_id is not None else None)


def eval_isolated(
    session_id: str,
    expression: str,
    *,
    await_promise: bool = True,
    user_gesture: bool = False,
) -> _SessionOp:
    kw: dict[str, Any] = {}
    if not await_promise:
        kw["await_promise"] = False
    if user_gesture:
        kw["user_gesture"] = True
    return _SessionOp("eval_isolated", (session_id, expression), kw or None)


def eval_main(
    session_id: str,
    expression: str,
    *,
    await_promise: bool = True,
    user_gesture: bool = False,
) -> _SessionOp:
    kw: dict[str, Any] = {}
    if not await_promise:
        kw["await_promise"] = False
    if user_gesture:
        kw["user_gesture"] = True
    return _SessionOp("eval_main", (session_id, expression), kw or None)


def attach_page(target_id: str = "", *, activate: bool = False) -> _SessionOp:
    return _SessionOp("attach_page", (target_id,), {"activate": True} if activate else None)


def resolve_page_target(target_id: str = "", *, create_if_empty: bool = True) -> _SessionOp:
    return _SessionOp("resolve_page_target", (target_id,), {"create_if_empty": False} if not create_if_empty else None)


def page_targets() -> _SessionOp:
    return _SessionOp("page_targets")


def watch_input_dialogs(session_id: str, mode: str | None = None, prompt_text: str = "") -> _SessionOp:
    return _SessionOp("watch_input_dialogs", (session_id, mode, prompt_text))


def frame_op(steps: Generator[Any, Any, Any]) -> _FrameOp:
    return _FrameOp(steps)


def sleep(seconds: float) -> _Sleep:
    return _Sleep(seconds)


def set_deadline(deadline: float | None) -> _SetDeadline:
    return _SetDeadline(deadline)


def recv_event(timeout: float | None = None) -> _RecvEvent:
    return _RecvEvent(timeout)


def profile_dir() -> _ProfileDir:
    return _ProfileDir()


def _start_activity(session: Any, steps: Generator[Any, Any, Any]) -> tuple[Any, str, float] | None:
    op_name = getattr(steps, "__name__", "")
    if op_name not in AUTOMATION_ACTIVITY_OPS:
        return None
    pdir = getattr(session, "profile_dir", None)
    if not pdir:
        return None
    _emit_activity(pdir, op_name)
    return (pdir, op_name, time.monotonic())


def _finish_activity(token: tuple[Any, str, float] | None) -> None:
    if token is None:
        return
    pdir, op_name, started = token
    if (time.monotonic() - started) >= 0.5:
        _emit_activity(pdir, op_name)


def run_sync(session: Any, steps: Generator[Any, Any, Any]) -> Any:
    """Execute a Sans-I/O CDP operation generator against a sync ``CDPBrowserSession``."""
    act = _start_activity(session, steps)
    response: Any = None
    error: BaseException | None = None
    try:
        while True:
            try:
                effect = steps.throw(error) if error is not None else steps.send(response)
            except StopIteration as done:
                return done.value
            error = None
            response = None
            try:
                if isinstance(effect, _SessionOp):
                    fn = getattr(session, effect.method)
                    response = fn(*effect.args, **(effect.kwargs or {}))
                elif isinstance(effect, _Sleep):
                    if effect.seconds > 0:
                        time.sleep(effect.seconds)
                elif isinstance(effect, _FrameOp):
                    response = frame_controls.run(session, effect.steps)
                elif isinstance(effect, _SetDeadline):
                    if getattr(session, "_ws", None) is not None:
                        session._ws.read_deadline = effect.deadline
                elif isinstance(effect, _RecvEvent):
                    response = session.recv_event(effect.timeout)
                elif isinstance(effect, _ProfileDir):
                    response = session.profile_dir
                else:
                    raise TypeError(f"Unsupported CDP effect: {effect!r}")
            except BaseException as exc:
                error = exc
    finally:
        _finish_activity(act)


async def run_async(session: Any, steps: Generator[Any, Any, Any]) -> Any:
    """Execute a Sans-I/O CDP operation generator against an ``AsyncCDPBrowserSession``."""
    act = _start_activity(session, steps)
    response: Any = None
    error: BaseException | None = None
    try:
        while True:
            try:
                effect = steps.throw(error) if error is not None else steps.send(response)
            except StopIteration as done:
                return done.value
            error = None
            response = None
            try:
                if isinstance(effect, _SessionOp):
                    fn = getattr(session, effect.method)
                    response = await fn(*effect.args, **(effect.kwargs or {}))
                elif isinstance(effect, _Sleep):
                    if effect.seconds > 0:
                        await asyncio.sleep(effect.seconds)
                elif isinstance(effect, _FrameOp):
                    response = await frame_controls.run_async(session, effect.steps)
                elif isinstance(effect, _SetDeadline):
                    if getattr(session, "_ws", None) is not None:
                        session._ws.read_deadline = effect.deadline
                elif isinstance(effect, _RecvEvent):
                    response = await session.recv_event(effect.timeout)
                elif isinstance(effect, _ProfileDir):
                    response = session.profile_dir
                else:
                    raise TypeError(f"Unsupported CDP effect: {effect!r}")
            except BaseException as exc:
                error = exc
    finally:
        _finish_activity(act)
