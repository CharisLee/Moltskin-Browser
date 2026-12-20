"""社媒运营工作台 API 路由（发帖日历 · 证据回执 · 通知 · 数据检测 · 竞品雷达 · 7/14 天阶梯养号）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, StrictBool, StrictInt

from moltskin.services.core import cdp, db, launcher, social_ops, task_state
from moltskin.services.routers.social_suite import _local_media_scope_denied

router = APIRouter(tags=["social-ops"])


@router.get("/api/v1/social-ops/calendar")
def api_list_calendar_tasks(
    domain: str = "social",
    month: str | None = None,
    profile_id: str | None = None,
    status: str | None = None,
):
    return {
        "data": social_ops.list_calendar_tasks(
            domain=domain, month=month, profile_id=profile_id, status=status
        )
    }


@router.post("/api/v1/social-ops/calendar", status_code=201)
def api_create_calendar_task(request: Request, payload: dict[str, Any]):
    denied = _local_media_scope_denied(request, payload)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.create_calendar_task(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/calendar/batch", status_code=201)
def api_batch_create_calendar_tasks(request: Request, payload: dict[str, Any]):
    denied = _local_media_scope_denied(request, payload)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.batch_create_calendar_tasks(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/calendar/fanout", status_code=201)
def api_fanout_calendar_tasks(request: Request, payload: dict[str, Any]):
    denied = _local_media_scope_denied(request, payload)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.fanout_calendar_tasks(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/social-ops/evidence/{filename}")
def api_get_social_evidence_screenshot(filename: str):
    try:
        target, mime = social_ops.get_evidence_file_path(filename)
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    return FileResponse(target, media_type=mime)


@router.post("/api/v1/social-ops/calendar/emergency-pause")
def api_emergency_pause_calendar(payload: dict[str, Any] | None = None):
    body = payload or {}
    profile_id = str(body.get("profile_id") or "").strip() or None
    domain = str(body.get("domain") or "social").strip() or "social"
    return {"data": social_ops.emergency_pause_scheduled_tasks(domain=domain, profile_id=profile_id)}


@router.post("/api/v1/social-ops/calendar/resume-paused")
def api_resume_paused_calendar(payload: dict[str, Any] | None = None):
    body = payload or {}
    domain = str(body.get("domain") or "social").strip() or "social"
    return {"data": social_ops.resume_paused_tasks(domain=domain)}


@router.post("/api/v1/social-ops/calendar/{task_id}/open-manage")
def api_open_task_post_manager(task_id: str):
    try:
        return {"data": social_ops.open_task_post_manager(task_id)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/calendar/{task_id}/focus-window")
def api_focus_task_window(task_id: str):
    try:
        return {"data": social_ops.focus_task_window(task_id)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/social-ops/notifications")
def api_list_social_notifications(limit: int = 50):
    return {"data": social_ops.list_social_notifications(limit=limit)}


@router.delete("/api/v1/social-ops/notifications")
def api_clear_social_notifications():
    return {"data": social_ops.clear_social_notifications()}


@router.post("/api/v1/social-ops/notifications/test")
def api_test_social_notification(payload: dict[str, Any] | None = None):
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
    denied = _local_media_scope_denied(request, payload)
    if denied is not None:
        return denied
    try:
        return {"data": social_ops.update_calendar_task(task_id, payload)}
    except task_state.TaskConflict:
        raise
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/social-ops/calendar/{task_id}")
def api_delete_calendar_task(task_id: str, version: int | None = None):
    ok = social_ops.delete_calendar_task(task_id, expected_version=version)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "任务不存在"}})
    return {"data": {"deleted": True, "id": task_id}}


@router.post("/api/v1/social-ops/calendar/{task_id}/run")
def api_run_calendar_task(task_id: str, version: int | None = None):
    try:
        return {"data": social_ops.execute_calendar_task(task_id, expected_version=version)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


class PostReview(BaseModel):
    version: StrictInt
    published: StrictBool


@router.post("/api/v1/social-ops/calendar/{task_id}/review")
def api_review_calendar_task(task_id: str, payload: PostReview):
    return {"data": task_state.resolve_post_review(task_id, payload.version, payload.published)}


@router.get("/api/v1/social-ops/analytics")
def api_get_social_analytics(platform: str = "all"):
    launcher.reap_stale()
    return {"data": social_ops.get_analytics_dashboard(platform_filter=platform)}


@router.get("/api/v1/social-ops/analytics/export.csv")
def api_export_social_analytics_csv():
    csv_text = "\ufeff" + social_ops.export_analytics_csv()
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-social-analytics.csv"'},
    )


@router.post("/api/v1/social-ops/accounts/{profile_id}/snapshot", status_code=201)
def api_record_account_snapshot(profile_id: str, payload: dict[str, Any]):
    try:
        return {"data": social_ops.record_account_snapshot(profile_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/social-ops/accounts/{profile_id}/inspect")
def api_inspect_social_account(profile_id: str, payload: dict[str, Any] | None = None):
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
def api_inspect_all_social_accounts(payload: dict[str, Any] | None = None):
    body = payload or {}
    auto_slice = bool(body.get("auto_launch_slice", False))
    with db.session() as conn:
        rows = conn.execute("SELECT id FROM profiles ORDER BY created_at ASC").fetchall()
    inspected: list[dict[str, Any]] = []
    for r in rows:
        try:
            inspected.append(
                social_ops.inspect_profile_health_and_metrics(r["id"], auto_launch_slice=auto_slice)
            )
        except Exception:  # noqa: BLE001
            pass
    return {"data": {"inspected_count": len(inspected), "snapshots": inspected}}


@router.get("/api/v1/social-ops/competitors")
def api_list_competitors(platform: str = "all"):
    return {"data": social_ops.list_competitors(platform=platform)}


@router.post("/api/v1/social-ops/competitors", status_code=201)
def api_create_competitor(payload: dict[str, Any]):
    try:
        return {"data": social_ops.create_competitor(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/social-ops/competitors/{comp_id}")
def api_delete_competitor(comp_id: str):
    ok = social_ops.delete_competitor(comp_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "竞品记录不存在"}})
    return {"data": {"deleted": True, "id": comp_id}}


@router.get("/api/v1/social-ops/signals")
def api_list_signals(sentiment: str = "all", status: str = "all"):
    return {"data": social_ops.list_signals(sentiment=sentiment, status=status)}


@router.post("/api/v1/social-ops/signals", status_code=201)
def api_create_signal(payload: dict[str, Any]):
    try:
        return {"data": social_ops.create_signal(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/social-ops/signals/{sig_id}")
def api_update_signal(sig_id: str, payload: dict[str, Any]):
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
def api_list_social_warmup():
    return {"data": social_ops.list_warmup_plans()}


@router.post("/api/v1/social-ops/warmup", status_code=201)
def api_enroll_social_warmup(payload: dict[str, Any]):
    try:
        return {"data": social_ops.enroll_warmup_plan(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/social-ops/warmup/templates", status_code=201)
def api_create_custom_warmup_template(payload: dict[str, Any]):
    try:
        return {"data": social_ops.save_custom_warmup_template(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.put("/api/v1/social-ops/warmup/templates/{tpl_key}")
def api_update_custom_warmup_template(tpl_key: str, payload: dict[str, Any]):
    try:
        return {"data": social_ops.save_custom_warmup_template(payload, tpl_key=tpl_key)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/social-ops/warmup/templates/{tpl_key}")
def api_delete_custom_warmup_template(tpl_key: str):
    try:
        ok = social_ops.delete_custom_warmup_template(tpl_key)
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "自定义模版不存在"}})
    return {"data": {"deleted": True, "key": tpl_key}}


@router.patch("/api/v1/social-ops/warmup/{plan_id}")
def api_update_social_warmup(plan_id: str, payload: dict[str, Any]):
    try:
        return {"data": social_ops.update_warmup_plan(plan_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/social-ops/warmup/{plan_id}/advance")
def api_advance_social_warmup(plan_id: str, payload: dict[str, Any] | None = None):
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
def api_schedule_warmup_week(plan_id: str, payload: dict[str, Any] | None = None):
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
def api_delete_social_warmup(plan_id: str):
    ok = social_ops.delete_warmup_plan(plan_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "养号计划不存在"}})
    return {"data": {"deleted": True, "id": plan_id}}
