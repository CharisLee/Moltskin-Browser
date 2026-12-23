"""数据采集工作台 API 路由（号池轮转 · 隔离世界提取 · 14 平台 Site CLI · 导出与截图）。"""

from __future__ import annotations

import csv
import io
import json
import re
from threading import Thread
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from moltskin.services.core import cdp, config, db, extensions_loader, scraper_ops, security

router = APIRouter(tags=["scraper-ops"])


def _parse_pool_ids(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except ValueError:
            pass
    return []


def _job_is_allowed(pool_ids: list[str], allowed: frozenset[str]) -> bool:
    # Empty pool_profile_ids expands to all profiles in DB; deny for profile-scoped tokens.
    return bool(pool_ids) and all(pid in allowed for pid in pool_ids)


def _lookup_job_pool(job_id: str) -> tuple[bool, list[str]]:
    with db.session() as conn:
        row = conn.execute("SELECT pool_profile_ids FROM scraper_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return False, []
    return True, _parse_pool_ids(row["pool_profile_ids"])


def _require_job_acl(allowed: frozenset[str] | None, job_id: str) -> None:
    if allowed is None:
        return
    exists, pool_ids = _lookup_job_pool(job_id)
    if exists and not _job_is_allowed(pool_ids, allowed):
        raise HTTPException(
            403,
            detail={"code": "PROFILE_ACL_DENIED", "message": f"当前受限环境白名单 token 无权操作采集任务 {job_id}"},
        )


def _require_record_acl(allowed: frozenset[str] | None, record_id: str) -> None:
    if allowed is None:
        return
    with db.session() as conn:
        row = conn.execute(
            "SELECT r.profile_id, j.pool_profile_ids "
            "FROM scraper_records r LEFT JOIN scraper_jobs j ON j.id = r.job_id "
            "WHERE r.id = ?",
            (record_id,),
        ).fetchone()
    if row is None:
        return
    rec_pid = str(row["profile_id"] or "").strip()
    if rec_pid:
        security.require_bound_profile_acl(allowed, rec_pid)
        return
    pool_ids = _parse_pool_ids(row["pool_profile_ids"])
    if not _job_is_allowed(pool_ids, allowed):
        raise HTTPException(
            403,
            detail={"code": "PROFILE_ACL_DENIED", "message": f"当前受限环境白名单 token 无权操作采集记录 {record_id}"},
        )


def _filter_records_for_acl(
    records: list[dict[str, Any]],
    allowed: frozenset[str],
    allowed_job_ids: set[str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rec in records:
        pid = str(rec.get("profile_id") or "").strip()
        if pid:
            if pid in allowed:
                out.append(rec)
        elif str(rec.get("job_id") or "") in allowed_job_ids:
            out.append(rec)
    return out


def _allowed_job_id_set(allowed: frozenset[str]) -> set[str]:
    with db.session() as conn:
        rows = conn.execute("SELECT id, pool_profile_ids FROM scraper_jobs").fetchall()
    return {
        str(r["id"])
        for r in rows
        if _job_is_allowed(_parse_pool_ids(r["pool_profile_ids"]), allowed)
    }


def _export_filtered_records_csv(records: list[dict[str, Any]]) -> str:
    keys: list[str] = []
    seen: set[str] = set()
    for r in records:
        data = r.get("data") if isinstance(r.get("data"), dict) else {}
        for k in data:
            if k not in seen:
                seen.add(k)
                keys.append(k)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "job_id", "source_url", "profile_id", "captured_at", *keys])
    for r in records:
        data = r.get("data") if isinstance(r.get("data"), dict) else {}
        writer.writerow([
            r.get("id") or "",
            r.get("job_id") or "",
            r.get("source_url") or "",
            r.get("profile_id") or "",
            r.get("captured_at") or "",
            *[data.get(k, "") for k in keys],
        ])
    return buf.getvalue()


def _export_filtered_records_jsonl(records: list[dict[str, Any]]) -> str:
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + ("\n" if records else "")


def _export_filtered_records_md(records: list[dict[str, Any]]) -> str:
    lines = ["# Scraper Records", ""]
    for idx, r in enumerate(records, start=1):
        lines.append(f"## {idx}. {r.get('source_url') or r.get('id') or ''}")
        lines.append("```json")
        lines.append(json.dumps(r.get("data") or {}, ensure_ascii=False, indent=2))
        lines.append("```")
        lines.append("")
    return "\n".join(lines)


@router.get("/api/v1/scraper-ops/dashboard")
def api_scraper_dashboard(request: Request, job_id: str | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    if job_id:
        _require_job_acl(allowed, job_id)
    dash = scraper_ops.get_scraper_dashboard(job_id=job_id)
    if allowed is not None:
        jobs = [j for j in (dash.get("jobs") or []) if _job_is_allowed(_parse_pool_ids(j.get("pool_profile_ids")), allowed)]
        allowed_jids = {str(j["id"]) for j in jobs}
        records = _filter_records_for_acl(dash.get("records") or [], allowed, allowed_jids)
        pool = [p for p in (dash.get("eligible_profiles") or []) if str(p.get("id") or "") in allowed]
        email_cnt = sum(
            1 for r in records
            if isinstance(r.get("data"), dict) and str(r["data"].get("email") or "").strip()
        )
        exported_cnt = sum(1 for r in records if r.get("exported_to_social"))
        dash = {
            **dash,
            "summary": {
                "total_jobs": len(jobs),
                "running_or_ready_jobs": sum(1 for j in jobs if j.get("status") in ("ready", "running")),
                "cooldown_jobs": sum(1 for j in jobs if j.get("status") == "paused_cooldown"),
                "total_records": len(records),
                "email_records_count": email_cnt,
                "exported_to_social_count": exported_cnt,
                "eligible_pool_windows": len(pool),
                "running_pool_windows": sum(1 for p in pool if p.get("is_running")),
            },
            "eligible_profiles": pool,
            "jobs": jobs,
            "records": records,
        }
    return {"data": dash}


@router.get("/api/v1/scraper-ops/jobs")
def api_list_scraper_jobs(request: Request):
    allowed = security.enforce_plugin_profile_acl(request)
    jobs = scraper_ops.list_jobs()
    if allowed is not None:
        jobs = [j for j in jobs if _job_is_allowed(_parse_pool_ids(j.get("pool_profile_ids")), allowed)]
    return {"data": jobs}


@router.post("/api/v1/scraper-ops/jobs", status_code=201)
def api_create_scraper_job(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=_parse_pool_ids(body.get("pool_profile_ids")),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": scraper_ops.create_job(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/scraper-ops/jobs/{job_id}")
def api_delete_scraper_job(request: Request, job_id: str):
    allowed = security.enforce_plugin_profile_acl(request)
    _require_job_acl(allowed, job_id)
    ok = scraper_ops.delete_job(job_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "采集任务不存在"}})
    return {"data": {"deleted": True, "id": job_id}}


@router.post("/api/v1/scraper-ops/jobs/{job_id}/run")
def api_run_scraper_job(request: Request, job_id: str, payload: dict[str, Any] | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    _require_job_acl(allowed, job_id)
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
def api_list_scraper_records(request: Request, job_id: str | None = None, limit: int = 200):
    allowed = security.enforce_plugin_profile_acl(request)
    if job_id:
        _require_job_acl(allowed, job_id)
    records = scraper_ops.list_records(job_id=job_id, limit=limit)
    if allowed is not None:
        records = _filter_records_for_acl(records, allowed, _allowed_job_id_set(allowed))
    return {"data": records}


@router.post("/api/v1/scraper-ops/capture-live")
def api_capture_live_scraper_window(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": scraper_ops.capture_live_window_page(body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/scraper-ops/jobs/{job_id}/records", status_code=201)
def api_create_scraper_record(request: Request, job_id: str, payload: dict[str, Any]):
    body = payload or {}
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),) if body.get("profile_id") else (),
    )
    _require_job_acl(allowed, job_id)
    try:
        return {"data": scraper_ops.create_record_manual(job_id, body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/scraper-ops/records/{record_id}")
def api_delete_scraper_record(request: Request, record_id: str):
    allowed = security.enforce_plugin_profile_acl(request)
    _require_record_acl(allowed, record_id)
    ok = scraper_ops.delete_record(record_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "结果记录不存在"}})
    return {"data": {"deleted": True, "id": record_id}}


