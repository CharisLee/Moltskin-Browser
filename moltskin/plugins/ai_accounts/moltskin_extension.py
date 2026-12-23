"""Moltskin Open-Core extension entry point for the AI Multi-Account & Quota Hub plugin."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from moltskin.services.core import db
from moltskin.services.core.extensions_loader import MoltskinExtension

from . import router as plugin_router
from . import store, sync_worker

_WEB_DIR = Path(__file__).resolve().parent / "web"


def _on_startup(_app: FastAPI) -> None:
    with db.session() as conn:
        store.ensure_tables(conn)
    sync_worker.start()


def _on_shutdown(_app: FastAPI) -> None:
    sync_worker.stop()


def register() -> MoltskinExtension:
    return MoltskinExtension(
        id="ai_accounts",
        name="AI 多账号与额度工作台",
        version="0.1.0",
        description=(
            "多平台 AI 账号物理隔离、实时额度监控与智能切号，支持贴合真窗 3ms 级秒切、"
            "内嵌投屏视口与 Cookie 有效期预警"
        ),
        author="Moltskin",
        default_enabled=True,
        routers=(plugin_router.router,),
        api_prefixes=("/api/v1/ext/ai-accounts",),
        on_startup=_on_startup,
        on_shutdown=_on_shutdown,
        web_dir=_WEB_DIR,
        stylesheets=("ai_accounts",),
        scripts=("ai_accounts",),
        svg_partials=("partials/sprites.html",),
        sidebar_partials=("partials/sidebar.html",),
        page_partials=("partials/page.html",),
        modal_partials=("partials/modals.html",),
        workspace_modes=(
            {
                "key": "ai_accounts",
                "label": "AI 叠号台",
                "sub": "多平台 AI 账号切号、实时额度监控、Cookie 有效期与内嵌隔离浏览器",
                "defaultPage": "ai-accounts",
                "pages": ["ai-accounts"],
                "special": True,
                "beta": False,
            },
        ),
        profile_modules=(
            {
                "key": "ai_accounts",
                "label": "AI 叠号台",
                "hint": "多平台 AI 账号切号与额度监控",
            },
        ),
    )
