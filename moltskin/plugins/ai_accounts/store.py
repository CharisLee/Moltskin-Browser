"""SQLite storage, smart account switching, quota sorting, and profile orchestration
for the ``ai_accounts`` Moltskin plugin.
"""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import urlparse

from moltskin.services.core import (
    ai_web_ops,
    chromium_presets,
    config,
    cookies as cookie_store,
    db,
    launcher,
    live_view,
    recycle,
    social_accounts,
    window_manager,
)

from . import providers as provider_catalog
from . import quota_probes

PLUGIN_SETTINGS_KEY = "ext_ai_accounts_settings"
DEFAULT_PLUGIN_SETTINGS: dict[str, Any] = {
    "sync_interval_mins": 0,
    "default_run_mode": "web",
    "auto_launch_on_smart_switch": False,
    "warm_pool_limit": 3,
}

# Track only accounts launched via the AI Accounts hub so LRU eviction NEVER
# touches browser profiles opened by other Moltskin modules.
_WARM_POOL_LOCK = threading.Lock()
_WARM_POOL_LRU: OrderedDict[str, float] = OrderedDict()
# Cache last applied docked bounds per profile_id so warm switches skip CDP completely (~5ms).
_DOCKED_BOUNDS_CACHE: dict[str, tuple[int, int, int, int]] = {}


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ext_ai_custom_providers (
          id                 TEXT PRIMARY KEY,
          name               TEXT NOT NULL,
          short_name         TEXT NOT NULL,
          entry_url          TEXT NOT NULL,
          allowed_hosts_json TEXT NOT NULL DEFAULT '[]',
          color              TEXT NOT NULL DEFAULT '#6366f1',
          created_at         TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ext_ai_accounts (
          id                      TEXT PRIMARY KEY,
          profile_id              TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
          provider_id             TEXT NOT NULL,
          alias                   TEXT NOT NULL DEFAULT '',
          email                   TEXT NOT NULL DEFAULT '',
          avatar_url              TEXT NOT NULL DEFAULT '',
          run_mode                TEXT NOT NULL DEFAULT 'web' CHECK (run_mode IN ('web','protocol')),
          pinned                  INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0,1)),
          sort_order              INTEGER NOT NULL DEFAULT 0,
          auth_state              TEXT NOT NULL DEFAULT 'unknown' CHECK (auth_state IN ('unknown','authenticated','logged_out','error')),
          quota_text              TEXT NOT NULL DEFAULT '',
          quota_used_percent      INTEGER,
          quota_remaining_percent INTEGER,
          quota_detail_json       TEXT NOT NULL DEFAULT '{}',
          reset_text              TEXT NOT NULL DEFAULT '',
          cookie_expires_at       REAL,
          cookie_session_only     INTEGER NOT NULL DEFAULT 0 CHECK (cookie_session_only IN (0,1)),
          cookie_count            INTEGER NOT NULL DEFAULT 0,
          cooldown_until          REAL,
          last_sync_at            TEXT NOT NULL DEFAULT '',
          last_error              TEXT NOT NULL DEFAULT '',
          created_at              TEXT NOT NULL,
          updated_at              TEXT NOT NULL,
          UNIQUE(profile_id, provider_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ext_ai_accounts_provider ON ext_ai_accounts(provider_id, pinned DESC, sort_order ASC)"
    )


def get_plugin_settings() -> dict[str, Any]:
    raw = db.get_setting(PLUGIN_SETTINGS_KEY, {})
    merged = dict(DEFAULT_PLUGIN_SETTINGS)
    if isinstance(raw, dict):
        merged.update(raw)
    merged["sync_interval_mins"] = max(0, min(120, int(merged.get("sync_interval_mins") or 0)))
    merged["default_run_mode"] = "protocol" if merged.get("default_run_mode") == "protocol" else "web"
    merged["auto_launch_on_smart_switch"] = bool(merged.get("auto_launch_on_smart_switch", False))
    merged["warm_pool_limit"] = max(1, min(8, int(merged.get("warm_pool_limit") or 3)))
    return merged


def update_plugin_settings(payload: dict[str, Any]) -> dict[str, Any]:
    cur = get_plugin_settings()
    if "sync_interval_mins" in payload:
        cur["sync_interval_mins"] = max(0, min(120, int(payload["sync_interval_mins"] or 0)))
    if "default_run_mode" in payload and payload["default_run_mode"] in ("web", "protocol"):
        cur["default_run_mode"] = payload["default_run_mode"]
    if "auto_launch_on_smart_switch" in payload:
        cur["auto_launch_on_smart_switch"] = bool(payload["auto_launch_on_smart_switch"])
    if "warm_pool_limit" in payload:
        cur["warm_pool_limit"] = max(1, min(8, int(payload["warm_pool_limit"] or 3)))
    db.set_setting(PLUGIN_SETTINGS_KEY, cur)
    return cur


def _stop_profile_sessions(profile_id: str) -> bool:
    """Gracefully stop live viewport + active Chromium session(s) for ``profile_id``."""
    with _WARM_POOL_LOCK:
        _DOCKED_BOUNDS_CACHE.pop(profile_id, None)
    with db.session() as conn:
        sess_rows = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running','stopping') "
            "ORDER BY started_at DESC",
            (profile_id,),
        ).fetchall()
    live_view.live_manager.stop(profile_id)
    stopped = False
    for row in sess_rows:
        try:
            launcher.stop(str(row["id"]))
            stopped = True
        except Exception:  # noqa: BLE001
            pass
    return stopped


def _prepare_warm_pool_slot(
    account_id: str,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> tuple[sqlite3.Row, bool, list[dict[str, str]], int]:
    """Validate account ACL, update AI Hub LRU, and evict oldest AI-Hub session if at cap."""
    settings = get_plugin_settings()
    pool_limit = int(settings["warm_pool_limit"])

    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, account_id=account_id)
        if not rows:
            raise KeyError("AI 账号不存在")
        target_row = rows[0]
        target_profile_id = str(target_row["profile_id"])
        if allowed_profile_ids is not None and target_profile_id not in allowed_profile_ids:
            raise PermissionError("无权操作该账号对应的浏览器窗口")
        all_rows = _fetch_account_rows(conn, provider_id="all")

    by_id = {str(r["id"]): r for r in all_rows}
    already_running = str(target_row["profile_status"] or "") == "running"
    evicted: list[dict[str, str]] = []

    with _WARM_POOL_LOCK:
        for aid in list(_WARM_POOL_LRU.keys()):
            r = by_id.get(aid)
            if r is None or (aid != account_id and str(r["profile_status"] or "") != "running"):
                _WARM_POOL_LRU.pop(aid, None)
                if r is not None:
                    _DOCKED_BOUNDS_CACHE.pop(str(r["profile_id"]), None)
        _WARM_POOL_LRU[account_id] = time.monotonic()
        _WARM_POOL_LRU.move_to_end(account_id)

        to_evict_ids: list[str] = []
        if not already_running:
            active_others = [
                aid
                for aid in _WARM_POOL_LRU.keys()
                if aid != account_id
                and aid in by_id
                and str(by_id[aid]["profile_status"] or "") == "running"
                and (allowed_profile_ids is None or str(by_id[aid]["profile_id"]) in allowed_profile_ids)
            ]
            while len(active_others) >= pool_limit and active_others:
                victim = active_others.pop(0)
                _WARM_POOL_LRU.pop(victim, None)
                to_evict_ids.append(victim)

    for victim_id in to_evict_ids:
        vrow = by_id.get(victim_id)
        if vrow is None:
            continue
        vpid = str(vrow["profile_id"])
        if _stop_profile_sessions(vpid):
            evicted.append(
                {
                    "account_id": victim_id,
                    "profile_id": vpid,
                    "display_name": str(vrow["alias"] or vrow["email"] or vrow["profile_name"] or victim_id),
                }
            )

    return target_row, already_running, evicted, pool_limit


