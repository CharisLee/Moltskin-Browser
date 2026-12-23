"""社媒运营工作台 API 路由（发帖日历 · 证据回执 · 通知 · 数据检测 · 竞品雷达 · 7/14 天阶梯养号）。"""

from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, StrictBool, StrictInt

from moltskin.services.core import cdp, db, launcher, security, social_ops, task_state
from moltskin.services.routers.social_suite import _local_media_scope_denied

router = APIRouter(tags=["social-ops"])


def _lookup_bound_profile(table: str, row_id: str, column: str = "profile_id") -> tuple[bool, str | None]:
    with db.session() as conn:
        row = conn.execute(f"SELECT {column} FROM {table} WHERE id = ?", (row_id,)).fetchone()
    if row is None:
        return False, None
    return True, (str(row[column]).strip() if row[column] else None)


def _require_row_profile_acl(
    request: Request,
    table: str,
    row_id: str,
    *,
    column: str = "profile_id",
    extra_profile_ids: tuple[str, ...] = (),
) -> frozenset[str] | None:
    allowed = security.enforce_plugin_profile_acl(request, profile_ids=extra_profile_ids)
    if allowed is not None:
        exists, bound_pid = _lookup_bound_profile(table, row_id, column=column)
        if exists:
            security.require_bound_profile_acl(allowed, bound_pid)
    return allowed


def _extract_batch_task_profile_ids(payload: dict[str, Any]) -> tuple[list[str], bool]:
    """Return ``(profile_ids, has_unbound_item)`` for calendar batch/fanout payloads."""
    out: list[str] = []
    has_unbound = False
    items = payload.get("items") or payload.get("tasks")
    if isinstance(items, list) and items:
        for item in items:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("profile_id") or "").strip()
            if pid:
                out.append(pid)
            else:
                has_unbound = True
        return out, has_unbound
    raw_pids = payload.get("profile_ids")
    if isinstance(raw_pids, list):
        for raw in raw_pids:
            pid = str(raw or "").strip()
            if pid:
                out.append(pid)
            else:
                has_unbound = True
        if not out:
            has_unbound = True
        return out, has_unbound
    pid = str(payload.get("profile_id") or "").strip()
    if pid:
        out.append(pid)
    else:
        has_unbound = True
    return out, has_unbound


def _filter_analytics_for_acl(dash: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    accounts = [a for a in (dash.get("accounts") or []) if str(a.get("profile_id") or "") in allowed]
    eng_values = [float(a.get("engagement_rate") or 0.0) for a in accounts if float(a.get("engagement_rate") or 0.0) > 0]
    return {
        **dash,
        "summary": {
            "accounts_total": len(accounts),
            "total_followers": sum(int(a.get("followers") or 0) for a in accounts),
            "followers_delta": sum(int(a.get("followers_delta") or 0) for a in accounts),
            "total_views_7d": sum(int(a.get("views_7d") or 0) for a in accounts),
            "avg_engagement_rate": round(sum(eng_values) / len(eng_values), 2) if eng_values else 0.0,
            "healthy_count": sum(1 for a in accounts if a.get("health_status") == "healthy"),
            "shadowban_risk_count": sum(1 for a in accounts if a.get("health_status") == "shadowban_risk"),
            "issue_count": sum(
                1 for a in accounts if a.get("health_status") in ("proxy_issue", "auth_expired", "warning")
            ),
        },
        "accounts": accounts,
        "daily_trend": [],
    }


@router.get("/api/v1/social-ops/calendar")
def api_list_calendar_tasks(
    request: Request,
    domain: str = "social",
    month: str | None = None,
    profile_id: str | None = None,
    status: str | None = None,
):
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=(profile_id,) if profile_id else (),
    )
    tasks = social_ops.list_calendar_tasks(
        domain=domain, month=month, profile_id=profile_id, status=status
    )
    if allowed is not None:
        tasks = [t for t in tasks if str(t.get("profile_id") or "") in allowed]
    return {"data": tasks}


