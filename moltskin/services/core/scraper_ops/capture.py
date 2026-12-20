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

import json
import time
from typing import Any

from .. import cdp, config, db, memory_governor


from .extractors import (
    SCRAPER_TEMPLATES,
    _PHONE_RE,
    _PRICE_RE,
    detect_cooldown_trigger,
    _clean_emails,
    _extract_handles,
    extract_structured_record,
)
from .jobs import create_job, create_record_manual, list_jobs, list_records


_AI_ONLY_PLATFORMS = {
    "chatgpt",
    "claude",
    "gemini",
    "grok",
    "perplexity",
    "deepseek",
    "gmail",
    "outlook",
    "protonmail",
    "yahoo",
    "email",
}
_NAME_BRAND_FIXES = (
    ("linkedin", "linkedin"),
    ("tiktok", "tiktok"),
    ("instagram", "instagram"),
    ("youtube", "youtube"),
    ("facebook", "facebook"),
    ("reddit", "reddit"),
    ("pinterest", "pinterest"),
    ("discord", "discord"),
    ("telegram", "telegram"),
    ("gmail", "gmail"),
    ("outlook", "outlook"),
    ("proton", "protonmail"),
    ("yahoo", "yahoo"),
    ("x ·", "x"),
    ("x ", "x"),
)


def _is_ai_chat_only_profile(name: str, social_platform: str | None) -> bool:
    plats = {p.strip().lower() for p in str(social_platform or "").split(",") if p.strip()}
    if plats and plats.issubset(_AI_ONLY_PLATFORMS):
        return True
    low_name = str(name or "").strip().lower()
    return (
        "防封稳定窗" in low_name
        or "邮箱窗" in low_name
        or "企业邮箱" in low_name
        or any(low_name.startswith(k) for k in _AI_ONLY_PLATFORMS)
    )


def _normalized_profile_platform(conn, profile_id: str, name: str, social_platform: str | None) -> str:
    cur = str(social_platform or "").strip().lower()
    low_name = str(name or "").strip().lower()
    for prefix, slug in _NAME_BRAND_FIXES:
        if low_name.startswith(prefix) and cur != slug:
            conn.execute("UPDATE profiles SET social_platform=? WHERE id=?", (slug, profile_id))
            return slug
    return cur


