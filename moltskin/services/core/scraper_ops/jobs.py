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

import csv
import io
import json
import re
import time
from typing import Any
import urllib.parse
import urllib.request

from .. import cdp, config, db, memory_governor, social_ops


from .extractors import (
    SCRAPER_TEMPLATES,
    SEARCH_ENGINE_BUILDERS,
    expand_url_patterns,
    build_search_urls,
    _job_lock,
    _running_jobs,
    _window_cooldown_until,
    _new_id,
    _infer_platform_from_url,
    detect_cooldown_trigger,
    extract_structured_record,
    _enrich_record_with_options,
    _extract_candidate_sublinks,
)

def _hydrate_job_row(row: Any, record_count: int | None = None) -> dict[str, Any]:
    d = dict(row)
    d["schema_fields"] = json.loads(d.get("schema_fields") or "[]")
    d["target_urls"] = json.loads(d.get("target_urls") or "[]")
    d["pool_profile_ids"] = json.loads(d.get("pool_profile_ids") or "[]")
    try:
        d["options"] = json.loads(d.get("options_json") or "{}")
    except json.JSONDecodeError:
        d["options"] = {}
    d["swap_out_after"] = bool(d.get("swap_out_after", 1))
    tpl = SCRAPER_TEMPLATES.get(d.get("template_key") or "kol_contact") or SCRAPER_TEMPLATES["custom_schema"]
    d["template_label"] = tpl["label"]
    if record_count is not None:
        d["record_count"] = int(record_count)
    return d


def _hydrate_record_row(row: Any) -> dict[str, Any]:
    d = dict(row)
    try:
        d["data"] = json.loads(d.get("data_json") or "{}")
    except json.JSONDecodeError:
        d["data"] = {}
    d["exported_to_social"] = bool(d.get("exported_to_social", 0))
    return d


