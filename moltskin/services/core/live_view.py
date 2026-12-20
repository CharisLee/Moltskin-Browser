"""High-framerate, low-latency interactive CDP viewport bridge for Moltskin.

Architecture:
- Connects to the profile's local Chromium DevToolsActivePort (strictly 127.0.0.1).
- Never enables Runtime.enable, Debugger.enable, or Console.enable (stealth-safe).
- Serves a dedicated loopback RFC 6455 WebSocket bridge (127.0.0.1:<ephemeral>) with
  per-session 256-bit token auth:
  * Server -> Client: binary frames ([4B header len][JSON header][raw JPEG bytes])
    for zero-base64 GPU-decoded ImageBitmap rendering, plus JSON meta frames.
  * Client -> Server: strict FIFO mouse, wheel, keyboard, IME text, and tab/nav
    commands over the same TCP_NODELAY socket (<0.2ms local latency, zero HTTP/1.1
    connection pool contention, zero out-of-order mousePressed/mouseReleased races).
- Automatically tracks target="_blank" / window.open popups via Target.setDiscoverTargets
  and switches tabs in-place without dropping the client stream.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import socket
import struct
import sys
import threading
import time
from typing import Any
from urllib.parse import urlparse

from . import cdp, launcher


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_ALLOWED_MOUSE_TYPES = {"mouseMoved", "mousePressed", "mouseReleased"}
_ALLOWED_MOUSE_BUTTONS = {"none", "left", "right", "middle", "back", "forward"}
_ALLOWED_KEY_TYPES = {"keyDown", "keyUp", "rawKeyDown", "char"}


def _normalize_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.scheme:
        return url
    if " " in url or "." not in url:
        return f"https://www.google.com/search?q={url}"
    return f"https://{url}"


class _ServerWebSocketConn:
    """Minimal RFC 6455 server-side WebSocket connection over loopback TCP."""

    def __init__(self, conn: socket.socket) -> None:
        self._sock = conn
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buf = bytearray()
        self._send_lock = threading.Lock()
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(16384, n - len(self._buf)))
            if not chunk:
                raise EOFError("client disconnected")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_text(self) -> str | None:
        while not self._closed:
            b0, b1 = self._read_exact(2)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_exact(8))
            if length > 4 * 1024 * 1024:
                raise ValueError("WebSocket frame too large")
            mask_key = self._read_exact(4) if masked else b""
            payload = bytearray(self._read_exact(length)) if length else bytearray()
            if masked:
                for i in range(length):
                    payload[i] ^= mask_key[i & 3]
            if opcode == 0x8:  # close
                return None
            if opcode == 0x9:  # ping
                self._send_raw(0xA, bytes(payload))
                continue
            if opcode == 0x1:  # text
                return payload.decode("utf-8", errors="replace")
        return None

    def _send_raw(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            return
        n = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", n))
        with self._send_lock:
            if self._closed:
                return
            self._sock.sendall(bytes(header) + payload)

    def send_json(self, data: dict[str, Any]) -> None:
        self._send_raw(0x1, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def send_binary_frame(self, meta: dict[str, Any], jpeg_bytes: bytes) -> None:
        meta_bytes = json.dumps(meta, ensure_ascii=False).encode("utf-8")
        packet = struct.pack("!I", len(meta_bytes)) + meta_bytes + jpeg_bytes
        self._send_raw(0x2, packet)


class LiveViewportRelay:
    """Persistent loopback CDP screencast & input session for a single profile."""

    def __init__(
        self,
        profile_id: str,
        profile_dir: Path,
        target_id: str = "",
        *,
        max_width: int = 1600,
        max_height: int = 1080,
        quality: int = 78,
        stage_width: int = 0,
        stage_height: int = 0,
        dpr: float = 1.0,
        passive: bool = False,
    ) -> None:
        self.profile_id = profile_id
        self.profile_dir = Path(profile_dir)
        self.dpr = max(1.0, min(2.0, float(dpr or 1.0)))
        self.max_width = max(320, min(2880, int(max_width)))
        self.max_height = max(240, min(1800, int(max_height)))
        self.quality = max(35, min(92, int(quality)))

        port, ws_path = cdp.read_devtools_endpoint(self.profile_dir, timeout=5.0)
        self._ws = cdp._LoopbackWebSocket(port, ws_path, timeout=1.5)
        self._send_lock = threading.Lock()
        self._op_lock = threading.RLock()
        self._frame_cond = threading.Condition()
        self._reply_cond = threading.Condition()

        self._next_id = 0
        self._pending_replies: dict[int, dict[str, Any]] = {}
        self._closed = False
        self._last_error = ""

        self._frame_seq = 0
        self._latest_frame: dict[str, Any] | None = None
        self._latest_jpeg: bytes = b""
        self._last_cursor: tuple[dict[str, Any], float] | None = None
        self._last_activity_event: tuple[dict[str, Any], float] | None = None

        self._cdp_session_id = ""
        self._target_id = target_id
        self._current_url = ""
        self._current_title = ""
        self._viewport_w = 1280
        self._viewport_h = 800
        self._last_fit_request: tuple[int, int] = (int(stage_width or 0), int(stage_height or 0))
        self._last_activity = time.monotonic()
        self._last_user_click_ts = 0.0
        self._pending_switch_target = ""
        self._needs_screencast_refresh_at = 0.0
        self._closing_targets: set[str] = set()
        self._host_minimized = not passive

        self._clients_lock = threading.Lock()
        self._ws_clients: set[_ServerWebSocketConn] = set()
        # Owned by LiveViewportManager under its lock. Allow one grace period
        # for the first viewer and another whenever the UI requests a session.
        self._ws_attach_pending = True

        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name=f"live-cdp-{profile_id[:8]}",
            daemon=True,
        )
        self._reader_thread.start()
        try:
            self._call("Target.setDiscoverTargets", {"discover": True}, timeout=3.0)
            self._attach_and_start(target_id)
            if not passive:
                if stage_width >= 400 and stage_height >= 300:
                    try:
                        self._fit_stage_locked(stage_width, stage_height, keep_minimized=False)
                    except Exception:
                        pass
                launcher.activate_panel_window_fast()
        except Exception:
            self.close()
            raise

        self._housekeep_thread = threading.Thread(
            target=self._housekeep_loop,
            name=f"live-hk-{profile_id[:8]}",
            daemon=True,
        )
        self._housekeep_thread.start()

    @property
    def target_id(self) -> str:
        return self._target_id

    @property
    def is_alive(self) -> bool:
        return not self._closed and self._reader_thread.is_alive()

    @property
    def has_ws_clients(self) -> bool:
        with self._clients_lock:
            return bool(self._ws_clients)

    def touch(self) -> None:
        self._last_activity = time.monotonic()

    def add_ws_client(self, client: _ServerWebSocketConn) -> None:
        with self._clients_lock:
            self._ws_clients.add(client)
        self.touch()
        try:
            client.send_json({"type": "meta", **self.snapshot_state()})
            with self._frame_cond:
                lf = dict(self._latest_frame) if self._latest_frame else None
                jb = self._latest_jpeg
                lc = self._last_cursor
                la = getattr(self, "_last_activity_event", None)
            if lf and jb:
                client.send_binary_frame(
                    {
                        "seq": lf["seq"],
                        "w": lf["metadata"]["deviceWidth"],
                        "h": lf["metadata"]["deviceHeight"],
                        "url": lf.get("url") or self._current_url,
                        "title": lf.get("title") or self._current_title,
                    },
                    jb,
                )
            now_mono = time.monotonic()
            if lc is not None and (now_mono - lc[1]) < 15.0:
                client.send_json({**lc[0], "replay": True})
            if la is not None and (now_mono - la[1]) < 4.0:
                rem_ms = max(500, int((4.0 - (now_mono - la[1])) * 1000))
                client.send_json({**la[0], "hold_ms": rem_ms})
        except Exception:
            self.remove_ws_client(client)

    def remove_ws_client(self, client: _ServerWebSocketConn) -> None:
        with self._clients_lock:
            self._ws_clients.discard(client)
        client.close()

    def _broadcast_meta(self) -> None:
        try:
            state = self.snapshot_state()
        except Exception:
            return
        msg = {"type": "meta", **state}
        with self._clients_lock:
            clients = list(self._ws_clients)
        for c in clients:
            try:
                c.send_json(msg)
            except Exception:
                self.remove_ws_client(c)

    def broadcast_cursor(self, x: float, y: float, vw: float, vh: float, pressed: bool) -> None:
        if self._closed:
            return
        if pressed:
            self._needs_screencast_refresh_at = time.monotonic() + 0.18
        msg = {
            "type": "cursor",
            "x": round(x, 1),
            "y": round(y, 1),
            "vw": int(round(vw or self._viewport_w)),
            "vh": int(round(vh or self._viewport_h)),
            "pressed": bool(pressed),
        }
        with self._frame_cond:
            self._last_cursor = (msg, time.monotonic())
        with self._clients_lock:
            clients = list(self._ws_clients)
        if not clients:
            return
        for c in clients:
            try:
                c.send_json(msg)
            except Exception:
                self.remove_ws_client(c)

    def broadcast_activity(self, op: str = "") -> None:
        if self._closed:
            return
        now_mono = time.monotonic()
        msg = {"type": "activity", "op": str(op or "")}
        with self._frame_cond:
            prev = getattr(self, "_last_activity_event", None)
            if prev is not None and (now_mono - prev[1]) < 0.6 and prev[0].get("op") == msg["op"]:
                return
            self._last_activity_event = (msg, now_mono)
        with self._clients_lock:
            clients = list(self._ws_clients)
        if not clients:
            return
        for c in clients:
            try:
                c.send_json(msg)
            except Exception:
                self.remove_ws_client(c)

    def _broadcast_frame(self, frame_meta: dict[str, Any], jpeg_bytes: bytes) -> None:
        with self._clients_lock:
            clients = list(self._ws_clients)
        if not clients:
            return
        header = {
            "seq": frame_meta["seq"],
            "w": frame_meta["metadata"]["deviceWidth"],
            "h": frame_meta["metadata"]["deviceHeight"],
            "url": frame_meta.get("url") or self._current_url,
            "title": frame_meta.get("title") or self._current_title,
        }
        for c in clients:
            try:
                c.send_binary_frame(header, jpeg_bytes)
            except Exception:
                self.remove_ws_client(c)

    def _send_async(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> int:
        if method in ("Runtime.enable", "Debugger.enable", "Console.enable"):
            raise cdp.CDPError("CDP_FORBIDDEN_METHOD", f"反检测安全策略禁止调用 {method}", 422)
        with self._send_lock:
            if self._closed:
                raise cdp.CDPError("CDP_CLOSED", "实时投屏连接已关闭", 409)
            self._next_id += 1
            call_id = self._next_id
            msg: dict[str, Any] = {"id": call_id, "method": method}
            if params:
                msg["params"] = params
            if session_id:
                msg["sessionId"] = session_id
            self._ws.send_json(msg)
            return call_id

    def _call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        call_id = self._send_async(method, params, session_id=session_id)
        deadline = time.monotonic() + timeout
        with self._reply_cond:
            while call_id not in self._pending_replies:
                if self._closed:
                    raise cdp.CDPError("CDP_CLOSED", self._last_error or "实时投屏连接已关闭", 409)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise cdp.CDPError("CDP_TIMEOUT", f"{method} 响应超时", 504)
                self._reply_cond.wait(timeout=min(remaining, 0.4))
            incoming = self._pending_replies.pop(call_id)
        if "error" in incoming:
            err = incoming["error"] or {}
            raise cdp.CDPError(
                "CDP_COMMAND_ERROR",
                f"{method} 调用失败：{err.get('message', err)}",
                422,
            )
        return incoming.get("result") or {}

    def _store_and_emit_frame(self, b64_data: str, dev_w: float, dev_h: float) -> None:
        if not b64_data:
            return
        try:
            jpeg_bytes = base64.b64decode(b64_data)
        except Exception:
            return
        w = int(round(dev_w)) if dev_w and dev_w > 0 else self._viewport_w
        h = int(round(dev_h)) if dev_h and dev_h > 0 else self._viewport_h
        self._viewport_w = w
        self._viewport_h = h
        with self._frame_cond:
            self._frame_seq += 1
            frame_obj = {
                "seq": self._frame_seq,
                "data": b64_data,
                "metadata": {
                    "deviceWidth": w,
                    "deviceHeight": h,
                    "scrollOffsetX": 0,
                    "scrollOffsetY": 0,
                    "pageScaleFactor": 1,
                },
                "url": self._current_url,
                "title": self._current_title,
            }
            self._latest_frame = frame_obj
            self._latest_jpeg = jpeg_bytes
            self._frame_cond.notify_all()
        self._broadcast_frame(frame_obj, jpeg_bytes)

    def _reader_loop(self) -> None:
        try:
            while not self._closed:
                try:
                    msg = self._ws.recv_json()
                except socket.timeout:
                    continue
                if "id" in msg:
                    with self._reply_cond:
                        self._pending_replies[int(msg["id"])] = msg
                        self._reply_cond.notify_all()
                    continue

                method = msg.get("method")
                params = msg.get("params") or {}

                if method == "Page.screencastFrame" and msg.get("sessionId") == self._cdp_session_id:
                    frame_sid = params.get("sessionId")
                    if frame_sid is not None:
                        try:
                            self._send_async(
                                "Page.screencastFrameAck",
                                {"sessionId": frame_sid},
                                session_id=self._cdp_session_id,
                            )
                        except Exception:
                            pass
                    meta = params.get("metadata") or {}
                    self._store_and_emit_frame(
                        params.get("data") or "",
                        float(meta.get("deviceWidth") or self._viewport_w),
                        float(meta.get("deviceHeight") or self._viewport_h),
                    )
                elif method == "Page.frameNavigated" and msg.get("sessionId") == self._cdp_session_id:
                    frame = params.get("frame") or {}
                    if not frame.get("parentId"):
                        self._current_url = str(frame.get("url") or self._current_url)
                        self._needs_screencast_refresh_at = time.monotonic() + 0.15
                elif method == "Page.loadEventFired" and msg.get("sessionId") == self._cdp_session_id:
                    self._needs_screencast_refresh_at = time.monotonic() + 0.05
                elif method == "Target.targetInfoChanged":
                    info = params.get("targetInfo") or {}
                    if info.get("targetId") == self._target_id:
                        self._current_url = str(info.get("url") or self._current_url)
                        self._current_title = str(info.get("title") or self._current_title)
                elif method == "Target.targetCreated":
                    info = params.get("targetInfo") or {}
                    if info.get("type") == "page":
                        url = str(info.get("url") or "")
                        if not url.startswith("devtools://") and not url.startswith("chrome-extension://"):
                            opener = info.get("openerId")
                            if opener == self._target_id or (time.monotonic() - self._last_user_click_ts) < 2.0:
                                self._pending_switch_target = str(info.get("targetId") or "")
                elif method == "Target.targetDestroyed":
                    dead_id = str(params.get("targetId") or "")
                    if dead_id in self._closing_targets:
                        self._closing_targets.discard(dead_id)
                    elif dead_id and dead_id == self._target_id:
                        self._pending_switch_target = "__FALLBACK__"
        except Exception as exc:
            self._last_error = str(exc)
        finally:
            self._closed = True
            with self._reply_cond:
                self._reply_cond.notify_all()
            with self._frame_cond:
                self._frame_cond.notify_all()

    def _housekeep_loop(self) -> None:
        """Handles async popup switches and periodic tab-bar metadata sync off the reader thread."""
        last_meta = 0.0
        while not self._closed:
            time.sleep(0.15)
            if self._closed:
                break
            pending = self._pending_switch_target
            if pending:
                self._pending_switch_target = ""
                try:
                    with self._op_lock:
                        tid = "" if pending == "__FALLBACK__" else pending
                        self._attach_and_start(tid)
                        if self._host_minimized and self._target_id:
                            launcher.activate_panel_window_fast()
                    self._broadcast_meta()
                except Exception:
                    pass
                continue

            now = time.monotonic()
            if self._needs_screencast_refresh_at and now >= self._needs_screencast_refresh_at:
                self._needs_screencast_refresh_at = 0.0
                try:
                    with self._op_lock:
                        sid = self._cdp_session_id
                        if sid and not self._closed:
                            # Re-arm focus emulation & startScreencast across RenderFrameHost swaps
                            try:
                                self._call("Emulation.setFocusEmulationEnabled", {"enabled": True}, session_id=sid, timeout=1.5)
                            except Exception:
                                pass
                            self._call(
                                "Page.startScreencast",
                                {
                                    "format": "jpeg",
                                    "quality": self.quality,
                                    "maxWidth": self.max_width,
                                    "maxHeight": self.max_height,
                                    "everyNthFrame": 1,
                                    "sendLastFrame": True,
                                },
                                session_id=sid,
                                timeout=2.0,
                            )
                            shot = self._call(
                                "Page.captureScreenshot",
                                {"format": "jpeg", "quality": self.quality},
                                session_id=sid,
                                timeout=2.0,
                            )
                            b64 = shot.get("data") or ""
                            if b64:
                                self._store_and_emit_frame(b64, self._viewport_w, self._viewport_h)
                    self._broadcast_meta()
                except Exception:
                    pass

            with self._clients_lock:
                has_clients = bool(self._ws_clients)
            if has_clients and (now - last_meta) >= 1.5:
                last_meta = now
                self._broadcast_meta()

    def _page_targets(self) -> list[dict[str, Any]]:
        infos = self._call("Target.getTargets", timeout=3.0).get("targetInfos") or []
        pages: list[dict[str, Any]] = []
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
                    "active": info["targetId"] == self._target_id,
                }
            )
        return pages

    def _pick_target(self, target_id: str = "") -> dict[str, Any]:
        pages = self._page_targets()
        if target_id:
            for p in pages:
                if p["target_id"] == target_id:
                    return p
        if pages:
            for p in pages:
                if (
                    "/workbench/" not in p["url"]
                    and p["url"] != "about:blank"
                    and not p["url"].startswith("chrome://")
                ):
                    return p
            return pages[0]
        fallback_url = "https://www.google.com"
        try:
            from . import chromium as _chromium, db as _db
            with _db.session() as conn:
                row = conn.execute(
                    "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') ORDER BY started_at DESC LIMIT 1",
                    (self.profile_id,),
                ).fetchone()
            if row and row["id"]:
                fallback_url = _chromium.workbench_url(row["id"])
        except Exception:
            pass
        created = self._call("Target.createTarget", {"url": fallback_url, "background": True})
        return {"target_id": created["targetId"], "title": "", "url": fallback_url, "active": True}

    def _attach_and_start(self, target_id: str = "") -> None:
        with self._op_lock:
            if self._cdp_session_id:
                try:
                    self._call("Emulation.setFocusEmulationEnabled", {"enabled": False}, session_id=self._cdp_session_id, timeout=1.0)
                except Exception:
                    pass
                try:
                    self._call("Page.stopScreencast", session_id=self._cdp_session_id, timeout=1.0)
                except Exception:
                    pass
                try:
                    self._call("Target.detachFromTarget", {"sessionId": self._cdp_session_id}, timeout=1.0)
                except Exception:
                    pass
                self._cdp_session_id = ""

            target = self._pick_target(target_id)
            attached = self._call(
                "Target.attachToTarget",
                {"targetId": target["target_id"], "flatten": True},
            )
            sid = attached["sessionId"]
            self._cdp_session_id = sid
            self._target_id = target["target_id"]
            self._current_url = str(target.get("url") or "")
            self._current_title = str(target.get("title") or "")

            # On macOS Cocoa, Dock-miniaturized NSWindows stop ui::Compositor frame generation.
            # If a window was previously minimized, restore it to hidden-normal behind Moltskin so
            # 60fps screencast & screenshots render immediately without jumping to the foreground.
            try:
                win_chk = self._call("Browser.getWindowForTarget", {"targetId": target["target_id"]}, timeout=1.5)
                if (win_chk.get("bounds") or {}).get("windowState") == "minimized":
                    self._call(
                        "Browser.setWindowBounds",
                        {"windowId": win_chk["windowId"], "bounds": {"windowState": "normal"}},
                        timeout=1.5,
                    )
                    launcher.hide_profile_window_fast(self.profile_dir)
                    launcher.activate_panel_window_fast()
                    time.sleep(0.06)
            except Exception:
                pass

            self._call("Page.enable", session_id=sid)
            # IncrementCapturerCount(stay_hidden=false) in Chromium C++: keeps WebContents actively
            # compositing 60fps frames even on background tabs & minimized windows WITHOUT calling
            # Target.activateTarget (zero macOS window z-order jump!).
            try:
                self._call("Emulation.setFocusEmulationEnabled", {"enabled": True}, session_id=sid, timeout=1.5)
            except Exception:
                pass

            # Query exact CSS layout viewport BEFORE capturing initial frame so click coordinates
            # match 1:1 from millisecond zero regardless of window aspect ratio!
            try:
                metrics = self._call("Page.getLayoutMetrics", session_id=sid, timeout=2.0)
                vp = metrics.get("cssLayoutViewport") or metrics.get("layoutViewport") or {}
                cw = int(vp.get("clientWidth") or 0)
                ch = int(vp.get("clientHeight") or 0)
                if cw > 0 and ch > 0:
                    self._viewport_w = cw
                    self._viewport_h = ch
            except Exception:
                pass

            self._call(
                "Page.startScreencast",
                {
                    "format": "jpeg",
                    "quality": self.quality,
                    "maxWidth": self.max_width,
                    "maxHeight": self.max_height,
                    "everyNthFrame": 1,
                    "sendLastFrame": True,
                },
                session_id=sid,
            )

            # Push immediate first frame so static pages render in <50ms with exact viewport metadata
            try:
                shot = self._call(
                    "Page.captureScreenshot",
                    {"format": "jpeg", "quality": self.quality},
                    session_id=sid,
                    timeout=2.5,
                )
                b64 = shot.get("data") or ""
                if b64:
                    self._store_and_emit_frame(b64, self._viewport_w, self._viewport_h)
            except Exception:
                pass

    def wait_frame(self, last_seq: int, timeout: float = 0.8) -> dict[str, Any] | None:
        with self._frame_cond:
            if self._frame_seq <= last_seq and not self._closed:
                self._frame_cond.wait(timeout=timeout)
            if self._latest_frame and self._latest_frame["seq"] > last_seq:
                return dict(self._latest_frame)
            return None

    def _fit_stage_locked(self, target_vp_w: int, target_vp_h: int, *, keep_minimized: bool = True) -> None:
        sid = self._cdp_session_id
        if not sid or not self._target_id:
            return
        vp_w = max(500, min(1920, int(target_vp_w)))
        vp_h = max(360, min(1300, int(target_vp_h)))
        win = self._call("Browser.getWindowForTarget", {"targetId": self._target_id}, timeout=1.5)
        wid = win["windowId"]
        bounds = win.get("bounds") or {}
        if bounds.get("windowState") in ("minimized", "maximized", "fullscreen"):
            self._call("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "normal"}}, timeout=1.5)
            bounds = (self._call("Browser.getWindowBounds", {"windowId": wid}, timeout=1.5).get("bounds") or {})
        try:
            metrics = self._call("Page.getLayoutMetrics", session_id=sid, timeout=1.5)
            vp = metrics.get("cssLayoutViewport") or metrics.get("layoutViewport") or {}
            cur_vw = int(vp.get("clientWidth") or self._viewport_w)
            cur_vh = int(vp.get("clientHeight") or self._viewport_h)
        except Exception:
            cur_vw, cur_vh = self._viewport_w, self._viewport_h
        cur_ww = int(bounds.get("width") or cur_vw)
        cur_wh = int(bounds.get("height") or (cur_vh + 87))
        chrome_dx = max(0, min(40, cur_ww - cur_vw))
        chrome_dy = max(60, min(150, cur_wh - cur_vh)) if cur_wh > cur_vh else 87

        self._last_fit_request = (vp_w, vp_h)
        self.max_width = max(self.max_width, min(2880, int(round(vp_w * self.dpr))))
        self.max_height = max(self.max_height, min(1800, int(round(vp_h * self.dpr))))
        self._call(
            "Browser.setWindowBounds",
            {"windowId": wid, "bounds": {"windowState": "normal", "width": vp_w + chrome_dx, "height": vp_h + chrome_dy}},
            timeout=1.5,
        )
        time.sleep(0.06)
        try:
            metrics2 = self._call("Page.getLayoutMetrics", session_id=sid, timeout=1.5)
            vp2 = metrics2.get("cssLayoutViewport") or metrics2.get("layoutViewport") or {}
            if int(vp2.get("clientWidth") or 0) > 0 and int(vp2.get("clientHeight") or 0) > 0:
                self._viewport_w = int(vp2["clientWidth"])
                self._viewport_h = int(vp2["clientHeight"])
        except Exception:
            self._viewport_w, self._viewport_h = vp_w, vp_h
        try:
            self._call(
                "Page.startScreencast",
                {
                    "format": "jpeg",
                    "quality": self.quality,
                    "maxWidth": self.max_width,
                    "maxHeight": self.max_height,
                    "everyNthFrame": 1,
                    "sendLastFrame": True,
                },
                session_id=sid,
                timeout=1.5,
            )
            shot = self._call("Page.captureScreenshot", {"format": "jpeg", "quality": self.quality}, session_id=sid, timeout=2.0)
            if shot.get("data"):
                self._store_and_emit_frame(shot["data"], self._viewport_w, self._viewport_h)
        except Exception:
            pass
        if keep_minimized and self._host_minimized:
            if sys.platform == "darwin":
                launcher.hide_profile_window_fast(self.profile_dir)
            launcher.activate_panel_window_fast()

    def snapshot_state(self) -> dict[str, Any]:
        return {
            "target_id": self._target_id,
            "url": self._current_url,
            "title": self._current_title,
            "viewport": {"width": self._viewport_w, "height": self._viewport_h},
            "tabs": self._page_targets(),
        }

    def dispatch_events(self, events: list[dict[str, Any]]) -> int:
        self.touch()
        sid = self._cdp_session_id
        if not sid or self._closed:
            raise cdp.CDPError("CDP_CLOSED", "实时投屏连接已断开", 409)
        sent = 0
        for ev in events:
            kind = str(ev.get("kind") or "")
            if kind == "mouse":
                mtype = str(ev.get("type") or "")
                if mtype not in _ALLOWED_MOUSE_TYPES:
                    continue
                if mtype == "mousePressed":
                    self._last_user_click_ts = time.monotonic()
                button = str(ev.get("button") or "none")
                if button not in _ALLOWED_MOUSE_BUTTONS:
                    button = "left"
                buttons_mask = int(ev.get("buttons") or (1 if (mtype == "mousePressed" and button == "left") else 0))
                params: dict[str, Any] = {
                    "type": mtype,
                    "x": float(ev.get("x") or 0),
                    "y": float(ev.get("y") or 0),
                    "button": button,
                    "buttons": buttons_mask,
                    "modifiers": int(ev.get("modifiers") or 0),
                }
                if mtype in ("mousePressed", "mouseReleased"):
                    params["clickCount"] = max(1, int(ev.get("clickCount") or 1))
                self._send_async("Input.dispatchMouseEvent", params, session_id=sid)
                sent += 1
            elif kind == "wheel":
                self._send_async(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseWheel",
                        "x": float(ev.get("x") or 0),
                        "y": float(ev.get("y") or 0),
                        "deltaX": float(ev.get("deltaX") or 0),
                        "deltaY": float(ev.get("deltaY") or 0),
                        "modifiers": int(ev.get("modifiers") or 0),
                    },
                    session_id=sid,
                )
                sent += 1
            elif kind == "key":
                ktype = str(ev.get("type") or "")
                if ktype not in _ALLOWED_KEY_TYPES:
                    continue
                params = {
                    "type": ktype,
                    "modifiers": int(ev.get("modifiers") or 0),
                }
                if ev.get("key"):
                    params["key"] = str(ev["key"])
                if ev.get("code"):
                    params["code"] = str(ev["code"])
                if ev.get("text"):
                    params["text"] = str(ev["text"])
                if ev.get("unmodifiedText"):
                    params["unmodifiedText"] = str(ev["unmodifiedText"])
                if ev.get("windowsVirtualKeyCode") is not None:
                    vk = int(ev["windowsVirtualKeyCode"])
                    params["windowsVirtualKeyCode"] = vk
                    params["nativeVirtualKeyCode"] = vk
                if isinstance(ev.get("commands"), list) and ev["commands"]:
                    params["commands"] = [str(c) for c in ev["commands"][:4]]
                self._send_async("Input.dispatchKeyEvent", params, session_id=sid)
                sent += 1
            elif kind in ("insertText", "text"):
                text = str(ev.get("text") or "")
                if text:
                    self._send_async("Input.insertText", {"text": text}, session_id=sid)
                    sent += 1
        return sent

    def control(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        self.touch()
        body = payload or {}
        if self._closed:
            raise cdp.CDPError("CDP_CLOSED", "实时投屏连接已断开", 409)

        with self._op_lock:
            sid = self._cdp_session_id
            if not sid:
                raise cdp.CDPError("CDP_CLOSED", "实时投屏会话未就绪", 409)

            if action == "navigate":
                url = _normalize_url(str(body.get("url") or ""))
                if not url:
                    raise cdp.CDPError("INVALID_URL", "请输入有效的网址", 422)
                self._call("Page.navigate", {"url": url}, session_id=sid)
                self._current_url = url
            elif action == "reload":
                self._call("Page.reload", session_id=sid)
            elif action in ("back", "forward"):
                hist = self._call("Page.getNavigationHistory", session_id=sid)
                idx = int(hist.get("currentIndex") or 0)
                entries = hist.get("entries") or []
                next_idx = idx - 1 if action == "back" else idx + 1
                if 0 <= next_idx < len(entries):
                    entry = entries[next_idx]
                    self._call("Page.navigateToHistoryEntry", {"entryId": entry["id"]}, session_id=sid)
                    self._current_url = str(entry.get("url") or self._current_url)
            elif action == "switch_tab":
                tid = str(body.get("target_id") or "")
                if not tid:
                    raise cdp.CDPError("MISSING_TARGET", "缺少标签页 ID", 422)
                if tid != self._target_id:
                    self._attach_and_start(tid)
            elif action == "new_tab":
                url = _normalize_url(str(body.get("url") or "https://www.google.com")) or "about:blank"
                created = self._call("Target.createTarget", {"url": url, "background": True})
                self._attach_and_start(created["targetId"])
            elif action == "close_tab":
                tid = str(body.get("target_id") or self._target_id)
                pages = self._page_targets()
                if len(pages) <= 1:
                    self._call("Page.navigate", {"url": "https://www.google.com"}, session_id=sid)
                else:
                    self._closing_targets.add(tid)
                    remaining = [p for p in pages if p["target_id"] != tid]
                    if tid == self._target_id and remaining:
                        next_tid = remaining[-1]["target_id"]
                        self._attach_and_start(next_tid)
                    try:
                        self._call("Target.closeTarget", {"targetId": tid}, timeout=2.0)
                    except Exception:
                        self._closing_targets.discard(tid)
            elif action in ("minimize_window", "restore_window"):
                self._host_minimized = action == "minimize_window"
                if self._host_minimized and sys.platform == "darwin":
                    launcher.hide_profile_window_fast(self.profile_dir)
                    launcher.activate_panel_window_fast()
                else:
                    win = self._call("Browser.getWindowForTarget", {"targetId": self._target_id})
                    state = "minimized" if self._host_minimized else "normal"
                    self._call(
                        "Browser.setWindowBounds",
                        {"windowId": win["windowId"], "bounds": {"windowState": state}},
                    )
                    if not self._host_minimized:
                        try:
                            self._call("Target.activateTarget", {"targetId": self._target_id}, timeout=1.5)
                        except Exception:
                            pass
                        try:
                            from . import window_manager as _wm
                            _wm.bring_profile_to_front(self.profile_dir)
                        except Exception:
                            pass
            elif action == "fit_viewport":
                w = int(body.get("width") or 1280)
                h = int(body.get("height") or 800)
                if body.get("dpr") is not None:
                    self.dpr = max(1.0, min(2.0, float(body["dpr"] or 1.0)))
                if body.get("quality") is not None:
                    self.quality = max(35, min(92, int(body["quality"] or self.quality)))
                self._fit_stage_locked(w, h, keep_minimized=True)
            else:
                raise cdp.CDPError("UNSUPPORTED_ACTION", f"不支持的控制动作：{action}", 422)

            state = self.snapshot_state()
        self._broadcast_meta()
        return state

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._clients_lock:
            clients = list(self._ws_clients)
            self._ws_clients.clear()
        for c in clients:
            c.close()
        try:
            if self._cdp_session_id:
                with self._send_lock:
                    self._next_id += 1
                    self._ws.send_json(
                        {
                            "id": self._next_id,
                            "method": "Emulation.setFocusEmulationEnabled",
                            "params": {"enabled": False},
                            "sessionId": self._cdp_session_id,
                        }
                    )
                    self._next_id += 1
                    self._ws.send_json(
                        {
                            "id": self._next_id,
                            "method": "Page.stopScreencast",
                            "sessionId": self._cdp_session_id,
                        }
                    )
        except Exception:
            pass
        try:
            self._ws.close()
        except Exception:
            pass
        with self._reply_cond:
            self._reply_cond.notify_all()
        with self._frame_cond:
            self._frame_cond.notify_all()


class _LoopbackWsServer:
    """Single background RFC 6455 WebSocket listener bound strictly to 127.0.0.1:0."""

    def __init__(self, manager: "LiveViewportManager") -> None:
        self._manager = manager
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(32)
        self.port: int = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, name="live-ws-srv", daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while True:
            try:
                conn, _addr = self._sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        conn.settimeout(8.0)
        buf = bytearray()
        try:
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    conn.close()
                    return
                buf.extend(chunk)
                if len(buf) > 32768:
                    conn.close()
                    return
            idx = buf.index(b"\r\n\r\n")
            head = bytes(buf[:idx]).decode("latin-1")
            lines = head.split("\r\n")
            req_line = lines[0].split(" ")
            if len(req_line) < 2:
                conn.close()
                return
            path = req_line[1]
            # Expected path: /ws/<token>
            parts = path.strip("/").split("/")
            ws_token = parts[1] if len(parts) >= 2 and parts[0] == "ws" else ""
            relay = self._manager.resolve_ws_token(ws_token)
            if relay is None or not relay.is_alive:
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                conn.close()
                return

            headers: dict[str, str] = {}
            for line in lines[1:]:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
            sec_key = headers.get("sec-websocket-key", "")
            if not sec_key:
                conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                conn.close()
                return

            accept = base64.b64encode(
                hashlib.sha1((sec_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            )
            conn.sendall(resp.encode("latin-1"))
            conn.settimeout(None)
        except Exception:
            try:
                conn.close()
            except OSError:
                pass
            return

        ws_client = _ServerWebSocketConn(conn)
        leftover = bytes(buf[idx + 4 :])
        if leftover:
            ws_client._buf.extend(leftover)
        relay.add_ws_client(ws_client)
        try:
            while relay.is_alive:
                raw = ws_client.recv_text()
                if raw is None:
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "input":
                    evs = msg.get("events")
                    if isinstance(evs, list) and evs:
                        relay.dispatch_events(evs)
                elif mtype == "control":
                    act = str(msg.get("action") or "")
                    if act:
                        try:
                            relay.control(act, msg)
                        except cdp.CDPError as exc:
                            ws_client.send_json({"type": "error", "message": exc.message})
                elif mtype == "ping":
                    ws_client.send_json({"type": "pong"})
        except Exception:
            pass
        finally:
            relay.remove_ws_client(ws_client)


class LiveViewportManager:
    """Manages active LiveViewportRelay instances and the loopback WebSocket server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._relays: dict[str, LiveViewportRelay] = {}
        self._tokens: dict[str, tuple[str, float]] = {}  # token -> (profile_id, expires_monotonic)
        self._ws_server: _LoopbackWsServer | None = None

    def _ensure_ws_server(self) -> _LoopbackWsServer:
        if self._ws_server is None:
            self._ws_server = _LoopbackWsServer(self)
        return self._ws_server

    def get_or_create(
        self,
        profile_id: str,
        profile_dir: Path,
        target_id: str = "",
        *,
        stage_width: int = 0,
        stage_height: int = 0,
        dpr: float = 1.0,
        quality: int = 78,
        passive: bool = False,
    ) -> LiveViewportRelay:
        with self._lock:
            existing = self._relays.get(profile_id)
            if existing is not None:
                if existing.is_alive:
                    existing.touch()
                    return existing
                existing.close()
                self._relays.pop(profile_id, None)
            relay = LiveViewportRelay(
                profile_id,
                profile_dir,
                target_id=target_id,
                quality=quality,
                stage_width=stage_width,
                stage_height=stage_height,
                dpr=dpr,
                passive=passive,
            )
            self._relays[profile_id] = relay
            return relay

    def create_ws_session(
        self,
        profile_id: str,
        profile_dir: Path,
        target_id: str = "",
        *,
        stage_width: int = 0,
        stage_height: int = 0,
        dpr: float = 1.0,
        quality: int = 78,
        passive: bool = False,
    ) -> dict[str, Any]:
        eff_dpr = max(1.0, min(2.0, float(dpr or 1.0)))
        eff_quality = max(35, min(92, int(quality or 78)))
        existed = self.get(profile_id) is not None
        relay = self.get_or_create(
            profile_id,
            profile_dir,
            target_id=target_id,
            stage_width=stage_width,
            stage_height=stage_height,
            dpr=eff_dpr,
            quality=eff_quality,
            passive=passive,
        )
        if existed and not passive and stage_width >= 400 and stage_height >= 300:
            relay._host_minimized = True
            prev_req_w, prev_req_h = getattr(relay, "_last_fit_request", (0, 0))
            same_as_last_req = (
                abs(prev_req_w - stage_width) <= 16 and abs(prev_req_h - stage_height) <= 16
            )
            cur_dpr = float(getattr(relay, "dpr", 1.0))
            cur_quality = int(getattr(relay, "quality", 78))
            dpr_changed = abs(cur_dpr - eff_dpr) > 0.1
            quality_changed = cur_quality != eff_quality
            needs_fit = (
                (not same_as_last_req and (abs(relay._viewport_w - stage_width) > 16 or abs(relay._viewport_h - stage_height) > 16))
                or dpr_changed
                or quality_changed
            )
            if needs_fit:
                fit_payload: dict[str, Any] = {"width": stage_width, "height": stage_height}
                if dpr_changed:
                    fit_payload["dpr"] = eff_dpr
                if quality_changed:
                    fit_payload["quality"] = eff_quality
                try:
                    relay.control("fit_viewport", fit_payload)
                except Exception:
                    pass
            else:
                launcher.activate_panel_window_fast()
        if target_id and target_id != relay.target_id:
            try:
                relay.control("switch_tab", {"target_id": target_id})
            except Exception:
                pass
        with self._lock:
            srv = self._ensure_ws_server()
            now = time.monotonic()
            # Prune expired tokens
            expired = [k for k, (_, exp) in self._tokens.items() if exp < now]
            for k in expired:
                self._tokens.pop(k, None)
            tok = secrets.token_urlsafe(32)
            self._tokens[tok] = (profile_id, now + 3600.0)
            relay._ws_attach_pending = True
        return {
            "ws_url": f"ws://127.0.0.1:{srv.port}/ws/{tok}",
            "profile_id": profile_id,
            **relay.snapshot_state(),
        }

    def resolve_ws_token(self, token: str) -> LiveViewportRelay | None:
        if not token:
            return None
        with self._lock:
            now = time.monotonic()
            for tok_key, (pid, exp) in list(self._tokens.items()):
                if hmac.compare_digest(tok_key, token):
                    if exp < now:
                        self._tokens.pop(tok_key, None)
                        return None
                    relay = self._relays.get(pid)
                    return relay if (relay and relay.is_alive) else None
        return None

    def get(self, profile_id: str) -> LiveViewportRelay | None:
        with self._lock:
            relay = self._relays.get(profile_id)
            if relay is not None and not relay.is_alive:
                relay.close()
                self._relays.pop(profile_id, None)
                return None
            return relay

    def stop(self, profile_id: str) -> None:
        with self._lock:
            relay = self._relays.pop(profile_id, None)
            dead_tokens = [k for k, (pid, _) in self._tokens.items() if pid == profile_id]
            for k in dead_tokens:
                self._tokens.pop(k, None)
        if relay is not None:
            relay.close()

    def stop_if_idle(self, profile_id: str) -> bool:
        with self._lock:
            relay = self._relays.get(profile_id)
            if relay is None:
                return True
            if relay.is_alive and relay.has_ws_clients:
                return False
            self._relays.pop(profile_id, None)
            dead_tokens = [k for k, (pid, _) in self._tokens.items() if pid == profile_id]
            for k in dead_tokens:
                self._tokens.pop(k, None)
        relay.close()
        return True

    def ensure_passive_ready(self, profile_id: str, profile_dir: Path, *, wait_client_ms: int = 160) -> LiveViewportRelay | None:
        """Pre-warm passive screencast relay and briefly wait for a UI WebSocket client if attaching."""
        try:
            relay = self.get_or_create(profile_id, profile_dir, passive=True)
        except Exception:
            return None
        if wait_client_ms <= 0:
            return relay
        with self._lock:
            if not relay._ws_attach_pending:
                return relay
            relay._ws_attach_pending = False
        if not relay.has_ws_clients:
            deadline = time.monotonic() + (wait_client_ms / 1000.0)
            while time.monotonic() < deadline:
                if relay.has_ws_clients or not relay.is_alive:
                    break
                time.sleep(0.015)
        return relay

    def get_last_cursor(self, profile_id: str, max_age_s: float = 20.0) -> dict[str, Any] | None:
        relay = self.get(profile_id)
        if relay is None:
            return None
        with relay._frame_cond:
            lc = relay._last_cursor
        if lc is not None and (time.monotonic() - lc[1]) <= max_age_s:
            return dict(lc[0])
        return None

    def on_cdp_cursor(self, profile_dir_str: str, x: float, y: float, vw: float, vh: float, pressed: bool) -> None:
        try:
            target_path = Path(profile_dir_str).resolve()
        except Exception:
            return
        with self._lock:
            relays = list(self._relays.values())
        for r in relays:
            if r.is_alive and r.profile_dir.resolve() == target_path:
                r.broadcast_cursor(x, y, vw, vh, pressed)

    def on_cdp_activity(self, profile_dir_str: str, op_name: str = "") -> None:
        try:
            target_path = Path(profile_dir_str).resolve()
        except Exception:
            return
        with self._lock:
            relays = list(self._relays.values())
        for r in relays:
            if r.is_alive and r.profile_dir.resolve() == target_path:
                fn = getattr(r, "broadcast_activity", None)
                if callable(fn):
                    fn(op_name)


live_manager = LiveViewportManager()
cdp.register_cursor_listener(live_manager.on_cdp_cursor)
cdp.register_activity_listener(live_manager.on_cdp_activity)
