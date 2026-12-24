"""Upper-Layer Cross-Border E-Commerce Multi-Store Operations Suite (`domain='ecommerce'`).

Four core seller modules:
1. Store Anti-Association Iron Gate & Read-Only Patrol (`ecommerce_stores`):
   - Pre-flight launch blocker (`STORE_GUARD_NO_PROXY`, `STORE_GUARD_IP_DRIFT`, `STORE_GUARD_IP_CONFLICT`).
   - WebRTC & timezone/region alignment hygiene checks + daily orders, GMV, pending payout & ACOS tracking.
2. Core Listing Anti-Hijack & Competitor Intelligence (`ecommerce_listing_monitors`):
   - Tracks BuyBox price, co-seller count, BSR & rating via non-store buyer scout windows.
   - Generates Cease & Desist hijack warning letters + 1-click dispatches review pain-point jobs to Scraper Hub.
3. Unit Economics, FBA/Affiliate Commission & Break-Even ROAS Calculator (`ecommerce_profit_models`):
   - Multi-platform fee presets (Amazon FBA, TikTok Shop, Shopify, Temu, Shopee, Walmart), live FX conversion,
     net margin, ROI, break-even price, and break-even ad ROAS + persistent SKU evaluation table.
4. VOC Compliant After-Sales SLA & Creator Sample Seeding (`ecommerce_voc_tickets`, `ecommerce_affiliate_seeds`):
   - 24h buyer message SLA & 1–3★ negative review queue with ToS-compliant resolution templates (strictly blocking
     prohibited review-manipulation phrases).
   - TikTok Shop / DTC affiliate sample tracking from outreach -> shipped -> delivered -> posted -> GMV conversion.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from typing import Any

from .. import bookmarks_warmup, cdp, chromium_presets, config, db, memory_governor, proxy_checker, proxy_parser, secret_store


from .constants import (
    ECOM_GROUP_ID,
    ECOM_GROUP_NAME,
    get_seller_bookmarks,
    _ensure_store_columns,
    _ECOM_SLUG_BY_PLATFORM,
    _ECOM_URL_BY_PLATFORM,
    _REGION_LOCALE_DEFAULTS,
    _new_id,
    _normalize_ecom_platform,
)
from .store_guard import _compute_store_health_status, audit_store_isolation, ensure_discovered_stores, run_store_preflight

def _hydrate_store_row(row: Any) -> dict[str, Any]:
    d = dict(row)
    d["guard_notes"] = json.loads(d.get("guard_notes") or "[]")
    d["store_guard_enabled"] = bool(d.get("store_guard_enabled", 0))
    d["preflight_gate"] = bool(d.get("preflight_gate", 1))
    d["account_role"] = "master" if str(d.get("account_role") or "sub") == "master" else "sub"
    try:
        lp = json.loads(d.get("last_preflight") or "{}")
        d["last_preflight"] = lp if isinstance(lp, dict) else {}
    except Exception:  # noqa: BLE001
        d["last_preflight"] = {}
    d["hibernated"] = bool(d.get("hibernated_at"))
    d["pinned_resident"] = bool(d.get("pinned_resident", 0))
    d["pending_payout"] = float(d.get("pending_payout") or 0.0)
    d["return_rate"] = float(d.get("return_rate") or 0.0)
    d["acos"] = float(d.get("acos") or 0.0)
    return d


def _create_new_store_profile(conn: sqlite3.Connection, payload: dict[str, Any]) -> str:
    raw_plat = _normalize_ecom_platform(
        payload.get("platform") or "Amazon",
        str(payload.get("store_name") or ""),
        str(payload.get("seller_url") or ""),
    )
    plat_slug = _ECOM_SLUG_BY_PLATFORM.get(raw_plat.lower(), "amazon")
    default_url = _ECOM_URL_BY_PLATFORM.get(raw_plat.lower(), "https://sellercentral.amazon.com/")
    seller_url = str(payload.get("seller_url") or "").strip() or default_url
    proxy_id = str(payload.get("proxy_id") or "").strip() or None

    px_country = ""
    px_timezone = ""
    px_exit_ip = ""
    if proxy_id:
        px_row = conn.execute("SELECT country, timezone, exit_ip FROM proxies WHERE id=?", (proxy_id,)).fetchone()
        if px_row is not None:
            px_country = str(px_row["country"] or "").strip().upper()
            px_timezone = str(px_row["timezone"] or "").strip()
            px_exit_ip = str(px_row["exit_ip"] or "").strip()

    region = str(payload.get("region") or px_country or "US").strip().upper() or "US"
    existing_hw = chromium_presets.load_existing_hardware_signatures(conn)
    preset = chromium_presets.generate_chromium_preset(
        "auto",
        proxy_country=px_country or ("GB" if region == "UK" else region),
        proxy_timezone=px_timezone,
        exclude_signatures=existing_hw or None,
    )
    def_lang, def_tz = _REGION_LOCALE_DEFAULTS.get(region, ("en-US", "America/New_York"))
    lang = str(preset.get("browser_language") or def_lang)
    tz = str(preset.get("browser_timezone") or def_tz)
    if not px_country and lang.lower().startswith("zh"):
        lang, tz = def_lang, def_tz

    ts = db.now()
    grp = conn.execute("SELECT id FROM groups WHERE id=? OR name=?", (ECOM_GROUP_ID, ECOM_GROUP_NAME)).fetchone()
    if grp is None:
        conn.execute(
            "INSERT OR IGNORE INTO groups(id, name, parent_id, sort_order, created_at, updated_at) VALUES (?, ?, NULL, 24, ?, ?)",
            (ECOM_GROUP_ID, ECOM_GROUP_NAME, ts, ts),
        )
        grp = conn.execute("SELECT id FROM groups WHERE id=? OR name=?", (ECOM_GROUP_ID, ECOM_GROUP_NAME)).fetchone()
    gid = str(grp["id"]) if grp else None

    req_name = str(payload.get("store_name") or "").strip()
    prof_name = db.available_profile_name(conn, req_name if req_name else f"{raw_plat} · {region} 店")
    pid = f"pf_{os.urandom(6).hex()}"
    udd = config.PROFILES_DIR / pid
    udd.mkdir(mode=0o700, parents=True, exist_ok=True)
    guard_on = 1 if payload.get("store_guard_enabled", True) else 0
    bound_ip = (str(payload.get("bound_exit_ip") or px_exit_ip).strip()) if guard_on else ""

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
          store_guard_enabled, bound_exit_ip,
          user_data_dir, status, created_at, updated_at
        ) VALUES (
          ?, ?, ?, ?, ?, '', 'native', 'chromium',
          ?, ?, ?,
          ?, ?,
          ?, ?, 1,
          'auto', 'proxy',
          ?, ?,
          1, 1,
          'custom', ?, ?,
          ?, ?,
          ?, 'ready', ?, ?
        )
        """,
        (
            pid,
            prof_name,
            gid,
            proxy_id,
            json.dumps([raw_plat, f"{region}站", "防关联"], ensure_ascii=False),
            preset["chromium_platform"],
            preset["chromium_user_agent"],
            preset["chromium_webgl"],
            preset["chromium_screen"],
            preset["browser_window_size"],
            lang,
            tz,
            preset["chromium_hardware_concurrency"],
            preset["chromium_device_memory"],
            json.dumps([seller_url], ensure_ascii=False),
            plat_slug,
            guard_on,
            bound_ip,
            str(udd),
            ts,
            ts,
        ),
    )
    return pid


