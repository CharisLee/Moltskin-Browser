"""AI Anti-Ban Stable Window Generator & Pre-Launch Guard.

Generates and audits stable, ban-resistant browser environments tailored for high-risk
AI web platforms (Claude, ChatGPT, Gemini, Grok, Perplexity, DeepSeek):
- Native same-host hardware persona (GPU Metal/D3D11 + screen + fonts match real OS)
- Zero-noise Pure Native mode (prevents OpenAI Sentinel PoW degradation & Turnstile loops)
  or subtle Isolated Persona mode (for multi-account matrix on one host)
- Strict WebRTC proxy-only routing (`webrtc_policy='proxy'`, zero LAN/domestic IP leak)
- Automatic proxy Geo/Timezone/Locale alignment (`locale_auto=1`, `geolocation='auto'`)
- Optional Pre-Launch Exit-IP Drift Lock (`ip_lock=1`) blocking bare-IP or jumped-IP launches
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any

from . import chromium_presets, config, db, proxy_checker, secret_store, social_accounts, vault as secret_vault

AI_WEB_GROUP_ID = "grp_preset_ai_web"
AI_WEB_GROUP_NAME = "AI · 防封稳定环境"

AI_WEB_CATALOG: dict[str, dict[str, str]] = {
    "claude": {
        "key": "claude",
        "label": "Claude",
        "icon": "claude",
        "url": "https://claude.ai/new",
        "risk_tag": "严防秒封 · 禁泄真实 IP",
        "summary": "强制 WebRTC 仅走代理阻断真实/局域网 IP 泄露，配合固定住宅 IP 防跳锁与原生真机硬件画像",
    },
    "chatgpt": {
        "key": "chatgpt",
        "label": "ChatGPT",
        "icon": "chatgpt",
        "url": "https://chatgpt.com/",
        "risk_tag": "防 PoW 降智 · 纯净真机",
        "summary": "采用零噪点原生同宿主 GPU 画像避免触发 Sentinel 算力降智，自动对齐出口国家时区与语言",
    },
    "gemini": {
        "key": "gemini",
        "label": "Gemini",
        "icon": "gemini",
        "url": "https://gemini.google.com/app",
        "risk_tag": "防异地二审 · 长效会话",
        "summary": "独立沙箱持久化 Google 登录 Cookie，严格同步代理地区语言与时区避免频繁手机验证码拦截",
    },
    "grok": {
        "key": "grok",
        "label": "Grok",
        "icon": "grok",
        "url": "https://grok.com/",
        "risk_tag": "过人机验证 · 同宿主画像",
        "summary": "消除跨系统字体与着色器伪装破绽，提升 Cloudflare Turnstile 真机信誉度减少循环验证",
    },
    "perplexity": {
        "key": "perplexity",
        "label": "Perplexity",
        "icon": "perplexity",
        "url": "https://www.perplexity.ai/",
        "risk_tag": "低熵稳态 · 独立检索域",
        "summary": "纯净无篡改硬件指纹配合代理出口隔离，保障深度检索长周期在线免重登",
    },
    "deepseek": {
        "key": "deepseek",
        "label": "DeepSeek",
        "icon": "deepseek",
        "url": "https://chat.deepseek.com/",
        "risk_tag": "独立沙箱 · 免频繁重登",
        "summary": "独立存储域与原生硬件环境隔离对话上下文，避免多端混用触发风控验证",
    },
}

AI_WEB_KEYS = tuple(AI_WEB_CATALOG.keys())


def _ensure_ai_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_web_guards (
          profile_id     TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
          platform       TEXT NOT NULL DEFAULT 'chatgpt',
          fp_mode        TEXT NOT NULL DEFAULT 'pure_native' CHECK (fp_mode IN ('pure_native','isolated_persona')),
          ip_lock        INTEGER NOT NULL DEFAULT 0 CHECK (ip_lock IN (0,1)),
          locked_exit_ip TEXT NOT NULL DEFAULT '',
          hardware_label TEXT NOT NULL DEFAULT '',
          updated_at     TEXT NOT NULL
        )
        """
    )
    # Migrate any rows created under the earlier `ai_web_accounts` table smoothly
    old_tbl = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='ai_web_accounts'"
    ).fetchone()
    if old_tbl is not None:
        conn.execute(
            """
            INSERT OR IGNORE INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, updated_at)
            SELECT profile_id, platform, 'pure_native', 0, '', '', updated_at FROM ai_web_accounts
            """
        )
        conn.execute("DROP TABLE IF EXISTS ai_web_accounts")
    # Ensure live IP check telemetry columns exist on ai_web_guards
    aw_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ai_web_guards)")}
    for col, ddl in (
        ("last_ip_type", "TEXT NOT NULL DEFAULT ''"),
        ("last_isp_org", "TEXT NOT NULL DEFAULT ''"),
        ("last_checked_at", "TEXT NOT NULL DEFAULT ''"),
    ):
        if aw_cols and col not in aw_cols:
            conn.execute(f"ALTER TABLE ai_web_guards ADD COLUMN {col} {ddl}")
    # Upgrade legacy group name if present
    conn.execute(
        "UPDATE groups SET name = ? WHERE id = ? AND name = 'AI · 网页账号池'",
        (AI_WEB_GROUP_NAME, AI_WEB_GROUP_ID),
    )
    if "PYTEST_CURRENT_TEST" not in os.environ:
        fixed_flag = conn.execute("SELECT value FROM settings WHERE key='ai_starter_locale_fix_v1'").fetchone()
        if not fixed_flag:
            # Repair un-proxied starter AI windows that previously received random fr-FR / ja-JP locales
            conn.execute(
                "UPDATE profiles SET browser_language='zh-CN', browser_timezone='Asia/Shanghai', locale_auto=1 "
                "WHERE proxy_id IS NULL AND social_platform='deepseek' AND browser_language NOT LIKE 'zh%'"
            )
            conn.execute(
                "UPDATE profiles SET browser_language='en-US', browser_timezone='America/Los_Angeles', locale_auto=1 "
                "WHERE proxy_id IS NULL AND social_platform IN ('chatgpt','claude','gemini','grok','perplexity') "
                "AND browser_language NOT LIKE 'en%'"
            )
            # If a platform has only 1 window and was left in noisy mode without multi-account need, normalize to pure_native
            for pk in AI_WEB_KEYS:
                cnt = conn.execute("SELECT COUNT(*) FROM profiles WHERE social_platform=?", (pk,)).fetchone()[0]
                if cnt == 1:
                    conn.execute(
                        "UPDATE profiles SET chromium_canvas_noise=0, chromium_audio_noise=0 WHERE social_platform=?",
                        (pk,),
                    )
                    conn.execute(
                        "UPDATE ai_web_guards SET fp_mode='pure_native' "
                        "WHERE profile_id IN (SELECT id FROM profiles WHERE social_platform=?)",
                        (pk,),
                    )
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('ai_starter_locale_fix_v1', 'true')"
            )


def _primary_ai_platform(raw_sp: str, meta_plat: str = "") -> str:
    if meta_plat and meta_plat in AI_WEB_CATALOG:
        return meta_plat
    for k in social_accounts.parse_platforms(raw_sp):
        if k in AI_WEB_CATALOG:
            return k
    return "chatgpt"


def _build_hardened_bundle(
    conn: sqlite3.Connection,
    platform: str,
    fp_mode: str = "pure_native",
    proxy_id: str | None = None,
) -> tuple[dict[str, Any], str]:
    px_country = ""
    px_timezone = ""
    px_exit_ip = ""
    if proxy_id:
        px_row = conn.execute(
            "SELECT country, timezone, exit_ip FROM proxies WHERE id = ?",
            (proxy_id,),
        ).fetchone()
        if px_row is not None:
            px_country = str(px_row["country"] or "").strip()
            px_timezone = str(px_row["timezone"] or "").strip()
            px_exit_ip = str(px_row["exit_ip"] or "").strip()

    existing_hw = chromium_presets.load_existing_hardware_signatures(conn)
    preset = chromium_presets.generate_chromium_preset(
        "auto",
        proxy_country=px_country,
        proxy_timezone=px_timezone,
        exclude_signatures=existing_hw or None,
    )
    # Without a bound proxy: DeepSeek defaults to zh-CN/Asia/Shanghai; overseas AI defaults to clean en-US baseline
    # while keeping `locale_auto=1` so binding any proxy auto-syncs locale & timezone at launch.
    lang = str(preset.get("browser_language") or "en-US")
    tz = str(preset.get("browser_timezone") or "America/Los_Angeles")
    if not px_country:
        if platform == "deepseek":
            lang = "zh-CN"
            tz = "Asia/Shanghai"
        else:
            lang = "en-US"
            tz = "America/Los_Angeles"

    use_noise = 1 if fp_mode == "isolated_persona" else 0
    preset["browser_language"] = lang
    preset["browser_timezone"] = tz
    preset["chromium_canvas_noise"] = use_noise
    preset["chromium_audio_noise"] = use_noise
    preset["webrtc_policy"] = "proxy"
    preset["geolocation"] = "auto"
    preset["locale_auto"] = 1
    return preset, px_exit_ip


def _short_hw_label(raw_label: str, raw_webgl: str, raw_plat: str) -> str:
    if raw_label:
        # e.g. 'MacBook Pro 14"/16" (Apple M3 Pro · 11/12核 / 18GB+)' -> 'Apple M3 Pro'
        if "(" in raw_label and "·" in raw_label:
            return raw_label.split("(", 1)[1].split("·", 1)[0].strip()
        return raw_label[:28]
    if raw_webgl and "|" in raw_webgl:
        return raw_webgl.split("|", 1)[0].strip()[:28]
    if raw_plat.startswith("macos"):
        return "macOS 原生真机"
    if raw_plat.startswith("windows"):
        return "Windows 原生真机"
    return "未固定硬件画像"


def _score_tier_meta(score: int) -> tuple[str, str]:
    if score >= 90:
        return ("excellent", "极佳")
    if score >= 75:
        return ("good", "良好")
    if score >= 55:
        return ("fair", "一般")
    return ("risk", "高危")


