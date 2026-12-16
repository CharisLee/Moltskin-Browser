"""Upper-Layer Social Media Operations Suite (Calendar, Analytics/Shadowban Check & Radar).

Designed as a vertical operations shell on top of Moltskin's anti-detect browser kernel
and `memory_governor` time-sliced memory pool, with domain-extensible task tables ready
for E-Commerce (`domain='ecommerce'`) and Data Scraping (`domain='scraper'`).
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import time
from typing import Any

from .. import cdp, config, db, memory_governor


from .common import PLATFORM_HOME_URLS, _new_id, _primary_platform
from .calendar import create_calendar_task

# ---------------------------------------------------------------------------
# 4. 7/14-Day Escalating Account Warmup Playbooks & Cold-Start Post Lock
# ---------------------------------------------------------------------------

WARMUP_PLAYBOOKS: dict[str, dict[str, Any]] = {
    "tiktok_7d": {
        "key": "tiktok_7d",
        "platform": "TikTok",
        "icon": "tiktok",
        "label": "TikTok 新号破冷启动",
        "summary": "搜索赛道关键词模拟完播停留，前 3 天禁发帖，自然打上垂类推荐标签",
        "total_days": 7,
        "cold_start_days": 3,
        "default_minutes": 12,
        "phases": [
            "Day 1–3 冷启动：搜索赛道词刷 For You 完播停留，暂不发帖",
            "Day 4–5 轻互动：随机点赞收藏同垂类视频，自动解锁发帖",
            "Day 6–7 首投期：正常发布原创视频，观察基础播放池",
        ],
    },
    "reddit_karma_14d": {
        "key": "reddit_karma_14d",
        "platform": "Reddit",
        "icon": "reddit",
        "label": "Reddit 社区攒 Karma",
        "summary": "浏览目标 Subreddit 长帖与随机 Upvote，前 4 天禁发主帖稳步提权",
        "total_days": 14,
        "cold_start_days": 4,
        "default_minutes": 15,
        "phases": [
            "Day 1–4 潜水期：浏览垂直版块长帖并随机 Upvote，禁发主帖",
            "Day 5–10 评论期：在热帖下自然回复积累 Comment Karma",
            "Day 11–14 成熟期：信誉分达标，可正常发布讨论主帖",
        ],
    },
    "x_authority_7d": {
        "key": "x_authority_7d",
        "platform": "X",
        "icon": "x",
        "label": "X 防冻结与权重预热",
        "summary": "浏览同赛道长推串、添加书签与轻量互动，降低新号风控折叠率",
        "total_days": 7,
        "cold_start_days": 3,
        "default_minutes": 10,
        "phases": [
            "Day 1–3 静默期：阅读同领域推文串并收藏书签，暂不发推",
            "Day 4–5 互动期：在头部推文下补充高质量回复积累权重",
            "Day 6–7 发布期：开启日常原创推文发布",
        ],
    },
    "instagram_7d": {
        "key": "instagram_7d",
        "platform": "Instagram",
        "icon": "instagram",
        "label": "Instagram 视觉号预热",
        "summary": "浏览 Explore 与 Reels 完播停留并收藏灵感帖，建立同调性推荐池",
        "total_days": 7,
        "cold_start_days": 3,
        "default_minutes": 10,
        "phases": [
            "Day 1–3 浏览期：刷 Explore 与同调性账号收藏帖子，暂不发帖",
            "Day 4–5 互动期：完整观看 Story 并随机点赞同垂类 Reels",
            "Day 6–7 首发期：解锁图文轮播与 Reels 正常发布",
        ],
    },
    "youtube_7d": {
        "key": "youtube_7d",
        "platform": "YouTube",
        "icon": "youtube",
        "label": "YouTube 频道与 Shorts 预热",
        "summary": "观看同领域长视频与 Shorts 信息流，沉淀真实观看历史与受众画像",
        "total_days": 7,
        "cold_start_days": 3,
        "default_minutes": 12,
        "phases": [
            "Day 1–3 观影期：搜索行业词自然观看长视频与 Shorts，暂不上传",
            "Day 4–5 订阅期：订阅同赛道频道并随机点赞优质内容",
            "Day 6–7 首投期：解锁 Shorts 与长视频日常排期上传",
        ],
    },
    "linkedin_ssi_14d": {
        "key": "linkedin_ssi_14d",
        "platform": "LinkedIn",
        "icon": "linkedin",
        "label": "LinkedIn B2B 账号预热",
        "summary": "每日自然阅读行业动态并轻量互动，稳步提升职场号信誉度",
        "total_days": 14,
        "cold_start_days": 4,
        "default_minutes": 10,
        "phases": [
            "Day 1–4 静置期：完善职业资料，每日阅读行业动态流",
            "Day 5–9 互动期：给同行动态点赞评论，少量发送连接请求",
            "Day 10–14 投产期：解锁行业图文发布与客户建联",
        ],
    },
}


_CUSTOM_TPL_PLATFORMS: dict[str, tuple[str, str]] = {
    "tiktok": ("TikTok", "tiktok"),
    "reddit": ("Reddit", "reddit"),
    "x": ("X", "x"),
    "instagram": ("Instagram", "instagram"),
    "youtube": ("YouTube", "youtube"),
    "facebook": ("Facebook", "facebook"),
    "linkedin": ("LinkedIn", "linkedin"),
    "pinterest": ("Pinterest", "pinterest"),
    "discord": ("Discord", "discord"),
    "telegram": ("Telegram", "telegram"),
    "custom": ("Web", "custom"),
}


def _ensure_custom_tpl_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS social_warmup_templates (
          key              TEXT PRIMARY KEY,
          label            TEXT NOT NULL,
          platform         TEXT NOT NULL DEFAULT 'Web',
          icon             TEXT NOT NULL DEFAULT 'custom',
          summary          TEXT NOT NULL DEFAULT '',
          target_urls      TEXT NOT NULL DEFAULT '[]',
          default_keywords TEXT NOT NULL DEFAULT '',
          total_days       INTEGER NOT NULL DEFAULT 7,
          cold_start_days  INTEGER NOT NULL DEFAULT 3,
          default_minutes  INTEGER NOT NULL DEFAULT 10,
          scroll_steps     INTEGER NOT NULL DEFAULT 3,
          created_at       TEXT NOT NULL,
          updated_at       TEXT NOT NULL
        )
        """
    )


