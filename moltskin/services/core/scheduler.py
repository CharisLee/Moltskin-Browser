"""定制化定时任务与细粒度权限执行引擎。

支持动作：
- `ai_agent`: AI 智能体自然语言指令自动化（按任务权限自动映射只读 / 交互审批 / Solo 全权模式）
- `custom_flow`: 自定义网页多步动作流（打开网址列表、停留、滑动、拟人输入、点击元素、提取结果并推送 Webhook）
- `social_warmup`: 推进社媒预置或自定义阶梯养号模版
- `warmup`: 静默 Cookie Robot 轨迹预热
- `launch`: 批量错峰打开环境
- `hibernate`: 智能休眠换出释放内存（保留打开标签页）
- `stop`: 批量关闭环境
- `proxy_check`: 批量代理测速与出口 IP 巡检

支持触发方式：
- `daily`: 每天指定时间（支持星期筛选与防风控随机分钟抖动 `jitter_minutes`）
- `multi_time`: 每天多时段触发（`run_times`）
- `interval`: 固定分钟循环间隔
- `once`: 指定日期时间单次执行（跑完自动停用）
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import logging
import os
import threading
import time
from typing import Any, Callable

import httpx

from . import bookmarks_warmup, cdp, config, db, launcher, memory_governor, task_state

_log = logging.getLogger(__name__)

CHECK_INTERVAL = 20  # 秒
GRACE_MINUTES = 10  # 服务重启后，错过不久的任务仍然补跑

SCHEDULE_ACTIONS = (
    "launch",
    "stop",
    "hibernate",
    "warmup",
    "custom_flow",
    "ai_agent",
    "proxy_check",
)
SCHEDULE_MODES = ("daily", "multi_time", "interval", "once")

_PLUGIN_ACTIONS_LOCK = threading.Lock()
_PLUGIN_ACTIONS: dict[str, Callable[..., str | None]] = {}


def register_action(name: str, handler: Callable[..., str | None]) -> None:
    """Register a plugin-provided schedule action handler (e.g. ``social_warmup``)."""
    clean = str(name or "").strip()
    if clean and callable(handler):
        with _PLUGIN_ACTIONS_LOCK:
            _PLUGIN_ACTIONS[clean] = handler


def unregister_action(name: str) -> None:
    """Unregister a plugin-provided schedule action handler."""
    clean = str(name or "").strip()
    if clean:
        with _PLUGIN_ACTIONS_LOCK:
            _PLUGIN_ACTIONS.pop(clean, None)


def valid_schedule_actions() -> tuple[str, ...]:
    """Return built-in schedule actions plus any active plugin-registered actions."""
    with _PLUGIN_ACTIONS_LOCK:
        extras = [k for k in _PLUGIN_ACTIONS if k not in SCHEDULE_ACTIONS]
    return SCHEDULE_ACTIONS + tuple(extras)


def default_permissions(action: str = "launch") -> dict[str, bool]:
    return {
        "window_lifecycle": True,
        "page_read": True,
        "interact": action in ("ai_agent", "custom_flow"),
        "publish": False,
        "respect_ip_guard": True,
    }


def normalize_permissions(raw: Any, action: str = "launch") -> dict[str, bool]:
    base = default_permissions(action)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:  # noqa: BLE001
            raw = {}
    if isinstance(raw, dict):
        for k in base:
            if k in raw:
                base[k] = bool(raw[k])
    return base


def normalize_task_config(raw: Any, action: str = "launch") -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:  # noqa: BLE001
            raw = {}
    d = dict(raw) if isinstance(raw, dict) else {}
    raw_urls = d.get("custom_urls")
    if isinstance(raw_urls, str):
        urls = [u.strip() for u in raw_urls.replace(",", "\n").splitlines() if u.strip()]
    elif isinstance(raw_urls, list):
        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
    else:
        urls = []

    raw_times = d.get("run_times")
    if isinstance(raw_times, str):
        run_times = [t.strip() for t in raw_times.replace("，", ",").split(",") if t.strip()]
    elif isinstance(raw_times, list):
        run_times = [str(t).strip() for t in raw_times if str(t).strip()]
    else:
        run_times = []

    default_post = "keep" if action in ("launch", "stop", "hibernate", "proxy_check") else "hibernate"
    post_act = str(d.get("post_action") or default_post).strip()
    if post_act not in ("keep", "hibernate", "stop"):
        post_act = default_post

    return {
        "run_at": str(d.get("run_at") or "").strip(),
        "run_times": run_times[:8],
        "jitter_minutes": max(0, min(int(d.get("jitter_minutes") or 0), 60)),
        "headless_run": bool(d.get("headless_run", action not in ("launch",))),
        "stagger_seconds": max(0, min(int(d.get("stagger_seconds") or 0), 120)),
        "post_action": post_act,
        "webhook_url": str(d.get("webhook_url") or "").strip()[:512],
        "agent_prompt": str(d.get("agent_prompt") or "").strip()[:2000],
        "warmup_template_key": str(d.get("warmup_template_key") or "").strip()[:64],
        "custom_urls": urls[:10],
        "dwell_seconds": max(0.5, min(float(d.get("dwell_seconds") or 2.5), 30.0)),
        "scroll_rounds": max(0, min(int(d.get("scroll_rounds") if d.get("scroll_rounds") is not None else 2), 15)),
        "click_selector": str(d.get("click_selector") or "").strip()[:240],
        "fill_selector": str(d.get("fill_selector") or "").strip()[:240],
        "fill_text": str(d.get("fill_text") or "")[:1000],
        "extract_selector": str(d.get("extract_selector") or "").strip()[:240],
    }


def _daily_jitter_offset_minutes(schedule_id: str, date_str: str, jitter_minutes: int) -> int:
    if jitter_minutes <= 0:
        return 0
    digest = hashlib.sha256(f"{schedule_id}:{date_str}".encode("utf-8")).digest()
    return int.from_bytes(digest[:2], "big") % (jitter_minutes + 1)


def timezone_from(dt: datetime) -> Any:
    return dt.tzinfo or datetime.now().astimezone().tzinfo


def _due_daily(schedule: dict[str, Any], cfg: dict[str, Any]) -> bool:
    try:
        hour, minute = (int(part) for part in str(schedule["time_of_day"]).split(":"))
    except (ValueError, AttributeError):
        return False
    now = datetime.now().astimezone()
    if db.local_date(schedule.get("last_run_at")) == now.date():
        return False
    weekdays = schedule.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]
    if now.isoweekday() not in weekdays:
        return False
    jitter = _daily_jitter_offset_minutes(str(schedule.get("id") or ""), now.strftime("%Y-%m-%d"), int(cfg.get("jitter_minutes") or 0))
    scheduled = (hour * 60 + minute + jitter) % 1440
    current = now.hour * 60 + now.minute
    return 0 <= current - scheduled <= GRACE_MINUTES


def _due_multi_time(schedule: dict[str, Any], cfg: dict[str, Any]) -> bool:
    times = cfg.get("run_times") or []
    if not times:
        return _due_daily(schedule, cfg)
    now = datetime.now().astimezone()
    weekdays = schedule.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]
    if now.isoweekday() not in weekdays:
        return False
    last_raw = schedule.get("last_run_at")
    last_local: datetime | None = None
    if last_raw:
        try:
            last_local = datetime.fromisoformat(last_raw).astimezone(now.tzinfo)
        except ValueError:
            last_local = None

    current = now.hour * 60 + now.minute
    for hm in times:
        try:
            h, m = (int(p) for p in hm.split(":"))
        except ValueError:
            continue
        slot_min = h * 60 + m
        if 0 <= current - slot_min <= GRACE_MINUTES:
            if last_local and last_local.date() == now.date():
                last_min = last_local.hour * 60 + last_local.minute
                if last_min >= slot_min:
                    continue
            return True
    return False


def _due_once(schedule: dict[str, Any], cfg: dict[str, Any]) -> bool:
    if schedule.get("last_run_at"):
        return False
    run_at = str(cfg.get("run_at") or "").strip()
    if not run_at:
        return False
    try:
        dt = datetime.fromisoformat(run_at)
        now = datetime.now().astimezone()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=now.tzinfo)
        diff_min = (now - dt).total_seconds() / 60.0
        return 0.0 <= diff_min <= max(GRACE_MINUTES, 30)
    except ValueError:
        return False


def _due_interval(schedule: dict[str, Any]) -> bool:
    try:
        minutes = int(schedule.get("interval_minutes") or 0)
    except (TypeError, ValueError):
        return False
    if minutes <= 0:
        return False
    last = schedule.get("last_run_at") or schedule.get("created_at")
    if not last:
        return False
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return False
    return datetime.now(timezone_from(last_dt)) - last_dt >= timedelta(minutes=minutes)


def _due(schedule: dict[str, Any]) -> bool:
    if not schedule["enabled"]:
        return False
    mode = str(schedule.get("mode") or "daily")
    cfg = normalize_task_config(schedule.get("task_config"), str(schedule.get("action") or "launch"))
    if mode == "interval":
        return _due_interval(schedule)
    if mode == "multi_time":
        return _due_multi_time(schedule, cfg)
    if mode == "once":
        return _due_once(schedule, cfg)
    return _due_daily(schedule, cfg)


def resolve_profiles(schedule: dict[str, Any]) -> list[dict[str, Any]]:
    with db.session() as conn:
        if schedule["target_type"] == "ids":
            ids = schedule.get("target_ids") or []
            if not ids:
                return []
            placeholders = ",".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT id, name, status, headless, pinned_resident, user_data_dir FROM profiles WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
        elif schedule["target_type"] == "group":
            ids = schedule.get("target_ids") or []
            if not ids:
                return []
            placeholders = ",".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT id, name, status, headless, pinned_resident, user_data_dir FROM profiles WHERE group_id IN ({placeholders})",
                ids,
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, name, status, headless, pinned_resident, user_data_dir FROM profiles"
            ).fetchall()
    return [dict(row) for row in rows]


def _apply_post_action(lease: memory_governor.WindowLease, post_action: str, launched_temp: bool) -> None:
    if not launched_temp:
        return
    if post_action == "hibernate":
        lease.hibernate_after = "schedule_post_hibernate"
    elif post_action != "keep":
        launcher.stop_profile(lease.profile_id)


def _warmup_scheduled_profile(profile: dict[str, Any], urls: list[str]) -> None:
    pid = profile["id"]
    directory = (config.stored_profile_directory(pid, profile["user_data_dir"])
                 if profile.get("status") == "running" else None)
    bookmarks_warmup.warmup_window(pid, urls, directory=directory, dwell_seconds=1.8, scroll_rounds=2, source="schedule")


def _run_custom_flow_on_profile(
    profile: dict[str, Any],
    cfg: dict[str, Any],
    perms: dict[str, bool],
    lease: memory_governor.WindowLease,
) -> str:
    if not perms["page_read"]:
        raise PermissionError("当前任务未开启「网页访问与内容读取」权限")
    if (cfg["click_selector"] or (cfg["fill_selector"] and cfg["fill_text"])) and not perms["interact"]:
        raise PermissionError("当前任务包含点击/输入步骤，请开启「页面点击与拟人输入」权限")

    pid = profile["id"]
    was_running = profile.get("status") == "running"
    launched_temp = False

    if not was_running:
        if not perms["window_lifecycle"]:
            raise PermissionError("窗口未打开，且任务未开启「窗口自动唤醒与回收」权限")
        launcher.launch(pid, background=True, temporary_headless=cfg["headless_run"])
        launched_temp = True
        time.sleep(0.6)

    extracted = ""
    try:
        with db.session() as conn:
            row = conn.execute("SELECT user_data_dir FROM profiles WHERE id=?", (pid,)).fetchone()
        raw_dir = row["user_data_dir"] if row else profile.get("user_data_dir")
        directory = config.stored_profile_directory(pid, raw_dir)

        urls = cfg["custom_urls"]
        for u in urls:
            cdp.navigate(directory, u, wait_until="domcontentloaded", timeout=20.0)
            if cfg["dwell_seconds"] > 0:
                time.sleep(min(cfg["dwell_seconds"], 10.0))
            for _ in range(cfg["scroll_rounds"]):
                cdp.scroll(directory, delta_y=520.0, humanize_input=True)
                time.sleep(0.25)

        if cfg["fill_selector"] and cfg["fill_text"]:
            cdp.fill(directory, selector=cfg["fill_selector"], text=cfg["fill_text"], humanize_input=True)
        if cfg["click_selector"]:
            cdp.click(directory, selector=cfg["click_selector"], humanize_input=True)
        if cfg["extract_selector"]:
            snap = cdp.snapshot(directory)
            extracted = str(snap.get("title") or snap.get("text") or "")[:180]
    finally:
        if perms["window_lifecycle"]:
            _apply_post_action(lease, cfg["post_action"], launched_temp)
    return extracted or f"已完成 {len(cfg['custom_urls'])} 个网址动作流"


def _run_ai_agent_on_profile(
    schedule: dict[str, Any],
    profile: dict[str, Any],
    cfg: dict[str, Any],
    perms: dict[str, bool],
    lease: memory_governor.WindowLease,
) -> str:
    from . import agent as side_agent

    prompt = cfg["agent_prompt"]
    if not prompt:
        raise ValueError("AI 智能体任务未填写指令内容")

    pid = profile["id"]
    was_running = profile.get("status") == "running"
    launched_temp = False

    if not was_running:
        if not perms["window_lifecycle"]:
            raise PermissionError("窗口未打开，且任务未开启「窗口自动唤醒与回收」权限")
        launcher.launch(pid, background=True, temporary_headless=cfg["headless_run"])
        launched_temp = True
        time.sleep(0.6)

    agent_mode = "auto" if perms["publish"] else ("confirm_publish" if perms["interact"] else "safe")
    perm_guard_note = ""
    if not perms["interact"]:
        perm_guard_note = "【定时任务权限约束：仅授予只读浏览权限，禁止点击修改页面状态或输入提交内容】\n"
    elif not perms["publish"]:
        perm_guard_note = "【定时任务权限约束：允许浏览与普通交互，高敏发布/提交动作需暂停待人工确认】\n"

    sess_id = f"sch_{schedule['id']}_{schedule['version']}_{pid}"
    last_err = ""
    reply_chunks: list[str] = []
    paused = False
    try:
        for chunk in side_agent.orchestrator.stream_user_turn(
            session_id=sess_id,
            user_message=f"{perm_guard_note}针对窗口「{profile['name']}」执行定时任务：{prompt}",
            mode=agent_mode,
            pinned_profile_ids=[pid],
        ):
            if not chunk.startswith("data: "):
                continue
            try:
                ev = json.loads(chunk[6:].strip())
            except Exception:  # noqa: BLE001
                continue
            if ev.get("type") == "error":
                last_err = str(ev.get("message") or "AI 执行失败")
            elif ev.get("type") in ("delta", "content_delta", "text"):
                txt = ev.get("content") or ev.get("text") or ""
                if txt:
                    reply_chunks.append(str(txt))
            elif ev.get("type") == "confirm_required" or ev.get("awaiting_confirm") is True:
                paused = True
        if last_err:
            raise RuntimeError(last_err)
    finally:
        # Keep window open if paused awaiting human publish approval
        if not paused and perms["window_lifecycle"]:
            _apply_post_action(lease, cfg["post_action"], launched_temp)

    if paused:
        return "已暂停等待高敏操作人工审批（可在右侧 AI 中控查看）"
    summary = "".join(reply_chunks).strip().replace("\n", " ")[:140]
    return summary or "AI 智能体已完成定时指令"


def _run_proxy_check_schedule(schedule: dict[str, Any]) -> dict[str, Any]:
    from . import proxy_checker

    with db.session() as conn:
        if schedule["target_type"] == "all":
            px_rows = conn.execute("SELECT * FROM proxies").fetchall()
        else:
            profs = resolve_profiles(schedule)
            pids = [p["id"] for p in profs]
            if not pids:
                px_rows = []
            else:
                ph = ",".join("?" for _ in pids)
                px_rows = conn.execute(
                    f"SELECT DISTINCT px.* FROM proxies px JOIN profiles p ON p.proxy_id = px.id WHERE p.id IN ({ph})",
                    pids,
                ).fetchall()

    ok, failed = 0, 0
    errors: list[str] = []
    for row in px_rows:
        try:
            checked = proxy_checker.check_and_save(dict(row))
            if checked.get("status") in ("ok", "slow"):
                ok += 1
            else:
                failed += 1
                errors.append(f"{row['name']}: {checked.get('error') or checked.get('status')}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append(f"{row['name']}: {exc}"[:140])
    return {"ok": ok, "failed": failed, "skipped": 0, "errors": errors[:5], "summary": f"检测代理 {ok + failed} 条"}


def _post_webhook_if_configured(schedule: dict[str, Any], cfg: dict[str, Any], result: dict[str, Any]) -> None:
    from . import webhooks

    url = (cfg.get("webhook_url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return
    if webhooks.is_im_bot_url(url):
        title = f"定时任务执行完毕 · {schedule.get('name') or schedule['id']}"
        summary = str(result.get("summary") or json.dumps(result, ensure_ascii=False)[:220])
        webhooks.send_webhook(url, title, summary, tag="Moltskin 定时任务", event="moltskin.schedule", extra=result)
        return
    try:
        httpx.post(
            url,
            json={
                "schedule_id": schedule["id"],
                "name": schedule.get("name"),
                "action": schedule.get("action"),
                "ran_at": db.now(),
                "result": result,
            },
            timeout=6.0,
        )
    except Exception:  # noqa: BLE001
        pass


BUSY_RETRY_ROUNDS = 2
BUSY_RETRY_DELAY_SECONDS = 3.0


def _execute_profile_in_schedule(
    schedule: dict[str, Any],
    profile: dict[str, Any],
    action: str,
    cfg: dict[str, Any],
    perms: dict[str, Any],
    warmup_urls: list[str],
) -> tuple[str, str]:
    """Execute one profile inside a schedule wave.

    Returns ``(status, detail)`` where status is one of ``"ok"``, ``"skipped"``,
    ``"busy"``, or ``"failed"``. Already-completed profiles are never re-attempted.
    """
    try:
        with memory_governor.WindowLease(profile["id"], f"schedule:{action}") as lease:
            # A preceding profile can take minutes. Refresh runtime state after acquiring the window.
            with db.session() as conn:
                fresh = conn.execute(
                    "SELECT id, name, status, headless, pinned_resident, user_data_dir FROM profiles WHERE id=?",
                    (profile["id"],),
                ).fetchone()
            if fresh is None:
                return "skipped", ""
            profile = dict(fresh)
            note = ""
            if action == "launch":
                if profile["status"] == "running":
                    return "skipped", ""
                launcher.launch(profile["id"], background=True)
            elif action == "stop":
                if profile["status"] != "running":
                    return "skipped", ""
                launcher.stop_profile(profile["id"])
            elif action == "hibernate":
                if profile["status"] != "running":
                    return "skipped", ""
                memory_governor.hibernate_profile(profile["id"], reason="scheduled_hibernate", force=True)
            elif action == "warmup":
                _warmup_scheduled_profile(profile, warmup_urls)
            elif action == "custom_flow":
                note = _run_custom_flow_on_profile(profile, cfg, perms, lease) or ""
            elif action == "ai_agent":
                note = _run_ai_agent_on_profile(schedule, profile, cfg, perms, lease) or ""
            else:
                with _PLUGIN_ACTIONS_LOCK:
                    plugin_handler = _PLUGIN_ACTIONS.get(action)
                if plugin_handler is not None:
                    note = plugin_handler(schedule, profile, cfg, perms, lease) or ""
                else:
                    return "skipped", ""
            return "ok", (f"{profile['name']}: {note}" if note else "")
    except memory_governor.ProfileBusy:
        return "busy", ""
    except Exception as exc:  # noqa: BLE001
        return "failed", f"{profile['name']}: {exc}"[:160]


def _execute_schedule(schedule: dict[str, Any]) -> dict[str, Any]:
    action = str(schedule["action"])
    cfg = schedule["task_config"]
    perms = schedule["permissions"]

    if action == "proxy_check":
        result = _run_proxy_check_schedule(schedule)
    else:
        profiles = resolve_profiles(schedule)
        preset_key = str(schedule.get("warmup_preset") or "social_global")
        if preset_key == "custom" and cfg["custom_urls"]:
            warmup_urls = list(cfg["custom_urls"])
        else:
            warmup_urls = list(
                bookmarks_warmup.WARMUP_PRESETS.get(preset_key, bookmarks_warmup.WARMUP_PRESETS["social_global"])
            )

        ok, failed, skipped = 0, 0, 0
        errors: list[str] = []
        notes: list[str] = []
        pending_busy: list[dict[str, Any]] = []

        for idx, profile in enumerate(profiles):
            if idx > 0 and cfg["stagger_seconds"] > 0 and action not in ("stop", "hibernate", "proxy_check"):
                time.sleep(min(cfg["stagger_seconds"], 30))
            status, detail = _execute_profile_in_schedule(schedule, profile, action, cfg, perms, warmup_urls)
            if status == "ok":
                ok += 1
                if detail:
                    notes.append(detail)
            elif status == "skipped":
                skipped += 1
            elif status == "busy":
                pending_busy.append(profile)
            else:
                failed += 1
                if detail:
                    errors.append(detail)

        # Retry transiently busy profiles after the rest of the wave completes without ever
        # re-running profiles that already succeeded or failed.
        retried_ok = 0
        for retry_round in range(BUSY_RETRY_ROUNDS):
            if not pending_busy:
                break
            # Sleep before retrying unless other profiles already ran between pass 1 and round 0.
            if retry_round > 0 or len(pending_busy) == len(profiles):
                time.sleep(BUSY_RETRY_DELAY_SECONDS)
            still_busy: list[dict[str, Any]] = []
            for profile in pending_busy:
                status, detail = _execute_profile_in_schedule(schedule, profile, action, cfg, perms, warmup_urls)
                if status == "ok":
                    ok += 1
                    retried_ok += 1
                    if detail:
                        notes.append(detail)
                elif status == "skipped":
                    skipped += 1
                elif status == "busy":
                    still_busy.append(profile)
                else:
                    failed += 1
                    if detail:
                        errors.append(detail)
            pending_busy = still_busy

        busy = len(pending_busy)
        skipped += busy
        result = {
            "ok": ok,
            "failed": failed,
            "skipped": skipped,
            "errors": errors[:5],
            "summary": notes[0] if notes else "",
        }
        if retried_ok:
            result["retried_busy_ok"] = retried_ok

        if busy:
            busy_names = [str(p.get("name") or p.get("id") or "") for p in pending_busy[:5]]
            name_hint = f"（{'、'.join(n for n in busy_names if n)}{' 等' if busy > 5 else ''}）" if any(busy_names) else ""
            result["busy"] = busy
            result["busy_profiles"] = [
                {"id": str(p.get("id") or ""), "name": str(p.get("name") or "")}
                for p in pending_busy[:20]
            ]
            result["summary"] = f"{busy} 个窗口仍被其他任务占用，重试后已跳过{name_hint}"
            if busy == len(profiles):
                result["reason"] = "profile_busy"
    return result


def load_schedule(row: Any) -> dict[str, Any]:
    schedule = dict(row)
    for field in ("weekdays", "target_ids"):
        schedule[field] = json.loads(schedule.get(field) or "[]")
    schedule["task_config"] = normalize_task_config(schedule.get("task_config"), schedule["action"])
    schedule["permissions"] = normalize_permissions(schedule.get("permissions"), schedule["action"])
    return schedule


def _claim_schedule(candidate: dict[str, Any], scheduled_only: bool) -> dict[str, Any]:
    """Read, verify and claim one revision before any browser or network action."""
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (candidate["id"],)).fetchone()
        if row is None or row["version"] != candidate["version"]:
            raise task_state.TaskConflict("定时任务已变更或删除，请刷新后重试")
        if row["run_owner"]:
            raise task_state.TaskConflict("定时任务正在执行中")
        schedule = load_schedule(row)
        if scheduled_only and not _due(schedule):
            raise task_state.TaskConflict("定时任务已暂停或未到执行时间")
        claimed = conn.execute(
            "UPDATE schedules SET run_owner=?, version=version+1 "
            "WHERE id=? AND version=? AND run_owner=0",
            (os.getpid(), schedule["id"], schedule["version"]),
        )
        if claimed.rowcount != 1:
            raise task_state.TaskConflict("定时任务领取失败")
        schedule["version"] += 1
    return schedule


def _finish_schedule(schedule: dict[str, Any], result: dict[str, Any], *, interrupted: bool = False) -> None:
    # An entirely busy wave must not consume a once-only schedule. Never repeat a partially executed wave.
    consumed = result.get("reason") != "profile_busy"
    disable = interrupted or (consumed and schedule["mode"] == "once")
    ts = db.now()
    with db.session() as conn:
        updated = conn.execute(
            "UPDATE schedules SET last_run_at=COALESCE(?,last_run_at), last_result=?, "
            "enabled=CASE WHEN ? THEN 0 ELSE enabled END, updated_at=?, run_owner=0, version=version+1 "
            "WHERE id=? AND version=? AND run_owner=?",
            (ts if consumed else None, json.dumps(result, ensure_ascii=False), disable, ts,
             schedule["id"], schedule["version"], os.getpid()),
        )
        if updated.rowcount != 1:
            raise task_state.TaskConflict("定时任务结果写入失败，请核对后再运行")


def run_schedule(schedule: dict[str, Any], *, scheduled_only: bool = False) -> dict[str, Any]:
    schedule = _claim_schedule(schedule, scheduled_only)
    try:
        result = _execute_schedule(schedule)
    except Exception:
        # Some actions may already have taken effect. Pause rather than re-running them.
        try:
            _finish_schedule(schedule, {"ok": 0, "failed": 1, "summary": "执行中断，请核对后再启用"}, interrupted=True)
        except Exception:
            _log.exception("Failed to record interrupted state for schedule %s", schedule["id"])
        raise
    try:
        _finish_schedule(schedule, result)
    except task_state.TaskConflict:
        raise
    except Exception:
        _log.exception("Failed to persist result for schedule %s; clearing run_owner", schedule["id"])
        try:
            with db.session() as conn:
                conn.execute(
                    "UPDATE schedules SET enabled=0, run_owner=0, version=version+1, updated_at=? "
                    "WHERE id=? AND version=? AND run_owner=?",
                    (db.now(), schedule["id"], schedule["version"], os.getpid()),
                )
        except Exception:
            _log.exception("Failed to clear run_owner for schedule %s", schedule["id"])
        raise
    try:
        db.log("schedule.run", schedule["id"], {"action": schedule["action"], **result})
        if result.get("reason") != "profile_busy":
            _post_webhook_if_configured(schedule, schedule["task_config"], result)
    except Exception:
        _log.exception("Failed to report the result of schedule %s", schedule["id"])
    return result


def _tick() -> None:
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM schedules WHERE enabled=1 AND run_owner=0 ORDER BY rowid").fetchall()
    for row in rows:
        try:
            schedule = load_schedule(row)
            if _due(schedule):
                run_schedule(schedule, scheduled_only=True)
        except task_state.TaskConflict:
            # Another run, pause, edit or deletion won after this tick read the queue.
            continue
        except Exception as exc:  # noqa: BLE001
            db.log("schedule.error", row["id"], {"error": str(exc)[:300]})


def loop(stop_event: threading.Event) -> None:
    stop_event.wait(5)
    while not stop_event.is_set():
        try:
            _tick()
        except Exception:  # noqa: BLE001
            pass
        stop_event.wait(CHECK_INTERVAL)


def next_run(schedule: dict[str, Any]) -> str | None:
    """算出下一次触发时间（供前端展示）。"""
    mode = str(schedule.get("mode") or "daily")
    cfg = normalize_task_config(schedule.get("task_config"), str(schedule.get("action") or "launch"))
    now = datetime.now().astimezone()

    if mode == "once":
        run_at = str(cfg.get("run_at") or "").strip()
        if not run_at or schedule.get("last_run_at"):
            return None
        try:
            dt = datetime.fromisoformat(run_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=now.tzinfo)
            return dt.isoformat()
        except ValueError:
            return None

    if mode == "interval":
        minutes = int(schedule.get("interval_minutes") or 0)
        if minutes <= 0:
            return None
        last = schedule.get("last_run_at") or schedule.get("created_at")
        base = now
        if last:
            try:
                base = datetime.fromisoformat(last)
                if base.tzinfo is None:
                    base = base.replace(tzinfo=now.tzinfo)
            except ValueError:
                base = now
        candidate = base + timedelta(minutes=minutes)
        if candidate <= now:
            return now.isoformat()
        return candidate.isoformat()

    weekdays = schedule.get("weekdays") or [1, 2, 3, 4, 5, 6, 7]
    if mode == "multi_time":
        slots = cfg.get("run_times") or [str(schedule.get("time_of_day") or "09:00")]
        parsed_slots: list[tuple[int, int]] = []
        for hm in slots:
            try:
                h, m = (int(p) for p in hm.split(":"))
                parsed_slots.append((h, m))
            except ValueError:
                continue
        parsed_slots.sort()
        if not parsed_slots:
            return None
        for offset in range(0, 8):
            day_dt = now + timedelta(days=offset)
            if day_dt.isoweekday() not in weekdays:
                continue
            for h, m in parsed_slots:
                cand = day_dt.replace(hour=h, minute=m, second=0, microsecond=0)
                if cand > now:
                    return cand.isoformat()
        return None

    try:
        hour, minute = (int(part) for part in str(schedule["time_of_day"]).split(":"))
    except (ValueError, AttributeError):
        return None
    jitter = int(cfg.get("jitter_minutes") or 0)
    for offset in range(0, 8):
        day_dt = now + timedelta(days=offset)
        if day_dt.isoweekday() not in weekdays:
            continue
        add_m = _daily_jitter_offset_minutes(str(schedule.get("id") or ""), day_dt.strftime("%Y-%m-%d"), jitter)
        candidate = day_dt.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(minutes=add_m)
        if candidate <= now:
            continue
        return candidate.isoformat()
    return None


def start(stop_event: threading.Event) -> threading.Thread:
    thread = threading.Thread(target=loop, args=(stop_event,), name="moltskin-scheduler", daemon=True)
    thread.start()
    return thread


__all__ = [
    "SCHEDULE_ACTIONS",
    "SCHEDULE_MODES",
    "default_permissions",
    "normalize_permissions",
    "normalize_task_config",
    "start",
    "run_schedule",
    "resolve_profiles",
    "next_run",
]
