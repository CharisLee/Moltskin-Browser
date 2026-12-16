"""Agent confirmation gates, human-readable tool descriptions, and draft/autofill overrides."""

from __future__ import annotations

import json
import re
import threading
from typing import Any

from .. import db
from ..agent_memory import _profile_brief, _strip_dir
from ..agent_tools_schema import _MAX_SNAPSHOT_WINDOWS, READ_ONLY_TOOLS
from ..secret_store import encrypt
from .common import _PUBLISH_HINT_RE, _extract_target_profile_ids, _hook

def _is_high_impact_or_publish(tool_name: str, args: dict[str, Any]) -> bool:
    if tool_name in ("assign_profile_proxy", "stop_profile"):
        return True
    if tool_name == "autofill_login" and bool(args.get("submit")):
        return True
    if tool_name == "press_key" and (
        bool(args.get("is_submit")) or str(args.get("key") or "").lower() == "enter"
    ):
        return True
    if tool_name == "click_element":
        if str(args.get("purpose") or "") == "publish_or_submit":
            return True
        sel = str(args.get("selector") or "")
        if _PUBLISH_HINT_RE.search(sel):
            return True
        from ..cdp_common import lookup_snapshot_ref_hint

        hint = lookup_snapshot_ref_hint(sel)
        if hint and _PUBLISH_HINT_RE.search(hint):
            return True
    if tool_name == "run_browser_steps" and isinstance(args.get("steps"), list):
        for st in args["steps"]:
            if not isinstance(st, dict):
                continue
            act = str(st.get("action") or "").lower()
            if str(st.get("purpose") or "") == "publish_or_submit":
                return True
            if act == "fill" and bool(st.get("submit")):
                return True
            if act == "press" and str(st.get("key") or "").lower() == "enter":
                return True
            if act == "click":
                tgt = str(st.get("target") or st.get("selector") or "")
                if tgt and _PUBLISH_HINT_RE.search(tgt):
                    return True
                from ..cdp_common import lookup_snapshot_ref_hint

                hint = lookup_snapshot_ref_hint(tgt)
                if hint and _PUBLISH_HINT_RE.search(hint):
                    return True
    if tool_name == "batch_dispatch_windows" and isinstance(args.get("tasks"), list):
        for t in args["tasks"]:
            if not isinstance(t, dict):
                continue
            if str(t.get("purpose") or "") == "publish_or_submit":
                return True
            csel = str(t.get("click_selector") or "")
            if csel and _PUBLISH_HINT_RE.search(csel):
                return True
    return False


