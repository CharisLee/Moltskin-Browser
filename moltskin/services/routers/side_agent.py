"""Side Agent (AI orchestrator) & usage summary routes."""

from __future__ import annotations

from typing import Any

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from ..core import agent as side_agent
from ..core import data_export, db, security, social_accounts
from ..core.profile_helpers import get_profile_row

router = APIRouter()


@router.get("/api/v1/agent/config")
def get_side_agent_config():
    return {"data": side_agent.get_agent_config()}


@router.put("/api/v1/agent/config")
def put_side_agent_config(payload: dict[str, Any]):
    try:
        return {"data": side_agent.update_agent_config(payload)}
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_AGENT_CONFIG", "message": str(exc)}) from exc


@router.post("/api/v1/agent/providers")
def create_side_agent_custom_provider(payload: dict[str, Any] | None = None):
    try:
        return {"data": side_agent.create_custom_provider(payload or {})}
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_CUSTOM_PROVIDER", "message": str(exc)}) from exc


@router.delete("/api/v1/agent/providers/{provider_id}")
def delete_side_agent_custom_provider(provider_id: str):
    try:
        return {"data": side_agent.delete_custom_provider(provider_id)}
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "PROVIDER_NOT_FOUND", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "CANNOT_DELETE_PROVIDER", "message": str(exc)}) from exc


@router.post("/api/v1/agent/test")
def test_side_agent_connection(payload: dict[str, Any] | None = None):
    body = payload or {}
    try:
        res = side_agent.test_deepseek_connection(
            api_key_override=str(body.get("api_key") or ""),
            model_override=str(body.get("model") or ""),
            provider_override=str(body.get("provider") or ""),
            base_url_override=str(body.get("base_url") or ""),
            protocol_override=str(body.get("protocol") or ""),
        )
        return {"data": res}
    except side_agent.AgentError as exc:
        raise HTTPException(422, detail={"code": "AGENT_TEST_FAILED", "message": str(exc)}) from exc


@router.post("/api/v1/agent/fetch-models")
def fetch_side_agent_models(payload: dict[str, Any] | None = None):
    body = payload or {}
    try:
        res = side_agent.fetch_provider_models(
            provider_override=str(body.get("provider") or ""),
            base_url_override=str(body.get("base_url") or ""),
            api_key_override=str(body.get("api_key") or ""),
            protocol_override=str(body.get("protocol") or ""),
        )
        return {"data": res}
    except side_agent.AgentError as exc:
        raise HTTPException(422, detail={"code": "AGENT_FETCH_MODELS_FAILED", "message": str(exc)}) from exc


@router.post("/api/v1/agent/transcribe")
def transcribe_side_agent_voice(payload: dict[str, Any] | None = None):
    body = payload or {}
    try:
        res = side_agent.transcribe_audio_base64(
            str(body.get("audio_base64") or ""),
            mime_type=str(body.get("mime_type") or "audio/webm"),
            lang=str(body.get("lang") or "zh-CN"),
        )
        return {"data": res}
    except side_agent.AgentError as exc:
        raise HTTPException(422, detail={"code": "AGENT_TRANSCRIBE_FAILED", "message": str(exc)}) from exc


@router.post("/api/v1/agent/reset")
def reset_side_agent_session(payload: dict[str, Any] | None = None):
    sid = str((payload or {}).get("session_id") or "")
    return {"data": side_agent.orchestrator.reset_session(sid)}


@router.post("/api/v1/agent/stop")
def stop_side_agent_session(payload: dict[str, Any]):
    sid = str(payload.get("session_id") or "")
    return {"data": side_agent.orchestrator.stop_session(sid)}


@router.get("/api/v1/agent/memories")
def list_side_agent_memories(request: Request):
    items = side_agent.list_window_memories()
    allowed = security.allowed_profile_ids_for_auth(getattr(request.state, "auth", None))
    if allowed is not None:
        items = [item for item in items if str(item.get("profile_id") or "") in allowed]
    return {"data": items}


@router.get("/api/v1/agent/memories/{profile_id}")
def get_side_agent_memory(profile_id: str):
    get_profile_row(profile_id)
    return {"data": side_agent.get_window_memory(profile_id)}


@router.put("/api/v1/agent/memories/{profile_id}")
def put_side_agent_memory(profile_id: str, payload: dict[str, Any]):
    get_profile_row(profile_id)
    facts_raw = payload.get("facts")
    facts = facts_raw if isinstance(facts_raw, list) else None
    persona = str(payload["persona"]) if "persona" in payload and payload["persona"] is not None else None
    sop_playbook = (
        str(payload["sop_playbook"])
        if "sop_playbook" in payload and payload["sop_playbook"] is not None
        else None
    )
    mem = side_agent.upsert_window_memory(
        profile_id,
        persona=persona,
        sop_playbook=sop_playbook,
        facts=facts,
        fact_key=str(payload.get("key") or ""),
        fact_value=str(payload.get("value") or ""),
    )
    return {"data": mem}


@router.delete("/api/v1/agent/memories/{profile_id}")
def delete_side_agent_memory(profile_id: str):
    return {"data": side_agent.clear_window_memory(profile_id)}


