"""Upper-Layer Social Media Operations Suite (Calendar, Analytics/Shadowban Check & Radar).

Designed as a vertical operations shell on top of Moltskin's anti-detect browser kernel
and `memory_governor` time-sliced memory pool, with domain-extensible task tables ready
for E-Commerce (`domain='ecommerce'`) and Data Scraping (`domain='scraper'`).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import time
from typing import Any
import uuid

from .. import bookmarks_warmup, cdp, config, db, memory_governor, social_publishers, task_state


from .common import PLATFORM_HOME_URLS, PLATFORM_STUDIO_URLS, _new_id, _primary_platform, _queued_task_ids, _running_task_ids, _slice_executor, _task_lock, effective_due_timestamp
from .media import _capture_task_evidence_screenshot, _classify_attention_kind, _describe_media_url, _normalize_media_urls_input, resolve_media_local_paths
from .notifications import _trip_account_circuit_breaker, dispatch_social_notification

_log = logging.getLogger(__name__)


def _notify(**kwargs: Any) -> None:
    """A notification error must never undo a committed publishing result."""
    try:
        dispatch_social_notification(**kwargs)
    except Exception:
        _log.exception("Failed to deliver calendar notification")


def _hydrate_calendar_row(row: Any) -> dict[str, Any]:
    d = dict(row)
    d.pop("run_owner", None)
    d["review_required"] = bool(d.get("review_required"))
    urls = json.loads(d.get("media_urls") or "[]")
    d["media_urls"] = urls
    d["media_items"] = [_describe_media_url(u) for u in urls]
    d["swap_out_after"] = bool(d.get("swap_out_after", 1))
    d["publish_mode"] = "draft" if str(d.get("publish_mode") or "auto").lower() == "draft" else "auto"
    ev = str(d.get("evidence_screenshot") or "").strip()
    d["evidence_screenshot"] = ev
    d["evidence_url"] = f"/api/v1/social-ops/evidence/{ev}" if ev else ""
    d["attention_kind"] = _classify_attention_kind(str(d.get("status") or ""), str(d.get("result_summary") or ""))
    if d["review_required"]:
        d["attention_kind"] = "post_review"
    return d


def list_calendar_tasks(
    *,
    domain: str = "social",
    month: str | None = None,
    profile_id: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    task_state.recover_interrupted(markers_only=True)
    clauses = ["t.domain = ?"]
    params: list[Any] = [domain or "social"]
    if month and re.match(r"^\d{4}-\d{2}$", month):
        clauses.append("substr(t.scheduled_at, 1, 7) = ?")
        params.append(month)
    if profile_id:
        clauses.append("t.profile_id = ?")
        params.append(profile_id)
    if status and status != "all":
        clauses.append("t.status = ?")
        params.append(status)

    where_sql = " AND ".join(clauses)
    with db.session() as conn:
        rows = conn.execute(
            f"""
            SELECT t.*, p.name AS profile_name, p.account_username, p.social_platform AS profile_platform
              FROM ops_calendar_tasks t
              LEFT JOIN profiles p ON p.id = t.profile_id
             WHERE {where_sql}
             ORDER BY t.scheduled_at ASC, t.created_at ASC
            """,
            tuple(params),
        ).fetchall()
    return [_hydrate_calendar_row(r) for r in rows]


def create_calendar_task(payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or "").strip()
    if not title:
        raise ValueError("请填写排期任务标题")
    task_type = str(payload.get("task_type") or "post").strip()
    if task_type not in ("post", "warmup", "inspect", "interact"):
        raise ValueError("不支持的任务类型")
    domain = str(payload.get("domain") or "social").strip()
    if domain not in ("social", "ecommerce", "scraper"):
        domain = "social"

    scheduled_at = str(payload.get("scheduled_at") or "").strip()
    if not scheduled_at:
        scheduled_at = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M")

    profile_id = str(payload.get("profile_id") or "").strip() or None
    platform = str(payload.get("platform") or "").strip()
    tz_name = str(payload.get("timezone") or "").strip()

    with db.session() as conn:
        if profile_id:
            prof = conn.execute(
                "SELECT p.*, px.timezone AS proxy_tz, px.country AS proxy_country "
                "FROM profiles p LEFT JOIN proxies px ON px.id = p.proxy_id WHERE p.id = ?",
                (profile_id,),
            ).fetchone()
            if prof is None:
                raise ValueError("关联的浏览器窗口不存在")
            if not platform:
                platform = _primary_platform(prof["social_platform"])
            if not tz_name:
                tz_name = prof["browser_timezone"] or prof["proxy_tz"] or (datetime.now().astimezone().tzname() or "本地时间")
            if task_type == "post" and not payload.get("force_override_lock"):
                lock_row = conn.execute(
                    "SELECT current_day, total_days, post_lock, status FROM social_warmup_plans WHERE profile_id=?",
                    (profile_id,),
                ).fetchone()
                if lock_row and lock_row["status"] == "active" and int(lock_row["post_lock"] or 0) == 1:
                    raise ValueError(
                        f"新号冷启动防呆锁拦截：窗口「{prof['name']}」当前处于阶梯养号 Day {lock_row['current_day']}/{lock_row['total_days']} 冷启动期，"
                        "前 3~4 天盲目发帖极易触发 0 播限流或封号。请先推进养号，或在阶梯养号页手动解除防呆锁。"
                    )

        tid = _new_id("cal")
        now_iso = db.now()
        status = str(payload.get("status") or "scheduled").strip()
        if status not in ("draft", "pending_approval", "scheduled"):
            status = "scheduled"

        target_url = str(payload.get("target_url") or "").strip()
        if not target_url and platform:
            target_url = (
                PLATFORM_STUDIO_URLS.get(platform, "")
                if task_type == "post"
                else PLATFORM_HOME_URLS.get(platform, "")
            )

        media_urls = _normalize_media_urls_input(payload)
        jitter_min = max(0, min(int(payload.get("jitter_minutes", 10)), 180))
        slice_min = max(1, min(int(payload.get("slice_duration_min", 8)), 120))
        swap_after = 1 if payload.get("swap_out_after", True) else 0
        publish_mode = "draft" if str(payload.get("publish_mode") or "auto").strip().lower() == "draft" else "auto"
        norm_platform = social_publishers.normalize_platform(platform) if platform else "TikTok"

        conn.execute(
            """
            INSERT INTO ops_calendar_tasks (
              id, domain, profile_id, platform, task_type, title, content_body, media_urls,
              target_url, scheduled_at, timezone, jitter_minutes, slice_duration_min,
              swap_out_after, publish_mode, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
                domain,
                profile_id,
                norm_platform,
                task_type,
                title[:160],
                str(payload.get("content_body") or ""),
                json.dumps(media_urls, ensure_ascii=False),
                target_url,
                scheduled_at,
                tz_name or (datetime.now().astimezone().tzname() or "本地时间"),
                jitter_min,
                slice_min,
                swap_after,
                publish_mode,
                status,
                now_iso,
                now_iso,
            ),
        )
        row = conn.execute(
            "SELECT t.*, p.name AS profile_name, p.account_username "
            "FROM ops_calendar_tasks t LEFT JOIN profiles p ON p.id = t.profile_id WHERE t.id = ?",
            (tid,),
        ).fetchone()
    db.log("social.calendar_create", tid, {"title": title, "task_type": task_type, "profile_id": profile_id})
    return _hydrate_calendar_row(row)