def _summarize_gate_chip(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "click_element":
        sel = str(args.get("selector") or "").strip()
        short_sel = sel[:22] + ("…" if len(sel) > 22 else "")
        if _is_high_impact_or_publish(tool_name, args):
            return f"点击发布 · {short_sel}" if short_sel else "点击发布提交"
        return f"拟人点击 · {short_sel}" if short_sel else "拟人点击元素"
    if tool_name == "type_text_human":
        txt = str(args.get("text") or "").strip()
        return f"拟人输入 ({len(txt)} 字)"
    if tool_name == "navigate_page":
        u = str(args.get("url") or "").strip()
        host = re.sub(r"^https?://", "", u).split("/")[0][:24]
        return f"访问 {host}" if host else "打开网页"
    if tool_name == "launch_profile":
        return "后台启动窗口"
    if tool_name == "batch_launch_profiles":
        return "批量后台启动"
    if tool_name == "batch_dispatch_windows":
        return "多窗口并发编排"
    if tool_name == "press_key":
        return f"按键 · {args.get('key') or 'Enter'}"
    if tool_name == "scroll_page":
        dy = int(float(args.get("delta_y") or 520))
        return f"{'向下' if dy >= 0 else '向上'}滚动 {abs(dy)}px"
    if tool_name == "autofill_login":
        return "拟人填入账密 / 2FA"
    if tool_name == "assign_profile_proxy":
        return "变更窗口代理"
    if tool_name == "stop_profile":
        return "关闭窗口环境"
    if tool_name == "warmup_profile":
        return "Cookie 预热养号"
    if tool_name == "run_browser_steps":
        steps = args.get("steps") if isinstance(args.get("steps"), list) else []
        return f"网页动作（{len(steps)} 步）" if steps else "执行网页动作"
    if tool_name == "schedule_calendar_post":
        return "写入发帖排期"
    if tool_name == "manage_calendar_post":
        return "调整发帖排期"
    if tool_name == "create_recurring_schedule":
        return "创建定时任务"
    if tool_name == "read_verification_code":
        return "读取验证码"
    if tool_name == "get_profile_totp":
        return "生成 2FA 动态码"
    return "执行窗口操作"


def describe_tool_call(tool_name: str, args: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
    """Return `(step_title, step_detail, primary_profile_brief)`."""
    pids = _extract_target_profile_ids(tool_name, args)
    prof = _hook("_profile_brief", _profile_brief)(pids[0]) if pids else None
    p_tag = f"#{prof['seq']} {prof['name']}" if prof else (pids[0] if pids else "")

    if tool_name == "list_profiles":
        q = args.get("query") or args.get("platform") or "全部"
        return ("检索浏览器环境列表", f"筛选条件：{q}", None)
    if tool_name == "ask_account_choice":
        return ("请求用户选择目标账号窗口", str(args.get("question") or ""), prof)
    if tool_name == "load_skill":
        return ("加载技能手册", str(args.get("name") or ""), None)
    if tool_name == "search_scrape_endpoints":
        bits = [str(args.get(k)) for k in ("platform", "category", "query") if args.get(k)]
        return ("检索采集接口", " · ".join(bits) or "全部", None)
    if tool_name == "run_scrape":
        return (f"运行采集 · {args.get('platform', '')}/{args.get('action', '')}", str(args.get("query") or "")[:72], None)
    if tool_name == "export_data_table":
        rows = args.get("rows") if isinstance(args.get("rows"), list) else []
        return (f"生成数据表 · {args.get('title', '数据导出')}", f"共 {len(rows)} 条 · 支持 Excel / CSV / JSON / MD", None)
    if tool_name == "create_profile":
        return (f"新建独立指纹窗口 · {args.get('name', '新窗口')}", f"模块：{args.get('module') or 'scraper'}", None)
    if tool_name == "read_window_memory":
        return (f"读取窗口独立记忆 · {p_tag}", "", prof)
    if tool_name == "save_window_memory":
        detail = args.get("persona") or f"{args.get('key', '')}: {args.get('value', '')}"
        return (f"写入窗口独立记忆 · {p_tag}", str(detail)[:72], prof)
    if tool_name == "launch_profile":
        return (f"启动浏览器窗口 · {p_tag}", prof["account_username"] if prof else "", prof)
    if tool_name == "batch_launch_profiles":
        names = []
        for pid in pids[:6]:
            b = _hook("_profile_brief", _profile_brief)(pid)
            names.append(f"#{b['seq']} {b['name']}" if b else pid)
        has_tile = str(args.get("arrange_layout") or "none") in ("grid", "horizontal", "cascade")
        verb = f"批量启动并排列 {len(pids)} 个浏览器窗口" if has_tile else f"批量启动 {len(pids)} 个浏览器窗口"
        return (verb, "、".join(names), prof)
    if tool_name == "batch_dispatch_windows":
        tasks = args.get("tasks") or []
        return (f"多窗口并发编排执行（{len(tasks)} 个窗口）", "并发跳转 / 自动填表 / 逐窗口差异化拟人输入", prof)
    if tool_name == "compare_windows_snapshots":
        return (f"多窗口并发巡检页面状态（{len(pids)} 个窗口）", f"按窗口读取页面和截图，每批最多 {_MAX_SNAPSHOT_WINDOWS} 个窗口", prof)
    if tool_name == "stop_profile":
        return (f"关闭浏览器窗口 · {p_tag}", "", prof)
    if tool_name == "arrange_windows":
        return ("排列桌面浏览器窗口", f"布局：{args.get('layout') or 'grid'}", None)
    if tool_name == "navigate_page":
        return (f"打开网页 · {p_tag}", str(args.get("url") or ""), prof)
    if tool_name == "snapshot_page":
        return (f"无痕读取页面结构 · {p_tag}", "Page.createIsolatedWorld", prof)
    if tool_name == "screenshot_page":
        return (f"捕获窗口实时画面 · {p_tag}", "", prof)
    if tool_name == "wait_for_page":
        cond = args.get("selector") or args.get("text") or "页面就绪"
        return (f"等待页面元素 · {p_tag}", str(cond), prof)
    if tool_name == "autofill_login":
        return (f"拟人填入托管账密/2FA · {p_tag}", prof["account_username"] if prof else "", prof)
    if tool_name == "get_profile_totp":
        return (f"生成 6 位 2FA 动态码 · {p_tag}", "", prof)
    if tool_name == "type_text_human":
        preview = str(args.get("text") or "")
        short = preview[:48] + ("…" if len(preview) > 48 else "")
        return (f"仿真真人逐字输入 · {p_tag}", f"「{short}」", prof)
    if tool_name == "click_element":
        is_pub = _is_high_impact_or_publish(tool_name, args)
        prefix = "点击发布/提交按钮" if is_pub else "拟人轨迹点击元素"
        return (f"{prefix} · {p_tag}", str(args.get("selector") or ""), prof)
    if tool_name == "scroll_page":
        dy = float(args.get("delta_y") or 520)
        return (f"惯性滚轮浏览页面 · {p_tag}", f"{'向下' if dy >= 0 else '向上'} {abs(int(dy))}px", prof)
    if tool_name == "press_key":
        return (f"按下键盘按键 · {p_tag}", str(args.get("key") or ""), prof)
    if tool_name == "assign_profile_proxy":
        return (f"修改窗口代理设置 · {p_tag}", str(args.get("mode") or ""), prof)
    if tool_name == "warmup_profile":
        return (f"运行 Cookie Robot 养号 · {p_tag}", str(args.get("preset") or "social_global"), prof)
    if tool_name == "list_calendar_posts":
        return ("查询定时发帖日历", str(args.get("month") or "全部月份"), prof)
    if tool_name == "schedule_calendar_post":
        title = str(args.get("title") or "定时发帖")[:42]
        at_str = str(args.get("scheduled_at") or "").replace("T", " ")[:16]
        cnt = len(pids)
        target_lbl = f"{cnt} 个窗口错峰" if cnt > 1 else (p_tag or "未指定窗口")
        return (f"写入定时发帖日历 · {title}", f"{target_lbl}{f' · {at_str}' if at_str else ''}", prof)
    if tool_name == "manage_calendar_post":
        return (f"管理发帖排期 · {args.get('action', '')}", str(args.get("task_id") or ""), prof)
    if tool_name == "read_verification_code":
        return (f"读取验证码 · {p_tag}", f"渠道：{args.get('channel') or 'auto'}", prof)
    if tool_name == "check_proxy_purity":
        return ("检测代理 IP 类型与纯净度", p_tag or str(args.get("proxy_id") or "系统网络"), prof)
    if tool_name == "ai_window_manage":
        return (f"AI 防封窗口 · {args.get('action', '')}", str(args.get("platform") or p_tag or "all"), prof)
    if tool_name == "create_recurring_schedule":
        return (f"创建定时任务 · {args.get('name', '')}", f"{args.get('action', '')} · {args.get('mode') or 'daily'} {args.get('time_of_day') or ''}".strip(), prof)
    if tool_name == "run_browser_steps":
        steps = args.get("steps") if isinstance(args.get("steps"), list) else []
        _act_names = {
            "goto": "跳转",
            "navigate": "跳转",
            "click": "点击",
            "fill": "输入",
            "type": "输入",
            "press": "按键",
            "sleep": "等待",
            "wait": "等待",
            "scroll": "滚动",
        }
        acts = " → ".join(
            _act_names.get(str(s.get("action") or "").lower(), str(s.get("action") or ""))
            for s in steps[:4]
            if isinstance(s, dict) and s.get("action")
        )
        suffix = f" 等 {len(steps)} 步" if len(steps) > 4 else (f"（{len(steps)} 步）" if steps else "")
        return (f"执行网页动作 · {p_tag}", f"{acts}{suffix}", prof)
    return (tool_name, json.dumps(args, ensure_ascii=False)[:80], prof)


_CREDENTIAL_TOOLS = frozenset({"autofill_login", "get_profile_totp", "read_verification_code"})


def _needs_confirmation(
    mode: str,
    tool_name: str,
    args: dict[str, Any],
    approved_profiles_in_turn: set[str],
) -> str | None:
    """Return `'picker'`, `'publish'`, or `'account'` if interactive confirmation is required."""
    if tool_name == "ask_account_choice":
        return "picker"
    # Credential & 2FA tools ALWAYS require explicit human approval for the target profile
    # unless the user explicitly selected full `auto` mode or already approved this profile in-turn.
    if tool_name in _CREDENTIAL_TOOLS and mode != "auto":
        pids = _extract_target_profile_ids(tool_name, args)
        if pids and all(pid in approved_profiles_in_turn for pid in pids):
            return None
        return "account"
    if tool_name in READ_ONLY_TOOLS or mode == "auto":
        return None
    high_impact = _is_high_impact_or_publish(tool_name, args)
    if mode == "confirm_publish":
        return "publish" if high_impact else None
    if high_impact:
        return "publish"
    pids = _extract_target_profile_ids(tool_name, args)
    if pids and all(pid in approved_profiles_in_turn for pid in pids):
        return None
    return "account"


def _extract_editable_drafts(remaining_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract editable draft text fields from pending `type_text_human` or `batch_dispatch_windows` calls."""
    drafts: list[dict[str, Any]] = []
    for tc in remaining_calls:
        call_id = str(tc.get("id") or "")
        fn = tc.get("function") or {}
        t_name = str(fn.get("name") or "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except Exception:  # noqa: BLE001
            continue
        if t_name == "type_text_human" and str(args.get("text") or "").strip():
            prof = _strip_dir(_hook("_profile_brief", _profile_brief)(str(args.get("profile_id") or "")))
            drafts.append(
                {
                    "key": call_id,
                    "profile": prof,
                    "text": str(args.get("text") or ""),
                }
            )
        elif t_name == "batch_dispatch_windows" and isinstance(args.get("tasks"), list):
            for t_idx, task in enumerate(args["tasks"]):
                if isinstance(task, dict) and str(task.get("text") or "").strip():
                    prof = _strip_dir(_hook("_profile_brief", _profile_brief)(str(task.get("profile_id") or "")))
                    drafts.append(
                        {
                            "key": f"{call_id}:{t_idx}",
                            "profile": prof,
                            "text": str(task.get("text") or ""),
                        }
                    )
    return drafts


def _apply_draft_overrides(remaining_calls: list[dict[str, Any]], overrides: dict[str, str]) -> None:
    if not overrides:
        return
    for tc in remaining_calls:
        call_id = str(tc.get("id") or "")
        fn = tc.get("function") or {}
        t_name = str(fn.get("name") or "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except Exception:  # noqa: BLE001
            continue
        changed = False
        if t_name == "type_text_human" and call_id in overrides:
            args["text"] = str(overrides[call_id])
            changed = True
        elif t_name == "batch_dispatch_windows" and isinstance(args.get("tasks"), list):
            for t_idx, task in enumerate(args["tasks"]):
                key = f"{call_id}:{t_idx}"
                if isinstance(task, dict) and key in overrides:
                    task["text"] = str(overrides[key])
                    changed = True
        if changed:
            fn["arguments"] = json.dumps(args, ensure_ascii=False)


_EPHEMERAL_AUTOFILL_LOCK = threading.Lock()
_EPHEMERAL_AUTOFILL: dict[str, dict[str, str]] = {}


def _apply_autofill_overrides(
    remaining_calls: list[dict[str, Any]],
    autofill_overrides: dict[str, dict[str, Any]],
) -> None:
    """Apply human-supplied local credentials & submit flags from the approval card (never exposed to LLM)."""
    if not autofill_overrides:
        return
    for raw_pid, ov in autofill_overrides.items():
        pid = str(raw_pid or "").strip()
        if not pid or not isinstance(ov, dict):
            continue
        has_user_key = "username" in ov
        username = str(ov.get("username") or "").strip()
        password = str(ov.get("password") or "")
        save_to_profile = bool(ov.get("save", True))
        if save_to_profile and (has_user_key or password):
            with db.session() as conn:
                row = conn.execute("SELECT id FROM profiles WHERE id=?", (pid,)).fetchone()
                if row:
                    if has_user_key and username:
                        conn.execute(
                            "UPDATE profiles SET account_username=?, updated_at=? WHERE id=?",
                            (username, db.now(), pid),
                        )
                    if password:
                        conn.execute(
                            "UPDATE profiles SET account_password=?, updated_at=? WHERE id=?",
                            (encrypt(password), db.now(), pid),
                        )
        elif not save_to_profile and (username or password):
            with _EPHEMERAL_AUTOFILL_LOCK:
                _EPHEMERAL_AUTOFILL[pid] = {"username": username, "password": password}

    for tc in remaining_calls:
        fn = tc.get("function") or {}
        t_name = str(fn.get("name") or "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(args, dict):
            continue
        changed = False
        if t_name == "autofill_login":
            pid = str(args.get("profile_id") or "").strip()
            ov = autofill_overrides.get(pid)
            if isinstance(ov, dict) and "submit" in ov:
                args["submit"] = bool(ov["submit"])
                changed = True
        if changed:
            fn["arguments"] = json.dumps(args, ensure_ascii=False)


def _filter_calls_by_selected_profiles(
    remaining_calls: list[dict[str, Any]],
    allowed_pids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter queued tool calls when a user unchecks specific windows in a multi-window approval card."""
    kept: list[dict[str, Any]] = []
    skipped_msgs: list[dict[str, Any]] = []
    for tc in remaining_calls:
        fn = tc.get("function") or {}
        t_name = str(fn.get("name") or "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except Exception:  # noqa: BLE001
            kept.append(tc)
            continue
        if not isinstance(args, dict):
            kept.append(tc)
            continue
        pids = _extract_target_profile_ids(t_name, args)
        if not pids:
            kept.append(tc)
            continue
        if t_name == "batch_dispatch_windows" and isinstance(args.get("tasks"), list):
            filtered_tasks = [
                t for t in args["tasks"]
                if isinstance(t, dict) and str(t.get("profile_id") or "").strip() in allowed_pids
            ]
            if filtered_tasks:
                args["tasks"] = filtered_tasks
                fn["arguments"] = json.dumps(args, ensure_ascii=False)
                kept.append(tc)
                continue
        elif t_name == "batch_launch_profiles" and isinstance(args.get("profile_ids"), list):
            filtered_ids = [str(x) for x in args["profile_ids"] if str(x).strip() in allowed_pids]
            if filtered_ids:
                args["profile_ids"] = filtered_ids
                fn["arguments"] = json.dumps(args, ensure_ascii=False)
                kept.append(tc)
                continue
        elif all(pid in allowed_pids for pid in pids):
            kept.append(tc)
            continue

        skipped_msgs.append(
            {
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": json.dumps(
                    {"approved": False, "skipped": True, "message": "用户在审批卡中取消勾选了该窗口，已跳过执行"},
                    ensure_ascii=False,
                ),
            }
        )
    return kept, skipped_msgs
