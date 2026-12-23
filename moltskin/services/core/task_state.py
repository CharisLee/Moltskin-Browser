"""Durable state transitions shared by the two local schedulers."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from moltskin._platforms import current as host_platform

from . import config, db, secret_store

_log = logging.getLogger(__name__)
REVIEW_MESSAGE = "发布结果待核对。请先在平台检查是否已发布，核对前禁止重新发送。"


def is_moltskin_owner_alive(pid: int | None) -> bool:
    """Return True iff ``pid`` is alive and belongs to this process or another Moltskin process.

    Guards against OS PID recycling after a crash/reboot where a dead supervisor's PID was
    reassigned to an unrelated application, which would otherwise keep ``run_owner`` or
    ``owner_pid`` stuck indefinitely.
    """
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if not host_platform.pid_alive(pid):
        return False
    try:
        cmd = host_platform.process_command(pid)
    except OSError:
        # Process inspection failed transiently; fail safe and assume owner is still alive.
        return True
    if not cmd:
        return False
    return "moltskin" in cmd.lower()


class TaskConflict(ValueError):
    """The requested operation no longer applies to the current task."""


def _marker(task_id: str, version: int) -> Path:
    key = hashlib.sha256(task_id.encode()).hexdigest()
    return config.DATA_DIR / "pending-post-reviews" / f"{key}-{version}.json"


def finish_calendar_task(task_id: str, version: int, status: str, summary: str, *,
                         evidence: str = "", review: bool = False) -> None:
    """Only report completion once the claimed version is durably updated."""
    now = db.now()
    with db.session() as conn:
        updated = conn.execute(
            "UPDATE ops_calendar_tasks SET status=?, last_run_at=?, result_summary=?, evidence_screenshot=?, "
            "review_required=?, run_owner=0, version=version+1, updated_at=? "
            "WHERE id=? AND status='running' AND version=?",
            (status, now, summary[:300], evidence, int(review), now, task_id, version),
        )
        if updated.rowcount != 1:
            raise TaskConflict("排期已发生变化，本次执行结果未写入，请核对。")


def require_post_review(task_id: str, version: int, evidence: str) -> dict[str, Any]:
    """Never turn a possible external side effect into an ordinary retry."""
    try:
        finish_calendar_task(task_id, version, "pending_approval", REVIEW_MESSAGE, evidence=evidence, review=True)
    except Exception:
        # The previously committed running claim is itself a durable no-retry guard.
        # A marker lets us recover in this process after a transient storage error.
        _log.exception("Unable to record pending review for task %s v%s", task_id, version)
        try:
            secret_store._write_atomic_bytes(
                _marker(task_id, version),
                json.dumps({"task_id": task_id, "version": version}).encode(),
            )
        except OSError:
            _log.exception("Could not store local recovery marker for task %s", task_id)
    return {"task_id": task_id, "status": "pending_approval", "review_required": True,
            "summary": REVIEW_MESSAGE, "evidence_screenshot": evidence}


def resolve_post_review(task_id: str, version: int, published: bool) -> dict[str, Any]:
    """Record an operator's decision. Neither decision performs a browser action."""
    status = "completed" if published else "draft"
    summary = "人工核对已发布" if published else "人工核对未发布，已转回草稿"
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE ops_calendar_tasks SET status=?, review_required=0, result_summary=?, "
            "version=version+1, updated_at=? WHERE id=? AND status='pending_approval' "
            "AND review_required=1 AND version=?",
            (status, summary, db.now(), task_id, version),
        )
        if cur.rowcount != 1:
            raise TaskConflict("待核对记录已变化，请刷新后重试")
    return {"task_id": task_id, "status": status, "summary": summary, "review_required": False}


def recover_interrupted(*, markers_only: bool = False) -> None:
    """Recover an abandoned run without submitting it to an external service again."""
    if markers_only and not (config.DATA_DIR / "pending-post-reviews").is_dir():
        return
    processed = []
    with db.session() as conn:
        now = db.now()
        rows = conn.execute(
            "SELECT id, version, run_owner, task_type FROM ops_calendar_tasks WHERE status='running'"
        ).fetchall()
        for row in rows:
            marker = _marker(row["id"], row["version"])
            has_marker = marker.is_file()
            if not has_marker and (markers_only or is_moltskin_owner_alive(row["run_owner"])):
                continue
            post = row["task_type"] == "post"
            changed = conn.execute(
                "UPDATE ops_calendar_tasks SET status=?, review_required=?, result_summary=?, "
                "version=version+1, run_owner=0, updated_at=? WHERE id=? AND status='running' AND version=?",
                ("pending_approval" if post else "failed", int(post), REVIEW_MESSAGE if post else "任务执行中断，请核对",
                 now, row["id"], row["version"]),
            )
            if changed.rowcount == 1 and has_marker:
                processed.append(marker)
        if not markers_only:
            for row in conn.execute("SELECT id,version,run_owner FROM schedules WHERE run_owner!=0").fetchall():
                if is_moltskin_owner_alive(row["run_owner"]):
                    continue
                conn.execute(
                    "UPDATE schedules SET enabled=0, run_owner=0, version=version+1, updated_at=?, last_result=? "
                    "WHERE id=? AND version=? AND run_owner=?",
                    (now, json.dumps({"summary": "上次执行中断，请核对后再启用"}, ensure_ascii=False),
                     row["id"], row["version"], row["run_owner"]),
                )
    for marker in processed:
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            _log.warning("Failed to remove completed review marker %s", marker.name)