@router.post("/api/v1/social-ops/calendar", status_code=201)
def api_create_calendar_task(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    denied = _local_media_scope_denied(request, body)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.create_calendar_task(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/calendar/batch", status_code=201)
def api_batch_create_calendar_tasks(request: Request, payload: dict[str, Any]):
    body = payload or {}
    pids, has_unbound = _extract_batch_task_profile_ids(body)
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=pids,
        require_nonempty_profiles=True,
    )
    if allowed is not None and has_unbound:
        raise HTTPException(
            403,
            detail={"code": "PROFILE_ACL_DENIED", "message": "受限环境白名单 token 的批量任务均须绑定白名单内的目标环境"},
        )
    denied = _local_media_scope_denied(request, body)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.batch_create_calendar_tasks(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/calendar/fanout", status_code=201)
def api_fanout_calendar_tasks(request: Request, payload: dict[str, Any]):
    body = payload or {}
    pids, has_unbound = _extract_batch_task_profile_ids(body)
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=pids,
        require_nonempty_profiles=True,
    )
    if allowed is not None and has_unbound:
        raise HTTPException(
            403,
            detail={"code": "PROFILE_ACL_DENIED", "message": "受限环境白名单 token 的扇出任务均须绑定白名单内的目标环境"},
        )
    denied = _local_media_scope_denied(request, body)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.fanout_calendar_tasks(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/social-ops/evidence/{filename}")
def api_get_social_evidence_screenshot(request: Request, filename: str):
    allowed = security.enforce_plugin_profile_acl(request)
    if allowed is not None:
        with db.session() as conn:
            rows = conn.execute(
                "SELECT profile_id FROM ops_calendar_tasks WHERE evidence_screenshot = ?",
                (filename,),
            ).fetchall()
        owner_pids = [str(r["profile_id"] or "").strip() for r in rows]
        if not owner_pids or any(not pid or pid not in allowed for pid in owner_pids):
            raise HTTPException(
                403,
                detail={"code": "PROFILE_ACL_DENIED", "message": "当前受限环境白名单 token 无权查看该证据截图"},
            )
    try:
        target, mime = social_ops.get_evidence_file_path(filename)
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    return FileResponse(target, media_type=mime)


@router.post("/api/v1/social-ops/calendar/emergency-pause")
def api_emergency_pause_calendar(request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    profile_id = str(body.get("profile_id") or "").strip() or None
    domain = str(body.get("domain") or "social").strip() or "social"
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=(profile_id,) if profile_id else (),
    )
    if allowed is not None and profile_id is None:
        placeholders = ",".join("?" for _ in allowed)
        now_iso = db.now()
        with db.session() as conn:
            cur = conn.execute(
                f"UPDATE ops_calendar_tasks SET status = 'cancelled', result_summary = ?, "
                f"version = COALESCE(version, 1) + 1, updated_at = ? "
                f"WHERE domain = ? AND status = 'scheduled' AND profile_id IN ({placeholders})",
                ("[紧急暂停] 已人工紧急暂停待发排期", now_iso, domain, *sorted(allowed)),
            )
            paused = int(cur.rowcount or 0)
        db.log("social.emergency_pause", None, {"paused_count": paused, "domain": domain, "scoped": True})
        return {"data": {"paused_count": paused}}
    return {"data": social_ops.emergency_pause_scheduled_tasks(domain=domain, profile_id=profile_id)}


@router.post("/api/v1/social-ops/calendar/resume-paused")
def api_resume_paused_calendar(request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    domain = str(body.get("domain") or "social").strip() or "social"
    allowed = security.enforce_plugin_profile_acl(request)
    if allowed is not None:
        placeholders = ",".join("?" for _ in allowed)
        now_iso = db.now()
        with db.session() as conn:
            cur = conn.execute(
                f"UPDATE ops_calendar_tasks SET status = 'scheduled', result_summary = '已恢复待发排期', "
                f"version = COALESCE(version, 1) + 1, updated_at = ? "
                f"WHERE domain = ? AND status = 'cancelled' "
                f"AND (result_summary LIKE '[紧急暂停]%' OR result_summary LIKE '[自动熔断]%') "
                f"AND profile_id IN ({placeholders})",
                (now_iso, domain, *sorted(allowed)),
            )
            resumed = int(cur.rowcount or 0)
        db.log("social.resume_paused", None, {"resumed_count": resumed, "domain": domain, "scoped": True})
        return {"data": {"resumed_count": resumed}}
    return {"data": social_ops.resume_paused_tasks(domain=domain)}


@router.post("/api/v1/social-ops/calendar/{task_id}/open-manage")
def api_open_task_post_manager(request: Request, task_id: str):
    _require_row_profile_acl(request, "ops_calendar_tasks", task_id, column="profile_id")
    try:
        return {"data": social_ops.open_task_post_manager(task_id)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/calendar/{task_id}/focus-window")
def api_focus_task_window(request: Request, task_id: str):
    _require_row_profile_acl(request, "ops_calendar_tasks", task_id, column="profile_id")
    try:
        return {"data": social_ops.focus_task_window(task_id)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/social-ops/notifications")
def api_list_social_notifications(request: Request, limit: int = 50):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    return {"data": social_ops.list_social_notifications(limit=limit)}


@router.delete("/api/v1/social-ops/notifications")
def api_clear_social_notifications(request: Request):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    return {"data": social_ops.clear_social_notifications()}


@router.post("/api/v1/social-ops/notifications/test")
def api_test_social_notification(request: Request, payload: dict[str, Any] | None = None):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    body = payload or {}
    webhook_override = body.get("webhook_url") if "webhook_url" in body else None
    desktop_override = body.get("desktop") if "desktop" in body else None
    res = social_ops.dispatch_social_notification(
        title="通知通道连通性测试",
        message="当定时发帖出现登录过期、验证码拦截、草稿待确认或发布完成时，将通过此通道即时提醒。",
        level="warn",
        force=True,
        webhook_url_override=str(webhook_override).strip() if webhook_override is not None else None,
        desktop_override=bool(desktop_override) if desktop_override is not None else None,
    )
    return {"data": res}


@router.patch("/api/v1/social-ops/calendar/{task_id}")
def api_update_calendar_task(request: Request, task_id: str, payload: dict[str, Any]):
    body = payload or {}
    extra = (str(body["profile_id"]),) if body.get("profile_id") else ()
    _require_row_profile_acl(request, "ops_calendar_tasks", task_id, column="profile_id", extra_profile_ids=extra)
    denied = _local_media_scope_denied(request, body)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.update_calendar_task(task_id, body)}
    except task_state.TaskConflict:
        raise
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/social-ops/calendar/{task_id}")
def api_delete_calendar_task(request: Request, task_id: str, version: int | None = None):
    _require_row_profile_acl(request, "ops_calendar_tasks", task_id, column="profile_id")
    ok = social_ops.delete_calendar_task(task_id, expected_version=version)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "任务不存在"}})
    return {"data": {"deleted": True, "id": task_id}}


@router.post("/api/v1/social-ops/calendar/{task_id}/run")
def api_run_calendar_task(request: Request, task_id: str, version: int | None = None):
    _require_row_profile_acl(request, "ops_calendar_tasks", task_id, column="profile_id")
    try:
        return {"data": social_ops.execute_calendar_task(task_id, expected_version=version)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


class PostReview(BaseModel):
    version: StrictInt
    published: StrictBool


@router.post("/api/v1/social-ops/calendar/{task_id}/review")
def api_review_calendar_task(request: Request, task_id: str, payload: PostReview):
    _require_row_profile_acl(request, "ops_calendar_tasks", task_id, column="profile_id")
    return {"data": task_state.resolve_post_review(task_id, payload.version, payload.published)}


@router.get("/api/v1/social-ops/analytics")
def api_get_social_analytics(request: Request, platform: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    launcher.reap_stale()
    dash = social_ops.get_analytics_dashboard(platform_filter=platform)
    if allowed is not None:
        dash = _filter_analytics_for_acl(dash, allowed)
    return {"data": dash}


@router.get("/api/v1/social-ops/analytics/export.csv")
def api_export_social_analytics_csv(request: Request):
    allowed = security.enforce_plugin_profile_acl(request)
    if allowed is None:
        csv_text = "\ufeff" + social_ops.export_analytics_csv()
    else:
        dash = _filter_analytics_for_acl(social_ops.get_analytics_dashboard(), allowed)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "窗口名称", "平台", "账号 Handle", "出口地区/IP", "粉丝数", "净增粉",
            "累计发帖", "点赞", "评论", "更新时间",
        ])
        for a in dash["accounts"]:
            writer.writerow([
                a["profile_name"],
                a["platform"],
                a["handle"],
                f"{a['proxy_country']} {a['proxy_exit_ip']}".strip(),
                a["followers"],
                a["followers_delta"],
                a["posts_count"],
                a["likes_7d"],
                a["comments_7d"],
                a["captured_at"] or "",
            ])
        csv_text = "\ufeff" + buf.getvalue()
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-social-analytics.csv"'},
    )