def _normalize_dock_bounds(raw: dict[str, Any] | None) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    try:
        return {
            "left": max(-7680, min(7680, int(round(float(raw["left"]))))),
            "top": max(-4320, min(4320, int(round(float(raw["top"]))))),
            "width": max(480, min(7680, int(round(float(raw["width"]))))),
            "height": max(360, min(4320, int(round(float(raw["height"]))))),
        }
    except (KeyError, TypeError, ValueError):
        return None


def activate_embed_session(
    account_id: str,
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Ensure ``account_id`` is running in background while enforcing AI Hub's warm-pool cap.

    Only evicts least-recently-used sessions previously launched through AI Hub so
    other Moltskin modules' browser windows and memory quota are never disrupted.
    """
    target_row, already_running, evicted, pool_limit = _prepare_warm_pool_slot(
        account_id,
        allowed_profile_ids=allowed_profile_ids,
    )
    target_profile_id = str(target_row["profile_id"])

    launched_now = False
    if not already_running:
        try:
            launcher.launch(target_profile_id, background=True)
            launched_now = True
        except launcher.LaunchError as exc:
            if exc.code != "PROFILE_LOCKED":
                raise

    with db.session() as conn:
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        refreshed = _fetch_account_rows(conn, account_id=account_id)[0]
        acc_data = _serialize_account_row(refreshed, prov_map)

    return {
        "account": acc_data,
        "already_running": already_running,
        "launched": launched_now,
        "evicted": evicted,
        "warm_pool_limit": pool_limit,
    }


def try_fast_dock_focus(
    account_id: str,
    bounds: dict[str, Any] | None = None,
    *,
    force_bounds: bool = False,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any] | None:
    """Ultra-fast (<5ms) main-thread path when switching to an already-docked warm profile.

    Calling macOS AppKit ``NSRunningApplication.activateWithOptions:`` on a worker thread
    incurs a 1000ms RunLoop stall, whereas on the main asyncio thread it completes in <1ms.
    Returns ``None`` if cold launch or CDP bounds alignment is needed.
    """
    if force_bounds:
        return None
    t0 = time.monotonic()
    norm_bounds = _normalize_dock_bounds(bounds)
    bounds_key = (
        (norm_bounds["left"], norm_bounds["top"], norm_bounds["width"], norm_bounds["height"])
        if norm_bounds
        else None
    )

    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, account_id=account_id)
        if not rows:
            raise KeyError("AI 账号不存在")
        target_row = rows[0]
        target_profile_id = str(target_row["profile_id"])
        if allowed_profile_ids is not None and target_profile_id not in allowed_profile_ids:
            raise PermissionError("无权操作该账号对应的浏览器窗口")
        if str(target_row["profile_status"] or "") != "running":
            return None
        with _WARM_POOL_LOCK:
            cached_key = _DOCKED_BOUNDS_CACHE.get(target_profile_id)
            if norm_bounds and cached_key != bounds_key:
                return None
            _WARM_POOL_LRU[account_id] = time.monotonic()
            _WARM_POOL_LRU.move_to_end(account_id)
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        acc_data = _serialize_account_row(target_row, prov_map)

    profile_dir = config.stored_profile_directory(target_profile_id, str(target_row["user_data_dir"]))
    pos_res = window_manager.position_and_focus_profile_window(
        profile_dir,
        norm_bounds,
        apply_bounds=False,
    )
    settings = get_plugin_settings()
    return {
        "account": acc_data,
        "already_running": True,
        "launched": False,
        "evicted": [],
        "warm_pool_limit": int(settings["warm_pool_limit"]),
        "bounds_applied": False,
        "focused": bool(pos_res.get("focused")),
        "bounds": norm_bounds,
        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
    }


def get_account_profile_dir(account_id: str) -> Path | None:
    """Resolve the stored profile directory path for ``account_id``."""
    with db.session() as conn:
        ensure_tables(conn)
        row = conn.execute(
            "SELECT a.profile_id, p.user_data_dir FROM ext_ai_accounts a "
            "JOIN profiles p ON p.id = a.profile_id WHERE a.id = ?",
            (account_id,),
        ).fetchone()
    if row is None:
        return None
    return config.stored_profile_directory(str(row["profile_id"]), str(row["user_data_dir"]))


def dock_account_window(
    account_id: str,
    bounds: dict[str, Any] | None = None,
    *,
    force_bounds: bool = False,
    defer_focus: bool = False,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Launch (if needed), snap to the docked right-pane rectangle, and raise a true Chromium window.

    Warm switches to an already-docked profile skip CDP entirely and invoke fast in-process
    OS activation (<5ms on the main thread), giving zero-latency native rendering and input.
    """
    t0 = time.monotonic()
    norm_bounds = _normalize_dock_bounds(bounds)
    bounds_key = (
        (norm_bounds["left"], norm_bounds["top"], norm_bounds["width"], norm_bounds["height"])
        if norm_bounds
        else None
    )

    target_row, already_running, evicted, pool_limit = _prepare_warm_pool_slot(
        account_id,
        allowed_profile_ids=allowed_profile_ids,
    )
    target_profile_id = str(target_row["profile_id"])
    profile_dir = config.stored_profile_directory(target_profile_id, str(target_row["user_data_dir"]))

    # Stop any live screencast relay on this profile so docked true-window mode uses zero projection CPU.
    live_view.live_manager.stop(target_profile_id)

    launched_now = False
    if not already_running:
        with _WARM_POOL_LOCK:
            _DOCKED_BOUNDS_CACHE.pop(target_profile_id, None)
        try:
            launcher.launch(target_profile_id, background=False)
            launched_now = True
        except launcher.LaunchError as exc:
            if exc.code != "PROFILE_LOCKED":
                raise
        if norm_bounds:
            # Wait briefly for Chromium's DevToolsActivePort so first-launch bounds snap cleanly.
            deadline = time.monotonic() + 6.0
            port_file = profile_dir / "DevToolsActivePort"
            while time.monotonic() < deadline and not port_file.is_file():
                time.sleep(0.1)

    with _WARM_POOL_LOCK:
        cached_key = _DOCKED_BOUNDS_CACHE.get(target_profile_id)
    need_bounds = bool(norm_bounds) and (launched_now or force_bounds or cached_key != bounds_key)

    pos_kwargs: dict[str, Any] = {"apply_bounds": need_bounds, "timeout": 4.0}
    if defer_focus:
        pos_kwargs["focus"] = False
    pos_res = window_manager.position_and_focus_profile_window(
        profile_dir,
        norm_bounds,
        **pos_kwargs,
    )
    # On a fresh launch, the first page target can appear a few hundred ms after DevToolsActivePort.
    if need_bounds and launched_now and not pos_res.get("bounds_applied"):
        for _ in range(3):
            time.sleep(0.25)
            retry_kwargs: dict[str, Any] = {"apply_bounds": True, "timeout": 3.0}
            if defer_focus:
                retry_kwargs["focus"] = False
            pos_res = window_manager.position_and_focus_profile_window(
                profile_dir,
                norm_bounds,
                **retry_kwargs,
            )
            if pos_res.get("bounds_applied"):
                break

    if pos_res.get("bounds_applied") and bounds_key is not None:
        with _WARM_POOL_LOCK:
            _DOCKED_BOUNDS_CACHE[target_profile_id] = bounds_key

    with db.session() as conn:
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        refreshed = _fetch_account_rows(conn, account_id=account_id)[0]
        acc_data = _serialize_account_row(refreshed, prov_map)

    return {
        "account": acc_data,
        "already_running": already_running,
        "launched": launched_now,
        "evicted": evicted,
        "warm_pool_limit": pool_limit,
        "bounds_applied": bool(pos_res.get("bounds_applied")),
        "focused": bool(pos_res.get("focused")),
        "bounds": pos_res.get("bounds") or norm_bounds,
        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
    }


def release_warm_pool(
    *,
    keep_account_id: str = "",
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Gracefully stop running background sessions belonging to AI Hub accounts."""
    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, provider_id="all")

    stopped_items: list[dict[str, str]] = []
    for r in rows:
        aid = str(r["id"])
        pid = str(r["profile_id"])
        if keep_account_id and aid == keep_account_id:
            continue
        if allowed_profile_ids is not None and pid not in allowed_profile_ids:
            continue
        if str(r["profile_status"] or "") != "running":
            continue
        if _stop_profile_sessions(pid):
            stopped_items.append(
                {
                    "account_id": aid,
                    "profile_id": pid,
                    "display_name": str(r["alias"] or r["email"] or r["profile_name"] or aid),
                }
            )
        with _WARM_POOL_LOCK:
            _WARM_POOL_LRU.pop(aid, None)

    return {"released": len(stopped_items), "items": stopped_items}


# ---------------------------------------------------------------------------
# Cookie Header / JSON / Netscape flexible parser
# ---------------------------------------------------------------------------


def _parse_cookie_input(raw: Any, provider: provider_catalog.ProviderSpec) -> tuple[list[dict[str, Any]], str]:
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return [], "empty"
        # First try Moltskin's standard parser (JSON / storage_state / Netscape / base64)
        try:
            return cookie_store.parse_payload(stripped)
        except cookie_store.CookieImportError:
            pass
        # Fallback: raw HTTP `Cookie: a=1; b=2` header format pasted from DevTools / MAAM
        if "=" in stripped and "\n" not in stripped:
            header_body = stripped[7:].strip() if stripped.lower().startswith("cookie:") else stripped
            host = (urlparse(provider.entry_url).hostname or "").lower()
            if not host:
                raise cookie_store.CookieImportError("无法解析该平台默认 Cookie 域名")
            domain = "." + host.removeprefix("www.")
            items: list[dict[str, Any]] = []
            for part in header_body.split(";"):
                seg = part.strip()
                if not seg or "=" not in seg:
                    continue
                k, v = seg.split("=", 1)
                k = k.strip()
                if not k:
                    continue
                items.append(
                    {
                        "name": k,
                        "value": v.strip(),
                        "domain": domain,
                        "path": "/",
                        "secure": provider.entry_url.startswith("https://"),
                        "httpOnly": False,
                        "sameSite": "lax",
                        "expires": -1,
                    }
                )
            if items:
                return cookie_store.parse_payload(items)
        raise cookie_store.CookieImportError("无法识别此 Cookie 内容（支持 JSON、Netscape 或 Cookie 请求头格式）")
    return cookie_store.parse_payload(raw)


# ---------------------------------------------------------------------------
# Serialization & Availability Scoring (Smart Switch & Quota Sort)
# ---------------------------------------------------------------------------


def _effective_probe_auth_state(probe: quota_probes.ProbeResult, previous_auth_state: str | None = None) -> str:
    """Resolve persisted auth_state without falsely marking never-logged-in accounts as logged_out.

    - Brand-new / never-logged-in 0-Cookie accounts stay in ``unknown`` ("待登录").
    - Previously ``authenticated`` or already ``logged_out`` accounts that now have 0 cookies
      transition to (or remain in) ``logged_out`` ("登录已失效").
    """
    if probe.cookie_count == 0 and probe.auth_state in ("unknown", "logged_out"):
        if previous_auth_state in ("authenticated", "logged_out"):
            return "logged_out"
        return "unknown"
    return probe.auth_state


def _format_cookie_expiry_meta(expires_at: float | None, session_only: bool, cookie_count: int, now_ts: float) -> dict[str, Any]:
    if cookie_count <= 0:
        return {"tone": "none", "short": "未检测到 Cookie", "expired": False, "expiring_soon": False}
    if expires_at is not None and expires_at > 0:
        diff = expires_at - now_ts
        if diff <= 0:
            return {"tone": "expired", "short": "Cookie 已过期", "expired": True, "expiring_soon": True}
        days = int(diff // 86400)
        hours = int((diff % 86400) // 3600)
        mins = max(1, int((diff % 3600) // 60))
        if days >= 365:
            short = f"Cookie 约 {days / 365:.1f}".rstrip("0").rstrip(".") + " 年"
        elif days >= 1:
            short = f"Cookie 剩 {days} 天"
        elif hours >= 1:
            short = f"Cookie 剩 {hours} 小时"
        else:
            short = f"Cookie 剩 {mins} 分钟"
        tone = "critical" if diff <= 86400 else ("warn" if diff <= 7 * 86400 else "normal")
        return {
            "tone": tone,
            "short": short,
            "expired": False,
            "expiring_soon": diff <= 7 * 86400,
        }
    if session_only:
        return {"tone": "session", "short": "仅本次会话有效", "expired": False, "expiring_soon": False}
    return {"tone": "normal", "short": f"{cookie_count} 条 Cookie", "expired": False, "expiring_soon": False}


def _has_extra_quota(provider_id: str, detail: dict[str, Any] | None) -> bool:
    if not isinstance(detail, dict):
        return False
    # Secondary usage windows are concurrent limits, not spendable top-ups.
    # The ChatGPT parser attaches credits to the window note when both exist.
    if provider_id in {"claude", "hark"}:
        return False
    if provider_id == "chatgpt" and detail.get("extra_label") != "Credits":
        return "Credits" in (detail.get("extra_subtext") or "")
    if not detail.get("extra_label") and not detail.get("extra_value"):
        return False
    ep = detail.get("extra_used_percent")
    if isinstance(ep, (int, float)) and ep >= 100:
        return False
    ev = str(detail.get("extra_value") or "")
    if "已用尽" in ev or "已限额" in ev:
        return False
    return True


def _serialize_account_row(
    row: sqlite3.Row,
    provider_map: dict[str, provider_catalog.ProviderSpec],
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    now = now_ts if now_ts is not None else time.time()
    pid_key = str(row["provider_id"])
    prov = provider_map.get(pid_key)
    try:
        detail = json.loads(row["quota_detail_json"] or "{}")
        if not isinstance(detail, dict):
            detail = {}
    except ValueError:
        detail = {}

    cookie_exp = float(row["cookie_expires_at"]) if row["cookie_expires_at"] is not None else None
    cookie_sess = bool(row["cookie_session_only"])
    cookie_cnt = int(row["cookie_count"] or 0)
    cookie_meta = _format_cookie_expiry_meta(cookie_exp, cookie_sess, cookie_cnt, now)

    cd_until = float(row["cooldown_until"]) if row["cooldown_until"] is not None else None
    cd_rem = max(0, int(round(cd_until - now))) if cd_until and cd_until > now else 0

    rem_pct = row["quota_remaining_percent"]
    used_pct = row["quota_used_percent"]
    if used_pct is None and isinstance(detail.get("plan_used_percent"), (int, float)):
        used_pct = int(detail["plan_used_percent"])
    if rem_pct is None and used_pct is not None:
        rem_pct = max(0, min(100, 100 - int(used_pct)))

    # Keep the gauge, reset time, overview alerts and smart-switch ranking on
    # the same usage window. The drawer still shows both original meters.
    window_label = str(detail.get("plan_label") or "")
    reset = str(row["reset_text"] or detail.get("plan_subtext") or "")
    primary = detail.get("plan_used_percent")
    secondary = detail.get("extra_used_percent")
    if (
        pid_key in {"chatgpt", "claude", "hark"}
        and isinstance(primary, (int, float))
        and isinstance(secondary, (int, float))
        and secondary > primary
    ):
        window_label = str(detail.get("extra_label") or "")
        reset = str(detail.get("extra_subtext") or "").split(" · ", 1)[0]
        if "Credits" in reset:
            reset = ""
        used_pct = min(100, int(secondary))
        rem_pct = 100 - used_pct
    if pid_key == "cue" and reset.startswith(("余", "剩余", "总可用")):
        reset = ""

    extra_avail = _has_extra_quota(pid_key, detail)
    exhausted = (rem_pct is not None and int(rem_pct) <= 0 and not extra_avail)

    fp_mode = str(row["ai_fp_mode"] or ("isolated_persona" if int(row["chromium_canvas_noise"] or 0) else "pure_native"))
    display_label = str(row["alias"] or row["email"] or row["profile_name"] or row["id"]).strip()

    return {
        "id": str(row["id"]),
        "profile_id": str(row["profile_id"]),
        "profile_name": str(row["profile_name"] or ""),
        "profile_status": str(row["profile_status"] or "ready"),
        "hibernated": bool(row["hibernated_at"]),
        "provider_id": pid_key,
        "provider_name": prov.name if prov else pid_key,
        "provider_short": prov.short_name if prov else pid_key,
        "provider_color": prov.color if prov else "#6366f1",
        "provider_icon": prov.icon if prov else "ai-generic",
        "entry_url": prov.entry_url if prov else "",
        "supports_protocol_quota": bool(prov.supports_protocol_quota) if prov else False,
        "alias": str(row["alias"] or ""),
        "display_name": display_label,
        "email": str(row["email"] or ""),
        "avatar_url": str(row["avatar_url"] or ""),
        "run_mode": str(row["run_mode"] or "web"),
        "pinned": bool(row["pinned"]),
        "sort_order": int(row["sort_order"] or 0),
        "auth_state": str(row["auth_state"] or "unknown"),
        "quota_text": str(row["quota_text"] or ""),
        "quota_used_percent": int(used_pct) if used_pct is not None else None,
        "quota_remaining_percent": int(rem_pct) if rem_pct is not None else None,
        "quota_detail": detail if detail else None,
        "quota_window_label": window_label,
        "reset_text": reset,
        "exhausted": exhausted,
        "has_extra_quota": extra_avail,
        "cookie_expires_at": cookie_exp,
        "cookie_session_only": cookie_sess,
        "cookie_count": cookie_cnt,
        "cookie_expiry": cookie_meta,
        "cooldown_until": cd_until if cd_rem > 0 else None,
        "cooldown_remaining_secs": cd_rem,
        "proxy_id": str(row["proxy_id"] or ""),
        "proxy_name": str(row["proxy_name"] or ""),
        "proxy_country": str(row["proxy_country"] or ""),
        "proxy_exit_ip": str(row["proxy_exit_ip"] or ""),
        "proxy_latency": row["proxy_latency"],
        "proxy_status": str(row["proxy_status"] or ""),
        "browser_timezone": str(row["browser_timezone"] or ""),
        "browser_language": str(row["browser_language"] or ""),
        "webrtc_policy": str(row["webrtc_policy"] or "standard"),
        "fp_mode": fp_mode,
        "last_sync_at": str(row["last_sync_at"] or ""),
        "last_error": str(row["last_error"] or ""),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def _can_switch_to(acc: dict[str, Any]) -> bool:
    return (
        acc["auth_state"] == "authenticated"
        and not acc["last_error"]
        and not acc["cookie_expiry"]["expired"]
        and not acc["exhausted"]
        and acc["cooldown_remaining_secs"] == 0
    )


def availability_sort_key(acc: dict[str, Any]) -> tuple[Any, ...]:
    """Deterministic sort key: lower tuple sorts FIRST (higher availability)."""
    auth = str(acc.get("auth_state") or "unknown")
    auth_rank = {"authenticated": 0, "unknown": 1, "error": 2, "logged_out": 3}.get(auth, 2)
    exhausted_rank = 1 if acc.get("exhausted") else 0
    cooldown_rank = 1 if int(acc.get("cooldown_remaining_secs") or 0) > 0 else 0
    cookie_expired_rank = 1 if (acc.get("cookie_expiry") or {}).get("expired") else 0

    rem = acc.get("quota_remaining_percent")
    extra_bonus = 0 if acc.get("has_extra_quota") else 1
    running_bonus = 0 if acc.get("profile_status") == "running" else 1
    pinned_bonus = 0 if acc.get("pinned") else 1
    return (
        exhausted_rank,
        cooldown_rank,
        auth_rank,
        cookie_expired_rank,
        rem is None,
        -(rem or 0),
        extra_bonus,
        running_bonus,
        pinned_bonus,
        int(acc.get("sort_order") or 0),
        str(acc.get("id") or ""),
    )


def _fetch_account_rows(
    conn: sqlite3.Connection,
    *,
    provider_id: str = "all",
    account_id: str = "",
) -> list[sqlite3.Row]:
    ensure_tables(conn)
    ai_web_ops._ensure_ai_table(conn)
    clauses: list[str] = []
    params: list[Any] = []
    if account_id:
        clauses.append("a.id = ?")
        params.append(account_id)
    elif provider_id and provider_id != "all":
        clauses.append("a.provider_id = ?")
        params.append(provider_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return conn.execute(
        f"""
        SELECT a.*,
               p.name AS profile_name,
               p.status AS profile_status,
               p.hibernated_at,
               p.proxy_id,
               p.browser_timezone,
               p.browser_language,
               p.webrtc_policy,
               p.chromium_canvas_noise,
               p.user_data_dir,
               p.chromium_user_agent,
               px.name AS proxy_name,
               px.country AS proxy_country,
               px.exit_ip AS proxy_exit_ip,
               px.latency_ms AS proxy_latency,
               px.status AS proxy_status,
               aw.fp_mode AS ai_fp_mode
          FROM ext_ai_accounts a
          JOIN profiles p ON p.id = a.profile_id
          LEFT JOIN proxies px ON px.id = p.proxy_id
          LEFT JOIN ai_web_guards aw ON aw.profile_id = p.id
          {where}
         ORDER BY a.pinned DESC, a.sort_order ASC, a.created_at ASC, a.id ASC
        """,
        tuple(params),
    ).fetchall()


def _collect_alerts(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for acc in accounts:
        if acc["auth_state"] == "logged_out":
            alerts.append(
                {
                    "account_id": acc["id"],
                    "provider_id": acc["provider_id"],
                    "provider_short": acc["provider_short"],
                    "display_name": acc["display_name"],
                    "severity": "danger",
                    "kind": "logged_out",
                    "message": "登录态已失效，请重新登录或更新 Cookie",
                }
            )
        elif acc["exhausted"]:
            alerts.append(
                {
                    "account_id": acc["id"],
                    "provider_id": acc["provider_id"],
                    "provider_short": acc["provider_short"],
                    "display_name": acc["display_name"],
                    "severity": "danger",
                    "kind": "exhausted",
                    "message": f"额度已用尽{(' · ' + acc['reset_text']) if acc['reset_text'] else ''}",
                }
            )
        elif acc["quota_remaining_percent"] is not None and acc["quota_remaining_percent"] < 20:
            alerts.append(
                {
                    "account_id": acc["id"],
                    "provider_id": acc["provider_id"],
                    "provider_short": acc["provider_short"],
                    "display_name": acc["display_name"],
                    "severity": "warn",
                    "kind": "low_quota",
                    "message": f"剩余额度偏低（余 {acc['quota_remaining_percent']}%）",
                }
            )
        ce = acc.get("cookie_expiry") or {}
        if acc["auth_state"] != "unknown":
            if ce.get("expired"):
                alerts.append(
                    {
                        "account_id": acc["id"],
                        "provider_id": acc["provider_id"],
                        "provider_short": acc["provider_short"],
                        "display_name": acc["display_name"],
                        "severity": "danger",
                        "kind": "cookie_expired",
                        "message": "Cookie 已过期",
                    }
                )
            elif ce.get("expiring_soon"):
                alerts.append(
                    {
                        "account_id": acc["id"],
                        "provider_id": acc["provider_id"],
                        "provider_short": acc["provider_short"],
                        "display_name": acc["display_name"],
                        "severity": "warn",
                        "kind": "cookie_expiring",
                        "message": str(ce.get("short") or "Cookie 即将过期"),
                    }
                )
        if acc["cooldown_remaining_secs"] > 0:
            mins = max(1, (acc["cooldown_remaining_secs"] + 59) // 60)
            alerts.append(
                {
                    "account_id": acc["id"],
                    "provider_id": acc["provider_id"],
                    "provider_short": acc["provider_short"],
                    "display_name": acc["display_name"],
                    "severity": "warn",
                    "kind": "cooldown",
                    "message": f"冷却中（约 {mins} 分钟后恢复）",
                }
            )
    return alerts


def get_account_profile_id(account_id: str) -> str | None:
    """Return the bound Moltskin ``profile_id`` for an AI account, or ``None`` if absent."""
    with db.session() as conn:
        ensure_tables(conn)
        row = conn.execute("SELECT profile_id FROM ext_ai_accounts WHERE id = ?", (account_id,)).fetchone()
    return str(row["profile_id"]) if row is not None else None


def list_workspace_state(
    provider_id: str = "all",
    query: str = "",
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    now = time.time()
    with db.session() as conn:
        ensure_tables(conn)
        provs = provider_catalog.list_all_providers(conn)
        prov_map = {p.id: p for p in provs}
        all_rows = _fetch_account_rows(conn, provider_id="all")

    if allowed_profile_ids is not None:
        all_rows = [r for r in all_rows if str(r["profile_id"]) in allowed_profile_ids]

    all_accounts = [_serialize_account_row(r, prov_map, now_ts=now) for r in all_rows]
    counts: dict[str, int] = {p.id: 0 for p in provs}
    for acc in all_accounts:
        counts[acc["provider_id"]] = counts.get(acc["provider_id"], 0) + 1

    q = (query or "").strip().lower()
    filtered: list[dict[str, Any]] = []
    for acc in all_accounts:
        if provider_id and provider_id != "all" and acc["provider_id"] != provider_id:
            continue
        if q:
            hay = " ".join(
                [
                    acc["display_name"],
                    acc["email"],
                    acc["profile_name"],
                    acc["provider_name"],
                    acc["provider_short"],
                    acc["proxy_name"],
                    acc["proxy_exit_ip"],
                    acc["proxy_country"],
                ]
            ).lower()
            if q not in hay:
                continue
        filtered.append(acc)

    alerts = _collect_alerts(all_accounts)
    healthy_count = sum(_can_switch_to(a) for a in all_accounts)
    running_count = sum(1 for a in all_accounts if a["profile_status"] == "running")

    return {
        "providers": [p.to_dict(count=counts.get(p.id, 0)) for p in provs],
        "accounts": filtered,
        "total_accounts": len(all_accounts),
        "stats": {
            "total": len(all_accounts),
            "running": running_count,
            "authenticated": sum(1 for a in all_accounts if a["auth_state"] == "authenticated"),
            "healthy": healthy_count,
            "exhausted": sum(1 for a in all_accounts if a["exhausted"]),
            "alerts": len(alerts),
        },
        "alerts": alerts,
        "settings": get_plugin_settings(),
    }


def get_overview(*, allowed_profile_ids: frozenset[str] | None = None) -> dict[str, Any]:
    state = list_workspace_state(provider_id="all", query="", allowed_profile_ids=allowed_profile_ids)
    by_provider: list[dict[str, Any]] = []
    for prov in state["providers"]:
        accs = [a for a in state["accounts"] if a["provider_id"] == prov["id"]]
        if not accs:
            continue
        known_rems = [a["quota_remaining_percent"] for a in accs if a["quota_remaining_percent"] is not None]
        avg_rem = round(sum(known_rems) / len(known_rems)) if known_rems else None
        by_provider.append(
            {
                "provider_id": prov["id"],
                "name": prov["name"],
                "short_name": prov["short_name"],
                "color": prov["color"],
                "total": len(accs),
                "running": sum(1 for a in accs if a["profile_status"] == "running"),
                "authenticated": sum(1 for a in accs if a["auth_state"] == "authenticated"),
                "exhausted": sum(1 for a in accs if a["exhausted"]),
                "avg_remaining_percent": avg_rem,
            }
        )
    return {
        "stats": state["stats"],
        "by_provider": by_provider,
        "alerts": state["alerts"],
    }


# ---------------------------------------------------------------------------
# Account CRUD & Profile Provisioning
# ---------------------------------------------------------------------------


def create_account(payload: dict[str, Any]) -> dict[str, Any]:
    raw_provider_id = str(payload.get("provider_id") or "chatgpt").strip().lower()
    alias = str(payload.get("alias") or payload.get("name") or "").strip()[:120]
    existing_profile_id = str(payload.get("profile_id") or "").strip()
    proxy_id = str(payload.get("proxy_id") or "").strip() or None
    timezone_str = str(payload.get("timezone") or "").strip()
    fp_mode = "isolated_persona" if payload.get("fp_mode") == "isolated_persona" else "pure_native"
    run_mode = "protocol" if payload.get("run_mode") == "protocol" else "web"
    raw_cookies = payload.get("cookies")
    ts = db.now()

    with db.session() as conn:
        ensure_tables(conn)
        ai_web_ops._ensure_ai_table(conn)
        prov = provider_catalog.resolve_provider(conn, raw_provider_id)
        if prov is None:
            raise ValueError(f"不支持的 AI 平台：{raw_provider_id}")

        parsed_cookies: list[dict[str, Any]] = []
        if raw_cookies not in (None, ""):
            parsed_cookies, _ = _parse_cookie_input(raw_cookies, prov)

        if existing_profile_id:
            prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (existing_profile_id,)).fetchone()
            if prof is None:
                raise ValueError("所选浏览器窗口不存在")
            dup = conn.execute(
                "SELECT id FROM ext_ai_accounts WHERE profile_id = ? AND provider_id = ?",
                (existing_profile_id, prov.id),
            ).fetchone()
            if dup is not None:
                raise ValueError(f"该浏览器窗口已绑定到 {prov.short_name}")
            if parsed_cookies and str(prof["status"] or "") == "running":
                raise ValueError("请先关闭目标浏览器窗口再导入 Cookie")
            profile_id = existing_profile_id
            profile_dir = config.stored_profile_directory(profile_id, str(prof["user_data_dir"]))
            if not alias:
                alias = str(prof["account_username"] or prof["name"] or prov.short_name).strip()
        else:
            px_country = ""
            px_tz = ""
            if proxy_id:
                px_row = conn.execute("SELECT country, timezone FROM proxies WHERE id = ?", (proxy_id,)).fetchone()
                if px_row is None:
                    raise ValueError("所选代理不存在")
                px_country = str(px_row["country"] or "").strip()
                px_tz = str(px_row["timezone"] or "").strip()

            existing_hw = chromium_presets.load_existing_hardware_signatures(conn)
            preset = chromium_presets.generate_chromium_preset(
                "auto",
                proxy_country=px_country,
                proxy_timezone=timezone_str or px_tz,
                exclude_signatures=existing_hw or None,
            )
            eff_lang = str(preset.get("browser_language") or ("zh-CN" if not prov.overseas else "en-US"))
            eff_tz = timezone_str or str(preset.get("browser_timezone") or ("Asia/Shanghai" if not prov.overseas else "America/Los_Angeles"))
            if not px_country and not timezone_str:
                eff_lang = "zh-CN" if not prov.overseas else "en-US"
                eff_tz = "Asia/Shanghai" if not prov.overseas else "America/Los_Angeles"

            use_noise = 1 if fp_mode == "isolated_persona" else 0
            profile_id = f"pf_{os.urandom(6).hex()}"
            desired_name = alias or f"{prov.short_name}"
            prof_name = db.available_profile_name(conn, desired_name)
            profile_dir = config.PROFILES_DIR / profile_id
            profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            next_ord = int(conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM profiles").fetchone()[0])

            grp = conn.execute(
                "SELECT id FROM groups WHERE id = ? OR name = ?",
                (ai_web_ops.AI_WEB_GROUP_ID, ai_web_ops.AI_WEB_GROUP_NAME),
            ).fetchone()
            if grp is None:
                conn.execute(
                    "INSERT OR IGNORE INTO groups(id, name, parent_id, sort_order, created_at, updated_at) "
                    "VALUES (?, ?, NULL, 28, ?, ?)",
                    (ai_web_ops.AI_WEB_GROUP_ID, ai_web_ops.AI_WEB_GROUP_NAME, ts, ts),
                )
                grp = conn.execute("SELECT id FROM groups WHERE id = ?", (ai_web_ops.AI_WEB_GROUP_ID,)).fetchone()
            gid = str(grp["id"]) if grp else None

            social_plat = prov.id if prov.id in social_accounts.SOCIAL_PLATFORMS else "custom"
            conn.execute(
                """
                INSERT INTO profiles (
                  id, name, group_id, proxy_id, tags, remark, os, engine,
                  chromium_platform, chromium_user_agent, chromium_webgl,
                  chromium_screen, browser_window_size,
                  browser_language, browser_timezone, locale_auto,
                  geolocation, webrtc_policy,
                  chromium_hardware_concurrency, chromium_device_memory,
                  chromium_canvas_noise, chromium_audio_noise,
                  startup_page, startup_urls, social_platform,
                  sort_order, user_data_dir, status, created_at, updated_at
                ) VALUES (
                  ?, ?, ?, ?, ?, ?, 'native', 'chromium',
                  ?, ?, ?,
                  ?, ?,
                  ?, ?, ?,
                  'auto', 'proxy',
                  ?, ?,
                  ?, ?,
                  'custom', ?, ?,
                  ?, ?, 'ready', ?, ?
                )
                """,
                (
                    profile_id,
                    prof_name,
                    gid,
                    proxy_id,
                    json.dumps([prov.short_name, "AI多账号"], ensure_ascii=False),
                    f"{prov.name} 隔离账号（AI 多账号与额度插件）",
                    preset["chromium_platform"],
                    preset["chromium_user_agent"],
                    preset["chromium_webgl"],
                    preset["chromium_screen"],
                    preset["browser_window_size"],
                    eff_lang,
                    eff_tz,
                    0 if timezone_str else 1,
                    preset["chromium_hardware_concurrency"],
                    preset["chromium_device_memory"],
                    use_noise,
                    use_noise,
                    json.dumps([prov.entry_url], ensure_ascii=False),
                    social_plat,
                    next_ord,
                    str(profile_dir),
                    ts,
                    ts,
                ),
            )
            conn.execute(
                "INSERT OR REPLACE INTO profile_modules(profile_id, module) VALUES (?, 'ai_web')",
                (profile_id,),
            )
            if prov.id in ai_web_ops.AI_WEB_CATALOG:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, updated_at)
                    VALUES (?, ?, ?, 0, '', ?, ?)
                    """,
                    (profile_id, prov.id, fp_mode, preset["template_label"], ts),
                )
            if not alias:
                alias = prof_name

        if parsed_cookies:
            with cookie_store.pending_lock(profile_dir):
                cookie_store.write_cookies(profile_dir, parsed_cookies, mode="merge", engine="chromium")

        # Analyze stored cookies immediately for initial auth & expiry metadata
        prof_row_dict = dict(conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone())
        init_probe = quota_probes.probe_account(prof_row_dict, None, prov, allow_network=False)

        account_id = f"aia_{os.urandom(6).hex()}"
        next_sort = int(
            conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM ext_ai_accounts WHERE provider_id = ?",
                (prov.id,),
            ).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO ext_ai_accounts (
              id, profile_id, provider_id, alias, email, run_mode, pinned, sort_order,
              auth_state, cookie_expires_at, cookie_session_only, cookie_count,
              created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                profile_id,
                prov.id,
                alias,
                alias if "@" in alias else "",
                run_mode,
                next_sort,
                _effective_probe_auth_state(init_probe, None),
                init_probe.cookie_expires_at,
                1 if init_probe.cookie_session_only else 0,
                init_probe.cookie_count,
                ts,
                ts,
            ),
        )
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        row = _fetch_account_rows(conn, account_id=account_id)[0]
        result = _serialize_account_row(row, prov_map)

    db.log("ai_accounts.create", profile_id, {"account_id": account_id, "provider_id": raw_provider_id})
    return result