def _hydrate_custom_tpl_row(row: Any) -> dict[str, Any]:
    r = dict(row)
    try:
        urls = json.loads(r.get("target_urls") or "[]")
        if not isinstance(urls, list):
            urls = []
    except Exception:  # noqa: BLE001
        urls = []
    total = max(1, int(r.get("total_days") or 7))
    cold = max(0, min(int(r.get("cold_start_days") or 0), total))
    mins = max(3, min(int(r.get("default_minutes") or 10), 60))
    scrolls = max(1, min(int(r.get("scroll_steps") or 3), 15))
    plat = str(r.get("platform") or "Web")
    url_hint = f"访问 {len(urls)} 个指定站点" if urls else f"浏览 {plat} 推荐流"
    summary = str(r.get("summary") or "").strip() or (
        f"{url_hint}并拟人滚动停留，前 {cold} 天禁发帖保护" if cold > 0 else f"{url_hint}并拟人滚动停留，日常活跃保号"
    )
    phases = [
        f"Day 1–{cold} 冷启动：{url_hint}积累 Cookie，暂不发帖" if cold > 0 else f"日常预热：{url_hint}模拟自然停留",
        f"中期活跃：搜索兴趣词并执行 {scrolls} 轮惯性滚动浏览",
        f"Day {total} 稳态期：完成预热周期，账号可正常排期发布",
    ]
    return {
        "key": r["key"],
        "platform": plat,
        "icon": r.get("icon") or "custom",
        "label": r["label"],
        "summary": summary,
        "target_urls": urls,
        "default_keywords": r.get("default_keywords") or "",
        "total_days": total,
        "cold_start_days": cold,
        "default_minutes": mins,
        "scroll_steps": scrolls,
        "phases": phases,
        "custom": True,
    }


