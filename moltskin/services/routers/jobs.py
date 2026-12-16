"""批量异步任务进度 API 路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from ..core import db, jobs, launcher, security
from ..core.schemas import JobBatchRequest

router = APIRouter(tags=["jobs"])


@router.get("/api/v1/jobs")
def list_jobs():
    return {"data": jobs.latest(8)}


@router.get("/api/v1/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, detail={"code": "JOB_NOT_FOUND", "message": "任务不存在或已过期"})
    return {"data": job}


@router.post("/api/v1/profiles/batch-async")
def batch_async(payload: JobBatchRequest, request: Request):
    """批量打开/关闭并返回 job_id，前端轮询进度。"""
    ok_acl, acl_code, acl_msg = security.check_profile_acl(getattr(request.state, "auth", None), payload.ids)
    if not ok_acl:
        raise HTTPException(403, detail={"code": acl_code, "message": acl_msg, "required_scope": "profile-acl"})
    if payload.action not in ("launch", "stop"):
        raise HTTPException(422, detail={"code": "INVALID_ACTION", "message": "只有打开/关闭支持进度"})
    names: dict[str, str] = {}
    with db.session() as conn:
        for start in range(0, len(payload.ids), 400):
            chunk = payload.ids[start : start + 400]
            rows = conn.execute(
                f"SELECT id, name FROM profiles WHERE id IN ({','.join('?' for _ in chunk)})",
                chunk,
            ).fetchall()
            for row in rows:
                names[row["id"]] = row["name"]
    items = [{"id": pid, "name": names.get(pid, pid)} for pid in payload.ids]

    def worker(profile_id: str) -> None:
        if payload.action == "launch":
            launcher.launch(profile_id)
        else:
            launcher.stop_profile(profile_id)

    workers = max(1, int(db.get_setting("batch_concurrency", 5)))
    job = jobs.create(payload.action, items, worker, workers=workers)
    return {"data": job}
