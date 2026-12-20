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

import os
import sqlite3
from typing import Any



ECOM_GROUP_ID = "grp_preset_ecom_stores"
ECOM_GROUP_NAME = "电商 · 独立防关联店铺"

SELLER_BOOKMARK_PRESETS: dict[str, tuple[tuple[str, str], ...]] = {
    "amazon": (
        ("Seller Central 卖家后台", "https://sellercentral.amazon.com/"),
        ("Brand Registry 品牌备案", "https://brandregistry.amazon.com/"),
        ("Amazon Ads 广告中心", "https://advertising.amazon.com/"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "tiktok_shop": (
        ("TikTok Shop 卖家中心", "https://seller-us.tiktok.com/"),
        ("Affiliate 达人广场", "https://seller-us.tiktok.com/affiliate"),
        ("TikTok Ads 投流后台", "https://ads.tiktok.com/"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "shopify": (
        ("Shopify 店铺管理后台", "https://admin.shopify.com/"),
        ("Meta Ads 广告管理", "https://adsmanager.facebook.com/"),
        ("Google Merchant Center", "https://merchants.google.com/"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "temu": (
        ("Temu 跨境卖家中心", "https://seller.temu.com/"),
        ("USPS 物流追踪", "https://tools.usps.com/go/TrackConfirmAction_input"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "shopee": (
        ("Shopee 中国卖家中心", "https://seller.shopee.cn/"),
        ("Shopee 站点卖家后台", "https://seller.shopee.com/"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "walmart": (
        ("Walmart Seller Center", "https://seller.walmart.com/"),
        ("Walmart Connect 广告", "https://advertising.walmart.com/"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "ebay": (
        ("eBay Seller Hub", "https://www.ebay.com/sh/ovw"),
        ("Terapeak 选品研究", "https://www.ebay.com/sh/research"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
    "etsy": (
        ("Etsy Shop Manager", "https://www.etsy.com/your/shops/me/dashboard"),
        ("Etsy Ads 站内推广", "https://www.etsy.com/your/shops/me/advertising"),
        ("17TRACK 国际物流查询", "https://www.17track.net/zh-cn"),
    ),
}


def get_seller_bookmarks(platform: str, seller_url: str = "") -> list[dict[str, str]]:
    slug = _ECOM_SLUG_BY_PLATFORM.get(str(platform or "").strip().lower(), "amazon")
    presets = list(SELLER_BOOKMARK_PRESETS.get(slug, SELLER_BOOKMARK_PRESETS["amazon"]))
    clean_url = (seller_url or "").strip()
    out: list[dict[str, str]] = []
    if clean_url.startswith(("http://", "https://")):
        out.append({"id": f"bm_{slug}_0", "title": f"{platform} 卖家后台", "url": clean_url, "folder": ""})
    for idx, (title, url) in enumerate(presets, start=1):
        if clean_url and url.rstrip("/") == clean_url.rstrip("/"):
            continue
        out.append({"id": f"bm_{slug}_{idx}", "title": title, "url": url, "folder": ""})
    return out[:5]


def _ensure_store_columns(conn: sqlite3.Connection) -> None:
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(ecommerce_stores)").fetchall()}
    if "preflight_gate" not in cols:
        conn.execute("ALTER TABLE ecommerce_stores ADD COLUMN preflight_gate INTEGER NOT NULL DEFAULT 1")
    if "account_role" not in cols:
        conn.execute("ALTER TABLE ecommerce_stores ADD COLUMN account_role TEXT NOT NULL DEFAULT 'sub'")
    if "last_preflight" not in cols:
        conn.execute("ALTER TABLE ecommerce_stores ADD COLUMN last_preflight TEXT NOT NULL DEFAULT '{}'")

ECOM_CATALOG: tuple[dict[str, str], ...] = (
    {"key": "amazon", "platform": "Amazon", "label": "Amazon", "url": "https://sellercentral.amazon.com/"},
    {"key": "tiktok_shop", "platform": "TikTok Shop", "label": "TikTok Shop", "url": "https://seller-us.tiktok.com/"},
    {"key": "shopify", "platform": "Shopify", "label": "Shopify", "url": "https://admin.shopify.com/"},
    {"key": "temu", "platform": "Temu", "label": "Temu", "url": "https://seller.temu.com/"},
    {"key": "shopee", "platform": "Shopee", "label": "Shopee", "url": "https://seller.shopee.com/"},
    {"key": "walmart", "platform": "Walmart", "label": "Walmart", "url": "https://seller.walmart.com/"},
    {"key": "ebay", "platform": "eBay", "label": "eBay", "url": "https://www.ebay.com/sh/ovw"},
    {"key": "etsy", "platform": "Etsy", "label": "Etsy", "url": "https://www.etsy.com/your/shops/me/dashboard"},
)
_ECOM_SLUG_BY_PLATFORM = {c["platform"].lower(): c["key"] for c in ECOM_CATALOG}
_ECOM_URL_BY_PLATFORM = {c["platform"].lower(): c["url"] for c in ECOM_CATALOG}
_REGION_LOCALE_DEFAULTS: dict[str, tuple[str, str]] = {
    "US": ("en-US", "America/New_York"),
    "CA": ("en-CA", "America/Toronto"),
    "UK": ("en-GB", "Europe/London"),
    "GB": ("en-GB", "Europe/London"),
    "DE": ("de-DE", "Europe/Berlin"),
    "FR": ("fr-FR", "Europe/Paris"),
    "IT": ("it-IT", "Europe/Rome"),
    "ES": ("es-ES", "Europe/Madrid"),
    "JP": ("ja-JP", "Asia/Tokyo"),
    "SG": ("en-SG", "Asia/Singapore"),
    "MY": ("en-MY", "Asia/Kuala_Lumpur"),
    "TH": ("th-TH", "Asia/Bangkok"),
    "VN": ("vi-VN", "Asia/Ho_Chi_Minh"),
    "PH": ("en-PH", "Asia/Manila"),
    "MX": ("es-MX", "America/Mexico_City"),
    "AU": ("en-AU", "Australia/Sydney"),
}

ECOM_PLATFORMS = (
    "Amazon",
    "TikTok Shop",
    "Shopify",
    "Temu",
    "Shopee",
    "eBay",
    "Walmart",
    "Etsy",
)

_ECOM_PLATFORM_MAP = {
    "amazon": "Amazon",
    "tiktok_shop": "TikTok Shop",
    "tiktokshop": "TikTok Shop",
    "shopify": "Shopify",
    "temu": "Temu",
    "shopee": "Shopee",
    "ebay": "eBay",
    "walmart": "Walmart",
    "etsy": "Etsy",
}

PLATFORM_FEE_PRESETS: dict[str, dict[str, Any]] = {
    "Amazon": {
        "platform": "Amazon",
        "label": "Amazon FBA 北美/欧洲站",
        "platform_fee_pct": 15.0,
        "fulfillment_fee": 5.40,
        "affiliate_or_ad_pct": 12.0,
        "return_rate_pct": 4.5,
        "note": "含 15% 类目佣金 + FBA 尾程派送费 + 12% PPC 广告 TACoS 预留",
    },
    "TikTok Shop": {
        "platform": "TikTok Shop",
        "label": "TikTok Shop 美区/英区小店",
        "platform_fee_pct": 6.0,
        "fulfillment_fee": 4.80,
        "affiliate_or_ad_pct": 18.0,
        "return_rate_pct": 5.0,
        "note": "含 6% 平台佣金 + FBT 尾程 + 15% 达人带货佣金 + 3% 投流损耗",
    },
    "Shopify": {
        "platform": "Shopify",
        "label": "Shopify 品牌独立站 (DTC)",
        "platform_fee_pct": 3.4,
        "fulfillment_fee": 7.50,
        "affiliate_or_ad_pct": 25.0,
        "return_rate_pct": 3.0,
        "note": "含 Stripe/PayPal 通道费 + 云途/燕文专线直发 + Meta/Google 广告 CPA 占比",
    },
    "Temu": {
        "platform": "Temu",
        "label": "Temu 半托管本土仓",
        "platform_fee_pct": 0.0,
        "fulfillment_fee": 3.90,
        "affiliate_or_ad_pct": 5.0,
        "return_rate_pct": 4.0,
        "note": "半托管供货核价模型，重点核算海外仓尾程与活动报名折让",
    },
    "Shopee": {
        "platform": "Shopee",
        "label": "Shopee 东南亚本土/跨境店",
        "platform_fee_pct": 8.0,
        "fulfillment_fee": 2.20,
        "affiliate_or_ad_pct": 10.0,
        "return_rate_pct": 3.5,
        "note": "含佣金 + 免运活动服务费 + 站内搜索广告预留",
    },
    "Walmart": {
        "platform": "Walmart",
        "label": "Walmart WFS 北美站",
        "platform_fee_pct": 15.0,
        "fulfillment_fee": 5.10,
        "affiliate_or_ad_pct": 10.0,
        "return_rate_pct": 4.0,
        "note": "含 15% 类目佣金 + WFS 官方仓配费 + Sponsored Search 广告占比",
    },
}

_PROHIBITED_VOC_PHRASES = (
    "change your review",
    "remove your negative",
    "delete your review",
    "5-star review",
    "five star review",
    "positive review in exchange",
    "refund after you remove",
    "改好评",
    "删差评",
    "五星返现",
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{os.urandom(6).hex()}"


def _normalize_ecom_platform(
    raw: str | None,
    fallback_name: str = "",
    fallback_url: str = "",
    *,
    default: str = "Amazon",
) -> str:
    tokens = [s.strip().lower() for s in str(raw or "").split(",") if s.strip()]
    for tok in tokens:
        if tok in _ECOM_PLATFORM_MAP:
            return _ECOM_PLATFORM_MAP[tok]
        for label in ECOM_PLATFORMS:
            if tok == label.lower():
                return label
    combined = f"{fallback_name} {fallback_url}".lower()
    if "amazon" in combined:
        return "Amazon"
    if "tiktok" in combined and ("shop" in combined or "seller" in combined or "店" in combined):
        return "TikTok Shop"
    if "shopify" in combined:
        return "Shopify"
    if "temu" in combined:
        return "Temu"
    if "shopee" in combined:
        return "Shopee"
    if "ebay" in combined:
        return "eBay"
    if "walmart" in combined:
        return "Walmart"
    if "etsy" in combined:
        return "Etsy"
    if tokens and tokens[0] == "tiktok":
        return "TikTok Shop"
    return str(raw or "").strip() or default




_ECOM_SLUGS = ("amazon", "shopify", "tiktok_shop", "ebay", "etsy", "temu", "shopee", "walmart")
_NON_ECOM_PRIMARY_SLUGS = (
    "x", "twitter", "tiktok", "instagram", "facebook", "reddit",
    "youtube", "discord", "linkedin", "telegram", "pinterest",
    "chatgpt", "claude", "gemini", "grok", "perplexity", "deepseek", "muse", "cue", "hark", "doubao",
    "gmail", "outlook", "protonmail", "yahoo", "email",
)
_SOCIAL_NAME_PREFIXES = (
    "x ·", "twitter", "tiktok ·", "instagram", "facebook", "reddit",
    "youtube", "discord", "linkedin", "telegram", "pinterest",
    "chatgpt", "claude", "gemini", "grok", "perplexity", "deepseek", "muse", "cue", "hark", "doubao",
    "gmail", "outlook", "proton", "yahoo", "邮箱", "企业邮箱",
)

