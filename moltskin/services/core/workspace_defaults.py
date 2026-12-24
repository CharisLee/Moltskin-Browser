"""Default multi-platform workspace bootstrapper for desktop installations."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
from typing import Any
import uuid

from . import agent as side_agent
from . import chromium_presets, config, db, geoip, proxy_checker, proxy_parser
from .secret_store import encrypt

DEFAULT_GROUPS: tuple[str, ...] = (
    "海外社媒矩阵",
    "内容创作者",
    "跨境品牌店铺",
)

DEFAULT_BOOKMARKS: tuple[dict[str, str], ...] = (
    {"title": "TikTok Studio", "url": "https://www.tiktok.com/tiktokstudio", "folder": "社媒创作台"},
    {"title": "X Compose", "url": "https://x.com/compose/post", "folder": "社媒创作台"},
    {"title": "YouTube Studio", "url": "https://studio.youtube.com/", "folder": "社媒创作台"},
    {"title": "IPinfo 出口检测", "url": "https://ipinfo.io/json", "folder": "环境自检"},
)

DEFAULT_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "name": "TikTok 美区种草主号",
        "group": "海外社媒矩阵",
        "region": "us",
        "platform": "tiktok",
        "username": "@glow_studio_us",
        "has_password": True,
        "tags": ["美区原生", "AI托管"],
        "startup_url": "https://www.tiktok.com/explore",
        "warmed": False,
        "persona": "北美桌面美学与效率好物种草博主 (@glow_studio_us)。文案简短自然、口语化美式英文，首句直给痛点或爽点，结尾带 #desksetup #creatorworkflow，严禁硬广腔。",
        "facts": [{"key": "主力时段", "value": "美东 19:00–22:00"}, {"key": "核心垂类", "value": "Desk Setup / Creator Gear"}],
    },
    {
        "name": "X 极客开发者官号",
        "group": "海外社媒矩阵",
        "region": "us",
        "platform": "x",
        "username": "@moltskin_dev",
        "has_password": True,
        "tags": ["美区原生", "AI托管"],
        "startup_url": "https://x.com/explore",
        "warmed": False,
        "persona": "开源底层基础设施与浏览器安全团队官号 (@moltskin_dev)。行文克制硬核、多用真实工程指标与架构对比，英文推文控制在 220 字符内，不滥用表情符号。",
        "facts": [{"key": "目标受众", "value": "海外基础设施与全栈开发者"}, {"key": "推文格式", "value": "简短结论 + 工程指标"}],
    },
    {
        "name": "Instagram 视觉穿搭号",
        "group": "内容创作者",
        "region": "us",
        "platform": "instagram",
        "username": "@aura.lookbook",
        "has_password": True,
        "tags": ["美区原生", "种草"],
        "startup_url": "https://www.instagram.com/",
        "warmed": False,
        "persona": "极简自然光穿搭与工作室陈列号 (@aura.lookbook)。审美干净克制，偏爱暖色调与亚麻金属质感词，结尾带 #minimalstyle #lookbook。",
        "facts": [{"key": "版式偏好", "value": "4:5 多图轮播 Carousel"}, {"key": "视觉基调", "value": "自然晨光、克制留白"}],
    },
    {
        "name": "YouTube 科技评测频道",
        "group": "内容创作者",
        "region": "sg",
        "platform": "youtube",
        "username": "@PixelForgeLab",
        "has_password": True,
        "tags": ["亚太原生", "长视频"],
        "startup_url": "https://www.youtube.com/",
        "warmed": False,
        "persona": "4K 桌面硬件与生产力工具深度评测频道 (@PixelForgeLab)。标题强调实测帧率与长测结论，描述结构清晰（章节时间戳 + 核心配置清单）。",
        "facts": [{"key": "发布规格", "value": "4K 60fps HDR"}, {"key": "受众地区", "value": "新加坡及亚太英语科技受众"}],
    },
    {
        "name": "Reddit 极客社区号",
        "group": "海外社媒矩阵",
        "region": "us",
        "platform": "reddit",
        "username": "u/quant_builder",
        "has_password": True,
        "tags": ["美区原生", "社区"],
        "startup_url": "https://www.reddit.com/",
        "warmed": False,
        "persona": "r/selfhosted 与 r/LocalLLaMA 资深开发者 (u/quant_builder)。回复真诚务实、先给复现数据与代码思路，绝不发硬广链接。",
        "facts": [{"key": "常驻版块", "value": "r/selfhosted, r/LocalLLaMA"}, {"key": "运营红线", "value": "禁止直接贴推广短链"}],
    },
    {
        "name": "Discord 开发者社群",
        "group": "海外社媒矩阵",
        "region": "sg",
        "platform": "discord",
        "username": "moltskin_mod",
        "has_password": True,
        "tags": ["亚太", "社群"],
        "startup_url": "https://discord.com/login",
        "warmed": False,
        "persona": "开发者社区值班管理员 (moltskin_mod)。负责版本更新公告、问题归档与新手引导，语气友好简洁。",
        "facts": [{"key": "主要频道", "value": "#announcements, #bug-reports"}],
    },
    {
        "name": "Amazon 北美旗舰店",
        "group": "跨境品牌店铺",
        "region": "us",
        "platform": "amazon",
        "username": "prime_gear_us",
        "has_password": True,
        "tags": ["主力店", "独享IP"],
        "startup_url": "https://www.amazon.com/",
        "warmed": True,
        "persona": "北美桌面人体工学与拓展坞品牌旗舰店 (prime_gear_us)。严格遵守店铺防关联合规操作，修改 Listing 价格或库存前必须人工二次核验。",
        "facts": [{"key": "所属站点", "value": "Amazon US 北美站"}, {"key": "风控等级", "value": "最高（固定静态 ISP 独享出口）"}],
    },
    {
        "name": "Telegram 频道运营号",
        "group": "海外社媒矩阵",
        "region": "sg",
        "platform": "telegram",
        "username": "@nova_alpha",
        "has_password": False,
        "tags": ["亚太", "播报"],
        "startup_url": "https://web.telegram.org/",
        "warmed": False,
        "persona": "AI 工具与跨境效率日报频道 (@nova_alpha)。每日精选 3 条高价值动态，采用紧凑要点排版。",
        "facts": [{"key": "推送频率", "value": "每日早晚各 1 次简报"}],
    },
)


def _iso_at(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _upsert_and_probe_proxy(
    raw_text: str,
    *,
    display_name: str = "",
    probe_live: bool = True,
) -> dict[str, Any] | None:
    clean = (raw_text or "").strip()
    if not clean:
        return None
    parsed = proxy_parser.parse_proxy_text(clean)
    enc_pw = encrypt(parsed["password"]) if parsed.get("password") else None
    probe: dict[str, Any] = {"status": "unchecked"}
    if probe_live:
        probe = proxy_checker.check_proxy(
            parsed["protocol"],
            parsed["host"],
            parsed["port"],
            parsed["username"],
            enc_pw,
            channel=parsed.get("channel") or "ipinfo",
        )
    ts = db.now()
    final_name = display_name or parsed.get("name") or f"{parsed['host']}:{parsed['port']}"
    with db.session() as conn:
        existing = conn.execute(
            "SELECT id FROM proxies WHERE protocol=? AND LOWER(host)=? AND port=? AND COALESCE(username,'')=?",
            (parsed["protocol"], parsed["host"].lower(), int(parsed["port"]), parsed.get("username") or ""),
        ).fetchone()
        if existing:
            px_id = existing["id"]
            conn.execute(
                """
                UPDATE proxies
                SET name=?, password=?, exit_ip=?, country=?, timezone=?, latitude=?, longitude=?,
                    latency_ms=?, status=?, last_checked_at=?, updated_at=?
                WHERE id=?
                """,
                (
                    final_name,
                    enc_pw,
                    probe.get("exit_ip") or parsed.get("sticky_ip_hint"),
                    probe.get("country"),
                    probe.get("timezone"),
                    probe.get("latitude"),
                    probe.get("longitude"),
                    probe.get("latency_ms"),
                    probe.get("status", "unchecked"),
                    ts if probe_live else None,
                    ts,
                    px_id,
                ),
            )
        else:
            px_id = f"px_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO proxies(
                    id, name, protocol, host, port, username, password,
                    exit_ip, country, timezone, latitude, longitude,
                    latency_ms, status, last_checked_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    px_id,
                    final_name,
                    parsed["protocol"],
                    parsed["host"],
                    int(parsed["port"]),
                    parsed.get("username"),
                    enc_pw,
                    probe.get("exit_ip") or parsed.get("sticky_ip_hint"),
                    probe.get("country"),
                    probe.get("timezone"),
                    probe.get("latitude"),
                    probe.get("longitude"),
                    probe.get("latency_ms"),
                    probe.get("status", "unchecked"),
                    ts if probe_live else None,
                    ts,
                    ts,
                ),
            )
        row = conn.execute("SELECT * FROM proxies WHERE id=?", (px_id,)).fetchone()
    return dict(row) if row else None


def provision_workspace(
    *,
    us_proxy_text: str = "",
    sg_proxy_text: str = "",
    replace_existing: bool = False,
    probe_live: bool = True,
) -> dict[str, Any]:
    """Seed the 8-profile multi-platform matrix, groups, bookmarks, and per-window Personas."""
    config.ensure_dirs()
    db.init_db()

    if not replace_existing:
        with db.session() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM profiles").fetchone()["n"]
        if count > 0:
            return {"seeded": False, "reason": "profiles_exist", "profiles_count": count}

    if replace_existing:
        with db.session() as conn:
            old_rows = conn.execute("SELECT id, user_data_dir FROM profiles").fetchall()
            conn.execute("DELETE FROM profile_extensions")
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM agent_window_memories")
            conn.execute("DELETE FROM profiles")
            conn.execute("DELETE FROM groups")
            conn.execute("DELETE FROM bookmarks")
        for r in old_rows:
            try:
                pdir = config.stored_profile_directory(r["id"], r["user_data_dir"])
                shutil.rmtree(pdir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass

    us_px = _upsert_and_probe_proxy(
        us_proxy_text or os.environ.get("MOLTSKIN_DEFAULT_PROXY_US", ""),
        display_name="美国静态 ISP · 48.45.79.140",
        probe_live=probe_live,
    )
    sg_px = _upsert_and_probe_proxy(
        sg_proxy_text or os.environ.get("MOLTSKIN_DEFAULT_PROXY_SG", ""),
        display_name="新加坡静态 ISP · 144.225.200.9",
        probe_live=probe_live,
    )

    base_dt = datetime.now(timezone.utc) - timedelta(minutes=10)
    group_ids: dict[str, str] = {}
    created_ids: list[str] = []

    with db.session() as conn:
        for idx, gname in enumerate(DEFAULT_GROUPS, start=1):
            gid = f"grp_{uuid.uuid4().hex[:12]}"
            gts = _iso_at(base_dt + timedelta(seconds=idx))
            conn.execute(
                "INSERT INTO groups(id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (gid, gname, gts, gts),
            )
            group_ids[gname] = gid

        for b_idx, bm in enumerate(DEFAULT_BOOKMARKS, start=1):
            conn.execute(
                "INSERT INTO bookmarks(id, title, url, folder, group_id, sort_order, created_at) VALUES (?, ?, ?, ?, NULL, ?, ?)",
                (f"bm_{uuid.uuid4().hex[:12]}", bm["title"], bm["url"], bm["folder"], b_idx, _iso_at(base_dt)),
            )

        used_hw = chromium_presets.load_existing_hardware_signatures(conn)
        for idx, spec in enumerate(DEFAULT_PROFILES, start=1):
            pid = f"pf_{idx:02d}{uuid.uuid4().hex[:10]}"
            user_data_dir = config.PROFILES_DIR / pid
            user_data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            preset = chromium_presets.generate_chromium_preset(
                "auto",
                seed=20260900 + idx,
                exclude_signatures=used_hw or None,
            )
            if sig := preset.get("hardware_signature"):
                used_hw[sig] = used_hw.get(sig, 0) + 1

            px = us_px if spec["region"] == "us" else sg_px
            proxy_id = px["id"] if px else None
            tz_val = (px.get("timezone") if px else "") or (
                "America/New_York" if spec["region"] == "us" else "Asia/Singapore"
            )
            lang_val = (
                geoip.locale_for_country(px.get("country")) if px and px.get("country") else ""
            ) or ("en-US" if spec["region"] == "us" else "en-GB")
            webrtc_val = "proxy" if proxy_id else "standard"
            geo_val = "auto" if proxy_id else "standard"

            pts = _iso_at(base_dt + timedelta(seconds=20 + idx * 2))
            enc_pwd = encrypt(f"Molt#{idx:02d}Studio!2026") if spec.get("has_password") else ""
            warmed_ts = pts if spec.get("warmed") else None

            conn.execute(
                """
                INSERT INTO profiles(
                    id, name, group_id, proxy_id, tags, remark, os, fingerprint,
                    user_data_dir, headless, status, created_at, updated_at,
                    engine, chromium_version, local_fonts, media_capture,
                    geolocation, geolocation_latitude, geolocation_longitude, geolocation_accuracy,
                    webrtc_policy, startup_page, startup_urls, block_images,
                    chromium_js_heap_mb, chromium_mute_audio, chromium_renderer_limit,
                    chromium_hardware_concurrency, chromium_device_memory,
                    browser_language, browser_timezone, browser_window_size,
                    chromium_screen, chromium_platform, chromium_webgl,
                    chromium_canvas_noise, chromium_audio_noise, chromium_user_agent,
                    preview_platform, preview_platform_version, preview_architecture,
                    canvas_readback, webgl_debug_info, hardware_reporting,
                    social_platform, account_username, account_password,
                    cookie_robot_warmed_at
                ) VALUES (
                    ?, ?, ?, ?, ?, '', 'native', '{}',
                    ?, 0, 'ready', ?, ?,
                    'chromium', '', 'restricted', 'standard',
                    ?, NULL, NULL, 0,
                    ?, 'custom', ?, 0,
                    0, 1, 0,
                    ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    '', '', '',
                    'standard', 'standard', 'standard',
                    ?, ?, ?,
                    ?
                )
                """,
                (
                    pid,
                    spec["name"],
                    group_ids.get(spec["group"]),
                    proxy_id,
                    json.dumps(spec["tags"], ensure_ascii=False),
                    str(user_data_dir),
                    pts,
                    pts,
                    geo_val,
                    webrtc_val,
                    json.dumps([spec["startup_url"]], ensure_ascii=False),
                    preset["chromium_hardware_concurrency"],
                    preset["chromium_device_memory"],
                    lang_val,
                    tz_val,
                    preset["browser_window_size"],
                    preset["chromium_screen"],
                    preset["chromium_platform"],
                    preset["chromium_webgl"],
                    int(preset["chromium_canvas_noise"]),
                    int(preset["chromium_audio_noise"]),
                    preset["chromium_user_agent"],
                    spec["platform"],
                    spec["username"],
                    enc_pwd or "",
                    warmed_ts,
                ),
            )
            created_ids.append(pid)

    for pid, spec in zip(created_ids, DEFAULT_PROFILES):
        side_agent.upsert_window_memory(
            pid,
            persona=spec["persona"],
            facts=list(spec.get("facts") or []),
        )

    return {
        "seeded": True,
        "profile_ids": created_ids,
        "us_proxy": {k: us_px.get(k) for k in ("id", "exit_ip", "country", "status", "latency_ms")} if us_px else None,
        "sg_proxy": {k: sg_px.get(k) for k in ("id", "exit_ip", "country", "status", "latency_ms")} if sg_px else None,
    }


def ensure_default_workspace() -> None:
    """Populate starter profiles on a brand-new desktop installation when opted in."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        provision_workspace(replace_existing=False, probe_live=False)
    except Exception:  # noqa: BLE001
        pass