@router.get("/api/v1/agent/threads")
def list_side_agent_threads():
    return {"data": side_agent.list_agent_threads()}


@router.get("/api/v1/agent/threads/{thread_id}")
def get_side_agent_thread(thread_id: str):
    item = side_agent.get_agent_thread(thread_id)
    if item is None:
        raise HTTPException(404, detail={"code": "THREAD_NOT_FOUND", "message": "对话记录不存在"})
    return {"data": item}


@router.patch("/api/v1/agent/threads/{thread_id}")
def patch_side_agent_thread(thread_id: str, payload: dict[str, Any]):
    title = payload.get("title") if "title" in payload else None
    pinned = bool(payload["pinned"]) if "pinned" in payload and payload["pinned"] is not None else None
    try:
        item = side_agent.update_agent_thread(
            thread_id,
            title=str(title) if title is not None else None,
            pinned=pinned,
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_TITLE", "message": str(exc)}) from exc
    if item is None:
        raise HTTPException(404, detail={"code": "THREAD_NOT_FOUND", "message": "对话记录不存在"})
    return {"data": item}


@router.delete("/api/v1/agent/threads/{thread_id}")
def delete_side_agent_thread(thread_id: str):
    return {"data": side_agent.delete_agent_thread(thread_id)}


@router.post("/api/v1/agent/preview/{profile_id}")
def capture_side_agent_window_preview(profile_id: str):
    img = side_agent._capture_preview_jpeg(profile_id)
    if not img:
        raise HTTPException(409, detail={"code": "NOT_RUNNING", "message": "该浏览器窗口未运行或暂无法截图"})
    prof = side_agent._strip_dir(side_agent._profile_brief(profile_id))
    return {"data": {"profile": prof, "preview_image": img}}


@router.post("/api/v1/agent/chat")
def chat_side_agent_stream(payload: dict[str, Any]):
    message = str(payload.get("message") or "").strip()
    raw_media = payload.get("attached_media")
    attached_media = [x for x in raw_media if isinstance(x, (dict, str))] if isinstance(raw_media, list) else None
    if not message and not attached_media:
        raise HTTPException(422, detail={"code": "EMPTY_MESSAGE", "message": "请输入对话指令"})
    session_id = str(payload.get("session_id") or "")
    mode = str(payload.get("mode") or "")
    input_mode = str(payload.get("input_mode") or "").strip().lower()
    model = str(payload.get("model") or "")
    raw_pinned = payload.get("pinned_profile_ids")
    pinned = [str(x) for x in raw_pinned if x] if isinstance(raw_pinned, list) else None
    raw_eps = payload.get("attached_endpoints")
    attached_endpoints = [x for x in raw_eps if isinstance(x, dict)] if isinstance(raw_eps, list) else None
    workspace = str(payload.get("workspace") or "").strip()[:32]
    return StreamingResponse(
        side_agent.orchestrator.stream_user_turn(
            user_message=message,
            session_id=session_id,
            mode=mode,
            input_mode=input_mode,
            model=model,
            pinned_profile_ids=pinned,
            attached_endpoints=attached_endpoints,
            attached_media=attached_media,
            workspace=workspace,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/v1/agent/export-data")
def export_agent_data(payload: dict[str, Any]):
    fmt = str(payload.get("format") or "xlsx").strip().lower()
    title = str(payload.get("title") or "moltskin-data").strip()
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else None
    raw = payload.get("raw")
    summary = str(payload.get("summary") or "").strip()
    try:
        blob, mime, filename = data_export.export_dataset(
            fmt,
            title=title,
            rows=rows,
            raw=raw,
            summary=summary,
        )
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_EXPORT_FORMAT", "message": str(exc)}) from exc
    return Response(
        content=blob,
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.post("/api/v1/agent/confirm")
def confirm_side_agent_stream(payload: dict[str, Any]):
    session_id = str(payload.get("session_id") or "")
    confirm_id = str(payload.get("confirm_id") or "")
    approved = bool(payload.get("approved", False))
    mode = str(payload.get("mode") or "")
    trust_session = bool(payload.get("trust_session", False))
    reject_note = str(payload.get("reject_note") or "").strip()[:320]
    raw_sel = payload.get("selected_profile_ids")
    selected_ids = [str(x) for x in raw_sel if x] if isinstance(raw_sel, list) else None
    raw_drafts = payload.get("draft_overrides")
    draft_overrides = {str(k): str(v) for k, v in raw_drafts.items()} if isinstance(raw_drafts, dict) else None
    raw_autofill = payload.get("autofill_overrides")
    autofill_overrides: dict[str, dict[str, Any]] | None = None
    if isinstance(raw_autofill, dict):
        autofill_overrides = {
            str(pid): dict(ov)
            for pid, ov in raw_autofill.items()
            if pid and isinstance(ov, dict)
        }
    if not session_id or not confirm_id:
        raise HTTPException(422, detail={"code": "INVALID_CONFIRM", "message": "缺少会话或确认标识"})
    return StreamingResponse(
        side_agent.orchestrator.stream_confirmation(
            session_id=session_id,
            confirm_id=confirm_id,
            approved=approved,
            mode_override=mode,
            selected_profile_ids=selected_ids,
            draft_overrides=draft_overrides,
            trust_session=trust_session,
            autofill_overrides=autofill_overrides,
            reject_note=reject_note,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/v1/usage/summary")
def get_usage_summary(days: int = 7):
    n_days = 30 if int(days or 7) >= 30 else 7
    tokens = side_agent.get_token_usage_summary(days=n_days)
    dates = side_agent._recent_utc_dates(n_days)
    since_iso = f"{dates[0]}T00:00:00"
    date_idx = {d: i for i, d in enumerate(dates)}
    today_since = db.today_start_utc()
    daily_limit = int(db.get_setting("daily_launch_limit", 20000) or 20000)
    with db.session() as conn:
        today_launches = db.count_launches_since(conn, today_since)
        total_launches = int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] or 0)
        running_count = int(
            conn.execute("SELECT COUNT(*) FROM sessions WHERE state IN ('starting', 'running')").fetchone()[0] or 0
        )
        rows = conn.execute(
            """
            SELECT s.profile_id,
                   COALESCE(p.name, s.profile_id) AS name,
                   COUNT(*) AS total_launches,
                   SUM(CASE WHEN s.started_at >= ? THEN 1 ELSE 0 END) AS today_launches,
                   MAX(CASE WHEN s.state IN ('starting', 'running') THEN 1 ELSE 0 END) AS is_running,
                   MAX(s.started_at) AS last_started_at
            FROM sessions s
            LEFT JOIN profiles p ON p.id = s.profile_id
            GROUP BY s.profile_id
            ORDER BY total_launches DESC, last_started_at DESC
            LIMIT 8
            """,
            (today_since,),
        ).fetchall()
        daily_win_rows = conn.execute(
            """
            SELECT substr(s.started_at, 1, 10) AS day,
                   s.profile_id,
                   COALESCE(p.name, s.profile_id) AS name,
                   COALESCE(p.social_platform, '') AS social_platform,
                   COUNT(*) AS cnt
            FROM sessions s
            LEFT JOIN profiles p ON p.id = s.profile_id
            WHERE s.started_at >= ?
            GROUP BY day, s.profile_id
            """,
            (since_iso,),
        ).fetchall()

    prof_map: dict[str, dict[str, Any]] = {}
    plat_map: dict[str, dict[str, Any]] = {}
    range_total = 0
    for r in daily_win_rows:
        idx = date_idx.get(str(r["day"] or ""))
        if idx is None:
            continue
        cnt = int(r["cnt"] or 0)
        range_total += cnt
        pid = str(r["profile_id"] or "")
        pname = str(r["name"] or pid)
        pe = prof_map.setdefault(pid, {"key": pid, "label": pname, "total": 0, "values": [0] * n_days})
        pe["values"][idx] += cnt
        pe["total"] += cnt

        raw_plat = str(r["social_platform"] or "").strip()
        plats = social_accounts.parse_platforms(raw_plat)
        primary_plat = plats[0] if plats else ""
        plat_key = primary_plat or "other"
        plat_info = social_accounts.SOCIAL_PLATFORMS.get(primary_plat) if primary_plat else None
        plat_label = plat_info["label"] if plat_info else (raw_plat.upper() if raw_plat else "未分类")
        ple = plat_map.setdefault(plat_key, {"key": plat_key, "label": plat_label, "total": 0, "values": [0] * n_days})
        ple["values"][idx] += cnt
        ple["total"] += cnt

    def _top_series(items: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
        ordered = sorted(items, key=lambda x: x["total"], reverse=True)
        if len(ordered) <= limit:
            return ordered
        head = ordered[:limit]
        other_vals = [0] * n_days
        other_tot = 0
        for ex in ordered[limit:]:
            other_tot += ex["total"]
            for i, v in enumerate(ex["values"]):
                other_vals[i] += v
        head.append({"key": "_other", "label": "其他", "total": other_tot, "values": other_vals})
        return head

    return {
        "data": {
            "days": n_days,
            "dates": dates,
            "updated_at": db.now(),
            "tokens": tokens,
            "windows": {
                "today_launches": today_launches,
                "daily_limit": daily_limit,
                "total_launches": total_launches,
                "range_total": range_total,
                "running_count": running_count,
                "daily_by_profile": _top_series(list(prof_map.values()), 5),
                "daily_by_platform": _top_series(list(plat_map.values()), 5),
                "by_profile": [
                    {
                        "profile_id": r["profile_id"],
                        "name": r["name"],
                        "total_launches": int(r["total_launches"] or 0),
                        "today_launches": int(r["today_launches"] or 0),
                        "is_running": bool(r["is_running"]),
                        "last_started_at": r["last_started_at"] or "",
                    }
                    for r in rows
                ],
            },
        }
    }


@router.post("/api/v1/usage/reset-tokens")
def reset_usage_tokens():
    side_agent.reset_token_usage()
    return {"data": side_agent.get_token_usage_summary()}
