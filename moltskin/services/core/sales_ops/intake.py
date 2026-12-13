"""High-value social lead intake: smart text parsing, scraper job import, CSV import & live window scan."""

from __future__ import annotations

import csv
import io
import json
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from .. import cdp, config, db
from . import comment_data, comment_intent, comment_store, store

_EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
_URL_RE = re.compile(r"https?://[^\s<>\"'()]+", re.I)
_PHONE_RE = re.compile(r"(?:\+\d{1,3}[\s-]?)?(?:\(?\d{2,4}\)?[\s-]?){2,4}\d{3,4}")
_HANDLE_RE = re.compile(r"(?<!\w)@([a-zA-Z0-9_.-]{2,32})")
_BUDGET_RE = re.compile(r"(?:\$|USD\s*|budget[:：\s]*\$?|预算[:：\s]*[¥$]?)(\d[\d,]*(?:\.\d+)?)\s*([kKmMwW万])?", re.I)
_FOLLOWER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([kKmMwW万])\s*(?:followers?|subs?|subscribers?|粉丝|关注)", re.I)

_HIGH_VALUE_KEYWORDS = (
    "ceo", "founder", "co-founder", "owner", "director", "vp", "head of", "buyer", "procurement",
    "wholesale", "distributor", "brand", "agency", "investor", "partner", "moq", "bulk", "oem", "odm",
    "quote", "quotation", "pricing", "partnership", "sponsor",
    "创始人", "合伙人", "采购", "品牌方", "总监", "批发", "代理", "报价", "定制", "合作", "预算", "高客单",
)


def _infer_channel_from_url(url: str) -> str:
    host = (urlparse(url).netloc or "").lower()
    if "linkedin." in host:
        return "linkedin"
    if "x.com" in host or "twitter." in host:
        return "x"
    if "instagram." in host:
        return "instagram"
    if "tiktok." in host:
        return "tiktok"
    if "douyin." in host:
        return "douyin"
    if "youtube." in host or "youtu.be" in host:
        return "youtube"
    if "wa.me" in host or "whatsapp." in host:
        return "whatsapp"
    if "xiaohongshu." in host or "xhslink." in host:
        return "xiaohongshu"
    if "mail.google." in host or "outlook." in host:
        return "email"
    return "website" if host else "other"


def _parse_scaled_number(raw_num: str, unit: str | None) -> float:
    val = float(raw_num.replace(",", ""))
    u = (unit or "").lower()
    if u == "k":
        val *= 1_000
    elif u in ("w", "万"):
        val *= 10_000
    elif u == "m":
        val *= 1_000_000
    return val


def score_high_value_tier(
    *,
    role_title: str = "",
    followers_count: int = 0,
    estimated_value: float = 0.0,
    text: str = "",
    has_direct_contact: bool = False,
) -> tuple[str, list[str]]:
    """Heuristic high-net-worth & high-intent scoring (S/A/B/C + auto tags)."""
    hay = f"{role_title} {text}".lower()
    score = 0
    tags: list[str] = []

    if estimated_value >= 5000:
        score += 4
        tags.append("高客单")
    elif estimated_value >= 1000:
        score += 2
        tags.append("有明确预算")

    if followers_count >= 50_000:
        score += 3
        tags.append("高粉垂类")
    elif followers_count >= 10_000:
        score += 2
        tags.append("万粉以上")

    decision_hits = [kw for kw in ("ceo", "founder", "owner", "director", "vp", "buyer", "procurement", "创始人", "采购", "总监", "品牌方") if kw in hay]
    if decision_hits:
        score += 3
        tags.append("决策人")

    intent_hits = [kw for kw in ("moq", "wholesale", "quote", "quotation", "bulk", "oem", "odm", "pricing", "partnership", "报价", "批发", "定制", "合作") if kw in hay]
    if intent_hits:
        score += 2
        tags.append("明确询盘")

    if has_direct_contact:
        score += 1

    if score >= 5:
        return "S", tags
    if score >= 3:
        return "A", tags
    if score >= 1:
        return "B", tags
    return "C", tags