def _compute_ip_score(
    *,
    plat_key: str,
    has_proxy: bool,
    proxy_status: str,
    country: str,
    ip_type: str,
    ip_lock: bool,
    ip_drifted: bool,
    has_conflict: bool,
    latency_ms: int | None,
) -> int:
    """0–100 IP purity & stability score modeled on Ping0 / IPQualityScore / Scamalytics."""
    is_overseas = plat_key != "deepseek"
    c_up = (country or "").strip().upper()
    region_blocked = bool(is_overseas and c_up in _OVERSEAS_AI_BLOCKED_REGIONS)

    # 1. Region & isolation (40 pts)
    if has_proxy:
        if proxy_status == "failed":
            reg_pts = 0
        elif region_blocked:
            reg_pts = 0
        else:
            reg_pts = 40
    else:
        if not is_overseas:
            reg_pts = 36
        elif region_blocked:
            reg_pts = 4
        else:
            reg_pts = 12

    # 2. ASN / Network purity (30 pts) — datacenter IPs penalized heavily for Claude / OpenAI
    if not has_proxy and is_overseas:
        asn_pts = 10
    elif ip_type == "residential_isp":
        asn_pts = 30
    elif ip_type == "datacenter":
        asn_pts = 6 if plat_key == "claude" else 10
    else:
        asn_pts = 24 if (has_proxy or not is_overseas) else 12

    # 3. Fixed IP lock & multi-account isolation (20 pts)
    if ip_drifted:
        iso_pts = 0
    elif has_conflict:
        iso_pts = 4
    elif has_proxy and ip_lock:
        iso_pts = 20
    elif has_proxy:
        iso_pts = 15
    else:
        iso_pts = 14 if not is_overseas else 6

    # 4. Connectivity & latency (10 pts)
    if has_proxy and proxy_status == "failed":
        lat_pts = 0
    elif latency_ms is not None:
        lat_pts = 10 if latency_ms <= 250 else (7 if latency_ms <= 600 else 4)
    else:
        lat_pts = 8 if (has_proxy or not is_overseas) else 5

    return max(0, min(100, reg_pts + asn_pts + iso_pts + lat_pts))


def _compute_fp_score(
    *,
    plat_key: str,
    webrtc_ok: bool,
    persona_ok: bool,
    cross_os: bool,
    locale_ok: bool,
    fp_mode: str,
    platform_window_count: int,
    hardware_concurrency: int,
    device_memory: int,
    geolocation: str,
) -> int:
    """0–100 browser fingerprint consistency score modeled on BrowserScan / PixelScan / CreepJS."""
    # 1. Host OS & GPU consistency (30 pts)
    os_pts = 30 if persona_ok else (12 if cross_os else 6)
    # 2. WebRTC leak protection (25 pts)
    rtc_pts = 25 if webrtc_ok else 5
    # 3. Locale / timezone / geo alignment (20 pts)
    geo_ok = geolocation in ("auto", "blocked", "custom")
    loc_pts = (15 if locale_ok else 5) + (5 if geo_ok else 2)
    # 4. Anti-degradation / anti-correlation noise policy (15 pts)
    if platform_window_count <= 1:
        noise_pts = 15 if fp_mode == "pure_native" else 11
    else:
        noise_pts = 15 if fp_mode == "isolated_persona" else 10
    # 5. Hardware concurrency & memory realism (10 pts)
    hw_pts = 10 if (hardware_concurrency >= 4 and device_memory >= 4) else 7
    return max(0, min(100, os_pts + rtc_pts + loc_pts + noise_pts + hw_pts))


def _audit_row(
    r: sqlite3.Row,
    plat_key: str,
    shared_ip_peers: list[str],
    platform_window_count: int = 1,
) -> dict[str, Any]:
    issues: list[str] = []
    score = 0

    webrtc = str(r["webrtc_policy"] or "standard")
    webrtc_ok = webrtc in ("proxy", "disabled")
    if webrtc_ok:
        score += 25
    else:
        issues.append("WebRTC 未锁代理（存在真实/局域网 IP 泄露风险）")

    raw_plat = str(r["chromium_platform"] or "")
    raw_ua = str(r["chromium_user_agent"] or "")
    host_family = chromium_presets.resolve_os_family("auto")
    cross_os = bool(raw_plat and not raw_plat.startswith(host_family))
    persona_ok = bool(raw_plat and raw_ua and not cross_os)
    if persona_ok:
        score += 25
    elif cross_os:
        score += 10
        issues.append("当前使用跨系统模拟指纹（易触发 Turnstile / Sentinel 降智）")
    else:
        issues.append("尚未固化同宿主真机硬件画像")

    locale_auto = bool(int(r["locale_auto"] if r["locale_auto"] is not None else 1))
    lang = str(r["browser_language"] or "")
    zh_mismatch = plat_key != "deepseek" and lang.lower().startswith("zh")
    locale_ok = locale_auto and not zh_mismatch
    if locale_ok:
        score += 15
    else:
        issues.append("浏览器语言/时区未对齐海外代理区域")

    has_proxy = bool(r["proxy_id"])
    is_overseas_ai = plat_key != "deepseek"
    ip_lock = bool(int(r["ai_ip_lock"] or 0))
    locked_ip = str(r["ai_locked_exit_ip"] or "").strip()
    cur_ip = str(r["proxy_exit_ip"] or "").strip()
    ip_drifted = bool(ip_lock and locked_ip and cur_ip and cur_ip != locked_ip)
    has_conflict = len(shared_ip_peers) > 0

    if not has_proxy:
        if is_overseas_ai:
            issues.append("未绑定独立代理（本机直连易触发地区风控）")
        else:
            score += 25
    else:
        if has_conflict:
            issues.append(f"与同平台窗口「{'、'.join(shared_ip_peers[:2])}」共用代理 IP")
        elif ip_drifted:
            issues.append(f"代理出口 IP 已漂移（当前 {cur_ip} ≠ 锁定 {locked_ip}）")
        else:
            score += 25
            if ip_lock or r["proxy_status"] in ("ok", "slow"):
                score += 10

    score = max(0, min(100, score))
    needs_harden = not (webrtc_ok and persona_ok and locale_ok)

    if has_conflict or ip_drifted or not webrtc_ok or cross_os:
        grade = "at_risk"
        grade_label = "存在风控隐患"
    elif not has_proxy and is_overseas_ai:
        grade = "needs_proxy"
        grade_label = "指纹已加固 · 待绑代理"
    elif not has_proxy and not is_overseas_ai:
        grade = "hardened"
        grade_label = "国内直连稳态"
    elif score >= 85:
        grade = "hardened"
        grade_label = "高稳态防封"
    else:
        grade = "needs_proxy"
        grade_label = "基础稳态"

    fp_mode = str(r["ai_fp_mode"] or ("isolated_persona" if int(r["chromium_canvas_noise"] or 0) else "pure_native"))
    hw_short = _short_hw_label(str(r["ai_hardware_label"] or ""), str(r["chromium_webgl"] or ""), raw_plat)
    saved_ip_type = str(r["ai_last_ip_type"] or "") if "ai_last_ip_type" in r.keys() else ""
    saved_isp_org = str(r["ai_last_isp_org"] or "") if "ai_last_isp_org" in r.keys() else ""

    ip_score = _compute_ip_score(
        plat_key=plat_key,
        has_proxy=has_proxy,
        proxy_status=str(r["proxy_status"] or ""),
        country=str(r["proxy_country"] or ""),
        ip_type=saved_ip_type,
        ip_lock=ip_lock,
        ip_drifted=ip_drifted,
        has_conflict=has_conflict,
        latency_ms=r["proxy_latency"],
    )
    fp_score = _compute_fp_score(
        plat_key=plat_key,
        webrtc_ok=webrtc_ok,
        persona_ok=persona_ok,
        cross_os=cross_os,
        locale_ok=locale_ok,
        fp_mode=fp_mode,
        platform_window_count=platform_window_count,
        hardware_concurrency=int(r["chromium_hardware_concurrency"] or 8),
        device_memory=int(r["chromium_device_memory"] or 8),
        geolocation=str(r["geolocation"] or "auto"),
    )
    total_score = round(ip_score * 0.55 + fp_score * 0.45)
    score_tier, score_label = _score_tier_meta(total_score)

    return {
        "stability_score": score,
        "ip_score": ip_score,
        "fp_score": fp_score,
        "total_score": total_score,
        "score_tier": score_tier,
        "score_label": score_label,
        "ip_type": saved_ip_type or "unknown",
        "isp_org": saved_isp_org,
        "stability_grade": grade,
        "stability_label": grade_label,
        "needs_harden": needs_harden,
        "webrtc_ok": webrtc_ok,
        "webrtc_policy": webrtc,
        "persona_ok": persona_ok,
        "locale_ok": locale_ok,
        "fp_mode": fp_mode,
        "fp_mode_label": "纯净真机（防降智）" if fp_mode == "pure_native" else "微噪隔离（多号防关联）",
        "hardware_short": hw_short,
        "ip_lock": ip_lock,
        "locked_exit_ip": locked_ip,
        "ip_drifted": ip_drifted,
        "shared_ip_conflict": has_conflict,
        "issues": issues,
    }


