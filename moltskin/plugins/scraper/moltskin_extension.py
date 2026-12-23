"""Moltskin Open-Core built-in plugin entry point for the Data Scraper & Site CLI Workbench."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from moltskin.services.core import scraper_ops
from moltskin.services.core.extensions_loader import MoltskinExtension

from . import router as plugin_router

_WEB_DIR = Path(__file__).resolve().parent / "web"

_AGENT_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "scraper_dashboard",
            "description": "获取数据采集工作台总览：已配置的网页采集任务、抓取记录统计、号池健康度与风控冷却状态。",
            "parameters": {
                "type": "object",
                "properties": {
                    "job_id": {
                        "type": "string",
                        "description": "可选，按单个采集任务 ID 筛选返回结果",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scraper_site_cli_directory",
            "description": "查询数据采集工作台内置的 14 平台采集接口市场（Site CLI）目录、接口数量与默认采集窗口配置。",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
)


def _tool_scraper_dashboard(args: dict[str, Any]) -> dict[str, Any]:
    job_id = str(args.get("job_id") or "").strip() or None
    dash = scraper_ops.get_scraper_dashboard(job_id=job_id)
    jobs = dash.get("jobs") or []
    records = dash.get("records") or []
    return {
        "summary": f"数据采集工作台共有 {len(jobs)} 个任务、{len(records)} 条采集记录",
        "data": dash,
    }


def _tool_scraper_site_cli_directory(args: dict[str, Any]) -> dict[str, Any]:
    directory = scraper_ops.get_site_cli_directory()
    platforms = directory.get("platforms") or []
    total_actions = sum(len(p.get("actions") or []) for p in platforms if isinstance(p, dict))
    return {
        "summary": f"采集接口市场已收录 {len(platforms)} 个平台、{total_actions} 个接口",
        "data": directory,
    }


def _register_mcp_tools(mcp: Any, request_fn: Callable[..., Any]) -> None:
    """Expose Data Scraper & Site CLI workbench tools to external MCP clients when the plugin is enabled."""

    @mcp.tool()
    def scraper_dashboard(job_id: str = "") -> dict[str, Any]:
        """Get Data Scraper workbench overview: scraping jobs, extracted records, pool health, and cooldown status."""
        params = {"job_id": job_id} if job_id else None
        return request_fn("GET", "/scraper-ops/dashboard", params=params)

    @mcp.tool()
    def scraper_site_cli_directory() -> dict[str, Any]:
        """List all platforms and structured extraction endpoints in Moltskin's Site CLI Acquisition Marketplace."""
        return request_fn("GET", "/scraper-ops/site-cli/directory")

    @mcp.tool()
    def scraper_run_site_cli(
        platform: str,
        action: str,
        query: str = "",
        limit: int = 8,
        profile_id: str = "",
    ) -> dict[str, Any]:
        """Execute a structured Site CLI extraction action on a target platform using an isolated browser profile."""
        body: dict[str, Any] = {
            "platform": platform,
            "action": action,
            "query": query,
            "limit": int(limit or 8),
        }
        if profile_id:
            body["profile_id"] = profile_id
        return request_fn("POST", "/scraper-ops/site-cli/run", json=body)


def register() -> MoltskinExtension:
    return MoltskinExtension(
        id="scraper",
        name="数据采集工作台",
        version="1.0.0",
        description=(
            "14 平台采集接口市场（Site CLI）、号池轮转与风控熔断、"
            "多小号结构化网页抓取与 CSV/JSONL/Markdown 导出"
        ),
        author="Moltskin",
        default_enabled=True,
        routers=(plugin_router.router,),
        api_prefixes=("/api/v1/scraper-ops",),
        web_dir=_WEB_DIR,
        scripts=("ws-scraper",),
        sidebar_partials=("partials/sidebar.html",),
        page_partials=("partials/page-hub.html", "partials/page-cli.html"),
        modal_partials=("partials/modals.html",),
        workspace_modes=(
            {
                "key": "scraper",
                "label": "数据采集",
                "sub": "多小号轮流抓取达人邮箱、客户联系方式与商品评价，抓完自动休眠省内存",
                "defaultPage": "scraper-hub",
                "pages": [
                    "scraper-windows",
                    "scraper-hub",
                    "scraper-cli",
                    "scraper-results",
                ],
                "special": True,
                "beta": False,
            },
        ),
        profile_modules=(
            {
                "key": "scraper",
                "label": "数据采集",
                "hint": "采集接口与网页数据采集",
            },
        ),
        mcp_register=_register_mcp_tools,
        agent_tools=_AGENT_TOOLS,
        agent_tool_handlers=(
            ("scraper_dashboard", _tool_scraper_dashboard),
            ("scraper_site_cli_directory", _tool_scraper_site_cli_directory),
        ),
    )