def list_jobs() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT j.*,
                   (SELECT COUNT(*) FROM scraper_records r WHERE r.job_id = j.id) AS rec_cnt
              FROM scraper_jobs j
             ORDER BY j.created_at DESC
            """
        ).fetchall()
    return [_hydrate_job_row(r, r["rec_cnt"]) for r in rows]


def create_job(payload: dict[str, Any]) -> dict[str, Any]:
    template_key = str(payload.get("template_key") or "kol_contact").strip()
    if template_key not in SCRAPER_TEMPLATES:
        template_key = "custom_schema"

    source_mode = str(payload.get("source_mode") or "urls").strip()
    search_platform = str(payload.get("search_platform") or "google").strip().lower()
    raw_keywords = payload.get("keywords")
    if isinstance(raw_keywords, str):
        keywords = [k.strip() for k in raw_keywords.splitlines() if k.strip()]
    elif isinstance(raw_keywords, list):
        keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
    else:
        keywords = []

    raw_urls = payload.get("target_urls")
    if isinstance(raw_urls, str):
        urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]
    elif isinstance(raw_urls, list):
        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
    else:
        urls = []

    if source_mode == "search":
        if not keywords:
            raise ValueError("请至少填写 1 个搜索关键词")
        normalized_urls = build_search_urls(keywords, search_platform)
    else:
        normalized_urls = expand_url_patterns(urls)
        if not normalized_urls:
            raise ValueError("请至少填写 1 个要抓取的网页链接")

    ai_prompt = str(payload.get("ai_prompt") or "").strip()
    if template_key == "ai_prompt" and not ai_prompt:
        raise ValueError("请填写你想让 AI 提取的内容要求")

    options = {
        "source_mode": source_mode,
        "search_platform": search_platform,
        "keywords": keywords[:30],
        "ai_prompt": ai_prompt[:500],
        "follow_sublinks": bool(payload.get("follow_sublinks", source_mode == "sublinks")),
        "max_sublinks": max(1, min(int(payload.get("max_sublinks") or 5), 15)),
        "extract_contacts": bool(payload.get("extract_contacts", True)),
        "save_markdown": bool(payload.get("save_markdown", template_key == "article_markdown")),
        "save_screenshot": bool(payload.get("save_screenshot", False)),
    }

    name = str(payload.get("name") or "").strip()
    if not name:
        if source_mode == "search" and keywords:
            plat_lbl = SEARCH_ENGINE_BUILDERS.get(search_platform, SEARCH_ENGINE_BUILDERS["google"])[0]
            kw_sfx = f" 等 {len(keywords)} 词" if len(keywords) > 1 else ""
            name = f"{plat_lbl} · {keywords[0][:24]}{kw_sfx}"
        else:
            first_short = re.sub(r"^https?://(?:www\.)?", "", normalized_urls[0]).rstrip("/")[:36]
            suffix = f" 等 {len(normalized_urls)} 页" if len(normalized_urls) > 1 else ""
            name = f"{SCRAPER_TEMPLATES[template_key]['label']} · {first_short}{suffix}"

    raw_fields = payload.get("schema_fields")
    if isinstance(raw_fields, str):
        schema_fields = [f.strip() for f in re.split(r"[,，\n]+", raw_fields) if f.strip()]
    elif isinstance(raw_fields, list):
        schema_fields = [str(f).strip() for f in raw_fields if str(f).strip()]
    else:
        schema_fields = list(SCRAPER_TEMPLATES[template_key]["default_fields"])
    if not schema_fields:
        schema_fields = list(SCRAPER_TEMPLATES[template_key]["default_fields"])

    raw_pool = payload.get("pool_profile_ids")
    requested_pool = [str(x).strip() for x in raw_pool if str(x).strip()] if isinstance(raw_pool, list) else []

    with db.session() as conn:
        from .. import default_browser

        def_browser_id = default_browser.get_default_browser_id(conn=conn)
        if requested_pool:
            placeholders = ",".join("?" for _ in requested_pool)
            valid_rows = conn.execute(
                f"SELECT id, name, store_guard_enabled FROM profiles WHERE id IN ({placeholders})",
                tuple(requested_pool),
            ).fetchall()
            guarded = [r["name"] for r in valid_rows if int(r["store_guard_enabled"] or 0) == 1]
            if guarded:
                raise ValueError(
                    f"防关联保护拦截：店铺窗口（{', '.join(guarded)}）已开启防关联保护，禁止加入爬虫轮转号池"
                )
            if def_browser_id and any(r["id"] == def_browser_id for r in valid_rows):
                raise ValueError("个人主环境保护拦截：个人浏览器不可加入爬虫轮转号池，防止自动抓取导致个人主号风控")
            pool_ids = [r["id"] for r in valid_rows]
        else:
            # Automatically pick up to 4 non-store, non-default-browser, non-AI-chat profiles
            auto_rows = conn.execute(
                "SELECT id, name, social_platform FROM profiles WHERE COALESCE(store_guard_enabled, 0) = 0 ORDER BY created_at ASC"
            ).fetchall()
            auto_rows = [r for r in auto_rows if not def_browser_id or r["id"] != def_browser_id]
            from .capture import _is_ai_chat_only_profile

            filtered = [r["id"] for r in auto_rows if not _is_ai_chat_only_profile(r["name"], r["social_platform"])]
            pool_ids = (filtered or [r["id"] for r in auto_rows])[:4]

        jid = _new_id("scr")
        now_iso = db.now()
        rotate_every = max(1, min(int(payload.get("rotate_every_n_urls") or 5), 200))
        max_parallel = max(1, min(int(payload.get("max_parallel_windows") or 2), 10))
        scroll_rounds = max(0, min(int(payload.get("scroll_rounds") if payload.get("scroll_rounds") is not None else 2), 10))
        swap_after = 1 if payload.get("swap_out_after", True) else 0
        webhook_url = str(payload.get("webhook_url") or "").strip()

        conn.execute(
            """
            INSERT INTO scraper_jobs (
              id, name, template_key, schema_fields, target_urls, pool_profile_ids,
              max_parallel_windows, rotate_every_n_urls, scroll_rounds, swap_out_after,
              webhook_url, options_json, status, progress_done, progress_total, cooldown_reason,
              created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', 0, ?, '', ?, ?)
            """,
            (
                jid,
                name[:140],
                template_key,
                json.dumps(schema_fields[:12], ensure_ascii=False),
                json.dumps(normalized_urls, ensure_ascii=False),
                json.dumps(pool_ids, ensure_ascii=False),
                max_parallel,
                rotate_every,
                scroll_rounds,
                swap_after,
                webhook_url,
                json.dumps(options, ensure_ascii=False),
                len(normalized_urls),
                now_iso,
                now_iso,
            ),
        )
        row = conn.execute("SELECT * FROM scraper_jobs WHERE id=?", (jid,)).fetchone()
    db.log("scraper.job_create", jid, {"name": name, "template_key": template_key, "url_count": len(normalized_urls), "source_mode": source_mode})
    return _hydrate_job_row(row, 0)


def delete_job(job_id: str) -> bool:
    with db.session() as conn:
        deleted = conn.execute("DELETE FROM scraper_jobs WHERE id=?", (job_id,)).rowcount
    return bool(deleted)


def list_records(*, job_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    cap = max(1, min(int(limit), 1000))
    clauses = ["1=1"]
    params: list[Any] = []
    if job_id and job_id != "all":
        clauses.append("r.job_id = ?")
        params.append(job_id)
    where_sql = " AND ".join(clauses)
    with db.session() as conn:
        rows = conn.execute(
            f"""
            SELECT r.*, j.name AS job_name, j.template_key, p.name AS profile_name
              FROM scraper_records r
              JOIN scraper_jobs j ON j.id = r.job_id
              LEFT JOIN profiles p ON p.id = r.profile_id
             WHERE {where_sql}
             ORDER BY r.captured_at DESC
             LIMIT ?
            """,
            (*params, cap),
        ).fetchall()
    return [_hydrate_record_row(r) for r in rows]


def create_record_manual(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Insert a structured record directly or from raw page `{url, title, text}` snapshot."""
    with db.session() as conn:
        job = conn.execute("SELECT * FROM scraper_jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            raise KeyError("采集任务不存在")

    source_url = str(payload.get("source_url") or payload.get("url") or "").strip()
    if not source_url:
        raise ValueError("缺少来源 URL")
    profile_id = str(payload.get("profile_id") or "").strip() or None

    if isinstance(payload.get("data"), dict) and payload["data"]:
        data_dict = payload["data"]
    else:
        schema_fields = json.loads(job["schema_fields"] or "[]")
        data_dict = extract_structured_record(
            template_key=job["template_key"],
            url=source_url,
            title=str(payload.get("title") or ""),
            text=str(payload.get("text") or ""),
            elements=payload.get("elements") if isinstance(payload.get("elements"), list) else None,
            schema_fields=schema_fields,
        )

    rid = _new_id("srec")
    now_iso = db.now()
    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO scraper_records (id, job_id, source_url, profile_id, data_json, exported_to_social, captured_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (rid, job_id, source_url, profile_id, json.dumps(data_dict, ensure_ascii=False), now_iso),
        )
        row = conn.execute(
            """
            SELECT r.*, j.name AS job_name, j.template_key, p.name AS profile_name
              FROM scraper_records r
              JOIN scraper_jobs j ON j.id = r.job_id
              LEFT JOIN profiles p ON p.id = r.profile_id
             WHERE r.id = ?
            """,
            (rid,),
        ).fetchone()
    return _hydrate_record_row(row)


def delete_record(record_id: str) -> bool:
    with db.session() as conn:
        deleted = conn.execute("DELETE FROM scraper_records WHERE id=?", (record_id,)).rowcount
    return bool(deleted)


def _post_webhook_best_effort(webhook_url: str, payload: dict[str, Any]) -> None:
    from .. import webhooks

    clean = (webhook_url or "").strip()
    if not clean.startswith(("http://", "https://")):
        return
    if webhooks.is_im_bot_url(clean):
        rec = payload.get("record") if isinstance(payload.get("record"), dict) else {}
        src = str((rec or {}).get("source_url") or "")
        data_preview = json.dumps((rec or {}).get("data") or payload, ensure_ascii=False)[:220]
        msg = f"来源：{src}\n提取摘要：{data_preview}" if src else data_preview
        webhooks.send_webhook(clean, "网页数据采集入库", msg, tag="Moltskin 数据采集", event="moltskin.scraper", extra=payload)
        return
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            clean,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "Moltskin-ScraperHub/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4.0):  # noqa: S310
            pass
    except Exception:  # noqa: BLE001
        pass


def execute_scraper_job(job_id: str, *, reset_progress: bool = False) -> dict[str, Any]:
    """Execute a scraper job with multi-window rotation, circuit-breaker cooldown, and RAM swap-out."""
    from .. import launcher

    with _job_lock:
        if job_id in _running_jobs:
            return {"job_id": job_id, "status": "running", "summary": "采集任务正在运行中"}
        _running_jobs.add(job_id)

    try:
        with db.session() as conn:
            job = conn.execute("SELECT * FROM scraper_jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise KeyError("采集任务不存在")
            target_urls: list[str] = json.loads(job["target_urls"] or "[]")
            pool_ids: list[str] = json.loads(job["pool_profile_ids"] or "[]")
            schema_fields: list[str] = json.loads(job["schema_fields"] or "[]")

            from .. import default_browser

            def_browser_id = default_browser.get_default_browser_id(conn=conn)
            if pool_ids:
                placeholders = ",".join("?" for _ in pool_ids)
                prof_rows = conn.execute(
                    f"SELECT * FROM profiles WHERE id IN ({placeholders}) AND COALESCE(store_guard_enabled, 0) = 0",
                    tuple(pool_ids),
                ).fetchall()
            else:
                prof_rows = conn.execute(
                    "SELECT * FROM profiles WHERE COALESCE(store_guard_enabled, 0) = 0 ORDER BY created_at ASC LIMIT 8"
                ).fetchall()
            if def_browser_id:
                prof_rows = [r for r in prof_rows if r["id"] != def_browser_id][:4]
            else:
                prof_rows = prof_rows[:4]

            start_idx = 0 if (reset_progress or int(job["progress_done"] or 0) >= len(target_urls)) else int(job["progress_done"] or 0)
            conn.execute(
                "UPDATE scraper_jobs SET status='running', progress_done=?, progress_total=?, cooldown_reason='', last_run_at=?, updated_at=? WHERE id=?",
                (start_idx, len(target_urls), db.now(), db.now(), job_id),
            )

        if not prof_rows:
            with db.session() as conn:
                conn.execute(
                    "UPDATE scraper_jobs SET status='failed', cooldown_reason=?, updated_at=? WHERE id=?",
                    ("未找到可用于采集的非店铺隔离窗口，请先创建采集号池窗口", db.now(), job_id),
                )
            return {
                "job_id": job_id,
                "status": "failed",
                "captured_count": 0,
                "cooldown_reason": "未找到可用于采集的非店铺隔离窗口",
            }

        profiles = [dict(r) for r in prof_rows]
        rotate_every = max(1, int(job["rotate_every_n_urls"] or 5))
        scroll_rounds = max(0, int(job["scroll_rounds"] or 0))
        swap_after = bool(job["swap_out_after"])
        template_key = str(job["template_key"] or "kol_contact")
        webhook_url = str(job["webhook_url"] or "").strip()
        try:
            job_options: dict[str, Any] = json.loads(job["options_json"] or "{}") if "options_json" in job.keys() else {}
        except Exception:  # noqa: BLE001
            job_options = {}

        done_count = start_idx
        captured_count = 0
        cooldown_hit_reason = ""
        url_cursor = start_idx
        pool_cursor = 0

        while url_cursor < len(target_urls):
            # Pick next window not currently in cooldown or occupied by another lease
            now_ts = time.time()
            chosen_prof: dict[str, Any] | None = None
            any_cooldown = False
            any_busy = False
            for offset in range(len(profiles)):
                cand = profiles[(pool_cursor + offset) % len(profiles)]
                if _window_cooldown_until.get(cand["id"], 0.0) > now_ts:
                    any_cooldown = True
                    continue
                if memory_governor.has_active_lease(cand["id"]):
                    any_busy = True
                    continue
                chosen_prof = cand
                pool_cursor = (pool_cursor + offset + 1) % len(profiles)
                break

            if chosen_prof is None:
                busy_only = any_busy and not any_cooldown
                pause_kind = "busy" if busy_only else "cooldown"
                default_reason = (
                    "号池内窗口正被其他任务占用，已暂停等待重试"
                    if busy_only
                    else "号池内所有采集窗口均触发频控或验证冷却保护，已暂停等待人工复核"
                )
                cooldown_hit_reason = cooldown_hit_reason or default_reason
                with db.session() as conn:
                    conn.execute(
                        "UPDATE scraper_jobs SET status='paused_cooldown', progress_done=?, cooldown_reason=?, updated_at=? WHERE id=?",
                        (done_count, cooldown_hit_reason, db.now(), job_id),
                    )
                db.log("scraper.cooldown_pause", job_id, {"reason": cooldown_hit_reason, "done": done_count, "pause_kind": pause_kind})
                return {
                    "job_id": job_id,
                    "status": "paused_cooldown",
                    "pause_kind": pause_kind,
                    "captured_count": captured_count,
                    "progress_done": done_count,
                    "progress_total": len(target_urls),
                    "cooldown_reason": cooldown_hit_reason,
                }

            pid = chosen_prof["id"]
            batch_urls = target_urls[url_cursor : url_cursor + rotate_every]
            launched_here = False
            lease_owner = f"scraper:{job_id}:{pid}:{time.monotonic_ns()}"
            if not memory_governor.try_acquire_lease(pid, f"scraper:{job_id}", owner=lease_owner):
                _window_cooldown_until[pid] = time.time() + 10.0
                cooldown_hit_reason = f"[{chosen_prof['name']}] 窗口正被其他任务占用，稍后重试"
                continue
            try:
                with db.session() as conn:
                    active_sess = conn.execute(
                        "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
                        (pid,),
                    ).fetchone()
                was_running = active_sess is not None
                if not was_running:
                    memory_governor.ensure_capacity_for_launch(pid, force_evict_idle=True)
                    launcher.launch(pid, actor="scraper_hub", background=True)
                    launched_here = True
                    time.sleep(0.6)

                profile_dir = config.stored_profile_directory(pid, chosen_prof["user_data_dir"])
                req_fields = schema_fields[:12] if template_key == "custom_schema" else None

                for target_url in batch_urls:
                    cdp.navigate(profile_dir, target_url, wait_until="domcontentloaded", timeout=18.0)
                    for _ in range(scroll_rounds):
                        try:
                            cdp.scroll(profile_dir, delta_y=560.0, humanize_input=True)
                            time.sleep(0.25)
                        except Exception:  # noqa: BLE001
                            break

                    snap = cdp.snapshot(
                        profile_dir,
                        max_elements=140,
                        include_text=True,
                        requested_fields=req_fields,
                    )
                    snap_url = str(snap.get("url") or target_url)
                    snap_title = str(snap.get("title") or "")
                    snap_text = str(snap.get("text") or "")
                    snap_elements = snap.get("elements") if isinstance(snap.get("elements"), list) else []

                    trigger = detect_cooldown_trigger(snap_url, snap_title, snap_text)
                    if trigger:
                        _window_cooldown_until[pid] = time.time() + 900.0
                        cooldown_hit_reason = f"[{chosen_prof['name']}] {trigger}"
                        break

                    record_data = extract_structured_record(
                        template_key=template_key,
                        url=snap_url,
                        title=snap_title,
                        text=snap_text,
                        elements=snap_elements,
                        schema_fields=schema_fields,
                    )
                    record_data = _enrich_record_with_options(
                        record_data,
                        options=job_options,
                        profile_dir=profile_dir,
                        url=snap_url,
                        title=snap_title,
                        text=snap_text,
                    )
                    rec = create_record_manual(
                        job_id,
                        {
                            "source_url": snap_url or target_url,
                            "profile_id": pid,
                            "data": record_data,
                        },
                    )
                    if webhook_url:
                        _post_webhook_best_effort(webhook_url, {"job_id": job_id, "record": rec})
                    captured_count += 1

                    # Optional 2-level sublink follow (e.g. search results / directory -> detail pages)
                    if job_options.get("follow_sublinks"):
                        child_urls = _extract_candidate_sublinks(
                            snap_url,
                            snap_elements,
                            int(job_options.get("max_sublinks") or 5),
                        )
                        for child_url in child_urls:
                            try:
                                cdp.navigate(profile_dir, child_url, wait_until="domcontentloaded", timeout=15.0)
                                c_snap = cdp.snapshot(profile_dir, max_elements=120, include_text=True, requested_fields=req_fields)
                                c_url = str(c_snap.get("url") or child_url)
                                c_title = str(c_snap.get("title") or "")
                                c_text = str(c_snap.get("text") or "")
                                c_els = c_snap.get("elements") if isinstance(c_snap.get("elements"), list) else []
                                if detect_cooldown_trigger(c_url, c_title, c_text):
                                    break
                                c_data = extract_structured_record(
                                    template_key=template_key,
                                    url=c_url,
                                    title=c_title,
                                    text=c_text,
                                    elements=c_els,
                                    schema_fields=schema_fields,
                                )
                                c_data = _enrich_record_with_options(
                                    c_data,
                                    options=job_options,
                                    profile_dir=profile_dir,
                                    url=c_url,
                                    title=c_title,
                                    text=c_text,
                                )
                                c_rec = create_record_manual(
                                    job_id,
                                    {"source_url": c_url, "profile_id": pid, "data": c_data},
                                )
                                if webhook_url:
                                    _post_webhook_best_effort(webhook_url, {"job_id": job_id, "record": c_rec})
                                captured_count += 1
                            except Exception:  # noqa: BLE001
                                continue

                    done_count += 1
                    url_cursor += 1
                    with db.session() as conn:
                        conn.execute(
                            "UPDATE scraper_jobs SET progress_done=?, updated_at=? WHERE id=?",
                            (done_count, db.now(), job_id),
                        )
            except Exception as exc:  # noqa: BLE001
                _window_cooldown_until[pid] = time.time() + 120.0
                cooldown_hit_reason = f"[{chosen_prof['name']}] 窗口执行异常：{exc}"
            finally:
                released = memory_governor.release_lease(pid, owner=lease_owner)
                if released and swap_after and launched_here and not int(chosen_prof.get("pinned_resident") or 0):
                    try:
                        memory_governor.hibernate_profile(pid, reason="scraper_slice_swap", force=False)
                    except Exception:  # noqa: BLE001
                        pass

        final_status = "completed" if done_count >= len(target_urls) else "paused_cooldown"
        with db.session() as conn:
            conn.execute(
                "UPDATE scraper_jobs SET status=?, progress_done=?, cooldown_reason=?, updated_at=? WHERE id=?",
                (final_status, done_count, "" if final_status == "completed" else cooldown_hit_reason, db.now(), job_id),
            )
        db.log(
            "scraper.job_finish",
            job_id,
            {"status": final_status, "captured_count": captured_count, "done": done_count},
        )
        return {
            "job_id": job_id,
            "status": final_status,
            "captured_count": captured_count,
            "progress_done": done_count,
            "progress_total": len(target_urls),
            "cooldown_reason": "" if final_status == "completed" else cooldown_hit_reason,
        }
    finally:
        with _job_lock:
            _running_jobs.discard(job_id)


def push_records_to_social_signals(
    record_ids: list[str],
    *,
    target_profile_id: str | None = None,
) -> dict[str, Any]:
    """Bridge scraped KOLs / B2B leads / pain-point threads into Social Ops `#page-social-radar`."""
    clean_ids = [str(x).strip() for x in (record_ids or []) if str(x).strip()]
    if not clean_ids:
        raise ValueError("请先勾选要转入社媒建联池的采集结果")

    placeholders = ",".join("?" for _ in clean_ids)
    with db.session() as conn:
        rows = conn.execute(
            f"""
            SELECT r.*, j.name AS job_name, j.template_key
              FROM scraper_records r
              JOIN scraper_jobs j ON j.id = r.job_id
             WHERE r.id IN ({placeholders})
             ORDER BY r.captured_at DESC
            """,
            tuple(clean_ids),
        ).fetchall()

    created_signals: list[dict[str, Any]] = []
    skipped_already = 0

    for r in rows:
        if int(r["exported_to_social"] or 0) == 1:
            skipped_already += 1
            continue
        try:
            data = json.loads(r["data_json"] or "{}")
        except json.JSONDecodeError:
            data = {}

        platform = str(data.get("platform") or _infer_platform_from_url(r["source_url"]) or "Web")
        author_handle = (
            str(data.get("handle") or data.get("author_handle") or data.get("company_name") or "@prospect").strip()
        )
        email = str(data.get("email") or "").strip()
        followers = str(data.get("followers") or "").strip()
        summary = (
            str(
                data.get("bio_summary")
                or data.get("pain_points")
                or data.get("high_intent_quotes")
                or data.get("summary")
                or data.get("product_title")
                or r["source_url"]
            ).strip()
        )

        meta_bits = [b for b in (f"粉丝 {followers}" if followers and followers != "—" else "", f"邮箱 {email}" if email else "") if b]
        prefix = f"【采集流转 · {' / '.join(meta_bits)}】" if meta_bits else "【采集流转线索】"
        content = f"{prefix} {summary}"[:480]

        if r["template_key"] == "kol_contact":
            suggested_reply = (
                f"Hi {author_handle}, loved your recent content! We're shipping a new creator workflow "
                f"product and would love to send a free unit + discuss a paid collab."
            )
        elif r["template_key"] == "b2b_lead_directory":
            suggested_reply = (
                f"Hi {author_handle} team — reaching out regarding wholesale / OEM partnership opportunities. "
                f"Happy to share our latest catalog & sample kit."
            )
        else:
            suggested_reply = (
                "Saw your post about this workflow pain point — we built a lightweight solution specifically "
                "for this scenario. Happy to share a free trial link if helpful!"
            )

        sig = social_ops.create_signal(
            {
                "platform": platform,
                "profile_id": target_profile_id or r["profile_id"],
                "signal_type": "lead",
                "sentiment": "high_intent",
                "author_handle": author_handle[:64],
                "keyword_matched": f"采集:{r['template_key']}",
                "content": content,
                "source_url": r["source_url"],
                "ai_suggested_reply": suggested_reply,
            }
        )
        created_signals.append(sig)
        with db.session() as conn:
            conn.execute("UPDATE scraper_records SET exported_to_social=1 WHERE id=?", (r["id"],))

    db.log(
        "scraper.push_to_social",
        None,
        {"pushed_count": len(created_signals), "skipped_already": skipped_already},
    )
    return {
        "pushed_count": len(created_signals),
        "skipped_already": skipped_already,
        "signals": created_signals,
    }


def export_records_csv(job_id: str | None = None) -> str:
    records = list_records(job_id=job_id, limit=1000)
    all_keys: list[str] = []
    for r in records:
        for k in r.get("data", {}).keys():
            if k not in all_keys:
                all_keys.append(k)
    buf = io.StringIO()
    writer = csv.writer(buf)
    headers = ["record_id", "job_name", "template_key", "source_url", "window_name", "exported_to_social", "captured_at", *all_keys]
    writer.writerow(headers)
    for r in records:
        data = r.get("data") or {}
        writer.writerow(
            [
                r["id"],
                r.get("job_name") or "",
                r.get("template_key") or "",
                r["source_url"],
                r.get("profile_name") or "",
                "yes" if r.get("exported_to_social") else "no",
                r["captured_at"],
                *[str(data.get(k, "")) for k in all_keys],
            ]
        )
    return buf.getvalue()


def export_records_jsonl(job_id: str | None = None) -> str:
    records = list_records(job_id=job_id, limit=1000)
    lines = []
    for r in records:
        lines.append(
            json.dumps(
                {
                    "id": r["id"],
                    "job_id": r["job_id"],
                    "job_name": r.get("job_name") or "",
                    "template_key": r.get("template_key") or "",
                    "source_url": r["source_url"],
                    "profile_id": r.get("profile_id"),
                    "profile_name": r.get("profile_name") or "",
                    "exported_to_social": bool(r.get("exported_to_social")),
                    "captured_at": r["captured_at"],
                    "data": r.get("data") or {},
                },
                ensure_ascii=False,
            )
        )
    return "\n".join(lines) + ("\n" if lines else "")


def export_records_markdown(job_id: str | None = None) -> str:
    records = list_records(job_id=job_id, limit=500)
    if not records:
        return "# 网页采集结果导出\n\n暂无采集记录。\n"
    blocks = ["# 网页采集结果导出", ""]
    for idx, r in enumerate(records, 1):
        data = r.get("data") or {}
        title = (
            data.get("title")
            or data.get("product_title")
            or data.get("company_name")
            or data.get("display_name")
            or data.get("page_title")
            or r["source_url"]
        )
        blocks.append(f"## {idx}. {title}")
        blocks.append(f"- **来源链接**：{r['source_url']}")
        blocks.append(f"- **所属任务**：{r.get('job_name') or '—'} · 抓取时间：{r['captured_at']}")
        for k, v in data.items():
            if k in ("markdown_body", "screenshot_file") or v is None or str(v).strip() in ("", "—"):
                continue
            blocks.append(f"- **{k}**：{v}")
        if data.get("markdown_body"):
            blocks.append("\n### 正文内容\n")
            blocks.append(str(data["markdown_body"]))
        blocks.append("\n---\n")
    return "\n".join(blocks)

