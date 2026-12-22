"""环境分组与标签统计 API 路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..core import db
from ..core.schemas import GroupCreate, GroupUpdate
from .common import new_id

router = APIRouter(tags=["groups"])


@router.get("/api/v1/groups")
def list_groups():
    with db.session() as conn:
        rows = conn.execute(
            "SELECT g.*, COUNT(p.id) AS profile_count FROM groups g "
            "LEFT JOIN profiles p ON p.group_id = g.id "
            "GROUP BY g.id ORDER BY g.sort_order, g.created_at"
        ).fetchall()
    return {"data": [dict(row) for row in rows]}


@router.post("/api/v1/groups", status_code=201)
def create_group(payload: GroupCreate):
    group_id = new_id("grp")
    ts = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO groups(id, name, parent_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (group_id, payload.name, payload.parent_id, ts, ts),
        )
    db.log("group.create", group_id, {"name": payload.name})
    return {"data": {"id": group_id, "name": payload.name}}


@router.patch("/api/v1/groups/{group_id}")
def update_group(group_id: str, payload: GroupUpdate):
    fields = payload.model_dump(exclude_unset=True)
    if fields:
        fields["updated_at"] = db.now()
        assignments = ", ".join(f"{k}=?" for k in fields)
        with db.session() as conn:
            conn.execute(f"UPDATE groups SET {assignments} WHERE id=?", (*fields.values(), group_id))
    return {"data": {"id": group_id}}


@router.delete("/api/v1/groups/{group_id}")
def delete_group(group_id: str):
    with db.session() as conn:
        conn.execute("UPDATE profiles SET group_id=NULL WHERE group_id=?", (group_id,))
        conn.execute("DELETE FROM groups WHERE id=?", (group_id,))
    db.log("group.delete", group_id, {})
    return {"data": {"id": group_id, "deleted": True}}


@router.put("/api/v1/groups/{group_id}/members")
def set_group_members(group_id: str, payload: dict[str, Any]):
    raw_ids = payload.get("profile_ids")
    if not isinstance(raw_ids, list):
        raise HTTPException(422, detail={"code": "INVALID_PROFILE_IDS", "message": "profile_ids 须为数组"})
    clean_ids = list(dict.fromkeys(str(x).strip() for x in raw_ids if str(x).strip()))
    ts = db.now()
    with db.session() as conn:
        grp = conn.execute("SELECT id, name FROM groups WHERE id=?", (group_id,)).fetchone()
        if not grp:
            raise HTTPException(404, detail={"code": "GROUP_NOT_FOUND", "message": "分组不存在"})
        conn.execute(
            "UPDATE profiles SET group_id=NULL, updated_at=? WHERE group_id=?",
            (ts, group_id),
        )
        if clean_ids:
            placeholders = ",".join("?" for _ in clean_ids)
            conn.execute(
                f"UPDATE profiles SET group_id=?, updated_at=? WHERE id IN ({placeholders})",
                (group_id, ts, *clean_ids),
            )
        cnt = conn.execute("SELECT COUNT(*) AS c FROM profiles WHERE group_id=?", (group_id,)).fetchone()["c"]
    db.log("group.members", group_id, {"count": cnt})
    return {"data": {"id": group_id, "name": grp["name"], "profile_count": cnt}}


@router.get("/api/v1/tags")
def list_tags():
    """所有标签及使用次数，用于筛选项。"""
    from ..core import default_browser

    with db.session() as conn:
        rows = conn.execute(
            "SELECT value AS tag, COUNT(*) AS count FROM profiles, json_each(profiles.tags) "
            "WHERE profiles.id != ? GROUP BY value ORDER BY count DESC, value ASC",
            (default_browser.DEFAULT_BROWSER_ID,),
        ).fetchall()
    return {"data": [dict(row) for row in rows]}
