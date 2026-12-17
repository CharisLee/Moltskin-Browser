"""Operational Agent tools: social calendar, OTP verification, proxy purity, AI web windows & schedules."""

from __future__ import annotations

from typing import Any

from .. import db, proxy_checker
from ..agent_providers import AgentError

def _tool_list_calendar_posts(args: dict[str, Any]) -> dict[str, Any]:
    from .. import social_ops

    tasks = social_ops.list_calendar_tasks(
        domain="social",
        month=str(args.get("month") or "").strip() or None,
        profile_id=str(args.get("profile_id") or "").strip() or None,
        status=str(args.get("status") or "").strip() or None,
    )
    post_tasks = [t for t in tasks if t.get("task_type") == "post"]
    compact = [
        {
            "id": t["id"],
            "title": t["title"],
            "platform": t["platform"],
            "profile_id": t.get("profile_id"),
            "profile_name": t.get("profile_name") or "",
            "scheduled_at": t["scheduled_at"],
            "status": t["status"],
            "publish_mode": t.get("publish_mode") or "auto",
            "media_count": len(t.get("media_urls") or []),
        }
        for t in post_tasks[:40]
    ]
    return {
        "result": {"count": len(post_tasks), "tasks": compact},
        "summary": f"当前查询到 {len(post_tasks)} 条定时发帖排期",
        "preview_image": None,
        "card": None,
    }



def _tool_schedule_calendar_post(args: dict[str, Any]) -> dict[str, Any]:
    from .. import social_ops

    raw_pids = args.get("profile_ids")
    pids_list: list[str] = []
    if isinstance(raw_pids, list):
        for x in raw_pids:
            s = str(x or "").strip()
            if s and s not in pids_list:
                pids_list.append(s)
    single_pid = str(args.get("profile_id") or "").strip()
    if single_pid and single_pid not in pids_list:
        pids_list.insert(0, single_pid)

    base_payload: dict[str, Any] = {
        "domain": "social",
        "task_type": "post",
        "title": str(args.get("title") or "").strip(),
        "content_body": str(args.get("content_body") or ""),
        "platform": str(args.get("platform") or "").strip(),
        "scheduled_at": str(args.get("scheduled_at") or "").strip(),
        "publish_mode": str(args.get("publish_mode") or "auto").strip(),
        "jitter_minutes": int(args.get("jitter_minutes", 10)),
        "swap_out_after": bool(args.get("swap_out_after", True)),
    }
    if isinstance(args.get("media_urls"), list):
        base_payload["media_urls"] = [str(u).strip() for u in args["media_urls"] if str(u).strip()]

    try:
        if len(pids_list) > 1:
            fan_res = social_ops.fanout_calendar_tasks(
                {
                    **base_payload,
                    "profile_ids": pids_list,
                    "stagger_minutes": int(args.get("stagger_minutes", 15)),
                    "auto_match_platform": not bool(base_payload["platform"]),
                }
            )
            created = fan_res["tasks"]
            summary = f"已一稿多发排入定时发帖日历（{fan_res['created_count']} 个窗口错峰）"
            if fan_res.get("skipped_count"):
                summary += f"，跳过 {fan_res['skipped_count']} 个受限窗口"
            result_obj = {
                "created_count": fan_res["created_count"],
                "skipped_count": fan_res.get("skipped_count", 0),
                "calendar_updated": True,
                "tasks": [
                    {
                        "id": t["id"],
                        "profile_name": t.get("profile_name") or "",
                        "platform": t["platform"],
                        "scheduled_at": t["scheduled_at"],
                        "title": t["title"],
                        "media_count": len(t.get("media_urls") or []),
                    }
                    for t in created
                ],
            }
        else:
            if pids_list:
                base_payload["profile_id"] = pids_list[0]
            t = social_ops.create_calendar_task(base_payload)
            summary = f"已排入定时发帖日历：{t['platform']} · {t['title']}（{str(t['scheduled_at']).replace('T', ' ')[:16]}）"
            result_obj = {
                "created_count": 1,
                "calendar_updated": True,
                "task": {
                    "id": t["id"],
                    "profile_name": t.get("profile_name") or "",
                    "platform": t["platform"],
                    "scheduled_at": t["scheduled_at"],
                    "title": t["title"],
                    "media_count": len(t.get("media_urls") or []),
                },
            }
    except ValueError as exc:
        raise AgentError(str(exc)) from exc

    return {
        "result": result_obj,
        "summary": summary,
        "preview_image": None,
        "card": None,
    }



