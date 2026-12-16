"""Shared lightweight helpers and Pydantic models for modular APIRouters."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field

from ..core import config, cookies, db


def new_id(prefix: str) -> str:
    return f"{prefix}_{os.urandom(6).hex()}"


def get_profile_basic(profile_id: str) -> sqlite3.Row:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": "环境不存在"})
    return row


def checked_copy_source(row: sqlite3.Row) -> str:
    """Apply the same handoff guard used by backups and team publication."""
    base = config.stored_profile_directory(row["id"], row["user_data_dir"])
    with db.session() as conn:
        state = None
        if conn.execute("PRAGMA table_info(profile_sync_state)").fetchone():
            state = conn.execute("SELECT * FROM profile_sync_state WHERE profile_id=?", (row["id"],)).fetchone()
    try:
        cookies.check_snapshot_source(base, dict(state) if state else {})
    except cookies.CookieSnapshotError as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": str(exc)}) from exc
    return str(base)


class BatchRequest(BaseModel):
    action: str
    ids: list[str] = Field(min_length=1)
    group_id: str | None = None
    tags: list[str] | None = None
    delete_data: bool = True


class ScheduleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    action: str = "launch"
    mode: str = "daily"
    interval_minutes: int = 60
    warmup_preset: str = "social_global"
    time_of_day: str = "09:00"
    weekdays: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6, 7])
    target_type: str = "all"
    target_ids: list[str] = Field(default_factory=list)
    task_config: dict[str, Any] = Field(default_factory=dict)
    permissions: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class ScheduleUpdate(BaseModel):
    version: int | None = None
    name: str | None = None
    action: str | None = None
    mode: str | None = None
    interval_minutes: int | None = None
    warmup_preset: str | None = None
    time_of_day: str | None = None
    weekdays: list[int] | None = None
    target_type: str | None = None
    target_ids: list[str] | None = None
    task_config: dict[str, Any] | None = None
    permissions: dict[str, Any] | None = None
    enabled: bool | None = None
