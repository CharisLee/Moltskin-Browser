"""SQLite store, cross-window deduplication & conversion metrics for Sales & High-Value Social Inquiry Hub."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import json
import re
from typing import Any
from urllib.parse import urlparse
import uuid

from .. import db

SALES_CHANNELS = (
    "linkedin",
    "x",
    "instagram",
    "tiktok",
    "douyin",
    "youtube",
    "whatsapp",
    "email",
    "xiaohongshu",
    "website",
    "other",
)
SALES_TIERS = ("S", "A", "B", "C")
SALES_STAGES = ("new", "to_contact", "chatting", "quoted", "negotiating", "won", "lost")
ACTIVITY_TYPES = ("note", "dm", "email", "call", "quote", "stage_change", "ai_draft", "window_open")

_HANDLE_CLEAN_RE = re.compile(r"^@+|[\s/]+$")
_NON_DIGIT_RE = re.compile(r"[^\d]")


def _ensure_tables(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sales_leads (
            id                   TEXT PRIMARY KEY,
            name                 TEXT NOT NULL,
            company              TEXT NOT NULL DEFAULT '',
            role_title           TEXT NOT NULL DEFAULT '',
            channel              TEXT NOT NULL DEFAULT 'linkedin',
            social_handle        TEXT NOT NULL DEFAULT '',
            profile_url          TEXT NOT NULL DEFAULT '',
            conversation_url     TEXT NOT NULL DEFAULT '',
            email                TEXT NOT NULL DEFAULT '',
            whatsapp             TEXT NOT NULL DEFAULT '',
            phone                TEXT NOT NULL DEFAULT '',
            country              TEXT NOT NULL DEFAULT '',
            followers_count      INTEGER NOT NULL DEFAULT 0,
            intent_tier          TEXT NOT NULL DEFAULT 'A',
            stage                TEXT NOT NULL DEFAULT 'new',
            estimated_value      REAL NOT NULL DEFAULT 0.0,
            currency             TEXT NOT NULL DEFAULT 'USD',
            tags_json            TEXT NOT NULL DEFAULT '[]',
            owner                TEXT NOT NULL DEFAULT '',
            profile_id           TEXT NOT NULL DEFAULT '',
            source_type          TEXT NOT NULL DEFAULT 'manual',
            source_ref           TEXT NOT NULL DEFAULT '',
            last_message_snippet TEXT NOT NULL DEFAULT '',
            next_followup_at     TEXT NOT NULL DEFAULT '',
            last_contacted_at    TEXT NOT NULL DEFAULT '',
            contact_count        INTEGER NOT NULL DEFAULT 0,
            notes                TEXT NOT NULL DEFAULT '',
            dedupe_keys_json     TEXT NOT NULL DEFAULT '[]',
            created_at           TEXT NOT NULL,
            updated_at           TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_leads_stage ON sales_leads(stage, updated_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_leads_profile ON sales_leads(profile_id, updated_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_leads_tier ON sales_leads(intent_tier, updated_at DESC)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sales_activities (
            id          TEXT PRIMARY KEY,
            lead_id     TEXT NOT NULL REFERENCES sales_leads(id) ON DELETE CASCADE,
            kind        TEXT NOT NULL DEFAULT 'note',
            direction   TEXT NOT NULL DEFAULT 'outbound',
            content     TEXT NOT NULL DEFAULT '',
            profile_id  TEXT NOT NULL DEFAULT '',
            meta_json   TEXT NOT NULL DEFAULT '{}',
            created_at  TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_act_lead ON sales_activities(lead_id, created_at DESC)")
    # Safe additive columns for follow-up rhythm & high-value discovery signals
    existing_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(sales_leads)").fetchall()}
    for col_name, col_sql in (
        ("last_inbound_at", "TEXT NOT NULL DEFAULT ''"),
        ("last_outbound_at", "TEXT NOT NULL DEFAULT ''"),
        ("signal_reasons_json", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE sales_leads ADD COLUMN {col_name} {col_sql}")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sales_radar_candidates (
            id                   TEXT PRIMARY KEY,
            name                 TEXT NOT NULL,
            company              TEXT NOT NULL DEFAULT '',
            role_title           TEXT NOT NULL DEFAULT '',
            channel              TEXT NOT NULL DEFAULT 'linkedin',
            social_handle        TEXT NOT NULL DEFAULT '',
            profile_url          TEXT NOT NULL DEFAULT '',
            conversation_url     TEXT NOT NULL DEFAULT '',
            email                TEXT NOT NULL DEFAULT '',
            whatsapp             TEXT NOT NULL DEFAULT '',
            followers_count      INTEGER NOT NULL DEFAULT 0,
            estimated_value      REAL NOT NULL DEFAULT 0.0,
            intent_tier          TEXT NOT NULL DEFAULT 'A',
            tags_json            TEXT NOT NULL DEFAULT '[]',
            signal_reasons_json  TEXT NOT NULL DEFAULT '[]',
            post_context         TEXT NOT NULL DEFAULT '',
            source_mode          TEXT NOT NULL DEFAULT 'keyword_comments',
            source_query         TEXT NOT NULL DEFAULT '',
            source_url           TEXT NOT NULL DEFAULT '',
            profile_id           TEXT NOT NULL DEFAULT '',
            suggested_opener     TEXT NOT NULL DEFAULT '',
            status               TEXT NOT NULL DEFAULT 'pending',
            dedupe_keys_json     TEXT NOT NULL DEFAULT '[]',
            created_at           TEXT NOT NULL,
            updated_at           TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sales_radar_status ON sales_radar_candidates(status, created_at DESC)")


def _clean_url(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if not re.match(r"^https?://", text, re.I):
        if re.match(r"^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/.*)?$", text):
            text = "https://" + text
        else:
            return ""
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return text[:600]


def normalize_channel(value: str) -> str:
    raw = (value or "").strip().lower()
    aliases = {
        "领英": "linkedin",
        "領英": "linkedin",
        "twitter": "x",
        "x.com": "x",
        "ig": "instagram",
        "insta": "instagram",
        "tt": "tiktok",
        "dy": "douyin",
        "抖音": "douyin",
        "yt": "youtube",
        "wa": "whatsapp",
        "mail": "email",
        "gmail": "email",
        "outlook": "email",
        "xhs": "xiaohongshu",
        "rednote": "xiaohongshu",
        "web": "website",
        "site": "website",
    }
    raw = aliases.get(raw, raw)
    return raw if raw in SALES_CHANNELS else "other"


def normalize_tier(value: str) -> str:
    raw = (value or "A").strip().upper()
    return raw if raw in SALES_TIERS else "A"


def normalize_stage(value: str) -> str:
    raw = (value or "new").strip().lower()
    return raw if raw in SALES_STAGES else "new"


def normalize_tags(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = re.split(r"[,，;\n]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x) for x in raw]
    else:
        items = []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        clean = item.strip()[:32]
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)
        if len(out) >= 12:
            break
    return out


def _contact_keys(keys: list[str]) -> list[str]:
    """Ignore legacy email-domain matches without rewriting existing customer data."""
    if not isinstance(keys, list):
        return []
    domains = {f"domain:{key.rsplit('@', 1)[1]}" for key in keys
               if isinstance(key, str) and key.startswith("email:") and "@" in key}
    return [key for key in keys if isinstance(key, str) and key not in domains]


def _phone_keys(*numbers: str) -> list[str]:
    keys = []
    for raw in numbers:
        digits = _NON_DIGIT_RE.sub("", str(raw or ""))
        if digits.startswith("00"):
            digits = digits[2:]
        if len(digits) >= 7:
            keys.append(f"tel:{digits}")
    return keys


def _stored_keys(row) -> list[str]:
    # Older rows stored only the last ten digits. Recover full keys from their original fields.
    try:
        keys = _contact_keys(json.loads(row["dedupe_keys_json"] or "[]"))
    except (ValueError, TypeError):
        keys = []
    numbers = [row[k] for k in ("phone", "whatsapp") if k in row.keys()]
    return list(dict.fromkeys([k for k in keys if not k.startswith("tel:")] + _phone_keys(*numbers)))


def compute_dedupe_keys(
    *,
    email: str = "",
    whatsapp: str = "",
    phone: str = "",
    social_handle: str = "",
    channel: str = "",
    profile_url: str = "",
) -> list[str]:
    """Compute normalized cross-window contact keys to prevent duplicate outreach."""
    keys: list[str] = []
    seen: set[str] = set()

    def _add(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            keys.append(k)

    em = (email or "").strip().lower()
    if em and "@" in em:
        _add(f"email:{em}")

    for key in _phone_keys(whatsapp, phone):
        _add(key)

    handle = _HANDLE_CLEAN_RE.sub("", (social_handle or "").strip().lower())
    if handle and len(handle) >= 2:
        ch = normalize_channel(channel)
        _add(f"handle:{ch}:{handle}")

    purl = _clean_url(profile_url)
    if purl:
        parsed = urlparse(purl)
        host = parsed.netloc.lower().removeprefix("www.")
        path = parsed.path.rstrip("/").lower()
        if host and path and path != "/":
            _add(f"url:{host}{path}")
        elif host and host not in ("linkedin.com", "x.com", "twitter.com", "instagram.com", "tiktok.com", "youtube.com"):
            _add(f"domain:{host}")

    return _contact_keys(keys)


def _load_profile_map(conn) -> dict[str, dict[str, Any]]:
    rows = conn.execute("SELECT id, name, status, social_platform FROM profiles").fetchall()
    return {
        str(r["id"]): {
            "id": str(r["id"]),
            "name": str(r["name"] or ""),
            "status": str(r["status"] or "stopped"),
            "social_platform": str(r["social_platform"] or ""),
        }
        for r in rows
    }


def _parse_iso(iso_str: str) -> datetime | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _hours_since(iso_str: str) -> float | None:
    dt = _parse_iso(iso_str)
    if dt is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0)


def _is_overdue(iso_str: str, stage: str) -> bool:
    if not iso_str or stage in ("won", "lost"):
        return False
    dt = _parse_iso(iso_str)
    return bool(dt is not None and dt < datetime.now(timezone.utc))


def _compute_rhythm(
    *,
    stage: str,
    last_inbound_at: str,
    last_outbound_at: str,
    next_followup_at: str,
) -> tuple[str, bool, bool, bool, int]:
    """Return (rhythm_bucket, needs_reply, followup_48h, pending_icebreak, hours_waiting)."""
    if stage in ("won", "lost"):
        return "closed", False, False, False, 0

    in_dt = _parse_iso(last_inbound_at)
    out_dt = _parse_iso(last_outbound_at)

    if in_dt is not None and (out_dt is None or in_dt > out_dt):
        hrs = int(_hours_since(last_inbound_at) or 0)
        return "needs_reply", True, False, False, hrs

    out_hrs = _hours_since(last_outbound_at)
    due = _parse_iso(next_followup_at)
    if (due and due <= datetime.now(timezone.utc)) or (not due and out_hrs is not None and out_hrs >= 48.0):
        hrs = int(out_hrs if out_hrs is not None else (_hours_since(next_followup_at) or 0))
        return "followup_48h", False, True, False, hrs

    if stage in ("new", "to_contact") and out_dt is None:
        hrs = int(_hours_since(last_inbound_at) or 0)
        return "pending_icebreak", False, False, True, hrs

    hrs = int(out_hrs or 0)
    return "active", False, False, False, hrs


def _collapse_excerpt(text: str, limit: int = 320) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    return clean[:limit]


def _load_discovery_map(
    conn,
    lead_ids: list[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Attach structured Lead Discovery provenance (task, item type, post URL, reason) to leads."""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sales_comment_items'"
    ).fetchone()
    if not has_table:
        return {}, []

    params: tuple[Any, ...] = ()
    where = "WHERE i.state = 'accepted' AND i.lead_id IS NOT NULL"
    if lead_ids is not None:
        if not lead_ids:
            return {}, []
        placeholders = ",".join("?" for _ in lead_ids)
        where += f" AND i.lead_id IN ({placeholders})"
        params = tuple(lead_ids)

    rows = conn.execute(
        f"""
        SELECT i.lead_id, i.job_id, i.intent, i.reason, i.raw, i.created_at,
               j.name AS job_name, j.created_at AS job_created_at
        FROM sales_comment_items i
        LEFT JOIN sales_comment_jobs j ON j.id = i.job_id
        {where}
        ORDER BY i.id DESC
        """,
        params,
    ).fetchall()

    by_lead: dict[str, dict[str, Any]] = {}
    job_meta: dict[str, dict[str, Any]] = {}
    job_leads: dict[str, set[str]] = {}
    for r in rows:
        lid = str(r["lead_id"] or "")
        if not lid:
            continue
        jid = str(r["job_id"] or "")
        jname = str(r["job_name"] or "")
        if jid:
            job_leads.setdefault(jid, set()).add(lid)
            if jid not in job_meta:
                job_meta[jid] = {"id": jid, "name": jname or jid, "created_at": str(r["job_created_at"] or "")}
        try:
            raw = json.loads(r["raw"] or "{}")
            if not isinstance(raw, dict):
                raw = {}
        except Exception:  # noqa: BLE001
            raw = {}
        if lid not in by_lead:
            item_type = str(raw.get("item_type") or "comment")
            if item_type not in ("post_author", "comment"):
                item_type = "comment"
            post_url = _clean_url(str(raw.get("comment_url") or raw.get("source_url") or ""))
            by_lead[lid] = {
                "job_id": jid,
                "job_name": jname,
                "job_ids": [jid] if jid else [],
                "item_type": item_type,
                "intent": str(r["intent"] or ""),
                "reason": str(r["reason"] or ""),
                "excerpt": _collapse_excerpt(str(raw.get("text") or ""), 400),
                "post_url": post_url,
                "evidence_count": 1,
            }
        else:
            info = by_lead[lid]
            info["evidence_count"] += 1
            if jid and jid not in info["job_ids"]:
                info["job_ids"].append(jid)

    jobs = sorted(
        (
            {"id": jid, "name": meta["name"], "lead_count": len(job_leads.get(jid, ())), "created_at": meta["created_at"]}
            for jid, meta in job_meta.items()
        ),
        key=lambda x: x["created_at"],
        reverse=True,
    )
    return by_lead, [{"id": j["id"], "name": j["name"], "lead_count": j["lead_count"]} for j in jobs]


