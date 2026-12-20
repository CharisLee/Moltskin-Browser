"""Upper-Layer Data Scraping & Lead Discovery Workbench (`domain='scraper'`).

Key capabilities:
1. Multi-Window Pool Rotation: splits target URL queues across a pool of scraper
   browser profiles (`rotate_every_n_urls`), strictly excluding `store_guard_enabled=1`
   e-commerce store environments so scraping never touches protected shop IPs.
2. Time-Slice + Auto-Swap Memory Governance: acquires a `memory_governor` lease for
   the active scraper window, performs humanized scroll + isolated-world `cdp.snapshot`
   extraction (zero `Runtime.enable`), and immediately hibernates the window afterward
   when `swap_out_after=1`.
3. Compliance Circuit Breaker: never solves or bypasses CAPTCHAs, Turnstile, or
   verification gates. When a rate-limit (429), login wall, or verification challenge
   is detected, the window enters cooldown and the job rotates or pauses cleanly for
   manual inspection.
4. Cross-Module Bridge: 1-click export of scraped KOLs / B2B leads / pain-point threads
   into `social_signals` (`#page-social-radar`) as `high_intent` outreach opportunities,
   plus CSV / JSONL / Webhook delivery.
"""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import time
from typing import Any

from .. import cdp, config, db, memory_governor
from .capture import get_scraper_dashboard
from .jobs import create_job, create_record_manual




# ---------------------------------------------------------------------------
# Multi-Platform CLI Acquisition Hub (12 Platforms · 41 Actions)
# ---------------------------------------------------------------------------

from ..scraper_cli_catalog import (  # noqa: F401
    SITE_CLI_ACTION_LABELS,
    SITE_CLI_BENCHMARK_MS,
    SITE_CLI_CATEGORIES,
    SITE_CLI_ENDPOINT_META,
    SITE_CLI_FAST_API,
    SITE_CLI_PLACEHOLDERS,
)

def _action_requires_query(platform: str, action: str) -> bool:
    from .... import site_cli

    return action not in site_cli.NO_QUERY_ACTIONS and (platform, action) not in site_cli.OPTIONAL_QUERY_ACTIONS


def build_equivalent_cli_command(
    platform: str,
    action: str,
    *,
    query: str = "",
    profile: str = "",
    limit: int = 8,
    fmt: str = "table",
) -> str:
    parts = ["moltskin-browser", "site", platform, action]
    q = (query or "").strip()
    if q:
        escaped_q = q.replace('"', '\\"')
        parts.append(f'"{escaped_q}"' if (" " in q or "@" in q or "/" in q) else escaped_q)
    if profile:
        escaped_p = profile.replace('"', '\\"')
        parts.extend(["--profile", f'"{escaped_p}"'])
    if int(limit or 8) != 8:
        parts.extend(["--limit", str(int(limit))])
    if fmt and fmt != "json":
        parts.extend(["--format", fmt])
    return " ".join(parts)