def upsert_store(payload: dict[str, Any]) -> dict[str, Any]:
    profile_id = str(payload.get("profile_id") or "").strip()

    with db.session() as conn:
        _ensure_store_columns(conn)
        if not profile_id:
            profile_id = _create_new_store_profile(conn, payload)
            if "store_guard_enabled" not in payload:
                payload = {**payload, "store_guard_enabled": True}
        elif payload.get("proxy_id"):
            conn.execute(
                "UPDATE profiles SET proxy_id=?, updated_at=? WHERE id=?",
                (str(payload["proxy_id"]).strip(), db.now(), profile_id),
            )

        prof = conn.execute(
            "SELECT p.*, px.country AS proxy_country, px.exit_ip FROM profiles p "
            "LEFT JOIN proxies px ON px.id = p.proxy_id WHERE p.id=?",
            (profile_id,),
        ).fetchone()
        if prof is None:
            raise KeyError("所选浏览器窗口不存在")

        existing = conn.execute("SELECT * FROM ecommerce_stores WHERE profile_id=?", (profile_id,)).fetchone()
        conn.execute("DELETE FROM logs WHERE action='ecommerce.store_dismiss' AND target_id=?", (profile_id,))
        store_name = str(payload.get("store_name") or (existing["store_name"] if existing else prof["name"])).strip()
        platform = _normalize_ecom_platform(
            payload.get("platform") or (existing["platform"] if existing else prof["social_platform"]),
            store_name,
        )
        default_seller_url = _ECOM_URL_BY_PLATFORM.get(platform.lower(), "https://sellercentral.amazon.com/")
        seller_url = str(
            payload.get("seller_url") if "seller_url" in payload else (existing["seller_url"] if existing else "")
        ).strip() or default_seller_url
        region = str(
            payload.get("region") or (existing["region"] if existing else (prof["proxy_country"] or "US"))
        ).strip().upper()
        preflight_gate = (
            (1 if payload.get("preflight_gate") else 0)
            if "preflight_gate" in payload
            else (int(existing["preflight_gate"]) if (existing and "preflight_gate" in existing.keys()) else 1)
        )
        raw_role = str(
            payload.get("account_role")
            if "account_role" in payload
            else (existing["account_role"] if (existing and "account_role" in existing.keys()) else "sub")
        ).strip().lower()
        account_role = "master" if raw_role == "master" else "sub"

        score = float(
            payload["account_health_score"]
            if payload.get("account_health_score") is not None
            else (existing["account_health_score"] if existing else 98.0)
        )
        orders_today = max(
            0,
            int(payload["orders_today"]) if payload.get("orders_today") is not None else (existing["orders_today"] if existing else 0),
        )
        gmv_today = max(
            0.0,
            float(payload["gmv_today"]) if payload.get("gmv_today") is not None else (existing["gmv_today"] if existing else 0.0),
        )
        pending_payout = max(
            0.0,
            float(payload["pending_payout"]) if payload.get("pending_payout") is not None else (existing["pending_payout"] if existing else 0.0),
        )
        return_rate = max(
            0.0,
            float(payload["return_rate"]) if payload.get("return_rate") is not None else (existing["return_rate"] if existing else 0.0),
        )
        acos = max(
            0.0,
            float(payload["acos"]) if payload.get("acos") is not None else (existing["acos"] if existing else 0.0),
        )
        unshipped = max(
            0,
            int(payload["unshipped_urgent"]) if payload.get("unshipped_urgent") is not None else (existing["unshipped_urgent"] if existing else 0),
        )
        low_stock = max(
            0,
            int(payload["low_stock_skus"]) if payload.get("low_stock_skus") is not None else (existing["low_stock_skus"] if existing else 0),
        )
        neg_rev = max(
            0,
            int(payload["negative_reviews_7d"]) if payload.get("negative_reviews_7d") is not None else (existing["negative_reviews_7d"] if existing else 0),
        )
        tickets = max(
            0,
            int(payload["unread_tickets"]) if payload.get("unread_tickets") is not None else (existing["unread_tickets"] if existing else 0),
        )

        if "store_guard_enabled" in payload:
            guard_on = 1 if payload.get("store_guard_enabled") else 0
            bound_ip = (
                str(payload.get("bound_exit_ip") if payload.get("bound_exit_ip") is not None else (prof["exit_ip"] or "")).strip()
                if guard_on
                else ""
            )
            conn.execute(
                "UPDATE profiles SET store_guard_enabled=?, bound_exit_ip=?, updated_at=? WHERE id=?",
                (guard_on, bound_ip, db.now(), profile_id),
            )
            prof = conn.execute(
                "SELECT p.*, px.country AS proxy_country, px.exit_ip FROM profiles p "
                "LEFT JOIN proxies px ON px.id = p.proxy_id WHERE p.id=?",
                (profile_id,),
            ).fetchone()

        _code, _msg, notes = audit_store_isolation(conn, prof)
        has_conflict = any("冲突" in n or "未绑定" in n or "漂移" in n for n in notes)
        health_status = _compute_store_health_status(
            has_ip_conflict=has_conflict,
            score=score,
            unshipped_urgent=unshipped,
            unread_tickets=tickets,
            low_stock_skus=low_stock,
            negative_reviews_7d=neg_rev,
        )

        now_iso = db.now()
        if existing:
            conn.execute(
                """
                UPDATE ecommerce_stores
                   SET platform=?, store_name=?, seller_url=?, region=?,
                       preflight_gate=?, account_role=?,
                       account_health_score=?, health_status=?, orders_today=?, gmv_today=?,
                       pending_payout=?, return_rate=?, acos=?,
                       unshipped_urgent=?, low_stock_skus=?, negative_reviews_7d=?, unread_tickets=?,
                       guard_notes=?, last_patrol_at=COALESCE(last_patrol_at, ?), updated_at=?
                 WHERE profile_id=?
                """,
                (
                    platform, store_name, seller_url, region,
                    preflight_gate, account_role,
                    score, health_status, orders_today, gmv_today,
                    pending_payout, return_rate, acos,
                    unshipped, low_stock, neg_rev, tickets,
                    json.dumps(notes, ensure_ascii=False), now_iso, now_iso, profile_id,
                ),
            )
        else:
            sid = _new_id("sto")
            conn.execute(
                """
                INSERT INTO ecommerce_stores (
                  id, profile_id, platform, store_name, seller_url, region,
                  preflight_gate, account_role,
                  account_health_score, health_status, orders_today, gmv_today,
                  pending_payout, return_rate, acos,
                  unshipped_urgent, low_stock_skus, negative_reviews_7d, unread_tickets,
                  guard_notes, last_patrol_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid, profile_id, platform, store_name, seller_url, region,
                    preflight_gate, account_role,
                    score, health_status, orders_today, gmv_today,
                    pending_payout, return_rate, acos,
                    unshipped, low_stock, neg_rev, tickets,
                    json.dumps(notes, ensure_ascii=False), now_iso, now_iso, now_iso,
                ),
            )
        try:
            pdir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
            bookmarks_warmup.sync_bookmarks_to_chromium_profile(pdir, get_seller_bookmarks(platform, seller_url))
        except Exception:  # noqa: BLE001
            pass
        row = conn.execute(
            """
            SELECT s.*, p.name AS profile_name, p.status AS profile_status,
                   p.store_guard_enabled, p.bound_exit_ip, p.hibernated_at, p.pinned_resident,
                   px.name AS proxy_name, px.exit_ip AS proxy_exit_ip, px.country AS proxy_country
              FROM ecommerce_stores s
              JOIN profiles p ON p.id = s.profile_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
             WHERE s.profile_id = ?
            """,
            (profile_id,),
        ).fetchone()
    return _hydrate_store_row(row)




def probe_candidate_proxy_for_ecommerce(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse & probe a pasted proxy string or existing proxy_id, checking store IP collisions."""
    proxy_id = str(payload.get("proxy_id") or "").strip()
    raw_text = str(payload.get("text") or "").strip()

    if proxy_id:
        with db.session() as conn:
            px_row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
        if px_row is None:
            raise KeyError("所选代理不存在")
        probe = proxy_checker.check_and_save(dict(px_row))
        parsed_meta = {
            "proxy_id": proxy_id,
            "name": px_row["name"],
            "protocol": px_row["protocol"],
            "host": px_row["host"],
            "port": int(px_row["port"]),
            "username": px_row["username"] or "",
        }
    elif raw_text:
        parsed = proxy_parser.parse_proxy_text(raw_text)
        enc_pw = secret_store.encrypt(parsed["password"]) if parsed.get("password") else None
        probe = proxy_checker.check_proxy(
            parsed["protocol"],
            parsed["host"],
            int(parsed["port"]),
            parsed.get("username"),
            enc_pw,
            channel=parsed.get("channel"),
        )
        parsed_meta = {
            "proxy_id": "",
            "name": parsed["name"],
            "protocol": parsed["protocol"],
            "host": parsed["host"],
            "port": int(parsed["port"]),
            "username": parsed.get("username") or "",
        }
    else:
        raise ValueError("请粘贴代理配置串或选择已有独享代理")

    exit_ip = str(probe.get("exit_ip") or "").strip()
    colliding_stores: list[dict[str, str]] = []
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT s.store_name, s.platform, s.region, p.bound_exit_ip,
                   px.host, px.port, px.exit_ip AS proxy_exit_ip
              FROM ecommerce_stores s
              JOIN profiles p ON p.id = s.profile_id
              LEFT JOIN proxies px ON px.id = p.proxy_id
            """
        ).fetchall()
        for r in rows:
            same_ip = bool(exit_ip and (exit_ip == str(r["proxy_exit_ip"] or "") or exit_ip == str(r["bound_exit_ip"] or "")))
            same_ep = bool(
                r["host"]
                and str(r["host"]).lower() == str(parsed_meta["host"]).lower()
                and int(r["port"] or 0) == int(parsed_meta["port"])
            )
            if same_ip or same_ep:
                colliding_stores.append({
                    "store_name": str(r["store_name"]),
                    "platform": str(r["platform"]),
                    "region": str(r["region"] or "US"),
                })

    return {
        "parsed": parsed_meta,
        "probe": probe,
        "colliding_stores": colliding_stores,
        "has_collision": len(colliding_stores) > 0,
    }


def bind_probed_proxy_to_store(profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Create (or reuse) a proxy, bind it to the target store window, lock Iron Gate, and run preflight."""
    proxy_id = str(payload.get("proxy_id") or "").strip()
    raw_text = str(payload.get("text") or "").strip()
    custom_name = str(payload.get("name") or "").strip()

    with db.session() as conn:
        prof = conn.execute("SELECT id, name, status FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("目标店铺窗口不存在")
        if prof["status"] == "running":
            raise ValueError("请先关闭该店铺浏览器窗口后再换绑独享代理")

        if not proxy_id:
            if not raw_text:
                raise ValueError("请先粘贴代理配置串或选择已有代理")
            parsed = proxy_parser.parse_proxy_text(raw_text)
            dup = conn.execute(
                "SELECT id FROM proxies WHERE protocol=? AND host=? AND port=? AND COALESCE(username,'')=?",
                (parsed["protocol"], parsed["host"], int(parsed["port"]), parsed.get("username") or ""),
            ).fetchone()
            if dup is not None:
                proxy_id = str(dup["id"])
            else:
                proxy_id = f"px_{os.urandom(6).hex()}"
                ts = db.now()
                enc_pw = secret_store.encrypt(parsed["password"]) if parsed.get("password") else None
                conn.execute(
                    """
                    INSERT INTO proxies (id, name, protocol, host, port, username, password, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'unchecked', ?, ?)
                    """,
                    (
                        proxy_id,
                        custom_name or parsed["name"],
                        parsed["protocol"],
                        parsed["host"],
                        int(parsed["port"]),
                        parsed.get("username"),
                        enc_pw,
                        ts,
                        ts,
                    ),
                )

        conn.execute(
            "UPDATE profiles SET proxy_id=?, store_guard_enabled=1, bound_exit_ip='', updated_at=? WHERE id=?",
            (proxy_id, db.now(), profile_id),
        )

    return run_store_preflight(profile_id, align_environment=True)


def delete_store(store_id: str) -> bool:
    pid = ""
    with db.session() as conn:
        row = conn.execute("SELECT profile_id FROM ecommerce_stores WHERE id=? OR profile_id=?", (store_id, store_id)).fetchone()
        if row is not None:
            pid = str(row["profile_id"] or "")
        deleted = conn.execute("DELETE FROM ecommerce_stores WHERE id=? OR profile_id=?", (store_id, store_id)).rowcount
        if deleted and pid:
            conn.execute(
                "UPDATE profiles SET store_guard_enabled=0, bound_exit_ip='', updated_at=? WHERE id=?",
                (db.now(), pid),
            )
    if deleted and pid:
        db.log("ecommerce.store_dismiss", pid, {"store_id": store_id})
    return bool(deleted)


def _extract_seller_metrics_from_text(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not text:
        return out
    m_orders = re.search(r"(?:Orders\s+today|今日订单|待发货订单)\s*[:：]?\s*(\d{1,6})", text, re.IGNORECASE)
    if m_orders:
        out["orders_today"] = int(m_orders.group(1))
    m_gmv = re.search(
        r"(?:Sales\s+today|Today's\s+sales|今日销售额|GMV)\s*[:：]?\s*(?:US\$|\$|€|£|¥)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if m_gmv:
        out["gmv_today"] = float(m_gmv.group(1).replace(",", ""))
    m_unshipped = re.search(r"(?:Unshipped|即将逾期|待发货)\s*[:：]?\s*(\d{1,5})", text, re.IGNORECASE)
    if m_unshipped:
        out["unshipped_urgent"] = int(m_unshipped.group(1))
    return out


def patrol_store(profile_id: str, *, auto_launch_slice: bool = False) -> dict[str, Any]:
    from .. import launcher

    ensure_discovered_stores()
    with db.session() as conn:
        prof = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if prof is None:
            raise KeyError("店铺环境不存在")
        store = conn.execute("SELECT * FROM ecommerce_stores WHERE profile_id=?", (profile_id,)).fetchone()
        sess = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
            (profile_id,),
        ).fetchone()
        code, block_msg, notes = audit_store_isolation(conn, prof)

    has_conflict = bool(code) or any("冲突" in n or "未绑定" in n or "漂移" in n for n in notes)
    extracted: dict[str, Any] = {}
    was_running = sess is not None
    launched_temp = False

    if not has_conflict and (was_running or auto_launch_slice):
        try:
            with memory_governor.WindowLease(profile_id, "ecom_patrol") as lease:
                with db.session() as conn:
                    was_running = conn.execute(
                        "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running') LIMIT 1",
                        (profile_id,),
                    ).fetchone() is not None
                if not was_running and auto_launch_slice:
                    memory_governor.ensure_capacity_for_launch(profile_id, force_evict_idle=True)
                    launcher.launch(profile_id, actor="ecom_patrol", background=True)
                    launched_temp = True
                    if not prof["pinned_resident"]:
                        lease.hibernate_after = "ecom_patrol_swap"
                    time.sleep(0.8)

                if was_running or launched_temp:
                    profile_dir = config.stored_profile_directory(profile_id, prof["user_data_dir"])
                    if store and store["seller_url"] and launched_temp:
                        try:
                            cdp.navigate(profile_dir, store["seller_url"], wait_until="domcontentloaded", timeout=15.0)
                        except Exception:  # noqa: BLE001
                            pass
                    snap = cdp.snapshot(profile_dir, max_elements=80, include_text=True)
                    extracted = _extract_seller_metrics_from_text(str(snap.get("text") or ""))
        except (memory_governor.ProfileBusy, launcher.LaunchError):
            raise
        except Exception as exc:
            raise ValueError("未完成窗口巡检，已保留上次数据") from exc

    payload: dict[str, Any] = {"profile_id": profile_id, **extracted}
    res = upsert_store(payload)
    with db.session() as conn:
        conn.execute(
            "UPDATE ecommerce_stores SET last_patrol_at=?, updated_at=? WHERE profile_id=?",
            (db.now(), db.now(), profile_id),
        )
    res["last_patrol_at"] = db.now()
    res["blocking_alert"] = block_msg
    return res


def patrol_all_stores(*, auto_launch_slice: bool = False) -> dict[str, Any]:
    ensure_discovered_stores()
    with db.session() as conn:
        rows = conn.execute("SELECT profile_id FROM ecommerce_stores ORDER BY created_at ASC").fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        try:
            results.append(patrol_store(r["profile_id"], auto_launch_slice=auto_launch_slice))
        except Exception:  # noqa: BLE001
            pass
    return {"patrolled_count": len(results), "stores": results}