def list_dashboard(platform: str = "all", grade_filter: str = "all") -> dict[str, Any]:
    with db.session() as conn:
        _ensure_ai_table(conn)
        rows = conn.execute(
            """
            SELECT p.*,
                   g.name AS group_name,
                   px.name AS proxy_name,
                   px.protocol AS proxy_protocol,
                   px.host AS proxy_host,
                   px.port AS proxy_port,
                   px.exit_ip AS proxy_exit_ip,
                   px.country AS proxy_country,
                   px.status AS proxy_status,
                   px.latency_ms AS proxy_latency,
                   aw.platform AS ai_platform,
                   aw.fp_mode AS ai_fp_mode,
                   aw.ip_lock AS ai_ip_lock,
                   aw.locked_exit_ip AS ai_locked_exit_ip,
                   aw.hardware_label AS ai_hardware_label,
                   aw.last_ip_type AS ai_last_ip_type,
                   aw.last_isp_org AS ai_last_isp_org
              FROM profiles p
              LEFT JOIN groups g ON g.id = p.group_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
              LEFT JOIN ai_web_guards aw ON aw.profile_id = p.id
             ORDER BY CASE WHEN p.sort_order > 0 THEN 0 ELSE 1 END, p.sort_order ASC, p.created_at ASC, p.id ASC
            """
        ).fetchall()

    ai_candidates: list[tuple[sqlite3.Row, str, list[str]]] = []
    counts_by_plat = {k: 0 for k in AI_WEB_KEYS}

    for r in rows:
        plats = social_accounts.parse_platforms(r["social_platform"] or "")
        ai_plats = [k for k in plats if k in AI_WEB_CATALOG]
        has_aw_row = bool(r["ai_platform"])
        if not ai_plats and not has_aw_row:
            continue
        plat_key = _primary_ai_platform(r["social_platform"] or "", r["ai_platform"] or "")
        for ak in (ai_plats or [plat_key]):
            if ak in counts_by_plat:
                counts_by_plat[ak] += 1
        ai_candidates.append((r, plat_key, ai_plats or [plat_key]))

    # Detect same-platform proxy / exit_ip sharing across AI windows
    windows: list[dict[str, Any]] = []
    for r, plat_key, ai_plats in ai_candidates:
        peers: list[str] = []
        if r["proxy_id"]:
            my_ip = str(r["proxy_exit_ip"] or "").strip()
            for other_r, other_plat, other_plats in ai_candidates:
                if other_r["id"] == r["id"] or not other_r["proxy_id"]:
                    continue
                if plat_key != other_plat and plat_key not in other_plats:
                    continue
                other_ip = str(other_r["proxy_exit_ip"] or "").strip()
                if other_r["proxy_id"] == r["proxy_id"] or (my_ip and other_ip and my_ip == other_ip):
                    peers.append(str(other_r["name"]))

        audit = _audit_row(r, plat_key, peers, platform_window_count=counts_by_plat.get(plat_key, 1))

        if platform and platform != "all" and plat_key != platform and platform not in ai_plats:
            continue
        if grade_filter == "hardened" and audit["stability_grade"] != "hardened":
            continue
        if grade_filter == "needs_proxy" and audit["stability_grade"] != "needs_proxy":
            continue
        if grade_filter == "at_risk" and audit["stability_grade"] != "at_risk":
            continue

        cat = AI_WEB_CATALOG[plat_key]
        windows.append(
            {
                "profile_id": r["id"],
                "name": r["name"],
                "status": r["status"],
                "hibernated": bool(r["hibernated_at"]),
                "platform": plat_key,
                "platform_label": cat["label"],
                "platform_icon": cat["icon"],
                "platforms": ai_plats,
                "browser_language": r["browser_language"] or "en-US",
                "browser_timezone": r["browser_timezone"] or "跟随代理",
                "group_name": r["group_name"] or "",
                "proxy_id": r["proxy_id"] or "",
                "proxy_name": r["proxy_name"] or "",
                "proxy_exit_ip": r["proxy_exit_ip"] or "",
                "proxy_country": r["proxy_country"] or "",
                "proxy_host": r["proxy_host"] or "",
                "proxy_port": r["proxy_port"] or 0,
                "proxy_protocol": r["proxy_protocol"] or "",
                "proxy_latency": r["proxy_latency"],
                **audit,
            }
        )

    catalog_out = [
        {**meta, "count": counts_by_plat.get(key, 0)}
        for key, meta in AI_WEB_CATALOG.items()
    ]
    return {
        "catalog": catalog_out,
        "total_count": sum(counts_by_plat.values()),
        "windows": windows,
    }


