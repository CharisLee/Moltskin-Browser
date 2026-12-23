"""Dual-layer AI account quota, identity, and cookie-expiry probe engine.

Layer A — Proxy-routed HTTP protocol probes (``httpx``):
  Reads isolated profile cookies (live via CDP when running, or from Moltskin's
  Fernet-encrypted portable cookie store when stopped) and queries official
  provider session/usage endpoints strictly through the profile's bound proxy
  (fail-closed: never silently falls back to the host IP when a proxy is bound).

Layer B — Zero-``Runtime.enable`` CDP isolated-world fallback:
  When a profile is currently running and bare HTTP is blocked by TLS/Cloudflare
  protection, probes same-origin session/quota endpoints from inside the running
  patched Chromium page via ``Page.createIsolatedWorld``.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from moltskin.services.core import cdp, config, cookies as cookie_store, proxy_checker
from moltskin.services.core.secret_store import decrypt

from .providers import ProviderSpec

_DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)

_TRACKING_COOKIE_PREFIXES = ("_ga", "_gid", "_fbp", "_fbc", "_gcl", "ajs_", "amp_", "intercom", "__cf_bm")


class ProbeProxyError(RuntimeError):
    """Raised when a profile's bound proxy cannot be resolved (fail-closed)."""


@dataclass
class QuotaDetail:
    plan_label: str = ""
    plan_value: str = ""
    plan_subtext: str | None = None
    plan_used_percent: int | None = None
    extra_label: str | None = None
    extra_value: str | None = None
    extra_subtext: str | None = None
    extra_used_percent: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProbeResult:
    auth_state: str = "unknown"  # authenticated | logged_out | unknown | error
    email: str = ""
    display_name: str = ""
    avatar_url: str = ""
    quota_text: str = ""
    quota_used_percent: int | None = None
    quota_remaining_percent: int | None = None
    quota_detail: QuotaDetail | None = None
    reset_text: str = ""
    cookie_expires_at: float | None = None
    cookie_session_only: bool = False
    cookie_count: int = 0
    probe_source: str = "cookies"  # protocol | cdp | cookies
    error: str = ""


# ---------------------------------------------------------------------------
# Helpers: timestamp formatting & cookie filtering / expiry
# ---------------------------------------------------------------------------


def _clamp_pct(val: float) -> int:
    if not math.isfinite(val):
        return 0
    return max(0, min(100, int(round(val))))