def _tool_manage_calendar_post(args: dict[str, Any]) -> dict[str, Any]:
    from .. import social_ops

    act = str(args.get("action") or "").strip().lower()
    tid = str(args.get("task_id") or "").strip()
    try:
        if act == "emergency_pause":
            res = social_ops.emergency_pause_scheduled_tasks(domain="social")
            return {"result": {**res, "calendar_updated": True}, "summary": f"已紧急暂停 {res['paused_count']} 条待发排期", "preview_image": None, "card": None}
        if act == "resume_paused":
            res = social_ops.resume_paused_tasks(domain="social")
            return {"result": {**res, "calendar_updated": True}, "summary": f"已恢复 {res['resumed_count']} 条暂停排期", "preview_image": None, "card": None}
        if not tid:
            raise AgentError("该操作需要提供 task_id（可先调用 list_calendar_posts 查询）")
        if act == "delete":
            ok = social_ops.delete_calendar_task(tid)
            return {"result": {"deleted": ok, "task_id": tid, "calendar_updated": True}, "summary": "已删除该条发帖排期" if ok else "排期不存在", "preview_image": None, "card": None}
        if act == "run_now":
            res = social_ops.execute_calendar_task(tid)
            return {"result": {**res, "calendar_updated": True}, "summary": str(res.get("summary") or "排期执行完成"), "preview_image": None, "card": None}
        if act == "update":
            patch = {k: args[k] for k in ("scheduled_at", "title", "content_body", "publish_mode", "status") if k in args and args[k] is not None}
            row = social_ops.update_calendar_task(tid, patch)
            return {"result": {"task": row, "calendar_updated": True}, "summary": f"已更新排期：{row['title']}（{str(row['scheduled_at']).replace('T', ' ')[:16]}）", "preview_image": None, "card": None}
        raise AgentError(f"不支持的排期操作：{act}")
    except (KeyError, ValueError) as exc:
        raise AgentError(str(exc)) from exc



def _tool_read_verification_code(args: dict[str, Any]) -> dict[str, Any]:
    from .. import email_oauth, email_otp, sms_otp

    pid = str(args.get("profile_id") or "").strip()
    if not pid:
        raise AgentError("请提供目标窗口 profile_id")
    channel = str(args.get("channel") or "auto").strip().lower()
    auto_fill = bool(args.get("auto_fill", True))
    with db.session() as conn:
        prof_row = conn.execute(
            "SELECT id, name, email_profile_id, email_oauth_enc, sms_phone FROM profiles WHERE id=?",
            (pid,),
        ).fetchone()
    if prof_row is None:
        raise AgentError("目标浏览器窗口不存在")

    tried: list[str] = []
    has_email = bool(prof_row["email_profile_id"] or prof_row["email_oauth_enc"])
    if channel == "email" or (channel == "auto" and has_email):
        tried.append("email")
        try:
            res = email_otp.autofill_email_otp_for_profile(pid, timeout_sec=8.0, fill_if_possible=auto_fill)
        except (ValueError, LookupError, email_oauth.EmailOAuthError) as exc:
            if channel == "email" or not prof_row["sms_phone"]:
                raise AgentError(str(exc)) from exc
        else:
            if res.get("code") or channel == "email":
                code = res.get("code") or ""
                msg = f"已从绑定邮箱读取验证码：{code}" if code else str(res.get("message") or "未在绑定邮箱中找到最新验证码")
                return {"result": res, "summary": msg, "preview_image": None, "card": None}
    if channel == "sms" or (channel == "auto" and prof_row["sms_phone"]):
        tried.append("sms")
        res = sms_otp.autofill_sms_otp_for_profile(pid, wait_sec=8.0, fill_target=auto_fill)
        code = res.get("code") or ""
        msg = f"已从绑定手机号读取短信验证码：{code}" if code else str(res.get("message") or "未在绑定手机号中找到最新短信验证码")
        return {"result": res, "summary": msg, "preview_image": None, "card": None}
    raise AgentError(f"窗口「{prof_row['name']}」尚未绑定接码邮箱窗口或自有短信手机号（已检查：{', '.join(tried) or '无'}）")



