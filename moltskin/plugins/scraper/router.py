"""数据采集工作台 API 路由（号池轮转 · 隔离世界提取 · 14 平台 Site CLI · 导出与截图）。"""

from __future__ import annotations

import re
from threading import Thread
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from moltskin.services.core import cdp, config, extensions_loader, scraper_ops

router = APIRouter(tags=["scraper-ops"])


@router.get("/api/v1/scraper-ops/dashboard")
def api_scraper_dashboard(job_id: str | None = None):
    return {"data": scraper_ops.get_scraper_dashboard(job_id=job_id)}


@router.get("/api/v1/scraper-ops/jobs")
def api_list_scraper_jobs():
    return {"data": scraper_ops.list_jobs()}


@router.post("/api/v1/scraper-ops/jobs", status_code=201)
def api_create_scraper_job(payload: dict[str, Any]):
    try:
        return {"data": scraper_ops.create_job(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/scraper-ops/jobs/{job_id}")
def api_delete_scraper_job(job_id: str):
    ok = scraper_ops.delete_job(job_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "采集任务不存在"}})
    return {"data": {"deleted": True, "id": job_id}}


@router.post("/api/v1/scraper-ops/jobs/{job_id}/run")
def api_run_scraper_job(job_id: str, payload: dict[str, Any] | None = None):
    body = payload or {}
    reset_prog = bool(body.get("reset_progress", False))
    if bool(body.get("async_run", False)):
        Thread(
            target=scraper_ops.execute_scraper_job,
            args=(job_id,),
            kwargs={"reset_progress": reset_prog},
            daemon=True,
        ).start()
        return {"data": {"job_id": job_id, "status": "running", "async": True}}
    try:
        return {"data": scraper_ops.execute_scraper_job(job_id, reset_progress=reset_prog)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.get("/api/v1/scraper-ops/records")
def api_list_scraper_records(job_id: str | None = None, limit: int = 200):
    return {"data": scraper_ops.list_records(job_id=job_id, limit=limit)}


@router.post("/api/v1/scraper-ops/capture-live")
def api_capture_live_scraper_window(payload: dict[str, Any]):
    try:
        return {"data": scraper_ops.capture_live_window_page(payload or {})}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/scraper-ops/jobs/{job_id}/records", status_code=201)
def api_create_scraper_record(job_id: str, payload: dict[str, Any]):
    try:
        return {"data": scraper_ops.create_record_manual(job_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/scraper-ops/records/{record_id}")
def api_delete_scraper_record(record_id: str):
    ok = scraper_ops.delete_record(record_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "结果记录不存在"}})
    return {"data": {"deleted": True, "id": record_id}}


@router.post("/api/v1/scraper-ops/records/push-to-social")
def api_push_scraper_records_to_social(payload: dict[str, Any]):
    # Soft dependency guard: only block when the optional social plugin is explicitly disabled.
    records = extensions_loader.discover_all_records()
    if "social" in records and not extensions_loader.is_extension_enabled("social"):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "PLUGIN_DEPENDENCY_DISABLED",
                    "message": "请先在「扩展中心 → 工作台插件」启用「社媒运营工作台」插件，再推送至社媒询盘线索。",
                }
            },
        )
    try:
        record_ids = payload.get("record_ids") if isinstance(payload.get("record_ids"), list) else []
        target_pid = str(payload.get("target_profile_id") or "").strip() or None
        return {
            "data": scraper_ops.push_records_to_social_signals(
                record_ids,
                target_profile_id=target_pid,
            )
        }
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/scraper-ops/records/export.csv")
def api_export_scraper_records_csv(job_id: str | None = None):
    csv_text = "\ufeff" + scraper_ops.export_records_csv(job_id=job_id)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-scraper-records.csv"'},
    )


@router.get("/api/v1/scraper-ops/records/export.jsonl")
def api_export_scraper_records_jsonl(job_id: str | None = None):
    jsonl_text = scraper_ops.export_records_jsonl(job_id=job_id)
    return Response(
        content=jsonl_text.encode("utf-8"),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-scraper-records.jsonl"'},
    )


@router.get("/api/v1/scraper-ops/records/export.md")
def api_export_scraper_records_markdown(job_id: str | None = None):
    md_text = scraper_ops.export_records_markdown(job_id=job_id)
    return Response(
        content=md_text.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-scraper-records.md"'},
    )


@router.get("/api/v1/scraper-ops/screenshots/{shot_name}")
def api_get_scraper_screenshot(shot_name: str):
    if not re.fullmatch(r"shot_[a-f0-9]{12}\.png", shot_name or ""):
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "截图不存在"}})
    shot_path = config.DATA_DIR / "scraper_shots" / shot_name
    if not shot_path.is_file():
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "截图文件不存在"}})
    return Response(content=shot_path.read_bytes(), media_type="image/png")


@router.get("/api/v1/scraper-ops/collect-window")
def api_get_collect_window():
    return {"data": scraper_ops.get_collect_window()}


@router.put("/api/v1/scraper-ops/collect-window")
def api_set_collect_window(payload: dict[str, Any]):
    try:
        return {"data": scraper_ops.set_collect_window(payload or {})}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/scraper-ops/site-cli/directory")
def api_site_cli_directory():
    return {"data": scraper_ops.get_site_cli_directory()}


@router.post("/api/v1/scraper-ops/site-cli/run")
def api_site_cli_run(payload: dict[str, Any]):
    try:
        return {"data": scraper_ops.execute_site_cli_action(payload or {})}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except cdp.CDPError as exc:
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})


@router.post("/api/v1/scraper-ops/site-cli/save-records", status_code=201)
def api_site_cli_save_records(payload: dict[str, Any]):
    try:
        return {"data": scraper_ops.save_site_cli_result_to_records(payload or {})}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})
