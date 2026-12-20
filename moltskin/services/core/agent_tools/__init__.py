"""Modular Agent tool execution package (confirmation gates, scrape helpers & domain dispatchers)."""

from __future__ import annotations

from typing import Any, Callable

from ..agent_providers import AgentError
from .common import (
    _ALLOWED_NAV_SCHEMES,
    _PII_PATTERNS,
    _PUBLISH_HINT_RE,
    _capture_preview_jpeg,
    _extract_target_profile_ids,
    _hook,
    _is_cloud_llm_active,
    _running_profile_dir,
    _validate_agent_navigation_url,
    is_local_llm_url,
    redact_pii_for_cloud_llm,
    redact_pii_text,
)
from .gates import (
    _apply_autofill_overrides,
    _apply_draft_overrides,
    _extract_editable_drafts,
    _filter_calls_by_selected_profiles,
    _is_high_impact_or_publish,
    _needs_confirmation,
    _summarize_gate_chip,
    describe_tool_call,
)
from .ops_tools import HANDLERS as _OPS_HANDLERS
from .page_tools import HANDLERS as _PAGE_HANDLERS
from .profiles_tools import HANDLERS as _PROFILE_HANDLERS
from .scrape import (
    DEFAULT_SCRAPE_WINDOW_NAME,
    SETTING_SCRAPE_WINDOW,
    HANDLERS as _SCRAPE_HANDLERS,
    _find_scrape_window,
    _scrape_allowed_window,
    _scrape_gate_cards,
    _scrape_needs_window_choice,
    _scrape_result,
    _scrape_window_all,
    _scrape_window_candidates,
    _tool_run_scrape,
    _tool_search_scrape_endpoints,
)

TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    **_PROFILE_HANDLERS,
    **_PAGE_HANDLERS,
    **_SCRAPE_HANDLERS,
    **_OPS_HANDLERS,
}


def execute_agent_tool(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute one agent tool via the core registry or active plugin tool handlers."""
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        from .. import extensions_loader

        handler = extensions_loader.resolve_agent_tool_handler(tool_name)
    if handler is None:
        raise AgentError(f"未知的工具调用：{tool_name}")
    return handler(args)


__all__ = [
    "DEFAULT_SCRAPE_WINDOW_NAME",
    "SETTING_SCRAPE_WINDOW",
    "TOOL_HANDLERS",
    "_ALLOWED_NAV_SCHEMES",
    "_PII_PATTERNS",
    "_PUBLISH_HINT_RE",
    "_apply_autofill_overrides",
    "_apply_draft_overrides",
    "_capture_preview_jpeg",
    "_extract_editable_drafts",
    "_extract_target_profile_ids",
    "_filter_calls_by_selected_profiles",
    "_find_scrape_window",
    "_hook",
    "_is_cloud_llm_active",
    "_is_high_impact_or_publish",
    "_needs_confirmation",
    "_running_profile_dir",
    "_scrape_allowed_window",
    "_scrape_gate_cards",
    "_scrape_needs_window_choice",
    "_scrape_result",
    "_scrape_window_all",
    "_scrape_window_candidates",
    "_summarize_gate_chip",
    "_tool_run_scrape",
    "_tool_search_scrape_endpoints",
    "_validate_agent_navigation_url",
    "describe_tool_call",
    "execute_agent_tool",
    "is_local_llm_url",
    "redact_pii_for_cloud_llm",
    "redact_pii_text",
]
