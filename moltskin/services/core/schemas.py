"""Pydantic request & validation schemas shared across Moltskin API routers."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field

from moltskin._chromium import native as chromium_native

from . import config, workbench_location

# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------

Engine = Literal["chromium"]
FontPolicy = Literal["standard", "restricted"]
AccessPolicy = Literal["standard", "blocked"]
GeolocationPolicy = Literal["standard", "blocked", "auto", "custom"]
WebrtcPolicy = Literal["standard", "proxy", "disabled"]
StartupPage = Literal["default", "dashboard", "blank", "restore", "custom"]
PROFILE_FORMAT_VERSION = 17


class PlatformPreviewSettings(BaseModel):
    preview_platform: config.PreviewPlatform | Literal[""] = ""
    preview_architecture: config.PreviewArchitecture | Literal[""] = ""
    preview_platform_version: str = Field(default="", pattern=r"^(?:[0-9]{1,5}(?:\.[0-9]{1,5}){0,2})?$")


class ChromiumWindowSettings(PlatformPreviewSettings):
    media_capture: AccessPolicy = "standard"
    geolocation: GeolocationPolicy = "standard"
    geolocation_latitude: float | None = None
    geolocation_longitude: float | None = None
    geolocation_accuracy: float = 0.0
    webrtc_policy: WebrtcPolicy = "standard"
    hardware_reporting: Literal["standard", "limited"] = "standard"
    canvas_readback: AccessPolicy = "standard"
    webgl_debug_info: AccessPolicy = "standard"
    chromium_user_agent: Annotated[str, AfterValidator(config.validate_chromium_user_agent)] = ""
    chromium_version: str = Field(default="", pattern=rf"^(?:{chromium_native.VERSION_PATTERN})?$")
    chromium_js_heap_mb: int = Field(default=0, strict=True)
    chromium_mute_audio: bool = Field(default=False, strict=True)
    chromium_renderer_limit: int = Field(default=0, strict=True)
    chromium_hardware_concurrency: int = Field(default=0, strict=True)
    chromium_device_memory: int = Field(default=0, strict=True)
    browser_language: str = ""
    browser_timezone: str = ""
    browser_window_size: str = ""
    chromium_screen: str = ""
    chromium_platform: str = ""
    chromium_webgl: str = ""
    chromium_canvas_noise: bool = Field(default=False, strict=True)
    chromium_audio_noise: bool = Field(default=False, strict=True)


class ProfileCreate(ChromiumWindowSettings):
    engine: Engine = "chromium"
    local_fonts: FontPolicy = "standard"
    startup_page: StartupPage = "default"
    startup_urls: Annotated[list[str], AfterValidator(config.validate_startup_urls)] = Field(default_factory=list)
    block_images: bool = False
    social_platform: str = Field(default="", max_length=160)
    social_platforms: list[str] | None = None
    account_username: str = Field(default="", max_length=160)
    account_password: str = Field(default="", max_length=512)
    totp_secret: str = Field(default="", max_length=512)
    email_profile_id: str | None = Field(default=None, max_length=80)
    sms_phone: str = Field(default="", max_length=40)
    badge_text: str = Field(default="", max_length=24)
    badge_color: str = Field(default="", max_length=16)
    external_id: str = Field(default="", max_length=128)
    platform_credentials: list[dict[str, Any]] | None = None
    name: str = Field(min_length=1, max_length=120)
    group_id: str | None = None
    module: str = Field(default="", max_length=64)
    modules: list[str] | None = None
    proxy_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    remark: str = ""
    os: str = "native"
    headless: bool = False
    fingerprint: dict[str, Any] = Field(default_factory=dict)


class ProfileUpdate(ChromiumWindowSettings):
    engine: Engine | None = None
    local_fonts: FontPolicy | None = None
    startup_page: StartupPage = "default"
    startup_urls: Annotated[list[str], AfterValidator(config.validate_startup_urls)] | None = None
    block_images: bool = False
    social_platform: str | None = Field(default=None, max_length=160)
    social_platforms: list[str] | None = None
    account_username: str | None = Field(default=None, max_length=160)
    account_password: str | None = Field(default=None, max_length=512)
    totp_secret: str | None = Field(default=None, max_length=512)
    email_profile_id: str | None = Field(default=None, max_length=80)
    sms_phone: str | None = Field(default=None, max_length=40)
    badge_text: str | None = Field(default=None, max_length=24)
    badge_color: str | None = Field(default=None, max_length=16)
    external_id: str | None = Field(default=None, max_length=128)
    platform_credentials: list[dict[str, Any]] | None = None
    name: str | None = None
    group_id: str | None = None
    module: str | None = Field(default=None, max_length=64)
    modules: list[str] | None = None
    proxy_id: str | None = None
    tags: list[str] | None = None
    remark: str | None = None
    os: str | None = None
    headless: bool | None = None
    fingerprint: dict[str, Any] | None = None


class NewProfile(ProfileCreate):
    preset_draft_id: UUID | None = None
    preset_selection_id: UUID | None = None


class PresetPreviewRequest(BaseModel):
    os: Literal["auto", "mobile", "windows", "macos", "linux", "android", "ios"] = "auto"
    draft_id: UUID
    chromium_version: str = Field(default="", pattern=rf"^(?:{chromium_native.VERSION_PATTERN})?$")


class ChromiumPresetRequest(BaseModel):
    os_family: Literal["auto", "mobile", "macos", "windows", "linux", "android", "ios"] = "auto"
    chromium_version: str = Field(default="", pattern=rf"^(?:{chromium_native.VERSION_PATTERN})?$")
    seed: int | None = None
    proxy_id: str | None = None
    exclude_signatures: list[str] = Field(default_factory=list, max_length=5000)
    avoid_existing: bool = True
    min_window_size: str = ""


class DuplicateProfileRequest(BaseModel):
    randomize_hardware: bool = False
    os_family: Literal["auto", "mobile", "macos", "windows", "linux", "android", "ios"] | None = None


class ProxyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    protocol: str = "http"
    host: str = Field(min_length=1)
    port: int = Field(gt=0, lt=65536)
    username: str | None = None
    password: str | None = None


class ProxyUpdate(BaseModel):
    name: str | None = None
    protocol: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    parent_id: str | None = None


class GroupUpdate(BaseModel):
    name: str | None = None
    parent_id: str | None = None


class JobBatchRequest(BaseModel):
    action: str
    ids: list[str] = Field(min_length=1)
    group_id: str | None = None
    tags: list[str] | None = None
    delete_data: bool = True


class BatchRequest(JobBatchRequest):
    module: str | None = None
    modules: list[str] | None = None


class ProfileReorderRequest(BaseModel):
    ids: list[str] = Field(min_length=1)


class ProfileMoveRequest(BaseModel):
    position: int = Field(ge=1)


class ImportedProxy(BaseModel):
    name: str | None = None
    protocol: Literal["http", "https", "socks5"] = "http"
    host: str = Field(min_length=1)
    port: int = Field(gt=0, lt=65536)
    username: str | None = None
    password: str | None = Field(default=None, exclude=True, repr=False)


class ImportedProfile(ProfileCreate):
    group: str | None = None
    proxy: ImportedProxy | None = None




class WorkbenchLocationRequest(BaseModel):
    model_config = {"extra": "forbid"}
    ip: Annotated[str, Field(max_length=45), AfterValidator(workbench_location.public_address)]


class PlatformPreviewRequest(PlatformPreviewSettings):
    model_config = {"extra": "forbid"}
    chromium_version: str = Field(default="", pattern=rf"^(?:{chromium_native.VERSION_PATTERN})?$")


class TrashBatchRequest(BaseModel):
    ids: list[str] | None = None