def _all_playbooks_map(conn) -> dict[str, dict[str, Any]]:
    _ensure_custom_tpl_table(conn)
    merged: dict[str, dict[str, Any]] = {
        k: {**v, "custom": False, "target_urls": [], "default_keywords": "", "scroll_steps": 2}
        for k, v in WARMUP_PLAYBOOKS.items()
    }
    rows = conn.execute("SELECT * FROM social_warmup_templates ORDER BY created_at ASC").fetchall()
    for row in rows:
        item = _hydrate_custom_tpl_row(row)
        merged[item["key"]] = item
    return merged


def _parse_and_validate_tpl_payload(payload: dict[str, Any]) -> dict[str, Any]:
    label = str(payload.get("label") or "").strip()[:48]
    if not label:
        raise ValueError("请填写自定义养号模版名称")
    raw_icon = str(payload.get("icon") or payload.get("platform_key") or "custom").strip().lower()
    plat_label, icon_key = _CUSTOM_TPL_PLATFORMS.get(raw_icon, ("Web", "custom"))
    if payload.get("platform") and str(payload["platform"]).strip() and raw_icon not in _CUSTOM_TPL_PLATFORMS:
        plat_label = str(payload["platform"]).strip()[:24]

    raw_urls = payload.get("target_urls")
    if isinstance(raw_urls, str):
        lines = [ln.strip() for ln in raw_urls.replace(",", "\n").splitlines() if ln.strip()]
    elif isinstance(raw_urls, list):
        lines = [str(ln).strip() for ln in raw_urls if str(ln).strip()]
    else:
        lines = []
    cleaned_urls = config.validate_startup_urls(lines[:8]) if lines else []

    total_days = max(1, min(int(payload.get("total_days") or 7), 60))
    cold_raw = payload.get("cold_start_days")
    cold_days = max(0, min(int(cold_raw if cold_raw is not None else 3), total_days))
    default_minutes = max(3, min(int(payload.get("default_minutes") or 10), 60))
    scroll_steps = max(1, min(int(payload.get("scroll_steps") or 3), 15))
    default_keywords = str(payload.get("default_keywords") or "").strip()[:120]
    summary = str(payload.get("summary") or "").strip()[:140]
    return {
        "label": label,
        "platform": plat_label,
        "icon": icon_key,
        "summary": summary,
        "target_urls": cleaned_urls,
        "default_keywords": default_keywords,
        "total_days": total_days,
        "cold_start_days": cold_days,
        "default_minutes": default_minutes,
        "scroll_steps": scroll_steps,
    }