class _DirectSiteSession:
    """In-process session adapter for ``site_cli.run_site_action`` (zero loopback HTTP)."""

    def __init__(self, *, swap_out_after: bool = False):
        self.swap_out_after = swap_out_after
        self.profile_id = ""
        self.profile_name = ""
        self.profile_dir: Path | None = None
        self.active_target_id = ""
        self._resources = ExitStack()
        self._lease: memory_governor.WindowLease | None = None

    def list_profiles(self) -> list[dict[str, Any]]:
        dash = get_scraper_dashboard()
        return list(dash.get("eligible_profiles") or [])

    def use_profile(
        self,
        name_or_id: str,
        *,
        create: bool = True,
        kernel: str = "",
        proxy: str = "",
    ) -> dict[str, Any]:
        from .. import launcher, main as _main

        target = (name_or_id or "").strip()
        row = None
        with db.session() as conn:
            row = conn.execute(
                "SELECT * FROM profiles WHERE id=? OR name=? ORDER BY created_at ASC LIMIT 1",
                (target, target),
            ).fetchone()

        if row is not None and int(row["store_guard_enabled"] or 0) == 1:
            raise ValueError(f"窗口「{row['name']}」已开启电商店铺防关联保护，禁止用于数据采集")

        if row is None:
            if not create:
                raise KeyError(f"未找到指纹窗口：{target}")
            created_resp = _main.create_profile(_main.NewProfile(name=target, engine="chromium"))
            created_data = created_resp["data"] if isinstance(created_resp, dict) and "data" in created_resp else created_resp
            pid = str(created_data["id"])
            with db.session() as conn:
                row = conn.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()

        assert row is not None
        prof = dict(row)
        pid = str(prof["id"])
        self.close()
        self.active_target_id = ""
        with ExitStack() as resources:
            lease = resources.enter_context(memory_governor.WindowLease(pid, "site_cli"))
            self._lease = lease
            with db.session() as conn:
                active_sess = conn.execute(
                    "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
                    (pid,),
                ).fetchone()
            was_running = active_sess is not None or prof["status"] == "running"
            if not was_running:
                memory_governor.ensure_capacity_for_launch(pid, force_evict_idle=True)
                launcher.launch(pid, actor="scraper_site_cli", background=True)
                if self.swap_out_after and not prof["pinned_resident"]:
                    lease.hibernate_after = "site_cli_swap"
                time.sleep(0.45)
            self.profile_dir = config.stored_profile_directory(pid, prof["user_data_dir"])
            self.profile_id = pid
            self.profile_name = str(prof["name"])
            self._resources = resources.pop_all()
        return {"id": pid, "name": self.profile_name, "reused_running": was_running}

    def open_or_reuse_tab(self, url: str, *, wait: bool = False, timeout: float = 20.0) -> dict[str, Any]:
        from ....browser_cli import _normalize_url_match

        assert self.profile_dir is not None
        pages = cdp.list_pages(self.profile_dir)
        reused: dict[str, Any] | None = None
        blank_tab: dict[str, Any] | None = None
        for t in pages:
            t_url = str(t.get("url") or "")
            if _normalize_url_match(t_url, url):
                reused = t
                break
            if t_url in ("", "about:blank", "chrome://newtab/", "chrome://new-tab-page/") and blank_tab is None:
                blank_tab = t

        wait_mode = "load" if wait else "none"
        if reused is not None:
            tid = str(reused.get("target_id") or "")
            reused_url = str(reused.get("url") or "")
            self.active_target_id = tid
            if reused_url.rstrip("/") != url.rstrip("/"):
                nav = cdp.navigate(self.profile_dir, url, target_id=tid, wait_until=wait_mode, timeout=timeout)
                return {**nav, "reused": True, "navigated": True, "previous_url": reused_url}
            return {
                "target_id": tid,
                "url": reused_url or url,
                "title": reused.get("title", ""),
                "reused": True,
                "navigated": False,
                "previous_url": "",
            }

        if blank_tab is not None:
            tid = str(blank_tab.get("target_id") or "")
            self.active_target_id = tid
            nav = cdp.navigate(self.profile_dir, url, target_id=tid, wait_until=wait_mode, timeout=timeout)
            return {**nav, "reused": False, "navigated": True, "previous_url": "about:blank"}

        created = cdp.new_page(self.profile_dir, url="about:blank")
        tid = str(created.get("target_id") or "")
        self.active_target_id = tid
        nav = cdp.navigate(self.profile_dir, url, target_id=tid, wait_until=wait_mode, timeout=timeout)
        return {**nav, "reused": False, "navigated": True, "previous_url": "about:blank"}

    def js(self, expression: str, *, isolated: bool = True, await_promise: bool = True) -> dict[str, Any]:
        assert self.profile_dir is not None
        return cdp.evaluate(
            self.profile_dir,
            expression,
            target_id=self.active_target_id,
            isolated=isolated,
            await_promise=await_promise,
        )

    def capture_network_json(
        self,
        url: str,
        url_patterns: list[str] | tuple[str, ...],
        *,
        timeout: float = 8.0,
        min_captures: int = 1,
        max_captures: int = 6,
        settle_seconds: float = 0.35,
    ) -> dict[str, Any]:
        from ....browser_cli import _normalize_url_match

        assert self.profile_dir is not None
        pages = cdp.list_pages(self.profile_dir)
        chosen_tid = ""
        for t in pages:
            t_url = str(t.get("url") or "")
            if _normalize_url_match(t_url, url):
                chosen_tid = str(t.get("target_id") or "")
                break
        if not chosen_tid:
            for t in pages:
                t_url = str(t.get("url") or "")
                if t_url in ("", "about:blank", "chrome://newtab/", "chrome://new-tab-page/"):
                    chosen_tid = str(t.get("target_id") or "")
                    break
        if not chosen_tid:
            created = cdp.new_page(self.profile_dir, url="about:blank")
            chosen_tid = str(created.get("target_id") or "")
        self.active_target_id = chosen_tid
        return cdp.capture_network_json(
            self.profile_dir,
            url,
            url_patterns,
            target_id=chosen_tid,
            timeout=timeout,
            min_captures=min_captures,
            max_captures=max_captures,
            settle_seconds=settle_seconds,
        )

    def close(self) -> None:
        self._resources.close()
        self.profile_dir = None