def parse_lead_text(raw_text: str) -> dict[str, Any]:
    """Extract structured high-value lead fields from a pasted social bio, DM, or inquiry email."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("请粘贴客户主页简介、私信内容或询盘文本")

    emails = _EMAIL_RE.findall(text)
    urls = _URL_RE.findall(text)
    handles = _HANDLE_RE.findall(text)
    phones = [m.group(0).strip() for m in _PHONE_RE.finditer(text) if len(re.sub(r"\D", "", m.group(0))) >= 8]

    email = emails[0] if emails else ""
    profile_url = urls[0].rstrip(".,;)") if urls else ""
    channel = _infer_channel_from_url(profile_url) if profile_url else ("email" if email else "other")
    if "whatsapp" in text.lower() or "wa.me" in text.lower():
        channel = "whatsapp"
    elif "linkedin" in text.lower() and channel == "other":
        channel = "linkedin"
    elif any(k in text.lower() for k in ("instagram", "ig:")) and channel == "other":
        channel = "instagram"
    elif "tiktok" in text.lower() and channel == "other":
        channel = "tiktok"

    social_handle = f"@{handles[0]}" if handles else ""
    whatsapp = phones[0] if phones and ("whatsapp" in text.lower() or "wa" in text.lower()) else ""
    phone = phones[0] if phones and not whatsapp else (phones[1] if len(phones) > 1 else "")

    followers = 0
    fm = _FOLLOWER_RE.search(text)
    if fm:
        followers = int(_parse_scaled_number(fm.group(1), fm.group(2)))

    est_val = 0.0
    bm = _BUDGET_RE.search(text)
    if bm:
        est_val = _parse_scaled_number(bm.group(1), bm.group(2))

    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    role_title = ""
    company = ""
    name = ""
    if " - " in first_line or " | " in first_line or " · " in first_line:
        parts = [p.strip() for p in re.split(r"\s+[-|·]\s+", first_line) if p.strip()]
        if parts:
            name = parts[0][:60]
        if len(parts) >= 2:
            seg = parts[1]
            at_match = re.split(r"\s+(?:@|at)\s+", seg, maxsplit=1, flags=re.I)
            if len(at_match) == 2 and at_match[0].strip() and at_match[1].strip():
                role_title = at_match[0].strip()[:80]
                company = at_match[1].strip()[:80]
            else:
                role_title = seg[:80]
        if len(parts) >= 3 and not company:
            cand_comp = parts[2]
            if not (
                _FOLLOWER_RE.search(cand_comp)
                or _BUDGET_RE.search(cand_comp)
                or _EMAIL_RE.search(cand_comp)
                or _URL_RE.search(cand_comp)
            ):
                company = cand_comp[:80]
    else:
        name = (social_handle.lstrip("@") or (email.split("@")[0] if email else "") or first_line[:40]).strip()

    tier, auto_tags = score_high_value_tier(
        role_title=role_title,
        followers_count=followers,
        estimated_value=est_val,
        text=text,
        has_direct_contact=bool(email or whatsapp or phone or social_handle),
    )

    dedupe_keys = store.compute_dedupe_keys(
        email=email,
        whatsapp=whatsapp,
        phone=phone,
        social_handle=social_handle,
        channel=channel,
        profile_url=profile_url,
    )
    conflicts = store.find_conflicts_for_keys(dedupe_keys)

    return {
        "name": name,
        "company": company,
        "role_title": role_title,
        "channel": channel,
        "social_handle": social_handle,
        "profile_url": profile_url,
        "conversation_url": profile_url,
        "email": email,
        "whatsapp": whatsapp,
        "phone": phone,
        "followers_count": followers,
        "estimated_value": est_val,
        "intent_tier": tier,
        "tags": auto_tags,
        "last_message_snippet": text[:400],
        "conflicts": conflicts,
    }


def list_scraper_jobs_for_sales() -> list[dict[str, Any]]:
    """List existing scraper jobs with captured record counts so users can pull leads in 1 click."""
    with db.session() as conn:
        try:
            rows = conn.execute(
                """
                SELECT j.id, j.name, j.template_key, j.status, j.updated_at,
                       (SELECT COUNT(*) FROM scraper_records r WHERE r.job_id = j.id) AS record_count
                FROM scraper_jobs j
                ORDER BY j.updated_at DESC
                LIMIT 50
                """
            ).fetchall()
        except Exception:  # noqa: BLE001
            return []
    return [
        {
            "id": str(r["id"]),
            "name": str(r["name"] or ""),
            "template_key": str(r["template_key"] or ""),
            "status": str(r["status"] or ""),
            "record_count": int(r["record_count"] or 0),
            "updated_at": str(r["updated_at"] or ""),
        }
        for r in rows
    ]


def _pick_field(d: dict[str, Any], *keys: str) -> str:
    lower = {str(k).strip().lower(): v for k, v in d.items()}
    for k in keys:
        v = lower.get(k.lower())
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def import_from_scraper_job(
    job_id: str,
    *,
    profile_id: str = "",
    only_with_contact: bool = False,
    min_followers: int = 0,
    default_tier: str = "",
) -> dict[str, Any]:
    """Pull captured records from a `scraper_jobs` task into `sales_leads`, auto-deduplicating."""
    with db.session() as conn:
        store._ensure_tables(conn)
        job = conn.execute("SELECT id, name FROM scraper_jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            raise KeyError("未找到指定的数据采集任务")
        records = conn.execute(
            "SELECT id, source_url, profile_id, data_json FROM scraper_records WHERE job_id = ? ORDER BY captured_at DESC",
            (job_id,),
        ).fetchall()

    created = 0
    skipped_dup = 0
    skipped_filter = 0
    created_ids: list[str] = []
    comments = []

    for rec in records:
        try:
            data = json.loads(rec["data_json"] or "{}")
            if not isinstance(data, dict):
                data = {}
        except Exception:  # noqa: BLE001
            data = {}

        src_url = str(rec["source_url"] or "").strip()
        email = _pick_field(data, "email", "contact_email", "mail", "邮箱")
        whatsapp = _pick_field(data, "whatsapp", "wa", "whats_app")
        phone = _pick_field(data, "phone", "tel", "mobile", "电话")
        handle = _pick_field(data, "handle", "username", "author", "account", "social_handle", "账号")
        name = _pick_field(data, "name", "title", "nickname", "creator", "company", "姓名", "名称") or handle or email
        company = _pick_field(data, "company", "brand", "org", "公司")
        role_title = _pick_field(data, "role", "role_title", "job_title", "position", "bio", "职位")[:100]
        bio = _pick_field(data, "bio", "description", "summary", "snippet", "notes", "简介")
        raw_followers = _pick_field(data, "followers", "followers_count", "subscribers", "粉丝数")
        followers = 0
        if raw_followers:
            m = re.match(r"(\d+(?:\.\d+)?)\s*([kKmMwW万])?", raw_followers.replace(",", ""))
            if m:
                followers = int(_parse_scaled_number(m.group(1), m.group(2)))

        if not email and bio:
            em = _EMAIL_RE.findall(bio)
            if em:
                email = em[0]

        has_contact = bool(email or whatsapp or phone or handle or src_url)
        if only_with_contact and not (email or whatsapp or phone):
            skipped_filter += 1
            continue
        if min_followers > 0 and followers < min_followers:
            skipped_filter += 1
            continue
        if comment_data.is_comment(data, src_url):
            # This existing explicit import keeps all selected rows. Unlike a profile,
            # a post URL never identifies an individual commenter.
            try:
                info = dict(data, company=company, role_title=role_title, email=email, whatsapp=whatsapp,
                            phone=phone, followers_count=followers)
                comments.append(comment_data.normalize(
                    info, source_url=data.get("post_url") or src_url,
                    profile_id=profile_id or str(rec["profile_id"] or ""),
                ))
            except ValueError:
                skipped_filter += 1
            continue
        if not name and not has_contact:
            skipped_filter += 1
            continue

        channel = store.normalize_channel(_pick_field(data, "platform", "channel") or _infer_channel_from_url(src_url))
        dkeys = store.compute_dedupe_keys(
            email=email,
            whatsapp=whatsapp,
            phone=phone,
            social_handle=handle,
            channel=channel,
            profile_url=src_url,
        )
        if dkeys and store.find_conflicts_for_keys(dkeys):
            skipped_dup += 1
            continue

        auto_tier, auto_tags = score_high_value_tier(
            role_title=role_title,
            followers_count=followers,
            text=f"{bio} {company}",
            has_direct_contact=bool(email or whatsapp or phone),
        )
        tier = store.normalize_tier(default_tier) if default_tier else auto_tier
        lead = store.create_lead({
            "name": name or "采集线索",
            "company": company,
            "role_title": role_title,
            "channel": channel,
            "social_handle": handle,
            "profile_url": src_url,
            "conversation_url": src_url,
            "email": email,
            "whatsapp": whatsapp,
            "phone": phone,
            "followers_count": followers,
            "intent_tier": tier,
            "stage": "to_contact",
            "tags": [*auto_tags, "采集导入"],
            "profile_id": profile_id or str(rec["profile_id"] or ""),
            "source_type": "scraper",
            "source_ref": f"{job_id}:{rec['id']}",
            "last_message_snippet": bio[:400],
        })
        created += 1
        created_ids.append(lead["id"])

    appended = 0
    if comments:
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            comment_store.ensure_tables(conn)
            writer = comment_store.LeadWriter(conn)
            for item in comments:
                rule = comment_intent.local_decision(item["text"])
                if rule.state != "accepted":
                    rule = comment_intent.Decision("accepted", "采集导入", "手工从采集任务导入，购买意向未核实。", "manual")
                lead_id, effect = comment_store.import_comment(writer, item, rule, default_tier or "B")
                if effect == "created":
                    created_ids.append(lead_id)
                    created += 1
                elif effect == "appended":
                    appended += 1
                else:
                    skipped_dup += 1
    return {
        "job_id": job_id,
        "job_name": str(job["name"] or ""),
        "scanned": len(records),
        "created": created,
        "appended": appended,
        "skipped_duplicate": skipped_dup,
        "skipped_filtered": skipped_filter,
        "lead_ids": created_ids,
    }


def import_leads_csv(raw: bytes | str, *, profile_id: str = "") -> dict[str, Any]:
    if isinstance(raw, bytes):
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("线索 CSV 过大（上限 5 MB）")
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            raise ValueError("无法识别 CSV 编码，请使用 UTF-8 保存")
    else:
        text = raw.lstrip("\ufeff")

    if not text.strip():
        raise ValueError("CSV 内容为空")

    try:
        return _import_csv_rows(csv.DictReader(io.StringIO(text, newline=""), strict=True), profile_id)
    except csv.Error as exc:
        raise ValueError(f"CSV 格式无效：{exc}") from exc


def _import_csv_rows(reader: csv.DictReader, profile_id: str) -> dict[str, Any]:
    if not reader.fieldnames:
        raise ValueError("未检测到 CSV 表头")

    exported = set(store.LEAD_CSV_FIELDS).difference(("last_inbound_at", "last_outbound_at")).issubset(reader.fieldnames)
    created = skipped_dup = skipped_empty = invalid = similar_phone = total = 0
    errors = []
    with db.session() as conn:
        store._ensure_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT dedupe_keys_json, phone, whatsapp FROM sales_leads")
        known = {k for r in existing for k in store._stored_keys(r)}
        suffixes = {k[-10:] for k in known if k.startswith("tel:")}
        for total, row in enumerate(reader, start=1):
            if total > 3000:
                continue
            try:
                name = _pick_field(row, "name", "姓名", "客户名称", "nickname", "contact")
                email = _pick_field(row, "email", "邮箱", "mail")
                whatsapp = _pick_field(row, "whatsapp", "wa")
                phone = _pick_field(row, "phone", "电话", "mobile")
                handle = _pick_field(row, "social_handle", "handle", "账号", "username")
                purl = _pick_field(row, "profile_url", "url", "主页", "link")
                curl = _pick_field(row, "conversation_url", "chat_url", "会话链接") or purl
                if None in row:
                    raise ValueError("列数与表头不一致")
                if not any((name, email, whatsapp, phone, handle)):
                    skipped_empty += 1
                    continue

                ch = store.normalize_channel(_pick_field(row, "channel", "platform", "渠道") or _infer_channel_from_url(purl))
                dkeys = store.compute_dedupe_keys(
                    email=email, whatsapp=whatsapp, phone=phone, social_handle=handle, channel=ch, profile_url=purl
                )
                if known.intersection(dkeys):
                    skipped_dup += 1
                    continue

                company = _pick_field(row, "company", "公司")
                role_title = _pick_field(row, "role_title", "role", "职位", "title")
                notes = _pick_field(row, "notes", "remark", "备注")
                raw_val = _pick_field(row, "estimated_value", "budget", "预估金额", "客单")
                currency = _pick_field(row, "currency", "币种", "货币").upper()
                amount = raw_val
                prefix = re.match(r"^([A-Za-z]{3}|[$€£¥])\s*", raw_val)
                if prefix:
                    symbol = prefix[1].upper()
                    code = {"$": currency or "USD", "€": "EUR", "£": "GBP", "¥": currency or "CNY"}.get(symbol, symbol)
                    if currency and code != currency:
                        raise ValueError("币种不一致")
                    currency = code
                    amount = raw_val[prefix.end():]
                if "," in amount:
                    if not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", amount):
                        raise ValueError("金额格式不明确")
                    amount = amount.replace(",", "")
                est_val = float(amount) if raw_val else 0.0
                if not math.isfinite(est_val) or est_val < 0:
                    raise ValueError("金额无效")
                followers = int(_pick_field(row, "followers_count", "粉丝数量", "粉丝数").replace(",", "") or 0)
                count = int(_pick_field(row, "contact_count", "联系次数") or 0)
                if not (0 <= count <= 2**63 - 1 and 0 <= followers <= 2**63 - 1):
                    raise ValueError("计数超出范围")
                dates = {key: _pick_field(row, key, label) for key, label in (
                    ("next_followup_at", "下次跟进时间"), ("last_contacted_at", "上次联系时间"),
                    ("last_inbound_at", "上次来信时间"), ("last_outbound_at", "上次回复时间"),
                )}
                if any(v and (len(v) > 40 or not store._parse_iso(v)) for v in dates.values()):
                    raise ValueError("日期无效")
                raw_tier = _pick_field(row, "intent_tier", "tier", "意向度", "评级")
                auto_tier, auto_tags = score_high_value_tier(
                    role_title=role_title, estimated_value=est_val, followers_count=followers, text=f"{company} {notes}",
                    has_direct_contact=bool(email or whatsapp or phone),
                )
                extra_tags = store.normalize_tags(_pick_field(row, "tags", "标签"))
                store._insert_lead(conn, {
                    "name": name or handle or email,
                    "company": company,
                    "role_title": role_title,
                    "channel": ch,
                    "social_handle": handle,
                    "profile_url": purl,
                    "conversation_url": curl,
                    "email": email,
                    "whatsapp": whatsapp,
                    "phone": phone,
                    "country": _pick_field(row, "country", "国家"),
                    "intent_tier": store.normalize_tier(raw_tier) if raw_tier else auto_tier,
                    "stage": store.normalize_stage(_pick_field(row, "stage", "阶段") or "new"),
                    "estimated_value": est_val,
                    "tags": extra_tags if exported else [*extra_tags, *auto_tags],
                    "currency": currency or "USD",
                    "followers_count": followers,
                    "contact_count": count,
                    **dates,
                    "owner": _pick_field(row, "owner", "负责人"),
                    "profile_id": profile_id,
                    "source_type": "csv",
                    "notes": notes,
                })
                if any(k.startswith("tel:") and k[-10:] in suffixes for k in dkeys):
                    similar_phone += 1
                known.update(dkeys)
                suffixes.update(k[-10:] for k in dkeys if k.startswith("tel:"))
                created += 1
            except (ValueError, OverflowError):
                invalid += 1
                if len(errors) < 10:
                    errors.append(reader.line_num)
    return {
        "total": total, "created": created, "skipped_duplicate": skipped_dup,
        "skipped_empty": skipped_empty, "invalid": invalid, "invalid_lines": errors,
        "remaining": max(0, total - 3000), "similar_phone": similar_phone,
    }


def scan_window_for_leads(profile_id: str) -> dict[str, Any]:
    """Read-only zero-Runtime.enable snapshot of a running social/email window to spot high-value prospects."""
    with db.session() as conn:
        row = conn.execute(
            "SELECT id, name, status, user_data_dir FROM profiles WHERE id = ?",
            (profile_id,),
        ).fetchone()
    if row is None:
        raise KeyError("未找到该浏览器窗口")
    if row["status"] != "running":
        raise ValueError(f"窗口「{row['name']}」当前未运行，请先打开该指纹窗口并停留在社媒主页/私信/邮箱页再扫描")

    profile_dir = Path(config.stored_profile_directory(str(row["id"]), str(row["user_data_dir"])))
    snap = cdp.snapshot(profile_dir, max_elements=80, include_text=True)
    page_url = str(snap.get("url") or "")
    page_title = str(snap.get("title") or "")
    page_text = str(snap.get("text") or "")
    channel = _infer_channel_from_url(page_url)

    candidates: list[dict[str, Any]] = []
    seen_sig: set[str] = set()

    # 1) Primary prospect from current profile / DM / email page
    parsed = parse_lead_text(f"{page_title}\n{page_url}\n{page_text[:2000]}")
    if page_title or parsed["email"] or parsed["social_handle"]:
        primary_name = re.sub(r"\s*[-|·]\s*(LinkedIn|X|Twitter|Instagram|TikTok|YouTube|Gmail|Outlook|WhatsApp).*$", "", page_title, flags=re.I).strip()
        if primary_name:
            parsed["name"] = primary_name[:80]
        parsed["channel"] = channel if channel != "other" else parsed["channel"]
        parsed["profile_url"] = page_url or parsed["profile_url"]
        parsed["conversation_url"] = page_url or parsed["conversation_url"]
        parsed["profile_id"] = profile_id
        parsed["source_type"] = "window_scan"
        parsed["dedupe_keys"] = store.compute_dedupe_keys(
            email=parsed["email"],
            whatsapp=parsed["whatsapp"],
            phone=parsed["phone"],
            social_handle=parsed["social_handle"],
            channel=parsed["channel"],
            profile_url=parsed["profile_url"],
        )
        parsed["conflicts"] = store.find_conflicts_for_keys(parsed["dedupe_keys"])
        sig = parsed["email"] or parsed["social_handle"] or parsed["profile_url"] or parsed["name"]
        if sig:
            seen_sig.add(sig.lower())
            candidates.append(parsed)

    # 2) Additional high-value emails / @handles spotted in comments, inbox threads, or search results
    for em in _EMAIL_RE.findall(page_text)[:12]:
        if em.lower() in seen_sig:
            continue
        seen_sig.add(em.lower())
        dkeys = store.compute_dedupe_keys(email=em, channel=channel)
        tier, tags = score_high_value_tier(text=page_text[:500], has_direct_contact=True)
        candidates.append({
            "name": em.split("@")[0][:60],
            "company": em.split("@")[1].split(".")[0] if "@" in em else "",
            "role_title": "",
            "channel": channel if channel != "other" else "email",
            "social_handle": "",
            "profile_url": page_url,
            "conversation_url": page_url,
            "email": em,
            "whatsapp": "",
            "phone": "",
            "followers_count": 0,
            "estimated_value": 0.0,
            "intent_tier": tier,
            "tags": [*tags, "页面抓取"],
            "last_message_snippet": f"来自窗口「{row['name']}」({page_title[:60]})",
            "profile_id": profile_id,
            "source_type": "window_scan",
            "conflicts": store.find_conflicts_for_keys(dkeys),
        })

    for handle in _HANDLE_RE.findall(page_text)[:12]:
        h_key = f"@{handle.lower()}"
        if h_key in seen_sig or handle.lower() in ("gmail.com", "outlook.com", "yahoo.com"):
            continue
        seen_sig.add(h_key)
        dkeys = store.compute_dedupe_keys(social_handle=f"@{handle}", channel=channel)
        candidates.append({
            "name": handle[:60],
            "company": "",
            "role_title": "",
            "channel": channel,
            "social_handle": f"@{handle}",
            "profile_url": page_url,
            "conversation_url": page_url,
            "email": "",
            "whatsapp": "",
            "phone": "",
            "followers_count": 0,
            "estimated_value": 0.0,
            "intent_tier": "B",
            "tags": ["页面识别"],
            "last_message_snippet": f"来自窗口「{row['name']}」({page_title[:60]})",
            "profile_id": profile_id,
            "source_type": "window_scan",
            "conflicts": store.find_conflicts_for_keys(dkeys),
        })

    return {
        "profile_id": profile_id,
        "profile_name": str(row["name"]),
        "page_url": page_url,
        "page_title": page_title,
        "channel": channel,
        "candidates": candidates[:20],
    }