def capture_live_window_page(payload: dict[str, Any]) -> dict[str, Any]:
    """Capture structured fields either by navigating to `target_url` or reading an already-open window."""
    from .. import launcher

    raw_url = str(payload.get("target_url") or "").strip()
    if raw_url and not raw_url.startswith(("http://", "https://")):
        raw_url = "https://" + raw_url

    profile_id = str(payload.get("profile_id") or "").strip()
    template_key = str(payload.get("template_key") or "kol_contact").strip()
    if template_key not in SCRAPER_TEMPLATES:
        template_key = "kol_contact"

    raw_fields = payload.get("schema_fields")
    if isinstance(raw_fields, str) and raw_fields.strip():
        schema_fields = [f.strip() for f in raw_fields.split(",") if f.strip()]
    elif isinstance(raw_fields, list) and raw_fields:
        schema_fields = [str(f).strip() for f in raw_fields if str(f).strip()]
    else:
        schema_fields = list(SCRAPER_TEMPLATES[template_key]["default_fields"])

    scroll_rounds = max(0, min(5, int(payload.get("scroll_rounds") or (1 if raw_url else 0))))
    save_record = bool(payload.get("save_record", True))
    swap_out_after = bool(payload.get("swap_out_after", True))
    requested_job_id = str(payload.get("job_id") or "").strip()

    with db.session() as conn:
        from .. import default_browser

        def_browser_id = default_browser.get_default_browser_id(conn=conn)
        if not profile_id and raw_url:
            cand_rows = conn.execute(
                "SELECT * FROM profiles WHERE COALESCE(store_guard_enabled, 0) = 0 ORDER BY created_at ASC"
            ).fetchall()
            cand_rows = [r for r in cand_rows if not def_browser_id or r["id"] != def_browser_id]
            chosen = next(
                (r for r in cand_rows if not _is_ai_chat_only_profile(r["name"], r["social_platform"])),
                cand_rows[0] if cand_rows else None,
            )
            if chosen is None:
                raise ValueError("当前没有可用于采集的小号窗口，请先创建一个普通浏览窗口")
            prof = chosen
            profile_id = prof["id"]
        else:
            if not profile_id:
                raise ValueError("请先选择一个浏览器窗口")
            prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            if prof is None:
                raise KeyError("指定的浏览器窗口不存在")

        if int(prof["store_guard_enabled"] or 0) == 1:
            raise ValueError("该窗口已开启跨境店铺防关联保护，禁止用于网页采集")

        active_sess = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
            (profile_id,),
        ).fetchone()
        was_running = active_sess is not None or str(prof["status"] or "") == "running"
        if not raw_url and not was_running:
            raise ValueError("该窗口尚未打开，请先打开窗口或切换到「输入网址抓取」")

    launched_here = False
    lease_owner = f"scraper:single_capture:{profile_id}:{time.monotonic_ns()}"
    if not memory_governor.try_acquire_lease(profile_id, "scraper:single_capture", owner=lease_owner):
        raise ValueError("该窗口正在执行其他后台任务，请稍后再试")
    try:
        if raw_url and not was_running:
            memory_governor.ensure_capacity_for_launch(profile_id, force_evict_idle=True)
            launcher.launch(profile_id, actor="scraper_single", background=True)
            launched_here = True
            time.sleep(0.6)

        profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
        if raw_url:
            cdp.navigate(profile_dir, raw_url, wait_until="domcontentloaded", timeout=18.0)

        for _ in range(scroll_rounds):
            try:
                cdp.scroll(profile_dir, delta_y=560.0, humanize_input=True)
                time.sleep(0.2)
            except Exception:  # noqa: BLE001
                break

        req_fields = schema_fields[:12] if template_key == "custom_schema" else None
        snap = cdp.snapshot(
            profile_dir,
            max_elements=160,
            include_text=True,
            requested_fields=req_fields,
        )
    finally:
        released = memory_governor.release_lease(profile_id, owner=lease_owner)
        if released and raw_url and swap_out_after and launched_here and not int(prof["pinned_resident"] or 0):
            try:
                memory_governor.hibernate_profile(profile_id, reason="scraper_single_swap", force=False)
            except Exception:  # noqa: BLE001
                pass

    snap_url = str(snap.get("url") or raw_url or "").strip() or "https://local.page/"
    snap_title = str(snap.get("title") or "").strip()
    snap_text = str(snap.get("text") or "").strip()
    snap_elements = snap.get("elements") if isinstance(snap.get("elements"), list) else []

    trigger = detect_cooldown_trigger(snap_url, snap_title, snap_text)
    if trigger:
        return {
            "saved": False,
            "blocked_by_verification": True,
            "warning": trigger,
            "profile_id": profile_id,
            "profile_name": prof["name"],
            "page_url": snap_url,
            "page_title": snap_title,
            "extracted": {},
            "emails": [],
            "phones": [],
            "handles": [],
        }

    extracted = extract_structured_record(
        template_key=template_key,
        url=snap_url,
        title=snap_title,
        text=snap_text,
        elements=snap_elements,
        schema_fields=schema_fields,
    )
    emails = _clean_emails(snap_text)
    phones = [m.group(0).strip() for m in _PHONE_RE.finditer(snap_text)][:5]
    handles = _extract_handles(f"{snap_title}\n{snap_text}", snap_url)
    prices = _PRICE_RE.findall(snap_text)[:5]

    saved_rec: dict[str, Any] | None = None
    if save_record:
        target_job_id = ""
        if requested_job_id:
            with db.session() as conn:
                existing_j = conn.execute("SELECT id FROM scraper_jobs WHERE id=?", (requested_job_id,)).fetchone()
                if existing_j:
                    target_job_id = existing_j["id"]
        if not target_job_id:
            default_name = f"单页抓取 · {SCRAPER_TEMPLATES[template_key]['label']}"
            with db.session() as conn:
                existing_auto = conn.execute(
                    "SELECT id FROM scraper_jobs WHERE name=? AND template_key=? LIMIT 1",
                    (default_name, template_key),
                ).fetchone()
            if existing_auto:
                target_job_id = existing_auto["id"]
            else:
                created_j = create_job(
                    {
                        "name": default_name,
                        "template_key": template_key,
                        "schema_fields": schema_fields,
                        "target_urls": [snap_url],
                        "pool_profile_ids": [profile_id],
                        "swap_out_after": False,
                    }
                )
                target_job_id = created_j["id"]

        saved_rec = create_record_manual(
            target_job_id,
            {
                "source_url": snap_url,
                "profile_id": profile_id,
                "data": extracted,
            },
        )

    return {
        "saved": bool(saved_rec),
        "blocked_by_verification": False,
        "record": saved_rec,
        "profile_id": profile_id,
        "profile_name": prof["name"],
        "page_url": snap_url,
        "page_title": snap_title,
        "extracted": extracted,
        "emails": emails,
        "phones": phones,
        "handles": handles,
        "prices": prices,
        "text_preview": snap_text[:500],
    }


