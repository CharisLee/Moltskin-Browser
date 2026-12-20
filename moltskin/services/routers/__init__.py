"""Modular FastAPI APIRouter package extracted from ``moltskin.services.core.main``."""

from __future__ import annotations

from .agent_skills import router as agent_skills_router
from .backup_sync import router as backup_sync_router
from .bitbrowser_compat import router as bitbrowser_compat_router
from .cookies import router as cookies_router
from .extensions import router as extensions_router
from .groups import router as groups_router
from .jobs import router as jobs_router
from .kernels import router as kernels_router
from .memory_pool import router as memory_pool_router
from .page_control import router as page_control_router
from .proxies import router as proxies_router
from .schedules import router as schedules_router
from .sessions_logs import router as sessions_logs_router
from .side_agent import router as side_agent_router
from .social_suite import router as social_suite_router
from .system_settings import router as system_settings_router
from .table_import import router as table_import_router
from .team_sync import router as team_sync_router
from .vault import router as vault_router

ALL_ROUTERS = (
    system_settings_router,
    table_import_router,
    team_sync_router,
    bitbrowser_compat_router,
    groups_router,
    proxies_router,
    sessions_logs_router,
    cookies_router,
    page_control_router,
    social_suite_router,
    side_agent_router,
    vault_router,
    extensions_router,
    jobs_router,
    kernels_router,
    agent_skills_router,
    schedules_router,
    backup_sync_router,
    memory_pool_router,
)

__all__ = [
    "ALL_ROUTERS",
    "agent_skills_router",
    "backup_sync_router",
    "bitbrowser_compat_router",
    "cookies_router",
    "extensions_router",
    "groups_router",
    "jobs_router",
    "kernels_router",
    "memory_pool_router",
    "page_control_router",
    "proxies_router",
    "schedules_router",
    "sessions_logs_router",
    "side_agent_router",
    "social_suite_router",
    "system_settings_router",
    "table_import_router",
    "team_sync_router",
    "vault_router",
]
