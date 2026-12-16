"""定时任务与自动化调度 API 路由。"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException

from ..core import bookmarks_warmup, config, db, scheduler, task_state
from .common import ScheduleCreate, ScheduleUpdate, new_id

router = APIRouter(tags=["schedules"])


def _serialize_schedule(row: sqlite3.Row) -> dict[str, Any]:
    data = scheduler.load_schedule(row)
    data["running"] = bool(data.pop("run_owner", 0))
    data.setdefault("mode", "daily")
    data.setdefault("interval_minutes", 60)
    data["warmup_preset"] = data.get("warmup_preset") or "social_global"
    data["enabled"] = bool(data["enabled"])
    try:
        data["last_result"] = json.loads(data["last_result"]) if data.get("last_result") else None
    except json.JSONDecodeError:
        data["last_result"] = None
    data["next_run_at"] = scheduler.next_run(data) if data["enabled"] else None
    return data


def _validate_schedule(fields: dict[str, Any]) -> None:
    act = fields.get("action")
    if act is not None and act not in scheduler.SCHEDULE_ACTIONS:
        raise HTTPException(
            422,
            detail={"code": "INVALID_ACTION", "message": f"不支持的任务动作：{act}"},
        )
    if "warmup_preset" in fields and fields["warmup_preset"] not in (*bookmarks_warmup.WARMUP_PRESETS.keys(), "custom"):
        raise HTTPException(422, detail={"code": "INVALID_WARMUP_PRESET", "message": "无效的养号预设"})
    if "time_of_day" in fields:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(fields["time_of_day"])):
            raise HTTPException(422, detail={"code": "INVALID_TIME", "message": "时间格式应为 HH:MM"})
    if "target_type" in fields and fields["target_type"] not in ("all", "group", "ids"):
        raise HTTPException(422, detail={"code": "INVALID_TARGET", "message": "目标类型无效"})
    if "mode" in fields and fields["mode"] not in scheduler.SCHEDULE_MODES:
        raise HTTPException(422, detail={"code": "INVALID_MODE", "message": "触发方式无效"})
    if "interval_minutes" in fields:
        try:
            minutes = int(fields["interval_minutes"])
        except (TypeError, ValueError):
            raise HTTPException(422, detail={"code": "INVALID_INTERVAL", "message": "间隔必须是数字"})
        if not 1 <= minutes <= 1440:
            raise HTTPException(422, detail={"code": "INVALID_INTERVAL", "message": "间隔范围 1–1440 分钟"})

    cfg = fields.get("task_config")
    if isinstance(cfg, dict):
        if cfg.get("custom_urls"):
            raw_u = cfg["custom_urls"]
            u_list = (
                [x.strip() for x in raw_u.replace(",", "\n").splitlines() if x.strip()]
                if isinstance(raw_u, str)
                else [str(x).strip() for x in raw_u if str(x).strip()]
            )
            try:
                config.validate_startup_urls(u_list[:10])
            except ValueError as exc:
                raise HTTPException(422, detail={"code": "INVALID_CUSTOM_URLS", "message": str(exc)}) from exc
        if cfg.get("run_times"):
            rt_raw = cfg["run_times"]
            rt_list = (
                [t.strip() for t in rt_raw.replace("，", ",").split(",") if t.strip()]
                if isinstance(rt_raw, str)
                else [str(t).strip() for t in rt_raw if str(t).strip()]
            )
            for hm in rt_list:
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", hm):
                    raise HTTPException(422, detail={"code": "INVALID_RUN_TIMES", "message": f"多时段格式错误：{hm}（应为 HH:MM）"})
        if act == "ai_agent" and not str(cfg.get("agent_prompt") or "").strip():
            raise HTTPException(422, detail={"code": "MISSING_AGENT_PROMPT", "message": "请填写 AI 智能体定时指令内容"})
        if act == "custom_flow":
            raw_u = cfg.get("custom_urls") or []
            has_u = bool(raw_u.strip()) if isinstance(raw_u, str) else bool(len(raw_u))
            if not has_u:
                raise HTTPException(422, detail={"code": "MISSING_CUSTOM_URLS", "message": "请至少填写 1 个目标网址"})
    elif act in ("ai_agent", "custom_flow"):
        raise HTTPException(422, detail={"code": "MISSING_TASK_CONFIG", "message": "请完善定制任务参数"})


@router.get("/api/v1/schedules")
def list_schedules():
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM schedules ORDER BY time_of_day, created_at").fetchall()
    return {"data": [_serialize_schedule(row) for row in rows]}


@router.post("/api/v1/schedules", status_code=201)
def create_schedule(payload: ScheduleCreate):
    fields = payload.model_dump()
    _validate_schedule(fields)
    schedule_id = new_id("sch")
    ts = db.now()
    act = fields["action"]
    norm_cfg = scheduler.normalize_task_config(fields.get("task_config"), act)
    norm_perms = scheduler.normalize_permissions(fields.get("permissions"), act)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO schedules(id, name, action, mode, interval_minutes, warmup_preset, time_of_day, weekdays, "
            "target_type, target_ids, task_config, permissions, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                schedule_id,
                fields["name"],
                act,
                fields.get("mode", "daily"),
                int(fields.get("interval_minutes", 60)),
                fields.get("warmup_preset") or "social_global",
                fields["time_of_day"],
                json.dumps(sorted(set(fields["weekdays"] or [1, 2, 3, 4, 5, 6, 7]))),
                fields["target_type"],
                json.dumps(fields["target_ids"] or []),
                json.dumps(norm_cfg, ensure_ascii=False),
                json.dumps(norm_perms, ensure_ascii=False),
                1 if fields["enabled"] else 0,
                ts,
                ts,
            ),
        )
    db.log("schedule.create", schedule_id, {"name": fields["name"], "action": act})
    with db.session() as conn:
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
    return {"data": _serialize_schedule(row)}


@router.patch("/api/v1/schedules/{schedule_id}")
def update_schedule(schedule_id: str, payload: ScheduleUpdate):
    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    version = fields.pop("version", None)
    _validate_schedule(fields)
    if not fields:
        raise HTTPException(422, detail={"code": "EMPTY_PAYLOAD", "message": "没有要更新的字段"})
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
        if cur is None:
            raise HTTPException(404, detail={"code": "SCHEDULE_NOT_FOUND", "message": "定时任务不存在"})
        if cur["run_owner"] or (version is not None and cur["version"] != version):
            raise task_state.TaskConflict("定时任务正在执行或已发生变化，请刷新后重试")
        eff_action = str(fields.get("action") or cur["action"])
        if "weekdays" in fields:
            fields["weekdays"] = json.dumps(sorted(set(fields["weekdays"])))
        if "target_ids" in fields:
            fields["target_ids"] = json.dumps(fields["target_ids"])
        if "task_config" in fields:
            fields["task_config"] = json.dumps(
                scheduler.normalize_task_config(fields["task_config"], eff_action),
                ensure_ascii=False,
            )
        if "permissions" in fields:
            fields["permissions"] = json.dumps(
                scheduler.normalize_permissions(fields["permissions"], eff_action),
                ensure_ascii=False,
            )
        if "enabled" in fields:
            fields["enabled"] = 1 if fields["enabled"] else 0
        fields["updated_at"] = db.now()
        assignments = ", ".join(f"{key}=?" for key in fields)
        updated = conn.execute(
            f"UPDATE schedules SET {assignments}, version=version+1 WHERE id=?", (*fields.values(), schedule_id)
        )
        if updated.rowcount != 1:
            raise task_state.TaskConflict("定时任务更新失败，请刷新后重试")
        row = conn.execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
    return {"data": _serialize_schedule(row)}


@router.delete("/api/v1/schedules/{schedule_id}")
def delete_schedule(schedule_id: str, version: int | None = None):
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("SELECT run_owner, version FROM schedules WHERE id=?", (schedule_id,)).fetchone()
        if cur is None:
            raise HTTPException(404, detail={"code": "SCHEDULE_NOT_FOUND", "message": "定时任务不存在"})
        if cur["run_owner"] or (version is not None and cur["version"] != version):
            raise task_state.TaskConflict("定时任务正在执行或已发生变化，请刷新后重试")
        conn.execute("DELETE FROM schedules WHERE id=?", (schedule_id,))
    db.log("schedule.delete", schedule_id, {})
    return {"data": {"id": schedule_id, "deleted": True}}


@router.post("/api/v1/schedules/{schedule_id}/run")
def run_schedule_now(schedule_id: str, version: int | None = None):
    with db.session() as conn:
        row = conn.execute("SELECT version FROM schedules WHERE id=?", (schedule_id,)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "SCHEDULE_NOT_FOUND", "message": "定时任务不存在"})
    result = scheduler.run_schedule({"id": schedule_id, "version": row["version"] if version is None else version})
    return {"data": result}
