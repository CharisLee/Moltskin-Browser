"""Moltskin 本地服务（纯自研 Moltskin Chromium 单内核）。

启动：
    .venv/bin/uvicorn moltskin.services.core.main:app --host 127.0.0.1 --port 8765
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import sys
from threading import Event, Thread

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from moltskin import __version__

from . import (
    bitbrowser_compat,
    cdp,
    config,
    cookies as cookie_store,
    db,
    extensions_loader,
    launcher,
    memory_governor,
    observation,
    proxy_checker,
    scheduler,
    secret_store,
    selftest,
    task_state,
    updater,
    workspace_defaults,
)
from .profile_helpers import (
    PANEL_CSP,
    _SAFE_CACHE_RELPATHS,
    _check_chromium_proxy,
    _check_engine_options,
    _dir_size_bytes,
    _is_email_profile_row,
    _is_loopback_client,
    _js_platform_for_preset,
    _normalize_modules,
    _parse_chromium_screen,
    _parse_chromium_webgl,
    _preview_from_fields,
    _raise_cdp_error,
    _running_chromium_dir,
    _set_profile_module,
    _ua_os,
    _validate_badge_color,
    _validate_bound_email_profile,
    _validate_bound_sms_phone,
    chromium_fingerprint_preview,
    get_profile_row,
    new_id,
    profile_query,
    raise_launch_error,
    serialize_profile,
    serialize_proxy,
)
from .schemas import (
    PROFILE_FORMAT_VERSION,
    AccessPolicy,
    BatchRequest,
    ChromiumPresetRequest,
    ChromiumWindowSettings,
    Engine,
    FontPolicy,
    GeolocationPolicy,
    GroupCreate,
    GroupUpdate,
    ImportedProfile,
    ImportedProxy,
    NewProfile,
    PlatformPreviewRequest,
    PlatformPreviewSettings,
    PresetPreviewRequest,
    ProfileCreate,
    ProfileReorderRequest,
    ProfileUpdate,
    ProxyCreate,
    ProxyUpdate,
    StartupPage,
    TrashBatchRequest,
    WebrtcPolicy,
    WorkbenchLocationRequest,
)
from .security import (
    authorize_api_request,
    get_token,
    is_allowed_host,
    is_allowed_origin,
    resolve_bearer_token,
    verify_token_constant_time,
    workbench_signature,
)

# ---------------------------------------------------------------------------
# 应用
# ---------------------------------------------------------------------------


def reap_loop(stop_event: Event) -> None:
    while not stop_event.wait(15):
        try:
            cleaned = launcher.reap_stale()
            if cleaned:
                db.log("session.reap", None, {"count": cleaned})
        except Exception:  # noqa: BLE001 - 后台巡检不能影响服务
            pass


def macos_window_close_loop(stop_event: Event) -> None:
    """Auto-quit macOS profile Chromium processes once their last window is closed."""
    if sys.platform != "darwin":
        return
    while not stop_event.wait(1.2):
        try:
            launcher.check_closed_macos_windows()
        except Exception:  # noqa: BLE001 - 后台巡检不能影响服务
            pass


def proxy_health_loop(stop_event: Event) -> None:
    """Periodically re-check proxies that have gone stale."""
    while not stop_event.wait(30):
        minutes = int(db.get_setting("proxy_health_check_minutes", 30) or 0)
        if minutes <= 0:
            continue
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
        with db.session() as conn:
            rows = conn.execute(
                "SELECT * FROM proxies WHERE last_checked_at IS NULL OR last_checked_at < ?",
                (cutoff,),
            ).fetchall()
        for row in rows:
            if stop_event.is_set():
                break
            try:
                proxy_checker.check_and_save(dict(row))
            except Exception:  # noqa: BLE001 - 后台巡检失败不应影响服务
                pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    db.init_db()
    task_state.recover_interrupted()
    if os.environ.get("MOLTSKIN_SEED_DEFAULTS") == "1":
        workspace_defaults.ensure_default_workspace()
    get_token()
    launcher.cleanup_orphans()
    launcher.cleanup_browser_orphans()
    migrated = cookie_store.migrate_all_plaintext_cookies(
        config.PROFILES_DIR, is_running=launcher.chromium.chromium_owns_directory
    )
    if migrated["cookies_migrated"]:
        db.log("security.cookies_migrated", None, migrated)
    extensions_loader.run_startup_hooks(app)
    stop_event = Event()
    health_thread = Thread(target=proxy_health_loop, args=(stop_event,), daemon=True)
    health_thread.start()
    Thread(target=reap_loop, args=(stop_event,), daemon=True).start()
    if sys.platform == "darwin" and not os.environ.get("PYTEST_CURRENT_TEST"):
        Thread(target=macos_window_close_loop, args=(stop_event,), daemon=True).start()
    scheduler.start(stop_event)
    memory_governor.start()
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        from . import default_browser

        default_browser.seed_default_browser_on_startup()
        if db.get_setting(default_browser.SETTING_AUTO_OPEN, False) and not config.FORCE_HEADLESS:
            def _auto_open_default() -> None:
                import time as _t

                _t.sleep(1.5)
                try:
                    default_browser.launch_default_browser(focus=True, actor="startup-auto-open")
                except Exception:  # noqa: BLE001
                    pass

            Thread(target=_auto_open_default, daemon=True).start()
        bitbrowser_compat.bridge.sync_from_db()
        if db.get_setting("direct_ip_probe_enabled", True):
            proxy_checker.warm_direct_ip_async()
    try:
        yield
    finally:
        stop_event.set()
        extensions_loader.run_shutdown_hooks(app)
        bitbrowser_compat.bridge.stop()
        memory_governor.stop()
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                launcher.stop_all_active(actor="daemon-shutdown")
            except Exception:  # noqa: BLE001
                pass


app = FastAPI(title="Moltskin", version=__version__, lifespan=lifespan)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    expected_tok = get_token()
    auth = request.headers.get("authorization", "")
    query_tok = (
        request.query_params.get("token", "")
        if request.method in ("GET", "HEAD")
        and path.startswith(("/api/v1/social-ops/media/", "/api/v1/social-ops/evidence/"))
        else ""
    )
    is_sms_webhook = False
    if path == "/api/v1/sms-inbox/webhook" and request.method == "POST":
        from . import sms_otp

        wh_key = request.query_params.get("key", "") or request.headers.get("x-webhook-key", "")
        is_sms_webhook = sms_otp.verify_webhook_secret_value(wh_key)

    has_query_auth = verify_token_constant_time(query_tok, expected_tok)
    auth_ctx, auth_err = resolve_bearer_token(auth)
    has_valid_auth = (auth_ctx is not None) or has_query_auth or is_sms_webhook

    # 1. Anti-DNS-Rebinding Host header validation
    host_header = request.headers.get("host", "")
    if not is_allowed_host(host_header, authenticated_api=path.startswith("/api/v1") and has_valid_auth):
        return JSONResponse(
            status_code=403,
            content={"error": {"code": "HOST_NOT_ALLOWED", "message": "非法的 Host 请求头"}},
        )

    # 2. Cross-origin protection for browser-initiated requests
    origin_header = request.headers.get("origin", "")
    if origin_header and not is_allowed_origin(origin_header):
        return JSONResponse(
            status_code=403,
            content={"error": {"code": "ORIGIN_NOT_ALLOWED", "message": "禁止跨站 Origin 访问本地服务"}},
        )

    # 3. Constant-time Bearer token & scoped ACL gate for /api/v1/*
    if path.startswith("/api/v1") and path != "/api/v1/health":
        if not has_valid_auth:
            err_code = auth_err or "UNAUTHORIZED"
            err_msg = {
                "TOKEN_EXPIRED": "token 已过期，请重新签发",
                "TOKEN_REVOKED": "token 已被撤销",
            }.get(err_code, "token 无效")
            return JSONResponse(
                status_code=401,
                content={"error": {"code": err_code, "message": err_msg}},
            )
        if auth_ctx is not None:
            request.state.auth = auth_ctx
            json_body = None
            if (
                auth_ctx.profile_ids
                and not auth_ctx.is_master
                and "admin" not in auth_ctx.scopes
                and request.method.upper() in ("POST", "PUT", "PATCH", "DELETE")
            ):
                ctype = (request.headers.get("content-type") or "").lower()
                if "json" in ctype or not ctype:
                    raw_body = await request.body()
                    if raw_body and raw_body.strip():
                        try:
                            json_body = json.loads(raw_body)
                        except (UnicodeDecodeError, ValueError):
                            json_body = None
            allowed, deny_code, deny_msg, req_scope = authorize_api_request(
                auth_ctx,
                request.method,
                path,
                query_params=dict(request.query_params) if request.query_params else None,
                json_body=json_body,
            )
            if not allowed:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": {
                            "code": deny_code,
                            "message": deny_msg,
                            "required_scope": req_scope,
                        }
                    },
                )

    # 4. Track external AI Agent ownership on /api/v1/profiles/{id}/...
    agent_hdr = request.headers.get("x-moltskin-agent", "").strip()
    if agent_hdr and path.startswith("/api/v1/profiles/"):
        parts = [p for p in path.split("/") if p]
        # parts: ['api', 'v1', 'profiles', '<profile_id>', ...]
        if len(parts) >= 4 and parts[3].startswith("pf_"):
            pid = parts[3]
            action = "/".join(parts[4:]) if len(parts) > 4 else request.method.lower()
            if action == "stop":
                memory_governor.clear_agent_control(pid)
            elif action != "status":
                memory_governor.record_agent_control(pid, agent_hdr, action)

    response = await call_next(request)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if path == "/" or path.startswith("/api/v1"):
        response.headers.setdefault("Cache-Control", "no-store")
    if path.startswith("/api/v1"):
        response.headers.setdefault("X-Moltskin-Version", __version__)
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        error = detail
    else:
        error = {"code": "HTTP_ERROR", "message": str(detail)}
    return JSONResponse(status_code=exc.status_code, content={"error": error})


@app.exception_handler(task_state.TaskConflict)
async def task_conflict_handler(request: Request, exc: task_state.TaskConflict):
    return JSONResponse(status_code=409, content={"error": {"code": "TASK_CONFLICT", "message": str(exc)}})


@app.exception_handler(memory_governor.ProfileBusy)
async def profile_busy_handler(request: Request, exc: memory_governor.ProfileBusy):
    return JSONResponse(status_code=409, content={"error": {"code": "PROFILE_BUSY", "message": str(exc)}})


@app.exception_handler(cookie_store.CookieQueueError)
async def cookie_queue_error_handler(request: Request, exc: cookie_store.CookieQueueError):
    return JSONResponse(status_code=409, content={"error": {"code": exc.code, "message": str(exc)}})


@app.exception_handler(cookie_store.CookieImportError)
async def cookie_import_error_handler(request: Request, exc: cookie_store.CookieImportError):
    return JSONResponse(status_code=422, content={"error": {"code": "INVALID_COOKIES", "message": str(exc)}})


@app.exception_handler(secret_store.MasterKeyUnavailableError)
async def master_key_unavailable_handler(request: Request, exc: secret_store.MasterKeyUnavailableError):
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "MASTER_KEY_UNAVAILABLE",
                "reason": exc.reason,
                "backend": exc.backend,
                "message": str(exc),
            }
        },
    )


@app.exception_handler(db.DatabaseCorruptionError)
async def database_corruption_handler(request: Request, exc: db.DatabaseCorruptionError):
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "DATABASE_CORRUPTED",
                "db_path": exc.db_path,
                "detail": exc.detail,
                "healthy_backups": exc.healthy_backups,
                "message": str(exc),
            }
        },
    )


@app.exception_handler(db.DatabaseBackupError)
async def database_backup_handler(request: Request, exc: db.DatabaseBackupError):
    return JSONResponse(
        status_code=503,
        content={
            "error": {
                "code": "DATABASE_BACKUP_FAILED",
                "db_path": exc.db_path,
                "detail": exc.detail,
                "healthy_backups": exc.healthy_backups,
                "message": str(exc),
            }
        },
    )




@app.post("/api/v1/system/prepare-quit")
def prepare_system_quit():
    return {"data": launcher.stop_all_active(actor="app-quit")}


@app.get("/api/v1/system/update/status")
def get_system_update_status():
    return {"data": updater.manager.current_info()}


@app.post("/api/v1/system/update/check")
def check_system_update():
    try:
        return {"data": updater.manager.check_for_updates()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            502,
            detail={"code": "UPDATE_CHECK_FAILED", "message": f"检查新版本失败，请确认网络可访问 GitHub（{exc}）"},
        ) from exc


@app.post("/api/v1/system/update/install")
def install_system_update():
    try:
        return {"data": updater.manager.start_install()}
    except ValueError as exc:
        raise HTTPException(409, detail={"code": "UPDATE_NOT_AVAILABLE", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "UPDATE_INSTALL_FAILED", "message": str(exc)}) from exc




# ---------------------------------------------------------------------------
# 模块化业务域 APIRouter（已拆至 moltskin/services/routers/）
# ---------------------------------------------------------------------------

from ..routers import ALL_ROUTERS as _MOLTSKIN_DOMAIN_ROUTERS
from ..routers import profiles_routes as _profiles_routes
from ..routers import profiles_runtime as _profiles_runtime
from ..routers import static_web as _static_web
from ..routers.profiles_routes import (
    batch_profiles,
    create_profile,
    delete_profile,
    duplicate_profile,
    get_profile,
    list_profiles,
    update_profile,
)
from ..routers.profiles_runtime import (
    clear_profiles_cache,
    launch_profile,
    profile_status,
    self_test,
    stop_profile,
    verify_profile,
)
from ..routers.static_web import WORKBENCH_UNAVAILABLE, index, runtime_page, session_workbench

for _core_router in (_static_web.router, _profiles_routes.router, _profiles_runtime.router):
    app.include_router(_core_router)

for _domain_router in _MOLTSKIN_DOMAIN_ROUTERS:
    app.include_router(_domain_router)

extensions_loader.mount_all_extensions(app)

__all__ = [
    "PANEL_CSP",
    "PROFILE_FORMAT_VERSION",
    "WORKBENCH_UNAVAILABLE",
    "AccessPolicy",
    "BatchRequest",
    "ChromiumPresetRequest",
    "ChromiumWindowSettings",
    "Engine",
    "FontPolicy",
    "GeolocationPolicy",
    "GroupCreate",
    "GroupUpdate",
    "ImportedProfile",
    "ImportedProxy",
    "NewProfile",
    "PlatformPreviewRequest",
    "PlatformPreviewSettings",
    "PresetPreviewRequest",
    "ProfileCreate",
    "ProfileReorderRequest",
    "ProfileUpdate",
    "ProxyCreate",
    "ProxyUpdate",
    "StartupPage",
    "TrashBatchRequest",
    "WebrtcPolicy",
    "WorkbenchLocationRequest",
    "_SAFE_CACHE_RELPATHS",
    "_check_chromium_proxy",
    "_check_engine_options",
    "_dir_size_bytes",
    "_is_email_profile_row",
    "_is_loopback_client",
    "_js_platform_for_preset",
    "_normalize_modules",
    "_parse_chromium_screen",
    "_parse_chromium_webgl",
    "_preview_from_fields",
    "_raise_cdp_error",
    "_running_chromium_dir",
    "_set_profile_module",
    "_ua_os",
    "_validate_badge_color",
    "_validate_bound_email_profile",
    "_validate_bound_sms_phone",
    "app",
    "batch_profiles",
    "cdp",
    "chromium_fingerprint_preview",
    "clear_profiles_cache",
    "create_profile",
    "delete_profile",
    "duplicate_profile",
    "get_profile",
    "get_profile_row",
    "get_token",
    "index",
    "launch_profile",
    "list_profiles",
    "new_id",
    "observation",
    "profile_query",
    "profile_status",
    "proxy_checker",
    "raise_launch_error",
    "runtime_page",
    "self_test",
    "selftest",
    "serialize_profile",
    "serialize_proxy",
    "session_workbench",
    "stop_profile",
    "update_profile",
    "verify_profile",
    "workbench_signature",
]
