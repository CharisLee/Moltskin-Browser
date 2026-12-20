"""Control panel HTML shell, session workbench, runtime page, and static web asset routes."""

from __future__ import annotations

from html import escape
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from ..core import (
    cdp,
    config,
    db,
    ecommerce_ops,
    extensions_loader,
    platform_preview,
    social_accounts,
    vault as secret_vault,
    web_templates,
    workbench_location,
)
from ..core.profile_helpers import PANEL_CSP, _is_loopback_client
from ..core.schemas import PlatformPreviewRequest, WorkbenchLocationRequest
from ..core.security import get_token, workbench_signature

router = APIRouter(tags=["web"])

@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    html = web_templates.render_index_html()
    # Never auto-inject the master Bearer token into HTML served to non-loopback clients
    # (prevents accidental credential exposure if someone overrides MOLTSKIN_HOST=0.0.0.0).
    injected_token = get_token() if _is_loopback_client(request) else ""
    return HTMLResponse(
        html.replace("__MOLTSKIN_TOKEN__", injected_token),
        headers={"Cache-Control": "no-store", "Content-Security-Policy": PANEL_CSP},
    )




@router.get("/runtime.html", response_class=HTMLResponse)
def runtime_page(request: Request):
    nonce = secrets.token_urlsafe(16)
    template = (config.WEB_DIR / "runtime.html").read_text(encoding="utf-8")
    http_ua = request.headers.get("user-agent") or "请求未提供"
    html = template.replace("__HTTP_USER_AGENT__", escape(http_ua)).replace("__CSP_NONCE__", nonce)
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store",
        "Vary": "User-Agent",
        "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                                   "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "Referrer-Policy": "no-referrer",
    })


WORKBENCH_UNAVAILABLE = "此工作台链接无效或会话已结束，请从当前环境重新打开。"


def _active_workbench_session(session_id: str, signature: str) -> sqlite3.Row | None:
    if (not re.fullmatch(r"ss_[0-9a-f]{12}", session_id) or not re.fullmatch(r"[0-9a-f]{64}", signature)
            or not hmac.compare_digest(signature, workbench_signature(session_id))):
        return None
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return conn.execute(
            "SELECT p.id, p.name, COALESCE(g.name, '') AS group_name, p.remark, p.engine, "
            "p.social_platform, p.account_username, "
            "CASE WHEN COALESCE(p.totp_secret, '') != '' THEN 1 ELSE 0 END AS has_totp, "
            "s.id AS session_id, s.started_at, s.browser_version, COALESCE(px.name, '系统网络') AS proxy_label "
            "FROM sessions s JOIN profiles p ON p.id=s.profile_id "
            "LEFT JOIN groups g ON g.id=p.group_id LEFT JOIN proxies px ON px.id=p.proxy_id "
            "WHERE s.id=? AND s.id=p.last_session_id AND s.state IN ('starting','running')",
            (session_id,),
        ).fetchone()


@router.get("/workbench/{session_id}/{signature}", response_class=HTMLResponse)
def session_workbench(session_id: str, signature: str):
    nonce = secrets.token_urlsafe(16)
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                                   "img-src 'self'; font-src 'self'; connect-src 'self' https://ipinfo.io https://api64.ipify.org; "
                                   "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    }
    row = _active_workbench_session(session_id, signature)
    if row is None:
        return HTMLResponse(WORKBENCH_UNAVAILABLE, status_code=404, headers=headers)
    ctx_dict = dict(row)
    with db.session() as conn:
        store_gate = ecommerce_ops.build_workbench_store_gate_context(conn, str(row["id"]))
    if store_gate is not None:
        ctx_dict["store_gate"] = store_gate
    (_, _, def_totp), plat_map = secret_vault.resolve_profile_credentials_map(str(row["id"]))
    if def_totp or any(t for (_, _, t) in plat_map.values()):
        ctx_dict["has_totp"] = 1
    context = json.dumps(ctx_dict, ensure_ascii=True).replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    template = (config.WEB_DIR / "workbench.html").read_text(encoding="utf-8")
    html = template.replace("__WORKBENCH_CONTEXT__", context).replace("__CSP_NONCE__", nonce)
    return HTMLResponse(html, headers=headers)