def _tool_check_proxy_purity(args: dict[str, Any]) -> dict[str, Any]:
    target = str(args.get("target") or "").strip().lower()
    proxy_id = str(args.get("proxy_id") or "").strip()
    profile_id = str(args.get("profile_id") or "").strip()
    if not proxy_id and profile_id:
        with db.session() as conn:
            row = conn.execute("SELECT proxy_id FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if row and row["proxy_id"]:
            proxy_id = str(row["proxy_id"])

    if target == "direct" or not proxy_id:
        res = proxy_checker.check_direct_ip(force_refresh=True)
        lbl = res.get("ip_type_label") or "未知"
        sc = res.get("purity_score")
        usage = res.get("usage_label") or ""
        summary = f"系统网络出口 {res.get('exit_ip') or '—'}（{res.get('country') or '—'}）· {lbl}" + (f" · {sc}分（{usage}）" if sc is not None else "")
        return {"result": res, "summary": summary, "preview_image": None, "card": None}

    with db.session() as conn:
        px = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
    if px is None:
        raise AgentError("指定的代理节点不存在")
    res = proxy_checker.check_and_save(dict(px))
    lbl = res.get("ip_type_label") or "未知"
    sc = res.get("purity_score")
    usage = res.get("usage_label") or ""
    summary = f"代理「{px['name']}」出口 {res.get('exit_ip') or '—'}（{res.get('country') or '—'}）· {lbl}" + (f" · {sc}分（{usage}）" if sc is not None else "")
    return {"result": res, "summary": summary, "preview_image": None, "card": None}



def _tool_ai_window_manage(args: dict[str, Any]) -> dict[str, Any]:
    from .. import ai_web_ops

    act = str(args.get("action") or "").strip().lower()
    plat = str(args.get("platform") or "claude").strip().lower()
    try:
        if act == "create":
            created = ai_web_ops.create_stable_window(
                {
                    "platform": "claude" if plat == "all" else plat,
                    "name": str(args.get("name") or "").strip(),
                    "fp_mode": str(args.get("fp_mode") or "pure_native").strip(),
                }
            )
            return {"result": created, "summary": f"已新建 AI 防封稳定窗口：{created.get('name', '')}（{created.get('platform', plat)}）", "preview_image": None, "card": None}
        if act == "audit":
            pid = str(args.get("profile_id") or "").strip()
            if not pid:
                raise AgentError("audit 操作需要提供 profile_id")
            rep = ai_web_ops.check_ai_window(pid)
            return {"result": rep, "summary": f"体检完成：综合 {rep.get('total_score', 0)}分（IP {rep.get('ip_score', 0)} / 指纹 {rep.get('fp_score', 0)}）", "preview_image": None, "card": None}
        if act == "audit_all":
            rep = ai_web_ops.check_all_ai_windows(platform=plat or "all")
            return {"result": rep, "summary": f"已完成 {rep.get('checked', 0)} 个 AI 窗口体检", "preview_image": None, "card": None}
        raise AgentError(f"不支持的 AI 窗口操作：{act}")
    except (KeyError, ValueError) as exc:
        raise AgentError(str(exc)) from exc



def _tool_create_recurring_schedule(args: dict[str, Any]) -> dict[str, Any]:
    from ...routers import schedules as sch_router

    name = str(args.get("name") or "").strip()
    act = str(args.get("action") or "warmup").strip()
    mode = str(args.get("mode") or "daily").strip()
    target_ids = [str(x).strip() for x in (args.get("target_ids") or []) if str(x).strip()]
    tcfg: dict[str, Any] = {"post_action": str(args.get("post_action") or "hibernate")}
    if act == "ai_agent":
        tcfg["agent_prompt"] = str(args.get("agent_prompt") or name)
    try:
        payload = sch_router.ScheduleCreate(
            name=name,
            action=act,
            mode=mode,
            time_of_day=str(args.get("time_of_day") or "09:00"),
            interval_minutes=int(args.get("interval_minutes") or 60),
            target_type="ids" if target_ids else "all",
            target_ids=target_ids,
            task_config=tcfg,
        )
        created = sch_router.create_schedule(payload)["data"]
    except Exception as exc:  # noqa: BLE001
        raise AgentError(str(exc)) from exc
    return {
        "result": created,
        "summary": f"已创建定时任务「{created['name']}」（{created['mode']} · {created['action']}）",
        "preview_image": None,
        "card": None,
    }



HANDLERS = {
    "list_calendar_posts": _tool_list_calendar_posts,
    "schedule_calendar_post": _tool_schedule_calendar_post,
    "manage_calendar_post": _tool_manage_calendar_post,
    "read_verification_code": _tool_read_verification_code,
    "check_proxy_purity": _tool_check_proxy_purity,
    "ai_window_manage": _tool_ai_window_manage,
    "create_recurring_schedule": _tool_create_recurring_schedule,
}