def save_custom_warmup_template(payload: dict[str, Any], tpl_key: str | None = None) -> dict[str, Any]:
    parsed = _parse_and_validate_tpl_payload(payload)
    ts = db.now()
    with db.session() as conn:
        _ensure_custom_tpl_table(conn)
        if tpl_key:
            if tpl_key in WARMUP_PLAYBOOKS:
                raise ValueError("系统预置模版不可直接覆盖，请新建自定义模版")
            cur = conn.execute("SELECT key FROM social_warmup_templates WHERE key = ?", (tpl_key,)).fetchone()
            if cur is None:
                raise KeyError("自定义模版不存在")
            key = tpl_key
            conn.execute(
                """
                UPDATE social_warmup_templates
                   SET label=?, platform=?, icon=?, summary=?, target_urls=?, default_keywords=?,
                       total_days=?, cold_start_days=?, default_minutes=?, scroll_steps=?, updated_at=?
                 WHERE key=?
                """,
                (
                    parsed["label"], parsed["platform"], parsed["icon"], parsed["summary"],
                    json.dumps(parsed["target_urls"], ensure_ascii=False), parsed["default_keywords"],
                    parsed["total_days"], parsed["cold_start_days"], parsed["default_minutes"],
                    parsed["scroll_steps"], ts, key,
                ),
            )
        else:
            key = _new_id("wtpl")
            conn.execute(
                """
                INSERT INTO social_warmup_templates (
                  key, label, platform, icon, summary, target_urls, default_keywords,
                  total_days, cold_start_days, default_minutes, scroll_steps, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key, parsed["label"], parsed["platform"], parsed["icon"], parsed["summary"],
                    json.dumps(parsed["target_urls"], ensure_ascii=False), parsed["default_keywords"],
                    parsed["total_days"], parsed["cold_start_days"], parsed["default_minutes"],
                    parsed["scroll_steps"], ts, ts,
                ),
            )
        row = conn.execute("SELECT * FROM social_warmup_templates WHERE key = ?", (key,)).fetchone()
    return _hydrate_custom_tpl_row(row)


def delete_custom_warmup_template(tpl_key: str) -> bool:
    if tpl_key in WARMUP_PLAYBOOKS:
        raise ValueError("系统预置模版不可删除")
    with db.session() as conn:
        _ensure_custom_tpl_table(conn)
        deleted = conn.execute("DELETE FROM social_warmup_templates WHERE key = ?", (tpl_key,)).rowcount
    return bool(deleted)


def _fallback_tpl_for_plan(d: dict[str, Any]) -> dict[str, Any]:
    total = max(1, int(d.get("total_days") or 7))
    plat = str(d.get("platform") or "Web")
    return {
        "key": d.get("template_key") or "custom",
        "platform": plat,
        "icon": plat.lower() if plat.lower() in _CUSTOM_TPL_PLATFORMS else "custom",
        "label": f"{plat} 自定义养号",
        "total_days": total,
        "cold_start_days": 0,
        "default_minutes": int(d.get("daily_minutes") or 10),
        "scroll_steps": 3,
        "target_urls": [],
        "phases": [
            f"日常浏览：{plat} 页面自然停留与滚动",
            f"互动积累：{plat} 推荐流阅读",
            "稳态期：完成养号周期",
        ],
    }


def _stage_and_note_for_day(tpl: dict[str, Any], day: int) -> tuple[str, int, str]:
    total = int(tpl["total_days"])
    cold = int(tpl["cold_start_days"])
    phases = tpl["phases"]
    if cold > 0 and day <= cold:
        return ("cold_start", 1, phases[0])
    if day < total - 1:
        return ("engagement_build", 0, phases[1])
    if day < total:
        return ("post_ready", 0, phases[2])
    return ("graduated", 0, "已完成养号周期，账号权重稳定可正常发布")


def _hydrate_warmup_row(row: Any, playbooks_map: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    d = dict(row)
    d["post_lock"] = bool(d.get("post_lock", 0))
    lookup = playbooks_map if playbooks_map is not None else WARMUP_PLAYBOOKS
    tpl = lookup.get(d.get("template_key") or "tiktok_7d") or _fallback_tpl_for_plan(d)
    d["template_label"] = tpl["label"]
    d["template_icon"] = tpl.get("icon", "custom")
    d["phases"] = tpl["phases"]
    d["progress_note"] = _stage_and_note_for_day(tpl, int(d.get("current_day") or 1))[2]
    d["hibernated"] = bool(d.get("hibernated_at"))
    return d


def list_warmup_plans() -> dict[str, Any]:
    with db.session() as conn:
        pb_map = _all_playbooks_map(conn)
        rows = conn.execute(
            """
            SELECT w.*, p.name AS profile_name, p.account_username, p.status AS profile_status,
                   p.hibernated_at, px.country AS proxy_country
              FROM social_warmup_plans w
              JOIN profiles p ON p.id = w.profile_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
             ORDER BY w.created_at DESC
            """
        ).fetchall()
    plans = [_hydrate_warmup_row(r, pb_map) for r in rows]
    cold_locked = sum(1 for x in plans if x["post_lock"] and x["status"] == "active")
    graduated = sum(1 for x in plans if x["stage"] in ("post_ready", "graduated"))
    avg_trust = round(sum(int(x["trust_score"] or 0) for x in plans) / len(plans)) if plans else 0
    return {
        "summary": {
            "total_plans": len(plans),
            "cold_locked_count": cold_locked,
            "graduated_count": graduated,
            "avg_trust_score": avg_trust,
        },
        "playbooks": list(pb_map.values()),
        "plans": plans,
    }


def enroll_warmup_plan(payload: dict[str, Any]) -> dict[str, Any]:
    raw_pids = payload.get("profile_ids")
    if isinstance(raw_pids, list) and raw_pids:
        pids = [str(x).strip() for x in raw_pids if str(x).strip()]
    elif payload.get("profile_id"):
        pids = [str(payload["profile_id"]).strip()]
    else:
        pids = []
    if not pids:
        raise ValueError("请选择要加入阶梯养号剧本的窗口")

    template_key = str(payload.get("template_key") or "tiktok_7d").strip()
    with db.session() as conn:
        pb_map = _all_playbooks_map(conn)
    tpl = pb_map.get(template_key) or WARMUP_PLAYBOOKS["tiktok_7d"]
    niche = str(payload.get("niche_keywords") if payload.get("niche_keywords") is not None else tpl.get("default_keywords") or "").strip()
    daily_min = max(3, min(int(payload.get("daily_minutes") or tpl["default_minutes"]), 60))
    start_day = max(1, min(int(payload.get("current_day") or 1), int(tpl["total_days"])))
    stage, post_lock, note = _stage_and_note_for_day(tpl, start_day)
    init_trust = min(95, 20 + start_day * (70 // max(1, int(tpl["total_days"]))))

    enrolled: list[dict[str, Any]] = []
    now_iso = db.now()
    with db.session() as conn:
        for pid in pids:
            prof = conn.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
            if prof is None:
                continue
            plat = (tpl["platform"] if tpl["platform"] != "Web" else "") or _primary_platform(prof["social_platform"])
            existing = conn.execute("SELECT id FROM social_warmup_plans WHERE profile_id=?", (pid,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE social_warmup_plans
                       SET platform=?, template_key=?, total_days=?, current_day=?, stage=?,
                           post_lock=?, niche_keywords=?, daily_minutes=?, trust_score=?,
                           progress_note=?, status='active', updated_at=?
                     WHERE profile_id=?
                    """,
                    (
                        plat, tpl["key"], tpl["total_days"], start_day, stage,
                        post_lock, niche, daily_min, init_trust, note, now_iso, pid,
                    ),
                )
            else:
                wid = _new_id("wmp")
                conn.execute(
                    """
                    INSERT INTO social_warmup_plans (
                      id, profile_id, platform, template_key, total_days, current_day,
                      stage, post_lock, niche_keywords, daily_minutes, trust_score,
                      progress_note, runs_completed, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'active', ?, ?)
                    """,
                    (
                        wid, pid, plat, tpl["key"], tpl["total_days"], start_day,
                        stage, post_lock, niche, daily_min, init_trust, note, now_iso, now_iso,
                    ),
                )
            row = conn.execute(
                """
                SELECT w.*, p.name AS profile_name, p.account_username, p.status AS profile_status,
                       p.hibernated_at, px.country AS proxy_country
                  FROM social_warmup_plans w
                  JOIN profiles p ON p.id = w.profile_id
                  LEFT JOIN proxies px ON px.id = p.proxy_id
                 WHERE w.profile_id = ?
                """,
                (pid,),
            ).fetchone()
            enrolled.append(_hydrate_warmup_row(row, pb_map))
    db.log("social.warmup_enroll", None, {"template_key": tpl["key"], "count": len(enrolled)})
    return {"enrolled_count": len(enrolled), "plans": enrolled}