def create_stable_window(payload: dict[str, Any]) -> dict[str, Any]:
    raw_plat = str(payload.get("platform") or "claude").strip().lower()
    if raw_plat not in AI_WEB_CATALOG:
        raise ValueError(f"不支持的 AI 网页平台：{raw_plat}")
    cat = AI_WEB_CATALOG[raw_plat]
    fp_mode = str(payload.get("fp_mode") or "pure_native").strip()
    if fp_mode not in ("pure_native", "isolated_persona"):
        fp_mode = "pure_native"

    proxy_id = str(payload.get("proxy_id") or "").strip() or None
    ip_lock = 1 if bool(payload.get("ip_lock", bool(proxy_id))) else 0
    existing_pid = str(payload.get("profile_id") or "").strip()
    uname = str(payload.get("account_username") or "").strip()[:160]
    raw_pw = str(payload.get("account_password") or "")
    ts = db.now()

    with db.session() as conn:
        _ensure_ai_table(conn)
        grp = conn.execute("SELECT id FROM groups WHERE id = ? OR name = ?", (AI_WEB_GROUP_ID, AI_WEB_GROUP_NAME)).fetchone()
        if grp is None:
            conn.execute(
                "INSERT OR IGNORE INTO groups(id, name, parent_id, sort_order, created_at, updated_at) "
                "VALUES (?, ?, NULL, 28, ?, ?)",
                (AI_WEB_GROUP_ID, AI_WEB_GROUP_NAME, ts, ts),
            )
            grp = conn.execute("SELECT id FROM groups WHERE id = ? OR name = ?", (AI_WEB_GROUP_ID, AI_WEB_GROUP_NAME)).fetchone()
        gid = str(grp["id"]) if grp else None

        if existing_pid:
            prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (existing_pid,)).fetchone()
            if prof is None:
                raise ValueError("所选浏览器窗口不存在")
            eff_proxy_id = proxy_id or (str(prof["proxy_id"]) if prof["proxy_id"] else None)
            preset, px_exit_ip = _build_hardened_bundle(conn, raw_plat, fp_mode=fp_mode, proxy_id=eff_proxy_id)
            cur_plats = social_accounts.parse_platforms(prof["social_platform"] or "")
            if raw_plat not in cur_plats:
                cur_plats.append(raw_plat)
            conn.execute(
                """
                UPDATE profiles SET
                  proxy_id = COALESCE(?, proxy_id),
                  social_platform = ?,
                  chromium_platform = ?,
                  chromium_user_agent = ?,
                  chromium_webgl = ?,
                  chromium_screen = ?,
                  browser_window_size = ?,
                  browser_language = ?,
                  browser_timezone = ?,
                  locale_auto = 1,
                  geolocation = 'auto',
                  webrtc_policy = 'proxy',
                  chromium_hardware_concurrency = ?,
                  chromium_device_memory = ?,
                  chromium_canvas_noise = ?,
                  chromium_audio_noise = ?,
                  updated_at = ?
                WHERE id = ?
                """,
                (
                    proxy_id,
                    ",".join(cur_plats),
                    preset["chromium_platform"],
                    preset["chromium_user_agent"],
                    preset["chromium_webgl"],
                    preset["chromium_screen"],
                    preset["browser_window_size"],
                    preset["browser_language"],
                    preset["browser_timezone"],
                    preset["chromium_hardware_concurrency"],
                    preset["chromium_device_memory"],
                    preset["chromium_canvas_noise"],
                    preset["chromium_audio_noise"],
                    ts,
                    existing_pid,
                ),
            )
            pid = existing_pid
            prof_name = str(prof["name"])
        else:
            preset, px_exit_ip = _build_hardened_bundle(conn, raw_plat, fp_mode=fp_mode, proxy_id=proxy_id)
            pid = f"pf_{os.urandom(6).hex()}"
            req_name = str(payload.get("name") or "").strip()
            prof_name = (
                db.available_profile_name(conn, req_name)
                if req_name
                else db.available_profile_name(conn, cat["label"])
            )
            pw_enc = (secret_store.encrypt(raw_pw) or "") if raw_pw else ""
            udd = config.PROFILES_DIR / pid
            udd.mkdir(mode=0o700, parents=True, exist_ok=True)
            mode_tag = "纯净真机" if fp_mode == "pure_native" else "微噪隔离"
            next_ord = int(conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM profiles").fetchone()[0])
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
                  account_username, account_password,
                  sort_order, user_data_dir, status, created_at, updated_at
                ) VALUES (
                  ?, ?, ?, ?, ?, ?, 'native', 'chromium',
                  ?, ?, ?,
                  ?, ?,
                  ?, ?, 1,
                  'auto', 'proxy',
                  ?, ?,
                  ?, ?,
                  'custom', ?, ?,
                  ?, ?,
                  ?, ?, 'ready', ?, ?
                )
                """,
                (
                    pid,
                    prof_name,
                    gid,
                    proxy_id,
                    json.dumps([cat["label"], "防封稳态", mode_tag], ensure_ascii=False),
                    f"{cat['label']} 防封稳定环境（WebRTC 锁代理 · 同宿主真机画像）",
                    preset["chromium_platform"],
                    preset["chromium_user_agent"],
                    preset["chromium_webgl"],
                    preset["chromium_screen"],
                    preset["browser_window_size"],
                    preset["browser_language"],
                    preset["browser_timezone"],
                    preset["chromium_hardware_concurrency"],
                    preset["chromium_device_memory"],
                    preset["chromium_canvas_noise"],
                    preset["chromium_audio_noise"],
                    json.dumps([cat["url"]], ensure_ascii=False),
                    raw_plat,
                    uname,
                    pw_enc,
                    next_ord,
                    str(udd),
                    ts,
                    ts,
                ),
            )
            conn.execute(
                "INSERT OR REPLACE INTO profile_modules(profile_id, module) VALUES (?, 'ai_web')",
                (pid,),
            )

        conn.execute(
            """
            INSERT INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id) DO UPDATE SET
              platform = excluded.platform,
              fp_mode = excluded.fp_mode,
              ip_lock = excluded.ip_lock,
              locked_exit_ip = CASE WHEN excluded.locked_exit_ip != '' THEN excluded.locked_exit_ip ELSE ai_web_guards.locked_exit_ip END,
              hardware_label = excluded.hardware_label,
              updated_at = excluded.updated_at
            """,
            (pid, raw_plat, fp_mode, ip_lock, px_exit_ip if ip_lock else "", preset["template_label"], ts),
        )

    if uname or raw_pw:
        secret_vault.sync_profile_platform_credentials(
            pid,
            prof_name,
            [{"platform": raw_plat, "username": uname, "password": raw_pw}],
        )

    db.log("ai_web.create", pid, {"platform": raw_plat, "fp_mode": fp_mode, "ip_lock": bool(ip_lock)})
    dash = list_dashboard()
    created_item = next((x for x in dash["windows"] if x["profile_id"] == pid), None)
    return created_item or {"profile_id": pid, "platform": raw_plat, "fp_mode": fp_mode}


def harden_window(profile_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = payload or {}
    with db.session() as conn:
        _ensure_ai_table(conn)
        prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("浏览器窗口不存在")
        cur = conn.execute("SELECT * FROM ai_web_guards WHERE profile_id = ?", (profile_id,)).fetchone()
        plat = _primary_ai_platform(prof["social_platform"] or "", cur["platform"] if cur else "")
        fp_mode = str(body.get("fp_mode") or (cur["fp_mode"] if cur else "pure_native")).strip()
        if fp_mode not in ("pure_native", "isolated_persona"):
            fp_mode = "pure_native"
        preset, px_exit_ip = _build_hardened_bundle(
            conn,
            plat,
            fp_mode=fp_mode,
            proxy_id=str(prof["proxy_id"]) if prof["proxy_id"] else None,
        )
        ts = db.now()
        conn.execute(
            """
            UPDATE profiles SET
              chromium_platform = ?,
              chromium_user_agent = ?,
              chromium_webgl = ?,
              chromium_screen = ?,
              browser_window_size = ?,
              browser_language = ?,
              browser_timezone = ?,
              locale_auto = 1,
              geolocation = 'auto',
              webrtc_policy = 'proxy',
              chromium_hardware_concurrency = ?,
              chromium_device_memory = ?,
              chromium_canvas_noise = ?,
              chromium_audio_noise = ?,
              updated_at = ?
            WHERE id = ?
            """,
            (
                preset["chromium_platform"],
                preset["chromium_user_agent"],
                preset["chromium_webgl"],
                preset["chromium_screen"],
                preset["browser_window_size"],
                preset["browser_language"],
                preset["browser_timezone"],
                preset["chromium_hardware_concurrency"],
                preset["chromium_device_memory"],
                preset["chromium_canvas_noise"],
                preset["chromium_audio_noise"],
                ts,
                profile_id,
            ),
        )
        ip_lock = int(cur["ip_lock"]) if cur else 0
        locked_ip = str(cur["locked_exit_ip"] or px_exit_ip) if (cur and ip_lock) else ""
        conn.execute(
            """
            INSERT INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id) DO UPDATE SET
              fp_mode = excluded.fp_mode,
              hardware_label = excluded.hardware_label,
              updated_at = excluded.updated_at
            """,
            (profile_id, plat, fp_mode, ip_lock, locked_ip, preset["template_label"], ts),
        )
    dash = list_dashboard()
    item = next((x for x in dash["windows"] if x["profile_id"] == profile_id), None)
    return item or {"profile_id": profile_id, "fp_mode": fp_mode}


def update_guard_settings(profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_ai_table(conn)
        prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("浏览器窗口不存在")
        cur = conn.execute("SELECT * FROM ai_web_guards WHERE profile_id = ?", (profile_id,)).fetchone()
        plat = _primary_ai_platform(prof["social_platform"] or "", cur["platform"] if cur else "")
        fp_mode = str(payload.get("fp_mode") if "fp_mode" in payload else (cur["fp_mode"] if cur else "pure_native")).strip()
        if fp_mode not in ("pure_native", "isolated_persona"):
            fp_mode = "pure_native"

        ip_lock = int(bool(payload["ip_lock"])) if "ip_lock" in payload else (int(cur["ip_lock"]) if cur else 0)
        px_exit_ip = ""
        if prof["proxy_id"]:
            px = conn.execute("SELECT exit_ip FROM proxies WHERE id = ?", (prof["proxy_id"],)).fetchone()
            if px is not None:
                px_exit_ip = str(px["exit_ip"] or "").strip()

        if ip_lock:
            locked_ip = str(payload.get("locked_exit_ip") or px_exit_ip or (cur["locked_exit_ip"] if cur else "")).strip()
        else:
            locked_ip = ""

        ts = db.now()
        if "fp_mode" in payload:
            use_noise = 1 if fp_mode == "isolated_persona" else 0
            conn.execute(
                "UPDATE profiles SET chromium_canvas_noise = ?, chromium_audio_noise = ?, updated_at = ? WHERE id = ?",
                (use_noise, use_noise, ts, profile_id),
            )

        hw_label = str(cur["hardware_label"]) if cur else ""
        conn.execute(
            """
            INSERT INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id) DO UPDATE SET
              fp_mode = excluded.fp_mode,
              ip_lock = excluded.ip_lock,
              locked_exit_ip = excluded.locked_exit_ip,
              updated_at = excluded.updated_at
            """,
            (profile_id, plat, fp_mode, ip_lock, locked_ip, hw_label, ts),
        )
    dash = list_dashboard()
    item = next((x for x in dash["windows"] if x["profile_id"] == profile_id), None)
    return item or {"profile_id": profile_id, "fp_mode": fp_mode, "ip_lock": bool(ip_lock)}


def check_pre_launch_ai_guard(
    conn: sqlite3.Connection,
    profile_row: sqlite3.Row | dict[str, Any],
    proxy_row: sqlite3.Row | dict[str, Any] | None,
) -> None:
    """Block accidental bare-IP or drifted-IP launches when AI `ip_lock == 1`."""
    from . import launcher

    _ensure_ai_table(conn)
    pid = str(profile_row["id"])
    guard = conn.execute("SELECT * FROM ai_web_guards WHERE profile_id = ?", (pid,)).fetchone()
    if guard is None or int(guard["ip_lock"] or 0) != 1:
        return

    if proxy_row is None:
        raise launcher.LaunchError(
            "AI_GUARD_NO_PROXY",
            "AI 防封保护拦截：该窗口已开启「固定 IP 保护」，当前未绑定代理，已阻止本机直连启动以防秒封",
            409,
        )

    cur_ip = str(proxy_row.get("exit_ip") or "").strip()
    locked_ip = str(guard["locked_exit_ip"] or "").strip()
    if locked_ip and cur_ip and cur_ip != locked_ip:
        raise launcher.LaunchError(
            "AI_GUARD_IP_DRIFT",
            f"AI 防封保护拦截：当前代理出口 IP ({cur_ip}) 与锁定固定 IP ({locked_ip}) 不一致，已阻止跳 IP 启动",
            409,
        )
    if not locked_ip and cur_ip:
        conn.execute(
            "UPDATE ai_web_guards SET locked_exit_ip = ?, updated_at = ? WHERE profile_id = ?",
            (cur_ip, db.now(), pid),
        )


def remove_from_ai_guard(profile_id: str) -> bool:
    with db.session() as conn:
        _ensure_ai_table(conn)
        prof = conn.execute("SELECT id, social_platform FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if prof is None:
            return False
        conn.execute("DELETE FROM ai_web_guards WHERE profile_id = ?", (profile_id,))
        remaining = [
            k for k in social_accounts.parse_platforms(prof["social_platform"] or "")
            if k not in AI_WEB_CATALOG
        ]
        conn.execute(
            "UPDATE profiles SET social_platform = ?, updated_at = ? WHERE id = ?",
            (",".join(remaining), db.now(), profile_id),
        )
    return True


_OVERSEAS_AI_BLOCKED_REGIONS = {"CN", "HK", "MO", "RU", "BY", "KP", "IR"}


def check_ai_window(profile_id: str, *, probe_direct: bool = True) -> dict[str, Any]:
    """Run a live 5-gate anti-ban & anti-degradation check on an AI browser window."""
    with db.session() as conn:
        _ensure_ai_table(conn)
        prof = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("浏览器窗口不存在")
        proxy = (
            conn.execute("SELECT * FROM proxies WHERE id = ?", (prof["proxy_id"],)).fetchone()
            if prof["proxy_id"]
            else None
        )

    probe: dict[str, Any] = {}
    if proxy is not None:
        probe = proxy_checker.check_and_save(dict(proxy))
    elif probe_direct:
        try:
            probe = proxy_checker.check_direct_ip(force_refresh=False)
        except Exception as exc:  # noqa: BLE001
            probe = {"status": "failed", "error": str(exc)}

    now_iso = db.now()
    dash = list_dashboard()
    win = next((x for x in dash["windows"] if x["profile_id"] == profile_id), None)
    if win is None:
        # Ensure any generic profile checked via this endpoint still gets evaluated cleanly
        with db.session() as conn:
            row = conn.execute(
                """
                SELECT p.*, '' AS group_name, px.name AS proxy_name, px.protocol AS proxy_protocol,
                       px.host AS proxy_host, px.port AS proxy_port, px.exit_ip AS proxy_exit_ip,
                       px.country AS proxy_country, px.status AS proxy_status, px.latency_ms AS proxy_latency,
                       aw.platform AS ai_platform, aw.fp_mode AS ai_fp_mode, aw.ip_lock AS ai_ip_lock,
                       aw.locked_exit_ip AS ai_locked_exit_ip, aw.hardware_label AS ai_hardware_label
                  FROM profiles p
                  LEFT JOIN proxies px ON px.id = p.proxy_id
                  LEFT JOIN ai_web_guards aw ON aw.profile_id = p.id
                 WHERE p.id = ?
                """,
                (profile_id,),
            ).fetchone()
            plat_key = _primary_ai_platform(row["social_platform"] or "", row["ai_platform"] or "")
            audit = _audit_row(row, plat_key, [])
            cat = AI_WEB_CATALOG[plat_key]
            win = {
                "profile_id": profile_id,
                "name": row["name"],
                "platform": plat_key,
                "platform_label": cat["label"],
                "browser_language": row["browser_language"] or "en-US",
                "browser_timezone": row["browser_timezone"] or "跟随代理",
                "proxy_id": row["proxy_id"] or "",
                "proxy_name": row["proxy_name"] or "",
                "proxy_exit_ip": row["proxy_exit_ip"] or "",
                "proxy_country": row["proxy_country"] or "",
                "proxy_latency": row["proxy_latency"],
                **audit,
            }

    plat_key = str(win.get("platform") or "chatgpt")
    plat_label = str(win.get("platform_label") or AI_WEB_CATALOG.get(plat_key, {}).get("label") or "AI")
    has_proxy = bool(win.get("proxy_id"))
    ip_lock = bool(win.get("ip_lock"))
    locked_ip = str(win.get("locked_exit_ip") or "").strip()

    exit_ip = str(probe.get("exit_ip") or win.get("proxy_exit_ip") or "").strip()
    country = str(probe.get("country") or win.get("proxy_country") or "").strip().upper()
    tz = str(probe.get("timezone") or win.get("browser_timezone") or "").strip()
    latency_ms = probe.get("latency_ms") if probe.get("latency_ms") is not None else win.get("proxy_latency")
    isp_org = str(probe.get("isp_org") or "").strip()
    ip_type = str(probe.get("ip_type") or "unknown")
    ip_type_label = str(probe.get("ip_type_label") or ("系统直连网络" if not has_proxy else "待识别网络"))

    is_overseas_ai = plat_key != "deepseek"
    region_blocked = bool(is_overseas_ai and country in _OVERSEAS_AI_BLOCKED_REGIONS)

    # Lock initial IP automatically if `ip_lock` is on and proxy just resolved an IP
    if has_proxy and ip_lock and not locked_ip and exit_ip and probe.get("status") in ("ok", "slow"):
        with db.session() as conn:
            conn.execute(
                "UPDATE ai_web_guards SET locked_exit_ip = ?, updated_at = ? WHERE profile_id = ?",
                (exit_ip, now_iso, profile_id),
            )
        locked_ip = exit_ip

    ip_drifted = bool(has_proxy and ip_lock and locked_ip and exit_ip and locked_ip != exit_ip)

    checks: list[dict[str, str]] = []

    # 1. Proxy & Exit Region
    if has_proxy:
        if probe.get("status") == "failed":
            checks.append({
                "key": "proxy",
                "status": "block",
                "label": "代理连通与出口地区",
                "detail": f"代理连接失败：{probe.get('error') or '超时或无法连接代理服务器'}",
            })
        elif region_blocked:
            checks.append({
                "key": "proxy",
                "status": "block",
                "label": "代理与出口地区",
                "detail": f"出口 {exit_ip} 位于受限地区 ({country})，访问 {plat_label} 极易触发拦截或封号",
            })
        else:
            ms_txt = f"{latency_ms} ms" if latency_ms is not None else "连通正常"
            checks.append({
                "key": "proxy",
                "status": "pass",
                "label": "代理连通与出口地区",
                "detail": f"独立代理出口 {exit_ip}（{country or '海外地区'} · {ms_txt}）",
            })
    else:
        if ip_lock:
            checks.append({
                "key": "proxy",
                "status": "block",
                "label": "代理连通与出口地区",
                "detail": "已开启「未绑代理禁开」，当前尚未绑定独立代理，已阻止直连启动",
            })
        elif region_blocked:
            checks.append({
                "key": "proxy",
                "status": "warn",
                "label": "代理连通与出口地区",
                "detail": f"当前使用系统网络（{exit_ip or '直连'} · {country}），访问 {plat_label} 建议绑定美/日/新/英独立代理",
            })
        else:
            net_desc = f"{exit_ip} · {country}" if exit_ip else "本机系统网络"
            checks.append({
                "key": "proxy",
                "status": "warn" if is_overseas_ai else "pass",
                "label": "代理连通与出口地区",
                "detail": (
                    f"当前使用系统网络（{net_desc}），建议绑定独立静态代理防止出口 IP 变动"
                    if is_overseas_ai
                    else f"当前出口（{net_desc}）可直接访问 {plat_label}"
                ),
            })

    # 2. ISP / Network Type (Residential vs Datacenter PoW Degradation)
    if probe.get("status") == "failed" and has_proxy:
        checks.append({
            "key": "isp",
            "status": "warn",
            "label": "网络类型（防降智 / 防秒封）",
            "detail": "代理恢复连通后自动识别家庭宽带 ISP 或机房云服务器 IP",
        })
    elif ip_type == "datacenter":
        checks.append({
            "key": "isp",
            "status": "warn",
            "label": "网络类型（防降智 / 防秒封）",
            "detail": f"{ip_type_label}（{isp_org}）· 机房 IP 易触发 {plat_label} 算力降智或循环验证，建议换住宅/ISP 宽带",
        })
    elif isp_org:
        checks.append({
            "key": "isp",
            "status": "pass",
            "label": "网络类型（防降智 / 防秒封）",
            "detail": f"{ip_type_label}（{isp_org}）· 原生宽带信誉良好",
        })
    else:
        checks.append({
            "key": "isp",
            "status": "pass" if has_proxy else "warn",
            "label": "网络类型（防降智 / 防秒封）",
            "detail": "网络通信正常（绑定住宅/ISP 代理可降低人机验证与降智概率）" if not has_proxy else "代理通信正常",
        })

    # 3. Fixed IP Drift Lock & Multi-Account Shared IP Isolation
    if ip_drifted:
        checks.append({
            "key": "ip_lock",
            "status": "block",
            "label": "固定 IP 防跳变与多号隔离",
            "detail": f"出口 IP 已偏离锁定值（原锁定 {locked_ip} ≠ 当前 {exit_ip}），已触发防跳锁拦截",
        })
    elif win.get("shared_ip_conflict"):
        peer_issue = next((x for x in (win.get("issues") or []) if "共用" in x), "与同平台其他窗口共用同一代理 IP")
        checks.append({
            "key": "ip_lock",
            "status": "warn",
            "label": "固定 IP 防跳变与多号隔离",
            "detail": f"{peer_issue}，多账号高频并发易关联风控",
        })
    elif has_proxy and ip_lock:
        checks.append({
            "key": "ip_lock",
            "status": "pass",
            "label": "固定 IP 防跳变与多号隔离",
            "detail": f"已锁定固定出口 IP {locked_ip or exit_ip}，且无同平台撞 IP",
        })
    elif has_proxy:
        checks.append({
            "key": "ip_lock",
            "status": "pass",
            "label": "固定 IP 防跳变与多号隔离",
            "detail": "当前无同平台撞 IP（可在行内开启「锁定 IP」防止节点意外切换）",
        })
    else:
        checks.append({
            "key": "ip_lock",
            "status": "warn",
            "label": "固定 IP 防跳变与多号隔离",
            "detail": "绑定独立代理后可开启「锁定 IP」，防止代理掉线直连裸奔",
        })

    # 4. Same-Host Hardware Persona (Anti-Turnstile / Anti-PoW Degradation)
    if win.get("persona_ok"):
        checks.append({
            "key": "persona",
            "status": "pass",
            "label": "真机硬件指纹（防人机循环）",
            "detail": f"{win.get('hardware_short')} · {win.get('fp_mode_label')}，与宿主机系统一致无伪装破绽",
        })
    else:
        checks.append({
            "key": "persona",
            "status": "warn",
            "label": "真机硬件指纹（防人机循环）",
            "detail": "指纹尚未对齐宿主机原生 GPU 画像，点击下方「一键加固指纹」即可修复",
        })

    # 5. WebRTC Leak Protection & Locale/Timezone Alignment
    eff_tz_show = (tz or win.get("browser_timezone")) if has_proxy else (win.get("browser_timezone") or tz)
    if win.get("webrtc_ok") and win.get("locale_ok"):
        checks.append({
            "key": "webrtc",
            "status": "pass",
            "label": "WebRTC 防泄露与语言时区",
            "detail": f"WebRTC 已强制走代理 · 语言 {win.get('browser_language')} · 时区 {eff_tz_show}",
        })
    else:
        checks.append({
            "key": "webrtc",
            "status": "warn",
            "label": "WebRTC 防泄露与语言时区",
            "detail": "WebRTC 未锁代理或浏览器语言未对齐海外区域，存在真实地区暴露风险",
        })

    hard_blocked = bool(
        (not has_proxy and ip_lock)
        or (has_proxy and probe.get("status") == "failed")
        or ip_drifted
        or (has_proxy and region_blocked)
    )
    if any(c["status"] == "block" for c in checks):
        verdict = "block"
    elif any(c["status"] == "warn" for c in checks):
        verdict = "warn"
    else:
        verdict = "pass"

    live_ip_score = _compute_ip_score(
        plat_key=plat_key,
        has_proxy=has_proxy,
        proxy_status=str(probe.get("status") or ("ok" if exit_ip else "unchecked")),
        country=country,
        ip_type=ip_type,
        ip_lock=ip_lock,
        ip_drifted=ip_drifted,
        has_conflict=bool(win.get("shared_ip_conflict")),
        latency_ms=latency_ms,
    )
    live_fp_score = int(win.get("fp_score") or 0)
    live_total_score = round(live_ip_score * 0.55 + live_fp_score * 0.45)
    live_tier, live_score_label = _score_tier_meta(live_total_score)

    # Persist live probed ASN / IP type so table scores stay accurate across page refreshes
    if ip_type and ip_type != "unknown":
        with db.session() as conn:
            conn.execute(
                """
                INSERT INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, last_ip_type, last_isp_org, last_checked_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                  last_ip_type = excluded.last_ip_type,
                  last_isp_org = excluded.last_isp_org,
                  last_checked_at = excluded.last_checked_at,
                  updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    plat_key,
                    str(win.get("fp_mode") or "pure_native"),
                    1 if ip_lock else 0,
                    locked_ip,
                    str(win.get("hardware_short") or ""),
                    ip_type,
                    isp_org[:160],
                    now_iso,
                    now_iso,
                ),
            )

    clean_ip_for_link = exit_ip if (exit_ip and "." in exit_ip or ":" in exit_ip) else ""
    verify_links = [
        {
            "label": "Scamalytics 欺诈分",
            "url": f"https://scamalytics.com/ip/{clean_ip_for_link}" if clean_ip_for_link else "https://scamalytics.com/ip",
        },
        {
            "label": "Ping0 IP 纯净度",
            "url": f"https://ping0.cc/ip/{clean_ip_for_link}" if clean_ip_for_link else "https://ping0.cc/",
        },
        {"label": "BrowserScan 指纹", "url": "https://www.browserscan.net/"},
        {"label": "PixelScan 一致性", "url": "https://pixelscan.net/"},
    ]

    return {
        "profile_id": profile_id,
        "name": win.get("name") or "",
        "platform": plat_key,
        "platform_label": plat_label,
        "checked_at": now_iso,
        "verdict": verdict,
        "can_open": not hard_blocked,
        "has_proxy": has_proxy,
        "needs_harden": bool(win.get("needs_harden")),
        "stability_score": int(win.get("stability_score") or 0),
        "ip_score": live_ip_score,
        "fp_score": live_fp_score,
        "total_score": live_total_score,
        "score_tier": live_tier,
        "score_label": live_score_label,
        "external_verify_links": verify_links,
        "exit_ip": exit_ip or ("未绑代理" if not has_proxy else "连接失败"),
        "connection_mode": "独立代理" if has_proxy else "系统直连",
        "country": country,
        "timezone": tz,
        "latency_ms": latency_ms,
        "ip_type": ip_type,
        "ip_type_label": ip_type_label,
        "isp_org": isp_org,
        "checks": checks,
    }


