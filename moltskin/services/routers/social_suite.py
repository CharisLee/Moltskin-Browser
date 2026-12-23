"""Social suite routes: TOTP, autofill, human paste, window arrange/sync, bookmarks & Cookie Robot warmup."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from ..core import (
    bookmarks_warmup,
    cdp,
    config,
    db,
    jobs,
    launcher,
    memory_governor,
    profile_helpers,
    social_accounts,
    social_ops,
    vault as secret_vault,
    window_manager,
)
from ..core.profile_helpers import (
    _raise_cdp_error,
    get_profile_row,
    raise_launch_error,
)
from ..core.secret_store import decrypt
from .common import new_id

router = APIRouter()


def _running_chromium_dir(profile_id: str) -> Path:
    return profile_helpers._running_chromium_dir(profile_id)


def _resolve_running_dir_if_alive(profile_id: str) -> Path | None:
    try:
        return _running_chromium_dir(profile_id)
    except HTTPException:
        return None


def _collect_running_targets(requested_ids: list[str] | None = None) -> list[tuple[str, Path]]:
    launcher.reap_stale()
    with db.session() as conn:
        if requested_ids:
            placeholders = ",".join("?" for _ in requested_ids)
            rows = conn.execute(
                f"SELECT id, user_data_dir, headless FROM profiles WHERE id IN ({placeholders}) AND status='running'",
                requested_ids,
            ).fetchall()
            by_id = {r["id"]: r for r in rows}
            ordered = [by_id[pid] for pid in requested_ids if pid in by_id]
        else:
            ordered = conn.execute(
                "SELECT id, user_data_dir, headless FROM profiles WHERE status='running' AND headless=0 ORDER BY last_opened_at ASC"
            ).fetchall()
    targets: list[tuple[str, Path]] = []
    for r in ordered:
        try:
            targets.append((r["id"], config.stored_profile_directory(r["id"], r["user_data_dir"])))
        except Exception:  # noqa: BLE001
            continue
    return targets


def _execute_profile_warmup(
    profile_id: str,
    urls: list[str],
    *,
    dwell_seconds: float = 2.0,
    scroll_rounds: int = 2,
) -> dict[str, Any]:
    with memory_governor.WindowLease(profile_id, "warmup"):
        get_profile_row(profile_id)
        return bookmarks_warmup.warmup_window(
            profile_id, urls, directory=_resolve_running_dir_if_alive(profile_id),
            dwell_seconds=dwell_seconds, scroll_rounds=scroll_rounds,
        )


@router.get("/api/v1/social/platforms")
def list_social_platforms():
    return {
        "data": {
            "platforms": list(social_accounts.SOCIAL_PLATFORMS.values()),
            "warmup_presets": bookmarks_warmup.WARMUP_PRESETS,
        }
    }


@router.post("/api/v1/totp/generate")
def preview_totp_code(payload: dict[str, Any]):
    secret = str(payload.get("secret") or "")
    try:
        return {"data": social_accounts.generate_totp(secret)}
    except social_accounts.TOTPError as exc:
        raise HTTPException(422, detail={"code": "INVALID_TOTP_SECRET", "message": str(exc)}) from exc


@router.get("/api/v1/profiles/{profile_id}/totp")
def get_profile_totp(profile_id: str, platform: str = ""):
    row = get_profile_row(profile_id)
    (_, _, default_totp), plat_map = secret_vault.resolve_profile_credentials_map(profile_id)
    raw_secret = ""
    if platform:
        try:
            plist = social_accounts.parse_platforms(platform)
        except ValueError:
            plist = []
        if plist and plist[0] in plat_map:
            raw_secret = plat_map[plist[0]][2]
    if not raw_secret:
        raw_secret = default_totp or next((t for (_, _, t) in plat_map.values() if t), "")
    if not raw_secret and row["totp_secret"]:
        try:
            raw_secret = decrypt(row["totp_secret"]) or ""
        except ValueError:
            raw_secret = ""
    if not raw_secret:
        raise HTTPException(404, detail={"code": "NO_TOTP_SECRET", "message": "该平台尚未配置 2FA 密钥"})
    try:
        return {"data": social_accounts.generate_totp(raw_secret)}
    except (ValueError, social_accounts.TOTPError) as exc:
        raise HTTPException(422, detail={"code": "INVALID_TOTP_SECRET", "message": str(exc)}) from exc


@router.get("/api/v1/profiles/{profile_id}/credentials")
def get_profile_credentials(profile_id: str):
    row = get_profile_row(profile_id)
    try:
        password = decrypt(row["account_password"]) or "" if row["account_password"] else ""
    except ValueError:
        password = ""
    return {
        "data": {
            "profile_id": profile_id,
            "social_platform": row["social_platform"] or "",
            "account_username": row["account_username"] or "",
            "account_password": password,
            "has_totp": bool(row["totp_secret"]),
        }
    }


@router.post("/api/v1/profiles/{profile_id}/autofill")
def autofill_profile_login(profile_id: str, payload: dict[str, Any] | None = None):
    get_profile_row(profile_id)
    directory = _running_chromium_dir(profile_id)
    body = payload or {}
    _, plat_map, site_creds = secret_vault.resolve_profile_autofill(profile_id)
    if not (plat_map or site_creds):
        raise HTTPException(422, detail={"code": "NO_CREDENTIALS", "message": "请先绑定凭证的网站或平台"})
    try:
        res = social_accounts.autofill_credentials(
            str(directory),
            platform_credentials=plat_map,
            site_credentials=site_creds,
            requested_platform=str(body.get("platform") or "").strip(),
            target_id=str(body.get("target_id") or ""),
            submit=bool(body.get("submit", False)),
            speed=float(body.get("speed") or 1.15),
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "NO_MATCHING_SITE_CREDENTIAL", "message": str(exc)}) from exc
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)
    db.log("profile.autofill", profile_id, {"filled": res["filled_fields"]})
    return {"data": res}


@router.post("/api/v1/profiles/{profile_id}/autofill-email-otp")
def autofill_profile_email_otp(profile_id: str, payload: dict[str, Any] | None = None):
    from ..core import email_oauth, email_otp

    get_profile_row(profile_id)
    body = payload or {}
    try:
        res = email_otp.autofill_email_otp_for_profile(
            profile_id,
            target_id=str(body.get("target_id") or ""),
            submit=bool(body.get("submit", False)),
            timeout_sec=float(body.get("timeout_sec") or 12.0),
            fill_if_possible=bool(body.get("fill", True)),
            max_age_sec=float(body["max_age_sec"]) if body.get("max_age_sec") else None,
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "EMAIL_NOT_BOUND", "message": str(exc)}) from exc
    except LookupError as exc:
        raise HTTPException(404, detail={"code": "EMAIL_OTP_NOT_FOUND", "message": str(exc)}) from exc
    except email_oauth.EmailOAuthError as exc:
        raise HTTPException(502, detail={"code": "EMAIL_OAUTH_ERROR", "message": str(exc)}) from exc
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)
    return {"data": res}


@router.get("/api/v1/profiles/{profile_id}/email-oauth")
def get_profile_email_oauth(profile_id: str):
    from ..core import email_oauth

    get_profile_row(profile_id)
    cfg = email_oauth.load_profile_oauth(profile_id)
    return {"data": email_oauth.mask_config(cfg)}


@router.put("/api/v1/profiles/{profile_id}/email-oauth")
def save_profile_email_oauth(profile_id: str, payload: dict[str, Any]):
    from ..core import email_oauth

    get_profile_row(profile_id)
    if not isinstance(payload, dict):
        raise HTTPException(422, detail={"code": "INVALID_BODY", "message": "请求体必须为 JSON 对象"})
    existing = email_oauth.load_profile_oauth(profile_id)
    try:
        cfg = email_oauth.normalize_config(payload, existing=existing)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_EMAIL_OAUTH", "message": str(exc)}) from exc
    email_oauth.save_profile_oauth(profile_id, cfg)
    db.log(
        "profile.email_oauth.save",
        profile_id,
        {
            "provider": cfg["provider"],
            "tenant": cfg["tenant"],
            "email": cfg["email"],
            "has_email_password": bool(cfg["email_password"]),
            "has_recovery_email": bool(cfg["recovery_email"]),
        },
    )
    return {"data": profile_helpers.serialize_profile(get_profile_row(profile_id))}


@router.delete("/api/v1/profiles/{profile_id}/email-oauth")
def delete_profile_email_oauth(profile_id: str):
    from ..core import email_oauth

    get_profile_row(profile_id)
    email_oauth.clear_profile_oauth(profile_id)
    db.log("profile.email_oauth.clear", profile_id, {})
    return {"data": profile_helpers.serialize_profile(get_profile_row(profile_id))}


@router.post("/api/v1/profiles/{profile_id}/email-oauth/test")
def test_profile_email_oauth(profile_id: str, payload: dict[str, Any] | None = None):
    from ..core import email_oauth

    get_profile_row(profile_id)
    body = payload if isinstance(payload, dict) else {}
    saved_cfg = email_oauth.load_profile_oauth(profile_id)
    has_override = any(
        str(body.get(k) or "").strip()
        for k in ("raw_line", "refresh_token", "client_id", "email", "tenant", "provider")
    )
    try:
        if has_override:
            cfg = email_oauth.normalize_config(body, existing=saved_cfg)
        elif saved_cfg:
            cfg = saved_cfg
        else:
            raise ValueError("该窗口尚未绑定 OAuth2 邮箱，请先填写或粘贴凭证")
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_EMAIL_OAUTH", "message": str(exc)}) from exc

    try:
        proxy_url = email_oauth.resolve_profile_proxy_url(profile_id)
        access_token, rotated_token = email_oauth.exchange_refresh_token(
            cfg["client_id"],
            cfg["refresh_token"],
            tenant=cfg.get("tenant") or "consumers",
            timeout=10.0,
            proxy_url=proxy_url,
        )
        msgs = email_oauth.fetch_recent_messages(
            access_token, top=3, timeout=10.0, proxy_url=proxy_url
        )
    except email_oauth.EmailOAuthError as exc:
        raise HTTPException(502, detail={"code": "EMAIL_OAUTH_ERROR", "message": str(exc)}) from exc

    rotated = False
    if saved_cfg and not has_override and rotated_token:
        rotated = email_oauth.persist_rotated_token(profile_id, saved_cfg, rotated_token)
    latest = msgs[0] if msgs else {}
    return {
        "data": {
            "ok": True,
            "provider": cfg["provider"],
            "tenant": cfg["tenant"],
            "email": cfg.get("email") or "",
            "via_proxy": bool(proxy_url),
            "checked_messages": len(msgs),
            "latest_subject": str(latest.get("subject") or "")[:120],
            "latest_received_at": str(latest.get("received_at") or ""),
            "rotated_token": rotated,
        }
    }


@router.post("/api/v1/profiles/{profile_id}/autofill-sms-otp")
def autofill_profile_sms_otp(profile_id: str, payload: dict[str, Any] | None = None):
    from ..core import sms_otp

    get_profile_row(profile_id)
    body = payload or {}
    try:
        res = sms_otp.autofill_sms_otp_for_profile(
            profile_id,
            target_id=str(body.get("target_id") or ""),
            submit=bool(body.get("submit", False)),
            timeout_sec=float(body.get("timeout_sec") or 10.0),
            fill_if_possible=bool(body.get("fill", True)),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "SMS_NOT_BOUND", "message": str(exc)}) from exc
    except LookupError as exc:
        raise HTTPException(404, detail={"code": "SMS_OTP_NOT_FOUND", "message": str(exc)}) from exc
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)
    db.log("profile.sms_otp_autofill", profile_id, {"sms_phone": res.get("sms_phone"), "filled": res.get("filled")})
    return {"data": res}


def _request_base_url(request: Request) -> str:
    scheme = request.url.scheme or "http"
    host = request.headers.get("host") or "127.0.0.1:8765"
    return f"{scheme}://{host}"


@router.get("/api/v1/sms-inbox/config")
def get_sms_inbox_config(request: Request):
    from ..core import sms_otp

    return {"data": sms_otp.get_public_gateway_config(base_url=_request_base_url(request))}


@router.put("/api/v1/sms-inbox/config")
def update_sms_inbox_config(payload: dict[str, Any], request: Request):
    from ..core import sms_otp

    try:
        sms_otp.save_gateway_config(payload or {})
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_SMS_CONFIG", "message": str(exc)}) from exc
    return {"data": sms_otp.get_public_gateway_config(base_url=_request_base_url(request))}


@router.post("/api/v1/sms-inbox/rotate-secret")
def rotate_sms_inbox_secret(request: Request):
    from ..core import sms_otp

    return {"data": sms_otp.rotate_webhook_secret(base_url=_request_base_url(request))}


@router.get("/api/v1/sms-inbox/messages")
def list_sms_inbox_messages(phone: str = "", limit: int = 15):
    from ..core import sms_otp

    return {"data": {"items": sms_otp.list_recent_messages(phone=phone, limit=limit)}}


@router.delete("/api/v1/sms-inbox/messages")
def clear_sms_inbox_messages(phone: str = ""):
    from ..core import sms_otp

    return {"data": {"deleted": sms_otp.clear_messages(phone=phone)}}


@router.post("/api/v1/sms-inbox/webhook")
async def receive_sms_inbox_webhook(request: Request):
    import json as _json
    from ..core import sms_otp

    raw = (await request.body())[:131_072]
    merged: dict[str, Any] = {k: v for k, v in request.query_params.items() if k != "key"}
    ctype = (request.headers.get("content-type") or "").lower()
    if raw:
        text = raw.decode("utf-8", errors="replace").strip()
        if "application/x-www-form-urlencoded" in ctype or (text and not text.startswith("{") and "=" in text):
            for fk, fvals in parse_qs(text, keep_blank_values=False).items():
                if fvals:
                    merged[fk] = fvals[0]
        else:
            try:
                parsed = _json.loads(text)
                if isinstance(parsed, dict):
                    merged.update(parsed)
            except _json.JSONDecodeError as exc:
                raise HTTPException(400, detail={"code": "INVALID_PAYLOAD", "message": f"无法解析 JSON：{exc}"}) from exc

    try:
        msg = sms_otp.ingest_webhook_payload(merged, source="webhook")
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_SMS_PAYLOAD", "message": str(exc)}) from exc
    return {"data": msg}


@router.post("/api/v1/sms-inbox/test")
def test_sms_inbox_gateway(payload: dict[str, Any] | None = None):
    from ..core import sms_otp

    body = payload or {}
    action = str(body.get("action") or "simulate").strip().lower()
    phone = str(body.get("phone") or "+14155550199").strip() or "+14155550199"
    if action == "pull":
        try:
            res = sms_otp.pull_external_sms(phone, timeout_sec=6.0)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(422, detail={"code": "SMS_PULL_FAILED", "message": str(exc)}) from exc
        return {"data": res}

    sample_text = str(body.get("content") or "【Moltskin 联通自检】您的登录验证码为 618429，5分钟内有效。").strip()
    msg = sms_otp.record_sms_message(
        phone=phone,
        sender="MoltskinTest",
        body=sample_text,
        source="test",
    )
    return {"data": msg}


@router.post("/api/v1/profiles/{profile_id}/paste-human")
def paste_human_profile(profile_id: str, payload: dict[str, Any]):
    directory = _running_chromium_dir(profile_id)
    try:
        res = social_accounts.paste_as_human_typing(
            str(directory),
            str(payload.get("text") or ""),
            selector=str(payload.get("selector") or ""),
            clear=bool(payload.get("clear", False)),
            submit=bool(payload.get("submit", False)),
            target_id=str(payload.get("target_id") or ""),
            speed=float(payload.get("speed") or 1.2),
        )
    except cdp.CDPError as exc:
        _raise_cdp_error(exc)
    return {"data": res}


@router.post("/api/v1/windows/arrange")
def arrange_windows_endpoint(payload: dict[str, Any] | None = None):
    body = payload or {}
    raw_ids = body.get("profile_ids")
    targets = _collect_running_targets(list(raw_ids) if isinstance(raw_ids, list) and raw_ids else None)
    if not targets:
        raise HTTPException(409, detail={"code": "NO_RUNNING_WINDOWS", "message": "当前没有正在运行的桌面浏览器窗口可排列"})
    arranged = window_manager.arrange_browser_windows(
        targets,
        layout=str(body.get("layout") or "grid"),
        screen_x=int(body.get("screen_x") or 0),
        screen_y=int(body.get("screen_y") if body.get("screen_y") is not None else 28),
        screen_width=int(body.get("screen_width") or 1728),
        screen_height=int(body.get("screen_height") or 1040),
        gap=int(body.get("gap") if body.get("gap") is not None else 8),
        columns=int(body.get("columns") or 0),
    )
    ok_count = sum(1 for item in arranged if item.get("ok"))
    db.log("windows.arrange", None, {"count": ok_count, "layout": body.get("layout") or "grid"})
    return {"data": {"count": ok_count, "items": arranged}}


@router.get("/api/v1/synchronizer/status")
def synchronizer_status():
    return {"data": window_manager.synchronizer.status()}


@router.post("/api/v1/synchronizer/start")
def synchronizer_start(payload: dict[str, Any]):
    master_id = str(payload.get("master_profile_id") or "")
    follower_ids = [str(x) for x in (payload.get("follower_profile_ids") or []) if x]
    if _resolve_running_dir_if_alive(master_id) is None:
        raise HTTPException(409, detail={"code": "MASTER_NOT_RUNNING", "message": "主控窗口尚未运行，请先打开主控窗口"})
    valid_followers = [fid for fid in follower_ids if _resolve_running_dir_if_alive(fid) is not None]
    if not valid_followers:
        raise HTTPException(409, detail={"code": "NO_RUNNING_FOLLOWERS", "message": "请至少选择 1 个正在运行的被控窗口"})
    try:
        state_obj = window_manager.synchronizer.start(
            master_id,
            valid_followers,
            _resolve_running_dir_if_alive,
            sync_url=bool(payload.get("sync_url", True)),
            sync_clicks=bool(payload.get("sync_clicks", True)),
            sync_scroll=bool(payload.get("sync_scroll", True)),
            sync_keyboard=bool(payload.get("sync_keyboard", True)),
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_SYNC_CONFIG", "message": str(exc)}) from exc

    arrange_layout = str(payload.get("arrange_layout") or "")
    if arrange_layout in ("grid", "horizontal", "cascade"):
        targets = _collect_running_targets([master_id, *valid_followers])
        window_manager.arrange_browser_windows(targets, layout=arrange_layout)
    db.log("synchronizer.start", master_id, {"followers": len(valid_followers)})
    return {"data": state_obj}


@router.post("/api/v1/synchronizer/stop")
def synchronizer_stop():
    state_obj = window_manager.synchronizer.stop()
    db.log("synchronizer.stop", None, {})
    return {"data": state_obj}


@router.post("/api/v1/synchronizer/broadcast")
def synchronizer_broadcast(payload: dict[str, Any]):
    ids = [str(x) for x in (payload.get("profile_ids") or []) if x]
    targets = _collect_running_targets(ids or None)
    if not targets:
        raise HTTPException(409, detail={"code": "NO_RUNNING_WINDOWS", "message": "没有正在运行的目标窗口"})
    action = str(payload.get("action") or "navigate")
    results = window_manager.broadcast_action(
        targets,
        action=action,
        url=str(payload.get("url") or ""),
        text=str(payload.get("text") or ""),
        texts_per_window=[str(s) for s in (payload.get("texts_per_window") or []) if str(s).strip()],
        selector=str(payload.get("selector") or ""),
        delta_y=float(payload.get("delta_y") if payload.get("delta_y") is not None else 500.0),
        clear=bool(payload.get("clear", False)),
        submit=bool(payload.get("submit", False)),
        speed=float(payload.get("speed") or 1.3),
    )
    ok_count = sum(1 for r in results if r.get("ok"))
    db.log("synchronizer.broadcast", None, {"action": action, "ok": ok_count, "total": len(results)})
    return {"data": {"ok": ok_count, "failed": len(results) - ok_count, "results": results}}


@router.get("/api/v1/bookmarks")
def list_bookmarks(group_id: str = ""):
    with db.session() as conn:
        if group_id:
            rows = conn.execute(
                "SELECT b.*, g.name AS group_name FROM bookmarks b LEFT JOIN groups g ON g.id=b.group_id "
                "WHERE b.group_id IS NULL OR b.group_id=? ORDER BY b.sort_order, b.created_at",
                (group_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT b.*, g.name AS group_name FROM bookmarks b LEFT JOIN groups g ON g.id=b.group_id "
                "ORDER BY b.sort_order, b.created_at"
            ).fetchall()
    return {"data": [dict(r) for r in rows]}


@router.post("/api/v1/bookmarks", status_code=201)
def create_bookmark(payload: dict[str, Any]):
    title = str(payload.get("title") or "").strip()[:80]
    raw_url = str(payload.get("url") or "").strip()
    folder = str(payload.get("folder") or "").strip()[:50]
    group_id = str(payload.get("group_id") or "").strip() or None
    if not title:
        raise HTTPException(422, detail={"code": "INVALID_BOOKMARK", "message": "请填写书签名称"})
    try:
        url = bookmarks_warmup.validate_bookmark_url(raw_url)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_BOOKMARK", "message": str(exc)}) from exc
    bm_id = new_id("bm")
    ts = db.now()
    with db.session() as conn:
        if group_id and not conn.execute("SELECT 1 FROM groups WHERE id=?", (group_id,)).fetchone():
            raise HTTPException(404, detail={"code": "GROUP_NOT_FOUND", "message": "所选分组不存在"})
        order_val = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM bookmarks").fetchone()[0]
        conn.execute(
            "INSERT INTO bookmarks(id, title, url, folder, group_id, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (bm_id, title, url, folder, group_id, order_val, ts),
        )
    db.log("bookmark.create", bm_id, {"title": title, "url": url})
    return {"data": {"id": bm_id, "title": title, "url": url, "folder": folder, "group_id": group_id, "created_at": ts}}


@router.post("/api/v1/bookmarks/bulk")
def bulk_import_bookmarks(payload: dict[str, Any]):
    raw_text = str(payload.get("text") or "")
    folder = str(payload.get("folder") or "").strip()[:50]
    group_id = str(payload.get("group_id") or "").strip() or None
    parsed = bookmarks_warmup.parse_bookmarks_import(raw_text)
    if not parsed:
        raise HTTPException(422, detail={"code": "EMPTY_BOOKMARKS", "message": "未识别到有效书签，支持 HTML 书签文件或「名称 | https://...」格式"})
    ts = db.now()
    created: list[dict[str, Any]] = []
    with db.session() as conn:
        order_val = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM bookmarks").fetchone()[0]
        for item in parsed:
            order_val += 1
            bm_id = new_id("bm")
            conn.execute(
                "INSERT INTO bookmarks(id, title, url, folder, group_id, sort_order, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (bm_id, item["title"], item["url"], folder, group_id, order_val, ts),
            )
            created.append({"id": bm_id, "title": item["title"], "url": item["url"]})
    db.log("bookmark.bulk_import", None, {"count": len(created)})
    return {"data": {"created": len(created), "items": created}}


@router.delete("/api/v1/bookmarks/{bookmark_id}")
def delete_bookmark(bookmark_id: str):
    with db.session() as conn:
        conn.execute("DELETE FROM bookmarks WHERE id=?", (bookmark_id,))
    db.log("bookmark.delete", bookmark_id, {})
    return {"data": {"id": bookmark_id, "deleted": True}}


@router.post("/api/v1/profiles/{profile_id}/warmup")
def warmup_single_profile(profile_id: str, payload: dict[str, Any] | None = None):
    body = payload or {}
    preset_key = str(body.get("preset") or "social_global")
    raw_urls = body.get("urls")
    urls = [str(u).strip() for u in raw_urls if str(u).strip()] if isinstance(raw_urls, list) and raw_urls else list(
        bookmarks_warmup.WARMUP_PRESETS.get(preset_key, bookmarks_warmup.WARMUP_PRESETS["social_global"])
    )
    try:
        for u in urls:
            bookmarks_warmup.validate_bookmark_url(u)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_WARMUP_URL", "message": str(exc)}) from exc
    try:
        result = _execute_profile_warmup(
            profile_id,
            urls,
            dwell_seconds=float(body.get("dwell_seconds") or 2.0),
            scroll_rounds=int(body.get("scroll_rounds") or 2),
        )
    except launcher.LaunchError as exc:
        raise_launch_error(exc)
    except bookmarks_warmup.WarmupFailed as exc:
        raise HTTPException(409, detail={"code": "WARMUP_FAILED", "message": str(exc)}) from exc
    return {"data": result}


@router.post("/api/v1/warmup/batch")
def warmup_batch_profiles(payload: dict[str, Any]):
    ids = [str(x) for x in (payload.get("ids") or []) if x]
    if not ids:
        raise HTTPException(422, detail={"code": "EMPTY_IDS", "message": "请至少选择 1 个环境"})
    preset_key = str(payload.get("preset") or "social_global")
    raw_urls = payload.get("urls")
    urls = [str(u).strip() for u in raw_urls if str(u).strip()] if isinstance(raw_urls, list) and raw_urls else list(
        bookmarks_warmup.WARMUP_PRESETS.get(preset_key, bookmarks_warmup.WARMUP_PRESETS["social_global"])
    )
    try:
        for u in urls:
            bookmarks_warmup.validate_bookmark_url(u)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_WARMUP_URL", "message": str(exc)}) from exc
    dwell = float(payload.get("dwell_seconds") or 2.0)
    rounds = int(payload.get("scroll_rounds") or 2)

    with db.session() as conn:
        rows = conn.execute(
            f"SELECT id, name FROM profiles WHERE id IN ({','.join('?' for _ in ids)})", ids
        ).fetchall()
        names = {r["id"]: r["name"] for r in rows}
    items = [{"id": pid, "name": names.get(pid, pid)} for pid in ids]
    workers = max(1, min(4, int(db.get_setting("batch_concurrency", 3))))
    job = jobs.create(
        "warmup",
        items,
        lambda pid: _execute_profile_warmup(pid, urls, dwell_seconds=dwell, scroll_rounds=rounds),
        workers=workers,
    )
    return {"data": job}


def _is_admin_request(request: Request) -> bool:
    auth_ctx = getattr(request.state, "auth", None)
    if auth_ctx is None:
        return True
    return bool(auth_ctx.is_master or "admin" in auth_ctx.scopes)


def _payload_has_local_media_paths(payload: Any) -> bool:
    if isinstance(payload, list):
        return any(_payload_has_local_media_paths(item) for item in payload)
    if not isinstance(payload, dict):
        return False
    if str(payload.get("file_path") or "").strip():
        return True
    raw_paths = payload.get("media_paths")
    if isinstance(raw_paths, list) and any(str(p or "").strip() for p in raw_paths):
        return True
    raw_urls = payload.get("media_urls")
    if isinstance(raw_urls, list):
        for u in raw_urls:
            s = str(u or "").strip()
            if s and not s.startswith(("/api/v1/social-ops/media/", "http://", "https://")):
                return True
    for nested_key in ("tasks", "items"):
        if isinstance(payload.get(nested_key), list) and _payload_has_local_media_paths(payload[nested_key]):
            return True
    return False


def _local_media_scope_denied(request: Request, payload: Any) -> JSONResponse | None:
    if _payload_has_local_media_paths(payload) and not _is_admin_request(request):
        return JSONResponse(
            status_code=403,
            content={
                "error": {
                    "code": "SCOPE_DENIED",
                    "message": "通过本机磁盘路径导入素材需要 admin 权限，受限 token 请改用二进制流或 data_base64 上传",
                }
            },
        )
    return None


@router.post("/api/v1/social-ops/media", status_code=201)
async def api_upload_social_media(request: Request, filename: str = ""):
    ctype = (request.headers.get("content-type") or "").lower()
    try:
        if "application/json" in ctype:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("请求体须为 JSON 对象")
            file_path = str(body.get("file_path") or "").strip()
            if file_path:
                denied = _local_media_scope_denied(request, body)
                if denied is not None:
                    return denied
                return {"data": social_ops.ingest_local_media_file(file_path)}
            b64 = str(body.get("data_base64") or "").strip()
            fname = str(body.get("filename") or filename or "media.mp4").strip()
            if not b64:
                raise ValueError("请提供 file_path 或 data_base64")
            raw_bytes = base64.b64decode(b64)
            return {"data": social_ops.save_media_bytes(fname, raw_bytes)}
        fname = (filename or request.headers.get("x-filename") or "upload.mp4").strip()
        raw_bytes = await request.body()
        return {"data": social_ops.save_media_bytes(fname, raw_bytes)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_MEDIA", "message": str(exc)}})


@router.get("/api/v1/social-ops/media/{asset_id}")
def api_get_social_media_asset(asset_id: str):
    try:
        target, mime = social_ops.get_media_file_path(asset_id)
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    return FileResponse(target, media_type=mime)