def _num(node: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for k in keys:
        v = node.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
            return float(v)
        if isinstance(v, str) and v.strip():
            try:
                parsed = float(v.strip())
                if math.isfinite(parsed):
                    return parsed
            except ValueError:
                continue
    return None


def _str(node: dict[str, Any], keys: tuple[str, ...]) -> str:
    for k in keys:
        v = node.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def format_reset_epoch(raw_ts: float | int | None, *, now_ts: float | None = None) -> str | None:
    if raw_ts is None:
        return None
    ts = float(raw_ts)
    if not math.isfinite(ts) or ts <= 0:
        return None
    if ts > 1e11:  # milliseconds -> seconds
        ts /= 1000.0
    now = now_ts if now_ts is not None else time.time()
    diff = ts - now
    if diff <= 60:
        return "即将重置"
    mins = int(math.ceil(diff / 60.0))
    if mins < 60:
        return f"约 {mins} 分钟后重置"
    hours = mins // 60
    if hours < 24:
        return f"约 {hours} 小时后重置"
    dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
    return f"{dt.month}月{dt.day}日重置"


def format_reset_iso(raw_iso: str | None, *, now_ts: float | None = None) -> str | None:
    if not raw_iso or not isinstance(raw_iso, str):
        return None
    s = raw_iso.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return format_reset_epoch(dt.timestamp(), now_ts=now_ts)


def _host_matches(cookie_domain: str, allowed_hosts: tuple[str, ...]) -> bool:
    cd = (cookie_domain or "").strip().lower().lstrip(".")
    if not cd:
        return False
    for raw_host in allowed_hosts:
        h = (raw_host or "").strip().lower().lstrip(".")
        if not h:
            continue
        if h == "*":
            return True
        if cd == h or cd.endswith("." + h) or h.endswith("." + cd):
            return True
    return False


def analyze_provider_cookies(
    all_cookies: list[dict[str, Any]],
    provider: ProviderSpec,
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Filter cookies for ``provider`` and compute Cookie header + representative expiry."""
    now = now_ts if now_ts is not None else time.time()
    hosts = provider.cookie_hosts or provider.allowed_hosts
    matched = [c for c in all_cookies if _host_matches(str(c.get("domain") or ""), hosts)]
    if not matched:
        return {
            "cookies": [],
            "count": 0,
            "header": "",
            "has_auth_hint": False,
            "cookie_expires_at": None,
            "cookie_session_only": False,
        }

    # Build deduplicated Cookie header (excluding already expired persistent cookies)
    pairs: dict[str, str] = {}
    auth_candidates: list[dict[str, Any]] = []
    non_tracking: list[dict[str, Any]] = []
    hints = tuple(h.lower() for h in provider.auth_cookie_hints)

    for c in matched:
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        if not name:
            continue
        exp = float(c.get("expires") or -1)
        is_expired = exp > 0 and exp <= now
        if not is_expired:
            pairs[name] = value

        lname = name.lower()
        if any(h in lname for h in hints):
            auth_candidates.append(c)
        if not any(lname.startswith(pfx) for pfx in _TRACKING_COOKIE_PREFIXES):
            non_tracking.append(c)

    pool = auth_candidates or non_tracking or matched
    persistent_exps = [float(c["expires"]) for c in pool if float(c.get("expires") or -1) > 0]
    future_exps = [e for e in persistent_exps if e > now]

    if future_exps:
        # Prefer earliest expiring auth cookie so expiry warnings are proactive
        cookie_expires_at: float | None = min(future_exps)
        session_only = False
    elif persistent_exps:
        cookie_expires_at = max(persistent_exps)
        session_only = False
    else:
        cookie_expires_at = None
        session_only = True

    header = "; ".join(f"{k}={v}" for k, v in pairs.items())
    return {
        "cookies": matched,
        "count": len(matched),
        "header": header,
        "has_auth_hint": bool(auth_candidates and any(str(c.get("name") or "") in pairs for c in auth_candidates)),
        "cookie_expires_at": cookie_expires_at,
        "cookie_session_only": session_only,
    }


def read_profile_cookies_for_provider(profile_row: dict[str, Any], provider: ProviderSpec) -> list[dict[str, Any]]:
    """Read profile cookies safely (live CDP when running, encrypted store when stopped)."""
    pid = str(profile_row["id"])
    raw_dir = str(profile_row.get("user_data_dir") or "")
    pdir = config.stored_profile_directory(pid, raw_dir) if raw_dir else (config.PROFILES_DIR / pid)

    if str(profile_row.get("status") or "") == "running":
        try:
            live = cdp.export_live_cookies(pdir)
            if live:
                return live
        except Exception:  # noqa: BLE001
            pass

    try:
        return cookie_store.read_cookies(pdir, engine="chromium")
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------------------
# Pure response parsers (ported from multi-agent-account-manager + Claude)
# ---------------------------------------------------------------------------


def map_muse_subscription_value(node: Any) -> tuple[str, int | None, QuotaDetail] | None:
    if not isinstance(node, dict):
        return None
    sub = node.get("subscription") if isinstance(node.get("subscription"), dict) and isinstance(node["subscription"].get("usage"), dict) else node
    usage = sub.get("usage") if isinstance(sub, dict) else None
    if not isinstance(usage, dict):
        return None
    if not any(k in usage for k in ("state", "percentUsed", "percent_used", "quotaStatus", "quota_status")):
        return None

    sub_type = _str(sub, ("subscriptionType", "subscription_type")).upper()
    tier_name = ""
    if isinstance(sub.get("tier"), dict):
        tier_name = _str(sub["tier"], ("name",))
    plan_label = (
        _str(sub, ("usageRowLabel", "usage_row_label"))
        or tier_name
        or {"PAID": "订阅版", "COMPLIMENTARY": "赠送版", "FREE": "免费版"}.get(sub_type, "基础额度")
    )

    state_str = _str(usage, ("state",)).upper()
    q_status = _str(usage, ("quotaStatus", "quota_status")).upper()
    raw_pct = _num(usage, ("percentUsed", "percent_used"))

    plan_used_percent: int | None = None
    if state_str != "UNLIMITED":
        if raw_pct is not None:
            plan_used_percent = _clamp_pct(raw_pct)
        elif q_status == "DEPLETED":
            plan_used_percent = 100

    raw_val = _str(sub, ("usageRowValueLabel", "usage_row_value_label"))
    if raw_val:
        plan_value = raw_val
    elif state_str == "UNLIMITED":
        plan_value = "无限额度"
    elif plan_used_percent is not None:
        plan_value = f"已用 {plan_used_percent}%"
    elif q_status == "DEPLETED":
        plan_value = "已用尽"
    elif q_status == "LOW":
        plan_value = "额度偏低"
    else:
        plan_value = "额度充足"

    plan_subtext = _str(sub, ("statusSubtitle", "status_subtitle", "usageRowFooter", "usage_row_footer")) or None
    if not plan_subtext:
        resets_at = _num(usage, ("resetsAt", "resets_at"))
        if resets_at is not None:
            plan_subtext = format_reset_epoch(resets_at)

    topup_val = _str(sub, ("topupRowValueLabel", "topup_row_value_label"))
    topup_bal = _num(sub, ("topupBalance", "topup_balance"))
    topup_tot = _num(sub, ("topupTotal", "topup_total"))

    extra_label: str | None = None
    extra_value: str | None = None
    extra_subtext: str | None = None
    extra_used_percent: int | None = None
    if topup_val or (topup_tot is not None and topup_tot > 0):
        extra_label = _str(sub, ("topupRowLabel", "topup_row_label")) or "额外额度"
        if topup_tot is not None and topup_tot > 0 and topup_bal is not None:
            extra_used_percent = _clamp_pct(((topup_tot - topup_bal) / topup_tot) * 100.0)
        extra_value = topup_val or (f"已用 {extra_used_percent}%" if extra_used_percent is not None else None)
        extra_subtext = "从不过期"

    rem_pct = (100 - plan_used_percent) if plan_used_percent is not None else None
    detail = QuotaDetail(
        plan_label=plan_label,
        plan_value=plan_value,
        plan_subtext=plan_subtext,
        plan_used_percent=plan_used_percent,
        extra_label=extra_label,
        extra_value=extra_value,
        extra_subtext=extra_subtext,
        extra_used_percent=extra_used_percent,
    )
    return plan_value, rem_pct, detail


def _find_muse_sub_recursive(val: Any, depth: int = 0) -> tuple[str, int | None, QuotaDetail] | None:
    if depth > 4:
        return None
    direct = map_muse_subscription_value(val)
    if direct is not None:
        return direct
    if isinstance(val, dict):
        for child in val.values():
            found = _find_muse_sub_recursive(child, depth + 1)
            if found is not None:
                return found
    elif isinstance(val, list):
        for child in val:
            found = _find_muse_sub_recursive(child, depth + 1)
            if found is not None:
                return found
    return None


def parse_muse_subscription_response(body: str) -> tuple[str, int | None, QuotaDetail] | None:
    """Parse Muse Next.js RSC/JSON subscription response payload."""
    for line in (body or "").splitlines():
        trimmed = line.strip()
        if not trimmed:
            continue
        start_obj = trimmed.find("{")
        start_arr = trimmed.find("[")
        candidates = [i for i in (start_obj, start_arr) if i >= 0]
        if not candidates:
            continue
        start = min(candidates)
        try:
            parsed = json.loads(trimmed[start:])
        except ValueError:
            continue
        found = _find_muse_sub_recursive(parsed, 0)
        if found is not None:
            return found
    return None


def extract_muse_sub_action_id(js_text: str) -> str | None:
    idx = (js_text or "").find("fetchSubscriptionAction")
    if idx < 0:
        return None
    window = js_text[max(0, idx - 240) : idx]
    ref_idx = window.rfind("createServerReference")
    segment = window[ref_idx:] if ref_idx >= 0 else window
    matches = re.findall(r'["\']([0-9a-fA-F]{32,64})["\']', segment)
    return matches[-1] if matches else None


def parse_hark_billing_summary(node: Any) -> tuple[str, int | None, QuotaDetail] | None:
    """Parse Hark ``/api/billing/summary`` daily & monthly token meters."""
    if not isinstance(node, dict):
        return None
    meters_root = node.get("meters")
    meters = None
    if isinstance(meters_root, dict):
        meters = meters_root.get("harkTokens") if isinstance(meters_root.get("harkTokens"), dict) else meters_root
    elif isinstance(node.get("harkTokens"), dict):
        meters = node["harkTokens"]
    elif "dailyLimit" in node or "poolLimit" in node:
        meters = node

    if isinstance(meters, dict):
        daily_limit = _num(meters, ("dailyLimit",))
        daily_used = _num(meters, ("dailyUsed",))
        pool_limit = _num(meters, ("poolLimit",))
        pool_used = _num(meters, ("poolUsed",))
        has_daily = daily_limit is not None and daily_limit > 0 and daily_used is not None
        has_monthly = pool_limit is not None and pool_limit > 0 and pool_used is not None
        if has_daily or has_monthly:
            raw_plan = ""
            if isinstance(node.get("plan"), dict):
                raw_plan = _str(node["plan"], ("name",))
            if not raw_plan:
                raw_plan = _str(node, ("planName", "plan"))
            short_plan = re.sub(r"^hark\s+", "", raw_plan, flags=re.I).strip()

            daily_pct = _clamp_pct((daily_used / daily_limit) * 100.0) if has_daily and daily_limit and daily_used is not None else None
            monthly_pct = _clamp_pct((pool_used / pool_limit) * 100.0) if has_monthly and pool_limit and pool_used is not None else None

            if daily_pct is not None:
                plan_label = f"{short_plan} · 每日" if short_plan else "每日上限"
                plan_value = f"已用 {daily_pct}%"
                detail = QuotaDetail(
                    plan_label=plan_label,
                    plan_value=plan_value,
                    plan_subtext=format_reset_iso(_str(meters, ("dailyResetsAt",))),
                    plan_used_percent=daily_pct,
                    extra_label="每月上限" if monthly_pct is not None else None,
                    extra_value=f"已用 {monthly_pct}%" if monthly_pct is not None else None,
                    extra_subtext=format_reset_iso(_str(meters, ("poolResetsAt",))) if monthly_pct is not None else None,
                    extra_used_percent=monthly_pct,
                )
                return plan_value, 100 - daily_pct, detail

            if monthly_pct is not None:
                plan_label = f"{short_plan} · 每月" if short_plan else "每月上限"
                plan_value = f"已用 {monthly_pct}%"
                detail = QuotaDetail(
                    plan_label=plan_label,
                    plan_value=plan_value,
                    plan_subtext=format_reset_iso(_str(meters, ("poolResetsAt",))),
                    plan_used_percent=monthly_pct,
                )
                return plan_value, 100 - monthly_pct, detail

    u = None
    for key in ("usage", "billing", "credits", "subscription"):
        if isinstance(node.get(key), dict):
            u = node[key]
            break
    if u is None:
        u = node
    rem = _num(u, ("remaining", "remaining_credits", "remainingCredits", "credits_remaining", "creditsRemaining", "balance", "creditBalance", "left"))
    tot = _num(u, ("total", "limit", "total_credits", "totalCredits", "max", "allowance"))
    used = _num(u, ("used", "used_credits", "usedCredits", "consumed"))
    if rem is None and used is None:
        return None

    plan_name = (
        _str(u, ("plan_name", "planName", "plan", "name"))
        or _str(node, ("plan_name", "planName", "plan", "tier"))
        or "Hark 额度"
    )
    used_pct: int | None = None
    rem_pct: int | None = None
    if tot is not None and tot > 0:
        actual_used = used if used is not None else max(0.0, tot - (rem or 0.0))
        used_pct = _clamp_pct((actual_used / tot) * 100.0)
        rem_pct = 100 - used_pct
        plan_val = f"已用 {used_pct}%"
    elif rem is not None:
        plan_val = f"余 {int(round(rem))}"
    else:
        plan_val = plan_name

    detail = QuotaDetail(
        plan_label=plan_name,
        plan_value=plan_val,
        plan_subtext=format_reset_iso(_str(u, ("resets_at", "resetsAt"))),
        plan_used_percent=used_pct,
    )
    return plan_val, rem_pct, detail


def _pretty_chatgpt_plan(plan_raw: str) -> str:
    low = (plan_raw or "").strip().lower()
    mapping = {
        "free": "Free",
        "plus": "Plus",
        "pro": "Pro",
        "team": "Team",
        "enterprise": "Enterprise",
        "edu": "Edu",
        "go": "Go",
        "self_serve_business_prolite": "Team",
        "self_serve_business_usage_based": "Team",
    }
    return mapping.get(low, plan_raw.strip().capitalize() if plan_raw.strip() else "")


def _chatgpt_window_label(secs: float | None, is_secondary: bool = False) -> tuple[str, str]:
    if secs is not None and secs > 0:
        hours = round(secs / 3600.0)
        if hours >= 144:
            days = max(1, round(hours / 24.0))
            return (f"{days}天限额" if days != 7 else "周限额"), ("周" if days == 7 else f"{days}天")
        if hours >= 24:
            days = max(1, round(hours / 24.0))
            return f"{days}天限额", f"{days}天"
        return f"{max(1, hours)}小时限额", f"{max(1, hours)}h"
    return ("周限额", "周") if is_secondary else ("5小时限额", "5h")


def parse_chatgpt_wham_usage(
    val: Any, fallback_plan_type: str | None = None
) -> tuple[str, int | None, QuotaDetail] | None:
    """Parse ChatGPT ``/backend-api/wham/usage`` 5-hour/weekly windows & credits."""
    if not isinstance(val, dict):
        return None
    plan_raw = _str(val, ("plan_type", "planType")) or (fallback_plan_type or "")
    plan_pretty = _pretty_chatgpt_plan(plan_raw)

    rl = val.get("rate_limit") if isinstance(val.get("rate_limit"), dict) else {}
    primary = rl.get("primary_window") if isinstance(rl.get("primary_window"), dict) else None
    secondary = rl.get("secondary_window") if isinstance(rl.get("secondary_window"), dict) else None

    credits = val.get("credits") if isinstance(val.get("credits"), dict) else {}
    unlimited = bool(credits.get("unlimited"))
    has_credits = bool(credits.get("has_credits"))
    raw_bal = _num(credits, ("balance",))
    credits_note = (
        "无限 Credits"
        if unlimited
        else (f"Credits 余 {raw_bal:g}" if raw_bal is not None and raw_bal > 0 else ("有 Credits" if has_credits else None))
    )

    def _extract_win(w: dict[str, Any] | None) -> tuple[int, float | None, str | None] | None:
        if not isinstance(w, dict):
            return None
        used = _num(w, ("used_percent", "usedPercent"))
        if used is None:
            return None
        secs = _num(w, ("limit_window_seconds", "limitWindowSeconds"))
        reset_at = _num(w, ("reset_at", "resetAt"))
        reset_after = _num(w, ("reset_after_seconds", "resetAfterSeconds"))
        if reset_at is not None and reset_at > 0:
            reset_str = format_reset_epoch(reset_at)
        elif reset_after is not None and reset_after > 0:
            reset_str = format_reset_epoch(time.time() + reset_after)
        else:
            reset_str = None
        return _clamp_pct(used), secs, reset_str

    p_win = _extract_win(primary)
    s_win = _extract_win(secondary)

    if p_win is not None:
        p_used, p_secs, p_reset = p_win
        p_label_base, p_short = _chatgpt_window_label(p_secs, False)
        plan_label = f"{plan_pretty} · {p_label_base}" if plan_pretty else p_label_base
        plan_value = "已限额 (100%)" if p_used >= 100 else f"已用 {p_used}%"

        extra_label: str | None = None
        extra_value: str | None = None
        extra_subtext: str | None = None
        extra_used_percent: int | None = None
        max_used = p_used

        if s_win is not None:
            s_used, s_secs, s_reset = s_win
            s_label_base, _ = _chatgpt_window_label(s_secs, True)
            max_used = max(max_used, s_used)
            extra_label = s_label_base
            extra_value = f"已用 {s_used}%"
            extra_subtext = f"{s_reset} · {credits_note}" if (s_reset and credits_note) else (s_reset or credits_note)
            extra_used_percent = s_used
        elif credits_note:
            extra_label = "Credits"
            extra_value = credits_note
            extra_used_percent = 0

        summary_parts = [p for p in (plan_pretty,) if p]
        summary_parts.append("已限额" if max_used >= 100 else f"{p_short} {p_used}%")
        rem_pct = 0 if (max_used >= 100 and not unlimited and not has_credits) else (100 - max_used)
        detail = QuotaDetail(
            plan_label=plan_label,
            plan_value=plan_value,
            plan_subtext=p_reset,
            plan_used_percent=p_used,
            extra_label=extra_label,
            extra_value=extra_value,
            extra_subtext=extra_subtext,
            extra_used_percent=extra_used_percent,
        )
        return " · ".join(summary_parts), rem_pct, detail

    if s_win is not None:
        s_used, s_secs, s_reset = s_win
        s_label_base, s_short = _chatgpt_window_label(s_secs, True)
        plan_label = f"{plan_pretty} · {s_label_base}" if plan_pretty else s_label_base
        plan_value = "已限额 (100%)" if s_used >= 100 else f"已用 {s_used}%"
        detail = QuotaDetail(
            plan_label=plan_label,
            plan_value=plan_value,
            plan_subtext=s_reset,
            plan_used_percent=s_used,
            extra_label="Credits" if credits_note else None,
            extra_value=credits_note,
            extra_used_percent=0 if credits_note else None,
        )
        summary = f"{plan_pretty} · {s_short} {s_used}%" if plan_pretty else f"{s_short} {s_used}%"
        return summary, 100 - s_used, detail

    if plan_pretty or credits_note:
        label = plan_pretty or "ChatGPT"
        val_txt = credits_note or f"{label} 在线"
        detail = QuotaDetail(plan_label=label, plan_value=val_txt)
        return val_txt, None, detail
    return None


def parse_claude_usage(
    usage_data: Any,
    *,
    plan_label: str = "Claude",
) -> tuple[str, int | None, QuotaDetail] | None:
    """Parse Claude ``/api/organizations/{org_id}/usage`` 5-hour & 7-day utilization."""
    if not isinstance(usage_data, dict):
        return None
    five_h = usage_data.get("five_hour") if isinstance(usage_data.get("five_hour"), dict) else None
    seven_d = usage_data.get("seven_day") if isinstance(usage_data.get("seven_day"), dict) else None

    fh_util = _num(five_h, ("utilization", "used_percent")) if five_h else None
    sd_util = _num(seven_d, ("utilization", "used_percent")) if seven_d else None

    if fh_util is None and sd_util is None:
        return None

    fh_pct = _clamp_pct(fh_util) if fh_util is not None else None
    sd_pct = _clamp_pct(sd_util) if sd_util is not None else None

    if fh_pct is not None:
        max_used = max(fh_pct, sd_pct or 0)
        plan_value = "已限额 (100%)" if fh_pct >= 100 else f"已用 {fh_pct}%"
        detail = QuotaDetail(
            plan_label=f"{plan_label} · 5小时限额",
            plan_value=plan_value,
            plan_subtext=format_reset_iso(_str(five_h or {}, ("resets_at",))),
            plan_used_percent=fh_pct,
            extra_label="7天限额" if sd_pct is not None else None,
            extra_value=f"已用 {sd_pct}%" if sd_pct is not None else None,
            extra_subtext=format_reset_iso(_str(seven_d or {}, ("resets_at",))) if sd_pct is not None else None,
            extra_used_percent=sd_pct,
        )
        return plan_value, 100 - max_used, detail

    assert sd_pct is not None
    plan_value = f"已用 {sd_pct}%"
    detail = QuotaDetail(
        plan_label=f"{plan_label} · 7天限额",
        plan_value=plan_value,
        plan_subtext=format_reset_iso(_str(seven_d or {}, ("resets_at",))),
        plan_used_percent=sd_pct,
    )
    return plan_value, 100 - sd_pct, detail


def parse_cue_quota(
    user_info: dict[str, Any] | None,
    credits: dict[str, Any] | None,
    free_quota: dict[str, Any] | None = None,
) -> tuple[str, int | None, QuotaDetail] | None:
    """Parse Cue · Manus credit & daily refresh quota."""
    if not isinstance(credits, dict):
        if isinstance(free_quota, dict):
            left = _num(free_quota, ("leftQuota", "left_quota"))
            if left is not None:
                left_i = max(0, int(round(left)))
                used_pct = 100 if left_i <= 0 else None
                plan_val = "已用尽（剩余 0）" if left_i <= 0 else f"余 {left_i} 积分"
                detail = QuotaDetail(
                    plan_label="免费额度",
                    plan_value=plan_val,
                    plan_subtext=f"剩余 {left_i}",
                    plan_used_percent=used_pct,
                )
                return plan_val, (0 if left_i <= 0 else None), detail
        return None

    total = _num(credits, ("totalCredits", "total_credits"))
    refresh = _num(credits, ("refreshCredits", "refresh_credits"))
    max_refresh = _num(credits, ("maxRefreshCredits", "max_refresh_credits"))
    periodic = _num(credits, ("periodicCredits", "periodic_credits", "proMonthlyCredits", "pro_monthly_credits"))
    free = _num(credits, ("freeCredits", "free_credits"))
    addon = _num(credits, ("addonCredits", "addon_credits", "eventCredits", "event_credits", "giftCardCredits", "gift_card_credits"))
    refresh_interval = _str(credits, ("refreshInterval", "refresh_interval"))
    membership = _str(user_info or {}, ("membershipVersion", "membership_version"))

    cap_daily = max(0.0, max_refresh or 0.0)
    if cap_daily > 0:
        rem_daily = max(0.0, refresh or 0.0)
        used_pct = _clamp_pct((max(0.0, cap_daily - rem_daily) / cap_daily) * 100.0)
        rem_i = int(round(rem_daily))
        cap_i = int(round(cap_daily))
        plan_label = "每日积分" if refresh_interval == "daily" else (f"{membership.upper()} 积分" if membership else "周期积分")
        extra_pool = max(0.0, total - rem_daily) if total is not None else max(0.0, (free or 0.0) + (periodic or 0.0) + (addon or 0.0))
        extra_i = int(round(extra_pool))
        plan_value = "已用尽（剩余 0）" if rem_i <= 0 else f"已用 {used_pct}% · 余 {rem_i}"
        detail = QuotaDetail(
            plan_label=plan_label,
            plan_value=plan_value,
            plan_subtext=f"余 {rem_i}/{cap_i} 积分",
            plan_used_percent=used_pct,
            extra_label="额外积分" if extra_i > 0 else None,
            extra_value=f"余 {extra_i}" if extra_i > 0 else None,
            extra_subtext=f"总可用 {int(round(total))} 积分" if total is not None else None,
        )
        return plan_value, 100 - used_pct, detail

    if all(x is None for x in (total, free, periodic, addon)):
        return None
    rem_total = max(0.0, total if total is not None else ((free or 0.0) + (periodic or 0.0) + (addon or 0.0)))
    rem_i = int(round(rem_total))
    plan_label = f"{membership.upper()} 积分" if membership else "可用积分"
    used_pct = 100 if rem_i <= 0 else None
    rem_pct = 0 if rem_i <= 0 else None
    plan_val = "已用尽（剩余 0）" if rem_i <= 0 else f"余 {rem_i} 积分"
    detail = QuotaDetail(
        plan_label=plan_label,
        plan_value=plan_val,
        plan_subtext=f"剩余 {rem_i} 积分",
        plan_used_percent=used_pct,
    )
    return plan_val, rem_pct, detail


def parse_xiaodou_quota(val: Any) -> tuple[str, int | None, QuotaDetail] | None:
    """Parse Doubao / Xiaodou ``/alice/commerce/sale/subscription/quota/summary/``."""
    if not isinstance(val, dict):
        return None
    data = val.get("data") if isinstance(val.get("data"), dict) else val
    if not isinstance(data, dict):
        return None
    cur_sub = data.get("current_subscription") if isinstance(data.get("current_subscription"), dict) else {}
    plan_label = _str(cur_sub, ("plan_name", "subscription_name", "name")) or "豆包额度"

    usage_arr = data.get("quota_blance_usage") or data.get("quota_balance_usage")
    win_sec = data.get("window_limit_section") if isinstance(data.get("window_limit_section"), dict) else {}
    inc_sec = data.get("incentive_quota_section") if isinstance(data.get("incentive_quota_section"), dict) else {}

    used_sum = 0.0
    total_sum = 0.0
    if isinstance(usage_arr, list):
        for item in usage_arr:
            if not isinstance(item, dict):
                continue
            u = _num(item, ("used", "used_quota", "consumed")) or 0.0
            t = _num(item, ("total", "total_quota", "limit")) or 0.0
            r = _num(item, ("remaining", "left"))
            if t <= 0 and r is not None:
                t = u + r
            used_sum += max(0.0, u)
            total_sum += max(0.0, t)

    window_exhausted = bool(win_sec.get("usage_exhausted"))
    incentive_exhausted = bool(inc_sec.get("usage_exhausted")) if inc_sec else False

    used_pct: int | None = None
    if total_sum > 0:
        used_pct = _clamp_pct((used_sum / total_sum) * 100.0)
    elif window_exhausted:
        used_pct = 100

    if used_pct is None and not cur_sub and not win_sec:
        return None

    plan_value = "已限额" if (window_exhausted or used_pct == 100) else (f"已用 {used_pct}%" if used_pct is not None else "可用")
    rem_pct = (100 - used_pct) if used_pct is not None else None
    reset_ts = _num(win_sec, ("reset_at", "next_reset_time", "resets_at"))
    detail = QuotaDetail(
        plan_label=plan_label,
        plan_value=plan_value,
        plan_subtext=format_reset_epoch(reset_ts),
        plan_used_percent=used_pct,
        extra_label="激励额度" if inc_sec else None,
        extra_value=("已用尽" if incentive_exhausted else "可用") if inc_sec else None,
        extra_used_percent=(100 if incentive_exhausted else 0) if inc_sec else None,
    )
    return plan_value, rem_pct, detail


# ---------------------------------------------------------------------------
# Proxy-routed httpx client (strictly respects profile proxy isolation)
# ---------------------------------------------------------------------------


def _resolve_proxy_url(profile_row: dict[str, Any], proxy_row: dict[str, Any] | None) -> str | None:
    if profile_row.get("proxy_id"):
        if proxy_row is None:
            raise ProbeProxyError("该账号绑定的代理记录不存在，已拦截直连以防 IP 泄露")
        raw_pw = proxy_row.get("password")
        plain_pw = decrypt(raw_pw) if raw_pw else None
        return proxy_checker._proxy_url(
            str(proxy_row.get("protocol") or "http"),
            str(proxy_row.get("host") or ""),
            int(proxy_row.get("port") or 0),
            str(proxy_row.get("username") or "") or None,
            plain_pw,
        )
    return proxy_checker._system_proxy_url()


def _make_client(proxy_url: str | None, user_agent: str = "", timeout: float = 12.0) -> httpx.Client:
    ua = (user_agent or "").strip() or _DEFAULT_UA
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout, connect=min(8.0, timeout)),
        "follow_redirects": False,
        "trust_env": False,
        "headers": {"User-Agent": ua, "Accept": "application/json, text/plain, */*"},
    }
    if proxy_url:
        kwargs["proxy"] = proxy_url
    return httpx.Client(**kwargs)


def _safe_request(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    content: str | bytes | None = None,
    max_redirects: int = 3,
) -> httpx.Response:
    """Issue an HTTP probe request that ONLY follows same-host HTTPS redirects.

    Prevents leaking raw ``Cookie`` / ``Authorization`` headers to cross-domain
    redirect targets (e.g. external SSO or third-party hosts).
    """
    origin_host = (urlparse(url).hostname or "").lower()
    cur_url = url
    cur_method = method.upper()
    cur_content = content
    for _ in range(max_redirects + 1):
        req_kwargs: dict[str, Any] = {"headers": headers}
        if cur_content is not None and cur_method in ("POST", "PUT", "PATCH"):
            req_kwargs["content"] = cur_content
        resp = client.request(cur_method, cur_url, **req_kwargs)
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        loc = (resp.headers.get("location") or "").strip()
        if not loc:
            return resp
        nxt = urljoin(cur_url, loc)
        parsed = urlparse(nxt)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != origin_host:
            return resp
        if resp.status_code in (301, 302, 303) and cur_method == "POST":
            cur_method = "GET"
            cur_content = None
        cur_url = nxt
    return resp


# ---------------------------------------------------------------------------
# Per-provider Layer A HTTP protocol probes
# ---------------------------------------------------------------------------


def _probe_hark_http(client: httpx.Client, cookie_header: str, res: ProbeResult) -> bool:
    headers = {"Cookie": cookie_header, "Origin": "https://app.hark.com", "Referer": "https://app.hark.com/"}
    sess = _safe_request(client, "GET", "https://app.hark.com/api/auth/get-session", headers=headers)
    if sess.status_code in (401, 403):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if not sess.is_success:
        return False
    txt = (sess.text or "").strip()
    if not txt or txt == "null":
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    data = sess.json()
    if not isinstance(data, dict) or (not data.get("user") and not data.get("session")):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    res.auth_state = "authenticated"
    res.email = _str(user, ("email",)).lower()
    res.display_name = _str(user, ("name",))
    res.avatar_url = _str(user, ("image", "avatar"))
    res.probe_source = "protocol"

    bill = _safe_request(client, "GET", "https://app.hark.com/api/billing/summary", headers=headers)
    if bill.status_code in (401, 403):
        res.auth_state = "logged_out"
        return True
    if bill.is_success:
        parsed = parse_hark_billing_summary(bill.json())
        if parsed is not None:
            qt, rem, detail = parsed
            res.quota_text = qt
            res.quota_remaining_percent = rem
            res.quota_used_percent = detail.plan_used_percent
            res.quota_detail = detail
            res.reset_text = detail.plan_subtext or ""
    return True


def _probe_chatgpt_http(client: httpx.Client, cookie_header: str, res: ProbeResult) -> bool:
    headers = {"Cookie": cookie_header, "Origin": "https://chatgpt.com", "Referer": "https://chatgpt.com/"}
    sess = _safe_request(client, "GET", "https://chatgpt.com/api/auth/session", headers=headers)
    if sess.status_code in (401, 403):
        # 403 with HTML is Cloudflare challenge -> fall back to CDP if running
        if "text/html" in (sess.headers.get("content-type") or "").lower():
            return False
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if not sess.is_success:
        return False
    try:
        data = sess.json()
    except ValueError:
        return False
    if not isinstance(data, dict) or not data.get("accessToken"):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True

    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    access_token = str(data["accessToken"])
    plan_type = _str(account, ("planType", "plan_type"))
    res.auth_state = "authenticated"
    res.email = _str(user, ("email",)).lower()
    res.display_name = _str(user, ("name",))
    res.avatar_url = _str(user, ("image", "picture"))
    res.probe_source = "protocol"

    usage_headers = {
        **headers,
        "Authorization": f"Bearer {access_token}",
        "oai-app-brand": "codex",
        "x-openai-codex-pricing-chooser": "1",
    }
    usage = _safe_request(client, "GET", "https://chatgpt.com/backend-api/wham/usage", headers=usage_headers)
    if usage.is_success:
        try:
            parsed = parse_chatgpt_wham_usage(usage.json(), fallback_plan_type=plan_type)
            if parsed is not None:
                qt, rem, detail = parsed
                res.quota_text = qt
                res.quota_remaining_percent = rem
                res.quota_used_percent = detail.plan_used_percent
                res.quota_detail = detail
                res.reset_text = detail.plan_subtext or ""
        except ValueError:
            pass
    elif plan_type:
        pretty = _pretty_chatgpt_plan(plan_type)
        res.quota_text = pretty
        res.quota_detail = QuotaDetail(plan_label=pretty, plan_value="在线可用")
    return True


def _probe_claude_http(client: httpx.Client, cookie_header: str, res: ProbeResult) -> bool:
    headers = {"Cookie": cookie_header, "Origin": "https://claude.ai", "Referer": "https://claude.ai/"}
    orgs = _safe_request(client, "GET", "https://claude.ai/api/organizations", headers=headers)
    if orgs.status_code in (401, 403):
        if "text/html" in (orgs.headers.get("content-type") or "").lower():
            return False
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if not orgs.is_success:
        return False
    try:
        arr = orgs.json()
    except ValueError:
        return False
    if not isinstance(arr, list) or not arr:
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True

    chat_org = next((o for o in arr if isinstance(o, dict) and "chat" in (o.get("capabilities") or [])), arr[0])
    if not isinstance(chat_org, dict):
        return False
    org_id = _str(chat_org, ("uuid", "id"))
    org_name = _str(chat_org, ("name",))
    billing = _str(chat_org, ("billing_type", "rate_limit_tier"))
    plan_label = "Max" if "max" in billing.lower() else ("Pro" if "pro" in billing.lower() else ("Team" if "team" in billing.lower() else "Claude"))
    res.auth_state = "authenticated"
    if "@" in org_name:
        res.email = org_name.split("'s")[0].strip().lower()
    res.display_name = org_name
    res.probe_source = "protocol"

    if org_id:
        usage = _safe_request(client, "GET", f"https://claude.ai/api/organizations/{org_id}/usage", headers=headers)
        if usage.is_success:
            try:
                parsed = parse_claude_usage(usage.json(), plan_label=plan_label)
                if parsed is not None:
                    qt, rem, detail = parsed
                    res.quota_text = qt
                    res.quota_remaining_percent = rem
                    res.quota_used_percent = detail.plan_used_percent
                    res.quota_detail = detail
                    res.reset_text = detail.plan_subtext or ""
            except ValueError:
                pass
    return True


_MUSE_DEFAULT_SUB_ACTION_ID = "40b8543b16fd341fb0eabb78dda06647b09e0e8472"
_MUSE_SUB_ACTION_CACHE: dict[str, str] = {"id": _MUSE_DEFAULT_SUB_ACTION_ID}


def _muse_base_headers(cookie_header: str, *, referer: str = "https://muse.ai/") -> dict[str, str]:
    return {
        "Cookie": cookie_header,
        "Origin": "https://muse.ai",
        "Referer": referer,
        "Accept": "application/json",
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
    }


def _discover_muse_sub_action_id(client: httpx.Client, cookie_header: str) -> str | None:
    headers = _muse_base_headers(cookie_header, referer="https://muse.ai/subscriptions")
    script_paths: list[str] = []
    for page_path in ("/subscriptions", "/"):
        try:
            page_resp = _safe_request(client, "GET", f"https://muse.ai{page_path}", headers=headers)
        except Exception:  # noqa: BLE001
            continue
        if not page_resp.is_success:
            continue
        for m in re.finditer(r'(/_next/static/[^"\'\s]+\.js)', page_resp.text or ""):
            p = m.group(1)
            if p not in script_paths:
                script_paths.append(p)
            if len(script_paths) >= 80:
                break
        if script_paths:
            break

    for path in script_paths:
        try:
            sr = _safe_request(client, "GET", f"https://muse.ai{path}", headers=headers)
            if sr.is_success:
                aid = extract_muse_sub_action_id(sr.text)
                if aid:
                    return aid
        except Exception:  # noqa: BLE001
            continue
    return None


def _post_muse_sub_action(
    client: httpx.Client, cookie_header: str, action_id: str
) -> tuple[int, tuple[str, int | None, QuotaDetail] | None]:
    headers = {
        **_muse_base_headers(cookie_header, referer="https://muse.ai/subscriptions"),
        "Accept": "text/x-component",
        "Content-Type": "text/plain;charset=UTF-8",
        "Next-Action": action_id,
    }
    act_resp = _safe_request(
        client,
        "POST",
        "https://muse.ai/subscriptions",
        headers=headers,
        content='[{"includeAgreement":true}]',
    )
    if not act_resp.is_success:
        return act_resp.status_code, None
    return act_resp.status_code, parse_muse_subscription_response(act_resp.text)


def _probe_muse_http(client: httpx.Client, cookie_header: str, res: ProbeResult) -> bool:
    # Step 1: Official lightweight session check
    chk_headers = {**_muse_base_headers(cookie_header), "Content-Type": "application/json"}
    chk = _safe_request(client, "POST", "https://muse.ai/api/auth/check", headers=chk_headers, content="{}")
    if chk.status_code == 401:
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if chk.status_code == 403:
        ctype = (chk.headers.get("content-type") or "").lower()
        body_low = (chk.text or "").lstrip()[:120].lower()
        if "text/html" in ctype or body_low.startswith(("<!doctype", "<html")):
            return False
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if not chk.is_success:
        return False
    try:
        chk_json = chk.json()
    except ValueError:
        chk_json = {}
    if isinstance(chk_json, dict) and chk_json.get("ok") is False:
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True

    res.auth_state = "authenticated"
    res.probe_source = "protocol"

    # Step 2: Fetch subscription & usage quota via Next.js Server Action (fast cached ID + self-healing discovery)
    action_id = _MUSE_SUB_ACTION_CACHE.get("id") or _MUSE_DEFAULT_SUB_ACTION_ID
    status_code, parsed = _post_muse_sub_action(client, cookie_header, action_id)
    if parsed is None and status_code not in (401, 403):
        fresh_id = _discover_muse_sub_action_id(client, cookie_header)
        if fresh_id and fresh_id != action_id:
            _MUSE_SUB_ACTION_CACHE["id"] = fresh_id
            status_code, parsed = _post_muse_sub_action(client, cookie_header, fresh_id)

    if status_code == 401:
        res.auth_state = "logged_out"
        return True
    if parsed is not None:
        qt, rem, detail = parsed
        res.auth_state = "authenticated"
        res.quota_text = qt
        res.quota_remaining_percent = rem
        res.quota_used_percent = detail.plan_used_percent
        res.quota_detail = detail
        res.reset_text = detail.plan_subtext or ""
        res.probe_source = "protocol"
    return True


def _probe_xiaodou_http(client: httpx.Client, cookie_header: str, res: ProbeResult) -> bool:
    headers = {"Cookie": cookie_header, "Origin": "https://www.doubao.com", "Referer": "https://www.doubao.com/"}
    resp = _safe_request(
        client,
        "GET",
        "https://www.doubao.com/alice/commerce/sale/subscription/quota/summary/?aid=497858",
        headers=headers,
    )
    if resp.status_code in (401, 403):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if not resp.is_success:
        return False
    try:
        data = resp.json()
    except ValueError:
        return False
    if isinstance(data, dict) and data.get("code") in (10001, 10002, 401):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    parsed = parse_xiaodou_quota(data)
    if parsed is not None:
        qt, rem, detail = parsed
        res.auth_state = "authenticated"
        res.quota_text = qt
        res.quota_remaining_percent = rem
        res.quota_used_percent = detail.plan_used_percent
        res.quota_detail = detail
        res.reset_text = detail.plan_subtext or ""
        res.probe_source = "protocol"
        return True
    return False


def _probe_cue_http(client: httpx.Client, cookie_header: str, res: ProbeResult) -> bool:
    headers = {
        "Cookie": cookie_header,
        "Origin": "https://cue.im",
        "Referer": "https://cue.im/",
        "Content-Type": "application/json",
    }
    resp = _safe_request(client, "POST", "https://api.manus.im/api/user/getUserInfo", headers=headers, content="{}")
    if resp.status_code in (401, 403):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    if not resp.is_success:
        return False
    try:
        user_val = resp.json()
    except ValueError:
        return False
    if not isinstance(user_val, dict):
        return False
    user_info = user_val.get("user") if isinstance(user_val.get("user"), dict) else user_val
    email = _str(user_info, ("email",)).lower()
    if not email and not _str(user_info, ("uid", "id", "name")):
        res.auth_state = "logged_out"
        res.probe_source = "protocol"
        return True
    res.auth_state = "authenticated"
    res.email = email
    res.display_name = _str(user_info, ("name", "displayName", "display_name"))
    res.probe_source = "protocol"

    cred_resp = _safe_request(client, "POST", "https://api.manus.im/api/user/getCredits", headers=headers, content="{}")
    credits_val = None
    if cred_resp.is_success:
        try:
            credits_val = cred_resp.json()
        except ValueError:
            credits_val = None
    parsed = parse_cue_quota(user_info, credits_val if isinstance(credits_val, dict) else None)
    if parsed is not None:
        qt, rem, detail = parsed
        res.quota_text = qt
        res.quota_remaining_percent = rem
        res.quota_used_percent = detail.plan_used_percent
        res.quota_detail = detail
        res.reset_text = detail.plan_subtext or ""
    return True


# ---------------------------------------------------------------------------
# Layer B: Zero-Runtime.enable CDP isolated-world live-tab fallback
# ---------------------------------------------------------------------------


def _probe_via_cdp_live_tab(profile_row: dict[str, Any], provider: ProviderSpec, res: ProbeResult) -> bool:
    """When Chromium is running on a matching tab, probe same-origin endpoints via isolated world."""
    if str(profile_row.get("status") or "") != "running":
        return False
    pid = str(profile_row["id"])
    raw_dir = str(profile_row.get("user_data_dir") or "")
    pdir = config.stored_profile_directory(pid, raw_dir) if raw_dir else (config.PROFILES_DIR / pid)

    try:
        pages = cdp.list_pages(pdir, timeout=4.0)
    except Exception:  # noqa: BLE001
        return False

    target = None
    for pg in pages:
        url = str(pg.get("url") or "")
        host = (urlparse(url).hostname or "").lower()
        if host and _host_matches(host, provider.allowed_hosts):
            target = pg
            break
    if target is None:
        return False

    tid = str(target.get("target_id") or target.get("id") or "")
    if not tid:
        return False

    try:
        if provider.id == "chatgpt":
            expr = """(async () => {
                const s = await fetch('/api/auth/session', { credentials: 'include' });
                if (!s.ok) return { status: s.status };
                const sess = await s.json();
                let usage = null;
                if (sess && sess.accessToken) {
                    const u = await fetch('/backend-api/wham/usage', {
                        credentials: 'include',
                        headers: { Authorization: 'Bearer ' + sess.accessToken, 'oai-app-brand': 'codex' }
                    });
                    if (u.ok) usage = await u.json();
                }
                return { status: 200, sess, usage };
            })()"""
            out = cdp.evaluate(pdir, expr, target_id=tid, timeout=10.0).get("value")
            if isinstance(out, dict) and out.get("status") == 200:
                sess = out.get("sess") if isinstance(out.get("sess"), dict) else {}
                if not sess.get("accessToken"):
                    res.auth_state = "logged_out"
                    res.probe_source = "cdp"
                    return True
                user = sess.get("user") if isinstance(sess.get("user"), dict) else {}
                acct = sess.get("account") if isinstance(sess.get("account"), dict) else {}
                res.auth_state = "authenticated"
                res.email = _str(user, ("email",)).lower()
                res.display_name = _str(user, ("name",))
                res.probe_source = "cdp"
                parsed = parse_chatgpt_wham_usage(out.get("usage"), fallback_plan_type=_str(acct, ("planType",)))
                if parsed is not None:
                    qt, rem, detail = parsed
                    res.quota_text = qt
                    res.quota_remaining_percent = rem
                    res.quota_used_percent = detail.plan_used_percent
                    res.quota_detail = detail
                    res.reset_text = detail.plan_subtext or ""
                return True

        if provider.id == "claude":
            expr = """(async () => {
                const r = await fetch('/api/organizations', { credentials: 'include' });
                if (!r.ok) return { status: r.status };
                const orgs = await r.json();
                const chat = Array.isArray(orgs) ? (orgs.find(o => (o.capabilities || []).includes('chat')) || orgs[0]) : null;
                let usage = null;
                if (chat && chat.uuid) {
                    const u = await fetch('/api/organizations/' + chat.uuid + '/usage', { credentials: 'include' });
                    if (u.ok) usage = await u.json();
                }
                return { status: 200, org: chat, usage };
            })()"""
            out = cdp.evaluate(pdir, expr, target_id=tid, timeout=10.0).get("value")
            if isinstance(out, dict) and out.get("status") == 200 and isinstance(out.get("org"), dict):
                org = out["org"]
                org_name = _str(org, ("name",))
                billing = _str(org, ("billing_type", "rate_limit_tier")).lower()
                plan_label = "Max" if "max" in billing else ("Pro" if "pro" in billing else ("Team" if "team" in billing else "Claude"))
                res.auth_state = "authenticated"
                if "@" in org_name:
                    res.email = org_name.split("'s")[0].strip().lower()
                res.display_name = org_name
                res.probe_source = "cdp"
                parsed = parse_claude_usage(out.get("usage"), plan_label=plan_label)
                if parsed is not None:
                    qt, rem, detail = parsed
                    res.quota_text = qt
                    res.quota_remaining_percent = rem
                    res.quota_used_percent = detail.plan_used_percent
                    res.quota_detail = detail
                    res.reset_text = detail.plan_subtext or ""
                return True

        if provider.id == "hark":
            expr = """(async () => {
                const s = await fetch('/api/auth/get-session', { credentials: 'include' });
                if (!s.ok) return { status: s.status };
                const sess = await s.json();
                let bill = null;
                const b = await fetch('/api/billing/summary', { credentials: 'include' });
                if (b.ok) bill = await b.json();
                return { status: 200, sess, bill };
            })()"""
            out = cdp.evaluate(pdir, expr, target_id=tid, timeout=10.0).get("value")
            if isinstance(out, dict) and out.get("status") == 200 and isinstance(out.get("sess"), dict):
                user = out["sess"].get("user") if isinstance(out["sess"].get("user"), dict) else {}
                res.auth_state = "authenticated"
                res.email = _str(user, ("email",)).lower()
                res.display_name = _str(user, ("name",))
                res.probe_source = "cdp"
                parsed = parse_hark_billing_summary(out.get("bill"))
                if parsed is not None:
                    qt, rem, detail = parsed
                    res.quota_text = qt
                    res.quota_remaining_percent = rem
                    res.quota_used_percent = detail.plan_used_percent
                    res.quota_detail = detail
                    res.reset_text = detail.plan_subtext or ""
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


# ---------------------------------------------------------------------------
# Main probe entrypoint
# ---------------------------------------------------------------------------


def probe_account(
    profile_row: dict[str, Any],
    proxy_row: dict[str, Any] | None,
    provider: ProviderSpec,
    *,
    allow_network: bool = True,
) -> ProbeResult:
    """Probe an AI account's cookies, login status, identity, and quota."""
    res = ProbeResult()
    all_cookies = read_profile_cookies_for_provider(profile_row, provider)
    cinfo = analyze_provider_cookies(all_cookies, provider)
    res.cookie_count = int(cinfo["count"])
    res.cookie_expires_at = cinfo["cookie_expires_at"]
    res.cookie_session_only = bool(cinfo["cookie_session_only"])

    now = time.time()
    cookie_header = str(cinfo["header"] or "")
    has_live_cookies = bool(cookie_header)

    if not has_live_cookies:
        # 0 cookies means the account has never signed in yet (pending login),
        # whereas >0 cookies with no live cookie means all stored cookies expired.
        res.auth_state = "unknown" if res.cookie_count == 0 else "logged_out"
        res.probe_source = "cookies"
        return res

    # Heuristic baseline from cookies (upgraded below if protocol/CDP probe succeeds)
    if res.cookie_expires_at is not None and res.cookie_expires_at <= now:
        res.auth_state = "logged_out"
    elif cinfo["has_auth_hint"]:
        res.auth_state = "authenticated"
    else:
        res.auth_state = "unknown"

    if not allow_network:
        return res

    # Layer A: Protocol HTTP probe strictly via profile's proxy
    http_probes = {
        "hark": _probe_hark_http,
        "chatgpt": _probe_chatgpt_http,
        "claude": _probe_claude_http,
        "muse": _probe_muse_http,
        "xiaodou": _probe_xiaodou_http,
        "cue": _probe_cue_http,
    }
    probe_fn = http_probes.get(provider.id)
    probed = False

    if probe_fn is not None:
        try:
            proxy_url = _resolve_proxy_url(profile_row, proxy_row)
            ua = str(profile_row.get("chromium_user_agent") or "")
            route = proxy_checker.routed_proxy_url(proxy_url) if profile_row.get("proxy_id") else nullcontext(proxy_url)
            with route as url, _make_client(url, user_agent=ua) as client:
                probed = bool(probe_fn(client, cookie_header, res))
        except ProbeProxyError as exc:
            res.error = str(exc)
            return res
        except Exception as exc:  # noqa: BLE001
            # Never leak credentials/cookies in error strings
            res.error = f"协议检测失败：{type(exc).__name__}"

    # Layer B: Zero-Runtime.enable CDP fallback on running tab
    if not probed and str(profile_row.get("status") or "") == "running":
        if _probe_via_cdp_live_tab(profile_row, provider, res):
            res.error = ""

    return res
