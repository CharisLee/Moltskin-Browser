"""Moltskin Open-Core built-in plugin entry point for the Cross-Border E-Commerce Workbench."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from moltskin.services.core import ecommerce_ops
from moltskin.services.core.extensions_loader import MoltskinExtension

from . import router as plugin_router

_WEB_DIR = Path(__file__).resolve().parent / "web"

_AGENT_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "ecommerce_dashboard",
            "description": "获取跨境电商工作台总览：独立防关联店铺列表、代理 IP 隔离状态、风险告警与待巡店情况。",
            "parameters": {
                "type": "object",
                "properties": {
                    "platform": {
                        "type": "string",
                        "description": "按电商平台筛选（如 all / Amazon / TikTok Shop / Shopify / Shopee / Temu），默认 all",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ecommerce_preflight_store",
            "description": "对指定跨境店铺窗口执行开店前防关联与代理 IP 纯净度检测（检测出口 IP、住宅/机房属性、IP 冲突与时区对齐）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {
                        "type": "string",
                        "description": "目标店铺对应的浏览器窗口 profile_id",
                    },
                    "align_environment": {
                        "type": "boolean",
                        "description": "是否在检测后自动对齐语言与时区，默认 true",
                    },
                },
                "required": ["profile_id"],
            },
        },
    },
)


def _tool_ecommerce_dashboard(args: dict[str, Any]) -> dict[str, Any]:
    plat = str(args.get("platform") or "all").strip() or "all"
    dash = ecommerce_ops.get_ecommerce_dashboard(platform=plat)
    stores = dash.get("stores") or []
    return {
        "summary": f"跨境电商工作台共有 {len(stores)} 家店铺（筛选：{plat}）",
        "data": dash,
    }


def _tool_ecommerce_preflight_store(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args.get("profile_id") or "").strip()
    if not pid:
        raise ValueError("缺少 profile_id 参数")
    align = bool(args.get("align_environment", True))
    report = ecommerce_ops.run_store_preflight(pid, align_environment=align)
    verdict = report.get("verdict") or ("passed" if report.get("ok") else "warning")
    return {
        "summary": f"店铺 {pid} 开店前防关联检测完成：{verdict}",
        "data": report,
    }


def _register_mcp_tools(mcp: Any, request_fn: Callable[..., Any]) -> None:
    """Expose E-Commerce workbench tools to external MCP clients when the plugin is enabled."""

    @mcp.tool()
    def ecommerce_dashboard(platform: str = "all") -> dict[str, Any]:
        """Get Cross-Border E-Commerce workbench overview: isolated stores, IP guard status, and risk alerts."""
        return request_fn("GET", "/ecommerce-ops/dashboard", params={"platform": platform or "all"})

    @mcp.tool()
    def ecommerce_preflight_store(profile_id: str, align_environment: bool = True) -> dict[str, Any]:
        """Run pre-launch IP purity & anti-association preflight check for an E-Commerce store profile."""
        return request_fn(
            "POST",
            f"/ecommerce-ops/stores/{profile_id}/preflight",
            json={"align_environment": bool(align_environment)},
        )


def register() -> MoltskinExtension:
    return MoltskinExtension(
        id="ecommerce",
        name="跨境电商工作台",
        version="1.0.0",
        description=(
            "一店一固定代理 IP 防关联门禁、代理纯净度检测、老店 Cookie 免登录迁移、"
            "防跟卖盯防与跨境利润测算"
        ),
        author="Moltskin",
        default_enabled=True,
        routers=(plugin_router.router,),
        api_prefixes=("/api/v1/ecommerce-ops",),
        web_dir=_WEB_DIR,
        scripts=("ws-ecommerce",),
        sidebar_partials=("partials/sidebar.html",),
        page_partials=("partials/page.html",),
        modal_partials=("partials/modals.html",),
        workspace_modes=(
            {
                "key": "ecommerce",
                "label": "跨境电商",
                "sub": "一店一固定代理 IP、测试宽带/机房 IP 与老店 Cookie 免登录导入",
                "defaultPage": "ecommerce-hub",
                "pages": [
                    "ecommerce-hub",
                    "ecommerce-preflight",
                    "ecommerce-migration",
                    "ecommerce-listings",
                    "ecommerce-profit",
                    "ecommerce-voc",
                ],
                "special": True,
                "beta": False,
            },
        ),
        profile_modules=(
            {
                "key": "ecommerce",
                "label": "跨境电商",
                "hint": "店铺窗口、固定代理 IP",
            },
        ),
        mcp_register=_register_mcp_tools,
        agent_tools=_AGENT_TOOLS,
        agent_tool_handlers=(
            ("ecommerce_dashboard", _tool_ecommerce_dashboard),
            ("ecommerce_preflight_store", _tool_ecommerce_preflight_store),
        ),
    )