def check_all_ai_windows(platform: str = "all") -> dict[str, Any]:
    """Batch-check all AI windows (reusing cached direct IP probe once so unpaid/unbound rows return fast)."""
    dash = list_dashboard(platform=platform)
    reports: list[dict[str, Any]] = []
    pass_cnt = 0
    warn_cnt = 0
    block_cnt = 0
    for w in dash["windows"]:
        rep = check_ai_window(w["profile_id"], probe_direct=True)
        reports.append(rep)
        if rep["verdict"] == "pass":
            pass_cnt += 1
        elif rep["verdict"] == "warn":
            warn_cnt += 1
        else:
            block_cnt += 1
    return {
        "checked_count": len(reports),
        "pass_count": pass_cnt,
        "warn_count": warn_cnt,
        "block_count": block_cnt,
        "reports": reports,
    }


def _infer_ai_platform_from_any(item: dict[str, Any], fallback: str = "claude") -> str:
    guard = item.get("ai_guard") if isinstance(item.get("ai_guard"), dict) else {}
    for cand in (guard.get("platform"), item.get("platform"), item.get("social_platform")):
        for p in social_accounts.parse_platforms(str(cand or "")):
            if p in AI_WEB_CATALOG:
                return p
    hay_parts = [str(item.get("name") or "")]
    for u in item.get("startup_urls") or []:
        hay_parts.append(str(u))
    for ck in (item.get("cookies") or [])[:40]:
        if isinstance(ck, dict):
            hay_parts.append(str(ck.get("domain") or ""))
    hay = " ".join(hay_parts).lower()
    for key, needles in (
        ("claude", ("claude", "anthropic")),
        ("chatgpt", ("chatgpt", "openai")),
        ("gemini", ("gemini",)),
        ("grok", ("grok", "x.ai")),
        ("perplexity", ("perplexity",)),
        ("deepseek", ("deepseek",)),
    ):
        if any(n in hay for n in needles):
            return key
    return fallback if fallback in AI_WEB_CATALOG else "claude"