COLLECT_WINDOW_SETTING = "agent_scrape_window"  # last window actually used; preselected in the agent's card
COLLECT_POLICY_SETTING = "scrape_window_policies"  # {profile_id: "allow" | "deny"}; absent = "ask"
COLLECT_WINDOW_NAME = "数据采集"
COLLECT_POLICIES = ("ask", "allow", "default", "deny")


def get_collect_policies() -> dict[str, str]:
    raw = db.get_setting(COLLECT_POLICY_SETTING, {})
    return {str(k): str(v) for k, v in raw.items() if v in ("allow", "deny")} if isinstance(raw, dict) else {}


def get_collect_window() -> dict[str, Any]:
    """Per-window collection policy (ask / allow / deny) for every window that may ever be used for collection."""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT p.id, p.name, p.status, p.social_platform, p.account_username, p.store_guard_enabled "
            "FROM profiles p JOIN profile_modules pm ON pm.profile_id = p.id "
            "AND (',' || pm.module || ',') LIKE '%,scraper,%' "
            "ORDER BY p.created_at ASC, p.id ASC"
        ).fetchall()
    policies = get_collect_policies()
    last = str(db.get_setting(COLLECT_WINDOW_SETTING, "") or "").strip().lower()
    with db.session() as conn:
        order = {
            r["id"]: i
            for i, r in enumerate(
                conn.execute(
                    "SELECT id FROM profiles "
                    "ORDER BY CASE WHEN sort_order > 0 THEN 0 ELSE 1 END, sort_order ASC, created_at ASC, id ASC"
                ).fetchall(),
                start=1,
            )
        }
    from .. import default_browser

    def_browser_id = default_browser.get_default_browser_id()
    candidates: list[dict[str, Any]] = []
    for r in rows:
        seq = order.get(r["id"], 0)  # same window number as the 管理指纹窗口 list
        if int(r["store_guard_enabled"] or 0) == 1:
            continue  # shop-guarded windows can never be used for collection
        if def_browser_id and r["id"] == def_browser_id:
            continue  # personal default main browser is isolated from scraper collect pool
        candidates.append(
            {
                "id": r["id"],
                "seq": seq,
                "name": r["name"],
                "running": r["status"] == "running",
                "ops_account": bool(r["social_platform"] or r["account_username"]),
                "is_default_clean": r["name"] == COLLECT_WINDOW_NAME and not bool(r["social_platform"] or r["account_username"]),
                "policy": policies.get(r["id"], "ask"),
            }
        )
    allowed = [c for c in candidates if c["policy"] == "allow"]
    primary = next((c for c in allowed if last in (str(c["name"]).lower(), str(c["id"]).lower())), None) or (allowed[0] if allowed else None)
    for c in candidates:
        c["is_default"] = bool(primary is not None and c["id"] == primary["id"])
    return {
        "selected": primary,  # the window used silently when several are allowed: last used, else the first
        "allowed": allowed,
        "shared_name": COLLECT_WINDOW_NAME,
        "shared_exists": any(c["name"] == COLLECT_WINDOW_NAME for c in candidates),
        "candidates": candidates,
    }


