"""Moltskin Open-Core built-in plugin entry point for the AI Web Anti-Ban Workbench."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from moltskin.services.core import ai_web_ops
from moltskin.services.core.extensions_loader import MoltskinExtension

from . import router as plugin_router

_WEB_DIR = Path(__file__).resolve().parent / "web"

_AGENT_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "ai_web_dashboard",
            "description": "获取 AI 网页防封工作台总览：Claude / ChatGPT / Gemini 等防封稳态窗口、代理 IP 锁定与风险等级分布。",
            "parameters": {
                "type": "object",
                "properties": {
                    "platform": {
                        "type": "string",
                        "description": "按 AI 平台筛选（如 all / claude / chatgpt / gemini / grok / deepseek），默认 all",
                    },
                    "grade": {
                        "type": "string",
                        "description": "按稳态等级筛选（all / healthy / warn / at_risk），默认 all",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ai_web_check_window",
            "description": "对指定 AI 网页窗口执行五项防封防降智环境体检（出口 IP 纯净度、IP 漂移锁、指纹一致性、WebRTC/时区对齐）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "profile_id": {
                        "type": "string",
                        "description": "目标 AI 网页窗口的 profile_id",
                    },
                },
                "required": ["profile_id"],
            },
        },
    },
)


def _tool_ai_web_dashboard(args: dict[str, Any]) -> dict[str, Any]:
    plat = str(args.get("platform") or "all").strip() or "all"
    grade = str(args.get("grade") or "all").strip() or "all"
    dash = ai_web_ops.list_dashboard(platform=plat, grade_filter=grade)
    windows = dash.get("windows") or []
    return {
        "summary": f"AI 网页防封工作台共有 {len(windows)} 个窗口（平台：{plat}，等级：{grade}）",
        "data": dash,
    }


def _tool_ai_web_check_window(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args.get("profile_id") or "").strip()
    if not pid:
        raise ValueError("缺少 profile_id 参数")
    report = ai_web_ops.check_ai_window(pid)
    verdict = report.get("verdict") or report.get("grade") or "checked"
    return {
        "summary": f"AI 窗口 {pid} 五项防封体检完成：{verdict}",
        "data": report,
    }


def _register_mcp_tools(mcp: Any, request_fn: Callable[..., Any]) -> None:
    """Expose AI Web workbench tools to external MCP clients when the plugin is enabled."""

    @mcp.tool()
    def ai_web_dashboard(platform: str = "all", grade: str = "all") -> dict[str, Any]:
        """Get AI Web anti-ban workbench overview: guarded windows, IP drift locks, and health grades."""
        return request_fn("GET", "/ai-web", params={"platform": platform or "all", "grade": grade or "all"})

    @mcp.tool()
    def ai_web_check_window(profile_id: str) -> dict[str, Any]:
        """Run the 5-gate anti-ban and anti-downgrade environment check on an AI Web window."""
        return request_fn("POST", f"/ai-web/{profile_id}/check", json={})


def register() -> MoltskinExtension:
    return MoltskinExtension(
        id="ai_web",
        name="AI 网页防封工作台",
        version="1.0.0",
        description=(
            "Claude / ChatGPT / Gemini / Grok 纯净真机防封稳定窗口、"
            "出口 IP 防跳锁、五项防降智体检与跨机加密环境迁移"
        ),
        author="Moltskin",
        default_enabled=True,
        routers=(plugin_router.router,),
        api_prefixes=("/api/v1/ai-web",),
        web_dir=_WEB_DIR,
        scripts=("ws-ai-web",),
        sidebar_partials=("partials/sidebar.html",),
        page_partials=("partials/page.html",),
        modal_partials=("partials/modals.html",),
        workspace_modes=(
            {
                "key": "ai_web",
                "label": "AI 网页",
                "sub": "Claude / ChatGPT / Gemini 防封防降智稳定环境",
                "defaultPage": "ai-web-hub",
                "pages": ["ai-web-hub"],
                "special": True,
                "beta": False,
            },
        ),
        profile_modules=(
            {
                "key": "ai_web",
                "label": "AI 网页",
                "hint": "Claude / ChatGPT / Gemini 稳定窗口",
            },
        ),
        mcp_register=_register_mcp_tools,
        agent_tools=_AGENT_TOOLS,
        agent_tool_handlers=(
            ("ai_web_dashboard", _tool_ai_web_dashboard),
            ("ai_web_check_window", _tool_ai_web_check_window),
        ),
    )