def _exportable_profile_cookies(row: sqlite3.Row) -> list[dict[str, Any]]:
    from . import cdp, cookies as cookie_store

    raw_items: list[dict[str, Any]] = []
    pdir = config.stored_profile_directory(row["id"], row["user_data_dir"])
    if row["status"] == "running":
        try:
            raw_items = cdp.export_live_cookies(pdir)
            if not cookie_store.has_pending_session_cookies(pdir):
                cookie_store.save_portable_chromium_cookies(pdir, raw_items)
        except Exception:  # noqa: BLE001
            raw_items = []
    if not raw_items:
        try:
            raw_items = cookie_store.read_cookies(pdir, engine="chromium")
        except Exception:  # noqa: BLE001
            raw_items = []
    return [
        c
        for c in raw_items
        if isinstance(c, dict)
        and not (c.get("partitionKey") or c.get("isPartitionedAttributeSet") or c.get("originAttributes"))
    ]


def export_ai_environments(
    *,
    profile_ids: list[str] | None = None,
    platform: str = "all",
    include_proxy_secret: bool = True,
    include_cookies: bool = True,
) -> dict[str, Any]:
    """Export 1:1 portable AI environment bundle (fingerprint + AI guard + proxy + optional cookies)."""
    with db.session() as conn:
        _ensure_ai_table(conn)
        rows = conn.execute(
            """
            SELECT p.*,
                   g.name AS group_name,
                   px.name AS proxy_name,
                   px.protocol AS proxy_protocol,
                   px.host AS proxy_host,
                   px.port AS proxy_port,
                   px.username AS proxy_username,
                   px.password AS proxy_password,
                   px.exit_ip AS proxy_exit_ip,
                   px.country AS proxy_country,
                   px.timezone AS proxy_timezone,
                   px.status AS proxy_status,
                   aw.platform AS ai_platform,
                   aw.fp_mode AS ai_fp_mode,
                   aw.ip_lock AS ai_ip_lock,
                   aw.locked_exit_ip AS ai_locked_exit_ip,
                   aw.hardware_label AS ai_hardware_label,
                   aw.last_ip_type AS ai_last_ip_type,
                   aw.last_isp_org AS ai_last_isp_org
              FROM profiles p
              LEFT JOIN groups g ON g.id = p.group_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
              LEFT JOIN ai_web_guards aw ON aw.profile_id = p.id
             ORDER BY CASE WHEN p.sort_order > 0 THEN 0 ELSE 1 END, p.sort_order ASC, p.created_at ASC, p.id ASC
            """
        ).fetchall()

    id_filter = {str(x).strip() for x in (profile_ids or []) if str(x).strip()}
    environments: list[dict[str, Any]] = []

    for r in rows:
        if id_filter and r["id"] not in id_filter:
            continue
        plats = social_accounts.parse_platforms(r["social_platform"] or "")
        ai_plats = [k for k in plats if k in AI_WEB_CATALOG]
        if not id_filter and not ai_plats and not r["ai_platform"]:
            continue
        plat_key = _primary_ai_platform(r["social_platform"] or "", r["ai_platform"] or "")
        if not id_filter and platform and platform != "all" and plat_key != platform and platform not in ai_plats:
            continue

        fp_mode = str(r["ai_fp_mode"] or ("isolated_persona" if int(r["chromium_canvas_noise"] or 0) else "pure_native"))
        proxy_obj = None
        if r["proxy_id"] and r["proxy_host"] and r["proxy_port"]:
            raw_pw = ""
            if include_proxy_secret and r["proxy_password"]:
                try:
                    raw_pw = secret_store.decrypt(r["proxy_password"]) or ""
                except Exception:  # noqa: BLE001
                    raw_pw = ""
            proxy_obj = {
                "name": r["proxy_name"] or f"{r['proxy_host']}:{r['proxy_port']}",
                "protocol": r["proxy_protocol"] or "http",
                "host": r["proxy_host"],
                "port": int(r["proxy_port"]),
                "username": r["proxy_username"] or "",
                "password": raw_pw,
                "exit_ip": r["proxy_exit_ip"] or "",
                "country": r["proxy_country"] or "",
                "timezone": r["proxy_timezone"] or "",
                "status": r["proxy_status"] or "unchecked",
            }

        cookies_out = _exportable_profile_cookies(r) if include_cookies else []
        try:
            startup_urls = json.loads(r["startup_urls"] or "[]")
        except Exception:  # noqa: BLE001
            startup_urls = [AI_WEB_CATALOG[plat_key]["url"]]
        try:
            tags = json.loads(r["tags"] or "[]")
        except Exception:  # noqa: BLE001
            tags = []

        environments.append(
            {
                "name": r["name"],
                "social_platform": r["social_platform"] or plat_key,
                "group": r["group_name"] or AI_WEB_GROUP_NAME,
                "tags": tags,
                "remark": r["remark"] or "",
                "chromium_version": r["chromium_version"] or "",
                "chromium_user_agent": r["chromium_user_agent"] or "",
                "chromium_platform": r["chromium_platform"] or "",
                "chromium_webgl": r["chromium_webgl"] or "",
                "chromium_screen": r["chromium_screen"] or "",
                "browser_window_size": r["browser_window_size"] or "",
                "browser_language": r["browser_language"] or "",
                "browser_timezone": r["browser_timezone"] or "",
                "locale_auto": bool(int(r["locale_auto"] if r["locale_auto"] is not None else 1)),
                "local_fonts": r["local_fonts"] or "standard",
                "media_capture": r["media_capture"] or "standard",
                "geolocation": r["geolocation"] or "auto",
                "geolocation_latitude": r["geolocation_latitude"],
                "geolocation_longitude": r["geolocation_longitude"],
                "geolocation_accuracy": float(r["geolocation_accuracy"] or 0),
                "webrtc_policy": r["webrtc_policy"] or "proxy",
                "hardware_reporting": r["hardware_reporting"] or "standard",
                "canvas_readback": r["canvas_readback"] or "standard",
                "webgl_debug_info": r["webgl_debug_info"] or "standard",
                "chromium_js_heap_mb": int(r["chromium_js_heap_mb"] or 0),
                "chromium_mute_audio": bool(r["chromium_mute_audio"]),
                "chromium_renderer_limit": int(r["chromium_renderer_limit"] or 0),
                "chromium_hardware_concurrency": int(r["chromium_hardware_concurrency"] or 0),
                "chromium_device_memory": int(r["chromium_device_memory"] or 0),
                "chromium_canvas_noise": bool(r["chromium_canvas_noise"]),
                "chromium_audio_noise": bool(r["chromium_audio_noise"]),
                "startup_page": r["startup_page"] or "custom",
                "startup_urls": startup_urls or [AI_WEB_CATALOG[plat_key]["url"]],
                "block_images": bool(r["block_images"]),
                "headless": bool(r["headless"]),
                "ai_guard": {
                    "platform": plat_key,
                    "fp_mode": fp_mode,
                    "ip_lock": bool(int(r["ai_ip_lock"] or 0)),
                    "locked_exit_ip": str(r["ai_locked_exit_ip"] or ""),
                    "hardware_label": str(r["ai_hardware_label"] or ""),
                },
                "proxy": proxy_obj,
                "cookies": cookies_out,
            }
        )

    if not environments:
        raise ValueError("没有可导出的 AI 防封环境")

    return {
        "kind": "moltskin_ai_env_bundle",
        "version": 1,
        "exported_at": db.now(),
        "include_proxy_secret": bool(include_proxy_secret),
        "include_cookies": bool(include_cookies),
        "count": len(environments),
        "environments": environments,
    }