def set_collect_window(payload: dict[str, Any]) -> dict[str, Any]:
    """Set one window's policy (``profile_id`` + ``policy``), create+allow the shared window, or reset every policy."""
    if payload.get("clear"):
        db.set_setting(COLLECT_POLICY_SETTING, {})
        db.set_setting(COLLECT_WINDOW_SETTING, "")
        return get_collect_window()
    if payload.get("create_shared"):
        current = get_collect_window()
        if not current["shared_exists"]:
            from .. import main as _main

            with db.session() as conn:
                existing = conn.execute("SELECT id FROM profiles WHERE name=?", (COLLECT_WINDOW_NAME,)).fetchone()
                if existing is not None:  # a window of that name exists in another module: add scraper without losing its other modules
                    cur_row = conn.execute("SELECT module FROM profile_modules WHERE profile_id=?", (existing["id"],)).fetchone()
                    merged = db.format_profile_modules([*db.parse_profile_modules(cur_row["module"] if cur_row else ""), "scraper"])
                    conn.execute(
                        "INSERT INTO profile_modules(profile_id, module) VALUES (?, ?) "
                        "ON CONFLICT(profile_id) DO UPDATE SET module=excluded.module",
                        (existing["id"], merged),
                    )
            if existing is None:
                _main.create_profile(_main.NewProfile(name=COLLECT_WINDOW_NAME, engine="chromium", module="scraper"))
        shared = next(c for c in get_collect_window()["candidates"] if c["name"] == COLLECT_WINDOW_NAME)
        policies = get_collect_policies()
        policies[shared["id"]] = "allow"
        db.set_setting(COLLECT_POLICY_SETTING, policies)
        db.set_setting(COLLECT_WINDOW_SETTING, COLLECT_WINDOW_NAME)
        return get_collect_window()
    pid = str(payload.get("profile_id") or "").strip()
    policy = str(payload.get("policy") or "allow").strip().lower()
    if not pid:
        raise ValueError("请指定窗口 profile_id")
    if policy not in COLLECT_POLICIES:
        raise ValueError("policy 只能是 ask / allow / default / deny")
    current = get_collect_window()
    match = next((c for c in current["candidates"] if c["id"] == pid), None)
    if match is None:
        raise ValueError("该窗口不存在，或已开启店铺防关联保护，不能作为采集窗口")
    policies = get_collect_policies()
    if policy == "ask":
        policies.pop(pid, None)
    elif policy == "default":
        policies[pid] = "allow"
    else:
        policies[pid] = policy
    db.set_setting(COLLECT_POLICY_SETTING, policies)
    if policy == "default":
        db.set_setting(COLLECT_WINDOW_SETTING, match["name"])
    elif policy == "allow":
        if not current.get("selected"):
            db.set_setting(COLLECT_WINDOW_SETTING, match["name"])
    else:
        cur_win = str(db.get_setting(COLLECT_WINDOW_SETTING, "") or "").strip().lower()
        if cur_win in (str(match["id"]).lower(), str(match["name"]).lower()):
            db.set_setting(COLLECT_WINDOW_SETTING, "")
    return get_collect_window()