@router.post("/api/v1/scraper-ops/records/push-to-social")
def api_push_scraper_records_to_social(request: Request, payload: dict[str, Any]):
    body = payload or {}
    target_pid = str(body.get("target_profile_id") or "").strip() or None
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=(target_pid,) if target_pid else (),
        require_nonempty_profiles=True,
    )
    record_ids = body.get("record_ids") if isinstance(body.get("record_ids"), list) else []
    if allowed is not None:
        for rid in record_ids:
            _require_record_acl(allowed, str(rid))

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
        return {
            "data": scraper_ops.push_records_to_social_signals(
                record_ids,
                target_profile_id=target_pid,
            )
        }
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/scraper-ops/records/export.csv")
def api_export_scraper_records_csv(request: Request, job_id: str | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    if job_id:
        _require_job_acl(allowed, job_id)
    if allowed is None:
        csv_text = "\ufeff" + scraper_ops.export_records_csv(job_id=job_id)
    else:
        recs = _filter_records_for_acl(
            scraper_ops.list_records(job_id=job_id, limit=5000), allowed, _allowed_job_id_set(allowed)
        )
        csv_text = "\ufeff" + _export_filtered_records_csv(recs)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-scraper-records.csv"'},
    )


@router.get("/api/v1/scraper-ops/records/export.jsonl")
def api_export_scraper_records_jsonl(request: Request, job_id: str | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    if job_id:
        _require_job_acl(allowed, job_id)
    if allowed is None:
        jsonl_text = scraper_ops.export_records_jsonl(job_id=job_id)
    else:
        recs = _filter_records_for_acl(
            scraper_ops.list_records(job_id=job_id, limit=5000), allowed, _allowed_job_id_set(allowed)
        )
        jsonl_text = _export_filtered_records_jsonl(recs)
    return Response(
        content=jsonl_text.encode("utf-8"),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-scraper-records.jsonl"'},
    )


@router.get("/api/v1/scraper-ops/records/export.md")
def api_export_scraper_records_markdown(request: Request, job_id: str | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    if job_id:
        _require_job_acl(allowed, job_id)
    if allowed is None:
        md_text = scraper_ops.export_records_markdown(job_id=job_id)
    else:
        recs = _filter_records_for_acl(
            scraper_ops.list_records(job_id=job_id, limit=5000), allowed, _allowed_job_id_set(allowed)
        )
        md_text = _export_filtered_records_md(recs)
    return Response(
        content=md_text.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-scraper-records.md"'},
    )


@router.get("/api/v1/scraper-ops/screenshots/{shot_name}")
def api_get_scraper_screenshot(request: Request, shot_name: str):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    if not re.fullmatch(r"shot_[a-f0-9]{12}\.png", shot_name or ""):
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "截图不存在"}})
    shot_path = config.DATA_DIR / "scraper_shots" / shot_name
    if not shot_path.is_file():
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "截图文件不存在"}})
    return Response(content=shot_path.read_bytes(), media_type="image/png")


