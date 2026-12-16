"""Upper-Layer Social Media Operations Suite (Calendar, Analytics/Shadowban Check & Radar).

Designed as a vertical operations shell on top of Moltskin's anti-detect browser kernel
and `memory_governor` time-sliced memory pool, with domain-extensible task tables ready
for E-Commerce (`domain='ecommerce'`) and Data Scraping (`domain='scraper'`).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Any

from .. import cdp, config, db, memory_governor, social_publishers, task_state, webhooks


from .common import PLATFORM_STUDIO_URLS

def format_webhook_payload(
    webhook_url: str,
    title: str,
    message: str,
    *,
    level: str = "info",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Auto-format notification JSON for Feishu/Lark, DingTalk, WeCom, ServerChan/PushPlus, Slack, Discord, or generic webhooks."""
    _, payload = webhooks.build_webhook_request(
        webhook_url,
        title,
        message,
        tag="Moltskin 社媒通知",
        event="moltskin.social_calendar",
        level=level,
        extra=extra,
    )
    return payload


def _send_desktop_notification(title: str, message: str, *, allow_in_pytest: bool = False) -> bool:
    if not allow_in_pytest and "PYTEST_CURRENT_TEST" in os.environ:
        return False
    clean_title = (title or "Moltskin").strip()[:80]
    clean_msg = (message or "").replace("\n", " ").strip()[:200]
    try:
        if sys.platform == "darwin":
            res = subprocess.run(
                [
                    "osascript",
                    "-e",
                    "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run",
                    clean_title,
                    clean_msg,
                ],
                timeout=3.0,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return res.returncode == 0
        if sys.platform == "linux":
            res = subprocess.run(
                ["notify-send", clean_title, clean_msg],
                timeout=3.0,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return res.returncode == 0
    except Exception:  # noqa: BLE001
        return False
    return False


def _post_webhook_notification(webhook_url: str, payload: dict[str, Any]) -> tuple[bool, str]:
    return webhooks.post_webhook_json(webhook_url, payload, timeout=5.0)


def dispatch_social_notification(
    *,
    title: str,
    message: str,
    level: str = "error",
    extra: dict[str, Any] | None = None,
    force: bool = False,
    webhook_url_override: str | None = None,
    desktop_override: bool | None = None,
) -> dict[str, Any]:
    """Send desktop and/or multi-platform webhook notifications for calendar post events."""
    desktop_on = bool(db.get_setting("social_notify_desktop", True)) if desktop_override is None else bool(desktop_override)
    notify_success = bool(db.get_setting("social_notify_on_success", False))
    webhook_url = (
        str(db.get_setting("social_notify_webhook_url", "") or "").strip()
        if webhook_url_override is None
        else str(webhook_url_override or "").strip()
    )

    should_send = force or level in ("error", "warn") or (level == "ok" and notify_success)
    if not should_send:
        return {"sent": False, "desktop_sent": False, "webhook_sent": False, "webhook_detail": "skipped"}

    desktop_sent = _send_desktop_notification(title, message) if desktop_on else False
    webhook_sent = False
    webhook_detail = ""
    if webhook_url:
        target_url, payload = webhooks.build_webhook_request(
            webhook_url,
            title,
            message,
            tag="Moltskin 社媒通知",
            event="moltskin.social_calendar",
            level=level,
            extra=extra,
        )
        _pkg = sys.modules.get("moltskin.services.core.social_ops")
        _poster = getattr(_pkg, "_post_webhook_notification", _post_webhook_notification) if _pkg is not None else _post_webhook_notification
        webhook_sent, webhook_detail = _poster(target_url, payload)

    db.log(
        "social.notification",
        (extra or {}).get("task_id"),
        {
            "level": level,
            "title": title,
            "message": (message or "")[:320],
            "platform": (extra or {}).get("platform") or "",
            "profile_id": (extra or {}).get("profile_id") or "",
            "desktop_sent": desktop_sent,
            "webhook_sent": webhook_sent,
            "webhook_detail": webhook_detail,
        },
    )
    return {
        "sent": bool(desktop_sent or webhook_sent),
        "desktop_sent": desktop_sent,
        "webhook_sent": webhook_sent,
        "webhook_detail": webhook_detail,
    }


def _trip_account_circuit_breaker(profile_id: str, exclude_task_id: str, reason: str) -> int:
    """Pause remaining scheduled posts on the same account when login expires or CAPTCHA trips."""
    if not profile_id:
        return 0
    note = f"[自动熔断] 同账号触发{reason}，已暂停待发排期防连环风控"
    with db.session() as conn:
        cur = conn.execute(
            """
            UPDATE ops_calendar_tasks
               SET status = 'cancelled', result_summary = ?, version = COALESCE(version, 1) + 1, updated_at = ?
             WHERE profile_id = ? AND status = 'scheduled' AND task_type = 'post' AND id != ?
            """,
            (note, db.now(), profile_id, exclude_task_id),
        )
        count = int(cur.rowcount or 0)
    if count:
        db.log("social.circuit_breaker", profile_id, {"paused_count": count, "reason": reason})
    return count


def emergency_pause_scheduled_tasks(*, domain: str = "social", profile_id: str | None = None) -> dict[str, Any]:
    """One-click kill switch: immediately pause all pending `scheduled` posts so mistakes don't fire."""
    clauses = ["domain = ?", "status = 'scheduled'"]
    params: list[Any] = [domain or "social"]
    if profile_id:
        clauses.append("profile_id = ?")
        params.append(profile_id)
    note = "[紧急暂停] 已人工紧急暂停待发排期"
    now_iso = db.now()
    with db.session() as conn:
        cur = conn.execute(
            f"UPDATE ops_calendar_tasks SET status = 'cancelled', result_summary = ?, version = COALESCE(version, 1) + 1, updated_at = ? WHERE {' AND '.join(clauses)}",
            (note, now_iso, *params),
        )
        paused = int(cur.rowcount or 0)
    db.log("social.emergency_pause", profile_id, {"paused_count": paused, "domain": domain})
    return {"paused_count": paused}


def resume_paused_tasks(*, domain: str = "social") -> dict[str, Any]:
    """Restore tasks that were paused by Emergency Pause or Account Circuit Breaker back to `scheduled`."""
    now_iso = db.now()
    with db.session() as conn:
        cur = conn.execute(
            """
            UPDATE ops_calendar_tasks
               SET status = 'scheduled', result_summary = '已恢复待发排期', version = COALESCE(version, 1) + 1, updated_at = ?
             WHERE domain = ?
               AND status = 'cancelled'
               AND (result_summary LIKE '[紧急暂停]%' OR result_summary LIKE '[自动熔断]%')
            """,
            (now_iso, domain or "social"),
        )
        resumed = int(cur.rowcount or 0)
    db.log("social.resume_paused", None, {"resumed_count": resumed, "domain": domain})
    return {"resumed_count": resumed}


def open_task_post_manager(task_id: str) -> dict[str, Any]:
    """Wake/focus the bound browser window directly on the platform's Published Content Manager for fast delete/edit."""
    from .. import launcher, window_manager

    with db.session() as conn:
        task = conn.execute("SELECT * FROM ops_calendar_tasks WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise KeyError("排期任务不存在")
        profile_id = task["profile_id"]
        if not profile_id:
            raise ValueError("该排期未绑定浏览器窗口，无法直接打开创作者作品管理页")
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if prof is None:
            raise ValueError("绑定的浏览器窗口已被删除")
        active_sess = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
            (profile_id,),
        ).fetchone()

    norm_plat = social_publishers.normalize_platform(task["platform"] or "TikTok")
    manage_url = social_publishers.PLATFORM_MANAGE_POSTS_URLS.get(
        norm_plat,
        PLATFORM_STUDIO_URLS.get(norm_plat, "https://x.com/home"),
    )

    if active_sess is None:
        memory_governor.ensure_capacity_for_launch(profile_id, force_evict_idle=True)
        launcher.launch(profile_id, actor="post-recall", background=False)
        time.sleep(0.9)

    profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
    cdp.navigate(profile_dir, manage_url, wait_until="domcontentloaded", timeout=18.0)
    try:
        window_manager.bring_profile_to_front(profile_id)
    except Exception:  # noqa: BLE001
        pass
    db.log("social.open_post_manager", profile_id, {"task_id": task_id, "platform": norm_plat, "url": manage_url})
    return {
        "task_id": task_id,
        "profile_id": profile_id,
        "platform": norm_plat,
        "manage_url": manage_url,
        "opened": True,
    }


def focus_task_window(task_id: str) -> dict[str, Any]:
    """Bring a task's live browser window to the front (or wake it on its studio URL) so the operator can solve CAPTCHA / re-login / confirm draft."""
    from .. import launcher, window_manager

    with db.session() as conn:
        task = conn.execute("SELECT * FROM ops_calendar_tasks WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise KeyError("排期任务不存在")
        profile_id = task["profile_id"]
        if not profile_id:
            raise ValueError("该排期未绑定浏览器窗口")
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if prof is None:
            raise ValueError("绑定的浏览器窗口已被删除")
        active_sess = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
            (profile_id,),
        ).fetchone()

    norm_plat = social_publishers.normalize_platform(task["platform"] or "TikTok")
    studio_url = (task["target_url"] or "").strip() or PLATFORM_STUDIO_URLS.get(norm_plat, "https://x.com/compose/post")
    was_running = active_sess is not None
    if not was_running:
        memory_governor.ensure_capacity_for_launch(profile_id, force_evict_idle=True)
        launcher.launch(profile_id, actor="manual-verify", background=False)
        time.sleep(0.9)
        profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
        try:
            cdp.navigate(profile_dir, studio_url, wait_until="domcontentloaded", timeout=18.0)
        except Exception:  # noqa: BLE001
            pass

    try:
        window_manager.bring_profile_to_front(profile_id)
    except Exception:  # noqa: BLE001
        pass
    return {
        "task_id": task_id,
        "profile_id": profile_id,
        "profile_name": prof["name"],
        "platform": norm_plat,
        "was_running": was_running,
        "focused": True,
    }


def list_social_notifications(limit: int = 50) -> dict[str, Any]:
    """Return all cross-month tasks needing human attention (failed / CAPTCHA / login / draft / paused) plus notification history."""
    task_state.recover_interrupted(markers_only=True)
    cap = max(5, min(int(limit or 50), 200))
    with db.session() as conn:
        att_rows = conn.execute(
            """
            SELECT t.*, p.name AS profile_name, p.account_username, p.social_platform AS profile_platform
              FROM ops_calendar_tasks t
              LEFT JOIN profiles p ON p.id = t.profile_id
             WHERE t.domain = 'social'
               AND t.task_type = 'post'
               AND (
                     t.status IN ('failed', 'pending_approval')
                  OR (t.status = 'cancelled' AND (t.result_summary LIKE '[自动熔断]%' OR t.result_summary LIKE '[紧急暂停]%'))
               )
             ORDER BY t.updated_at DESC
             LIMIT 100
            """
        ).fetchall()

        log_rows = conn.execute(
            """
            SELECT id, action, target_id, detail, created_at
              FROM logs
             WHERE action IN ('social.notification', 'social.circuit_breaker', 'social.emergency_pause', 'social.resume_paused')
             ORDER BY id DESC
             LIMIT ?
            """,
            (cap,),
        ).fetchall()

    from .calendar import _hydrate_calendar_row

    attention_tasks = [_hydrate_calendar_row(r) for r in att_rows]
    messages: list[dict[str, Any]] = []
    for lr in log_rows:
        try:
            det = json.loads(lr["detail"] or "{}") if lr["detail"] else {}
        except ValueError:
            det = {}
        act = lr["action"]
        if act == "social.notification":
            messages.append(
                {
                    "id": lr["id"],
                    "action": act,
                    "task_id": lr["target_id"] or "",
                    "level": str(det.get("level") or "info"),
                    "title": str(det.get("title") or "社媒通知"),
                    "message": str(det.get("message") or ""),
                    "desktop_sent": bool(det.get("desktop_sent")),
                    "webhook_sent": bool(det.get("webhook_sent")),
                    "webhook_detail": str(det.get("webhook_detail") or ""),
                    "created_at": lr["created_at"],
                }
            )
        elif act == "social.circuit_breaker":
            messages.append(
                {
                    "id": lr["id"],
                    "action": act,
                    "task_id": "",
                    "level": "error",
                    "title": "触发同账号自动熔断保护",
                    "message": f"因触发{det.get('reason') or '风控拦截'}，已自动暂停该账号后续 {det.get('paused_count') or 0} 条待发排期。",
                    "desktop_sent": False,
                    "webhook_sent": False,
                    "webhook_detail": "",
                    "created_at": lr["created_at"],
                }
            )
        elif act == "social.emergency_pause":
            messages.append(
                {
                    "id": lr["id"],
                    "action": act,
                    "task_id": "",
                    "level": "warn",
                    "title": "已执行人工紧急暂停",
                    "message": f"已一键暂停 {det.get('paused_count') or 0} 条待发排期任务。",
                    "desktop_sent": False,
                    "webhook_sent": False,
                    "webhook_detail": "",
                    "created_at": lr["created_at"],
                }
            )
        elif act == "social.resume_paused":
            messages.append(
                {
                    "id": lr["id"],
                    "action": act,
                    "task_id": "",
                    "level": "ok",
                    "title": "已恢复暂停的待发排期",
                    "message": f"已将 {det.get('resumed_count') or 0} 条暂停任务恢复为正常待发状态。",
                    "desktop_sent": False,
                    "webhook_sent": False,
                    "webhook_detail": "",
                    "created_at": lr["created_at"],
                }
            )

    return {
        "attention_count": len(attention_tasks),
        "attention_tasks": attention_tasks,
        "messages": messages,
    }


def clear_social_notifications() -> dict[str, int]:
    with db.session() as conn:
        cur = conn.execute(
            "DELETE FROM logs WHERE action IN ('social.notification', 'social.circuit_breaker', 'social.emergency_pause', 'social.resume_paused')"
        )
        deleted = int(cur.rowcount or 0)
    return {"deleted_count": deleted}