def get_site_cli_directory() -> dict[str, Any]:
    """Return enriched 12-platform directory + eligible browser profiles for the Web UI."""
    from .... import site_cli

    raw = site_cli.list_site_directory()
    dash = get_scraper_dashboard()
    enriched_sites: list[dict[str, Any]] = []
    for item in raw.get("builtin_sites") or []:
        p = item["platform"]
        default_prof = site_cli.SITE_SPECS.get(p, {}).get("default_profile", f"cli-{p}")
        actions_meta = []
        for act in item.get("actions") or []:
            cat, title, desc, login, fields = SITE_CLI_ENDPOINT_META.get(
                (p, act), ("search", SITE_CLI_ACTION_LABELS.get(act, act), "", "none", [])
            )
            needs_q = _action_requires_query(p, act)
            actions_meta.append(
                {
                    "key": act,
                    "label": SITE_CLI_ACTION_LABELS.get(act, title),
                    "title": title,
                    "description": desc,
                    "category": cat,
                    "category_label": SITE_CLI_CATEGORIES.get(cat, cat),
                    "login": login,
                    "route": "api" if (p, act) in SITE_CLI_FAST_API else "browser",
                    "fields": fields,
                    "benchmark_ms": SITE_CLI_BENCHMARK_MS.get((p, act)),
                    "endpoint": f"/site/{p}/{act}",
                    "requires_query": needs_q,
                    "accepts_query": needs_q or (p, act) in site_cli.OPTIONAL_QUERY_ACTIONS,
                    "placeholder": SITE_CLI_PLACEHOLDERS.get(
                        (p, act),
                        "无需参数，直接运行" if not needs_q else "输入关键词、账号 @handle 或目标链接",
                    ),
                }
            )
        enriched_sites.append({**item, "default_profile": default_prof, "actions_meta": actions_meta})

    return {
        "platforms_count": raw["platforms_count"],
        "actions_count": raw["actions_count"],
        "sites": enriched_sites,
        "custom_adapters": raw.get("custom_adapters") or [],
        "categories": [{"key": k, "label": v} for k, v in SITE_CLI_CATEGORIES.items()],
        "run_endpoint": "/api/v1/scraper-ops/site-cli/run",
        "external_official_clis": raw.get("external_official_clis") or [],
        "eligible_profiles": dash.get("eligible_profiles") or [],
        "collect_window": (get_collect_window().get("selected") or {}).get("name", ""),
    }


def execute_site_cli_action(payload: dict[str, Any]) -> dict[str, Any]:
    """Run a ``site_cli`` platform action from the Scraper Web UI and return structured + MD output."""
    from .... import site_cli

    platform = site_cli.resolve_platform(str(payload.get("platform") or ""))
    action = str(payload.get("action") or "").strip().lower()
    query = str(payload.get("query") or "").strip()
    profile = str(payload.get("profile") or "").strip()
    limit = max(1, min(30, int(payload.get("limit") or 8)))
    wait_seconds = max(3.0, min(30.0, float(payload.get("wait_seconds") or 12.0)))
    swap_out_after = bool(payload.get("swap_out_after", False))

    sess = _DirectSiteSession(swap_out_after=swap_out_after)
    try:
        res = site_cli.run_site_action(
            sess,
            platform,
            action,
            query=query,
            profile=profile,
            limit=limit,
            wait_seconds=wait_seconds,
        )
    finally:
        sess.close()

    res["cli_command"] = build_equivalent_cli_command(
        platform,
        action,
        query=query,
        profile=profile,
        limit=limit,
        fmt="table",
    )
    res["markdown_preview"] = site_cli.format_site_output(res, "md")
    res["hibernated_after"] = bool(sess._lease and sess._lease.hibernated)
    if sess.active_target_id:
        res["target_id"] = sess.active_target_id
    return res


