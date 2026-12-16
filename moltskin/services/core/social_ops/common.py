"""Upper-Layer Social Media Operations Suite (Calendar, Analytics/Shadowban Check & Radar).

Designed as a vertical operations shell on top of Moltskin's anti-detect browser kernel
and `memory_governor` time-sliced memory pool, with domain-extensible task tables ready
for E-Commerce (`domain='ecommerce'`) and Data Scraping (`domain='scraper'`).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import os
import re
import threading

from .. import social_accounts, social_publishers


PLATFORM_HOME_URLS: dict[str, str] = {
    **social_publishers.PLATFORM_HOME_URLS,
    "Discord": "https://discord.com/channels/@me",
    "Telegram": "https://web.telegram.org/",
}

PLATFORM_STUDIO_URLS: dict[str, str] = dict(social_publishers.PLATFORM_STUDIO_URLS)

_HIGH_INTENT_KEYWORDS = (
    "price", "pricing", "quote", "quotation", "moq", "wholesale", "distributor",
    " bulk", "catalog", "partnership", "collab", "dm me", "how much", "where to buy",
    "demo", "trial", "enterprise", "报价", "合作", "批发", "代理", "多少钱", "怎么买", "询盘",
)
_NEGATIVE_KEYWORDS = (
    "scam", "fraud", "broken", "refund", "terrible", "worst", "fake", "ban",
    "not working", "crash", "spam", "投诉", "退款", "差评", "骗", "故障",
)

_running_task_ids: set[str] = set()
_queued_task_ids: set[str] = set()
_task_lock = threading.Lock()
_slice_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="moltskin-timeslice")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{os.urandom(6).hex()}"


def _primary_platform(raw: str | None) -> str:
    if not raw:
        return "Web"
    first = str(raw).split(",")[0].strip()
    if not first:
        return "Web"
    meta = social_accounts.SOCIAL_PLATFORMS.get(first.lower())
    if meta and meta.get("label"):
        return str(meta["label"]).split(" ")[0]
    return first


def _parse_compact_number(raw: str) -> int:
    s = (raw or "").strip().replace(",", "").upper()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([KMBW万]?)$", s)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2)
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000, "W": 10_000, "万": 10_000}.get(unit, 1)
    return max(0, round(val * mult))


def classify_signal_intent(content: str, current_sentiment: str = "", current_type: str = "") -> tuple[str, str, str]:
    """Classify social comment/DM into `(signal_type, sentiment, suggested_reply)`."""
    low = (content or "").lower()
    matched_kw = ""
    for kw in _HIGH_INTENT_KEYWORDS:
        if kw in low:
            matched_kw = kw.strip()
            reply = (
                "Thanks for reaching out! We just sent our latest catalog, MOQ & pricing details "
                "to your DM — happy to arrange samples or a quick walkthrough."
            )
            return (current_type or "lead", "high_intent", reply)
    for kw in _NEGATIVE_KEYWORDS:
        if kw in low:
            matched_kw = kw.strip()
            reply = (
                "We're sorry to hear about this experience. Could you DM us your order/account ID "
                "so our support lead can resolve this for you right away?"
            )
            return (current_type or "negative_alert", "negative", reply)
    sentiment = current_sentiment if current_sentiment in ("high_intent", "positive", "neutral", "negative") else "positive"
    sig_type = current_type if current_type in ("lead", "mention", "comment", "competitor_viral", "negative_alert") else "comment"
    reply = "Appreciate your support! Let us know if you'd like to see a deeper breakdown in our next post."
    return (sig_type, sentiment, reply if not matched_kw else reply)


def effective_due_timestamp(task_id: str, scheduled_at: str, jitter_minutes: int) -> float:
    """Compute deterministic jittered epoch timestamp so tasks don't fire on exact robotic minutes."""
    raw = (scheduled_at or "").strip()
    if not raw:
        return float("inf")
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        base_ts = dt.timestamp()
    except ValueError:
        return float("inf")

    jitter = max(0, min(int(jitter_minutes or 0), 180))
    if jitter == 0:
        return base_ts
    digest = hashlib.sha256(f"{task_id}:{raw[:16]}".encode("utf-8")).digest()
    span_sec = jitter * 60
    offset_sec = (int.from_bytes(digest[:4], "big") % (2 * span_sec + 1)) - span_sec
    return base_ts + offset_sec
