"""Stealth loopback CDP client for running Moltskin Chromium sessions.

Connects strictly to 127.0.0.1 via the profile's DevToolsActivePort file.
Never enables Runtime.enable, Debugger.enable, or Console.enable, avoiding
all console/getter/executionContextCreated automation detection vectors.
DOM inspection runs inside a dedicated isolated world via Page.createIsolatedWorld,
and user actions dispatch trusted browser-level Input events (event.isTrusted === true).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import time
from typing import Any

from . import cdp_ops

from .cdp_common import (  # noqa: F401
    _InputDialogs,
    _KEY_DEFS,
    _SNAPSHOT_JS,
    _WS_GUID,
    CDPError,
    _button_mask,
    _emit_activity,
    _emit_cursor,
    _find_element_iife,
    _locate_selector_js,
    _mask_ws_payload,
    _navigation_attempt,
    _read_input_state_js,
    _select_option_js,
    _set_value_fallback_js,
    _settle_after_input_js,
    normalize_snapshot_fields,
    register_activity_listener,
    register_cursor_listener,
)

def read_devtools_endpoint(profile_dir: str | Path, timeout: float = 5.0) -> tuple[int, str]:
    """Read (port, ws_path) from <profile_dir>/DevToolsActivePort."""
    port_file = Path(profile_dir) / "DevToolsActivePort"
    deadline = time.monotonic() + max(0.05, timeout)
    while True:
        if port_file.is_file() and not port_file.is_symlink():
            try:
                lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
            if len(lines) >= 2 and lines[0].strip().isdigit():
                port = int(lines[0].strip())
                ws_path = lines[1].strip()
                if 1 <= port <= 65535 and ws_path.startswith("/"):
                    return port, ws_path
        if time.monotonic() >= deadline:
            raise CDPError(
                "CDP_UNAVAILABLE",
                "当前环境未开启或尚未就绪本地调试通道，请确认此 Chromium 环境正在运行",
                409,
            )
        time.sleep(0.05)


class _LoopbackWebSocket:
    """Minimal RFC 6455 WebSocket client bound strictly to 127.0.0.1."""

    def __init__(self, port: int, path: str, timeout: float = 30.0):
        self._sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock.settimeout(timeout)
        self.read_deadline: float | None = None
        self._buf = bytearray()
        self._fragments = bytearray()
        self._handshake(port, path)

    def _handshake(self, port: int, path: str) -> None:
        raw_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {raw_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("latin-1"))
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(16384)
            if not chunk:
                self.close()
                raise CDPError("CDP_HANDSHAKE_FAILED", "本地调试端口握手中断", 502)
            self._buf.extend(chunk)
            if len(self._buf) > 65536:
                self.close()
                raise CDPError("CDP_HANDSHAKE_FAILED", "本地调试端口响应异常", 502)
        idx = self._buf.index(b"\r\n\r\n")
        head = bytes(self._buf[:idx]).decode("latin-1")
        del self._buf[: idx + 4]
        lines = head.split("\r\n")
        if not lines or " 101 " not in lines[0]:
            self.close()
            raise CDPError("CDP_HANDSHAKE_FAILED", f"本地调试端口拒绝连接：{lines[0]}", 502)
        expected_accept = base64.b64encode(
            hashlib.sha1((raw_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        if headers.get("sec-websocket-accept") != expected_accept:
            self.close()
            raise CDPError("CDP_HANDSHAKE_FAILED", "WebSocket 握手校验失败", 502)

    def _try_pop_frame(self) -> tuple[bool, int, bytes] | None:
        buf = self._buf
        buf_len = len(buf)
        if buf_len < 2:
            return None
        b0, b1 = buf[0], buf[1]
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        offset = 2
        if length == 126:
            if buf_len < offset + 2:
                return None
            length = struct.unpack("!H", buf[offset : offset + 2])[0]
            offset += 2
        elif length == 127:
            if buf_len < offset + 8:
                return None
            length = struct.unpack("!Q", buf[offset : offset + 8])[0]
            offset += 8
        mask_len = 4 if masked else 0
        frame_end = offset + mask_len + length
        if buf_len < frame_end:
            return None
        mask_key = bytes(buf[offset : offset + 4]) if masked else b""
        payload_start = offset + mask_len
        data = bytes(buf[payload_start:frame_end]) if length else b""
        del buf[:frame_end]
        if masked:
            data = _mask_ws_payload(data, mask_key)
        return fin, opcode, data

    def _fill_buf(self, *, timeout: float | None = None) -> None:
        prev_timeout = self._sock.gettimeout()
        eff_timeout = prev_timeout if timeout is None else max(0.05, float(timeout))
        if self.read_deadline is not None:
            remaining = self.read_deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError("CDP_TIMEOUT", "等待浏览器调试响应超时", 504)
            eff_timeout = remaining if eff_timeout is None else min(eff_timeout, remaining)
        try:
            self._sock.settimeout(eff_timeout)
            chunk = self._sock.recv(65536)
        except TimeoutError as exc:
            raise CDPError("CDP_TIMEOUT", "等待浏览器调试响应超时", 504) from exc
        except OSError as exc:
            raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409) from exc
        finally:
            try:
                self._sock.settimeout(prev_timeout)
            except OSError:
                pass
        if not chunk:
            raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409)
        self._buf.extend(chunk)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask_key = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = _mask_ws_payload(payload, mask_key)
        self._sock.sendall(bytes(header) + masked)

    def send_json(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_frame(0x1, raw)

    def recv_json(self, *, timeout: float | None = None) -> dict[str, Any]:
        call_deadline = (time.monotonic() + max(0.05, float(timeout))) if timeout is not None else None
        while True:
            frame = self._try_pop_frame()
            if frame is None:
                step_timeout: float | None = None
                if call_deadline is not None:
                    step_timeout = call_deadline - time.monotonic()
                    if step_timeout <= 0:
                        raise CDPError("CDP_TIMEOUT", "等待浏览器调试响应超时", 504)
                self._fill_buf(timeout=step_timeout)
                continue
            fin, opcode, data = frame
            if opcode == 0x8:  # Close
                raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409)
            if opcode == 0x9:  # Ping -> Pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in (0x0, 0x1, 0x2):
                self._fragments.extend(data)
                if fin:
                    raw = bytes(self._fragments)
                    self._fragments.clear()
                    return json.loads(raw.decode("utf-8"))

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


class CDPBrowserSession:
    """Short-lived synchronous CDP session against a local Chromium profile."""

    def __init__(
        self,
        profile_dir: str | Path,
        timeout: float = 30.0,
        *,
        endpoint_timeout: float | None = None,
    ):
        self.profile_dir = Path(profile_dir)
        self.timeout = timeout
        ep_timeout = min(timeout, 5.0) if endpoint_timeout is None else endpoint_timeout
        port, ws_path = read_devtools_endpoint(self.profile_dir, timeout=ep_timeout)
        try:
            self._ws = _LoopbackWebSocket(port, ws_path, timeout=timeout)
        except OSError as exc:
            raise CDPError("CDP_CONNECT_FAILED", f"无法连接本地浏览器调试端口：{exc}", 409) from exc
        self._next_id = 0
        self._dialogs: _InputDialogs | None = None

    def __enter__(self) -> "CDPBrowserSession":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def close(self) -> None:
        self._ws.close()

    def recv_event(self, timeout: float | None = None) -> dict[str, Any] | None:
        if timeout is None:
            return self._ws.recv_json()
        try:
            return self._ws.recv_json(timeout=max(0.05, float(timeout)))
        except socket.timeout:
            return None
        except CDPError as exc:
            if exc.code == "CDP_TIMEOUT":
                return None
            raise

    def send_async(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> int:
        """Queue a CDP command in FIFO order without blocking on per-frame compositor ACK."""
        if method in ("Runtime.enable", "Debugger.enable", "Console.enable"):
            raise CDPError("CDP_FORBIDDEN_METHOD", f"反检测安全策略禁止调用 {method}", 422)
        self._next_id += 1
        call_id = self._next_id
        msg: dict[str, Any] = {"id": call_id, "method": method}
        if params:
            msg["params"] = params
        if session_id:
            msg["sessionId"] = session_id
        self._ws.send_json(msg)
        return call_id

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        call_id = self.send_async(method, params, session_id=session_id)
        while True:
            try:
                incoming = self._ws.recv_json()
            except (OSError, CDPError) as exc:
                if self._dialogs is not None and self._dialogs.recovery_deadline is not None:
                    raise self._dialogs.unexpected_error() from exc
                raise
            if self._dialogs is not None:
                reply = self._dialogs.reply_for(incoming)
                if reply is not None:
                    try:
                        reply_id = self.send_async(
                            "Page.handleJavaScriptDialog", reply, session_id=self._dialogs.session_id,
                        )
                    except (OSError, CDPError) as exc:
                        if self._dialogs.mode not in ("accept", "dismiss"):
                            raise self._dialogs.unexpected_error() from exc
                        raise
                    deadline = self._dialogs.track_reply(reply_id)
                    if deadline is not None:
                        self._ws.read_deadline = min(self._ws.read_deadline or deadline, deadline)
                    continue
                if self._dialogs.consume_recovery(incoming, call_id):
                    continue
            if incoming.get("id") != call_id:
                continue
            if "error" in incoming:
                err = incoming["error"] or {}
                raise CDPError(
                    "CDP_COMMAND_ERROR",
                    f"{method} 调用失败：{err.get('message', err)}",
                    422,
                )
            return incoming.get("result") or {}

    def watch_input_dialogs(
        self, session_id: str, mode: str | None = None, prompt_text: str = "",
    ) -> _InputDialogs:
        # This domain subscription is released with the action's target session.
        self._dialogs = _InputDialogs(session_id, mode, prompt_text)
        self.call("Page.enable", session_id=session_id)
        return self._dialogs

    def page_targets(self) -> list[dict[str, Any]]:
        infos = self.call("Target.getTargets").get("targetInfos") or []
        pages = []
        for info in infos:
            if info.get("type") != "page":
                continue
            url = str(info.get("url") or "")
            if url.startswith("devtools://") or url.startswith("chrome-extension://"):
                continue
            pages.append(
                {
                    "target_id": info["targetId"],
                    "title": info.get("title") or "",
                    "url": url,
                    "attached": bool(info.get("attached")),
                }
            )
        return pages

    def resolve_page_target(self, target_id: str = "", *, create_if_empty: bool = True) -> dict[str, Any]:
        pages = self.page_targets()
        if target_id:
            for p in pages:
                if p["target_id"] == target_id:
                    return p
            raise CDPError("TARGET_NOT_FOUND", f"未找到标签页 {target_id}", 404)
        if pages:
            # Prefer a non-workbench, non-internal user page if available; otherwise return the first tab.
            for p in pages:
                if (
                    "/workbench/" not in p["url"]
                    and p["url"] != "about:blank"
                    and not p["url"].startswith("chrome://")
                ):
                    return p
            return pages[0]
        if not create_if_empty:
            raise CDPError("NO_PAGE_TARGET", "当前浏览器窗口没有打开的网页标签页", 404)
        created = self.call("Target.createTarget", {"url": "about:blank"})
        new_id = created["targetId"]
        return {"target_id": new_id, "title": "", "url": "about:blank", "attached": False}

    def attach_page(self, target_id: str = "", *, activate: bool = False) -> tuple[str, dict[str, Any]]:
        target = self.resolve_page_target(target_id)
        attached = self.call(
            "Target.attachToTarget",
            {"targetId": target["target_id"], "flatten": True},
        )
        sid = attached["sessionId"]
        if activate:
            # Emulate Blink focus without Target.activateTarget, which invokes
            # BrowserWindowCocoa::Activate() on macOS and steals OS foreground focus / un-hides
            # the external Chromium window on every click, scroll, keypress, or navigation.
            try:
                self.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, session_id=sid)
            except Exception:
                pass
        return sid, target

    def eval_isolated(
        self,
        session_id: str,
        expression: str,
        *,
        await_promise: bool = True,
        user_gesture: bool = False,
    ) -> Any:
        tree = self.call("Page.getFrameTree", session_id=session_id)
        frame_id = tree["frameTree"]["frame"]["id"]
        world = self.call(
            "Page.createIsolatedWorld",
            {
                "frameId": frame_id,
                "worldName": "moltskin_isolated",
                "grantUniveralAccess": True,
            },
            session_id=session_id,
        )
        ctx_id = world["executionContextId"]
        return self._evaluate_in_context(
            session_id,
            expression,
            context_id=ctx_id,
            await_promise=await_promise,
            user_gesture=user_gesture,
        )

    def eval_main(
        self,
        session_id: str,
        expression: str,
        *,
        await_promise: bool = True,
        user_gesture: bool = False,
    ) -> Any:
        # Runtime.evaluate without contextId uses Blink's ensureDefaultContextInGroup
        # directly WITHOUT requiring Runtime.enable!
        return self._evaluate_in_context(
            session_id,
            expression,
            context_id=None,
            await_promise=await_promise,
            user_gesture=user_gesture,
        )

    def _evaluate_in_context(
        self,
        session_id: str,
        expression: str,
        *,
        context_id: int | None,
        await_promise: bool,
        user_gesture: bool = False,
    ) -> Any:
        # Keep userGesture=False by default so read-only navigation/snapshot/eval polls
        # never forge transient user activation (which bypasses popup blocking and trips
        # bot detectors such as rebrowser's popupBlocking check).
        params: dict[str, Any] = {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
            "userGesture": user_gesture,
        }
        if context_id is not None:
            params["contextId"] = context_id
        res = self.call("Runtime.evaluate", params, session_id=session_id)
        if "exceptionDetails" in res:
            details = res["exceptionDetails"] or {}
            exc_obj = details.get("exception") or {}
            desc = exc_obj.get("description") or details.get("text") or "JS 执行异常"
            raise CDPError("EVALUATE_ERROR", str(desc), 422)
        remote = res.get("result") or {}
        if remote.get("subtype") == "null":
            return None
        if "value" in remote:
            return remote["value"]
        if remote.get("type") == "undefined":
            return None
        return remote.get("description")


def list_pages(profile_dir: str | Path, *, timeout: float = 30.0) -> list[dict[str, Any]]:
    with CDPBrowserSession(profile_dir, timeout=timeout) as session:
        return cdp_ops.run_sync(session, cdp_ops.list_pages_op())


def new_page(profile_dir: str | Path, url: str = "about:blank", *, background: bool = False) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(session, cdp_ops.new_page_op(url=url, background=background))


def close_page(profile_dir: str | Path, target_id: str) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(session, cdp_ops.close_page_op(target_id))


def activate_page(profile_dir: str | Path, target_id: str = "") -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(session, cdp_ops.activate_page_op(target_id=target_id))


def navigate(
    profile_dir: str | Path,
    url: str,
    *,
    target_id: str = "",
    wait_until: str = "load",
    timeout: float = 30.0,
) -> dict[str, Any]:
    if not isinstance(url, str) or not url.strip():
        raise CDPError("INVALID_URL", "导航地址不能为空", 422)
    if wait_until not in ("none", "domcontentloaded", "load"):
        raise CDPError("INVALID_WAIT_UNTIL", "wait_until 须为 none、domcontentloaded 或 load", 422)
    with CDPBrowserSession(profile_dir, timeout=timeout) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.navigate_op(profile_dir, url.strip(), target_id=target_id, wait_until=wait_until, timeout=timeout),
        )


def snapshot(
    profile_dir: str | Path,
    *,
    target_id: str = "",
    max_elements: int = 120,
    include_text: bool = True,
    text_offset: int = 0,
    requested_fields: list[str] | None = None,
    scope: str = "all",
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.snapshot_op(
                target_id=target_id,
                max_elements=max_elements,
                include_text=include_text,
                text_offset=text_offset,
                requested_fields=requested_fields,
                scope=scope,
            ),
        )


def click(
    profile_dir: str | Path,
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
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.click_op(
                selector,
                x=x,
                y=y,
                target_id=target_id,
                button=button,
                click_count=click_count,
                humanize_input=humanize_input,
                speed=speed,
                dialog=dialog,
                prompt_text=prompt_text,
            ),
        )


def fill(
    profile_dir: str | Path,
    selector: str,
    value: str,
    *,
    target_id: str = "",
    expected_origin: str = "",
    clear: bool = True,
    submit: bool = False,
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    if not selector:
        raise CDPError("MISSING_SELECTOR", "fill 需要提供 selector", 422)
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.fill_op(
                selector,
                value,
                target_id=target_id,
                expected_origin=expected_origin,
                clear=clear,
                submit=submit,
                humanize_input=humanize_input,
                speed=speed,
            ),
        )


def move_mouse(
    profile_dir: str | Path,
    x: float,
    y: float,
    *,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.move_mouse_op(x, y, target_id=target_id, humanize_input=humanize_input, speed=speed),
        )


def hover(
    profile_dir: str | Path,
    selector: str | None = None,
    *,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.hover_op(
                selector, x=x, y=y, target_id=target_id, humanize_input=humanize_input, speed=speed
            ),
        )


def drag(
    profile_dir: str | Path,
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
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.drag_op(
                source_selector=source_selector,
                target_selector=target_selector,
                source_x=source_x,
                source_y=source_y,
                target_x=target_x,
                target_y=target_y,
                target_id=target_id,
                humanize_input=humanize_input,
                speed=speed,
            ),
        )


def scroll(
    profile_dir: str | Path,
    *,
    delta_x: float = 0.0,
    delta_y: float = 600.0,
    selector: str | None = None,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.scroll_op(
                delta_x=delta_x,
                delta_y=delta_y,
                selector=selector,
                x=x,
                y=y,
                target_id=target_id,
                humanize_input=humanize_input,
                speed=speed,
            ),
        )


def wait_for(
    profile_dir: str | Path,
    *,
    selector: str = "",
    text: str = "",
    url_contains: str = "",
    state: str = "visible",
    timeout: float = 15.0,
    target_id: str = "",
) -> dict[str, Any]:
    if state not in ("visible", "attached", "hidden"):
        raise CDPError("INVALID_STATE", "state 须为 visible、attached 或 hidden", 422)
    if not (selector or "").strip() and not (text or "").strip() and not (url_contains or "").strip():
        raise CDPError("MISSING_CONDITION", "wait_for 需提供 selector、text 或 url_contains 至少一项", 422)
    wait_sec = max(0.1, min(float(timeout), 120.0))
    with CDPBrowserSession(profile_dir, timeout=max(wait_sec + 5.0, 15.0)) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.wait_for_op(
                selector=selector,
                text=text,
                url_contains=url_contains,
                state=state,
                timeout=wait_sec,
                target_id=target_id,
            ),
        )


def wait_settle(
    profile_dir: str | Path,
    *,
    target_id: str = "",
    max_ms: int = 50,
    combobox_selector: str = "",
) -> bool:
    """Best-effort short rAF settle (capped at max_ms; waits for visible combobox options when given)."""
    port_file = Path(profile_dir) / "DevToolsActivePort"
    if not port_file.is_file() or port_file.is_symlink():
        return False
    cap = max(10, min(int(max_ms), 500))
    js = _settle_after_input_js(max_ms=cap, combobox_selector=combobox_selector)
    try:
        with CDPBrowserSession(profile_dir, timeout=max(0.5, cap / 1000.0 + 0.35)) as session:
            sid, _ = session.attach_page(target_id, activate=False)
            session.eval_isolated(sid, js, await_promise=True)
        return True
    except Exception:  # noqa: BLE001 - navigation or transient close ends the wait cleanly
        return False


def navigate_history(
    profile_dir: str | Path,
    action: str = "back",
    *,
    target_id: str = "",
    timeout: float = 15.0,
) -> dict[str, Any]:
    act = (action or "").strip().lower()
    if act not in ("back", "forward", "reload"):
        raise CDPError("INVALID_HISTORY_ACTION", "action 须为 back、forward 或 reload", 422)
    with CDPBrowserSession(profile_dir, timeout=timeout) as session:
        return cdp_ops.run_sync(session, cdp_ops.navigate_history_op(act, target_id=target_id, timeout=timeout))


def press_key(
    profile_dir: str | Path,
    key: str,
    *,
    target_id: str = "",
    expected_origin: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.press_key_op(key, target_id=target_id, expected_origin=expected_origin, humanize_input=humanize_input, speed=speed),
        )


def handle_dialog(
    profile_dir: str | Path,
    *,
    accept: bool = True,
    prompt_text: str = "",
    target_id: str = "",
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.handle_dialog_op(accept=accept, prompt_text=prompt_text, target_id=target_id),
        )


def set_download_dir(
    profile_dir: str | Path,
    download_dir: str | Path,
    *,
    behavior: str = "allow",
) -> dict[str, Any]:
    beh = (behavior or "allow").strip()
    if beh not in ("allow", "deny", "default", "allowAndName"):
        raise CDPError("INVALID_BEHAVIOR", "behavior 须为 allow / deny / default / allowAndName", 422)
    resolved = Path(download_dir).expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(session, cdp_ops.set_download_dir_op(resolved, behavior=beh))


def download_click(
    profile_dir: str | Path,
    selector: str | None = None,
    *,
    download_dir: str | Path,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
    timeout: float = 30.0,
) -> dict[str, Any]:
    dl_dir = Path(download_dir).expanduser().resolve()
    dl_dir.mkdir(parents=True, exist_ok=True)
    wait_sec = max(1.0, min(float(timeout), 180.0))
    before = {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in dl_dir.iterdir() if p.is_file()}
    with CDPBrowserSession(profile_dir, timeout=max(wait_sec + 5.0, 15.0)) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.download_click_op(
                selector,
                dl_dir=dl_dir,
                before=before,
                x=x,
                y=y,
                target_id=target_id,
                humanize_input=humanize_input,
                speed=speed,
                wait_sec=wait_sec,
            ),
        )


def raw_cdp(
    profile_dir: str | Path,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    target_id: str = "",
    browser_level: bool = False,
) -> dict[str, Any]:
    meth = (method or "").strip()
    if not meth:
        raise CDPError("INVALID_METHOD", "CDP method 不能为空", 422)
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session, cdp_ops.raw_cdp_op(meth, params, target_id=target_id, browser_level=browser_level)
        )


def evaluate(
    profile_dir: str | Path,
    expression: str,
    *,
    target_id: str = "",
    isolated: bool = False,
    await_promise: bool = True,
) -> dict[str, Any]:
    if not isinstance(expression, str) or not expression.strip():
        raise CDPError("EMPTY_EXPRESSION", "JS 表达式不能为空", 422)
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.evaluate_op(expression, target_id=target_id, isolated=isolated, await_promise=await_promise),
        )


def set_file_input(
    profile_dir: str | Path,
    files: list[str | Path],
    *,
    selector: str = "input[type='file']",
    target_id: str = "",
) -> dict[str, Any]:
    if not files:
        raise CDPError("EMPTY_FILES", "请至少提供 1 个本地素材文件", 422)
    clean_paths: list[str] = []
    has_video = False
    for raw in files:
        p = Path(raw).expanduser().resolve()
        if not p.is_file():
            raise CDPError("FILE_NOT_FOUND", f"本地素材文件不存在：{raw}", 404)
        if p.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v", ".avi", ".mkv"}:
            has_video = True
        clean_paths.append(str(p))
    with CDPBrowserSession(profile_dir) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.set_file_input_op(clean_paths, has_video=has_video, selector=selector, target_id=target_id),
        )


def screenshot(
    profile_dir: str | Path,
    *,
    target_id: str = "",
    full_page: bool = False,
    image_format: str = "png",
    timeout: float = 5.0,
) -> dict[str, Any]:
    with CDPBrowserSession(profile_dir, timeout=max(0.5, float(timeout))) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.screenshot_op(target_id=target_id, full_page=full_page, image_format=image_format),
        )


def capture_network_json(
    profile_dir: str | Path,
    url: str,
    url_patterns: list[str] | tuple[str, ...],
    *,
    target_id: str = "",
    timeout: float = 8.0,
    min_captures: int = 1,
    max_captures: int = 6,
    settle_seconds: float = 0.35,
) -> dict[str, Any]:
    clean_url = (url or "").strip()
    if not clean_url:
        raise CDPError("INVALID_URL", "导航地址不能为空", 422)
    pats = [str(p).strip() for p in (url_patterns or []) if str(p).strip()]
    if not pats:
        raise CDPError("INVALID_PATTERNS", "url_patterns 不能为空", 422)
    wait_sec = max(1.0, min(float(timeout), 30.0))
    min_c = max(1, int(min_captures))
    max_c = max(min_c, min(int(max_captures), 20))
    settle = max(0.0, min(float(settle_seconds), 2.0))
    with CDPBrowserSession(profile_dir, timeout=max(wait_sec + 4.0, 10.0)) as session:
        return cdp_ops.run_sync(
            session,
            cdp_ops.capture_network_json_op(
                clean_url, pats, target_id=target_id, wait_sec=wait_sec, min_c=min_c, max_c=max_c, settle=settle
            ),
        )


def count_open_pages(profile_dir: str | Path, timeout: float = 1.2) -> int | None:
    """Count open top-level page targets without enabling Runtime or attaching to pages.

    Returns ``None`` if the browser DevTools endpoint is not yet ready or temporarily
    unreachable so callers never mistake startup/transient errors for a closed window.
    """
    try:
        read_devtools_endpoint(profile_dir, timeout=min(0.15, timeout))
        with CDPBrowserSession(profile_dir, timeout=timeout) as session:
            infos = session.call("Target.getTargets").get("targetInfos") or []
    except (CDPError, OSError):
        return None
    count = 0
    for info in infos:
        if info.get("type") != "page":
            continue
        url = str(info.get("url") or "")
        if url.startswith("chrome://") and ".top-chrome" in url:
            continue
        count += 1
    return count


def close_browser(
    profile_dir: str | Path,
    timeout: float = 5.0,
    *,
    endpoint_timeout: float | None = None,
) -> bool:
    """Ask the browser to exit through CDP.

    Headless Chromium has no window that could receive WM_CLOSE, so CDP
    ``Browser.close`` is the only graceful shutdown path there. It also flushes
    Cookies and LocalStorage for windowed profiles.
    """
    try:
        with CDPBrowserSession(profile_dir, timeout=timeout, endpoint_timeout=endpoint_timeout) as session:
            session.send_async("Browser.close")
            try:
                session._ws.recv_json()
            except (CDPError, OSError):
                # The browser usually closes the socket without a reply.
                pass
        return True
    except (CDPError, OSError):
        return False


def minimize_browser_window(profile_dir: str | Path) -> bool:
    """Minimize external Chromium OS window so background Agent work never covers Moltskin."""
    try:
        with CDPBrowserSession(profile_dir, timeout=4.0) as sess:
            deadline = time.monotonic() + 2.5
            target: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                pages = sess.page_targets()
                if pages:
                    target = pages[0]
                    break
                time.sleep(0.06)
            if not target:
                return False
            win = sess.call("Browser.getWindowForTarget", {"targetId": target["target_id"]})
            sess.call(
                "Browser.setWindowBounds",
                {"windowId": win["windowId"], "bounds": {"windowState": "minimized"}},
            )
            return True
    except Exception:
        return False


def export_live_cookies(
    profile_dir: str | Path,
    *,
    timeout: float = 5.0,
    endpoint_timeout: float | None = None,
) -> list[dict[str, Any]]:
    """Read all decrypted cookies from the running Chromium instance via Storage.getCookies."""
    with CDPBrowserSession(profile_dir, timeout=timeout, endpoint_timeout=endpoint_timeout) as cdp:
        raw_cookies = cdp.call("Storage.getCookies").get("cookies")
    if not isinstance(raw_cookies, list):
        raise CDPError("INCOMPLETE_SNAPSHOT", "浏览器未返回完整的 Cookie 列表", 409)
    result: list[dict[str, Any]] = []
    for c in raw_cookies:
        if not isinstance(c, dict) or not all(k in c for k in ("name", "value", "domain")):
            raise CDPError("INCOMPLETE_SNAPSHOT", "浏览器返回的 Cookie 结构不完整", 409)
        if c.get("partitionKey") is not None or c.get("partitionKeyOpaque"):
            # Skip third-party CHIPS partitioned cookies (e.g. Cloudflare/Stripe/YouTube embeds)
            # so modern websites never block panel close, team sync, or full backups.
            continue
        same_site = str(c.get("sameSite") or "unspecified").lower()
        same_site = {"none": "no_restriction", "lax": "lax", "strict": "strict"}.get(
            same_site, "unspecified"
        )
        expires = float(c.get("expires") or -1)
        if c.get("session") or expires <= 0:
            expires = -1
        result.append(
            {
                "name": c["name"],
                "value": c["value"],
                "domain": c["domain"],
                "path": c.get("path") or "/",
                "expires": expires,
                "secure": bool(c.get("secure")),
                "httpOnly": bool(c.get("httpOnly")),
                "sameSite": same_site,
            }
        )
    return result


def _to_cdp_cookie_param(c: dict[str, Any]) -> dict[str, Any]:
    """Convert a normalized Moltskin cookie dict into a CDP CookieParam."""
    cdp_same_site = {
        "no_restriction": "None",
        "none": "None",
        "lax": "Lax",
        "strict": "Strict",
    }
    name = str(c["name"])
    domain = str(c["domain"])
    path = str(c.get("path") or "/")
    secure = bool(c.get("secure"))
    entry: dict[str, Any] = {
        "name": name,
        "value": c.get("value", ""),
        "path": path,
        "secure": secure,
        "httpOnly": bool(c.get("httpOnly")),
    }
    # CDP requires host-only __Host- cookies to be scoped via `url` (without `domain`).
    # Keep invalid __Host- cookies (missing Secure, leading dot, or non-"/" path) un-mutated
    # so Chromium rejects them strictly and the caller retains them in pending with diagnostics.
    if name.startswith("__Host-") and secure and path == "/" and domain and not domain.startswith("."):
        entry["url"] = f"https://{domain}/"
    elif name.startswith("__Secure-") and secure and domain and not domain.startswith("."):
        entry["url"] = f"https://{domain}{path if path.startswith('/') else '/' + path}"
    else:
        entry["domain"] = domain
    ss = cdp_same_site.get(str(c.get("sameSite") or "").lower())
    if ss:
        entry["sameSite"] = ss
    exp = float(c.get("expires") or -1)
    if exp > 0:
        entry["expires"] = exp
    return entry


def apply_session_cookies_and_open(
    profile_dir: str | Path,
    cookies: list[dict[str, Any]],
    urls: list[str] | tuple[str, ...] = (),
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Inject pending imported cookies via Storage.setCookies before opening startup URLs.

    Returns ``{"applied": int, "failed": [{"cookie": dict, "reason": str}, ...]}`` so callers
    never clear cookies that Chromium rejected.
    """
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (c, _to_cdp_cookie_param(c)) for c in cookies
    ]
    applied = 0
    failed: list[dict[str, Any]] = []
    with CDPBrowserSession(profile_dir, timeout=timeout) as session:
        if pairs:
            params = [param for _, param in pairs]
            accepted: list[dict[str, Any]] = []
            try:
                session.call("Storage.setCookies", {"cookies": params})
                accepted = [orig for orig, _ in pairs]
            except CDPError as batch_exc:
                if len(pairs) == 1:
                    failed.append({"cookie": pairs[0][0], "reason": str(batch_exc) or "CDP rejected cookie"})
                else:
                    for orig, single in pairs:
                        try:
                            session.call("Storage.setCookies", {"cookies": [single]})
                            accepted.append(orig)
                        except CDPError as exc:
                            failed.append({"cookie": orig, "reason": str(exc) or "CDP rejected cookie"})
            if accepted:
                # Chromium's Storage.setCookies only throws CDPError on schema/field-parse errors
                # (e.g. invalid __Host- prefix); CookieMonster rejections such as SameSite=None
                # without Secure return `{}` and silently drop the cookie. Verify via readback
                # before opening startup URLs so silently dropped cookies are kept in pending too.
                after_resp = session.call("Storage.getCookies")
                raw_after = after_resp.get("cookies") if isinstance(after_resp, dict) else None
                if not isinstance(raw_after, list):
                    raise CDPError("INCOMPLETE_SNAPSHOT", "Cookie 注入后回读失败，未返回完整列表", 409)
                stored_values: dict[tuple[str, str, str], str] = {}
                for sc in raw_after:
                    if not isinstance(sc, dict) or not all(k in sc for k in ("name", "value", "domain")):
                        continue
                    if sc.get("partitionKey") is not None or sc.get("partitionKeyOpaque"):
                        continue
                    stored_values[
                        (str(sc["domain"]).lower(), str(sc.get("path") or "/"), str(sc["name"]))
                    ] = str(sc["value"])
                now_ts = time.time()
                # Deduplicate by (domain, path, name) keeping the last written entry.
                latest_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
                for orig in accepted:
                    key = (str(orig["domain"]).lower(), str(orig.get("path") or "/"), str(orig["name"]))
                    latest_by_key[key] = orig
                for key, orig in latest_by_key.items():
                    exp = float(orig.get("expires") or -1)
                    if 0 < exp <= now_ts:
                        # Already-expired cookies are legitimately discarded by Chromium.
                        continue
                    expected_val = str(orig.get("value", ""))
                    if stored_values.get(key) == expected_val:
                        applied += 1
                    else:
                        if not orig.get("secure") and str(orig.get("sameSite") or "").lower() in ("no_restriction", "none"):
                            reason = "Chromium rejected cookie silently: SameSite=None requires Secure"
                        else:
                            reason = "Chromium silently dropped cookie during Storage.setCookies (missing on readback)"
                        failed.append({"cookie": orig, "reason": reason})
        if urls:
            deadline = time.monotonic() + 3.0
            sid = None
            while time.monotonic() < deadline:
                try:
                    sid, _ = session.attach_page("")
                    break
                except CDPError:
                    time.sleep(0.05)
            if sid is not None:
                session.call("Page.navigate", {"url": urls[0]}, session_id=sid)
                for extra in urls[1:]:
                    session.call("Target.createTarget", {"url": extra, "background": True})
            else:
                for u in urls:
                    session.call("Target.createTarget", {"url": u, "background": True})
    return {"applied": applied, "failed": failed}

