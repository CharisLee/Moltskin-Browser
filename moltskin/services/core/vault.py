"""Encrypted multi-account credential vault (Fernet at rest + RFC 6238 TOTP + biometric autofill)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import secrets
import sqlite3
import string
import uuid
from typing import Any
from urllib.parse import urlparse

from . import db, secret_store, social_accounts


def _ensure_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vault_items (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT '',
            site_url TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL DEFAULT '',
            password_enc TEXT NOT NULL DEFAULT '',
            totp_secret_enc TEXT NOT NULL DEFAULT '',
            profile_id TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _serialize_row(row, profile_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    has_pw = bool(row["password_enc"])
    has_totp = bool(row["totp_secret_enc"])
    totp_code = ""
    totp_remaining = 0
    if has_totp:
        try:
            raw_totp = secret_store.decrypt(row["totp_secret_enc"]) or ""
            if raw_totp:
                t = social_accounts.generate_totp(raw_totp)
                totp_code = str(t.get("code") or "")
                totp_remaining = int(t.get("remaining_seconds") or 0)
        except Exception:  # noqa: BLE001
            totp_code = ""
            totp_remaining = 0
    pid = row["profile_id"] or ""
    pinfo = profile_map.get(pid) or {}
    return {
        "id": row["id"],
        "title": row["title"],
        "platform": row["platform"] or "",
        "site_url": row["site_url"] or "",
        "username": row["username"] or "",
        "has_password": has_pw,
        "has_totp": has_totp,
        "totp_code": totp_code,
        "totp_remaining": totp_remaining,
        "profile_id": pid,
        "profile_name": pinfo.get("name") or "",
        "profile_status": pinfo.get("status") or "",
        "notes": row["notes"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _load_profile_map(conn) -> dict[str, dict[str, Any]]:
    rows = conn.execute("SELECT id, name, status FROM profiles").fetchall()
    return {r["id"]: {"name": r["name"], "status": r["status"]} for r in rows}


def list_items(
    *,
    q: str = "",
    profile_id: str = "",
    platform: str = "",
) -> list[dict[str, Any]]:
    query = (q or "").strip().lower()
    pid_filter = (profile_id or "").strip()
    plat_filter = (platform or "").strip().lower()
    with db.session() as conn:
        _ensure_table(conn)
        pmap = _load_profile_map(conn)
        rows = conn.execute("SELECT * FROM vault_items ORDER BY updated_at DESC, created_at DESC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _serialize_row(r, pmap)
        if pid_filter and item["profile_id"] != pid_filter:
            continue
        if plat_filter and item["platform"].lower() != plat_filter:
            continue
        if query:
            hay = " ".join(
                [item["title"], item["platform"], item["site_url"], item["username"], item["profile_name"], item["notes"]]
            ).lower()
            if query not in hay:
                continue
        out.append(item)
    return out


def create_item(
    *,
    title: str,
    platform: str = "",
    site_url: str = "",
    username: str = "",
    password: str = "",
    totp_secret: str = "",
    profile_id: str = "",
    notes: str = "",
) -> dict[str, Any]:
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("凭证名称不能为空")
    item_id = f"vt_{uuid.uuid4().hex[:12]}"
    now = db.now()
    pw_enc = secret_store.encrypt(password) if password else ""
    totp_clean = (totp_secret or "").strip()
    if totp_clean:
        social_accounts.generate_totp(totp_clean)
    totp_enc = secret_store.encrypt(totp_clean) if totp_clean else ""
    with db.session() as conn:
        _ensure_table(conn)
        conn.execute(
            """
            INSERT INTO vault_items
                (id, title, platform, site_url, username, password_enc, totp_secret_enc, profile_id, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                clean_title[:120],
                (platform or "").strip()[:48],
                (site_url or "").strip()[:300],
                (username or "").strip()[:200],
                pw_enc or "",
                totp_enc or "",
                (profile_id or "").strip()[:64],
                (notes or "").strip()[:500],
                now,
                now,
            ),
        )
        pmap = _load_profile_map(conn)
        row = conn.execute("SELECT * FROM vault_items WHERE id = ?", (item_id,)).fetchone()
    db.log("vault.create", item_id, {"title": clean_title})
    return _serialize_row(row, pmap)