def update_warmup_plan(plan_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        pb_map = _all_playbooks_map(conn)
        cur = conn.execute("SELECT * FROM social_warmup_plans WHERE id=?", (plan_id,)).fetchone()
        if cur is None:
            raise KeyError("养号计划不存在")
        post_lock = (1 if payload["post_lock"] else 0) if "post_lock" in payload else int(cur["post_lock"])
        status = str(payload.get("status") or cur["status"]).strip()
        if status not in ("active", "paused", "completed"):
            status = cur["status"]
        conn.execute(
            "UPDATE social_warmup_plans SET post_lock=?, status=?, updated_at=? WHERE id=?",
            (post_lock, status, db.now(), plan_id),
        )
        row = conn.execute(
            """
            SELECT w.*, p.name AS profile_name, p.account_username, p.status AS profile_status,
                   p.hibernated_at, px.country AS proxy_country
              FROM social_warmup_plans w
              JOIN profiles p ON p.id = w.profile_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
             WHERE w.id = ?
            """,
            (plan_id,),
        ).fetchone()
    return _hydrate_warmup_row(row, pb_map)


def advance_warmup_day(
    plan_id: str, *, auto_launch_slice: bool = False, window_lease: memory_governor.WindowLease | None = None,
) -> dict[str, Any]:
    """Execute one daily warmup wave (optional live browser time-slice + RAM swap) and advance maturity day."""
    from .. import launcher

    with db.session() as conn:
        pb_map = _all_playbooks_map(conn)
        cur = conn.execute("SELECT * FROM social_warmup_plans WHERE id=?", (plan_id,)).fetchone()
        if cur is None:
            raise KeyError("养号计划不存在")
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (cur["profile_id"],)).fetchone()
        sess = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
            (cur["profile_id"],),
        ).fetchone()

    tpl = pb_map.get(cur["template_key"]) or _fallback_tpl_for_plan(dict(cur))
    pid = cur["profile_id"]
    was_running = sess is not None
    if (was_running or auto_launch_slice) and prof is not None:
        if window_lease and (window_lease.profile_id != pid or not window_lease.owner):
            raise memory_governor.ProfileBusy("计划与当前占用的窗口不一致")
        parent = window_lease.owner if window_lease else None
        with memory_governor.WindowLease(pid, f"warmup:{plan_id}", parent_owner=parent) as lease:
            with db.session() as conn:
                was_running = conn.execute(
                    "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
                    (pid,),
                ).fetchone() is not None
            launched_temp = False
            if not was_running and auto_launch_slice:
                memory_governor.ensure_capacity_for_launch(pid, force_evict_idle=True)
                launcher.launch(pid, actor="warmup_playbook", background=True)
                launched_temp = True
                if not prof["pinned_resident"]:
                    (window_lease or lease).hibernate_after = "warmup_slice_done"
                time.sleep(0.8)
            profile_dir = config.stored_profile_directory(pid, prof["user_data_dir"])
            custom_urls = [u for u in (tpl.get("target_urls") or []) if u]
            scroll_rounds = max(1, min(int(tpl.get("scroll_steps") or 2), 10))
            if custom_urls:
                urls_to_visit = custom_urls[:4]
            else:
                first_kw = (str(cur["niche_keywords"] or "").split(",")[0]).strip()
                feed_url = PLATFORM_HOME_URLS.get(cur["platform"], "https://www.wikipedia.org/")
                if first_kw:
                    from urllib.parse import quote_plus
                    q = quote_plus(first_kw)
                    kw_urls = {
                        "TikTok": f"https://www.tiktok.com/search?q={q}",
                        "Reddit": f"https://www.reddit.com/search/?q={q}",
                        "X": f"https://x.com/search?q={q}&src=typed_query",
                        "YouTube": f"https://www.youtube.com/results?search_query={q}",
                    }
                    feed_url = kw_urls.get(cur["platform"], feed_url)
                urls_to_visit = [feed_url]

            for u in (urls_to_visit if (was_running or launched_temp) else ()):
                cdp.navigate(profile_dir, u, wait_until="domcontentloaded", timeout=15.0)
                for _ in range(scroll_rounds):
                    cdp.scroll(profile_dir, delta_y=520.0, humanize_input=True)
                    time.sleep(0.25)

    total = int(cur["total_days"] or tpl["total_days"])
    next_day = min(total, int(cur["current_day"] or 1) + 1)
    runs = int(cur["runs_completed"] or 0) + 1
    stage, auto_lock, note = _stage_and_note_for_day(tpl, next_day)
    step_gain = max(6, round(75 / max(1, total)))
    new_trust = min(100, int(cur["trust_score"] or 25) + step_gain)
    new_status = "completed" if stage == "graduated" and runs >= total else "active"
    now_iso = db.now()

    with db.session() as conn:
        conn.execute(
            """
            UPDATE social_warmup_plans
               SET current_day=?, stage=?, post_lock=?, trust_score=?, progress_note=?,
                   runs_completed=?, last_run_at=?, status=?, updated_at=?
             WHERE id=?
            """,
            (next_day, stage, auto_lock, new_trust, note, runs, now_iso, new_status, now_iso, plan_id),
        )
        conn.execute("UPDATE profiles SET cookie_robot_warmed_at=?, updated_at=? WHERE id=?", (now_iso, now_iso, pid))
        row = conn.execute(
            """
            SELECT w.*, p.name AS profile_name, p.account_username, p.status AS profile_status,
                   p.hibernated_at, px.country AS proxy_country
              FROM social_warmup_plans w
              JOIN profiles p ON p.id = w.profile_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
             WHERE w.id = ?
            """,
            (plan_id,),
        ).fetchone()
    return _hydrate_warmup_row(row, pb_map)