def _check_editable(task: Any, version: int | None) -> None:
    if task["status"] == "running":
        raise task_state.TaskConflict("排期正在执行，暂时不能修改或删除")
    if task["review_required"]:
        raise task_state.TaskConflict(task_state.REVIEW_MESSAGE)
    if version is not None and task["version"] != version:
        raise task_state.TaskConflict("排期已变化，请刷新后重试")


def update_calendar_task(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("SELECT * FROM ops_calendar_tasks WHERE id=?", (task_id,)).fetchone()
        if cur is None:
            raise KeyError("排期任务不存在")
        _check_editable(cur, payload.get("version"))
        fields: dict[str, Any] = {}
        for key in ("title", "content_body", "target_url", "scheduled_at", "timezone", "platform", "task_type", "status"):
            if key in payload and payload[key] is not None:
                fields[key] = str(payload[key]).strip()
        if fields.get("status") == "running":
            raise ValueError("请通过执行入口启动排期")
        if "profile_id" in payload:
            fields["profile_id"] = str(payload["profile_id"] or "").strip() or None
        if "jitter_minutes" in payload:
            fields["jitter_minutes"] = max(0, min(int(payload["jitter_minutes"]), 180))
        if "slice_duration_min" in payload:
            fields["slice_duration_min"] = max(1, min(int(payload["slice_duration_min"]), 120))
        if "swap_out_after" in payload:
            fields["swap_out_after"] = 1 if payload["swap_out_after"] else 0
        if "publish_mode" in payload:
            fields["publish_mode"] = "draft" if str(payload["publish_mode"]).strip().lower() == "draft" else "auto"
        if "platform" in fields and fields["platform"]:
            fields["platform"] = social_publishers.normalize_platform(fields["platform"])
        if "media_urls" in payload or "media_paths" in payload:
            fields["media_urls"] = json.dumps(_normalize_media_urls_input(payload), ensure_ascii=False)
        if fields:
            fields["updated_at"] = db.now()
            assign = ", ".join(f"{k}=?" for k in fields) + ", version=COALESCE(version, 1)+1"
            changed = conn.execute(f"UPDATE ops_calendar_tasks SET {assign} WHERE id=?", (*fields.values(), task_id))
            if changed.rowcount != 1:
                raise task_state.TaskConflict("排期更新失败，请刷新后重试")
        row = conn.execute(
            "SELECT t.*, p.name AS profile_name, p.account_username "
            "FROM ops_calendar_tasks t LEFT JOIN profiles p ON p.id = t.profile_id WHERE t.id = ?",
            (task_id,),
        ).fetchone()
    return _hydrate_calendar_row(row)


def delete_calendar_task(task_id: str, *, expected_version: int | None = None) -> bool:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, review_required, version FROM ops_calendar_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return False
        _check_editable(row, expected_version)
        deleted = conn.execute("DELETE FROM ops_calendar_tasks WHERE id=?", (task_id,)).rowcount
    return bool(deleted)


def fanout_calendar_tasks(payload: dict[str, Any]) -> dict[str, Any]:
    """Fan out one post (media + caption) across multiple browser windows with automatic staggered timing."""
    raw_ids = payload.get("profile_ids")
    if not isinstance(raw_ids, list):
        raise ValueError("请至少勾选 1 个目标指纹窗口")
    seen: set[str] = set()
    profile_ids: list[str] = []
    for raw in raw_ids:
        pid = str(raw or "").strip()
        if pid and pid not in seen:
            seen.add(pid)
            profile_ids.append(pid)
    if not profile_ids:
        raise ValueError("请至少勾选 1 个目标指纹窗口")
    if len(profile_ids) > 30:
        raise ValueError("单次一稿多发最多支持 30 个窗口")

    stagger_min = max(0, min(int(payload.get("stagger_minutes", 15)), 1440))
    auto_match = bool(payload.get("auto_match_platform", True))
    fallback_platform = str(payload.get("platform") or "").strip()
    raw_start = str(payload.get("scheduled_at") or "").strip()
    try:
        base_dt = datetime.fromisoformat(raw_start) if raw_start else datetime.now().astimezone()
    except ValueError:
        base_dt = datetime.now().astimezone()

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    with db.session() as conn:
        prof_rows = {
            r["id"]: dict(r)
            for r in conn.execute(
                f"SELECT id, name, social_platform FROM profiles WHERE id IN ({','.join('?' for _ in profile_ids)})",
                tuple(profile_ids),
            ).fetchall()
        }

    for idx, pid in enumerate(profile_ids):
        slot_dt = base_dt + timedelta(minutes=idx * stagger_min)
        prof = prof_rows.get(pid)
        plat = ""
        if auto_match and prof and prof.get("social_platform"):
            cand = _primary_platform(prof["social_platform"])
            if cand and cand != "Web":
                plat = cand
        if not plat:
            plat = fallback_platform or "TikTok"
        item_payload = {
            **payload,
            "profile_id": pid,
            "platform": plat,
            "scheduled_at": slot_dt.strftime("%Y-%m-%dT%H:%M"),
            "target_url": "" if (idx > 0 and auto_match and plat != fallback_platform) else str(payload.get("target_url") or ""),
        }
        try:
            created.append(create_calendar_task(item_payload))
        except ValueError as exc:
            skipped.append({"profile_id": pid, "name": (prof or {}).get("name") or pid, "reason": str(exc)})

    if not created and skipped:
        raise ValueError(skipped[0]["reason"])
    return {
        "created_count": len(created),
        "skipped_count": len(skipped),
        "tasks": created,
        "skipped": skipped,
    }


def batch_create_calendar_tasks(payload: dict[str, Any]) -> dict[str, Any]:
    """Batch schedule multiple video/image + caption posts with automatic staggered timing."""
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("请至少提供 1 条待排期的视频或图文素材")
    if len(raw_items) > 60:
        raise ValueError("单次最多批量排入 60 条素材任务")

    default_profile_id = str(payload.get("profile_id") or "").strip() or None
    default_platform = social_publishers.normalize_platform(str(payload.get("platform") or "TikTok"))
    interval_min = max(5, min(int(payload.get("interval_minutes") or 720), 10080))
    jitter_min = max(0, min(int(payload.get("jitter_minutes", 12)), 180))
    swap_after = bool(payload.get("swap_out_after", True))
    default_publish_mode = "draft" if str(payload.get("publish_mode") or "auto").strip().lower() == "draft" else "auto"

    raw_start = str(payload.get("start_at") or "").strip()
    try:
        base_dt = datetime.fromisoformat(raw_start) if raw_start else (datetime.now().astimezone() + timedelta(hours=1))
    except ValueError:
        base_dt = datetime.now().astimezone() + timedelta(hours=1)

    created: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        sched_str = str(item.get("scheduled_at") or "").strip()
        if not sched_str:
            slot_dt = base_dt + timedelta(minutes=idx * interval_min)
            sched_str = slot_dt.strftime("%Y-%m-%dT%H:%M")
        raw_title = str(item.get("title") or "").strip()
        body_txt = str(item.get("content_body") or "").strip()
        if not raw_title:
            raw_title = (body_txt.splitlines()[0][:48] if body_txt else f"社媒素材排期 #{idx + 1}")
        task_payload = {
            "domain": "social",
            "task_type": str(item.get("task_type") or "post"),
            "profile_id": item.get("profile_id") or default_profile_id,
            "platform": item.get("platform") or default_platform,
            "scheduled_at": sched_str,
            "title": raw_title,
            "content_body": body_txt,
            "media_urls": item.get("media_urls") if isinstance(item.get("media_urls"), list) else [],
            "media_paths": item.get("media_paths") if isinstance(item.get("media_paths"), list) else [],
            "target_url": str(item.get("target_url") or "").strip(),
            "jitter_minutes": int(item.get("jitter_minutes", jitter_min)),
            "slice_duration_min": int(item.get("slice_duration_min", 10)),
            "swap_out_after": item.get("swap_out_after", swap_after),
            "publish_mode": item.get("publish_mode", default_publish_mode),
            "force_override_lock": bool(payload.get("force_override_lock", False)),
        }
        created.append(create_calendar_task(task_payload))

    return {"created_count": len(created), "tasks": created}



def _make_scheduled_runner(expected_version: int):
    def _run(tid: str) -> dict[str, Any]:
        return execute_calendar_task(tid, expected_version=expected_version, scheduled_only=True)

    return _run


def execute_calendar_task(
    task_id: str,
    *,
    expected_version: int | None = None,
    scheduled_only: bool = False,
) -> dict[str, Any]:
    """Execute one calendar task inside an exclusive Time-Slice lease, then swap out if configured.

    When `scheduled_only=True` (automatic scheduler dispatch), the task is atomically claimed only if
    it is still `scheduled`, matches `expected_version`, is currently due, and has not expired past
    the missed-grace window. Manual runs/retries pass `scheduled_only=False`.
    """
    from .. import launcher

    with _task_lock:
        if task_id in _running_task_ids:
            return {"task_id": task_id, "status": "running", "summary": "任务正在执行中"}
        _running_task_ids.add(task_id)

    claimed = False
    claimed_version = 1
    publication_possible = False
    evidence_file = ""
    lease_owner = f"timeslice:{task_id}:{uuid.uuid4().hex[:8]}"
    lease_profile_id = ""
    prof: Any = None
    swapped_out = False
    summary = ""
    overdue_notif: dict[str, str] | None = None
    try:
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT * FROM ops_calendar_tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                if scheduled_only:
                    return {
                        "task_id": task_id,
                        "status": "skipped",
                        "skipped": True,
                        "reason": "deleted",
                        "summary": "排期任务已删除，跳过过期队列任务",
                    }
                raise KeyError("排期任务不存在")

            cur_status = str(task["status"] or "")
            raw_ver = task["version"] if "version" in task.keys() else 1
            cur_ver = int(1 if raw_ver is None else raw_ver)
            if not scheduled_only:
                _check_editable(task, expected_version)
                if task["task_type"] == "post" and cur_status == "completed":
                    raise task_state.TaskConflict("该排期已完成。如需再次发布，请新建排期")
            if scheduled_only:
                if cur_status != "scheduled":
                    return {
                        "task_id": task_id,
                        "status": cur_status,
                        "skipped": True,
                        "reason": "status_changed",
                        "summary": f"排期状态已变更为 {cur_status}，跳过过期队列任务",
                    }
                if expected_version is not None and cur_ver != expected_version:
                    return {
                        "task_id": task_id,
                        "status": cur_status,
                        "skipped": True,
                        "reason": "stale_version",
                        "summary": "排期已更新或改期，跳过过期队列任务",
                    }
                now_ts = time.time()
                due_ts = effective_due_timestamp(task_id, task["scheduled_at"], task["jitter_minutes"])
                if due_ts > now_ts:
                    return {
                        "task_id": task_id,
                        "status": "scheduled",
                        "skipped": True,
                        "reason": "rescheduled",
                        "summary": "排期尚未到期，跳过过期队列任务",
                    }
                raw_grace = db.get_settings({"social_missed_grace_minutes": 60}, conn=conn).get(
                    "social_missed_grace_minutes"
                )
                grace_min = max(0, int(60 if raw_grace is None else raw_grace))
                max_window_sec = grace_min * 60 if grace_min > 0 else 86400
                if (now_ts - due_ts) > max_window_sec:
                    if grace_min > 0:
                        miss_msg = f"错过预定发布时间（休眠/离线超过 {grace_min} 分钟），已跳过防扎堆补发"
                        cur = conn.execute(
                            "UPDATE ops_calendar_tasks SET status='failed', result_summary=?, "
                            "version=COALESCE(version, 1)+1, updated_at=? "
                            "WHERE id=? AND status='scheduled' AND COALESCE(version, 1)=?",
                            (miss_msg, db.now(), task_id, cur_ver),
                        )
                        if cur.rowcount == 1:
                            overdue_notif = {
                                "platform": str(task["platform"] or "Web"),
                                "title": str(task["title"] or ""),
                                "profile_id": str(task["profile_id"] or ""),
                                "message": miss_msg,
                            }
                        return {
                            "task_id": task_id,
                            "status": "failed",
                            "skipped": True,
                            "reason": "overdue",
                            "summary": miss_msg,
                        }
                    return {
                        "task_id": task_id,
                        "status": "scheduled",
                        "skipped": True,
                        "reason": "overdue",
                        "summary": "排期已超过补发窗口，跳过执行",
                    }

            profile_id = task["profile_id"]
            task_type = task["task_type"]
            if profile_id:
                if not memory_governor.try_acquire_lease(profile_id, f"timeslice:{task_type}", owner=lease_owner):
                    return {
                        "task_id": task_id,
                        "status": cur_status if scheduled_only else "busy",
                        "skipped": True,
                        "reason": "profile_busy",
                        "summary": "目标窗口正在执行其他任务，等待下一轮调度"
                        if scheduled_only
                        else "目标窗口正在执行其他任务，请稍后重试",
                    }
                lease_profile_id = profile_id

            claim_cur = conn.execute(
                "UPDATE ops_calendar_tasks SET status='running', run_owner=?, version=version+1, updated_at=? "
                "WHERE id=? AND status=? AND version=? AND review_required=0",
                (os.getpid(), db.now(), task_id, cur_status, cur_ver),
            )
            if claim_cur.rowcount != 1:
                if lease_profile_id:
                    memory_governor.release_lease(lease_profile_id, owner=lease_owner)
                    lease_profile_id = ""
                return {
                    "task_id": task_id,
                    "status": cur_status,
                    "skipped": True,
                    "reason": "claim_conflict",
                    "summary": "排期状态已变化或正在执行，跳过重复运行",
                }
            claimed_version = cur_ver + 1
        claimed = True

        profile_id = task["profile_id"]
        task_type = task["task_type"]
        platform = task["platform"] or "TikTok"
        swap_after = bool(task["swap_out_after"])

        if not profile_id:
            summary = "未绑定目标窗口，已完成排期标记"
            task_state.finish_calendar_task(task_id, claimed_version, "completed", summary)
            claimed = False
            return {"task_id": task_id, "status": "completed", "summary": summary}

        with db.session() as conn:
            prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            active_sess = conn.execute(
                "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
                (profile_id,),
            ).fetchone()
        if prof is None:
            raise ValueError("绑定的窗口已被删除")

        raw_media_urls = json.loads(task["media_urls"] or "[]") if task_type == "post" else []
        local_files = resolve_media_local_paths(raw_media_urls) if task_type == "post" else []
        has_local_refs = any(not str(u).startswith(("http://", "https://")) for u in raw_media_urls if str(u).strip())
        if task_type == "post" and has_local_refs and not local_files:
            summary = "关联的本地视频/图片素材已丢失或损坏，已自动拦截防误发残缺内容"
            task_state.finish_calendar_task(task_id, claimed_version, "failed", summary)
            claimed = False
            _notify(
                title=f"社媒发帖素材缺失 · {platform}",
                message=f"窗口「{prof['name']}」任务《{task['title']}》：{summary}",
                level="error",
                extra={"task_id": task_id, "profile_id": profile_id, "platform": platform},
            )
            return {"task_id": task_id, "status": "failed", "swapped_out": False, "summary": summary}

        was_running = active_sess is not None
        launched_here = False
        should_hibernate = swap_after
        final_status = "completed"
        try:
            if not was_running:
                memory_governor.ensure_capacity_for_launch(profile_id, force_evict_idle=True)
                launcher.launch(profile_id, actor="timeslice", background=True)
                launched_here = True
                time.sleep(0.8)

            profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
            if task_type == "warmup":
                feed_url = task["target_url"] or PLATFORM_HOME_URLS.get(platform, "https://www.tiktok.com/explore")
                urls = [feed_url] + bookmarks_warmup.WARMUP_PRESETS["social_global"][:2]
                res = bookmarks_warmup.run_cookie_robot_on_directory(
                    profile_dir, urls, dwell_seconds=2.4, scroll_rounds=3
                )
                bookmarks_warmup.record_successful_warmup(profile_id, res)
                summary = f"完成 {platform} 站内推荐流拟人刷流养号（访问 {res['succeeded']}/{res['visited_total']} 页）"
            elif task_type == "inspect":
                from .analytics import inspect_profile_health_and_metrics

                snap = inspect_profile_health_and_metrics(profile_id, auto_launch_slice=False, lease_owner=lease_owner)
                summary = f"巡检完成：{snap['health_status']} · 粉丝 {snap['followers']} · 近7天曝光 {snap['views_7d']}"
            elif task_type == "post":
                pub_mode = "draft" if str(task["publish_mode"] if "publish_mode" in task.keys() else "auto").lower() == "draft" else "auto"
                # A timeout during submission can occur after the remote action.
                should_hibernate = False
                publication_possible = pub_mode == "auto"
                pub = social_publishers.publish_to_platform(
                    profile_dir,
                    platform=platform,
                    title=str(task["title"] or ""),
                    body=str(task["content_body"] or ""),
                    local_files=local_files,
                    target_url=str(task["target_url"] or ""),
                    publish_mode=pub_mode,
                )
                publication_possible = pub.published or getattr(pub, "submitted", False)
                shot_name = _capture_task_evidence_screenshot(profile_dir, task_id)
                if shot_name:
                    evidence_file = shot_name
                summary = pub.summary
                if pub.login_required or pub.captcha_blocked:
                    final_status = "failed"
                    should_hibernate = False
                    reason_lbl = "登录态失效" if pub.login_required else "人机验证拦截"
                    tripped = _trip_account_circuit_breaker(profile_id, task_id, reason_lbl)
                    if tripped:
                        summary += f" · 已自动熔断同账号 {tripped} 条待发排期"
                    try:
                        from .. import window_manager
                        window_manager.bring_profile_to_front(profile_id)
                    except Exception:  # noqa: BLE001
                        pass
                elif pub_mode == "draft" or not pub.published:
                    # Never hibernate away an unpublished draft; bring window forward for review
                    final_status = "pending_approval"
                    should_hibernate = False
                    try:
                        from .. import window_manager
                        window_manager.bring_profile_to_front(profile_id)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    final_status = "completed"
                    should_hibernate = swap_after
            else:
                nav_url = task["target_url"] or PLATFORM_HOME_URLS.get(platform, "https://x.com/notifications")
                cdp.navigate(profile_dir, nav_url, wait_until="domcontentloaded", timeout=18.0)
                summary = f"已完成 {platform} 互动通知页时间片巡检"
                final_status = "completed"
                should_hibernate = swap_after
        finally:
            released = False
            if lease_profile_id:
                released = memory_governor.release_lease(lease_profile_id, owner=lease_owner)
                lease_profile_id = ""
            if released and launched_here and should_hibernate and prof is not None and not int(prof["pinned_resident"] or 0):
                try:
                    outcome = memory_governor.hibernate_profile(profile_id, reason="timeslice_complete", force=False)
                    swapped_out = bool(outcome.get("hibernated") and not outcome.get("already_stopped"))
                    if swapped_out:
                        summary += " · 已自动休眠换出释放内存"
                except Exception:  # noqa: BLE001
                    pass

        task_state.finish_calendar_task(task_id, claimed_version, final_status, summary, evidence=evidence_file)
        claimed = False
        if task_type == "post":
            notif_level = "error" if final_status == "failed" else ("warn" if final_status == "pending_approval" else "ok")
            notif_title = (
                f"社媒发帖异常 · {platform}"
                if final_status == "failed"
                else (f"社媒待人工确认 · {platform}" if final_status == "pending_approval" else f"社媒自动发布完成 · {platform}")
            )
            _notify(
                title=notif_title,
                message=f"窗口「{prof['name']}」《{task['title']}》：{summary}",
                level=notif_level,
                extra={
                    "task_id": task_id,
                    "profile_id": profile_id,
                    "platform": platform,
                    "status": final_status,
                    "evidence_screenshot": evidence_file,
                },
            )
        try:
            db.log(
                "social.timeslice_run",
                profile_id,
                {"task_id": task_id, "task_type": task_type, "swapped_out": swapped_out, "evidence": evidence_file},
                actor="timeslice",
            )
        except Exception:
            _log.exception("Could not record activity for calendar task %s", task_id)
        return {
            "task_id": task_id,
            "status": final_status,
            "swapped_out": swapped_out,
            "summary": summary,
            "evidence_screenshot": evidence_file,
            "evidence_url": f"/api/v1/social-ops/evidence/{evidence_file}" if evidence_file else "",
        }
    except Exception as exc:  # noqa: BLE001
        if not claimed:
            raise
        if publication_possible:
            _log.exception("Unable to confirm the result for task %s", task_id)
            return task_state.require_post_review(task_id, claimed_version, evidence_file)
        if isinstance(exc, task_state.TaskConflict):
            raise
        err_msg = str(exc)[:260]
        task_state.finish_calendar_task(task_id, claimed_version, "failed", f"执行异常：{err_msg}")
        _notify(
            title="社媒排期执行失败",
            message=f"任务 {task_id} 执行异常：{err_msg}",
            level="error",
            extra={"task_id": task_id},
        )
        return {"task_id": task_id, "status": "failed", "summary": err_msg}
    finally:
        if lease_profile_id:
            memory_governor.release_lease(lease_profile_id, owner=lease_owner)
        with _task_lock:
            _running_task_ids.discard(task_id)
        if overdue_notif is not None:
            _notify(
                title=f"社媒排期已错过 · {overdue_notif['platform']}",
                message=f"《{overdue_notif['title']}》{overdue_notif['message']}，可在异常与消息中一键补发。",
                level="warn",
                extra={
                    "task_id": task_id,
                    "profile_id": overdue_notif["profile_id"],
                    "platform": overdue_notif["platform"],
                },
            )


def _scheduled_candidates(now_ts: float) -> Iterator[Any]:
    # Bound future rows without excluding ISO timestamps with an explicit
    # UTC offset or a negative jitter. Never hold a read cursor across dispatch.
    latest = (datetime.fromtimestamp(now_ts, timezone.utc) + timedelta(hours=27)).date()
    end = (latest + timedelta(days=1)).isoformat()
    cursor = ("", "")
    while True:
        with db.session() as conn:
            rows = conn.execute(
                "SELECT id, profile_id, platform, title, scheduled_at, jitter_minutes, version "
                "FROM ops_calendar_tasks WHERE status='scheduled' AND scheduled_at < ? "
                "AND (scheduled_at, id) > (?, ?) ORDER BY scheduled_at, id LIMIT 64",
                (end, *cursor),
            ).fetchall()
        yield from rows
        if len(rows) < 64:
            return
        cursor = (rows[-1]["scheduled_at"], rows[-1]["id"])


def tick_due_timeslice_tasks() -> int:
    """Dispatch due `scheduled` tasks in waves bounded by `timeslice_concurrency`."""
    slice_cap = max(1, int(db.get_setting("timeslice_concurrency", 3)))
    with _task_lock:
        in_flight = len(_running_task_ids | _queued_task_ids)
    available_slots = max(0, slice_cap - in_flight)
    if available_slots == 0:
        return 0

    now_ts = time.time()
    grace_min = max(0, int(db.get_setting("social_missed_grace_minutes", 60)))
    max_window_sec = grace_min * 60 if grace_min > 0 else 86400
    dispatched = 0
    claimed_profiles_in_wave: set[str] = set()
    for r in _scheduled_candidates(now_ts):
        tid = r["id"]
        pid = str(r["profile_id"] or "")
        raw_ver = r["version"] if "version" in r.keys() else 1
        ver = int(1 if raw_ver is None else raw_ver)
        with _task_lock:
            if tid in _running_task_ids or tid in _queued_task_ids:
                continue
        due_ts = effective_due_timestamp(tid, r["scheduled_at"], r["jitter_minutes"])
        if due_ts > now_ts:
            continue
        overdue_sec = now_ts - due_ts
        if overdue_sec > max_window_sec:
            if grace_min > 0:
                miss_msg = f"错过预定发布时间（休眠/离线超过 {grace_min} 分钟），已跳过防扎堆补发"
                now_iso = db.now()
                with db.session() as conn:
                    missed = conn.execute(
                        "UPDATE ops_calendar_tasks SET status='failed', result_summary=?, "
                        "version=COALESCE(version, 1)+1, updated_at=? "
                        "WHERE id=? AND status='scheduled' AND COALESCE(version, 1)=?",
                        (miss_msg, now_iso, tid, ver),
                    )
                if missed.rowcount != 1:
                    continue
                _notify(
                    title=f"社媒排期已错过 · {r['platform'] or 'Web'}",
                    message=f"《{r['title']}》{miss_msg}，可在异常与消息中一键补发。",
                    level="warn",
                    extra={"task_id": tid, "profile_id": pid, "platform": r["platform"] or ""},
                )
            continue
        if pid and (pid in claimed_profiles_in_wave or memory_governor.has_active_lease(pid)):
            continue
        if dispatched >= available_slots:
            break
        with _task_lock:
            if tid in _running_task_ids or tid in _queued_task_ids:
                continue
            if len(_running_task_ids | _queued_task_ids) >= slice_cap:
                break
            _queued_task_ids.add(tid)

        def _clear_queued(_f: Any, _tid: str = tid) -> None:
            with _task_lock:
                _queued_task_ids.discard(_tid)

        try:
            fut = _slice_executor.submit(_make_scheduled_runner(ver), tid)
            if hasattr(fut, "add_done_callback"):
                fut.add_done_callback(_clear_queued)
            else:
                _clear_queued(None)
        except BaseException:
            _clear_queued(None)
            raise
        if pid:
            claimed_profiles_in_wave.add(pid)
        dispatched += 1
    return dispatched