def _serialize_lead(
    row,
    profile_map: dict[str, dict[str, Any]],
    conflicts_map: dict[str, list[dict[str, Any]]] | None = None,
    discovery_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pid = str(row["profile_id"] or "")
    pinfo = profile_map.get(pid) or {}
    try:
        tags = json.loads(row["tags_json"] or "[]")
        if not isinstance(tags, list):
            tags = []
    except Exception:  # noqa: BLE001
        tags = []
    dedupe_keys = _stored_keys(row)
    try:
        raw_sig = row["signal_reasons_json"] if "signal_reasons_json" in row.keys() else "[]"
        signal_reasons = json.loads(raw_sig or "[]")
        if not isinstance(signal_reasons, list):
            signal_reasons = []
    except Exception:  # noqa: BLE001
        signal_reasons = []
    lid = str(row["id"])
    stage = str(row["stage"] or "new")
    next_fu = str(row["next_followup_at"] or "")
    last_in = str(row["last_inbound_at"] or "") if "last_inbound_at" in row.keys() else ""
    last_out = str(row["last_outbound_at"] or "") if "last_outbound_at" in row.keys() else ""
    rhythm_bucket, needs_reply, followup_48h, pending_icebreak, hours_waiting = _compute_rhythm(
        stage=stage,
        last_inbound_at=last_in,
        last_outbound_at=last_out,
        next_followup_at=next_fu,
    )
    conflicts = (conflicts_map or {}).get(lid, [])
    disc = (discovery_map or {}).get(lid) or {}
    source_ref = str(row["source_ref"] or "")
    post_url = disc.get("post_url") or (_clean_url(source_ref) if source_ref.startswith(("http://", "https://")) else "")
    return {
        "id": lid,
        "name": str(row["name"] or ""),
        "company": str(row["company"] or ""),
        "role_title": str(row["role_title"] or ""),
        "channel": str(row["channel"] or "other"),
        "social_handle": str(row["social_handle"] or ""),
        "profile_url": str(row["profile_url"] or ""),
        "conversation_url": str(row["conversation_url"] or ""),
        "email": str(row["email"] or ""),
        "whatsapp": str(row["whatsapp"] or ""),
        "phone": str(row["phone"] or ""),
        "country": str(row["country"] or ""),
        "followers_count": int(row["followers_count"] or 0),
        "intent_tier": str(row["intent_tier"] or "A"),
        "stage": stage,
        "estimated_value": float(row["estimated_value"] or 0.0),
        "currency": str(row["currency"] or "USD"),
        "tags": tags,
        "signal_reasons": signal_reasons,
        "owner": str(row["owner"] or ""),
        "profile_id": pid,
        "profile_name": pinfo.get("name", ""),
        "profile_status": pinfo.get("status", ""),
        "source_type": str(row["source_type"] or "manual"),
        "source_ref": source_ref,
        "discovery_job_id": str(disc.get("job_id") or ""),
        "discovery_job_name": str(disc.get("job_name") or ""),
        "discovery_job_ids": list(disc.get("job_ids") or []),
        "discovery_item_type": str(disc.get("item_type") or ("post_author" if row["source_type"] == "post_author" else "comment" if row["source_type"] == "comment" else "")),
        "discovery_intent": str(disc.get("intent") or ""),
        "discovery_reason": str(disc.get("reason") or (signal_reasons[0] if signal_reasons else "")),
        "discovery_excerpt": str(disc.get("excerpt") or ""),
        "discovery_post_url": post_url,
        "discovery_evidence_count": int(disc.get("evidence_count") or 0),
        "last_message_snippet": str(row["last_message_snippet"] or ""),
        "next_followup_at": next_fu,
        "overdue": _is_overdue(next_fu, stage),
        "last_contacted_at": str(row["last_contacted_at"] or ""),
        "last_inbound_at": last_in,
        "last_outbound_at": last_out,
        "rhythm_bucket": rhythm_bucket,
        "needs_reply": needs_reply,
        "followup_48h": followup_48h,
        "pending_icebreak": pending_icebreak,
        "hours_waiting": hours_waiting,
        "contact_count": int(row["contact_count"] or 0),
        "notes": str(row["notes"] or ""),
        "dedupe_keys": dedupe_keys,
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def _contact_match(row, key: str, profile_map) -> dict[str, Any]:
    pid = str(row["profile_id"] or "")
    return {
        "lead_id": str(row["id"]),
        "name": str(row["name"] or ""),
        "channel": str(row["channel"] or ""),
        "stage": str(row["stage"] or ""),
        "profile_id": pid,
        "profile_name": (profile_map.get(pid) or {}).get("name", ""),
        "matched_key": key,
        "last_contacted_at": str(row["last_contacted_at"] or ""),
    }


def _build_conflicts_map(rows, profile_map: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    key_to_rows: dict[str, list[Any]] = {}
    parsed_keys: dict[str, list[str]] = {}
    for r in rows:
        lid = str(r["id"])
        keys = _stored_keys(r)
        parsed_keys[lid] = keys
        for k in keys:
            key_to_rows.setdefault(str(k), []).append(r)

    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        lid = str(r["id"])
        seen_other: set[str] = set()
        hits: list[dict[str, Any]] = []
        for k in parsed_keys.get(lid, []):
            for other in key_to_rows.get(k, []):
                oid = str(other["id"])
                if oid == lid or oid in seen_other:
                    continue
                seen_other.add(oid)
                hits.append(_contact_match(other, k, profile_map))
        if hits:
            out[lid] = hits
    return out


def _matching_contacts(conn, keys: list[str], pmap, exclude_id: str) -> list[dict[str, Any]]:
    """Only materialize possible matches. Verify legacy phone suffixes against the original fields."""
    if not keys:
        return []
    phones = [key[4:] for key in keys if key.startswith("tel:")]
    lookups = set(keys)
    lookups.update("tel:" + number[-10:] for number in phones if len(number) > 10)
    candidates = conn.execute(
        """
        SELECT id, name, channel, stage, profile_id, last_contacted_at, dedupe_keys_json, phone, whatsapp
        FROM sales_leads
        WHERE id != ? AND (
            EXISTS (
                SELECT 1 FROM json_each(CASE WHEN json_valid(dedupe_keys_json) THEN dedupe_keys_json ELSE '[]' END)
                WHERE value IN (SELECT value FROM json_each(?))
            )
            OR (? AND (phone != '' OR whatsapp != '')
                AND (NOT json_valid(dedupe_keys_json) OR instr(dedupe_keys_json, '"tel:') = 0))
        )
        ORDER BY updated_at DESC, created_at DESC
        """,
        (exclude_id, json.dumps(sorted(lookups)), bool(phones)),
    )
    matches = []
    for other in candidates:
        other_keys = set(_stored_keys(other))
        key = next((k for k in keys if k in other_keys), None)
        if key is not None:
            matches.append(_contact_match(other, key, pmap))
    return matches


def find_conflicts_for_keys(dedupe_keys: list[str], *, exclude_lead_id: str = "") -> list[dict[str, Any]]:
    if not dedupe_keys:
        return []
    with db.session() as conn:
        _ensure_tables(conn)
        return _matching_contacts(conn, sorted(_contact_keys(dedupe_keys)), _load_profile_map(conn), exclude_lead_id)


def list_leads(
    *,
    q: str = "",
    channel: str = "",
    tier: str = "",
    stage: str = "",
    profile_id: str = "",
    job_id: str = "",
    overdue_only: bool = False,
    rhythm: str = "",
) -> dict[str, Any]:
    query = (q or "").strip().lower()
    ch_filter = (channel or "").strip().lower()
    tier_filter = (tier or "").strip().upper()
    stage_filter = (stage or "").strip().lower()
    pid_filter = (profile_id or "").strip()
    job_filter = (job_id or "").strip()
    rhythm_filter = (rhythm or "").strip().lower()

    with db.session() as conn:
        _ensure_tables(conn)
        pmap = _load_profile_map(conn)
        rows = conn.execute("SELECT * FROM sales_leads ORDER BY updated_at DESC, created_at DESC").fetchall()
        discovery_map, discovery_jobs = _load_discovery_map(conn)
        radar_pending = int(
            conn.execute("SELECT COUNT(*) FROM sales_radar_candidates WHERE status = 'pending'").fetchone()[0]
        )

    conflicts_map = _build_conflicts_map(rows, pmap)
    all_items = [_serialize_lead(r, pmap, conflicts_map, discovery_map) for r in rows]

    today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    by_stage = {s: 0 for s in SALES_STAGES}
    by_channel: dict[str, int] = {}
    today_new = 0
    tier_s = 0
    overdue_cnt = 0
    needs_reply_cnt = 0
    followup_48h_cnt = 0
    pending_icebreak_cnt = 0
    pipeline_value = 0.0
    won_value = 0.0
    conflict_leads = 0
    for it in all_items:
        by_stage[it["stage"]] = by_stage.get(it["stage"], 0) + 1
        by_channel[it["channel"]] = by_channel.get(it["channel"], 0) + 1
        if it["created_at"].startswith(today_prefix):
            today_new += 1
        if it["intent_tier"] == "S" and it["stage"] != "lost":
            tier_s += 1
        if it["overdue"]:
            overdue_cnt += 1
        if it["needs_reply"]:
            needs_reply_cnt += 1
        if it["followup_48h"]:
            followup_48h_cnt += 1
        if it["pending_icebreak"]:
            pending_icebreak_cnt += 1
        if it["conflict_count"] > 0:
            conflict_leads += 1
        if it["stage"] == "won":
            won_value += it["estimated_value"]
        elif it["stage"] != "lost":
            pipeline_value += it["estimated_value"]

    total_all = len(all_items)
    won_count = by_stage.get("won", 0)
    conversion_rate = round((won_count / total_all) * 100.0, 1) if total_all else 0.0

    filtered: list[dict[str, Any]] = []
    for it in all_items:
        if ch_filter and it["channel"] != ch_filter:
            continue
        if tier_filter and it["intent_tier"] != tier_filter:
            continue
        if stage_filter and it["stage"] != stage_filter:
            continue
        if pid_filter and it["profile_id"] != pid_filter:
            continue
        if job_filter and job_filter not in (it.get("discovery_job_ids") or []):
            continue
        if overdue_only and not (it["overdue"] or it["followup_48h"]):
            continue
        if rhythm_filter:
            if rhythm_filter == "needs_reply" and not it["needs_reply"]:
                continue
            elif rhythm_filter == "followup_48h" and not it["followup_48h"]:
                continue
            elif rhythm_filter in ("pending_icebreak", "outreach_queue") and not it["pending_icebreak"]:
                continue
        if query:
            hay = " ".join([
                it["name"], it["company"], it["role_title"], it["social_handle"],
                it["email"], it["whatsapp"], it["phone"], it["country"],
                it["profile_name"], it["owner"], it["last_message_snippet"],
                it["notes"], it["discovery_job_name"], it["discovery_reason"],
                it["discovery_excerpt"], " ".join(it["tags"]), " ".join(it["signal_reasons"]),
            ]).lower()
            if query not in hay:
                continue
        filtered.append(it)

    # Action-first priority: needs_reply -> followup_48h -> pending_icebreak -> active -> closed
    rhythm_rank = {"needs_reply": 0, "followup_48h": 1, "pending_icebreak": 2, "active": 3, "closed": 4}
    tier_rank = {"S": 0, "A": 1, "B": 2, "C": 3}
    filtered.sort(key=lambda x: x["updated_at"], reverse=True)
    filtered.sort(
        key=lambda x: (
            rhythm_rank.get(x["rhythm_bucket"], 5),
            0 if x["overdue"] else 1,
            tier_rank.get(x["intent_tier"], 9),
        )
    )

    return {
        "items": filtered,
        "discovery_jobs": discovery_jobs,
        "summary": {
            "total": total_all,
            "today_new": today_new,
            "tier_s": tier_s,
            "overdue": overdue_cnt,
            "needs_reply": needs_reply_cnt,
            "followup_48h": followup_48h_cnt,
            "pending_icebreak": pending_icebreak_cnt,
            "radar_pending": radar_pending,
            "chatting": by_stage.get("chatting", 0),
            "quoted_or_negotiating": by_stage.get("quoted", 0) + by_stage.get("negotiating", 0),
            "won": won_count,
            "conversion_rate": conversion_rate,
            "pipeline_value": round(pipeline_value, 2),
            "won_value": round(won_value, 2),
            "conflict_leads": conflict_leads,
            "by_stage": by_stage,
            "by_channel": by_channel,
        },
    }


def get_lead(lead_id: str) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_tables(conn)
        row = conn.execute("SELECT * FROM sales_leads WHERE id = ?", (lead_id,)).fetchone()
        if row is None:
            raise KeyError("未找到该线索")
        pmap = _load_profile_map(conn)
        keys = _stored_keys(row)
        conflicts = _matching_contacts(conn, keys, pmap, lead_id)
        # List and detail both group by first matching key, then by most recent lead.
        conflicts.sort(key=lambda hit: keys.index(hit["matched_key"]))
        act_rows = conn.execute(
            "SELECT * FROM sales_activities WHERE lead_id = ? ORDER BY created_at DESC LIMIT 80",
            (lead_id,),
        ).fetchall()
        discovery_map, _ = _load_discovery_map(conn, [lead_id])
    item = _serialize_lead(row, pmap, {lead_id: conflicts}, discovery_map)
    item["activities"] = [
        {
            "id": str(a["id"]),
            "lead_id": str(a["lead_id"]),
            "kind": str(a["kind"]),
            "direction": str(a["direction"]),
            "content": str(a["content"]),
            "profile_id": str(a["profile_id"] or ""),
            "profile_name": (pmap.get(str(a["profile_id"] or "")) or {}).get("name", ""),
            "meta": json.loads(a["meta_json"] or "{}"),
            "created_at": str(a["created_at"]),
        }
        for a in act_rows
    ]
    return item


def create_lead(payload: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_tables(conn)
        lead_id = _insert_lead(conn, payload)
    return get_lead(lead_id)


def _insert_lead(conn, payload: dict[str, Any]) -> str:
    name = str(payload.get("name") or "").strip()[:120]
    social_handle = str(payload.get("social_handle") or "").strip()[:100]
    email = str(payload.get("email") or "").strip()[:200]
    whatsapp = str(payload.get("whatsapp") or "").strip()[:60]
    phone = str(payload.get("phone") or "").strip()[:60]
    if not name:
        name = social_handle.lstrip("@") or (email.split("@")[0] if "@" in email else "") or whatsapp or phone
    if not name:
        raise ValueError("请至少填写客户姓名、社媒账号、邮箱或 WhatsApp 中的一项")

    channel = normalize_channel(str(payload.get("channel") or "linkedin"))
    profile_url = _clean_url(str(payload.get("profile_url") or ""))
    conversation_url = _clean_url(str(payload.get("conversation_url") or ""))
    if payload.get("source_type") != "comment":
        conversation_url = conversation_url or profile_url
    tier = normalize_tier(str(payload.get("intent_tier") or "A"))
    stage = normalize_stage(str(payload.get("stage") or "new"))
    tags = normalize_tags(payload.get("tags"))
    try:
        followers = max(0, int(payload.get("followers_count") or 0))
    except (TypeError, ValueError):
        followers = 0
    try:
        est_val = max(0.0, float(payload.get("estimated_value") or 0.0))
    except (TypeError, ValueError):
        est_val = 0.0

    dedupe_keys = compute_dedupe_keys(
        email=email,
        whatsapp=whatsapp,
        phone=phone,
        social_handle=social_handle,
        channel=channel,
        profile_url=profile_url,
    )
    signal_reasons = normalize_tags(payload.get("signal_reasons"))
    now = db.now()
    lead_id = f"sl_{uuid.uuid4().hex[:12]}"
    pid = str(payload.get("profile_id") or "").strip()
    snippet = str(payload.get("last_message_snippet") or "").strip()
    last_inbound = str(payload.get("last_inbound_at") or "").strip()
    last_outbound = str(payload.get("last_outbound_at") or "").strip()
    if not last_inbound and not last_outbound and snippet and stage not in ("new", "to_contact"):
        last_inbound = now

    try:
        contact_count = max(0, int(payload.get("contact_count") or 0))
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("联系次数无效") from exc
    if contact_count > 2**63 - 1:
        raise ValueError("联系次数无效")
    if pid:
        exists = conn.execute("SELECT 1 FROM profiles WHERE id = ?", (pid,)).fetchone()
        if exists is None:
            pid = ""
    conn.execute(
        """
        INSERT INTO sales_leads (
            id, name, company, role_title, channel, social_handle, profile_url, conversation_url,
            email, whatsapp, phone, country, followers_count, intent_tier, stage, estimated_value,
            currency, tags_json, signal_reasons_json, owner, profile_id, source_type, source_ref,
            last_message_snippet, next_followup_at, last_contacted_at, last_inbound_at, last_outbound_at,
            contact_count, notes, dedupe_keys_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            lead_id,
            name,
            str(payload.get("company") or "").strip()[:120],
            str(payload.get("role_title") or "").strip()[:120],
            channel,
            social_handle,
            profile_url,
            conversation_url,
            email,
            whatsapp,
            phone,
            str(payload.get("country") or "").strip()[:60],
            followers,
            tier,
            stage,
            est_val,
            str(payload.get("currency") or "USD").strip().upper()[:8] or "USD",
            json.dumps(tags, ensure_ascii=False),
            json.dumps(signal_reasons, ensure_ascii=False),
            str(payload.get("owner") or "").strip()[:60],
            pid,
            str(payload.get("source_type") or "manual").strip()[:32],
            str(payload.get("source_ref") or "").strip()[:200],
            snippet[:1000],
            str(payload.get("next_followup_at") or "").strip()[:40],
            str(payload.get("last_contacted_at") or "").strip()[:40],
            last_inbound,
            last_outbound,
            contact_count,
            str(payload.get("notes") or "").strip()[:2000],
            json.dumps(dedupe_keys, ensure_ascii=False),
            now,
            now,
        ),
    )
    if snippet:
        # A profile bio or a source post is context, not a message from the customer.
        incoming, outgoing = _parse_iso(last_inbound), _parse_iso(last_outbound)
        direction = "internal"
        if outgoing:
            direction = "outbound"
        if incoming and (not outgoing or incoming > outgoing):
            direction = "inbound"
        kind = "note" if direction == "internal" else ("email" if channel == "email" else "dm")
        conn.execute(
            """
            INSERT INTO sales_activities(id, lead_id, kind, direction, content, profile_id, meta_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, '{}', ?)
            """,
            (f"sa_{uuid.uuid4().hex[:12]}", lead_id, kind, direction,
             snippet[:1000], pid, now),
        )
    conn.execute(
        "INSERT INTO logs(actor, action, target_id, detail, created_at) VALUES ('local', 'sales.lead.create', ?, ?, ?)",
        (pid or None, json.dumps({"lead_id": lead_id, "channel": channel, "tier": tier}), now),
    )
    return lead_id


def update_lead(lead_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with db.session() as conn:
        _ensure_tables(conn)
        row = conn.execute("SELECT * FROM sales_leads WHERE id = ?", (lead_id,)).fetchone()
        if row is None:
            raise KeyError("未找到该线索")

        cur = dict(row)
        str_fields = {
            "name": 120,
            "company": 120,
            "role_title": 120,
            "social_handle": 100,
            "email": 200,
            "whatsapp": 60,
            "phone": 60,
            "country": 60,
            "owner": 60,
            "last_message_snippet": 1000,
            "next_followup_at": 40,
            "notes": 2000,
        }
        for k, limit in str_fields.items():
            if k in payload and payload[k] is not None:
                cur[k] = str(payload[k]).strip()[:limit]
        if not cur["name"]:
            raise ValueError("客户姓名不能为空")

        if "channel" in payload:
            cur["channel"] = normalize_channel(str(payload["channel"] or ""))
        if "intent_tier" in payload:
            cur["intent_tier"] = normalize_tier(str(payload["intent_tier"] or ""))
        old_stage = cur["stage"]
        if "stage" in payload:
            cur["stage"] = normalize_stage(str(payload["stage"] or ""))
        if "profile_url" in payload:
            cur["profile_url"] = _clean_url(str(payload["profile_url"] or ""))
        if "conversation_url" in payload:
            cur["conversation_url"] = _clean_url(str(payload["conversation_url"] or ""))
        if "followers_count" in payload:
            try:
                cur["followers_count"] = max(0, int(payload["followers_count"] or 0))
            except (TypeError, ValueError):
                pass
        if "estimated_value" in payload:
            try:
                cur["estimated_value"] = max(0.0, float(payload["estimated_value"] or 0.0))
            except (TypeError, ValueError):
                pass
        if "currency" in payload and payload["currency"]:
            cur["currency"] = str(payload["currency"]).strip().upper()[:8]
        if "tags" in payload:
            cur["tags_json"] = json.dumps(normalize_tags(payload["tags"]), ensure_ascii=False)
        if "profile_id" in payload:
            pid = str(payload["profile_id"] or "").strip()
            if pid:
                exists = conn.execute("SELECT 1 FROM profiles WHERE id = ?", (pid,)).fetchone()
                cur["profile_id"] = pid if exists is not None else ""
            else:
                cur["profile_id"] = ""

        dedupe_keys = compute_dedupe_keys(
            email=cur["email"],
            whatsapp=cur["whatsapp"],
            phone=cur["phone"],
            social_handle=cur["social_handle"],
            channel=cur["channel"],
            profile_url=cur["profile_url"],
        )
        now = db.now()
        conn.execute(
            """
            UPDATE sales_leads SET
                name=?, company=?, role_title=?, channel=?, social_handle=?, profile_url=?, conversation_url=?,
                email=?, whatsapp=?, phone=?, country=?, followers_count=?, intent_tier=?, stage=?,
                estimated_value=?, currency=?, tags_json=?, owner=?, profile_id=?, last_message_snippet=?,
                next_followup_at=?, notes=?, dedupe_keys_json=?, updated_at=?
            WHERE id=?
            """,
            (
                cur["name"], cur["company"], cur["role_title"], cur["channel"], cur["social_handle"],
                cur["profile_url"], cur["conversation_url"], cur["email"], cur["whatsapp"], cur["phone"],
                cur["country"], cur["followers_count"], cur["intent_tier"], cur["stage"],
                cur["estimated_value"], cur["currency"], cur["tags_json"], cur["owner"], cur["profile_id"],
                cur["last_message_snippet"], cur["next_followup_at"], cur["notes"],
                json.dumps(dedupe_keys, ensure_ascii=False), now, lead_id,
            ),
        )
        if cur["stage"] != old_stage:
            conn.execute(
                """
                INSERT INTO sales_activities(id, lead_id, kind, direction, content, profile_id, meta_json, created_at)
                VALUES (?, ?, 'stage_change', 'internal', ?, ?, ?, ?)
                """,
                (
                    f"sa_{uuid.uuid4().hex[:12]}",
                    lead_id,
                    f"阶段更新：{old_stage} → {cur['stage']}",
                    cur["profile_id"],
                    json.dumps({"from": old_stage, "to": cur["stage"]}),
                    now,
                ),
            )
    return get_lead(lead_id)


def delete_lead(lead_id: str) -> None:
    with db.session() as conn:
        _ensure_tables(conn)
        cur = conn.execute("DELETE FROM sales_leads WHERE id = ?", (lead_id,))
        if cur.rowcount == 0:
            raise KeyError("未找到该线索")
    db.log("sales.lead.delete", None, {"lead_id": lead_id})


def batch_update_leads(
    lead_ids: list[str],
    *,
    stage: str | None = None,
    intent_tier: str | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    clean_ids = [str(i).strip() for i in (lead_ids or []) if str(i).strip()]
    if not clean_ids:
        raise ValueError("请先勾选至少一条客户记录")
    patch: dict[str, Any] = {}
    if stage is not None and str(stage).strip():
        patch["stage"] = normalize_stage(str(stage))
    if intent_tier is not None and str(intent_tier).strip():
        patch["intent_tier"] = normalize_tier(str(intent_tier))
    if profile_id is not None:
        patch["profile_id"] = str(profile_id).strip()
    if not patch:
        raise ValueError("未指定要批量修改的字段")
    updated = 0
    for lid in dict.fromkeys(clean_ids):
        try:
            update_lead(lid, patch)
            updated += 1
        except KeyError:
            continue
    return {"updated": updated}


def batch_delete_leads(lead_ids: list[str]) -> dict[str, Any]:
    clean_ids = list(dict.fromkeys(str(i).strip() for i in (lead_ids or []) if str(i).strip()))
    if not clean_ids:
        raise ValueError("请先勾选至少一条客户记录")
    placeholders = ",".join("?" for _ in clean_ids)
    with db.session() as conn:
        _ensure_tables(conn)
        cur = conn.execute(f"DELETE FROM sales_leads WHERE id IN ({placeholders})", tuple(clean_ids))
        deleted = int(cur.rowcount or 0)
    db.log("sales.lead.batch_delete", None, {"count": deleted})
    return {"deleted": deleted}


def add_activity(
    lead_id: str,
    *,
    kind: str = "note",
    direction: str = "outbound",
    content: str = "",
    profile_id: str = "",
    next_followup_at: str | None = None,
    new_stage: str | None = None,
    meta: dict[str, Any] | None = None,
    window_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_kind = kind if kind in ACTIVITY_TYPES else "note"
    clean_dir = direction if direction in ("inbound", "outbound", "internal") else "outbound"
    clean_content = (content or "").strip()[:3000]
    if not clean_content:
        raise ValueError("跟进内容不能为空")
    now = db.now()
    act_id = f"sa_{uuid.uuid4().hex[:12]}"

    with db.session() as conn:
        _ensure_tables(conn)
        if window_source is not None:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM sales_leads WHERE id = ?", (lead_id,)).fetchone()
        if row is None:
            raise KeyError("未找到该线索")
        pid = (profile_id or str(row["profile_id"] or "")).strip()
        if window_source is not None:
            tab = str(window_source.get("target_id") or "").strip()
            url = str(window_source.get("url") or "").strip()
            thread = str(row["conversation_url"] or "")
            if (not tab or not url.startswith(("http://", "https://"))
                    or not profile_id or profile_id != row["profile_id"]
                    or thread != window_source.get("conversation_url")
                    or (thread and thread != row["profile_url"] and thread.rstrip("/") != url.rstrip("/"))):
                raise ValueError("窗口或客户会话已变化，请重新预览")
            if clean_kind != "note" or clean_dir != "internal" or new_stage or next_followup_at is not None:
                raise ValueError("窗口摘要只能保存为内部备注")
            meta = {"source": "window_preview", "target_id": tab, "url": url}
        conn.execute(
            """
            INSERT INTO sales_activities(id, lead_id, kind, direction, content, profile_id, meta_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (act_id, lead_id, clean_kind, clean_dir, clean_content, pid, json.dumps(meta or {}, ensure_ascii=False), now),
        )
        contact_bump = 1 if clean_kind in ("dm", "email", "call", "quote") else 0
        next_fu = str(next_followup_at).strip()[:40] if next_followup_at is not None else str(row["next_followup_at"] or "")
        stage = normalize_stage(new_stage) if new_stage else str(row["stage"])
        if contact_bump and stage in ("new", "to_contact"):
            stage = "chatting"
        last_contact = now if contact_bump else str(row["last_contacted_at"] or "")
        last_in = str(row["last_inbound_at"] or "") if "last_inbound_at" in row.keys() else ""
        last_out = str(row["last_outbound_at"] or "") if "last_outbound_at" in row.keys() else ""
        if clean_dir == "inbound" and clean_kind in ("dm", "email", "call", "quote"):
            last_in = now
        elif clean_dir == "outbound" and clean_kind in ("dm", "email", "call", "quote"):
            last_out = now
            # Renew the default reminder on reply. Keep manually scheduled dates.
            due = _parse_iso(next_fu)
            prev = _parse_iso(str(row["last_outbound_at"] or ""))
            auto_due = prev and due and abs((due - prev).total_seconds() - 48 * 3600) < 2
            if next_followup_at is None and (not due or auto_due):
                next_fu = (datetime.now(timezone.utc) + timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
        snippet = clean_content[:300] if clean_kind in ("dm", "email", "quote") else str(row["last_message_snippet"] or "")
        conn.execute(
            """
            UPDATE sales_leads
            SET stage=?, next_followup_at=?, last_contacted_at=?, last_inbound_at=?, last_outbound_at=?,
                contact_count=contact_count+?, last_message_snippet=?, updated_at=?
            WHERE id=?
            """,
            (stage, next_fu, last_contact, last_in, last_out, contact_bump, snippet, now, lead_id),
        )
    return get_lead(lead_id)


LEAD_CSV_FIELDS = (
    "id", "name", "company", "role_title", "channel", "social_handle", "intent_tier", "stage",
    "estimated_value", "currency", "followers_count", "email", "whatsapp", "phone", "country",
    "profile_name", "profile_url", "conversation_url", "discovery_job_name", "discovery_post_url",
    "discovery_reason", "tags", "owner", "next_followup_at", "last_contacted_at", "contact_count",
    "notes", "last_inbound_at", "last_outbound_at",
)


def export_leads_csv(
    *,
    ids: list[str] | None = None,
    q: str = "",
    channel: str = "",
    tier: str = "",
    stage: str = "",
    profile_id: str = "",
    job_id: str = "",
) -> str:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.DictWriter(buf, fieldnames=LEAD_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    id_set = {str(i).strip() for i in (ids or []) if str(i).strip()}
    items = list_leads(q=q, channel=channel, tier=tier, stage=stage, profile_id=profile_id, job_id=job_id)["items"]
    for item in items:
        if id_set and item["id"] not in id_set:
            continue
        writer.writerow({**item, "tags": ",".join(item["tags"])})
    return buf.getvalue()


def _serialize_radar_candidate(
    row, profile_map: dict[str, dict[str, Any]], leads_by_key: dict[str, list[Any]],
) -> dict[str, Any]:
    pid = str(row["profile_id"] or "")
    pinfo = profile_map.get(pid) or {}
    try:
        tags = json.loads(row["tags_json"] or "[]")
    except Exception:  # noqa: BLE001
        tags = []
    try:
        reasons = json.loads(row["signal_reasons_json"] or "[]")
    except Exception:  # noqa: BLE001
        reasons = []
    dkeys = _stored_keys(row)

    conflicts: list[dict[str, Any]] = []
    matched = set()
    for key in sorted(dkeys):
        for lead in leads_by_key.get(key, ()):
            if lead["id"] in matched:
                continue
            matched.add(lead["id"])
            pid_match = str(lead["profile_id"] or "")
            conflicts.append({
                "lead_id": lead["id"],
                "name": lead["name"],
                "stage": lead["stage"],
                "profile_id": pid_match,
                "profile_name": (profile_map.get(pid_match) or {}).get("name", ""),
                "matched_key": key,
            })
    return {
        "id": str(row["id"]),
        "name": str(row["name"] or ""),
        "company": str(row["company"] or ""),
        "role_title": str(row["role_title"] or ""),
        "channel": str(row["channel"] or "linkedin"),
        "social_handle": str(row["social_handle"] or ""),
        "profile_url": str(row["profile_url"] or ""),
        "conversation_url": str(row["conversation_url"] or ""),
        "email": str(row["email"] or ""),
        "whatsapp": str(row["whatsapp"] or ""),
        "followers_count": int(row["followers_count"] or 0),
        "estimated_value": float(row["estimated_value"] or 0.0),
        "intent_tier": str(row["intent_tier"] or "A"),
        "tags": tags if isinstance(tags, list) else [],
        "signal_reasons": reasons if isinstance(reasons, list) else [],
        "post_context": str(row["post_context"] or ""),
        "source_mode": str(row["source_mode"] or "keyword_comments"),
        "source_query": str(row["source_query"] or ""),
        "source_url": str(row["source_url"] or ""),
        "profile_id": pid,
        "profile_name": pinfo.get("name", ""),
        "suggested_opener": str(row["suggested_opener"] or ""),
        "status": str(row["status"] or "pending"),
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
        "created_at": str(row["created_at"] or ""),
    }


def save_radar_candidates(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Persist discovered high-value radar candidates, skipping duplicates already pending."""
    now = db.now()
    saved_ids: list[str] = []
    skipped_dup = 0
    with db.session() as conn:
        _ensure_tables(conn)
        existing_pending = conn.execute(
            "SELECT dedupe_keys_json, name, channel, whatsapp FROM sales_radar_candidates WHERE status = 'pending'"
        ).fetchall()
        seen_keys: set[str] = set()
        seen_names: set[tuple[str, str]] = set()
        for r in existing_pending:
            seen_names.add((str(r["channel"] or "").lower(), str(r["name"] or "").strip().lower()))
            seen_keys.update(_stored_keys(r))

        for raw in items:
            name = str(raw.get("name") or "").strip()[:120]
            if not name:
                continue
            ch = normalize_channel(str(raw.get("channel") or "linkedin"))
            purl = _clean_url(str(raw.get("profile_url") or ""))
            curl = _clean_url(str(raw.get("conversation_url") or "")) or purl
            email = str(raw.get("email") or "").strip()[:200]
            wa = str(raw.get("whatsapp") or "").strip()[:60]
            handle = str(raw.get("social_handle") or "").strip()[:100]
            dkeys = compute_dedupe_keys(
                email=email, whatsapp=wa, social_handle=handle, channel=ch, profile_url=purl,
            )
            name_sig = (ch, name.lower())
            if (dkeys and any(k in seen_keys for k in dkeys)) or (not dkeys and name_sig in seen_names):
                skipped_dup += 1
                continue
            seen_names.add(name_sig)
            for k in dkeys:
                seen_keys.add(k)

            cid = f"src_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO sales_radar_candidates (
                    id, name, company, role_title, channel, social_handle, profile_url, conversation_url,
                    email, whatsapp, followers_count, estimated_value, intent_tier, tags_json,
                    signal_reasons_json, post_context, source_mode, source_query, source_url,
                    profile_id, suggested_opener, status, dedupe_keys_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    cid,
                    name,
                    str(raw.get("company") or "").strip()[:120],
                    str(raw.get("role_title") or "").strip()[:120],
                    ch,
                    handle,
                    purl,
                    curl,
                    email,
                    wa,
                    max(0, int(raw.get("followers_count") or 0)),
                    max(0.0, float(raw.get("estimated_value") or 0.0)),
                    normalize_tier(str(raw.get("intent_tier") or "A")),
                    json.dumps(normalize_tags(raw.get("tags")), ensure_ascii=False),
                    json.dumps(normalize_tags(raw.get("signal_reasons")), ensure_ascii=False),
                    str(raw.get("post_context") or "").strip()[:1200],
                    str(raw.get("source_mode") or "keyword_comments").strip()[:40],
                    str(raw.get("source_query") or "").strip()[:200],
                    _clean_url(str(raw.get("source_url") or "")),
                    str(raw.get("profile_id") or "").strip(),
                    str(raw.get("suggested_opener") or "").strip()[:1200],
                    json.dumps(dkeys, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            saved_ids.append(cid)
    return {"saved": len(saved_ids), "skipped_duplicate": skipped_dup, "ids": saved_ids}


def list_radar_candidates(*, status: str = "pending", channel: str = "", tier: str = "") -> list[dict[str, Any]]:
    rows, _ = radar_page(status=status, channel=channel, tier=tier)
    return rows


def radar_page(*, status: str = "pending", channel: str = "", tier: str = "") -> tuple[list[dict[str, Any]], int]:
    """Fetch the first page and exact filtered count from the same SQLite snapshot."""
    st = (status or "pending").strip().lower()
    ch = (channel or "").strip().lower()
    ti = (tier or "").strip().upper()
    with db.session() as conn:
        _ensure_tables(conn)
        pmap = _load_profile_map(conn)
        where, params = ["status = ?"], [st]
        if ch:
            where.append("channel = ?")
            params.append(ch)
        if ti:
            where.append("intent_tier = ?")
            params.append(ti)
        rows = conn.execute(
            "SELECT *, COUNT(*) OVER () AS match_count FROM sales_radar_candidates WHERE " + " AND ".join(where)
            + " ORDER BY CASE intent_tier WHEN 'S' THEN 0 WHEN 'A' THEN 1 WHEN 'B' THEN 2 ELSE 3 END,"
            " followers_count DESC, created_at DESC, id LIMIT 120", params,
        ).fetchall()
        if not rows:
            return [], 0
        lead_rows = conn.execute(
            "SELECT id, name, stage, profile_id, phone, whatsapp, dedupe_keys_json FROM sales_leads"
        ).fetchall()
    leads_by_key: dict[str, list[Any]] = {}
    for lead in lead_rows:
        for key in _stored_keys(lead):
            leads_by_key.setdefault(key, []).append(lead)
    return [_serialize_radar_candidate(r, pmap, leads_by_key) for r in rows], int(rows[0]["match_count"])


def accept_radar_candidate(cand_id: str, *, profile_id: str = "", stage: str = "to_contact") -> dict[str, Any]:
    with db.session() as conn:
        _ensure_tables(conn)
        row = conn.execute("SELECT * FROM sales_radar_candidates WHERE id = ?", (cand_id,)).fetchone()
        if row is None:
            raise KeyError("未找到该候选客户")
        tags = json.loads(row["tags_json"] or "[]")
        reasons = json.loads(row["signal_reasons_json"] or "[]")
        pid = (profile_id or str(row["profile_id"] or "")).strip()
        notes_parts = []
        if row["post_context"]:
            notes_parts.append(f"【原帖/评论上下文】{row['post_context']}")
        if row["source_query"]:
            notes_parts.append(f"【找客来源】{row['source_query']}")
        if row["suggested_opener"]:
            notes_parts.append(f"【AI 建议破冰】{row['suggested_opener']}")
        payload = {
            "name": str(row["name"]),
            "company": str(row["company"] or ""),
            "role_title": str(row["role_title"] or ""),
            "channel": str(row["channel"] or "linkedin"),
            "social_handle": str(row["social_handle"] or ""),
            "profile_url": str(row["profile_url"] or ""),
            "conversation_url": str(row["conversation_url"] or row["profile_url"] or ""),
            "email": str(row["email"] or ""),
            "whatsapp": str(row["whatsapp"] or ""),
            "followers_count": int(row["followers_count"] or 0),
            "estimated_value": float(row["estimated_value"] or 0.0),
            "intent_tier": str(row["intent_tier"] or "A"),
            "stage": normalize_stage(stage),
            "tags": tags,
            "signal_reasons": reasons,
            "profile_id": pid,
            "source_type": f"radar:{row['source_mode']}",
            "source_ref": str(row["source_url"] or row["source_query"] or ""),
            "last_message_snippet": str(row["post_context"] or "")[:300],
            "notes": "\n".join(notes_parts),
        }
        conn.execute(
            "UPDATE sales_radar_candidates SET status = 'accepted', updated_at = ? WHERE id = ?",
            (db.now(), cand_id),
        )
    return create_lead(payload)


def skip_radar_candidate(cand_id: str) -> None:
    with db.session() as conn:
        _ensure_tables(conn)
        cur = conn.execute(
            "UPDATE sales_radar_candidates SET status = 'skipped', updated_at = ? WHERE id = ?",
            (db.now(), cand_id),
        )
        if cur.rowcount == 0:
            raise KeyError("未找到该候选客户")


def accept_batch_radar_candidates(*, tiers: tuple[str, ...] = ("S", "A"), profile_id: str = "") -> dict[str, Any]:
    pending = list_radar_candidates(status="pending")
    accepted = 0
    skipped_conflict = 0
    lead_ids: list[str] = []
    for c in pending:
        if tiers and c["intent_tier"] not in tiers:
            continue
        if c["conflict_count"] > 0:
            skipped_conflict += 1
            continue
        lead = accept_radar_candidate(c["id"], profile_id=profile_id or c["profile_id"], stage="to_contact")
        lead_ids.append(lead["id"])
        accepted += 1
    return {"accepted": accepted, "skipped_conflict": skipped_conflict, "lead_ids": lead_ids}