def get_scraper_dashboard(job_id: str | None = None) -> dict[str, Any]:
    jobs = list_jobs()
    records = list_records(job_id=job_id, limit=250)
    with db.session() as conn:
        all_rec_rows = conn.execute(
            "SELECT data_json, exported_to_social FROM scraper_records"
        ).fetchall()
        running_sids = {
            r["profile_id"]
            for r in conn.execute(
                "SELECT DISTINCT profile_id FROM sessions WHERE state IN ('starting','running')"
            ).fetchall()
        }
        raw_pool = conn.execute(
            """
            SELECT p.id, p.name, p.social_platform, p.status, px.country AS proxy_country, px.exit_ip
              FROM profiles p
              LEFT JOIN proxies px ON px.id = p.proxy_id
             WHERE COALESCE(p.store_guard_enabled, 0) = 0
             ORDER BY p.created_at ASC
            """
        ).fetchall()
        eligible_pool: list[dict[str, Any]] = []
        for r in raw_pool:
            d = dict(r)
            d["social_platform"] = _normalized_profile_platform(conn, d["id"], d["name"], d.get("social_platform"))
            if _is_ai_chat_only_profile(d["name"], d["social_platform"]):
                continue
            eligible_pool.append(d)

    total_records = len(all_rec_rows)
    exported_cnt = sum(1 for r in all_rec_rows if int(r["exported_to_social"] or 0) == 1)
    email_cnt = 0
    for r in all_rec_rows:
        try:
            d = json.loads(r["data_json"] or "{}")
            if str(d.get("email") or "").strip():
                email_cnt += 1
        except Exception:  # noqa: BLE001
            pass

    hydrated_pool: list[dict[str, Any]] = []
    running_pool_cnt = 0
    for item in eligible_pool:
        is_run = item["id"] in running_sids or str(item.get("status") or "") == "running"
        item["is_running"] = is_run
        if is_run:
            running_pool_cnt += 1
        hydrated_pool.append(item)

    cooldown_jobs = sum(1 for j in jobs if j["status"] == "paused_cooldown")
    running_or_ready = sum(1 for j in jobs if j["status"] in ("ready", "running"))

    return {
        "summary": {
            "total_jobs": len(jobs),
            "running_or_ready_jobs": running_or_ready,
            "cooldown_jobs": cooldown_jobs,
            "total_records": total_records,
            "email_records_count": email_cnt,
            "exported_to_social_count": exported_cnt,
            "eligible_pool_windows": len(hydrated_pool),
            "running_pool_windows": running_pool_cnt,
        },
        "templates": list(SCRAPER_TEMPLATES.values()),
        "eligible_profiles": hydrated_pool,
        "jobs": jobs,
        "records": records,
    }

