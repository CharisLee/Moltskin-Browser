"""Default Main Browser ("个人浏览器" / Personal Browser) lifecycle, protection guardrails, and resolution.

Provides a zero-friction, human-and-agent shared personal Chromium window (inspired by
ego-lite's default personal browser workflow) while preserving Moltskin's strict isolation
between personal browsing, anti-association stores, and scraper rotation pools.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any

from . import cdp, config, db, launcher, profile_helpers, window_manager

DEFAULT_BROWSER_ID = "pf_default_personal"
DEFAULT_BROWSER_NAME = "个人浏览器"
LEGACY_BROWSER_NAMES = ("我的主浏览器",)
DEFAULT_BROWSER_TAG = "个人浏览器"
DEFAULT_BROWSER_REMARK = "个人浏览器 · 人机共用日常上网，同时作为 CLI / MCP / AI 零参数默认目标"
SETTING_PROFILE_ID = "default_browser_profile_id"
SETTING_AUTO_OPEN = "auto_open_default_browser"
SETTING_LOCALE_MIGRATED = "personal_browser_system_locale_v1"


def _read_setting_id(conn: sqlite3.Connection | None = None) -> str:
    if conn is not None:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (SETTING_PROFILE_ID,)).fetchone()
        if not row or not row["value"]:
            return ""
        try:
            val = json.loads(row["value"])
        except Exception:  # noqa: BLE001
            val = row["value"]
        return str(val or "").strip()
    return str(db.get_setting(SETTING_PROFILE_ID, "") or "").strip()


def get_default_browser_id(conn: sqlite3.Connection | None = None) -> str:
    """Return the currently designated Default Main Browser profile ID if it exists, else ''."""
    pid = _read_setting_id(conn=conn)
    if not pid:
        return ""
    if conn is not None:
        hit = conn.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone()
        return pid if hit else ""
    with db.session() as c:
        hit = c.execute("SELECT 1 FROM profiles WHERE id=?", (pid,)).fetchone()
        return pid if hit else ""


def is_protected_personal_profile(profile_id: str, conn: sqlite3.Connection | None = None) -> bool:
    """The canonical Personal Browser and whichever profile is currently default can never be deleted."""
    if not profile_id:
        return False
    return str(profile_id) == DEFAULT_BROWSER_ID or is_default_browser_profile(profile_id, conn=conn)


def is_default_browser_profile(profile_id: str, conn: sqlite3.Connection | None = None) -> bool:
    """Return True if ``profile_id`` is currently designated as the Default Main Browser."""
    if not profile_id:
        return False
    return get_default_browser_id(conn=conn) == str(profile_id)


def count_user_profiles(conn: sqlite3.Connection) -> int:
    """Count user-managed profiles for quota/limit checks, excluding the canonical Personal Browser."""
    return int(conn.execute("SELECT COUNT(*) FROM profiles WHERE id != ?", (DEFAULT_BROWSER_ID,)).fetchone()[0])


def _migrate_legacy_naming(conn: sqlite3.Connection) -> None:
    """Rename the canonical profile from legacy names (e.g. '我的主浏览器') to '个人浏览器'.

    Only touches the auto-created canonical profile and only while its name/tag/remark
    are still the untouched legacy defaults, so user customizations are never overwritten.
    """
    row = conn.execute("SELECT name, tags, remark FROM profiles WHERE id=?", (DEFAULT_BROWSER_ID,)).fetchone()
    if row is None:
        return
    updates: dict[str, Any] = {}
    if row["name"] in LEGACY_BROWSER_NAMES:
        taken = conn.execute(
            "SELECT 1 FROM profiles WHERE name=? AND id<>?", (DEFAULT_BROWSER_NAME, DEFAULT_BROWSER_ID)
        ).fetchone()
        if taken is None:
            updates["name"] = DEFAULT_BROWSER_NAME
    try:
        tags = json.loads(row["tags"] or "[]")
    except Exception:  # noqa: BLE001
        tags = []
    if isinstance(tags, list) and "默认主浏览器" in tags:
        updates["tags"] = json.dumps(
            [DEFAULT_BROWSER_TAG if t == "默认主浏览器" else t for t in tags], ensure_ascii=False
        )
    if str(row["remark"] or "").startswith("默认主浏览器 · "):
        updates["remark"] = DEFAULT_BROWSER_REMARK
    # One-time: the Personal Browser follows the host OS language/timezone instead of the exit IP.
    # Profiles created before this change were IP-aligned (locale_auto=1); reset them exactly once
    # so a user who later deliberately re-enables IP alignment is never overridden again.
    migrated = conn.execute("SELECT 1 FROM settings WHERE key=?", (SETTING_LOCALE_MIGRATED,)).fetchone()
    if migrated is None:
        lrow = conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (DEFAULT_BROWSER_ID,)).fetchone()
        if lrow is not None and int(lrow["locale_auto"] or 0) == 1:
            updates.update({"locale_auto": 0, "browser_language": "", "browser_timezone": ""})
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SETTING_LOCALE_MIGRATED, json.dumps(True)),
        )
    if updates:
        cols = ", ".join(f"{k}=?" for k in updates)
        conn.execute(f"UPDATE profiles SET {cols} WHERE id=?", (*updates.values(), DEFAULT_BROWSER_ID))


def ensure_default_browser(*, create_if_missing: bool = True) -> dict[str, Any] | None:
    """Ensure a Default Main Browser profile exists and return its serialized representation."""
    with db.session() as conn:
        _migrate_legacy_naming(conn)
    with db.session() as conn:
        current_id = get_default_browser_id(conn=conn)
        if current_id:
            return profile_helpers.serialize_profile(profile_helpers.get_profile_row(current_id))

        # Re-attach canonical default profile if already present in DB
        existing = conn.execute("SELECT id FROM profiles WHERE id=?", (DEFAULT_BROWSER_ID,)).fetchone()
        if existing is not None:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (SETTING_PROFILE_ID, json.dumps(DEFAULT_BROWSER_ID)),
            )
            conn.execute("UPDATE profiles SET pinned_resident=1 WHERE id=?", (DEFAULT_BROWSER_ID,))
            return profile_helpers.serialize_profile(profile_helpers.get_profile_row(DEFAULT_BROWSER_ID))

        if not create_if_missing:
            return None

        # Create canonical pure-native personal main browser profile
        pid = DEFAULT_BROWSER_ID
        user_data_dir = config.PROFILES_DIR / pid
        user_data_dir.mkdir(parents=True, exist_ok=True)
        ts = db.now()
        name = db.available_profile_name(conn, DEFAULT_BROWSER_NAME)
        conn.execute(
            """
            INSERT INTO profiles(
                id, name, engine, os, headless, status, user_data_dir,
                proxy_id, group_id, tags, remark, startup_page, startup_urls,
                pinned_resident, sort_order,
                chromium_platform, chromium_user_agent, chromium_webgl,
                browser_language, browser_timezone, locale_auto,
                chromium_canvas_noise, chromium_audio_noise,
                created_at, updated_at
            ) VALUES (
                ?, ?, 'chromium', 'native', 0, 'ready', ?,
                NULL, NULL, ?, ?, 'blank', '[]',
                1, 1,
                '', '', '',
                '', '', 0,
                0, 0,
                ?, ?
            )
            """,
            (
                pid,
                name,
                str(user_data_dir),
                json.dumps([DEFAULT_BROWSER_TAG], ensure_ascii=False),
                DEFAULT_BROWSER_REMARK,
                ts,
                ts,
            ),
        )
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SETTING_PROFILE_ID, json.dumps(pid)),
        )
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SETTING_LOCALE_MIGRATED, json.dumps(True)),
        )
    return profile_helpers.serialize_profile(profile_helpers.get_profile_row(DEFAULT_BROWSER_ID))


def set_default_browser(profile_id: str) -> dict[str, Any]:
    """Designate an existing non-store-guarded profile as the Default Main Browser."""
    pid = str(profile_id or "").strip()
    if not pid:
        raise ValueError("请指定目标窗口 profile_id")
    with db.session() as conn:
        row = conn.execute("SELECT id, name, store_guard_enabled FROM profiles WHERE id=?", (pid,)).fetchone()
        if row is None:
            raise KeyError("目标窗口不存在")
        if int(row["store_guard_enabled"] or 0) == 1:
            raise ValueError("已开启跨境店铺防关联保护的窗口不可设为个人浏览器，防止个人浏览与店铺环境混用")
        conn.execute("UPDATE profiles SET pinned_resident=1, updated_at=? WHERE id=?", (db.now(), pid))
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SETTING_PROFILE_ID, json.dumps(pid)),
        )
    db.log("default_browser.set", pid, {"profile_id": pid})
    return profile_helpers.serialize_profile(profile_helpers.get_profile_row(pid))


def get_default_browser_state(*, create_if_missing: bool = True) -> dict[str, Any]:
    """Return Default Main Browser status payload for panel, CLI, and MCP."""
    launcher.reap_stale()
    prof = ensure_default_browser(create_if_missing=create_if_missing)
    return {
        "profile": prof,
        "profile_id": prof["id"] if prof else "",
        "auto_open_on_launch": bool(db.get_setting(SETTING_AUTO_OPEN, False)),
    }


def launch_default_browser(
    *,
    url: str = "",
    focus: bool = True,
    actor: str = "default-browser",
) -> dict[str, Any]:
    """Ensure the Default Main Browser is running, optionally focus it and open ``url``."""
    launcher.reap_stale()
    prof = ensure_default_browser(create_if_missing=True)
    assert prof is not None
    pid = prof["id"]
    was_running = str(prof.get("status") or "") == "running"
    session: dict[str, Any] = {}

    if not was_running:
        session = launcher.launch(pid, actor=actor, background=not focus)
    elif focus:
        try:
            row = profile_helpers.get_profile_row(pid)
            profile_dir = config.stored_profile_directory(pid, row["user_data_dir"])
            window_manager.bring_profile_to_front(profile_dir)
        except Exception:  # noqa: BLE001 - best-effort OS focus
            pass

    clean_url = str(url or "").strip()
    opened_tab: dict[str, Any] | None = None
    if clean_url:
        if not clean_url.startswith(("http://", "https://")):
            raise ValueError("网址须以 http:// 或 https:// 开头")
        row = profile_helpers.get_profile_row(pid)
        profile_dir = config.stored_profile_directory(pid, row["user_data_dir"])
        try:
            opened_tab = cdp.new_page(profile_dir, clean_url)
        except Exception:  # noqa: BLE001
            opened_tab = None

    fresh = profile_helpers.serialize_profile(profile_helpers.get_profile_row(pid))
    return {
        "profile": fresh,
        "profile_id": pid,
        "already_running": was_running,
        "session": session,
        "tab": opened_tab,
    }


def seed_default_browser_on_startup() -> bool:
    """Migrate an existing canonical Personal Browser on boot without eagerly creating one.

    The canonical Personal Browser (``pf_default_personal``) is created lazily on first
    CLI / MCP / ``/default-browser*`` request so multi-account users who never invoke
    zero-arg automation never see an extra profile row.
    """
    if os.getenv("MOLTSKIN_DISABLE_STARTER_GROUPS") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    return ensure_default_browser(create_if_missing=False) is not None