def save_site_cli_result_to_records(payload: dict[str, Any]) -> dict[str, Any]:
    """Persist ``site_cli`` items/profile/details into ``scraper_records`` for CSV/MD/Social export."""
    from .... import site_cli

    platform = site_cli.resolve_platform(str(payload.get("platform") or ""))
    spec = site_cli.SITE_SPECS.get(platform)
    if not spec:
        raise ValueError(f"未知平台：{platform}")

    action = str(payload.get("action") or "").strip().lower()
    query = str(payload.get("query") or "").strip()
    source_url = str(payload.get("url") or "").strip() or site_cli.build_site_url(platform, action or spec["actions"][0], query)
    profile_id = str(payload.get("profile_id") or "").strip() or None
    job_name = f"CLI 多平台采集 · {spec['label']}"
    tpl_key = "kol_contact" if action in ("profile", "channel", "user") else (
        "ecommerce_product_reviews" if platform == "amazon" else "list_table_items"
    )

    with db.session() as conn:
        row = conn.execute(
            "SELECT id FROM scraper_jobs WHERE name=? ORDER BY created_at DESC LIMIT 1",
            (job_name,),
        ).fetchone()

    if row is not None:
        job_id = str(row["id"])
    else:
        created_job = create_job(
            {
                "name": job_name,
                "template_key": tpl_key,
                "target_urls": [source_url],
                "pool_profile_ids": [profile_id] if profile_id else [],
                "swap_out_after": False,
            }
        )
        job_id = str(created_job["id"])

    saved_ids: list[str] = []
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    profile_meta = payload.get("profile_meta") if isinstance(payload.get("profile_meta"), dict) else {}

    if profile_meta and any(profile_meta.values()):
        rec = create_record_manual(
            job_id,
            {
                "source_url": source_url,
                "profile_id": profile_id,
                "data": {
                    "platform": platform,
                    "action": action,
                    "handle": query or profile_meta.get("handle") or profile_meta.get("name") or "",
                    "display_name": profile_meta.get("name") or payload.get("title") or "",
                    "followers": profile_meta.get("followers") or profile_meta.get("subscribers") or "",
                    "works_count": profile_meta.get("videos") or profile_meta.get("posts") or profile_meta.get("notes") or "",
                    "bio_summary": profile_meta.get("bio") or profile_meta.get("description") or "",
                },
            },
        )
        saved_ids.append(rec["id"])

    for item in items[:50]:
        if not isinstance(item, dict):
            continue
        item_url = str(item.get("url") or source_url).strip() or source_url
        clean_data = {
            "platform": platform,
            "action": action,
            "query": query,
            **{k: v for k, v in item.items() if v not in (None, "")},
        }
        if action == "comments":
            clean_data["post_url"] = source_url
        rec = create_record_manual(
            job_id,
            {"source_url": item_url, "profile_id": profile_id, "data": clean_data},
        )
        saved_ids.append(rec["id"])

    if not saved_ids:
        fallback_data: dict[str, Any] = {
            "platform": platform,
            "action": action,
            "query": query,
            "title": str(payload.get("title") or ""),
        }
        for key in ("product", "video", "note", "transcript_text"):
            if payload.get(key):
                fallback_data[key] = payload[key]
        rec = create_record_manual(
            job_id,
            {"source_url": source_url, "profile_id": profile_id, "data": fallback_data},
        )
        saved_ids.append(rec["id"])

    with db.session() as conn:
        total_cnt = conn.execute("SELECT COUNT(*) AS c FROM scraper_records WHERE job_id=?", (job_id,)).fetchone()["c"]
        conn.execute(
            "UPDATE scraper_jobs SET status='completed', progress_done=?, progress_total=?, updated_at=? WHERE id=?",
            (total_cnt, max(1, total_cnt), db.now(), job_id),
        )

    return {
        "job_id": job_id,
        "job_name": job_name,
        "saved_count": len(saved_ids),
        "record_ids": saved_ids,
    }