def discover_existing_profiles(*, allowed_profile_ids: frozenset[str] | None = None) -> dict[str, Any]:
    """Scan existing Moltskin profiles tagged with AI platforms/URLs and link unlinked ones."""
    ts = db.now()
    linked: list[dict[str, Any]] = []
    with db.session() as conn:
        ensure_tables(conn)
        provs = provider_catalog.list_all_providers(conn)
        prov_map = {p.id: p for p in provs}
        existing_pairs = {
            (str(r["profile_id"]), str(r["provider_id"]))
            for r in conn.execute("SELECT profile_id, provider_id FROM ext_ai_accounts").fetchall()
        }
        profiles = conn.execute("SELECT * FROM profiles ORDER BY sort_order ASC, created_at ASC").fetchall()
        for prof in profiles:
            pid = str(prof["id"])
            if allowed_profile_ids is not None and pid not in allowed_profile_ids:
                continue
            urls: list[str] = []
            try:
                raw_urls = json.loads(prof["startup_urls"] or "[]")
                if isinstance(raw_urls, list):
                    urls = [str(u) for u in raw_urls]
            except ValueError:
                pass
            inferred = provider_catalog.infer_provider_from_url_or_platform(str(prof["social_platform"] or ""), urls)
            if not inferred or inferred not in prov_map:
                continue
            if (pid, inferred) in existing_pairs:
                continue
            prov = prov_map[inferred]
            init_probe = quota_probes.probe_account(dict(prof), None, prov, allow_network=False)
            acc_id = f"aia_{os.urandom(6).hex()}"
            next_sort = int(
                conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM ext_ai_accounts WHERE provider_id = ?",
                    (inferred,),
                ).fetchone()[0]
            )
            alias = str(prof["account_username"] or prof["name"] or prov.short_name).strip()
            conn.execute(
                """
                INSERT INTO ext_ai_accounts (
                  id, profile_id, provider_id, alias, email, run_mode, pinned, sort_order,
                  auth_state, cookie_expires_at, cookie_session_only, cookie_count,
                  created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'web', 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    acc_id,
                    pid,
                    inferred,
                    alias,
                    alias if "@" in alias else "",
                    next_sort,
                    _effective_probe_auth_state(init_probe, None),
                    init_probe.cookie_expires_at,
                    1 if init_probe.cookie_session_only else 0,
                    init_probe.cookie_count,
                    ts,
                    ts,
                ),
            )
            existing_pairs.add((pid, inferred))
            linked.append({"id": acc_id, "profile_id": pid, "provider_id": inferred, "alias": alias})

    return {"discovered": len(linked), "items": linked}


def update_account(account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    ts = db.now()
    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, account_id=account_id)
        if not rows:
            raise KeyError("AI 账号不存在")
        cur = rows[0]
        profile_id = str(cur["profile_id"])
        prov = provider_catalog.resolve_provider(conn, str(cur["provider_id"]))
        if prov is None:
            raise KeyError("关联平台不存在")

        new_alias = str(payload["alias"]).strip()[:120] if "alias" in payload else str(cur["alias"] or "")
        new_run_mode = str(payload["run_mode"]) if payload.get("run_mode") in ("web", "protocol") else str(cur["run_mode"] or "web")
        new_pinned = (1 if payload["pinned"] else 0) if "pinned" in payload else int(cur["pinned"] or 0)

        # Optional proxy / timezone update on underlying Moltskin profile
        prof_updates: list[str] = []
        prof_params: list[Any] = []
        if "proxy_id" in payload:
            px_val = str(payload.get("proxy_id") or "").strip() or None
            if px_val:
                if conn.execute("SELECT 1 FROM proxies WHERE id = ?", (px_val,)).fetchone() is None:
                    raise ValueError("所选代理不存在")
            prof_updates.append("proxy_id = ?")
            prof_params.append(px_val)
        if "timezone" in payload:
            tz_val = str(payload.get("timezone") or "").strip()
            prof_updates.append("browser_timezone = ?")
            prof_params.append(tz_val)
            prof_updates.append("locale_auto = ?")
            prof_params.append(0 if tz_val else 1)
        if prof_updates:
            prof_updates.append("updated_at = ?")
            prof_params.append(ts)
            prof_params.append(profile_id)
            conn.execute(f"UPDATE profiles SET {', '.join(prof_updates)} WHERE id = ?", tuple(prof_params))

        # Optional Cookie import
        cookie_updated = False
        raw_cookies = payload.get("cookies")
        if raw_cookies not in (None, ""):
            if str(cur["profile_status"] or "") == "running":
                raise ValueError("请先关闭该账号对应的浏览器窗口再导入 Cookie")
            parsed_cookies, _ = _parse_cookie_input(raw_cookies, prov)
            if not parsed_cookies:
                raise ValueError("未解析到有效 Cookie")
            pdir = config.stored_profile_directory(profile_id, str(cur["user_data_dir"]))
            mode = "replace" if payload.get("cookie_mode") == "replace" else "merge"
            with cookie_store.pending_lock(pdir):
                cookie_store.write_cookies(pdir, parsed_cookies, mode=mode, engine="chromium")
            cookie_updated = True

        # Optional manual quota / auth update (also handy for platforms without public quota APIs)
        auth_state = str(cur["auth_state"] or "unknown")
        cookie_exp = cur["cookie_expires_at"]
        cookie_sess = int(cur["cookie_session_only"] or 0)
        cookie_cnt = int(cur["cookie_count"] or 0)
        if cookie_updated:
            prof_dict = dict(conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone())
            probe = quota_probes.probe_account(prof_dict, None, prov, allow_network=False)
            auth_state = _effective_probe_auth_state(probe, auth_state)
            cookie_exp = probe.cookie_expires_at
            cookie_sess = 1 if probe.cookie_session_only else 0
            cookie_cnt = probe.cookie_count

        conn.execute(
            """
            UPDATE ext_ai_accounts
               SET alias = ?, run_mode = ?, pinned = ?, auth_state = ?,
                   cookie_expires_at = ?, cookie_session_only = ?, cookie_count = ?, updated_at = ?
             WHERE id = ?
            """,
            (new_alias, new_run_mode, new_pinned, auth_state, cookie_exp, cookie_sess, cookie_cnt, ts, account_id),
        )
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        updated_row = _fetch_account_rows(conn, account_id=account_id)[0]
        return _serialize_account_row(updated_row, prov_map)


def set_pinned(account_id: str, pinned: bool) -> dict[str, Any]:
    return update_account(account_id, {"pinned": bool(pinned)})


def set_cooldown(account_id: str, minutes: int = 15) -> dict[str, Any]:
    ts = db.now()
    cd_until = (time.time() + max(0, int(minutes)) * 60.0) if int(minutes) > 0 else None
    with db.session() as conn:
        ensure_tables(conn)
        cur = conn.execute(
            "UPDATE ext_ai_accounts SET cooldown_until = ?, updated_at = ? WHERE id = ?",
            (cd_until, ts, account_id),
        )
        if cur.rowcount == 0:
            raise KeyError("AI 账号不存在")
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        row = _fetch_account_rows(conn, account_id=account_id)[0]
        return _serialize_account_row(row, prov_map)


def remove_account(account_id: str, *, trash_profile: bool = False) -> dict[str, Any]:
    with db.session() as conn:
        ensure_tables(conn)
        row = conn.execute("SELECT id, profile_id FROM ext_ai_accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise KeyError("AI 账号不存在")
        profile_id = str(row["profile_id"])
        conn.execute("DELETE FROM ext_ai_accounts WHERE id = ?", (account_id,))

    trashed = False
    if trash_profile:
        try:
            recycle.archive(profile_id)
            trashed = True
        except Exception:  # noqa: BLE001
            trashed = False

    db.log("ai_accounts.remove", profile_id, {"account_id": account_id, "trashed_profile": trashed})
    return {"id": account_id, "profile_id": profile_id, "deleted": True, "trashed_profile": trashed}


def clear_session_and_relogin(account_id: str, *, relaunch: bool = True) -> dict[str, Any]:
    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, account_id=account_id)
        if not rows:
            raise KeyError("AI 账号不存在")
        cur = rows[0]
        profile_id = str(cur["profile_id"])
        profile_dir = config.stored_profile_directory(profile_id, str(cur["user_data_dir"]))
        sess_row = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running','stopping') "
            "ORDER BY started_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()

    if sess_row is not None:
        live_view.live_manager.stop(profile_id)
        try:
            launcher.stop(str(sess_row["id"]))
        except Exception:  # noqa: BLE001
            pass

    with cookie_store.pending_lock(profile_dir):
        cookie_store.write_cookies(profile_dir, [], mode="replace", engine="chromium")

    ts = db.now()
    with db.session() as conn:
        conn.execute(
            """
            UPDATE ext_ai_accounts
               SET auth_state = 'logged_out',
                   quota_text = '',
                   quota_used_percent = NULL,
                   quota_remaining_percent = NULL,
                   quota_detail_json = '{}',
                   reset_text = '',
                   cookie_expires_at = NULL,
                   cookie_session_only = 0,
                   cookie_count = 0,
                   cooldown_until = NULL,
                   last_error = '',
                   updated_at = ?
             WHERE id = ?
            """,
            (ts, account_id),
        )
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        row = _fetch_account_rows(conn, account_id=account_id)[0]
        account_data = _serialize_account_row(row, prov_map)

    launched = False
    launch_error = ""
    if relaunch:
        try:
            launcher.launch(profile_id, background=False)
            launched = True
        except Exception as exc:  # noqa: BLE001
            launch_error = str(exc)

    db.log("ai_accounts.clear_session", profile_id, {"account_id": account_id, "relaunched": launched})
    return {"account": account_data, "relaunched": launched, "launch_error": launch_error}


def export_account_cookies(account_id: str, fmt: str = "header") -> dict[str, Any]:
    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, account_id=account_id)
        if not rows:
            raise KeyError("AI 账号不存在")
        cur = rows[0]
        prov = provider_catalog.resolve_provider(conn, str(cur["provider_id"]))
        if prov is None:
            raise KeyError("关联平台不存在")
        prof_row = dict(conn.execute("SELECT * FROM profiles WHERE id = ?", (cur["profile_id"],)).fetchone())

    all_cookies = quota_probes.read_profile_cookies_for_provider(prof_row, prov)
    cinfo = quota_probes.analyze_provider_cookies(all_cookies, prov)
    matched = cinfo["cookies"]
    if fmt == "json":
        text = json.dumps({"cookies": matched}, ensure_ascii=False, indent=2)
    elif fmt == "netscape":
        text = cookie_store.to_netscape(matched)
    else:
        text = str(cinfo["header"] or "")
    return {"count": len(matched), "format": fmt, "text": text}


# ---------------------------------------------------------------------------
# Quota Refresh (Single & Concurrent Batch)
# ---------------------------------------------------------------------------


def refresh_account_quota(account_id: str, *, allow_network: bool = True) -> dict[str, Any]:
    with db.session() as conn:
        ensure_tables(conn)
        rows = _fetch_account_rows(conn, account_id=account_id)
        if not rows:
            raise KeyError("AI 账号不存在")
        cur = rows[0]
        prov = provider_catalog.resolve_provider(conn, str(cur["provider_id"]))
        if prov is None:
            raise KeyError("关联平台不存在")
        prof_row = dict(conn.execute("SELECT * FROM profiles WHERE id = ?", (cur["profile_id"],)).fetchone())
        px_row = None
        if prof_row.get("proxy_id"):
            fetched_px = conn.execute("SELECT * FROM proxies WHERE id = ?", (prof_row["proxy_id"],)).fetchone()
            px_row = dict(fetched_px) if fetched_px else None

    probe = quota_probes.probe_account(prof_row, px_row, prov, allow_network=allow_network)
    ts = db.now()

    with db.session() as conn:
        cur_row = conn.execute("SELECT * FROM ext_ai_accounts WHERE id = ?", (account_id,)).fetchone()
        if cur_row is None:
            raise KeyError("AI 账号不存在")
        email = probe.email or str(cur_row["email"] or "")
        alias = str(cur_row["alias"] or "")
        if probe.email and (not alias or alias == str(prof_row.get("name") or "") or alias == prov.short_name):
            alias = probe.email
        avatar = probe.avatar_url or str(cur_row["avatar_url"] or "")
        eff_auth_state = _effective_probe_auth_state(probe, str(cur_row["auth_state"] or "unknown"))
        detail_json = (
            json.dumps(probe.quota_detail.to_dict(), ensure_ascii=False)
            if probe.quota_detail is not None
            else (str(cur_row["quota_detail_json"] or "{}") if eff_auth_state != "logged_out" else "{}")
        )
        quota_text = probe.quota_text if probe.quota_text else ("" if eff_auth_state == "logged_out" else str(cur_row["quota_text"] or ""))
        used_pct = probe.quota_used_percent if probe.quota_detail is not None else (None if eff_auth_state == "logged_out" else cur_row["quota_used_percent"])
        rem_pct = probe.quota_remaining_percent if probe.quota_detail is not None else (None if eff_auth_state == "logged_out" else cur_row["quota_remaining_percent"])
        reset_text = probe.reset_text if probe.quota_detail is not None else ("" if eff_auth_state == "logged_out" else str(cur_row["reset_text"] or ""))

        conn.execute(
            """
            UPDATE ext_ai_accounts
               SET alias = ?,
                   email = ?,
                   avatar_url = ?,
                   auth_state = ?,
                   quota_text = ?,
                   quota_used_percent = ?,
                   quota_remaining_percent = ?,
                   quota_detail_json = ?,
                   reset_text = ?,
                   cookie_expires_at = ?,
                   cookie_session_only = ?,
                   cookie_count = ?,
                   last_sync_at = ?,
                   last_error = ?,
                   updated_at = ?
             WHERE id = ?
            """,
            (
                alias,
                email,
                avatar,
                eff_auth_state,
                quota_text,
                used_pct,
                rem_pct,
                detail_json,
                reset_text,
                probe.cookie_expires_at,
                1 if probe.cookie_session_only else 0,
                probe.cookie_count,
                ts,
                probe.error[:240],
                ts,
                account_id,
            ),
        )
        prov_map = {p.id: p for p in provider_catalog.list_all_providers(conn)}
        updated = _fetch_account_rows(conn, account_id=account_id)[0]
        return _serialize_account_row(updated, prov_map)


def refresh_all_quotas(
    provider_id: str = "all",
    *,
    allow_network: bool = True,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    with db.session() as conn:
        rows = _fetch_account_rows(conn, provider_id=provider_id)
    if allowed_profile_ids is not None:
        rows = [r for r in rows if str(r["profile_id"]) in allowed_profile_ids]
    ids = [str(r["id"]) for r in rows]
    if not ids:
        return {"refreshed": 0, "failed": 0, "accounts": []}

    results: list[dict[str, Any]] = []
    failed = 0
    max_workers = min(4, len(ids))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(refresh_account_quota, aid, allow_network=allow_network): aid for aid in ids}
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception:  # noqa: BLE001
                failed += 1
    return {"refreshed": len(results), "failed": failed, "accounts": results}


# ---------------------------------------------------------------------------
# Smart Account Switch & Quota Sort
# ---------------------------------------------------------------------------


def smart_switch(
    provider_id: str,
    *,
    exclude_account_id: str = "",
    open_browser: bool = False,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Select the highest-remaining-quota healthy account for ``provider_id``."""
    if not provider_id or provider_id == "all":
        raise ValueError("请选择一个 AI 平台再切号")
    now = time.time()
    with db.session() as conn:
        ensure_tables(conn)
        provs = provider_catalog.list_all_providers(conn)
        prov_map = {p.id: p for p in provs}
        rows = _fetch_account_rows(conn, provider_id=provider_id)

    if allowed_profile_ids is not None:
        rows = [r for r in rows if str(r["profile_id"]) in allowed_profile_ids]

    accounts = [_serialize_account_row(r, prov_map, now_ts=now) for r in rows]
    if not accounts:
        raise ValueError("当前平台暂无可切换的账号")

    eligible = [a for a in accounts if _can_switch_to(a)]
    if not eligible:
        raise ValueError("当前平台暂无可用账号，请检查登录状态、额度或冷却时间")
    # An explicit exclusion requests another account when possible. If the only
    # healthy option is the current account, keep it instead of selecting a broken one.
    alternatives = [a for a in eligible if a["id"] != exclude_account_id]
    chosen = min(alternatives or eligible, key=availability_sort_key)
    switched = chosen["id"] != exclude_account_id

    rem = chosen.get("quota_remaining_percent")
    if not switched:
        reason = "当前账号是该平台唯一可用的账号"
    elif rem == 0 and chosen["has_extra_quota"]:
        reason = "已切换至有额外额度的账号"
    elif rem is not None:
        reason = f"已智能切换至剩余额度最高账号（余 {rem}%）"
    else:
        reason = "已切换至可用账号，暂未获取额度百分比"

    launched = False
    if open_browser and switched:
        try:
            launcher.launch(chosen["profile_id"], background=False)
            launched = True
        except launcher.LaunchError as exc:
            if exc.code == "PROFILE_LOCKED":
                launched = True

    return {
        "account": chosen,
        "switched": switched,
        "reason": reason,
        "candidates_checked": len(accounts),
        "launched": launched,
    }


def sort_by_quota(
    provider_id: str = "all",
    *,
    allowed_profile_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Sort accounts by remaining quota & availability descending and persist ``sort_order``."""
    now = time.time()
    ts = db.now()
    with db.session() as conn:
        ensure_tables(conn)
        provs = provider_catalog.list_all_providers(conn)
        prov_map = {p.id: p for p in provs}
        rows = _fetch_account_rows(conn, provider_id=provider_id)
        if allowed_profile_ids is not None:
            rows = [r for r in rows if str(r["profile_id"]) in allowed_profile_ids]
        accounts = [_serialize_account_row(r, prov_map, now_ts=now) for r in rows]

        by_prov: dict[str, list[dict[str, Any]]] = {}
        for acc in accounts:
            by_prov.setdefault(acc["provider_id"], []).append(acc)

        reordered = 0
        for pid_key, group in by_prov.items():
            # Keep pinned accounts above non-pinned, sorting each tier by availability_sort_key
            ordered = sorted(group, key=lambda a: (0 if a["pinned"] else 1, availability_sort_key(a)))
            for idx, item in enumerate(ordered, start=1):
                conn.execute(
                    "UPDATE ext_ai_accounts SET sort_order = ?, updated_at = ? WHERE id = ?",
                    (idx, ts, item["id"]),
                )
                reordered += 1

    return {"reordered": reordered, "provider_id": provider_id}


# ---------------------------------------------------------------------------
# Custom Providers CRUD
# ---------------------------------------------------------------------------


def create_custom_provider(payload: dict[str, Any]) -> dict[str, Any]:
    pid, name, short_name, entry_url, hosts, color = provider_catalog.validate_custom_provider_input(payload)
    ts = db.now()
    with db.session() as conn:
        ensure_tables(conn)
        if conn.execute("SELECT 1 FROM ext_ai_custom_providers WHERE id = ?", (pid,)).fetchone() is not None:
            pid = f"{pid[:32]}-{os.urandom(2).hex()}"
        conn.execute(
            """
            INSERT INTO ext_ai_custom_providers(id, name, short_name, entry_url, allowed_hosts_json, color, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (pid, name, short_name, entry_url, json.dumps(hosts, ensure_ascii=False), color, ts),
        )
        row = conn.execute("SELECT * FROM ext_ai_custom_providers WHERE id = ?", (pid,)).fetchone()
        spec = provider_catalog.row_to_custom_spec(row)
    return spec.to_dict(count=0)


def delete_custom_provider(provider_id: str) -> dict[str, Any]:
    clean = str(provider_id or "").strip().lower()
    if not clean.startswith("custom-"):
        raise ValueError("内置平台不可删除")
    with db.session() as conn:
        ensure_tables(conn)
        cur = conn.execute("DELETE FROM ext_ai_custom_providers WHERE id = ?", (clean,))
        if cur.rowcount == 0:
            raise KeyError("自定义站点不存在")
        conn.execute("DELETE FROM ext_ai_accounts WHERE provider_id = ?", (clean,))
    return {"id": clean, "deleted": True}
