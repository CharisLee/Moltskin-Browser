"""Find prospective buyers in public comments. This API has no outreach actions."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from ..core import security
from ..core.sales_ops import comment_intent, comment_jobs, comment_sources, comment_store

router = APIRouter(prefix="/api/v1/sales-ops/comments", tags=["sales-ops"])


class CommentSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["auto", "url", "tab", "keyword", "import", "scraper"]
    profile_id: str = Field("", max_length=100)
    channel: str = Field("", max_length=30)
    title: str = Field("", max_length=120)
    url: str = Field("", max_length=2048)
    query: str = Field("", max_length=160)
    target_id: str = Field("", max_length=128)
    job_id: str = Field("", max_length=120)
    context: str = Field("", max_length=600)
    content: str = Field("", max_length=comment_sources.MAX_CONTENT)


class CommentTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field("", max_length=100)
    brief: str = Field("", max_length=600)
    mode: Literal["ai", "local"] = "ai"
    parallel: int = Field(3, ge=1, le=comment_jobs.MAX_WORKERS)
    per_post: int = Field(100, ge=1, le=500)
    post_limit: int = Field(15, ge=1, le=100)
    scope: Literal["both", "authors", "comments"] = "both"
    pace: Literal["careful", "standard", "fast"] = "standard"
    target_leads: int = Field(0, ge=0, le=500)
    seed_queries: str = Field("", max_length=400)
    sources: list[CommentSource] = Field(min_length=1, max_length=comment_sources.MAX_SOURCES)


class CommentReview(BaseModel):
    action: Literal["accept", "ignore"]
    reason: str = Field("", max_length=300)


def _allowed(request):
    return security.allowed_profile_ids_for_auth(getattr(request.state, "auth", None))


@contextmanager
def _checked(request, jid=None):
    try:
        if jid:
            comment_store.check_access(jid, _allowed(request))
        yield
    except PermissionError as exc:
        raise HTTPException(403, detail={"code": "PROFILE_ACL_DENIED", "message": str(exc)}) from exc
    except KeyError as exc:
        raise HTTPException(404, detail={"code": "COMMENT_NOT_FOUND", "message": str(exc.args[0])}) from exc
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "COMMENT_INPUT", "message": str(exc)}) from exc


@router.get("/tabs")
def open_comments_tabs(request: Request, profile_id: str):
    with _checked(request):
        return {"data": comment_sources.tabs(profile_id, _allowed(request))}


@router.get("/jobs")
def list_comments_jobs(request: Request):
    return {"data": {
        "jobs": comment_store.history(_allowed(request)), "model_ready": comment_intent.model_available(),
        "max_parallel": comment_jobs.MAX_WORKERS,
    }}


@router.post("/jobs")
def start_comments_job(request: Request, task: CommentTask):
    with _checked(request):
        jid = request.app.state.comment_runner.start(**task.model_dump(), allowed=_allowed(request))
        return {"data": comment_store.describe(jid)}


@router.get("/jobs/{jid}")
def read_comments_job(request: Request, jid: str):
    with _checked(request, jid):
        return {"data": comment_store.describe(jid)}


@router.delete("/jobs/{jid}")
def delete_comments_job(request: Request, jid: str):
    with _checked(request, jid):
        request.app.state.comment_runner.delete(jid)
        return {"data": {"id": jid, "deleted": True}}


@router.get("/jobs/{jid}/live")
def live_comments_job(request: Request, jid: str, after: int = Query(0, ge=0)):
    with _checked(request, jid):
        return {"data": comment_store.live(jid, after)}


@router.post("/jobs/{jid}/frames/{profile_id}")
def capture_comments_window(request: Request, jid: str, profile_id: str):
    """Screenshot of the tab the job is driving in this window. POST keeps it at browser-control scope."""
    with _checked(request, jid):
        comment_sources.check_access(profile_id, _allowed(request))
        return {"data": comment_sources.frame(jid, profile_id)}


@router.post("/jobs/{jid}/{action}")
def control_comments_job(request: Request, jid: str, action: Literal["pause", "resume", "retry"]):
    with _checked(request, jid):
        request.app.state.comment_runner.control(jid, action, scoped=_allowed(request) is not None)
        return {"data": comment_store.describe(jid)}


@router.get("/jobs/{jid}/items")
def list_comment_results(
    request: Request, jid: str, state: str = "accepted", q: str = "", channel: str = "",
    intent: str = "", lead_id: str = "", item_type: str = "", page: int = Query(1, ge=1), limit: int = Query(40, ge=1, le=100),
):
    with _checked(request, jid):
        return {"data": comment_store.results(
            jid, state, page=page, limit=limit, q=q, channel=channel, intent=intent, lead_id=lead_id, item_type=item_type,
        )}


@router.post("/jobs/{jid}/items/{row_id}/review")
def review_comment(request: Request, jid: str, row_id: int, decision: CommentReview):
    with _checked(request, jid):
        return {"data": comment_store.review(jid, row_id, decision.action, decision.reason, allowed=_allowed(request))}


@router.get("/jobs/{jid}/export.csv")
def export_comments(
    request: Request, jid: str, state: str = "accepted", q: str = "", channel: str = "", intent: str = "", item_type: str = "",
):
    with _checked(request, jid):
        csv = comment_store.export_csv(jid, state, q=q, channel=channel, intent=intent, item_type=item_type)
        return Response(
            csv, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{jid}-{state}.csv"'},
        )
