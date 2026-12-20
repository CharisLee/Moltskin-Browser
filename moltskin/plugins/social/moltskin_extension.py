"""Moltskin Open-Core built-in plugin entry point for the Social Operations & Auto-Warmup Workbench."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from moltskin.services.core import db, social_ops
from moltskin.services.core.extensions_loader import MoltskinExtension

from . import router as plugin_router

_WEB_DIR = Path(__file__).resolve().parent / "web"

_AGENT_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "social_analytics_summary",
            "description": "获取社媒运营工作台账号健康度与数据概览（粉丝/互动/限流告警与各平台账号汇总）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "platform": {
                        "type": "string",
                        "description": "按社媒平台筛选（如 all / x / tiktok / instagram / xiaohongshu），默认 all",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "social_list_warmup_plans",
            "description": "查询当前社媒自动养号计划、已进行天数、信任分与内置/自定义 7/14 天养号剧本模版。",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
)


def _tool_social_analytics_summary(args: dict[str, Any]) -> dict[str, Any]:
    plat = str(args.get("platform") or "all").strip() or "all"
    dash = social_ops.get_analytics_dashboard(platform_filter=plat)
    accounts = dash.get("accounts") or []
    return {
        "summary": f"社媒运营工作台共有 {len(accounts)} 个统计账号（筛选：{plat}）",
        "data": dash,
    }


def _tool_social_list_warmup_plans(args: dict[str, Any]) -> dict[str, Any]:
    data = social_ops.list_warmup_plans()
    plans = data.get("plans") or []
    return {
        "summary": f"当前共有 {len(plans)} 个活跃社媒养号计划",
        "data": data,
    }


def _run_social_warmup_action(
    schedule: dict[str, Any],
    profile: dict[str, Any],
    cfg: dict[str, Any],
    perms: dict[str, bool],
    lease: Any,
) -> str:
    """Scheduler action handler for ``social_warmup`` registered while the social plugin is enabled."""
    tpl_key = cfg.get("warmup_template_key") or "tiktok_7d"
    with db.session() as conn:
        existing_plan = conn.execute(
            "SELECT id FROM social_warmup_plans WHERE profile_id = ?",
            (profile["id"],),
        ).fetchone()
    if existing_plan is None:
        enr = social_ops.enroll_warmup_plan(
            {"profile_ids": [profile["id"]], "template_key": tpl_key}
        )
        plan_id = enr["plans"][0]["id"]
    else:
        plan_id = str(existing_plan["id"])
    adv = social_ops.advance_warmup_day(plan_id, auto_launch_slice=True, window_lease=lease)
    return f"Day {adv['current_day']}/{adv['total_days']}"


def _register_mcp_tools(mcp: Any, request_fn: Callable[..., Any]) -> None:
    """Expose Social Ops workbench tools to external MCP clients when the plugin is enabled."""

    @mcp.tool()
    def social_analytics_summary(platform: str = "all") -> dict[str, Any]:
        """Get Social Operations analytics overview: account metrics, shadowban alerts, and platform health."""
        return request_fn("GET", "/social-ops/analytics", params={"platform": platform or "all"})

    @mcp.tool()
    def social_list_warmup_plans() -> dict[str, Any]:
        """List active 7/14-day social warmup plans, trust scores, and playbook templates."""
        return request_fn("GET", "/social-ops/warmup")


def register() -> MoltskinExtension:
    return MoltskinExtension(
        id="social",
        name="社媒运营工作台",
        version="1.0.0",
        description=(
            "社媒账号窗口集中管理、定时发帖日历（多窗口扇出 / 断路器 / 证据回执）、"
            "7/14 天阶梯自动养号与竞品询盘雷达"
        ),
        author="Moltskin",
        default_enabled=True,
        routers=(plugin_router.router,),
        # Deliberately excludes /api/v1/social-ops/media which stays in core for AI vision & general uploads.
        api_prefixes=(
            "/api/v1/social-ops/calendar",
            "/api/v1/social-ops/evidence",
            "/api/v1/social-ops/notifications",
            "/api/v1/social-ops/analytics",
            "/api/v1/social-ops/accounts",
            "/api/v1/social-ops/competitors",
            "/api/v1/social-ops/signals",
            "/api/v1/social-ops/warmup",
        ),
        web_dir=_WEB_DIR,
        scripts=("ws-social",),
        sidebar_partials=("partials/sidebar.html",),
        page_partials=("partials/page-social.html", "partials/page-accounts.html"),
        modal_partials=("partials/modals.html",),
        workspace_modes=(
            {
                "key": "social",
                "label": "社媒运营",
                "sub": "账号窗口、定时发帖日历与自动养号",
                "defaultPage": "social-accounts",
                "pages": [
                    "social-accounts",
                    "social-calendar",
                    "social-warmup",
                    "social-radar",
                ],
                "special": True,
                "beta": False,
            },
        ),
        profile_modules=(
            {
                "key": "social",
                "label": "社媒运营",
                "hint": "社媒账号窗口、发帖与养号",
            },
        ),
        mcp_register=_register_mcp_tools,
        agent_tools=_AGENT_TOOLS,
        agent_tool_handlers=(
            ("social_analytics_summary", _tool_social_analytics_summary),
            ("social_list_warmup_plans", _tool_social_list_warmup_plans),
        ),
        scheduler_actions=(
            ("social_warmup", _run_social_warmup_action),
        ),
    )