def update_item(item_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_table(conn)
        row = conn.execute("SELECT * FROM vault_items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError("凭证不存在")
        title = str(patch.get("title", row["title"])).strip()
        if not title:
            raise ValueError("凭证名称不能为空")
        platform = str(patch.get("platform", row["platform"])).strip()[:48]
        site_url = str(patch.get("site_url", row["site_url"])).strip()[:300]
        username = str(patch.get("username", row["username"])).strip()[:200]
        profile_id = str(patch.get("profile_id", row["profile_id"])).strip()[:64]
        notes = str(patch.get("notes", row["notes"])).strip()[:500]

        pw_enc = row["password_enc"]
        if "password" in patch and patch["password"] is not None:
            raw_pw = str(patch["password"])
            if raw_pw != "":
                pw_enc = secret_store.encrypt(raw_pw) or ""
        if patch.get("clear_password"):
            pw_enc = ""

        totp_enc = row["totp_secret_enc"]
        if "totp_secret" in patch and patch["totp_secret"] is not None:
            raw_totp = str(patch["totp_secret"]).strip()
            if raw_totp != "":
                social_accounts.generate_totp(raw_totp)
                totp_enc = secret_store.encrypt(raw_totp) or ""
        if patch.get("clear_totp"):
            totp_enc = ""

        now = db.now()
        conn.execute(
            """
            UPDATE vault_items
            SET title=?, platform=?, site_url=?, username=?, password_enc=?, totp_secret_enc=?,
                profile_id=?, notes=?, updated_at=?
            WHERE id=?
            """,
            (title[:120], platform, site_url, username, pw_enc, totp_enc, profile_id, notes, now, item_id),
        )
        pmap = _load_profile_map(conn)
        updated = conn.execute("SELECT * FROM vault_items WHERE id = ?", (item_id,)).fetchone()
    db.log("vault.update", item_id, {"title": title})
    return _serialize_row(updated, pmap)


def delete_item(item_id: str) -> None:
    with db.session() as conn:
        _ensure_table(conn)
        cur = conn.execute("DELETE FROM vault_items WHERE id = ?", (item_id,))
        if cur.rowcount == 0:
            raise KeyError("凭证不存在")
    db.log("vault.delete", item_id)


def reveal_secret(item_id: str) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_table(conn)
        row = conn.execute("SELECT * FROM vault_items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError("凭证不存在")
    pw = secret_store.decrypt(row["password_enc"]) if row["password_enc"] else ""
    totp_code = ""
    totp_remaining = 0
    if row["totp_secret_enc"]:
        raw_totp = secret_store.decrypt(row["totp_secret_enc"]) or ""
        if raw_totp:
            t = social_accounts.generate_totp(raw_totp)
            totp_code = str(t.get("code") or "")
            totp_remaining = int(t.get("remaining_seconds") or 0)
    db.log("vault.reveal", item_id, {"title": row["title"]})
    return {
        "id": item_id,
        "username": row["username"] or "",
        "password": pw or "",
        "totp_code": totp_code,
        "totp_remaining": totp_remaining,
    }


def autofill_item(item_id: str, profile_id: str = "", *, submit: bool = False) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_table(conn)
        row = conn.execute("SELECT * FROM vault_items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError("凭证不存在")
        target_pid = (profile_id or row["profile_id"] or "").strip()
        if not target_pid:
            raise ValueError("请先为该凭证绑定浏览器窗口，或选择目标运行中窗口")
        if row["profile_id"] and row["profile_id"] != target_pid:
            raise ValueError("该凭证已绑定其他窗口，请核对目标窗口")
        prof = conn.execute("SELECT id, name, status, user_data_dir FROM profiles WHERE id = ?", (target_pid,)).fetchone()
        if prof is None:
            raise KeyError("目标浏览器窗口不存在")
        if prof["status"] != "running":
            raise ValueError(f"窗口「{prof['name']}」尚未启动，请先打开窗口后再填入")
    pw = secret_store.decrypt(row["password_enc"]) if row["password_enc"] else ""
    totp = secret_store.decrypt(row["totp_secret_enc"]) if row["totp_secret_enc"] else ""
    site = str(row["site_url"] or "").strip()
    platforms = [] if site else social_accounts.parse_platforms(row["platform"])
    if not site and not platforms:
        raise ValueError("请先为凭证指定网站或平台")
    result = social_accounts.autofill_credentials(
        str(prof["user_data_dir"]),
        username=row["username"] or "",
        password=pw or "",
        totp_secret=totp or "",
        submit=submit,
        allowed_sites=[site] if site else [],
        allowed_platforms=platforms[:1],
    )
    db.log("vault.autofill", item_id, {"profile_id": target_pid, "filled": result.get("filled_fields", [])})
    return result


def import_from_profiles() -> dict[str, int]:
    imported = 0
    skipped = 0
    now = db.now()
    with db.session() as conn:
        _ensure_table(conn)
        existing = {
            (r["profile_id"], r["platform"].lower(), r["username"].lower())
            for r in conn.execute("SELECT profile_id, platform, username FROM vault_items").fetchall()
        }
        profiles = conn.execute(
            "SELECT id, name, social_platform, account_username, account_password, totp_secret FROM profiles"
        ).fetchall()
        for p in profiles:
            uname = (p["account_username"] or "").strip()
            has_sec = bool(p["account_password"] or p["totp_secret"])
            if not uname and not has_sec:
                continue
            plat = (p["social_platform"] or "").strip()
            key = (p["id"], plat.lower(), uname.lower())
            if key in existing:
                skipped += 1
                continue
            item_id = f"vt_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO vault_items
                    (id, title, platform, site_url, username, password_enc, totp_secret_enc, profile_id, notes, created_at, updated_at)
                VALUES (?, ?, ?, '', ?, ?, ?, ?, '', ?, ?)
                """,
                (
                    item_id,
                    p["name"],
                    plat,
                    uname,
                    p["account_password"] or "",
                    p["totp_secret"] or "",
                    p["id"],
                    now,
                    now,
                ),
            )
            existing.add(key)
            imported += 1
    if imported:
        db.log("vault.import", None, {"imported": imported, "skipped": skipped})
    return {"imported": imported, "skipped": skipped}


_EMAIL_VAULT_PLATFORMS = frozenset({"outlook", "gmail", "yahoo", "proton", "email"})


def upsert_vault_item(
    conn,
    *,
    profile_id: str,
    platform: str,
    username: str,
    title: str,
    site_url: str = "",
    password_enc: str = "",
    totp_secret_enc: str = "",
    notes: str = "",
    ts: str | None = None,
) -> tuple[str, bool]:
    """Insert or update a ``vault_items`` entry deduplicated by ``(profile_id, platform, username)``.

    Returns ``(item_id, created)``. When ``username`` is non-empty and an existing row matches
    ``(profile_id, lower(platform), lower(username))`` — or for mailbox entries, the same
    ``(profile_id, lower(username))`` across email platforms — the existing entry is updated in
    place instead of creating duplicates.
    """
    _ensure_table(conn)
    now = ts or db.now()
    pid = (profile_id or "").strip()
    plat = (platform or "").strip()
    plat_low = plat.lower()
    uname = (username or "").strip()
    uname_low = uname.lower()

    existing = None
    if pid and uname_low:
        existing = conn.execute(
            """
            SELECT id, title, site_url, password_enc, totp_secret_enc, notes
            FROM vault_items
            WHERE profile_id = ? AND lower(platform) = ? AND lower(username) = ?
            ORDER BY updated_at DESC, rowid DESC
            LIMIT 1
            """,
            (pid, plat_low, uname_low),
        ).fetchone()
        if existing is None and plat_low in _EMAIL_VAULT_PLATFORMS:
            placeholders = ",".join("?" for _ in _EMAIL_VAULT_PLATFORMS)
            existing = conn.execute(
                f"""
                SELECT id, title, site_url, password_enc, totp_secret_enc, notes
                FROM vault_items
                WHERE profile_id = ? AND lower(platform) IN ({placeholders}) AND lower(username) = ?
                ORDER BY updated_at DESC, rowid DESC
                LIMIT 1
                """,
                (pid, *sorted(_EMAIL_VAULT_PLATFORMS), uname_low),
            ).fetchone()

    if existing is not None:
        conn.execute(
            """
            UPDATE vault_items
            SET title = ?,
                platform = CASE WHEN ? != '' THEN ? ELSE platform END,
                site_url = CASE WHEN ? != '' THEN ? ELSE site_url END,
                password_enc = CASE WHEN ? != '' THEN ? ELSE password_enc END,
                totp_secret_enc = CASE WHEN ? != '' THEN ? ELSE totp_secret_enc END,
                notes = CASE WHEN ? != '' THEN ? ELSE notes END,
                updated_at = ?
            WHERE id = ?
            """,
            (
                (title or existing["title"] or "")[:120],
                plat,
                plat,
                (site_url or "")[:500],
                (site_url or "")[:500],
                password_enc or "",
                password_enc or "",
                totp_secret_enc or "",
                totp_secret_enc or "",
                (notes or "")[:1000],
                (notes or "")[:1000],
                now,
                existing["id"],
            ),
        )
        return str(existing["id"]), False

    item_id = f"vt_{uuid.uuid4().hex[:12]}"
    conn.execute(
        """
        INSERT INTO vault_items
            (id, title, platform, site_url, username, password_enc, totp_secret_enc,
             profile_id, notes, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item_id,
            (title or uname or "未命名凭据")[:120],
            plat,
            (site_url or "")[:500],
            uname[:200],
            password_enc or "",
            totp_secret_enc or "",
            pid,
            (notes or "")[:1000],
            now,
            now,
        ),
    )
    return item_id, True


def sync_profile_platform_credentials(
    profile_id: str,
    profile_name: str,
    entries: list[dict[str, Any]],
) -> None:
    """Upsert per-platform credentials for a multi-platform browser window inside `vault_items`."""
    if not profile_id or not entries:
        return
    now = db.now()
    prepared: list[tuple[str, str, str, str | None, str | None, bool, bool, str]] = []
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        plat_list = social_accounts.parse_platforms(raw.get("platform") or "")
        if not plat_list:
            continue
        plat = plat_list[0]
        entry_id = str(raw.get("id") or "").strip()[:64]
        uname = str(raw.get("username") or "").strip()[:200]
        raw_pw = raw.get("password")
        pw_enc: str | None = None
        if isinstance(raw_pw, str) and raw_pw != "":
            pw_enc = secret_store.encrypt(raw_pw) or ""
        clear_pw = bool(raw.get("clear_password"))

        raw_totp = str(raw.get("totp_secret") or "").strip()
        totp_enc: str | None = None
        if raw_totp:
            social_accounts.parse_totp_input(raw_totp)
            totp_enc = secret_store.encrypt(raw_totp) or ""
        clear_totp = bool(raw.get("clear_totp"))
        custom_url = str(raw.get("site_url") or "").strip()[:512]
        if custom_url and "://" not in custom_url:
            custom_url = f"https://{custom_url}"
        prepared.append((entry_id, plat, uname, pw_enc, totp_enc, clear_pw, clear_totp, custom_url))

    if not prepared:
        return

    with db.session() as conn:
        _ensure_table(conn)
        rows = conn.execute(
            "SELECT * FROM vault_items WHERE profile_id = ? ORDER BY updated_at DESC",
            (profile_id,),
        ).fetchall()
        by_id: dict[str, dict[str, Any]] = {}
        by_account: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in rows:
            rd = dict(r)
            rid = str(rd.get("id") or "")
            if rid:
                by_id[rid] = rd
            pk = str(rd.get("platform") or "").strip().lower()
            if pk:
                acct_key = (
                    pk,
                    _normalize_dedupe_site(rd.get("site_url")),
                    str(rd.get("username") or "").strip().lower(),
                )
                by_account.setdefault(acct_key, rd)

        for entry_id, plat, uname, pw_enc, totp_enc, clear_pw, clear_totp, custom_url in prepared:
            meta = social_accounts.SOCIAL_PLATFORMS.get(plat) or {}
            label = meta.get("label") or plat
            site_url = custom_url
            title = f"{profile_name} · {label}"[:120]
            norm_site = _normalize_dedupe_site(custom_url)
            norm_uname = uname.lower()
            # Match by explicit id first, then by (platform, site_url, username) so multiple
            # accounts on the same platform inside one profile never overwrite each other (Issue #77).
            # A platform-only update still never mutates a narrower site-bound record.
            existing = by_id.get(entry_id) if entry_id else None
            if existing is None:
                existing = by_account.get((plat, norm_site, norm_uname))
            if existing is None and norm_uname:
                # Upgrade an existing blank-username placeholder for the exact same (platform, site)
                placeholder = by_account.get((plat, norm_site, ""))
                if placeholder is not None:
                    existing = placeholder
                    by_account.pop((plat, norm_site, ""), None)
            if existing is not None:
                next_pw = "" if clear_pw else (pw_enc if pw_enc is not None else (existing.get("password_enc") or ""))
                next_totp = "" if clear_totp else (totp_enc if totp_enc is not None else (existing.get("totp_secret_enc") or ""))
                next_url = custom_url or existing.get("site_url") or ""
                conn.execute(
                    """
                    UPDATE vault_items
                       SET title = ?, platform = ?, site_url = ?, username = ?,
                           password_enc = ?, totp_secret_enc = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (title, plat, next_url, uname, next_pw, next_totp, now, existing["id"]),
                )
                updated_row = {
                    **existing,
                    "title": title,
                    "platform": plat,
                    "site_url": next_url,
                    "username": uname,
                    "password_enc": next_pw,
                    "totp_secret_enc": next_totp,
                }
                by_id[str(existing["id"])] = updated_row
                by_account[(plat, _normalize_dedupe_site(next_url), norm_uname)] = updated_row
            else:
                if not (uname or pw_enc or totp_enc or custom_url):
                    continue
                item_id = f"vt_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO vault_items
                        (id, title, platform, site_url, username, password_enc, totp_secret_enc, profile_id, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
                    """,
                    (
                        item_id,
                        title,
                        plat,
                        site_url,
                        uname,
                        pw_enc or "",
                        totp_enc or "",
                        profile_id,
                        now,
                        now,
                    ),
                )
                inserted_row = {
                    "id": item_id,
                    "title": title,
                    "platform": plat,
                    "site_url": site_url,
                    "username": uname,
                    "password_enc": pw_enc or "",
                    "totp_secret_enc": totp_enc or "",
                    "profile_id": profile_id,
                }
                by_id[item_id] = inserted_row
                by_account[(plat, norm_site, norm_uname)] = inserted_row


def profile_platform_accounts_summary(row: Any) -> dict[str, dict[str, Any]]:
    """Return `{platform_key: {platform, username, has_password, has_totp}}` for a profile row."""
    with db.session() as conn:
        return profile_platform_accounts_summaries(conn, [row])[row["id"]]


def profile_platform_accounts_summaries(
    conn: sqlite3.Connection, rows: list[sqlite3.Row],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Read only the requested page, preserving newest-per-platform and legacy fallbacks."""
    if not rows:
        return {}
    grouped: dict[str, list[sqlite3.Row]] = {row["id"]: [] for row in rows}
    try:
        _ensure_table(conn)
        items = conn.execute(
            """SELECT profile_id, platform, site_url, username,
                      password_enc != '' AS has_password, totp_secret_enc != '' AS has_totp
               FROM vault_items
               WHERE profile_id IN (SELECT value FROM json_each(?))
               ORDER BY updated_at DESC""",
            (json.dumps(list(grouped)),),
        ).fetchall()
    except sqlite3.Error:
        # A legacy or unavailable vault must not prevent listing the profiles.
        items = []
    for item in items:
        grouped[item["profile_id"]].append(item)
    return {row["id"]: _platform_accounts_summary(row, grouped[row["id"]]) for row in rows}


def _platform_accounts_summary(row: Any, vrows: list[sqlite3.Row]) -> dict[str, dict[str, Any]]:
    raw_sp = row["social_platform"] if "social_platform" in row.keys() else ""
    plats = social_accounts.parse_platforms(raw_sp)
    out: dict[str, dict[str, Any]] = {}

    for vr in vrows:
        try:
            vp_list = social_accounts.parse_platforms(vr["platform"] or "")
        except ValueError:
            vp_list = []
        if not vp_list:
            continue
        pk = vp_list[0]
        if pk not in out:
            out[pk] = {
                "platform": pk,
                "site_url": vr["site_url"] or "",
                "username": vr["username"] or "",
                "has_password": bool(vr["has_password"]),
                "has_totp": bool(vr["has_totp"]),
            }

    row_user = (row["account_username"] or "") if "account_username" in row.keys() else ""
    row_has_pw = bool(row["account_password"]) if "account_password" in row.keys() else False
    row_has_totp = bool(row["totp_secret"]) if "totp_secret" in row.keys() else False

    if plats:
        primary = plats[0]
        if primary not in out:
            out[primary] = {
                "platform": primary,
                "username": row_user,
                "has_password": row_has_pw,
                "has_totp": row_has_totp,
            }
        else:
            if not out[primary]["username"] and row_user:
                out[primary]["username"] = row_user
            if not out[primary]["has_password"] and row_has_pw:
                out[primary]["has_password"] = True
            if not out[primary]["has_totp"] and row_has_totp:
                out[primary]["has_totp"] = True
        for pk in plats[1:]:
            if pk not in out:
                out[pk] = {
                    "platform": pk,
                    "username": "",
                    "has_password": False,
                    "has_totp": False,
                }
    return out


def resolve_profile_autofill(profile_id: str, *, primary_only: bool = False) -> tuple[
    tuple[str, str, str], dict[str, tuple[str, str, str]], list[dict[str, Any]],
]:
    """Build mutually exclusive site and platform scopes from one snapshot."""
    with db.session() as conn:
        _ensure_table(conn)
        conn.execute("BEGIN")
        row = conn.execute(
            "SELECT social_platform, startup_urls, account_username, account_password, totp_secret "
            "FROM profiles WHERE id=?", (profile_id,),
        ).fetchone()
        if row is None:
            return ("", "", ""), {}, []
        entries = conn.execute(
            "SELECT platform, site_url, username, password_enc, totp_secret_enc FROM vault_items "
            "WHERE profile_id=? ORDER BY updated_at DESC, id DESC", (profile_id,),
        ).fetchall()

    primary = (str(row["account_username"] or "").strip(), secret_store.decrypt(row["account_password"]) or "",
               secret_store.decrypt(row["totp_secret"]) or "")
    bound = social_accounts.parse_platforms(row["social_platform"])
    platforms: dict[str, tuple[str, str, str]] = {}
    sites: list[dict[str, Any]] = []
    scoped_primary = False
    for item in entries:
        user = str(item["username"] or "").strip()
        password = secret_store.decrypt(item["password_enc"]) or ""
        otp = secret_store.decrypt(item["totp_secret_enc"]) or ""
        if not (user or password or otp):
            continue
        site = str(item["site_url"] or "").strip()
        if site:
            # A common username is not proof that two sites share a password.
            if not primary_only or (user, password, otp) == primary:
                sites.append({"site_url": site, "username": user, "password": password, "totp_secret": otp,
                              "platform": str(item["platform"] or "")})
            # A table import can also copy the same account to the profile columns.
            if (user and user == primary[0]) or (password and password == primary[1]) or (otp and otp == primary[2]):
                scoped_primary = True
            continue
        if primary_only:
            continue
        try:
            keys = social_accounts.parse_platforms(item["platform"])
        except ValueError:
            continue
        if keys:
            # Never combine fields from different vault rows or different accounts.
            platforms.setdefault(keys[0], (user, password, otp))

    if (any(primary) or primary_only) and not scoped_primary:
        if bound:
            platforms.setdefault(bound[0], primary)
        elif not sites and not platforms:
            for url in json.loads(row["startup_urls"] or "[]"):
                sites.append({"site_url": url, "username": primary[0], "password": primary[1], "totp_secret": primary[2]})
    return primary, platforms, sites


def resolve_profile_credentials_map(profile_id: str) -> tuple[tuple[str, str, str], dict[str, tuple[str, str, str]]]:
    default, platforms, _ = resolve_profile_autofill(profile_id)
    return default, platforms


def resolve_profile_site_credentials(profile_id: str) -> list[dict[str, Any]]:
    return resolve_profile_autofill(profile_id)[2]


def autofill_primary_profile(
    profile_id: str, directory: str, *, override: dict[str, str] | None = None, submit: bool = False,
    speed: float = 1.15,
) -> dict[str, Any]:
    """Constrain the Agent's existing profile fields to their own account scope."""
    (user, saved_password, saved_otp), platforms, sites = resolve_profile_autofill(profile_id, primary_only=True)
    if not sites and not platforms:
        raise social_accounts.CredentialScopeError("该窗口主账号未绑定匹配的平台或网站，请先核对凭证")
    override = override or {}
    username = override.get("username") or user
    password = override.get("password") or (saved_password if username == user else "")
    otp = saved_otp if username == user else ""
    if not (username or password or otp):
        raise ValueError("该窗口尚未保存用户名、密码或 2FA 密钥（可在审批卡内直接补填账密后重试）")
    return social_accounts.autofill_credentials(
        directory, username=username, password=password or "", totp_secret=otp or "", submit=submit,
        speed=speed, allowed_platforms=list(platforms), allowed_sites=[s["site_url"] for s in sites],
    )


def generate_password(length: int = 18) -> str:
    n = max(12, min(48, int(length or 18)))
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*-_=+"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(n))
        if (
            any(c.islower() for c in pw)
            and any(c.isupper() for c in pw)
            and any(c.isdigit() for c in pw)
            and any(c in "!@#$%^&*-_=+" for c in pw)
        ):
            return pw


_CSV_HEADER_ALIASES = {
    "name": "title",
    "title": "title",
    "site": "title",
    "名称": "title",
    "标题": "title",
    "url": "site_url",
    "site_url": "site_url",
    "origin": "site_url",
    "website": "site_url",
    "网址": "site_url",
    "链接": "site_url",
    "username": "username",
    "user": "username",
    "login": "username",
    "email": "username",
    "account": "username",
    "账号": "username",
    "用户名": "username",
    "password": "password",
    "pass": "password",
    "pwd": "password",
    "密码": "password",
    "note": "notes",
    "notes": "notes",
    "remark": "notes",
    "备注": "notes",
    "totp": "totp_secret",
    "2fa": "totp_secret",
    "fakey": "totp_secret",
    "totp_secret": "totp_secret",
    "external_id": "external_id",
    "externalid": "external_id",
    "user_id": "external_id",
    "userid": "external_id",
    "acc_id": "external_id",
    "profile_id": "external_id",
    "env_id": "external_id",
    "外部编号": "external_id",
    "环境编号": "external_id",
    "用户id": "external_id",
    "环境id": "external_id",
}


def _normalize_dedupe_site(site_url: str) -> str:
    raw = str(site_url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    if parsed.scheme.lower() in ("http", "https") and parsed.hostname:
        scheme = parsed.scheme.lower()
        host = parsed.hostname.lower().rstrip(".")
        port = parsed.port
        if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            return f"{scheme}://{host}:{port}"
        return f"{scheme}://{host}"
    return raw.lower()


def _decode_csv_text(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return raw.lstrip("\ufeff")
    if len(raw) > 5 * 1024 * 1024:
        raise ValueError("密码 CSV 文件过大（上限 5 MB）")
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别 CSV 文件编码，请保存为 UTF-8 格式")


def import_password_csv(
    raw: bytes | str,
    *,
    profile_id: str = "",
    dry_run: bool = False,
    match_by_external_id: bool = True,
    allowed_profile_ids: set[str] | frozenset[str] | None = None,
    match_revision: str = "",
) -> dict[str, Any]:
    """Import Chrome / AdsPower / Edge / BitBrowser exported password CSV into the Vault.

    When ``profile_id`` is empty and the CSV contains a ``user_id`` / ``external_id`` column,
    rows are matched strictly against ``profiles.external_id`` (with exact ``profiles.id``
    fallback), skipping unmatched or ambiguous rows. Passwords are never logged or returned.
    """
    text = _decode_csv_text(raw)
    if not text.strip():
        raise ValueError("密码 CSV 内容为空")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("未检测到 CSV 表头（期望包含 url、username、password 列）")

    col_map: dict[str, str] = {}
    for col in reader.fieldnames:
        norm = (col or "").strip().lower().lstrip("\ufeff")
        canonical = _CSV_HEADER_ALIASES.get(norm)
        if canonical and canonical not in col_map.values():
            col_map[col] = canonical

    if "password" not in col_map.values() and "username" not in col_map.values():
        raise ValueError("CSV 缺少 username / password 列，请使用浏览器导出的标准密码 CSV")

    pid = (profile_id or "").strip()
    has_ext_col = "external_id" in col_map.values()
    if pid and has_ext_col:
        raise ValueError("CSV 含外部编号列，请切换至「全部窗口」后按外部编号导入")
    use_ext_match = has_ext_col and match_by_external_id
    targets = hashlib.sha256()
    created = 0
    updated = 0
    skipped = 0
    unmatched = 0
    ambiguous = 0
    unmatched_rows: list[dict[str, Any]] = []
    ambiguous_rows: list[dict[str, Any]] = []
    per_profile_counts: dict[str, int] = {}
    profile_info: dict[str, tuple[str, str]] = {}
    ext_to_pids: dict[str, list[str]] = {}
    id_set: set[str] = set()
    now = db.now()

    with db.session() as conn:
        conn.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        _ensure_table(conn)
        if pid:
            exists = conn.execute("SELECT 1 FROM profiles WHERE id = ?", (pid,)).fetchone()
            if exists is None:
                raise ValueError("指定的绑定窗口不存在")
            existing_rows = conn.execute(
                "SELECT id, profile_id, site_url, username, password_enc, totp_secret_enc, notes "
                "FROM vault_items WHERE profile_id = ?",
                (pid,),
            ).fetchall()
        elif use_ext_match:
            for pr in conn.execute("SELECT id, name, external_id FROM profiles").fetchall():
                p_id = str(pr["id"])
                p_name = str(pr["name"] or "")
                p_ext = str(pr["external_id"] or "").strip()
                id_set.add(p_id)
                profile_info[p_id] = (p_name, p_ext)
                if p_ext:
                    ext_to_pids.setdefault(p_ext, []).append(p_id)
            existing_rows = conn.execute(
                "SELECT id, profile_id, site_url, username, password_enc, totp_secret_enc, notes "
                "FROM vault_items WHERE profile_id != ''"
            ).fetchall()
        else:
            existing_rows = conn.execute(
                "SELECT id, profile_id, site_url, username, password_enc, totp_secret_enc, notes "
                "FROM vault_items WHERE profile_id = ''",
            ).fetchall()

        existing_index: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in existing_rows:
            r_dict = dict(r)
            d_key = (
                str(r_dict["profile_id"] or ""),
                _normalize_dedupe_site(r_dict["site_url"] or ""),
                str(r_dict["username"] or "").strip().lower(),
            )
            existing_index.setdefault(d_key, r_dict)

        for row_idx, raw_row in enumerate(reader, start=1):
            if row_idx > 20000:
                break
            mapped: dict[str, str] = {}
            for src_col, canonical in col_map.items():
                val = raw_row.get(src_col)
                mapped[canonical] = (val or "").strip() if isinstance(val, str) else ""

            site_url = mapped.get("site_url", "")
            username = mapped.get("username", "")
            password = mapped.get("password", "")
            notes = mapped.get("notes", "")
            totp_secret = mapped.get("totp_secret", "")
            if not (username or password):
                skipped += 1
                continue

            row_pid = pid
            if use_ext_match:
                ext_key = mapped.get("external_id", "")
                if not ext_key:
                    unmatched += 1
                    if len(unmatched_rows) < 100:
                        unmatched_rows.append({"row_num": row_idx, "external_id": "", "site_url": site_url[:200], "username": username[:120], "reason": "缺少外部编号"})
                    continue
                cands = ext_to_pids.get(ext_key)
                if cands is None and ext_key in id_set:
                    cands = [ext_key]
                if not cands:
                    unmatched += 1
                    if len(unmatched_rows) < 100:
                        unmatched_rows.append({"row_num": row_idx, "external_id": ext_key[:80], "site_url": site_url[:200], "username": username[:120], "reason": "未找到对应外部编号的环境"})
                    continue
                if len(cands) > 1:
                    ambiguous += 1
                    if len(ambiguous_rows) < 100:
                        ambiguous_rows.append({"row_num": row_idx, "external_id": ext_key[:80], "matched_profile_ids": cands[:10], "reason": "存在多个相同外部编号的环境，已跳过防串号"})
                    continue
                row_pid = cands[0]
                if allowed_profile_ids is not None and row_pid not in allowed_profile_ids:
                    unmatched += 1
                    if len(unmatched_rows) < 100:
                        unmatched_rows.append({"row_num": row_idx, "external_id": ext_key[:80], "site_url": site_url[:200], "username": username[:120], "reason": "当前 token 无权写入该环境"})
                    continue
                per_profile_counts[row_pid] = per_profile_counts.get(row_pid, 0) + 1
                targets.update(json.dumps([row_idx, ext_key, row_pid]).encode())

            title = mapped.get("title", "")
            if not title:
                parsed_t = urlparse(site_url if "://" in site_url else f"https://{site_url}") if site_url else None
                host = (parsed_t.hostname or parsed_t.netloc) if parsed_t else ""
                title = (host or site_url or username or "导入凭证")[:80]

            dedupe_key = (row_pid, _normalize_dedupe_site(site_url), username.lower())
            prev = existing_index.get(dedupe_key)
            if prev is not None:
                prev_pw = (
                    prev["_dry_pw"]
                    if (dry_run and "_dry_pw" in prev)
                    else ((secret_store.decrypt(prev["password_enc"]) or "") if prev.get("password_enc") else "")
                )
                prev_totp = (
                    prev["_dry_totp"]
                    if (dry_run and "_dry_totp" in prev)
                    else ((secret_store.decrypt(prev["totp_secret_enc"]) or "") if prev.get("totp_secret_enc") else "")
                )
                changed_pw = bool(password and password != prev_pw)
                changed_totp = bool(totp_secret and totp_secret != prev_totp)
                changed_notes = bool(notes and notes != (prev.get("notes") or ""))
                if changed_pw or changed_totp or changed_notes:
                    if dry_run:
                        prev["_dry_pw"] = password or prev_pw
                        prev["_dry_totp"] = totp_secret or prev_totp
                    else:
                        pw_enc = secret_store.encrypt(password) if password else (prev.get("password_enc") or "")
                        totp_enc = secret_store.encrypt(totp_secret) if totp_secret else (prev.get("totp_secret_enc") or "")
                        conn.execute(
                            "UPDATE vault_items SET password_enc = ?, totp_secret_enc = ?, notes = ?, updated_at = ? WHERE id = ?",
                            (pw_enc, totp_enc, notes or prev.get("notes") or "", now, prev["id"]),
                        )
                        prev["password_enc"] = pw_enc
                        prev["totp_secret_enc"] = totp_enc
                    prev["notes"] = notes or prev.get("notes") or ""
                    updated += 1
                else:
                    skipped += 1
                continue

            item_id = f"vt_{uuid.uuid4().hex[:12]}"
            if dry_run:
                existing_index[dedupe_key] = {
                    "id": item_id,
                    "profile_id": row_pid,
                    "site_url": site_url,
                    "username": username,
                    "password_enc": "",
                    "totp_secret_enc": "",
                    "_dry_pw": password,
                    "_dry_totp": totp_secret,
                    "notes": notes,
                }
            else:
                pw_enc = secret_store.encrypt(password) if password else ""
                totp_enc = secret_store.encrypt(totp_secret) if totp_secret else ""
                conn.execute(
                    """
                    INSERT INTO vault_items
                    (id, title, platform, site_url, username, password_enc, totp_secret_enc, profile_id, notes, created_at, updated_at)
                    VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (item_id, title[:120], site_url[:500], username[:200], pw_enc, totp_enc, row_pid, notes[:1000], now, now),
                )
                existing_index[dedupe_key] = {
                    "id": item_id,
                    "profile_id": row_pid,
                    "site_url": site_url,
                    "username": username,
                    "password_enc": pw_enc,
                    "totp_secret_enc": totp_enc,
                    "notes": notes,
                }
            created += 1

        if match_revision and (not use_ext_match or targets.hexdigest() != match_revision):
            raise ValueError("外部编号对应的窗口已变化，请重新预览后再导入")

    if not dry_run:
        db.log(
            "vault.import_csv",
            pid or None,
            {
                "created": created,
                "updated": updated,
                "skipped": skipped,
                "unmatched": unmatched,
                "ambiguous": ambiguous,
                "matched_profiles": len(per_profile_counts),
                "by_external_id": use_ext_match,
            },
        )
    by_profile = [
        {
            "profile_id": p_id,
            "name": profile_info.get(p_id, ("", ""))[0],
            "external_id": profile_info.get(p_id, ("", ""))[1],
            "count": cnt,
        }
        for p_id, cnt in sorted(per_profile_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:200]
    ]
    result: dict[str, Any] = {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "total": created + updated + skipped + unmatched + ambiguous,
    }
    if dry_run or use_ext_match:
        result.update(
            {
                "unmatched": unmatched,
                "ambiguous": ambiguous,
                "dry_run": dry_run,
                "has_external_id_column": has_ext_col,
                "match_revision": targets.hexdigest() if use_ext_match else "",
                "matched_profile_count": len(per_profile_counts),
                "by_profile": by_profile,
                "unmatched_rows": unmatched_rows,
                "ambiguous_rows": ambiguous_rows,
            }
        )
    return result
