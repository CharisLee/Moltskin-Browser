"""Upper-Layer Social Media Operations Suite (Calendar, Analytics/Shadowban Check & Radar).

Designed as a vertical operations shell on top of Moltskin's anti-detect browser kernel
and `memory_governor` time-sliced memory pool, with domain-extensible task tables ready
for E-Commerce (`domain='ecommerce'`) and Data Scraping (`domain='scraper'`).
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
from typing import Any

from .. import cdp, config, cookies as cookie_store, db, memory_governor


from .common import _new_id, _parse_compact_number, _primary_platform

# ---------------------------------------------------------------------------
# 2. Account Analytics & Shadowban / Environment Health Detection
# ---------------------------------------------------------------------------

def _evaluate_account_health(
    *,
    prof: dict[str, Any],
    proxy: dict[str, Any] | None,
    cookies_count: int,
    posts_count: int,
    views_7d: int,
    zero_view_streak: int,
    login_wall_detected: bool = False,
) -> tuple[str, list[str]]:
    notes: list[str] = []
    status = "healthy"

    if proxy is None:
        notes.append("未绑定独立代理 IP，多账号直连存在同出口关联风险")
        status = "proxy_issue"
    elif proxy.get("status") in ("failed", "mismatch"):
        notes.append(f"代理通道异常（状态：{proxy.get('status')}），建议立即更换或重测")
        status = "proxy_issue"
    else:
        lat = proxy.get("latency_ms")
        if lat and int(lat) > 900:
            notes.append(f"代理延迟偏高（{lat} ms），可能影响视频上传与推荐流加载")
            if status == "healthy":
                status = "warning"
        else:
            cc = proxy.get("country") or "海外"
            notes.append(f"独立代理出口正常（{cc}{f' · {lat}ms' if lat else ''}）")

    if login_wall_detected or (prof.get("account_username") and cookies_count == 0 and not prof.get("last_opened_at")):
        notes.append("尚未建立持久化登录 Cookie，首次打开将自动填入托管凭证")
        if login_wall_detected:
            status = "auth_expired"

    if zero_view_streak >= 3 or (posts_count >= 3 and 0 < views_7d < 35):
        status = "shadowban_risk"
        notes.append(
            f"近 {max(zero_view_streak, 3)} 条内容连续 0 播/极低曝光（7天播放 {views_7d}），疑似触发平台限流，建议暂停硬广发帖并排入 48h 站内刷流养号"
        )
    elif posts_count > 0 and views_7d >= 35:
        notes.append("近期内容自然推荐分发正常，未见 0 播限流特征")

    return status, notes


def record_account_snapshot(profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("环境不存在")
        proxy = (
            conn.execute("SELECT * FROM proxies WHERE id=?", (prof["proxy_id"],)).fetchone()
            if prof["proxy_id"]
            else None
        )
        prev = conn.execute(
            "SELECT followers FROM social_account_snapshots WHERE profile_id=? ORDER BY captured_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()

    prof_dict = dict(prof)
    proxy_dict = dict(proxy) if proxy else None
    profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
    try:
        ck_count = len(cookie_store.read_chromium_cookies(profile_dir))
    except Exception:  # noqa: BLE001
        ck_count = 0

    followers = max(0, int(payload.get("followers") or 0))
    prev_followers = int(prev["followers"]) if prev else followers
    followers_delta = int(payload.get("followers_delta", followers - prev_followers))
    following = max(0, int(payload.get("following") or 0))
    posts_count = max(0, int(payload.get("posts_count") or 0))
    views_7d = max(0, int(payload.get("views_7d") or 0))
    likes_7d = max(0, int(payload.get("likes_7d") or 0))
    comments_7d = max(0, int(payload.get("comments_7d") or 0))
    shares_7d = max(0, int(payload.get("shares_7d") or 0))
    zero_streak = max(0, int(payload.get("zero_view_streak") or 0))

    if "engagement_rate" in payload and payload["engagement_rate"] is not None:
        eng_rate = round(float(payload["engagement_rate"]), 2)
    elif views_7d > 0:
        eng_rate = round(((likes_7d + comments_7d + shares_7d) / views_7d) * 100.0, 2)
    elif followers > 0:
        eng_rate = round(((likes_7d + comments_7d + shares_7d) / followers) * 100.0, 2)
    else:
        eng_rate = 0.0

    health_status, health_notes = _evaluate_account_health(
        prof=prof_dict,
        proxy=proxy_dict,
        cookies_count=ck_count,
        posts_count=posts_count,
        views_7d=views_7d,
        zero_view_streak=zero_streak,
        login_wall_detected=bool(payload.get("login_wall_detected", False)),
    )
    if payload.get("health_status") in ("healthy", "warning", "shadowban_risk", "auth_expired", "proxy_issue"):
        health_status = str(payload["health_status"])
    if isinstance(payload.get("health_notes"), list) and payload["health_notes"]:
        health_notes = [str(x) for x in payload["health_notes"][:6]]

    sid = _new_id("snap")
    now_iso = db.now()
    platform = str(payload.get("platform") or _primary_platform(prof["social_platform"]))
    handle = str(payload.get("handle") or prof["account_username"] or prof["name"])
    source = str(payload.get("source") or "manual")

    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO social_account_snapshots (
              id, profile_id, platform, handle, followers, followers_delta, following,
              posts_count, views_7d, likes_7d, comments_7d, shares_7d, engagement_rate,
              zero_view_streak, health_status, health_notes, source, captured_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid, profile_id, platform, handle, followers, followers_delta, following,
                posts_count, views_7d, likes_7d, comments_7d, shares_7d, eng_rate,
                zero_streak, health_status, json.dumps(health_notes, ensure_ascii=False),
                source, now_iso,
            ),
        )
        row = conn.execute("SELECT * FROM social_account_snapshots WHERE id=?", (sid,)).fetchone()
    out = dict(row)
    out["health_notes"] = json.loads(out["health_notes"] or "[]")
    return out


def _extract_metrics_from_text(text: str) -> dict[str, int]:
    """Best-effort stealth extraction of follower/view metrics from visible profile page text."""
    out: dict[str, int] = {}
    if not text:
        return out
    patterns = [
        ("followers", r"(\d+(?:[.,]\d+)?\s*[KMBW万]?)\s*(?:Followers|Subscribers|粉丝|关注者)", re.IGNORECASE),
        ("following", r"(\d+(?:[.,]\d+)?\s*[KMBW万]?)\s*(?:Following|正在关注)", re.IGNORECASE),
        ("likes_7d", r"(\d+(?:[.,]\d+)?\s*[KMBW万]?)\s*(?:Likes|获赞|赞)", re.IGNORECASE),
        ("views_7d", r"(\d+(?:[.,]\d+)?\s*[KMBW万]?)\s*(?:Views|Impressions|播放|浏览)", re.IGNORECASE),
    ]
    for key, pat, flags in patterns:
        m = re.search(pat, text, flags)
        if m:
            out[key] = _parse_compact_number(m.group(1))
    return out


def inspect_profile_health_and_metrics(
    profile_id: str,
    *,
    auto_launch_slice: bool = False,
    lease_owner: str | None = None,
) -> dict[str, Any]:
    """Inspect proxy alignment, login Cookie persistence, and (when running) live DOM metrics."""
    from .. import launcher

    with db.session() as conn:
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("环境不存在")
        sess = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
            (profile_id,),
        ).fetchone()
        prev = conn.execute(
            "SELECT * FROM social_account_snapshots WHERE profile_id=? ORDER BY captured_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()

    was_running = sess is not None
    launched_temp = False
    extracted: dict[str, Any] = {}
    login_wall = False

    if was_running or auto_launch_slice:
        with memory_governor.WindowLease(profile_id, "inspect", parent_owner=lease_owner) as lease:
            with db.session() as conn:
                was_running = conn.execute(
                    "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
                    (profile_id,),
                ).fetchone() is not None
            if not was_running and auto_launch_slice:
                memory_governor.ensure_capacity_for_launch(profile_id, force_evict_idle=True)
                launcher.launch(profile_id, actor="social_inspect", background=True)
                launched_temp = True
                if not prof["pinned_resident"]:
                    lease.hibernate_after = "inspect_complete"
                time.sleep(0.8)

            if was_running or launched_temp:
                profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
                snap = cdp.snapshot(profile_dir, max_elements=60, include_text=True)
                page_text = str(snap.get("text") or "")
                page_url = str(snap.get("url") or "").lower()
                extracted = _extract_metrics_from_text(page_text)
                if any(tok in page_url for tok in ("/login", "/signin", "i/flow/login", "accounts/login")):
                    login_wall = True

    base_payload: dict[str, Any] = {
        "followers": extracted.get("followers", prev["followers"] if prev else 0),
        "following": extracted.get("following", prev["following"] if prev else 0),
        "posts_count": prev["posts_count"] if prev else 0,
        "views_7d": extracted.get("views_7d", prev["views_7d"] if prev else 0),
        "likes_7d": extracted.get("likes_7d", prev["likes_7d"] if prev else 0),
        "comments_7d": prev["comments_7d"] if prev else 0,
        "shares_7d": prev["shares_7d"] if prev else 0,
        "zero_view_streak": prev["zero_view_streak"] if prev else 0,
        "login_wall_detected": login_wall,
        "source": "cdp_live" if (was_running or launched_temp) else "env_audit",
    }
    return record_account_snapshot(profile_id, base_payload)


def get_analytics_dashboard(platform_filter: str = "all") -> dict[str, Any]:
    with db.session() as conn:
        profiles = conn.execute(
            """
            SELECT p.*, px.name AS proxy_name, px.exit_ip, px.country AS proxy_country,
                   px.latency_ms AS proxy_latency, px.status AS proxy_status
              FROM profiles p
              LEFT JOIN proxies px ON px.id = p.proxy_id
             ORDER BY p.created_at ASC
            """
        ).fetchall()
        latest_snaps = conn.execute(
            """
            SELECT s.*
              FROM social_account_snapshots s
              JOIN (
                SELECT profile_id, MAX(captured_at) AS max_cap
                  FROM social_account_snapshots
                 GROUP BY profile_id
              ) m ON s.profile_id = m.profile_id AND s.captured_at = m.max_cap
            """
        ).fetchall()
        history_rows = conn.execute(
            """
            SELECT substr(captured_at, 1, 10) AS day,
                   SUM(followers) AS followers,
                   SUM(views_7d) AS views,
                   SUM(likes_7d + comments_7d + shares_7d) AS interactions
              FROM social_account_snapshots
             GROUP BY substr(captured_at, 1, 10)
             ORDER BY day ASC
             LIMIT 30
            """
        ).fetchall()

    snap_by_pid = {r["profile_id"]: dict(r) for r in latest_snaps}
    accounts: list[dict[str, Any]] = []

    for p in profiles:
        plat = _primary_platform(p["social_platform"])
        if platform_filter and platform_filter != "all" and plat.lower() != platform_filter.lower():
            continue
        snap = snap_by_pid.get(p["id"])
        if snap:
            notes = json.loads(snap.get("health_notes") or "[]")
            health_status = snap["health_status"]
        else:
            proxy_stub = (
                {"status": p["proxy_status"], "country": p["proxy_country"], "latency_ms": p["proxy_latency"]}
                if p["proxy_id"]
                else None
            )
            health_status, notes = _evaluate_account_health(
                prof=dict(p),
                proxy=proxy_stub,
                cookies_count=1 if p["last_opened_at"] else 0,
                posts_count=0,
                views_7d=0,
                zero_view_streak=0,
            )
        accounts.append(
            {
                "profile_id": p["id"],
                "profile_name": p["name"],
                "status": p["status"],
                "hibernated": bool(p["hibernated_at"]),
                "pinned_resident": bool(p["pinned_resident"]),
                "platform": snap["platform"] if snap else plat,
                "handle": (snap["handle"] if snap else "") or p["account_username"] or "—",
                "proxy_country": p["proxy_country"] or "",
                "proxy_exit_ip": p["exit_ip"] or "",
                "proxy_latency": p["proxy_latency"],
                "followers": int(snap["followers"]) if snap else 0,
                "followers_delta": int(snap["followers_delta"]) if snap else 0,
                "posts_count": int(snap["posts_count"]) if snap else 0,
                "views_7d": int(snap["views_7d"]) if snap else 0,
                "likes_7d": int(snap["likes_7d"]) if snap else 0,
                "comments_7d": int(snap["comments_7d"]) if snap else 0,
                "shares_7d": int(snap["shares_7d"]) if snap else 0,
                "engagement_rate": float(snap["engagement_rate"]) if snap else 0.0,
                "zero_view_streak": int(snap["zero_view_streak"]) if snap else 0,
                "health_status": health_status,
                "health_notes": notes,
                "warmed_at": p["cookie_robot_warmed_at"],
                "captured_at": snap["captured_at"] if snap else None,
            }
        )

    total_followers = sum(a["followers"] for a in accounts)
    net_delta = sum(a["followers_delta"] for a in accounts)
    total_views = sum(a["views_7d"] for a in accounts)
    eng_values = [a["engagement_rate"] for a in accounts if a["engagement_rate"] > 0]
    avg_eng = round(sum(eng_values) / len(eng_values), 2) if eng_values else 0.0

    shadowban_cnt = sum(1 for a in accounts if a["health_status"] == "shadowban_risk")
    issue_cnt = sum(1 for a in accounts if a["health_status"] in ("proxy_issue", "auth_expired", "warning"))
    healthy_cnt = sum(1 for a in accounts if a["health_status"] == "healthy")

    return {
        "summary": {
            "accounts_total": len(accounts),
            "total_followers": total_followers,
            "followers_delta": net_delta,
            "total_views_7d": total_views,
            "avg_engagement_rate": avg_eng,
            "healthy_count": healthy_cnt,
            "shadowban_risk_count": shadowban_cnt,
            "issue_count": issue_cnt,
        },
        "accounts": accounts,
        "daily_trend": [dict(r) for r in history_rows],
    }


def export_analytics_csv() -> str:
    dash = get_analytics_dashboard()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "窗口名称", "平台", "账号 Handle", "出口地区/IP", "粉丝数", "净增粉",
        "累计发帖", "点赞", "评论", "更新时间",
    ])
    for a in dash["accounts"]:
        writer.writerow([
            a["profile_name"],
            a["platform"],
            a["handle"],
            f"{a['proxy_country']} {a['proxy_exit_ip']}".strip(),
            a["followers"],
            a["followers_delta"],
            a["posts_count"],
            a["likes_7d"],
            a["comments_7d"],
            a["captured_at"] or "",
        ])
    return buf.getvalue()

