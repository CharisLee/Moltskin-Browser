"""团队协作同步（S3 / WebDAV / 共享目录）、窗口占用锁与 .mskin 加密迁移包 API 路由。"""

from __future__ import annotations

import base64
import binascii
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..core import team_sync

router = APIRouter(tags=["team-sync"])


def _raise_sync(exc: team_sync.TeamSyncError) -> None:
    raise HTTPException(
        exc.status,
        detail={"code": exc.code, "message": exc.message, **exc.detail},
    ) from exc


class SyncConfigUpdate(BaseModel):
    enabled: bool | None = None
    provider: str | None = None
    member_name: str | None = None
    prefix: str | None = None
    s3_endpoint: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_path_style: bool | None = None
    webdav_url: str | None = None
    webdav_user: str | None = None
    webdav_password: str | None = None
    local_dir: str | None = None
    passphrase: str | None = None
    auto_lock_pull: bool | None = None
    auto_push_on_close: bool | None = None
    warn_cross_os: bool | None = None
    lease_ttl_sec: int | None = None
    clear_s3_secret_key: bool = False
    clear_webdav_password: bool = False
    clear_passphrase: bool = False


class InviteImportRequest(BaseModel):
    invite_code: str
    passphrase: str
    member_name: str = ""


class BundleExportRequest(BaseModel):
    passphrase: str
    include_state: bool = True


class ApprovedCrossOsItem(BaseModel):
    profile_id: str
    remote_rev: int = Field(ge=0)


class SyncActionOptions(BaseModel):
    force: bool = False
    allow_cross_os: bool = False
    approved_cross_os: list[ApprovedCrossOsItem] = Field(default_factory=list)


class PushOptions(BaseModel):
    force: bool = False
    expected_revision: int | None = Field(default=None, ge=0)


class UnlockOptions(BaseModel):
    force: bool = False
    expected_token: str | None = None


@router.get("/api/v1/sync/config")
def get_team_sync_config():
    """读取团队协作同步配置（密钥脱敏，仅返回已配置标志）。"""
    return {"data": team_sync.get_public_config()}


@router.put("/api/v1/sync/config")
def put_team_sync_config(payload: SyncConfigUpdate):
    """保存团队协作同步配置（云盘密钥与团队口令以 Fernet 加密存储）。"""
    try:
        return {"data": team_sync.save_config(payload.model_dump(exclude_unset=True))}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/test")
def test_team_sync_connection(payload: dict[str, Any] = Body(default_factory=dict)):
    """测试 S3 / WebDAV / 共享目录连通性与读写权限。"""
    try:
        return {"data": team_sync.test_storage_connection(payload)}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/invite/export")
def export_team_invite():
    """生成由团队口令端到端加密的团队连接邀请码（同事粘贴即接入）。"""
    try:
        return {"data": team_sync.export_invite_code()}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/invite/import")
def import_team_invite(payload: InviteImportRequest):
    """解析团队邀请码并自动配置本地团队同步。"""
    try:
        return {
            "data": team_sync.import_invite_code(
                payload.invite_code,
                payload.passphrase,
                payload.member_name,
            )
        }
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.get("/api/v1/sync/status")
def get_team_sync_status():
    """返回当前同步状态、云端窗口占用锁与本地同步版本记录。"""
    return {"data": team_sync.get_sync_status()}


@router.post("/api/v1/sync/now")
def run_team_sync_now(payload: SyncActionOptions = Body(default_factory=SyncActionOptions)):
    """执行一次团队双向同步（拉取云端新增/更新窗口，推送本地未同步窗口）。"""
    try:
        return {
            "data": team_sync.sync_all(
                allow_cross_os=bool(payload.allow_cross_os),
                approved_cross_os=[item.model_dump() for item in payload.approved_cross_os] or None,
            )
        }
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.get("/api/v1/sync/profiles/{profile_id}/revision")
def team_profile_revision(profile_id: str):
    """确认覆盖前读取远端版本号与提交人，不下载浏览器状态。"""
    try:
        return {"data": team_sync.remote_revision(profile_id)}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/profiles/{profile_id}/push")
def push_single_profile(profile_id: str, payload: PushOptions = Body(default_factory=PushOptions)):
    """将单个窗口（指纹 + 代理 + 凭证 + 便携 Cookie）加密推送到团队存储。"""
    try:
        return {"data": team_sync.push_profile(profile_id, force=payload.force, expected_revision=payload.expected_revision)}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/profiles/{profile_id}/pull")
def pull_single_profile(profile_id: str, payload: SyncActionOptions = Body(default_factory=SyncActionOptions)):
    """从团队存储拉取单个窗口的最新加密状态并还原到本地。"""
    try:
        return {"data": team_sync.pull_profile(profile_id, allow_cross_os=payload.allow_cross_os)}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/profiles/{profile_id}/unlock")
def unlock_single_profile(profile_id: str, payload: UnlockOptions = Body(default_factory=UnlockOptions)):
    """释放（或强制接管）指定窗口的团队占用锁。"""
    try:
        result = team_sync.release_lock(profile_id, force=payload.force, expected_token=payload.expected_token)
        if not result["released"] and payload.expected_token:
            raise team_sync.TeamSyncError("TEAM_LOCK_CHANGED", "此窗口的占用者已变更，请刷新后重新确认", 409)
        return {"data": result}
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)


@router.post("/api/v1/sync/profiles/{profile_id}/export-bundle")
def export_single_profile_bundle(profile_id: str, payload: BundleExportRequest):
    """将单个窗口导出为口令端到端加密的 .mskin 迁移包。"""
    try:
        blob, filename = team_sync.export_profile_bundle(
            profile_id,
            payload.passphrase,
            include_state=payload.include_state,
        )
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)
    fallback = filename if filename.isascii() else f"{profile_id}.mskin"
    return Response(
        content=blob,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"""attachment; filename="{fallback}"; filename*=UTF-8''{quote(filename)}""",
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/v1/sync/import-bundle")
async def import_single_profile_bundle(request: Request):
    """导入 .mskin 加密迁移包并还原窗口指纹、代理、账密与便携 Cookie。"""
    ctype = (request.headers.get("content-type") or "").lower()
    raw_bytes: bytes | None = None
    passphrase = ""
    mode = "new"
    allow_cross_os = False

    if "multipart/form-data" in ctype:
        form = await request.form()
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            raw_bytes = await upload.read(team_sync.MAX_BUNDLE_BYTES + 1)
        passphrase = str(form.get("passphrase") or "")
        mode = str(form.get("mode") or "new").strip() or "new"
        allow_cross_os = str(form.get("allow_cross_os") or "").strip().lower() in ("1", "true", "yes")
    else:
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(422, detail={"code": "INVALID_BODY", "message": "请求体必须为 JSON 对象"})
        b64 = str(body.get("file_base64") or "").strip()
        if b64:
            try:
                raw_bytes = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise HTTPException(422, detail={"code": "INVALID_BASE64", "message": "迁移包编码无效"}) from exc
        passphrase = str(body.get("passphrase") or "")
        mode = str(body.get("mode") or "new").strip() or "new"
        allow_cross_os = bool(body.get("allow_cross_os", False))

    if not raw_bytes:
        raise HTTPException(422, detail={"code": "EMPTY_BUNDLE", "message": "请选择要导入的 .mskin 迁移包文件"})

    try:
        return {
            "data": team_sync.import_profile_bundle(
                raw_bytes,
                passphrase,
                mode=mode,
                allow_cross_os=allow_cross_os,
            )
        }
    except team_sync.TeamSyncError as exc:
        _raise_sync(exc)