@router.post("/workbench/{session_id}/{signature}/location")
def session_workbench_location(session_id: str, signature: str, payload: WorkbenchLocationRequest):
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    if _active_workbench_session(session_id, signature) is None:
        return JSONResponse({"error": {"message": WORKBENCH_UNAVAILABLE}}, status_code=404, headers=headers)
    return JSONResponse({"data": workbench_location.lookup(payload.ip)}, headers=headers)


@router.get("/workbench/{session_id}/{signature}/totp")
def session_workbench_totp(session_id: str, signature: str):
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    session_row = _active_workbench_session(session_id, signature)
    if session_row is None:
        return JSONResponse({"error": {"message": WORKBENCH_UNAVAILABLE}}, status_code=404, headers=headers)
    (_, _, def_totp), plat_map = secret_vault.resolve_profile_credentials_map(str(session_row["id"]))
    raw_totp = def_totp or next((t for (_, _, t) in plat_map.values() if t), "")
    if not raw_totp:
        return JSONResponse({"error": {"message": "未绑定 2FA 密钥"}}, status_code=404, headers=headers)
    try:
        return JSONResponse({"data": social_accounts.generate_totp(raw_totp)}, headers=headers)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": {"message": str(exc)}}, status_code=422, headers=headers)


@router.post("/api/v1/chromium/platform-preview")
def preview_chromium_platform(payload: PlatformPreviewRequest):
    try:
        readings = platform_preview.measure(platform=payload.preview_platform,
                                            platform_version=payload.preview_platform_version,
                                            architecture=payload.preview_architecture,
                                            chromium_version=payload.chromium_version)
    except platform_preview.PreviewBusy as exc:
        raise HTTPException(429, detail={"code": "PLATFORM_PREVIEW_BUSY", "message": "本地预览正在运行，请稍后重试。"}) from exc
    except ValueError as exc:
        raise HTTPException(503, detail={"code": "CHROMIUM_UNAVAILABLE", "message": str(exc)}) from exc
    except (cdp.CDPError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, detail={"code": "PLATFORM_PREVIEW_FAILED", "message": "无法在本机内核读取预览，请检查所选 Chromium 是否可用。"}) from exc
    return {"data": readings}


@router.get("/favicon.ico")
def favicon():
    return FileResponse(config.WEB_DIR / "favicon-32.png", media_type="image/png")


@router.get("/logo.svg")
def logo():
    return FileResponse(config.WEB_DIR / "logo.svg", media_type="image/svg+xml")


I18N_LANGS = frozenset({
    "zh-TW", "en", "ja", "ko", "ru", "uk", "pt", "vi", "th", "hi",
    "de", "es", "fr", "it", "pl", "tr", "id", "fa", "ar",
})
STYLE_FILES = frozenset({
    "tokens", "layout", "modals", "agent", "rtl",
})
JS_FILES = frozenset({
    "core", "profiles", "profiles-list", "profiles-actions", "profiles-batch",
    "table-import", "proxies", "settings", "team-sync",
    "social-suite", "agent-state", "agent-monitor", "agent-history", "agent-cards", "agent",
    "live-view", "workspaces",
    "ws-scraper", "ws-ecommerce", "ws-ai-web",
    "i18n-patterns", "appearance-usage",
})