def generate_warmup_calendar_tasks(plan_id: str, days_ahead: int = 5) -> dict[str, Any]:
    """Populate the next N days of daily time-sliced `warmup` tasks into `#/social-calendar`."""
    with db.session() as conn:
        pb_map = _all_playbooks_map(conn)
        cur = conn.execute("SELECT * FROM social_warmup_plans WHERE id=?", (plan_id,)).fetchone()
    if cur is None:
        raise KeyError("养号计划不存在")

    tpl = pb_map.get(cur["template_key"]) or _fallback_tpl_for_plan(dict(cur))
    total = int(cur["total_days"] or tpl["total_days"])
    start_day = int(cur["current_day"] or 1)
    span = max(1, min(int(days_ahead), total - start_day + 1, 14))
    base_dt = datetime.now().astimezone().replace(hour=10, minute=30, second=0, microsecond=0)

    created: list[dict[str, Any]] = []
    for offset in range(span):
        day_num = min(total, start_day + offset)
        _stg, _lck, phase_desc = _stage_and_note_for_day(tpl, day_num)
        sched_dt = base_dt + timedelta(days=offset)
        task = create_calendar_task(
            {
                "domain": "social",
                "profile_id": cur["profile_id"],
                "platform": cur["platform"],
                "task_type": "warmup",
                "title": f"[Day {day_num}/{total} 阶梯养号] {cur['platform']} 垂直刷流互动",
                "content_body": f"{phase_desc}" + (f" · 兴趣词：{cur['niche_keywords']}" if cur["niche_keywords"] else ""),
                "scheduled_at": sched_dt.strftime("%Y-%m-%dT%H:%M"),
                "jitter_minutes": 18,
                "slice_duration_min": int(cur["daily_minutes"] or 10),
                "swap_out_after": True,
            }
        )
        created.append(task)
    return {"created_count": len(created), "tasks": created}


def delete_warmup_plan(plan_id: str) -> bool:
    with db.session() as conn:
        deleted = conn.execute("DELETE FROM social_warmup_plans WHERE id=?", (plan_id,)).rowcount
    return bool(deleted)