def import_ai_environments(payload: dict[str, Any]) -> dict[str, Any]:
    """Import portable AI environment bundle, standard moltskin-profiles.json, or raw Cookie JSON.

    By default (`overwrite_existing=True`), if a target window (`target_profile_id`) or a matching
    existing AI window (by name or platform) already exists, the imported fingerprint, proxy, IP lock,
    and cookies take precedence and overwrite the existing window in-place.
    """
    from . import cookies as cookie_store, launcher

    adapt_cross_os = bool(payload.get("adapt_cross_os", False))
    overwrite_existing = bool(payload.get("overwrite_existing", True))
    explicit_target_id = str(payload.get("target_profile_id") or "").strip()
    fallback_plat = str(payload.get("platform") or "claude").strip().lower()
    if fallback_plat not in AI_WEB_CATALOG:
        fallback_plat = "claude"

    raw_bundle: Any = payload.get("bundle")
    if raw_bundle is None and isinstance(payload.get("text"), str) and payload["text"].strip():
        text = payload["text"].strip()
        try:
            raw_bundle = json.loads(text)
        except json.JSONDecodeError:
            # Support pasting Netscape cookies directly
            parsed_ck, _ = cookie_store.parse_payload(text)
            if not parsed_ck:
                raise ValueError("无法解析导入内容：请提供有效的环境 .json 文件或 Cookie 数据")
            raw_bundle = {"environments": [{"cookies": parsed_ck, "platform": fallback_plat}]}
    elif raw_bundle is None and ("environments" in payload or "profiles" in payload):
        raw_bundle = payload

    if raw_bundle is None:
        raise ValueError("请先上传或粘贴 AI 环境配置 JSON")

    raw_list: list[dict[str, Any]] = []
    if isinstance(raw_bundle, list):
        if raw_bundle and isinstance(raw_bundle[0], dict) and ("domain" in raw_bundle[0] and "value" in raw_bundle[0]):
            raw_list = [{"cookies": raw_bundle, "platform": fallback_plat}]
        else:
            raw_list = [x for x in raw_bundle if isinstance(x, dict)]
    elif isinstance(raw_bundle, dict):
        if isinstance(raw_bundle.get("environments"), list):
            raw_list = [x for x in raw_bundle["environments"] if isinstance(x, dict)]
        elif isinstance(raw_bundle.get("profiles"), list):
            raw_list = [x for x in raw_bundle["profiles"] if isinstance(x, dict)]
        elif isinstance(raw_bundle.get("cookies"), list) and "name" not in raw_bundle:
            raw_list = [{"cookies": raw_bundle["cookies"], "platform": fallback_plat}]
        elif "name" in raw_bundle or "chromium_platform" in raw_bundle:
            raw_list = [raw_bundle]

    if not raw_list:
        raise ValueError("环境包中未找到可导入的窗口配置")

    host_family = chromium_presets.resolve_os_family("auto")
    result_items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    created_cnt = 0
    updated_cnt = 0
    total_cookies = 0
    claimed_existing_ids: set[str] = set()
    ts = db.now()

    for idx, env in enumerate(raw_list, start=1):
        try:
            plat_key = _infer_ai_platform_from_any(env, fallback=fallback_plat)
            cat = AI_WEB_CATALOG[plat_key]
            guard_in = env.get("ai_guard") if isinstance(env.get("ai_guard"), dict) else {}
            has_fp_fields = any(
                bool(env.get(k))
                for k in ("chromium_platform", "chromium_user_agent", "chromium_webgl", "chromium_screen")
            )
            fp_mode = str(guard_in.get("fp_mode") or ("isolated_persona" if env.get("chromium_canvas_noise") else "pure_native"))
            if fp_mode not in ("pure_native", "isolated_persona"):
                fp_mode = "pure_native"

            # Check whether an existing window should be overwritten in-place
            target_existing: sqlite3.Row | None = None
            req_name = str(env.get("name") or "").strip()
            with db.session() as conn:
                _ensure_ai_table(conn)
                if explicit_target_id and len(raw_list) == 1:
                    target_existing = conn.execute(
                        "SELECT * FROM profiles WHERE id=?", (explicit_target_id,)
                    ).fetchone()
                elif overwrite_existing:
                    if req_name:
                        cand = conn.execute(
                            "SELECT * FROM profiles WHERE LOWER(name)=LOWER(?) LIMIT 1",
                            (req_name,),
                        ).fetchone()
                        if cand and str(cand["id"]) not in claimed_existing_ids:
                            target_existing = cand
                    if target_existing is None:
                        plat_cands = conn.execute(
                            "SELECT p.* FROM profiles p "
                            "LEFT JOIN ai_web_guards aw ON aw.profile_id = p.id "
                            "WHERE p.social_platform = ? OR aw.platform = ? "
                            "ORDER BY CASE WHEN p.sort_order > 0 THEN 0 ELSE 1 END, p.sort_order ASC, p.created_at ASC",
                            (plat_key, plat_key),
                        ).fetchall()
                        for cand in plat_cands:
                            if str(cand["id"]) not in claimed_existing_ids:
                                target_existing = cand
                                break

            if target_existing is not None and target_existing["status"] == "running":
                try:
                    launcher.stop(str(target_existing["id"]))
                except Exception:  # noqa: BLE001
                    pass

            with db.session() as conn:
                _ensure_ai_table(conn)
                # 1. Upsert/match group
                gname = str(env.get("group") or AI_WEB_GROUP_NAME).strip() or AI_WEB_GROUP_NAME
                grow = conn.execute("SELECT id FROM groups WHERE name=?", (gname,)).fetchone()
                if grow:
                    gid = str(grow["id"])
                else:
                    gid = f"grp_{os.urandom(6).hex()}"
                    conn.execute(
                        "INSERT INTO groups(id, name, parent_id, sort_order, created_at, updated_at) VALUES (?, ?, NULL, 28, ?, ?)",
                        (gid, gname, ts, ts),
                    )

                # 2. Upsert/match proxy (imported proxy takes precedence over existing proxy)
                proxy_id: str | None = None
                px_in = env.get("proxy") if isinstance(env.get("proxy"), dict) else None
                if px_in and px_in.get("host") and px_in.get("port"):
                    proto = str(px_in.get("protocol") or "http").strip().lower()
                    if proto not in ("http", "https", "socks5"):
                        proto = "http"
                    host = str(px_in.get("host")).strip()
                    port = int(px_in.get("port"))
                    puser = str(px_in.get("username") or "").strip()
                    raw_pw = str(px_in.get("password") or "")
                    enc_pw = (secret_store.encrypt(raw_pw) or "") if raw_pw else ""

                    match = conn.execute(
                        "SELECT id, password, exit_ip, country, timezone FROM proxies "
                        "WHERE protocol=? AND LOWER(host)=? AND port=? AND COALESCE(username,'')=? LIMIT 1",
                        (proto, host.lower(), port, puser),
                    ).fetchone()
                    if match:
                        proxy_id = str(match["id"])
                        if enc_pw:
                            conn.execute("UPDATE proxies SET password=?, updated_at=? WHERE id=?", (enc_pw, ts, proxy_id))
                        if px_in.get("exit_ip"):
                            conn.execute(
                                "UPDATE proxies SET exit_ip=?, country=?, timezone=?, status=COALESCE(NULLIF(?,'unchecked'), status), updated_at=? WHERE id=?",
                                (
                                    str(px_in.get("exit_ip") or ""),
                                    str(px_in.get("country") or ""),
                                    str(px_in.get("timezone") or ""),
                                    str(px_in.get("status") or "unchecked"),
                                    ts,
                                    proxy_id,
                                ),
                            )
                    else:
                        proxy_id = f"px_{os.urandom(6).hex()}"
                        pstatus = str(px_in.get("status") or "unchecked")
                        if pstatus not in ("ok", "slow", "failed", "mismatch", "unchecked"):
                            pstatus = "unchecked"
                        conn.execute(
                            """
                            INSERT INTO proxies(
                              id, name, protocol, host, port, username, password,
                              exit_ip, country, timezone, status, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                proxy_id,
                                str(px_in.get("name") or f"{host}:{port}")[:120],
                                proto,
                                host,
                                port,
                                puser or None,
                                enc_pw,
                                str(px_in.get("exit_ip") or "") or None,
                                str(px_in.get("country") or "") or None,
                                str(px_in.get("timezone") or "") or None,
                                pstatus,
                                ts,
                                ts,
                            ),
                        )

                eff_proxy_id = proxy_id or (str(target_existing["proxy_id"]) if (target_existing and target_existing["proxy_id"] and "proxy" not in env) else None)

                # 3. Resolve fingerprint (imported fingerprint takes 100% precedence!)
                src_plat = str(env.get("chromium_platform") or "")
                need_preset = not src_plat or (adapt_cross_os and not src_plat.startswith(host_family))
                fallback_preset, px_exit_ip = _build_hardened_bundle(conn, plat_key, fp_mode=fp_mode, proxy_id=eff_proxy_id)

                if target_existing is not None and not has_fp_fields:
                    # Pure-cookie import onto an existing window: keep existing window's hardened fingerprint
                    c_plat = str(target_existing["chromium_platform"] or fallback_preset["chromium_platform"])
                    c_ua = str(target_existing["chromium_user_agent"] or fallback_preset["chromium_user_agent"])
                    c_webgl = str(target_existing["chromium_webgl"] or fallback_preset["chromium_webgl"])
                    c_screen = str(target_existing["chromium_screen"] or fallback_preset["chromium_screen"])
                    c_winsize = str(target_existing["browser_window_size"] or fallback_preset["browser_window_size"])
                    c_hc = int(target_existing["chromium_hardware_concurrency"] or fallback_preset["chromium_hardware_concurrency"])
                    c_dm = int(target_existing["chromium_device_memory"] or fallback_preset["chromium_device_memory"])
                    c_lang = str(target_existing["browser_language"] or fallback_preset["browser_language"])
                    c_tz = str(target_existing["browser_timezone"] or fallback_preset["browser_timezone"])
                    c_canvas = int(target_existing["chromium_canvas_noise"] or 0)
                    c_audio = int(target_existing["chromium_audio_noise"] or 0)
                else:
                    c_plat = fallback_preset["chromium_platform"] if need_preset else src_plat
                    c_ua = fallback_preset["chromium_user_agent"] if (need_preset or not env.get("chromium_user_agent")) else str(env.get("chromium_user_agent"))
                    c_webgl = fallback_preset["chromium_webgl"] if need_preset else str(env.get("chromium_webgl") or "")
                    c_screen = fallback_preset["chromium_screen"] if (need_preset or not env.get("chromium_screen")) else str(env.get("chromium_screen"))
                    c_winsize = fallback_preset["browser_window_size"] if (need_preset or not env.get("browser_window_size")) else str(env.get("browser_window_size"))
                    c_hc = int(fallback_preset["chromium_hardware_concurrency"]) if (need_preset or not env.get("chromium_hardware_concurrency")) else int(env.get("chromium_hardware_concurrency") or 0)
                    c_dm = int(fallback_preset["chromium_device_memory"]) if (need_preset or not env.get("chromium_device_memory")) else int(env.get("chromium_device_memory") or 0)
                    c_lang = str(env.get("browser_language") or fallback_preset["browser_language"])
                    c_tz = str(env.get("browser_timezone") or fallback_preset["browser_timezone"])
                    c_canvas = int(bool(env.get("chromium_canvas_noise", fp_mode == "isolated_persona")))
                    c_audio = int(bool(env.get("chromium_audio_noise", fp_mode == "isolated_persona")))

                c_webrtc = str(env.get("webrtc_policy") or "proxy")
                if c_webrtc not in ("standard", "proxy", "disabled"):
                    c_webrtc = "proxy"
                c_geo = str(env.get("geolocation") or "auto")
                if c_geo not in ("standard", "blocked", "auto", "custom"):
                    c_geo = "auto"

                raw_urls = env.get("startup_urls") if isinstance(env.get("startup_urls"), list) else []
                clean_urls = [str(u) for u in raw_urls if str(u).startswith(("http://", "https://"))][:10] or [cat["url"]]
                spage = str(env.get("startup_page") or "custom")
                if spage not in ("default", "dashboard", "blank", "restore", "custom"):
                    spage = "custom"
                tags = [str(t) for t in (env.get("tags") or [cat["label"], "跨机同步"]) if str(t).strip()][:12]

                if target_existing is not None:
                    pid = str(target_existing["id"])
                    claimed_existing_ids.add(pid)
                    udd = config.stored_profile_directory(pid, target_existing["user_data_dir"])
                    udd.mkdir(mode=0o700, parents=True, exist_ok=True)
                    final_name = str(target_existing["name"])
                    if req_name and req_name != final_name:
                        conflict = conn.execute(
                            "SELECT 1 FROM profiles WHERE LOWER(name)=LOWER(?) AND id!=?",
                            (req_name, pid),
                        ).fetchone()
                        if not conflict:
                            final_name = req_name

                    conn.execute(
                        """
                        UPDATE profiles SET
                          name = ?,
                          proxy_id = ?,
                          tags = CASE WHEN ? THEN ? ELSE tags END,
                          remark = CASE WHEN ? != '' THEN ? ELSE remark END,
                          chromium_version = ?,
                          chromium_platform = ?,
                          chromium_user_agent = ?,
                          chromium_webgl = ?,
                          chromium_screen = ?,
                          browser_window_size = ?,
                          browser_language = ?,
                          browser_timezone = ?,
                          locale_auto = ?,
                          local_fonts = ?,
                          media_capture = ?,
                          geolocation = ?,
                          geolocation_latitude = ?,
                          geolocation_longitude = ?,
                          geolocation_accuracy = ?,
                          webrtc_policy = ?,
                          hardware_reporting = ?,
                          canvas_readback = ?,
                          webgl_debug_info = ?,
                          chromium_js_heap_mb = ?,
                          chromium_mute_audio = ?,
                          chromium_renderer_limit = ?,
                          chromium_hardware_concurrency = ?,
                          chromium_device_memory = ?,
                          chromium_canvas_noise = ?,
                          chromium_audio_noise = ?,
                          startup_page = ?,
                          startup_urls = ?,
                          block_images = ?,
                          headless = ?,
                          social_platform = ?,
                          updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            final_name,
                            eff_proxy_id,
                            1 if "tags" in env else 0,
                            json.dumps(tags, ensure_ascii=False),
                            str(env.get("remark") or ""),
                            str(env.get("remark") or "")[:400],
                            str(env.get("chromium_version") or target_existing["chromium_version"] or ""),
                            c_plat,
                            c_ua,
                            c_webgl,
                            c_screen,
                            c_winsize,
                            c_lang,
                            c_tz,
                            1 if bool(env.get("locale_auto", True)) else 0,
                            str(env.get("local_fonts") if env.get("local_fonts") in ("standard", "restricted") else (target_existing["local_fonts"] or "standard")),
                            str(env.get("media_capture") if env.get("media_capture") in ("standard", "blocked") else (target_existing["media_capture"] or "standard")),
                            c_geo,
                            env.get("geolocation_latitude"),
                            env.get("geolocation_longitude"),
                            float(env.get("geolocation_accuracy") or 0),
                            c_webrtc,
                            str(env.get("hardware_reporting") if env.get("hardware_reporting") in ("standard", "limited") else (target_existing["hardware_reporting"] or "standard")),
                            str(env.get("canvas_readback") if env.get("canvas_readback") in ("standard", "blocked") else (target_existing["canvas_readback"] or "standard")),
                            str(env.get("webgl_debug_info") if env.get("webgl_debug_info") in ("standard", "blocked") else (target_existing["webgl_debug_info"] or "standard")),
                            int(env.get("chromium_js_heap_mb") or 0),
                            1 if bool(env.get("chromium_mute_audio", False)) else 0,
                            int(env.get("chromium_renderer_limit") or 0),
                            c_hc,
                            c_dm,
                            c_canvas,
                            c_audio,
                            spage,
                            json.dumps(clean_urls, ensure_ascii=False),
                            1 if bool(env.get("block_images", False)) else 0,
                            1 if bool(env.get("headless", False)) else 0,
                            plat_key,
                            ts,
                            pid,
                        ),
                    )
                    action_kind = "updated"
                    updated_cnt += 1
                else:
                    base_name = req_name or cat["label"]
                    final_name = db.available_profile_name(conn, base_name)
                    pid = f"pf_{os.urandom(6).hex()}"
                    claimed_existing_ids.add(pid)
                    udd = config.PROFILES_DIR / pid
                    udd.mkdir(mode=0o700, parents=True, exist_ok=True)
                    next_ord = int(conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM profiles").fetchone()[0])

                    conn.execute(
                        """
                        INSERT INTO profiles (
                          id, name, group_id, proxy_id, tags, remark, os, engine,
                          chromium_version, chromium_platform, chromium_user_agent, chromium_webgl,
                          chromium_screen, browser_window_size,
                          browser_language, browser_timezone, locale_auto,
                          local_fonts, media_capture, geolocation, geolocation_latitude, geolocation_longitude, geolocation_accuracy,
                          webrtc_policy, hardware_reporting, canvas_readback, webgl_debug_info,
                          chromium_js_heap_mb, chromium_mute_audio, chromium_renderer_limit,
                          chromium_hardware_concurrency, chromium_device_memory,
                          chromium_canvas_noise, chromium_audio_noise,
                          startup_page, startup_urls, block_images, headless,
                          social_platform, sort_order, user_data_dir, status, created_at, updated_at
                        ) VALUES (
                          ?, ?, ?, ?, ?, ?, 'native', 'chromium',
                          ?, ?, ?, ?,
                          ?, ?,
                          ?, ?, ?,
                          ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?,
                          ?, ?, ?,
                          ?, ?,
                          ?, ?,
                          ?, ?, ?, ?,
                          ?, ?, ?, 'ready', ?, ?
                        )
                        """,
                        (
                            pid,
                            final_name,
                            gid,
                            eff_proxy_id,
                            json.dumps(tags, ensure_ascii=False),
                            str(env.get("remark") or f"{cat['label']} 跨机导入防封环境")[:400],
                            str(env.get("chromium_version") or ""),
                            c_plat,
                            c_ua,
                            c_webgl,
                            c_screen,
                            c_winsize,
                            c_lang,
                            c_tz,
                            1 if bool(env.get("locale_auto", True)) else 0,
                            str(env.get("local_fonts") if env.get("local_fonts") in ("standard", "restricted") else "standard"),
                            str(env.get("media_capture") if env.get("media_capture") in ("standard", "blocked") else "standard"),
                            c_geo,
                            env.get("geolocation_latitude"),
                            env.get("geolocation_longitude"),
                            float(env.get("geolocation_accuracy") or 0),
                            c_webrtc,
                            str(env.get("hardware_reporting") if env.get("hardware_reporting") in ("standard", "limited") else "standard"),
                            str(env.get("canvas_readback") if env.get("canvas_readback") in ("standard", "blocked") else "standard"),
                            str(env.get("webgl_debug_info") if env.get("webgl_debug_info") in ("standard", "blocked") else "standard"),
                            int(env.get("chromium_js_heap_mb") or 0),
                            1 if bool(env.get("chromium_mute_audio", False)) else 0,
                            int(env.get("chromium_renderer_limit") or 0),
                            c_hc,
                            c_dm,
                            c_canvas,
                            c_audio,
                            spage,
                            json.dumps(clean_urls, ensure_ascii=False),
                            1 if bool(env.get("block_images", False)) else 0,
                            1 if bool(env.get("headless", False)) else 0,
                            plat_key,
                            next_ord,
                            str(udd),
                            ts,
                            ts,
                        ),
                    )
                    action_kind = "created"
                    created_cnt += 1

                cur_mod = conn.execute("SELECT module FROM profile_modules WHERE profile_id=?", (pid,)).fetchone()
                merged_mod = db.format_profile_modules(
                    [*db.parse_profile_modules(cur_mod["module"] if cur_mod else ""), "ai_web"]
                )
                conn.execute(
                    "INSERT INTO profile_modules(profile_id, module) VALUES (?, ?) "
                    "ON CONFLICT(profile_id) DO UPDATE SET module=excluded.module",
                    (pid, merged_mod),
                )

                ip_lock = 1 if bool(guard_in.get("ip_lock", False)) else 0
                locked_ip = str(guard_in.get("locked_exit_ip") or (px_exit_ip if ip_lock else "")).strip()
                hw_label = (
                    fallback_preset["template_label"]
                    if need_preset
                    else str(guard_in.get("hardware_label") or c_webgl.split("|")[0] or fallback_preset["template_label"])
                )
                conn.execute(
                    """
                    INSERT INTO ai_web_guards (profile_id, platform, fp_mode, ip_lock, locked_exit_ip, hardware_label, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(profile_id) DO UPDATE SET
                      platform = excluded.platform,
                      fp_mode = excluded.fp_mode,
                      ip_lock = excluded.ip_lock,
                      locked_exit_ip = excluded.locked_exit_ip,
                      hardware_label = excluded.hardware_label,
                      updated_at = excluded.updated_at
                    """,
                    (pid, plat_key, fp_mode, ip_lock, locked_ip, hw_label, ts),
                )

            # 4. Restore cookies if bundled
            applied_ck = 0
            raw_cookies = env.get("cookies")
            if raw_cookies:
                ck_items, _ = cookie_store.parse_payload(raw_cookies)
                clean_ck = [
                    c
                    for c in ck_items
                    if not (c.get("partitionKey") or c.get("isPartitionedAttributeSet") or c.get("originAttributes"))
                ]
                if clean_ck:
                    ck_res = cookie_store.write_cookies(udd, clean_ck, mode="replace", engine="chromium")
                    applied_ck = int(ck_res.get("applied") or 0)
                    total_cookies += applied_ck

            result_items.append(
                {
                    "profile_id": pid,
                    "name": final_name,
                    "platform": plat_key,
                    "action": action_kind,
                    "has_proxy": bool(eff_proxy_id),
                    "cookies_applied": applied_ck,
                }
            )
        except Exception as exc:  # noqa: BLE001
            skipped.append({"index": idx, "name": str(env.get("name") or f"#{idx}"), "reason": str(exc)})

    if not result_items and skipped:
        raise ValueError(f"导入失败：{skipped[0]['reason']}")

    db.log("ai_web.import", None, {"created": created_cnt, "updated": updated_cnt, "cookies": total_cookies})
    return {
        "created": created_cnt,
        "updated": updated_cnt,
        "total": len(result_items),
        "cookies_restored": total_cookies,
        "items": result_items,
        "skipped": skipped,
    }