@router.get("/i18n.js")
def i18n_js():
    return FileResponse(
        config.WEB_DIR / "i18n.js",
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/i18n/{lang}.json")
def i18n_lang_json(lang: str):
    if lang not in I18N_LANGS:
        raise HTTPException(404)
    path = config.WEB_DIR / "i18n" / f"{lang}.json"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(
        path,
        media_type="application/json; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/styles/{name}.css")
def stylesheet_css(name: str):
    if name not in STYLE_FILES:
        raise HTTPException(404)
    path = config.WEB_DIR / "styles" / f"{name}.css"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(
        path,
        media_type="text/css; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/js/{name}.js")
def script_js(name: str):
    if name not in JS_FILES:
        raise HTTPException(404)
    path = config.WEB_DIR / "js" / f"{name}.js"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(
        path,
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/ext/{ext_id}/styles/{name}.css")
def extension_stylesheet_css(ext_id: str, name: str):
    ext = extensions_loader.get_extension(ext_id)
    if ext is None or name not in ext.stylesheets:
        raise HTTPException(404)
    path = extensions_loader.resolve_extension_web_file(ext, f"styles/{name}.css")
    if path is None:
        raise HTTPException(404)
    return FileResponse(
        path,
        media_type="text/css; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/ext/{ext_id}/js/{name}.js")
def extension_script_js(ext_id: str, name: str):
    ext = extensions_loader.get_extension(ext_id)
    if ext is None or name not in ext.scripts:
        raise HTTPException(404)
    path = extensions_loader.resolve_extension_web_file(ext, f"js/{name}.js")
    if path is None:
        raise HTTPException(404)
    return FileResponse(
        path,
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/browser-favicon.svg")
@router.get("/browser-icon.svg")
def browser_svg(request: Request):
    name = request.url.path.rsplit("/", 1)[-1]
    return FileResponse(config.WEB_DIR / name, media_type="image/svg+xml")


@router.get("/logo.png")
def logo_png():
    return FileResponse(config.WEB_DIR / "logo.png", media_type="image/png")


@router.get("/logo-browser.png")
def logo_browser_png():
    return FileResponse(config.WEB_DIR / "logo-browser.png", media_type="image/png")


@router.get("/chameleon-canopy.webp")
@router.get("/chameleon-scales.webp")
def workspace_image(request: Request):
    return FileResponse(config.WEB_DIR / request.url.path.rsplit("/", 1)[-1], media_type="image/webp")


ILLUSTRATIONS = frozenset({
    "home-hero", "empty-windows", "empty-proxies", "empty-extensions",
    "empty-schedules", "empty-logs", "empty-groups", "agent-hero",
})


@router.get("/illustrations/{name}.webp")
def illustration(name: str):
    if name not in ILLUSTRATIONS:
        raise HTTPException(404)
    return FileResponse(config.WEB_DIR / "illustrations" / f"{name}.webp", media_type="image/webp",
                        headers={"Cache-Control": "public, max-age=86400"})


@router.get("/apple-touch-icon.png")
def apple_touch_icon():
    return FileResponse(config.WEB_DIR / "apple-touch-icon.png", media_type="image/png")


@router.get("/favicon-16.png")
@router.get("/favicon-32.png")
def favicon_png(request: Request):
    name = request.url.path.lstrip("/")
    return FileResponse(config.WEB_DIR / name, media_type="image/png")


@router.get("/assets/agents/{name}.png")
def agent_icon_png(name: str):
    if name not in ("antigravity", "claude", "cursor", "codex"):
        raise HTTPException(404)
    path = config.WEB_DIR / "assets" / "agents" / f"{name}.png"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/assets/brands/{name}.png")
def brand_icon_png(name: str):
    if name not in ("doubao",):
        raise HTTPException(404)
    path = config.WEB_DIR / "assets" / "brands" / f"{name}.png"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


_SAFE_FONT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_FONT_MIME_TYPES: dict[str, str] = {
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}


@router.get("/fonts/{name}")
def font(name: str):
    if (
        not name
        or "/" in name
        or "\\" in name
        or ":" in name
        or ".." in name
        or not _SAFE_FONT_NAME_RE.fullmatch(name)
    ):
        raise HTTPException(404, detail={"code": "FONT_NOT_FOUND", "message": "字体不存在"})
    ext = Path(name).suffix.lower()
    mime = _FONT_MIME_TYPES.get(ext)
    if not mime:
        raise HTTPException(404, detail={"code": "FONT_NOT_FOUND", "message": "字体不存在"})
    fonts_root = (config.WEB_DIR / "fonts").resolve()
    path = (fonts_root / name).resolve()
    if path.parent != fonts_root or not path.is_file():
        raise HTTPException(404, detail={"code": "FONT_NOT_FOUND", "message": "字体不存在"})
    return FileResponse(path, media_type=mime)


