"""Profile launch/stop/status, runtime verification, self-test, and cache cleanup routes."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse


from ..core import (
    cdp,
    config,
    db,
    launcher,
    live_view,
    memory_governor,
    observation,
    proxy_checker,
    recycle,
    security,
    selftest,
    window_manager,
)
from ..core.profile_helpers import (
    _SAFE_CACHE_RELPATHS,
    _dir_size_bytes,
    _ua_os,
    chromium_fingerprint_preview,
    get_profile_row,
    raise_launch_error,
)

router = APIRouter(tags=["profiles-runtime"])

@router.post("/api/v1/profiles/{profile_id}/launch")
def launch_profile(profile_id: str, payload: dict[str, Any] | None = Body(default=None)):
    get_profile_row(profile_id)
    background = bool((payload or {}).get("background", False))
    try:
        result = launcher.launch(profile_id, background=background)
    except launcher.LaunchError as exc:
        raise_launch_error(exc)
    return {"data": result}


@router.post("/api/v1/profiles/{profile_id}/focus")
def focus_profile(profile_id: str, payload: dict[str, Any] | None = Body(default=None)):
    """Bring a running browser window to the foreground, or launch it first if stopped."""
    row = get_profile_row(profile_id)
    body = payload or {}
    url = str(body.get("url") or "").strip()
    target_id = str(body.get("target_id") or "").strip()
    launch_if_stopped = bool(body.get("launch_if_stopped", True))

    launched_now = False
    if launch_if_stopped:
        try:
            launcher.launch(profile_id, background=False)
            launched_now = True
        except launcher.LaunchError as exc:
            if exc.code != "PROFILE_LOCKED":
                raise_launch_error(exc)
    else:
        st = launcher.status(profile_id)
        if not st.get("running"):
            raise HTTPException(409, detail={"code": "NOT_RUNNING", "message": "该环境未在运行"})

    profile_dir = Path(config.stored_profile_directory(str(row["id"]), str(row["user_data_dir"])))
    nav_target_id = target_id
    try:
        if target_id:
            cdp.activate_page(profile_dir, target_id)
        elif url.lower().startswith(("http://", "https://")):
            pages = cdp.list_pages(profile_dir)
            want = url.rstrip("/")
            existing = next((p for p in pages if str(p.get("url") or "").rstrip("/") == want), None)
            existing_tid = str(existing.get("target_id") or existing.get("id") or "") if existing else ""
            if existing_tid:
                cdp.activate_page(profile_dir, existing_tid)
                nav_target_id = existing_tid
            else:
                created = cdp.new_page(profile_dir, url, background=False)
                nav_target_id = str(created.get("target_id") or "")
                if nav_target_id:
                    cdp.activate_page(profile_dir, nav_target_id)
        with cdp.CDPBrowserSession(profile_dir, timeout=3.0) as sess:
            page = sess.resolve_page_target(nav_target_id, create_if_empty=False)
            win = sess.call("Browser.getWindowForTarget", {"targetId": page["target_id"]})
            if win.get("bounds", {}).get("windowState") == "minimized":
                sess.call(
                    "Browser.setWindowBounds",
                    {"windowId": win["windowId"], "bounds": {"windowState": "normal"}},
                )
    except Exception:  # noqa: BLE001
        pass

    focused = False
    try:
        focused = bool(window_manager.bring_profile_to_front(profile_dir))
    except Exception:  # noqa: BLE001
        focused = False

    return {
        "data": {
            "profile_id": profile_id,
            "launched_now": launched_now,
            "focused": focused,
            "url": url,
            "target_id": nav_target_id,
        }
    }


@router.post("/api/v1/profiles/{profile_id}/stop")
def stop_profile(profile_id: str):
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE profile_id=? AND state IN ('starting','running','stopping') "
            "ORDER BY started_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(409, detail={"code": "NOT_RUNNING", "message": "该环境未在运行"})
    live_view.live_manager.stop(profile_id)
    memory_governor.clear_agent_control(profile_id)
    try:
        result = launcher.stop(row["id"])
    except launcher.LaunchError as exc:
        raise_launch_error(exc)
    return {"data": result}


@router.get("/api/v1/profiles/{profile_id}/status")
def profile_status(profile_id: str):
    try:
        return {"data": launcher.status(profile_id)}
    except launcher.LaunchError as exc:
        raise_launch_error(exc)


def _runtime_checks(preview: dict, values: dict) -> list[dict]:
    fields = (
        ("user_agent", "User-Agent"), ("platform", "平台"), ("hardware_concurrency", "CPU 核数"),
        ("screen", "屏幕尺寸"), ("color_depth", "色深"), ("webgl_vendor", "WebGL 厂商"),
        ("webgl_renderer", "WebGL 渲染器"),
    )
    checks = []
    for key, name in fields:
        expected, observed = preview.get(key), values.get(key)
        if expected in (None, "") or observed in (None, ""):
            status, ok = "unverified", None
        elif str(expected) == str(observed):
            status, ok = "match", True
        else:
            status, ok = "mismatch", False
        checks.append({
            "name": name, "source": "runtime", "status": status, "ok": ok,
            "expected": expected, "observed": observed,
            "detail": f"预设 {expected if expected not in (None, '') else '—'} / "
                      f"实测 {observed if observed not in (None, '') else '未取得'}",
        })
    return checks


@router.post("/api/v1/profiles/{profile_id}/verify")
def verify_profile(profile_id: str):
    row = get_profile_row(profile_id)
    preview = chromium_fingerprint_preview(row)
    sample = observation.read_current(row)
    if sample is None and row["status"] == "running" and row["last_session_id"]:
        try:
            profile_dir = config.stored_profile_directory(row["id"], row["user_data_dir"])
            sample = observation.capture_chromium(profile_dir, row, row["last_session_id"], timeout=3.0)
        except Exception:  # noqa: BLE001
            sample = None
    checks = _runtime_checks(preview or {}, sample["values"] if sample else {})
    warnings: list[str] = []

    if preview:
        if preview.get("user_agent"):
            ua_os = _ua_os(preview["user_agent"])
            ok = ua_os == preview["os"]
            checks.append({
                "name": "系统 / UA",
                "source": "configuration",
                "ok": ok,
                "detail": f"画像系统 {preview['os']}，UA 系统为 {ua_os or '未知'}",
            })
            if not ok:
                warnings.append("自定义 UA 与平台画像系统不一致")
        else:
            checks.append({
                "name": "系统 / UA",
                "source": "configuration",
                "ok": True,
                "detail": f"画像系统 {preview['os']}（使用内核默认 UA）",
            })
    else:
        checks.append({"name": "指纹", "source": "configuration", "ok": False, "detail": "尚未配置自洽指纹画像"})
        warnings.append("尚未配置自洽指纹画像")

    proxy_result = None
    if not row["proxy_id"]:
        checks.append({"name": "代理", "source": "configuration", "ok": False, "detail": "环境未绑定代理"})
        warnings.append("环境未绑定代理")
    else:
        with db.session() as conn:
            proxy = conn.execute("SELECT * FROM proxies WHERE id=?", (row["proxy_id"],)).fetchone()
        if proxy is None:
            checks.append({"name": "代理", "source": "configuration", "ok": False, "detail": "代理记录不存在"})
            warnings.append("绑定的代理不存在")
        else:
            proxy_result = proxy_checker.check_and_save(dict(proxy))
            ok = proxy_result["status"] not in ("failed", "mismatch")
            detail = (
                f"{proxy_result.get('exit_ip')} · {proxy_result.get('country') or '?'} · "
                f"{proxy_result.get('latency_ms') or '?'}ms"
                if ok else f"不可用：{proxy_result.get('error') or proxy_result['status']}"
            )
            checks.append({"name": "代理连通", "source": "proxy", "ok": ok, "detail": detail})
            if not ok:
                warnings.append(f"代理不可用：{proxy_result.get('error') or proxy_result['status']}")

            explicit_tz = row["browser_timezone"] or ""
            proxy_tz = proxy_result.get("timezone")
            if explicit_tz and proxy_tz and explicit_tz != proxy_tz:
                checks.append({"name": "时区", "source": "proxy", "ok": False,
                               "detail": f"手动 {explicit_tz} / 代理 {proxy_tz}"})
                warnings.append("手动设置的时区与代理出口不一致")
            elif proxy_tz:
                checks.append({"name": "时区", "source": "proxy", "ok": True, "detail": f"代理出口时区 {proxy_tz}"})

            if proxy_result.get("locale"):
                checks.append({"name": "国家 / 语言", "source": "proxy", "ok": True,
                               "detail": f"{proxy_result.get('country') or '?'} · {proxy_result['locale']}"})

    ok = all(bool(check["ok"]) for check in checks)
    return {
        "data": {
            "profile_id": profile_id,
            "ok": ok,
            "measured_at": sample["measured_at"] if sample else None,
            "checks": checks,
            "warnings": warnings,
            "preview": preview,
            "proxy": proxy_result,
        }
    }


@router.post("/api/v1/profiles/{profile_id}/self-test")
def self_test(profile_id: str):
    with recycle.reserve_profile(profile_id):
        row = get_profile_row(profile_id)
        if row["status"] == "running":
            raise HTTPException(409, detail={"code": "PROFILE_RUNNING", "message": "请先关闭环境再运行自检"})
        proxy = None
        if row["proxy_id"]:
            with db.session() as conn:
                proxy_row = conn.execute("SELECT * FROM proxies WHERE id=?", (row["proxy_id"],)).fetchone()
            proxy = dict(proxy_row) if proxy_row else None
        try:
            result = selftest.run(dict(row), proxy)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, detail={"code": "SELF_TEST_FAILED", "message": str(exc)})
        db.log("profile.selftest", profile_id, {"image": result["image"]})
        return {"data": {**result, "image_url": f"/selftest/{result['image']}"}}


@router.get("/selftest/{name}")
def selftest_file(name: str):
    if "/" in name or ".." in name:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": "文件不存在"})
    path = config.SELFTEST_DIR / name
    if not path.is_file():
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": "文件不存在"})
    media = "image/png" if name.endswith(".png") else "application/json"
    return FileResponse(path, media_type=media)




@router.post("/api/v1/profiles/clear-cache")
def clear_profiles_cache(request: Request, payload: dict[str, Any] | None = None):
    """Safely delete disposable Chromium disk caches for stopped profiles while preserving Cookies & logins."""
    body = payload or {}
    req_ids = body.get("profile_ids")
    target_ids = {str(x).strip() for x in req_ids if str(x).strip()} if isinstance(req_ids, list) and req_ids else None
    allowed = security.allowed_profile_ids_for_auth(getattr(request.state, "auth", None))
    if allowed is not None:
        if target_ids is None:
            target_ids = set(allowed)
        else:
            ok_acl, acl_code, acl_msg = security.check_profile_acl(getattr(request.state, "auth", None), target_ids)
            if not ok_acl:
                raise HTTPException(403, detail={"code": acl_code, "message": acl_msg, "required_scope": "profile-acl"})

    with db.session() as conn:
        rows = conn.execute("SELECT id, name, status, user_data_dir FROM profiles").fetchall()

    cleaned_profiles = 0
    skipped_running = 0
    freed_bytes = 0

    for r in rows:
        if target_ids is not None and r["id"] not in target_ids:
            continue
        if r["status"] in ("running", "starting"):
            skipped_running += 1
            continue
        udir = Path(r["user_data_dir"] or "")
        if not udir.is_dir():
            continue
        profile_freed = 0
        for rel in _SAFE_CACHE_RELPATHS:
            target_dir = udir.joinpath(*rel)
            if target_dir.is_dir():
                profile_freed += _dir_size_bytes(target_dir)
                shutil.rmtree(target_dir, ignore_errors=True)
        freed_bytes += profile_freed
        cleaned_profiles += 1

    db.log(
        "profiles.clear_cache",
        None,
        {"cleaned_profiles": cleaned_profiles, "skipped_running": skipped_running, "freed_bytes": freed_bytes},
    )
    return {
        "data": {
            "cleaned_profiles": cleaned_profiles,
            "skipped_running": skipped_running,
            "freed_bytes": freed_bytes,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        }
    }