@router.post("/api/v1/social-ops/accounts/{profile_id}/snapshot", status_code=201)
def api_record_account_snapshot(request: Request, profile_id: str, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    try:
        return {"data": social_ops.record_account_snapshot(profile_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/social-ops/accounts/{profile_id}/inspect")
def api_inspect_social_account(request: Request, profile_id: str, payload: dict[str, Any] | None = None):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    body = payload or {}
    try:
        return {
            "data": social_ops.inspect_profile_health_and_metrics(
                profile_id, auto_launch_slice=bool(body.get("auto_launch_slice", False))
            )
        }
    except launcher.LaunchError as exc:
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})
    except (cdp.CDPError, OSError) as exc:
        return JSONResponse(status_code=502, content={"error": {"code": "INSPECT_FAILED", "message": str(exc)}})
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/social-ops/accounts/inspect-all")
def api_inspect_all_social_accounts(request: Request, payload: dict[str, Any] | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    body = payload or {}
    auto_slice = bool(body.get("auto_launch_slice", False))
    with db.session() as conn:
        rows = conn.execute("SELECT id FROM profiles ORDER BY created_at ASC").fetchall()
    inspected: list[dict[str, Any]] = []
    for r in rows:
        pid = str(r["id"])
        if allowed is not None and pid not in allowed:
            continue
        try:
            inspected.append(
                social_ops.inspect_profile_health_and_metrics(pid, auto_launch_slice=auto_slice)
            )
        except Exception:  # noqa: BLE001
            pass
    return {"data": {"inspected_count": len(inspected), "snapshots": inspected}}


@router.get("/api/v1/social-ops/competitors")
def api_list_competitors(request: Request, platform: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    items = social_ops.list_competitors(platform=platform)
    if allowed is not None:
        items = [c for c in items if str(c.get("scout_profile_id") or "") in allowed]
    return {"data": items}


@router.post("/api/v1/social-ops/competitors", status_code=201)
def api_create_competitor(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("scout_profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": social_ops.create_competitor(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/social-ops/competitors/{comp_id}")
def api_delete_competitor(request: Request, comp_id: str):
    _require_row_profile_acl(request, "social_competitors", comp_id, column="scout_profile_id")
    ok = social_ops.delete_competitor(comp_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "竞品记录不存在"}})
    return {"data": {"deleted": True, "id": comp_id}}


@router.get("/api/v1/social-ops/signals")
def api_list_signals(request: Request, sentiment: str = "all", status: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    items = social_ops.list_signals(sentiment=sentiment, status=status)
    if allowed is not None:
        items = [s for s in items if str(s.get("profile_id") or "") in allowed]
    return {"data": items}


@router.post("/api/v1/social-ops/signals", status_code=201)
def api_create_signal(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": social_ops.create_signal(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/social-ops/signals/{sig_id}")
def api_update_signal(request: Request, sig_id: str, payload: dict[str, Any]):
    _require_row_profile_acl(request, "social_signals", sig_id, column="profile_id")
    try:
        return {
            "data": social_ops.update_signal_status(
                sig_id,
                str(payload.get("status") or "followed_up"),
                payload.get("ai_suggested_reply"),
            )
        }
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/social-ops/warmup")
def api_list_social_warmup(request: Request):
    allowed = security.enforce_plugin_profile_acl(request)
    data = social_ops.list_warmup_plans()
    if allowed is not None and isinstance(data, dict):
        plans = [p for p in (data.get("plans") or []) if str(p.get("profile_id") or "") in allowed]
        data = {**data, "plans": plans}
    return {"data": data}


@router.post("/api/v1/social-ops/warmup", status_code=201)
def api_enroll_social_warmup(request: Request, payload: dict[str, Any]):
    body = payload or {}
    raw_pids = body.get("profile_ids")
    pids = [str(x).strip() for x in raw_pids if str(x).strip()] if isinstance(raw_pids, list) else []
    if body.get("profile_id"):
        pids.append(str(body["profile_id"]).strip())
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=pids,
        require_nonempty_profiles=True,
    )
    try:
        return {"data": social_ops.enroll_warmup_plan(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/warmup/templates", status_code=201)
def api_create_custom_warmup_template(request: Request, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        return {"data": social_ops.save_custom_warmup_template(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.put("/api/v1/social-ops/warmup/templates/{tpl_key}")
def api_update_custom_warmup_template(request: Request, tpl_key: str, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        return {"data": social_ops.save_custom_warmup_template(payload, tpl_key=tpl_key)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/social-ops/warmup/templates/{tpl_key}")
def api_delete_custom_warmup_template(request: Request, tpl_key: str):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        ok = social_ops.delete_custom_warmup_template(tpl_key)
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "自定义模版不存在"}})
    return {"data": {"deleted": True, "key": tpl_key}}


@router.patch("/api/v1/social-ops/warmup/{plan_id}")
def api_update_social_warmup(request: Request, plan_id: str, payload: dict[str, Any]):
    _require_row_profile_acl(request, "social_warmup_plans", plan_id, column="profile_id")
    try:
        return {"data": social_ops.update_warmup_plan(plan_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/social-ops/warmup/{plan_id}/advance")
def api_advance_social_warmup(request: Request, plan_id: str, payload: dict[str, Any] | None = None):
    _require_row_profile_acl(request, "social_warmup_plans", plan_id, column="profile_id")
    body = payload or {}
    try:
        return {
            "data": social_ops.advance_warmup_day(
                plan_id, auto_launch_slice=bool(body.get("auto_launch_slice", False))
            )
        }
    except launcher.LaunchError as exc:
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})
    except (cdp.CDPError, OSError) as exc:
        return JSONResponse(status_code=502, content={"error": {"code": "WARMUP_FAILED", "message": str(exc)}})
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/social-ops/warmup/{plan_id}/schedule-week", status_code=201)
def api_schedule_warmup_week(request: Request, plan_id: str, payload: dict[str, Any] | None = None):
    _require_row_profile_acl(request, "social_warmup_plans", plan_id, column="profile_id")
    body = payload or {}
    try:
        return {
            "data": social_ops.generate_warmup_calendar_tasks(
                plan_id, days_ahead=int(body.get("days_ahead") or 5)
            )
        }
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.delete("/api/v1/social-ops/warmup/{plan_id}")
def api_delete_social_warmup(request: Request, plan_id: str):
    _require_row_profile_acl(request, "social_warmup_plans", plan_id, column="profile_id")
    ok = social_ops.delete_warmup_plan(plan_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "养号计划不存在"}})
    return {"data": {"deleted": True, "id": plan_id}}