@router.get("/api/v1/scraper-ops/collect-window")
def api_get_collect_window(request: Request):
    allowed = security.enforce_plugin_profile_acl(request)
    data = scraper_ops.get_collect_window()
    if allowed is not None and isinstance(data, dict):
        pid = str(data.get("profile_id") or "").strip()
        if pid and pid not in allowed:
            data = {**data, "profile_id": None, "profile": None}
    return {"data": data}


@router.put("/api/v1/scraper-ops/collect-window")
def api_set_collect_window(request: Request, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        return {"data": scraper_ops.set_collect_window(payload or {})}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.get("/api/v1/scraper-ops/site-cli/directory")
def api_site_cli_directory():
    return {"data": scraper_ops.get_site_cli_directory()}


@router.post("/api/v1/scraper-ops/site-cli/run")
def api_site_cli_run(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": scraper_ops.execute_site_cli_action(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except cdp.CDPError as exc:
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})


@router.post("/api/v1/scraper-ops/site-cli/save-records", status_code=201)
def api_site_cli_save_records(request: Request, payload: dict[str, Any]):
    body = payload or {}
    allowed = security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    if body.get("job_id"):
        _require_job_acl(allowed, str(body["job_id"]))
    try:
        return {"data": scraper_ops.save_site_cli_result_to_records(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})
