"""Non-blocking asyncio loopback CDP client for high-concurrency multi-window control.

Mirrors the exact anti-detection protocol of ``cdp.py`` (strict 127.0.0.1 loopback,
no ``Runtime.enable`` / ``Debugger.enable`` / ``Console.enable``, isolated-world
DOM evaluation, trusted browser-level ``Input`` events) while replacing blocking
``socket`` I/O and ``time.sleep`` with ``asyncio.open_connection`` and
``asyncio.sleep``. This allows dozens of concurrent browser windows to execute
humanized mouse/keyboard trajectories, navigations, and ``wait_for`` loops on the
FastAPI event loop without consuming AnyIO worker threads.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import time
from typing import Any

from . import cdp as sync_cdp
from . import cdp_ops
from .cdp_common import (
    CDPError,
    _InputDialogs,
    _WS_GUID,
    _mask_ws_payload,
)


async def read_devtools_endpoint(profile_dir: str | Path, timeout: float = 5.0) -> tuple[int, str]:
    """Non-blocking version of ``cdp.read_devtools_endpoint``."""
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
        await asyncio.sleep(0.05)


class _AsyncLoopbackWebSocket:
    """Minimal asyncio RFC 6455 WebSocket client bound strictly to 127.0.0.1."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        timeout: float = 30.0,
    ):
        self._reader = reader
        self._writer = writer
        self._timeout = max(0.5, float(timeout))
        self.read_deadline: float | None = None
        self._buf = bytearray()
        self._fragments = bytearray()

    @classmethod
    async def connect(cls, port: int, path: str, timeout: float = 30.0) -> "_AsyncLoopbackWebSocket":
        t = max(0.5, float(timeout))
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port, limit=16 * 1024 * 1024),
                timeout=t,
            )
        except asyncio.TimeoutError as exc:
            raise CDPError("CDP_CONNECT_TIMEOUT", "连接本地浏览器调试端口超时", 504) from exc
        except OSError as exc:
            raise CDPError("CDP_CONNECT_FAILED", f"无法连接本地浏览器调试端口：{exc}", 409) from exc

        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        ws = cls(reader, writer, timeout=t)
        try:
            await ws._handshake(port, path)
        except Exception:
            await ws.close()
            raise
        return ws

    async def _handshake(self, port: int, path: str) -> None:
        raw_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {raw_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._writer.write(req.encode("latin-1"))
        await asyncio.wait_for(self._writer.drain(), timeout=self._timeout)
        try:
            raw_head = await asyncio.wait_for(self._reader.readuntil(b"\r\n\r\n"), timeout=self._timeout)
        except asyncio.TimeoutError as exc:
            raise CDPError("CDP_HANDSHAKE_TIMEOUT", "本地调试端口握手超时", 504) from exc
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError) as exc:
            raise CDPError("CDP_HANDSHAKE_FAILED", "本地调试端口握手中断", 502) from exc

        if len(raw_head) > 65536:
            raise CDPError("CDP_HANDSHAKE_FAILED", "本地调试端口响应异常", 502)
        head = raw_head[:-4].decode("latin-1")
        lines = head.split("\r\n")
        if not lines or " 101 " not in lines[0]:
            raise CDPError("CDP_HANDSHAKE_FAILED", f"本地调试端口拒绝连接：{lines[0] if lines else ''}", 502)
        expected_accept = base64.b64encode(
            hashlib.sha1((raw_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        if headers.get("sec-websocket-accept") != expected_accept:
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

    async def _fill_buf(self, *, timeout: float | None = None) -> None:
        eff_timeout = self._timeout if timeout is None else max(0.01, float(timeout))
        if self.read_deadline is not None:
            remaining = self.read_deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError("CDP_TIMEOUT", "等待浏览器调试响应超时", 504)
            eff_timeout = min(eff_timeout, remaining)
        try:
            chunk = await asyncio.wait_for(self._reader.read(65536), timeout=eff_timeout)
        except asyncio.TimeoutError as exc:
            raise CDPError("CDP_TIMEOUT", "等待浏览器调试响应超时", 504) from exc
        except OSError as exc:
            raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409) from exc
        if not chunk:
            raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409)
        self._buf.extend(chunk)

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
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
        try:
            self._writer.write(bytes(header) + masked)
            await asyncio.wait_for(self._writer.drain(), timeout=self._timeout)
        except asyncio.TimeoutError as exc:
            raise CDPError("CDP_TIMEOUT", "向浏览器发送调试指令超时", 504) from exc
        except OSError as exc:
            raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409) from exc

    async def send_json(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await self._send_frame(0x1, raw)

    async def recv_json(self, *, timeout: float | None = None) -> dict[str, Any]:
        call_deadline = (time.monotonic() + max(0.05, float(timeout))) if timeout is not None else None
        while True:
            frame = self._try_pop_frame()
            if frame is None:
                step_timeout: float | None = None
                if call_deadline is not None:
                    step_timeout = call_deadline - time.monotonic()
                    if step_timeout <= 0:
                        raise CDPError("CDP_TIMEOUT", "等待浏览器调试响应超时", 504)
                await self._fill_buf(timeout=step_timeout)
                continue
            fin, opcode, data = frame
            if opcode == 0x8:  # Close
                raise CDPError("CDP_CLOSED", "浏览器调试连接已关闭", 409)
            if opcode == 0x9:  # Ping -> Pong
                await self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in (0x0, 0x1, 0x2):
                self._fragments.extend(data)
                if fin:
                    raw = bytes(self._fragments)
                    self._fragments.clear()
                    return json.loads(raw.decode("utf-8"))

    async def close(self) -> None:
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except Exception:
            pass


class AsyncCDPBrowserSession:
    """Short-lived non-blocking asyncio CDP session against a local Chromium profile."""

    def __init__(self, profile_dir: str | Path, timeout: float = 30.0):
        self.profile_dir = Path(profile_dir)
        self.timeout = max(0.5, float(timeout))
        self._ws: _AsyncLoopbackWebSocket | None = None
        self._next_id = 0
        self._dialogs: _InputDialogs | None = None

    async def __aenter__(self) -> "AsyncCDPBrowserSession":
        port, ws_path = await read_devtools_endpoint(self.profile_dir, timeout=min(self.timeout, 5.0))
        self._ws = await _AsyncLoopbackWebSocket.connect(port, ws_path, timeout=self.timeout)
        return self

    async def __aexit__(self, *_args: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()
            self._ws = None

    async def recv_event(self, timeout: float | None = None) -> dict[str, Any] | None:
        assert self._ws is not None
        if timeout is None:
            return await self._ws.recv_json()
        try:
            return await self._ws.recv_json(timeout=max(0.05, float(timeout)))
        except asyncio.TimeoutError:
            return None
        except CDPError as exc:
            if exc.code == "CDP_TIMEOUT":
                return None
            raise

    async def send_async(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> int:
        if method in ("Runtime.enable", "Debugger.enable", "Console.enable"):
            raise CDPError("CDP_FORBIDDEN_METHOD", f"反检测安全策略禁止调用 {method}", 422)
        assert self._ws is not None
        self._next_id += 1
        call_id = self._next_id
        msg: dict[str, Any] = {"id": call_id, "method": method}
        if params:
            msg["params"] = params
        if session_id:
            msg["sessionId"] = session_id
        await self._ws.send_json(msg)
        return call_id

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        assert self._ws is not None
        call_id = await self.send_async(method, params, session_id=session_id)
        while True:
            try:
                incoming = await self._ws.recv_json()
            except (OSError, CDPError) as exc:
                if self._dialogs is not None and self._dialogs.recovery_deadline is not None:
                    raise self._dialogs.unexpected_error() from exc
                raise
            if self._dialogs is not None:
                reply = self._dialogs.reply_for(incoming)
                if reply is not None:
                    try:
                        reply_id = await self.send_async(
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

    async def watch_input_dialogs(
        self, session_id: str, mode: str | None = None, prompt_text: str = "",
    ) -> _InputDialogs:
        # This domain subscription is released with the action's target session.
        self._dialogs = _InputDialogs(session_id, mode, prompt_text)
        await self.call("Page.enable", session_id=session_id)
        return self._dialogs

    async def page_targets(self) -> list[dict[str, Any]]:
        infos = (await self.call("Target.getTargets")).get("targetInfos") or []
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

    async def resolve_page_target(self, target_id: str = "", *, create_if_empty: bool = True) -> dict[str, Any]:
        pages = await self.page_targets()
        if target_id:
            for p in pages:
                if p["target_id"] == target_id:
                    return p
            raise CDPError("TARGET_NOT_FOUND", f"未找到标签页 {target_id}", 404)
        if pages:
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
        created = await self.call("Target.createTarget", {"url": "about:blank"})
        return {"target_id": created["targetId"], "title": "", "url": "about:blank", "attached": False}

    async def attach_page(self, target_id: str = "", *, activate: bool = False) -> tuple[str, dict[str, Any]]:
        target = await self.resolve_page_target(target_id)
        attached = await self.call(
            "Target.attachToTarget",
            {"targetId": target["target_id"], "flatten": True},
        )
        sid = attached["sessionId"]
        if activate:
            try:
                await self.call("Emulation.setFocusEmulationEnabled", {"enabled": True}, session_id=sid)
            except Exception:
                pass
        return sid, target

    async def eval_isolated(
        self,
        session_id: str,
        expression: str,
        *,
        await_promise: bool = True,
        user_gesture: bool = False,
    ) -> Any:
        tree = await self.call("Page.getFrameTree", session_id=session_id)
        frame_id = tree["frameTree"]["frame"]["id"]
        world = await self.call(
            "Page.createIsolatedWorld",
            {
                "frameId": frame_id,
                "worldName": "moltskin_isolated",
                "grantUniveralAccess": True,
            },
            session_id=session_id,
        )
        ctx_id = world["executionContextId"]
        return await self._evaluate_in_context(
            session_id,
            expression,
            context_id=ctx_id,
            await_promise=await_promise,
            user_gesture=user_gesture,
        )

    async def eval_main(
        self,
        session_id: str,
        expression: str,
        *,
        await_promise: bool = True,
        user_gesture: bool = False,
    ) -> Any:
        return await self._evaluate_in_context(
            session_id,
            expression,
            context_id=None,
            await_promise=await_promise,
            user_gesture=user_gesture,
        )

    async def _evaluate_in_context(
        self,
        session_id: str,
        expression: str,
        *,
        context_id: int | None,
        await_promise: bool,
        user_gesture: bool = False,
    ) -> Any:
        params: dict[str, Any] = {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
            "userGesture": user_gesture,
        }
        if context_id is not None:
            params["contextId"] = context_id
        res = await self.call("Runtime.evaluate", params, session_id=session_id)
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


# ---------------------------------------------------------------------------
# High-level async page-control operations (0 worker threads on FastAPI loop)
# ---------------------------------------------------------------------------


async def list_pages(profile_dir: str | Path, *, timeout: float = 30.0) -> list[dict[str, Any]]:
    async with AsyncCDPBrowserSession(profile_dir, timeout=timeout) as session:
        return await cdp_ops.run_async(session, cdp_ops.list_pages_op())


async def new_page(profile_dir: str | Path, url: str = "about:blank", *, background: bool = False) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(session, cdp_ops.new_page_op(url=url, background=background))


async def close_page(profile_dir: str | Path, target_id: str) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(session, cdp_ops.close_page_op(target_id))


async def activate_page(profile_dir: str | Path, target_id: str = "") -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(session, cdp_ops.activate_page_op(target_id=target_id))


async def navigate(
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
    async with AsyncCDPBrowserSession(profile_dir, timeout=timeout) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.navigate_op(profile_dir, url.strip(), target_id=target_id, wait_until=wait_until, timeout=timeout),
        )


async def snapshot(
    profile_dir: str | Path,
    *,
    target_id: str = "",
    max_elements: int = 120,
    include_text: bool = True,
    text_offset: int = 0,
    requested_fields: list[str] | None = None,
    scope: str = "all",
) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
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


async def click(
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
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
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


async def fill(
    profile_dir: str | Path,
    selector: str,
    value: str,
    *,
    target_id: str = "",
    clear: bool = True,
    submit: bool = False,
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
    expected_origin: str = "",
) -> dict[str, Any]:
    if not selector:
        raise CDPError("MISSING_SELECTOR", "fill 需要提供 selector", 422)
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.fill_op(
                selector,
                value,
                target_id=target_id,
                clear=clear,
                submit=submit,
                humanize_input=humanize_input,
                speed=speed,
                expected_origin=expected_origin,
            ),
        )


async def move_mouse(
    profile_dir: str | Path,
    x: float,
    y: float,
    *,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.move_mouse_op(x, y, target_id=target_id, humanize_input=humanize_input, speed=speed),
        )


async def hover(
    profile_dir: str | Path,
    selector: str | None = None,
    *,
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.hover_op(
                selector, x=x, y=y, target_id=target_id, humanize_input=humanize_input, speed=speed
            ),
        )


async def drag(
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
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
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


async def scroll(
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
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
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


async def wait_for(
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
    async with AsyncCDPBrowserSession(profile_dir, timeout=max(wait_sec + 5.0, 15.0)) as session:
        return await cdp_ops.run_async(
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


async def navigate_history(
    profile_dir: str | Path,
    action: str = "back",
    *,
    target_id: str = "",
    timeout: float = 15.0,
) -> dict[str, Any]:
    act = (action or "").strip().lower()
    if act not in ("back", "forward", "reload"):
        raise CDPError("INVALID_HISTORY_ACTION", "action 须为 back、forward 或 reload", 422)
    async with AsyncCDPBrowserSession(profile_dir, timeout=timeout) as session:
        return await cdp_ops.run_async(session, cdp_ops.navigate_history_op(act, target_id=target_id, timeout=timeout))


async def press_key(
    profile_dir: str | Path,
    key: str,
    *,
    target_id: str = "",
    humanize_input: bool | str | None = True,
    speed: float = 1.0,
    expected_origin: str = "",
) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.press_key_op(
                key,
                target_id=target_id,
                humanize_input=humanize_input,
                speed=speed,
                expected_origin=expected_origin,
            ),
        )


async def handle_dialog(
    profile_dir: str | Path,
    *,
    accept: bool = True,
    prompt_text: str = "",
    target_id: str = "",
) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.handle_dialog_op(accept=accept, prompt_text=prompt_text, target_id=target_id),
        )


async def set_download_dir(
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
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(session, cdp_ops.set_download_dir_op(resolved, behavior=beh))


async def download_click(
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
    async with AsyncCDPBrowserSession(profile_dir, timeout=max(wait_sec + 5.0, 15.0)) as session:
        return await cdp_ops.run_async(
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


async def raw_cdp(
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
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session, cdp_ops.raw_cdp_op(meth, params, target_id=target_id, browser_level=browser_level)
        )


async def evaluate(
    profile_dir: str | Path,
    expression: str,
    *,
    target_id: str = "",
    isolated: bool = False,
    await_promise: bool = True,
) -> dict[str, Any]:
    if not isinstance(expression, str) or not expression.strip():
        raise CDPError("EMPTY_EXPRESSION", "JS 表达式不能为空", 422)
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.evaluate_op(expression, target_id=target_id, isolated=isolated, await_promise=await_promise),
        )


async def set_file_input(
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
    async with AsyncCDPBrowserSession(profile_dir) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.set_file_input_op(clean_paths, has_video=has_video, selector=selector, target_id=target_id),
        )


async def screenshot(
    profile_dir: str | Path,
    *,
    target_id: str = "",
    full_page: bool = False,
    image_format: str = "png",
    timeout: float = 5.0,
) -> dict[str, Any]:
    async with AsyncCDPBrowserSession(profile_dir, timeout=max(0.5, float(timeout))) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.screenshot_op(target_id=target_id, full_page=full_page, image_format=image_format),
        )


async def capture_network_json(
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
    async with AsyncCDPBrowserSession(profile_dir, timeout=max(wait_sec + 4.0, 10.0)) as session:
        return await cdp_ops.run_async(
            session,
            cdp_ops.capture_network_json_op(
                clean_url, pats, target_id=target_id, wait_sec=wait_sec, min_c=min_c, max_c=max_c, settle=settle
            ),
        )


# Preserve original sync function identities so FastAPI routes can detect unit-test monkeypatches.
_SYNC_ORIGINALS: dict[str, Any] = {
    name: getattr(sync_cdp, name)
    for name in (
        "list_pages",
        "new_page",
        "close_page",
        "activate_page",
        "navigate",
        "snapshot",
        "click",
        "fill",
        "set_file_input",
        "press_key",
        "handle_dialog",
        "set_download_dir",
        "download_click",
        "raw_cdp",
        "evaluate",
        "screenshot",
        "move_mouse",
        "hover",
        "drag",
        "scroll",
        "wait_for",
        "navigate_history",
        "capture_network_json",
    )
}

_ASYNC_HANDLERS: dict[str, Any] = {
    "list_pages": list_pages,
    "new_page": new_page,
    "close_page": close_page,
    "activate_page": activate_page,
    "navigate": navigate,
    "snapshot": snapshot,
    "click": click,
    "fill": fill,
    "set_file_input": set_file_input,
    "press_key": press_key,
    "handle_dialog": handle_dialog,
    "set_download_dir": set_download_dir,
    "download_click": download_click,
    "raw_cdp": raw_cdp,
    "evaluate": evaluate,
    "screenshot": screenshot,
    "move_mouse": move_mouse,
    "hover": hover,
    "drag": drag,
    "scroll": scroll,
    "wait_for": wait_for,
    "navigate_history": navigate_history,
    "capture_network_json": capture_network_json,
}


async def dispatch(name: str, *args: Any, **kwargs: Any) -> Any:
    """Run the pure-asyncio CDP handler unless ``cdp.<name>`` was monkeypatched by a test."""
    current_sync = getattr(sync_cdp, name)
    if current_sync is not _SYNC_ORIGINALS[name]:
        res = current_sync(*args, **kwargs)
        if asyncio.iscoroutine(res):
            return await res
        return res
    return await _ASYNC_HANDLERS[name](*args, **kwargs)
