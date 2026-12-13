"""Sales & High-Net-Worth Social Inquiry Workspace API routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from ..core import sales_ops, security

router = APIRouter(tags=["sales-ops"])


def _enforce_profile_acl(request: Request, profile_id: str) -> None:
    pid = (profile_id or "").strip()
    if not pid:
        return
    auth = getattr(request.state, "auth", None)
    if auth is not None:
        ok_acl, acl_code, acl_msg = security.check_profile_acl(auth, [pid])
        if not ok_acl:
            raise HTTPException(403, detail={"code": acl_code or "PROFILE_ACL_DENIED", "message": acl_msg})


@router.get("/api/v1/sales-ops/overview")
def sales_overview(
    q: str = "",
    channel: str = "",
    tier: str = "",
    stage: str = "",
    profile_id: str = "",
    job_id: str = "",
    overdue_only: bool = False,
    rhythm: str = "",
    view: Literal["full", "inbox", "radar", "import"] = "full",
):
    if view == "import":
        return {"data": {"scraper_jobs": sales_ops.list_scraper_jobs_for_sales()}}
    if view == "radar":
        candidates, total = sales_ops.radar_page()
        return {
            "data": {
                "radar_presets": sales_ops.RADAR_PRESETS,
                "radar_candidates": candidates,
                "summary": {"radar_pending": total},
            }
        }
    data = sales_ops.list_leads(
        q=q,
        channel=channel,
        tier=tier,
        stage=stage,
        profile_id=profile_id,
        job_id=job_id,
        overdue_only=overdue_only,
        rhythm=rhythm,
    )
    if view == "inbox":
        return {"data": data}
    data["scraper_jobs"] = sales_ops.list_scraper_jobs_for_sales()
    data["reply_scenarios"] = sales_ops.REPLY_SCENARIOS
    data["reply_languages"] = sales_ops.REPLY_LANGUAGES
    data["radar_presets"] = sales_ops.RADAR_PRESETS
    data["radar_candidates"] = sales_ops.list_radar_candidates(status="pending")
    return {"data": data}


@router.post("/api/v1/sales-ops/leads", status_code=201)
def create_sales_lead(request: Request, payload: dict[str, Any]):
    _enforce_profile_acl(request, str(payload.get("profile_id") or ""))
    try:
        item = sales_ops.create_lead(payload)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_SALES_LEAD", "message": str(exc)}) from exc
    return {"data": item}


@router.get("/api/v1/sales-ops/leads/{lead_id}")
def get_sales_lead(lead_id: str):
    try:
        return {"data": sales_ops.get_lead(lead_id)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc


@router.patch("/api/v1/sales-ops/leads/{lead_id}")
def update_sales_lead(lead_id: str, request: Request, payload: dict[str, Any]):
    _enforce_profile_acl(request, str(payload.get("profile_id") or ""))
    try:
        item = sales_ops.update_lead(lead_id, payload)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_SALES_LEAD", "message": str(exc)}) from exc
    return {"data": item}


@router.delete("/api/v1/sales-ops/leads/{lead_id}")
def delete_sales_lead(lead_id: str):
    try:
        sales_ops.delete_lead(lead_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    return {"data": {"deleted": lead_id}}


@router.post("/api/v1/sales-ops/leads/batch")
def batch_sales_leads(request: Request, payload: dict[str, Any]):
    action = str(payload.get("action") or "update").strip().lower()
    raw_ids = payload.get("lead_ids")
    lead_ids = [str(x).strip() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else []
    auth = getattr(request.state, "auth", None)
    if auth is not None and lead_ids:
        pids: list[str] = []
        for lid in lead_ids:
            try:
                cur_pid = str(sales_ops.get_lead(lid).get("profile_id") or "").strip()
                if cur_pid:
                    pids.append(cur_pid)
            except KeyError:
                continue
        if pids:
            ok_acl, acl_code, acl_msg = security.check_profile_acl(auth, list(dict.fromkeys(pids)))
            if not ok_acl:
                raise HTTPException(403, detail={"code": acl_code or "PROFILE_ACL_DENIED", "message": acl_msg})
    if action == "delete":
        try:
            return {"data": sales_ops.batch_delete_leads(lead_ids)}
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "INVALID_BATCH", "message": str(exc)}) from exc
    if action != "update":
        raise HTTPException(422, detail={"code": "INVALID_BATCH", "message": "不支持的批量操作"})
    pid = str(payload.get("profile_id")).strip() if "profile_id" in payload and payload.get("profile_id") is not None else None
    if pid:
        _enforce_profile_acl(request, pid)
    try:
        res = sales_ops.batch_update_leads(
            lead_ids,
            stage=str(payload["stage"]) if "stage" in payload and payload.get("stage") else None,
            intent_tier=str(payload["intent_tier"]) if "intent_tier" in payload and payload.get("intent_tier") else None,
            profile_id=pid,
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_BATCH", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/leads/{lead_id}/activities", status_code=201)
def add_sales_activity(lead_id: str, request: Request, payload: dict[str, Any]):
    _enforce_profile_acl(request, str(payload.get("profile_id") or ""))
    source = payload.get("window_source")
    if source is not None and not isinstance(source, dict):
        raise HTTPException(422, detail={"code": "INVALID_ACTIVITY", "message": "缺少窗口来源"})
    try:
        item = sales_ops.add_activity(
            lead_id,
            kind=str(payload.get("kind") or "note"),
            direction=str(payload.get("direction") or "outbound"),
            content=str(payload.get("content") or ""),
            profile_id=str(payload.get("profile_id") or ""),
            next_followup_at=payload.get("next_followup_at") if "next_followup_at" in payload else None,
            new_stage=str(payload.get("stage") or "") or None,
            window_source=source,
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_ACTIVITY", "message": str(exc)}) from exc
    return {"data": item}


@router.post("/api/v1/sales-ops/leads/{lead_id}/open-chat")
def open_sales_lead_chat(lead_id: str, request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    override_pid = str(body.get("profile_id") or "").strip()
    target = "post" if str(body.get("target") or "").strip().lower() == "post" else "profile"
    try:
        lead = sales_ops.get_lead(lead_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    _enforce_profile_acl(request, override_pid or str(lead.get("profile_id") or ""))
    try:
        res = sales_ops.open_lead_chat(lead_id, override_profile_id=override_pid, target=target)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "OPEN_CHAT_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "OPEN_CHAT_FAILED", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/leads/{lead_id}/draft-reply")
def draft_sales_reply(lead_id: str, payload: dict[str, Any] | None = None):
    body = payload or {}
    try:
        res = sales_ops.generate_reply_draft(
            lead_id,
            scenario=str(body.get("scenario") or "icebreaker"),
            language=str(body.get("language") or "en"),
            offer_context=str(body.get("offer_context") or ""),
            tone=str(body.get("tone") or "professional_warm"),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/leads/{lead_id}/fill-reply")
def fill_sales_reply(lead_id: str, request: Request, payload: dict[str, Any]):
    override_pid = str(payload.get("profile_id") or "").strip()
    try:
        lead = sales_ops.get_lead(lead_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    _enforce_profile_acl(request, override_pid or str(lead.get("profile_id") or ""))
    try:
        res = sales_ops.fill_reply_to_window(
            lead_id,
            str(payload.get("text") or ""),
            override_profile_id=override_pid,
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "FILL_REPLY_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "FILL_REPLY_FAILED", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/parse-text")
def parse_sales_text(payload: dict[str, Any]):
    try:
        return {"data": sales_ops.parse_lead_text(str(payload.get("text") or ""))}
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_TEXT", "message": str(exc)}) from exc


@router.post("/api/v1/sales-ops/import-scraper")
def import_sales_from_scraper(request: Request, payload: dict[str, Any]):
    pid = str(payload.get("profile_id") or "").strip()
    _enforce_profile_acl(request, pid)
    job_id = str(payload.get("job_id") or "").strip()
    if not job_id:
        raise HTTPException(422, detail={"code": "MISSING_JOB_ID", "message": "请选择要导入的数据采集任务"})
    try:
        res = sales_ops.import_from_scraper_job(
            job_id,
            profile_id=pid,
            only_with_contact=bool(payload.get("only_with_contact", False)),
            min_followers=int(payload.get("min_followers") or 0),
            default_tier=str(payload.get("default_tier") or ""),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "IMPORT_ERROR", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/import-csv")
def import_sales_csv(
    request: Request,
    file: UploadFile = File(...),
    profile_id: str = Form(""),
):
    pid = (profile_id or "").strip()
    _enforce_profile_acl(request, pid)
    raw = file.file.read(5 * 1024 * 1024 + 1)
    try:
        res = sales_ops.import_leads_csv(raw, profile_id=pid)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_CSV", "message": str(exc)}) from exc
    return {"data": res}


@router.get("/api/v1/sales-ops/export-csv")
def export_sales_csv(
    ids: str = "",
    q: str = "",
    channel: str = "",
    tier: str = "",
    stage: str = "",
    profile_id: str = "",
    job_id: str = "",
):
    id_list = [s.strip() for s in ids.split(",") if s.strip()] if ids else None
    csv_text = sales_ops.export_leads_csv(
        ids=id_list, q=q, channel=channel, tier=tier, stage=stage, profile_id=profile_id, job_id=job_id,
    )
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="moltskin-sales-leads-{stamp}.csv"'},
    )


@router.post("/api/v1/sales-ops/scan-window")
def scan_sales_window(request: Request, payload: dict[str, Any]):
    pid = str(payload.get("profile_id") or "").strip()
    if not pid:
        raise HTTPException(422, detail={"code": "MISSING_PROFILE_ID", "message": "请选择要扫描的运行中指纹窗口"})
    _enforce_profile_acl(request, pid)
    try:
        res = sales_ops.scan_window_for_leads(pid)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "SCAN_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "SCAN_FAILED", "message": str(exc)}) from exc

    if payload.get("auto_save"):
        cands = res.get("candidates") or []
        if not cands:
            raise HTTPException(422, detail={"code": "NO_PROSPECT_FOUND", "message": "当前页面未识别出客户资料，请先打开客户主页或私信对话页"})
        top = cands[0]
        conflicts = top.get("conflicts") or []
        if conflicts:
            existing = sales_ops.get_lead(str(conflicts[0]["lead_id"]))
            res["created"] = False
            res["duplicate"] = True
            res["lead"] = existing
        else:
            conv_url = str(top.get("conversation_url") or res.get("page_url") or "")
            is_dm = any(tok in conv_url.lower() for tok in ("/messag", "/direct/", "whatsapp", "mail.google"))
            created = sales_ops.create_lead(
                {
                    "name": top.get("name") or res.get("page_title") or "新社媒客户",
                    "company": top.get("company") or "",
                    "role_title": top.get("role_title") or "",
                    "channel": top.get("channel") or "other",
                    "social_handle": top.get("social_handle") or "",
                    "email": top.get("email") or "",
                    "whatsapp": top.get("whatsapp") or "",
                    "phone": top.get("phone") or "",
                    "profile_id": pid,
                    "intent_tier": top.get("intent_tier") or "A",
                    "stage": "chatting" if is_dm else "to_contact",
                    "estimated_value": float(top.get("estimated_value") or 0),
                    "followers_count": int(top.get("followers_count") or 0),
                    "profile_url": top.get("profile_url") or res.get("page_url") or "",
                    "conversation_url": conv_url,
                    "last_message_snippet": top.get("last_message_snippet") or "",
                    "notes": top.get("notes") or top.get("last_message_snippet") or "",
                    "tags": top.get("tags") or [],
                    "source_type": "window_capture",
                }
            )
            res["created"] = True
            res["duplicate"] = False
            res["lead"] = created
    return {"data": res}


@router.get("/api/v1/sales-ops/radar/candidates")
def list_sales_radar_candidates(status: str = "pending", channel: str = "", tier: str = ""):
    return {"data": sales_ops.list_radar_candidates(status=status, channel=channel, tier=tier)}


@router.post("/api/v1/sales-ops/radar/run")
def run_sales_radar(request: Request, payload: dict[str, Any]):
    pid = str(payload.get("profile_id") or "").strip()
    if not pid:
        raise HTTPException(422, detail={"code": "MISSING_PROFILE_ID", "message": "请选择用于找客的社媒指纹窗口"})
    _enforce_profile_acl(request, pid)
    try:
        res = sales_ops.run_social_radar(
            profile_id=pid,
            channel=str(payload.get("channel") or "linkedin"),
            mode=str(payload.get("mode") or "keyword_comments"),
            keywords=str(payload.get("keywords") or ""),
            role=str(payload.get("role") or ""),
            industry=str(payload.get("industry") or ""),
            target_url=str(payload.get("target_url") or ""),
            scan_current_page=bool(payload.get("scan_current_page", False)),
            min_followers=int(payload.get("min_followers") or 0),
            only_high_value=bool(payload.get("only_high_value", False)),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "RADAR_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "RADAR_FAILED", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/radar/candidates/{cand_id}/accept")
def accept_sales_radar_candidate(cand_id: str, request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    pid = str(body.get("profile_id") or "").strip()
    _enforce_profile_acl(request, pid)
    try:
        lead = sales_ops.accept_radar_candidate(
            cand_id,
            profile_id=pid,
            stage=str(body.get("stage") or "to_contact"),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "ACCEPT_ERROR", "message": str(exc)}) from exc
    return {"data": lead}


@router.post("/api/v1/sales-ops/radar/candidates/{cand_id}/skip")
def skip_sales_radar_candidate(cand_id: str):
    try:
        sales_ops.skip_radar_candidate(cand_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    return {"data": {"skipped": cand_id}}


@router.post("/api/v1/sales-ops/radar/candidates/accept-batch")
def accept_batch_sales_radar_candidates(request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    pid = str(body.get("profile_id") or "").strip()
    _enforce_profile_acl(request, pid)
    raw_tiers = body.get("tiers")
    tiers = tuple(str(t).upper() for t in raw_tiers) if isinstance(raw_tiers, list) and raw_tiers else ("S", "A")
    res = sales_ops.accept_batch_radar_candidates(tiers=tiers, profile_id=pid)
    return {"data": res}


@router.post("/api/v1/sales-ops/leads/{lead_id}/sync-messages")
def sync_sales_lead_messages(lead_id: str, request: Request, payload: dict[str, Any] | None = None):
    body = payload or {}
    override_pid = str(body.get("profile_id") or "").strip()
    try:
        lead = sales_ops.get_lead(lead_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    _enforce_profile_acl(request, override_pid or str(lead.get("profile_id") or ""))
    try:
        res = sales_ops.sync_window_messages(
            lead_id, override_profile_id=override_pid, target_id=str(body.get("target_id") or "").strip(),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "SYNC_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "SYNC_FAILED", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/leads/{lead_id}/reply-options")
def get_sales_reply_options(lead_id: str, payload: dict[str, Any] | None = None):
    body = payload or {}
    try:
        res = sales_ops.generate_reply_options(
            lead_id,
            scenario=str(body.get("scenario") or "inquiry_reply"),
            language=str(body.get("language") or "en"),
            offer_context=str(body.get("offer_context") or ""),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/translate")
def translate_sales_reply(payload: dict[str, Any]):
    try:
        res = sales_ops.translate_reply_text(
            str(payload.get("text") or ""),
            target_language=str(payload.get("target_language") or "en"),
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "TRANSLATE_ERROR", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/leads/{lead_id}/complete-icebreak")
def complete_sales_icebreak(lead_id: str, request: Request, payload: dict[str, Any]):
    override_pid = str(payload.get("profile_id") or "").strip()
    try:
        lead = sales_ops.get_lead(lead_id)
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    _enforce_profile_acl(request, override_pid or str(lead.get("profile_id") or ""))
    try:
        res = sales_ops.complete_icebreak(
            lead_id,
            message=str(payload.get("message") or ""),
            override_profile_id=override_pid,
            fill_window=bool(payload.get("fill_window", False)),
            followup_hours=int(payload.get("followup_hours") or 48),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "ICEBREAK_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "ICEBREAK_FAILED", "message": str(exc)}) from exc
    return {"data": res}


@router.post("/api/v1/sales-ops/terminal/exec")
def exec_sales_terminal(request: Request, payload: dict[str, Any]):
    cmd = str(payload.get("command") or "").strip()
    pid = str(payload.get("profile_id") or "").strip()
    lead_id = str(payload.get("lead_id") or "").strip()
    if lead_id and not pid:
        try:
            lead = sales_ops.get_lead(lead_id)
            pid = str(lead.get("profile_id") or "").strip()
        except KeyError as exc:
            raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    _enforce_profile_acl(request, pid)
    try:
        res = sales_ops.exec_window_terminal(
            cmd, profile_id=pid, lead_id=lead_id, target_id=str(payload.get("target_id") or "").strip(),
        )
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "TERMINAL_ERROR", "message": str(exc)}) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, detail={"code": "TERMINAL_FAILED", "message": str(exc)}) from exc
    return {"data": res}
