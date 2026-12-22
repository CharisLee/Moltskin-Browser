"""Page-level CDP control & live viewport streaming routes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from weakref import WeakValueDictionary
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from moltskin.input_mode import parse_request_input_mode

from ..core import cdp, cdp_async, live_view, profile_helpers, social_ops
from ..core.profile_helpers import _raise_cdp_error

router = APIRouter()


def _payload_input_mode(body: dict[str, Any] | None) -> str:
    try:
        return parse_request_input_mode(body, default="auto")
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_INPUT_MODE", "message": str(exc)}) from exc


def _running_chromium_dir(profile_id: str):
    return profile_helpers._running_chromium_dir(profile_id)


@router.get("/api/v1/profiles/{profile_id}/cdp")
def get_profile_cdp_endpoint(profile_id: str, timeout: float = 5.0):
    """Return the loopback CDP endpoint for Playwright, browser-use, or Stagehand."""
    directory = _running_chromium_dir(profile_id)
    try:
        port, ws_path = cdp.read_devtools_endpoint(
            directory, timeout=max(0.2, min(float(timeout), 30.0))
        )
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)
    ws_url = f"ws://127.0.0.1:{port}{ws_path}"
    http_url = f"http://127.0.0.1:{port}"
    return {
        "data": {
            "profile_id": profile_id,
            "port": port,
            "ws_path": ws_path,
            "cdp_url": ws_url,
            "ws_url": ws_url,
            "http_url": http_url,
        }
    }


@router.get("/api/v1/profiles/{profile_id}/pages")
async def list_profile_pages(profile_id: str):
    directory = _running_chromium_dir(profile_id)
    try:
        return {"data": {"pages": await cdp_async.dispatch("list_pages", directory)}}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages", status_code=201)
async def create_profile_page(profile_id: str, payload: dict[str, Any] | None = None):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    url = str(body.get("url") or "about:blank")
    background = bool(body.get("background", False))
    try:
        return {"data": await cdp_async.dispatch("new_page", directory, url=url, background=background)}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/activate")
async def activate_profile_page(profile_id: str, payload: dict[str, Any] | None = None):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    try:
        return {"data": await cdp_async.dispatch("activate_page", directory, target_id=str(body.get("target_id") or ""))}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.delete("/api/v1/profiles/{profile_id}/pages/{target_id}")
async def close_profile_page(profile_id: str, target_id: str):
    directory = _running_chromium_dir(profile_id)
    try:
        return {"data": await cdp_async.dispatch("close_page", directory, target_id)}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/navigate")
async def navigate_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "navigate",
                directory,
                str(payload.get("url") or ""),
                target_id=str(payload.get("target_id") or ""),
                wait_until=str(payload.get("wait_until") or "load"),
                timeout=float(payload.get("timeout") or 30.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/snapshot")
async def snapshot_profile_page(profile_id: str, payload: dict[str, Any] | None = None):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    try:
        return {
            "data": await cdp_async.dispatch(
                "snapshot",
                directory,
                target_id=str(body.get("target_id") or ""),
                max_elements=int(body.get("max_elements") or 120),
                include_text=bool(body.get("include_text", True)),
                text_offset=body.get("text_offset", 0),
                requested_fields=body.get("requested_fields"),
                scope=str(body.get("scope") or "all"),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/click")
async def click_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    selector = payload.get("selector")
    x = payload.get("x")
    y = payload.get("y")
    dialog = payload.get("dialog")
    try:
        return {
            "data": await cdp_async.dispatch(
                "click",
                directory,
                str(selector) if selector is not None else None,
                x=float(x) if x is not None else None,
                y=float(y) if y is not None else None,
                target_id=str(payload.get("target_id") or ""),
                button=str(payload.get("button") or "left"),
                click_count=int(payload.get("click_count") or 1),
                humanize_input=_payload_input_mode(payload),
                speed=float(payload.get("speed") or 1.0),
                dialog=str(dialog) if dialog is not None else None,
                prompt_text=str(payload.get("prompt_text") or ""),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/fill")
async def fill_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "fill",
                directory,
                str(payload.get("selector") or ""),
                str(payload.get("value") if payload.get("value") is not None else ""),
                target_id=str(payload.get("target_id") or ""),
                clear=bool(payload.get("clear", True)),
                submit=bool(payload.get("submit", False)),
                humanize_input=_payload_input_mode(payload),
                speed=float(payload.get("speed") or 1.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/upload")
async def upload_profile_page_files(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    raw_files = payload.get("files") or payload.get("file_paths") or []
    if isinstance(raw_files, str):
        raw_files = [raw_files]
    resolved_files: list[str] = []
    for item in raw_files:
        s = str(item or "").strip()
        if not s:
            continue
        if s.startswith("/api/v1/social-ops/media/"):
            resolved_files.extend(social_ops.resolve_media_local_paths([s]))
        else:
            resolved_files.append(s)
    try:
        return {
            "data": await cdp_async.dispatch(
                "set_file_input",
                directory,
                resolved_files,
                selector=str(payload.get("selector") or "input[type='file']"),
                target_id=str(payload.get("target_id") or ""),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/press")
async def press_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "press_key",
                directory,
                str(payload.get("key") or ""),
                target_id=str(payload.get("target_id") or ""),
                humanize_input=_payload_input_mode(payload),
                speed=float(payload.get("speed") or 1.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/dialog")
async def handle_profile_page_dialog(profile_id: str, payload: dict[str, Any] | None = None):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    try:
        return {
            "data": await cdp_async.dispatch(
                "handle_dialog",
                directory,
                accept=bool(body.get("accept", True)),
                prompt_text=str(body.get("prompt_text") or ""),
                target_id=str(body.get("target_id") or ""),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


# Chromium has one download directory per browser context. Different profiles may
# also choose the same directory; a filesystem watcher must not claim their files.
_download_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()


def _download_directory_key(download_dir: str) -> tuple[int, int]:
    directory = Path(download_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    info = directory.stat()
    # A filesystem with no inode numbers conservatively shares a slot per device.
    return info.st_dev, info.st_ino


@asynccontextmanager
async def _download_slot(profile_id: str, download_dir: str | None):
    keys = [("profile", profile_id)]
    if download_dir is not None:
        device, inode = await asyncio.to_thread(_download_directory_key, download_dir)
        keys.append(("dir", f"{device}:{inode}"))
    acquired = []
    try:
        for key in keys:
            lock = _download_locks.setdefault(key, asyncio.Lock())
            try:
                await asyncio.wait_for(lock.acquire(), timeout=1.0)
            except TimeoutError as exc:
                raise HTTPException(409, detail={
                    "code": "DOWNLOAD_BUSY", "message": "Another download is active for this browser or directory",
                }) from exc
            acquired.append(lock)
        yield
    finally:
        for lock in reversed(acquired):
            lock.release()


class _DownloadScopeResponse(Response):
    """Keep the CDP download override alive until the caller exits its HTTP stream."""

    def __init__(self, profile_id: str, profile_dir: Path, download_dir: str):
        super().__init__(media_type="application/x-moltskin-download-scope")
        del self.headers["content-length"]
        self.profile_id = profile_id
        self.profile_dir = profile_dir
        self.download_dir = Path(download_dir).expanduser().resolve()

    async def __call__(self, scope, receive, send):
        async with _download_slot(self.profile_id, str(self.download_dir)):
            try:
                async with cdp_async.AsyncCDPBrowserSession(self.profile_dir) as session:
                    await session.call("Browser.setDownloadBehavior", {
                        "behavior": "allow", "downloadPath": str(self.download_dir),
                    })
                    await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
                    await send({"type": "http.response.body", "body": b"ready-v1\n", "more_body": True})
                    while (await receive())["type"] != "http.disconnect":
                        pass
            except cdp.CDPError as exc:
                _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/download-dir")
async def set_profile_download_dir(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    dl_dir = str(payload.get("download_dir") or "").strip()
    if not dl_dir:
        raise HTTPException(422, detail={"code": "MISSING_DOWNLOAD_DIR", "message": "download_dir 不能为空"})
    behavior = str(payload.get("behavior") or "allow")
    if payload.get("scope") == "callback-v1":
        if behavior.strip() != "allow":
            raise HTTPException(422, detail={
                "code": "INVALID_BEHAVIOR", "message": "Callback download scopes require allow",
            })
        return _DownloadScopeResponse(profile_id, directory, dl_dir)
    try:
        async with _download_slot(profile_id, dl_dir if behavior.strip() in ("allow", "allowAndName") else None):
            return {
                "data": await cdp_async.dispatch(
                    "set_download_dir", directory, dl_dir, behavior=behavior,
                )
            }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/download")
async def download_from_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    dl_dir = str(payload.get("download_dir") or "").strip()
    if not dl_dir:
        raise HTTPException(422, detail={"code": "MISSING_DOWNLOAD_DIR", "message": "download_dir 不能为空"})
    selector = payload.get("selector")
    x = payload.get("x")
    y = payload.get("y")
    try:
        async with _download_slot(profile_id, dl_dir):
            return {
                "data": await cdp_async.dispatch(
                    "download_click",
                    directory,
                    str(selector) if selector is not None else None,
                    download_dir=dl_dir,
                    x=float(x) if x is not None else None,
                    y=float(y) if y is not None else None,
                    target_id=str(payload.get("target_id") or ""),
                    humanize_input=_payload_input_mode(payload),
                    speed=float(payload.get("speed") or 1.0),
                    timeout=float(payload.get("timeout") or 30.0),
                )
            }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/cdp")
async def call_profile_raw_cdp(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "raw_cdp",
                directory,
                str(payload.get("method") or ""),
                payload.get("params") if isinstance(payload.get("params"), dict) else None,
                target_id=str(payload.get("target_id") or ""),
                browser_level=bool(payload.get("browser_level", False)),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/evaluate")
async def evaluate_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "evaluate",
                directory,
                str(payload.get("expression") or ""),
                target_id=str(payload.get("target_id") or ""),
                isolated=bool(payload.get("isolated", False)),
                await_promise=bool(payload.get("await_promise", True)),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/screenshot")
async def screenshot_profile_page(profile_id: str, payload: dict[str, Any] | None = None):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    try:
        return {
            "data": await cdp_async.dispatch(
                "screenshot",
                directory,
                target_id=str(body.get("target_id") or ""),
                full_page=bool(body.get("full_page", False)),
                image_format=str(body.get("format") or "png"),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/move")
async def move_profile_mouse(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    if payload.get("x") is None or payload.get("y") is None:
        raise HTTPException(422, detail={"code": "MISSING_COORDS", "message": "move 需要提供 x 和 y 坐标"})
    try:
        return {
            "data": await cdp_async.dispatch(
                "move_mouse",
                directory,
                float(payload["x"]),
                float(payload["y"]),
                target_id=str(payload.get("target_id") or ""),
                humanize_input=_payload_input_mode(payload),
                speed=float(payload.get("speed") or 1.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/live/session")
def create_profile_live_ws_session(profile_id: str, payload: dict[str, Any] | None = Body(default=None)):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    target_id = str(body.get("target_id") or "")
    stage_width = int(body.get("width") or 0)
    stage_height = int(body.get("height") or 0)
    dpr = float(body.get("dpr") or 1.0)
    quality = int(body.get("quality") or 78)
    passive = bool(body.get("passive", False))
    try:
        data = live_view.live_manager.create_ws_session(
            profile_id,
            directory,
            target_id=target_id,
            stage_width=stage_width,
            stage_height=stage_height,
            dpr=dpr,
            quality=quality,
            passive=passive,
        )
        return {"data": data}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.get("/api/v1/profiles/{profile_id}/live/stream")
def stream_profile_live_view(profile_id: str, request: Request, target_id: str = ""):
    directory = _running_chromium_dir(profile_id)
    try:
        relay = live_view.live_manager.get_or_create(profile_id, directory, target_id=target_id)
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)

    def _event_stream():
        last_seq = 0
        last_meta_push = 0.0
        try:
            init_state = relay.snapshot_state()
            yield f"event: meta\ndata: {json.dumps(init_state, ensure_ascii=False)}\n\n"
            while relay.is_alive:
                frame = relay.wait_frame(last_seq, timeout=0.6)
                if frame is not None:
                    last_seq = frame["seq"]
                    yield f"event: frame\ndata: {json.dumps(frame, ensure_ascii=False)}\n\n"
                now = time.monotonic()
                if now - last_meta_push >= 2.0:
                    last_meta_push = now
                    try:
                        state = relay.snapshot_state()
                        yield f"event: meta\ndata: {json.dumps(state, ensure_ascii=False)}\n\n"
                    except cdp.CDPError:
                        break
        except GeneratorExit:
            pass
        finally:
            if not relay.is_alive:
                live_view.live_manager.stop(profile_id)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/v1/profiles/{profile_id}/live/input")
def relay_profile_live_input(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        relay = live_view.live_manager.get_or_create(
            profile_id,
            directory,
            target_id=str(payload.get("target_id") or ""),
        )
        events = payload.get("events")
        if not isinstance(events, list):
            events = [payload]
        sent = relay.dispatch_events(events)
        return {"data": {"sent": sent, "target_id": relay.target_id}}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/live/control")
def control_profile_live_view(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    action = str(payload.get("action") or "").strip()
    if not action:
        raise HTTPException(422, detail={"code": "MISSING_ACTION", "message": "缺少控制动作"})
    try:
        relay = live_view.live_manager.get_or_create(
            profile_id,
            directory,
            target_id=str(payload.get("target_id") or ""),
        )
        state = relay.control(action, payload)
        return {"data": state}
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.delete("/api/v1/profiles/{profile_id}/live")
def stop_profile_live_view(profile_id: str, force: bool = False):
    if force:
        live_view.live_manager.stop(profile_id)
    else:
        live_view.live_manager.stop_if_idle(profile_id)
    return {"data": {"stopped": True}}


@router.post("/api/v1/profiles/{profile_id}/pages/hover")
async def hover_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    selector = payload.get("selector")
    x = payload.get("x")
    y = payload.get("y")
    try:
        return {
            "data": await cdp_async.dispatch(
                "hover",
                directory,
                str(selector) if selector is not None else None,
                x=float(x) if x is not None else None,
                y=float(y) if y is not None else None,
                target_id=str(payload.get("target_id") or ""),
                humanize_input=_payload_input_mode(payload),
                speed=float(payload.get("speed") or 1.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/drag")
async def drag_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    src_sel = payload.get("source_selector")
    tgt_sel = payload.get("target_selector")
    sx, sy = payload.get("source_x"), payload.get("source_y")
    tx, ty = payload.get("target_x"), payload.get("target_y")
    try:
        return {
            "data": await cdp_async.dispatch(
                "drag",
                directory,
                source_selector=str(src_sel) if src_sel else None,
                target_selector=str(tgt_sel) if tgt_sel else None,
                source_x=float(sx) if sx is not None else None,
                source_y=float(sy) if sy is not None else None,
                target_x=float(tx) if tx is not None else None,
                target_y=float(ty) if ty is not None else None,
                target_id=str(payload.get("target_id") or ""),
                humanize_input=_payload_input_mode(payload),
                speed=float(payload.get("speed") or 1.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/scroll")
async def scroll_profile_page(profile_id: str, payload: dict[str, Any] | None = None):
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    selector = body.get("selector")
    x = body.get("x")
    y = body.get("y")
    try:
        return {
            "data": await cdp_async.dispatch(
                "scroll",
                directory,
                delta_x=float(body.get("delta_x", 0.0)),
                delta_y=float(body.get("delta_y", 600.0)),
                selector=str(selector) if selector else None,
                x=float(x) if x is not None else None,
                y=float(y) if y is not None else None,
                target_id=str(body.get("target_id") or ""),
                humanize_input=_payload_input_mode(body),
                speed=float(body.get("speed") or 1.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/wait")
async def wait_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "wait_for",
                directory,
                selector=str(payload.get("selector") or ""),
                text=str(payload.get("text") or ""),
                url_contains=str(payload.get("url_contains") or ""),
                state=str(payload.get("state") or "visible"),
                timeout=float(payload.get("timeout") or 15.0),
                target_id=str(payload.get("target_id") or ""),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/history")
async def history_profile_page(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        return {
            "data": await cdp_async.dispatch(
                "navigate_history",
                directory,
                str(payload.get("action") or "back"),
                target_id=str(payload.get("target_id") or ""),
                timeout=float(payload.get("timeout") or 15.0),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)


@router.post("/api/v1/profiles/{profile_id}/pages/capture-network")
async def capture_profile_page_network(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    raw_pats = payload.get("url_patterns") or []
    if isinstance(raw_pats, str):
        raw_pats = [raw_pats]
    try:
        return {
            "data": await cdp_async.dispatch(
                "capture_network_json",
                directory,
                str(payload.get("url") or ""),
                [str(p) for p in raw_pats if str(p).strip()],
                target_id=str(payload.get("target_id") or ""),
                timeout=float(payload.get("timeout") or 8.0),
                min_captures=int(payload.get("min_captures") or 1),
                max_captures=int(payload.get("max_captures") or 6),
                settle_seconds=float(payload.get("settle_seconds") if payload.get("settle_seconds") is not None else 0.35),
            )
        }
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)
