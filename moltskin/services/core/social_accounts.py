"""Social media platform catalog, RFC 6238 TOTP 2FA generator, and biometric autofill."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from moltskin.input_mode import resolve_input_mode

from . import cdp

SOCIAL_PLATFORMS: dict[str, dict[str, str]] = {
    "x": {
        "id": "x",
        "label": "X (Twitter)",
        "short": "X",
        "color": "#0f172a",
        "url": "https://x.com/i/flow/login",
        "home_url": "https://x.com/home",
    },
    "tiktok": {
        "id": "tiktok",
        "label": "TikTok",
        "short": "TK",
        "color": "#111827",
        "url": "https://www.tiktok.com/login",
        "home_url": "https://www.tiktok.com/",
    },
    "instagram": {
        "id": "instagram",
        "label": "Instagram",
        "short": "IG",
        "color": "#be185d",
        "url": "https://www.instagram.com/accounts/login/",
        "home_url": "https://www.instagram.com/",
    },
    "facebook": {
        "id": "facebook",
        "label": "Facebook",
        "short": "FB",
        "color": "#1d4ed8",
        "url": "https://www.facebook.com/login",
        "home_url": "https://www.facebook.com/",
    },
    "reddit": {
        "id": "reddit",
        "label": "Reddit",
        "short": "RD",
        "color": "#ea580c",
        "url": "https://www.reddit.com/login/",
        "home_url": "https://www.reddit.com/",
    },
    "youtube": {
        "id": "youtube",
        "label": "YouTube",
        "short": "YT",
        "color": "#dc2626",
        "url": "https://accounts.google.com/ServiceLogin?service=youtube",
        "home_url": "https://studio.youtube.com/",
    },
    "discord": {
        "id": "discord",
        "label": "Discord",
        "short": "DC",
        "color": "#4f46e5",
        "url": "https://discord.com/login",
        "home_url": "https://discord.com/app",
    },
    "linkedin": {
        "id": "linkedin",
        "label": "LinkedIn",
        "short": "IN",
        "color": "#0369a1",
        "url": "https://www.linkedin.com/login",
        "home_url": "https://www.linkedin.com/feed/",
    },
    "telegram": {
        "id": "telegram",
        "label": "Telegram",
        "short": "TG",
        "color": "#0284c7",
        "url": "https://web.telegram.org/",
        "home_url": "https://web.telegram.org/",
    },
    "pinterest": {
        "id": "pinterest",
        "label": "Pinterest",
        "short": "PT",
        "color": "#b91c1c",
        "url": "https://www.pinterest.com/login/",
        "home_url": "https://www.pinterest.com/",
    },
    "xiaohongshu": {
        "id": "xiaohongshu",
        "label": "小红书",
        "short": "XHS",
        "color": "#ff2442",
        "url": "https://creator.xiaohongshu.com/login",
        "home_url": "https://www.xiaohongshu.com/explore",
    },
    "douyin": {
        "id": "douyin",
        "label": "抖音",
        "short": "DY",
        "color": "#111827",
        "url": "https://creator.douyin.com/",
        "home_url": "https://www.douyin.com/",
    },
    "bilibili": {
        "id": "bilibili",
        "label": "B站",
        "short": "BILI",
        "color": "#00a1d6",
        "url": "https://passport.bilibili.com/login",
        "home_url": "https://www.bilibili.com/",
    },
    "threads": {
        "id": "threads",
        "label": "Threads",
        "short": "THD",
        "color": "#111827",
        "url": "https://www.threads.net/login",
        "home_url": "https://www.threads.net/",
    },
    "amazon": {
        "id": "amazon",
        "label": "Amazon",
        "short": "AMZ",
        "color": "#b45309",
        "url": "https://sellercentral.amazon.com/",
        "home_url": "https://sellercentral.amazon.com/",
    },
    "tiktok_shop": {
        "id": "tiktok_shop",
        "label": "TikTok Shop",
        "short": "TTS",
        "color": "#0f172a",
        "url": "https://seller-us.tiktok.com/",
        "home_url": "https://seller-us.tiktok.com/",
    },
    "shopify": {
        "id": "shopify",
        "label": "Shopify",
        "short": "SHP",
        "color": "#15803d",
        "url": "https://admin.shopify.com/",
        "home_url": "https://admin.shopify.com/",
    },
    "shopee": {
        "id": "shopee",
        "label": "Shopee",
        "short": "SPE",
        "color": "#ea580c",
        "url": "https://seller.shopee.com/",
        "home_url": "https://seller.shopee.com/",
    },
    "temu": {
        "id": "temu",
        "label": "Temu",
        "short": "TMU",
        "color": "#c2410c",
        "url": "https://seller.temu.com/",
        "home_url": "https://seller.temu.com/",
    },
    "ebay": {
        "id": "ebay",
        "label": "eBay",
        "short": "EBY",
        "color": "#2563eb",
        "url": "https://www.ebay.com/sh/ovw",
        "home_url": "https://www.ebay.com/sh/ovw",
    },
    "etsy": {
        "id": "etsy",
        "label": "Etsy",
        "short": "ETS",
        "color": "#d97706",
        "url": "https://www.etsy.com/your/shops/me/dashboard",
        "home_url": "https://www.etsy.com/your/shops/me/dashboard",
    },
    "walmart": {
        "id": "walmart",
        "label": "Walmart",
        "short": "WMT",
        "color": "#0284c7",
        "url": "https://seller.walmart.com/",
        "home_url": "https://seller.walmart.com/",
    },
    "chatgpt": {
        "id": "chatgpt",
        "label": "ChatGPT",
        "short": "GPT",
        "color": "#10a37f",
        "url": "https://chatgpt.com/",
        "home_url": "https://chatgpt.com/",
    },
    "claude": {
        "id": "claude",
        "label": "Claude",
        "short": "CLD",
        "color": "#d97757",
        "url": "https://claude.ai/login",
        "home_url": "https://claude.ai/new",
    },
    "gemini": {
        "id": "gemini",
        "label": "Gemini",
        "short": "GEM",
        "color": "#1a73e8",
        "url": "https://gemini.google.com/app",
        "home_url": "https://gemini.google.com/app",
    },
    "grok": {
        "id": "grok",
        "label": "Grok",
        "short": "GRK",
        "color": "#09090b",
        "url": "https://grok.com/",
        "home_url": "https://grok.com/",
    },
    "perplexity": {
        "id": "perplexity",
        "label": "Perplexity",
        "short": "PPLX",
        "color": "#20808d",
        "url": "https://www.perplexity.ai/",
        "home_url": "https://www.perplexity.ai/",
    },
    "deepseek": {
        "id": "deepseek",
        "label": "DeepSeek",
        "short": "DS",
        "color": "#4d6bfe",
        "url": "https://chat.deepseek.com/",
        "home_url": "https://chat.deepseek.com/",
    },
    "muse": {
        "id": "muse",
        "label": "Muse",
        "short": "MUSE",
        "color": "#0064E0",
        "url": "https://muse.ai/",
        "home_url": "https://muse.ai/",
    },
    "cue": {
        "id": "cue",
        "label": "Cue",
        "short": "CUE",
        "color": "#429DFA",
        "url": "https://cue.im/",
        "home_url": "https://cue.im/",
    },
    "hark": {
        "id": "hark",
        "label": "Hark",
        "short": "HARK",
        "color": "#18181b",
        "url": "https://app.hark.com/",
        "home_url": "https://hark.com/",
    },
    "doubao": {
        "id": "doubao",
        "label": "豆包",
        "short": "DB",
        "color": "#3b82f6",
        "url": "https://www.doubao.com/",
        "home_url": "https://www.doubao.com/",
    },
    "gmail": {
        "id": "gmail",
        "label": "Gmail",
        "short": "GML",
        "color": "#EA4335",
        "url": "https://accounts.google.com/ServiceLogin?service=mail",
        "home_url": "https://mail.google.com/",
    },
    "outlook": {
        "id": "outlook",
        "label": "Outlook",
        "short": "OUT",
        "color": "#0078D4",
        "url": "https://outlook.live.com/owa/?nlp=1",
        "home_url": "https://outlook.live.com/mail/",
    },
    "protonmail": {
        "id": "protonmail",
        "label": "Proton",
        "short": "PRT",
        "color": "#6D4AFF",
        "url": "https://account.proton.me/mail",
        "home_url": "https://mail.proton.me/",
    },
    "yahoo": {
        "id": "yahoo",
        "label": "Yahoo",
        "short": "YHO",
        "color": "#6001D2",
        "url": "https://login.yahoo.com/",
        "home_url": "https://mail.yahoo.com/",
    },
    "email": {
        "id": "email",
        "label": "企业邮箱",
        "short": "MAIL",
        "color": "#0284c7",
        "url": "",
        "home_url": "",
    },
    "custom": {
        "id": "custom",
        "label": "自定义平台",
        "short": "WEB",
        "color": "#475569",
        "url": "",
        "home_url": "",
    },
}

_BASE32_CLEAN_RE = re.compile(r"[\s\-]+")


class TOTPError(ValueError):
    """Invalid TOTP secret or otpauth URI."""


_PLATFORM_ALIASES = {
    "twitter": "x",
    "ig": "instagram",
    "fb": "facebook",
    "tt": "tiktok",
    "yt": "youtube",
    "tg": "telegram",
    "amz": "amazon",
    "tkshop": "tiktok_shop",
    "hotmail": "outlook",
    "proton": "protonmail",
    "proton_mail": "protonmail",
    "yahoo_mail": "yahoo",
    "mail": "email",
    "webmail": "email",
    "xhs": "xiaohongshu",
    "rednote": "xiaohongshu",
    "小红书": "xiaohongshu",
    "抖音": "douyin",
    "b站": "bilibili",
    "bili": "bilibili",
}

PLATFORM_DOMAINS: dict[str, tuple[str, ...]] = {
    "tiktok_shop": ("seller-us.tiktok.com", "seller.tiktokglobalshop.com", "seller.tiktok.com"),
    "x": ("x.com", "twitter.com"),
    "tiktok": ("tiktok.com",),
    "instagram": ("instagram.com",),
    "facebook": ("facebook.com", "messenger.com"),
    "reddit": ("reddit.com",),
    "gmail": ("mail.google.com", "accounts.google.com"),
    "youtube": ("youtube.com", "accounts.google.com"),
    "discord": ("discord.com",),
    "linkedin": ("linkedin.com",),
    "telegram": ("telegram.org",),
    "pinterest": ("pinterest.com",),
    "xiaohongshu": ("xiaohongshu.com",),
    "douyin": ("douyin.com",),
    "bilibili": ("bilibili.com",),
    "threads": ("threads.net",),
    "amazon": (
        "amazon.com", "amazon.ca", "amazon.com.mx", "amazon.com.br", "amazon.co.uk", "amazon.de",
        "amazon.fr", "amazon.it", "amazon.es", "amazon.nl", "amazon.pl", "amazon.se", "amazon.com.be",
        "amazon.co.jp", "amazon.in", "amazon.com.au", "amazon.sg", "amazon.ae", "amazon.sa", "amazon.com.tr",
    ),
    "shopify": ("shopify.com", "myshopify.com"),
    "shopee": (
        "shopee.sg", "shopee.com.my", "shopee.co.id", "shopee.co.th", "shopee.vn",
        "shopee.ph", "shopee.tw", "shopee.com.br", "shopee.com.mx", "shopee.cn",
    ),
    "temu": ("temu.com",),
    "ebay": (
        "ebay.com", "ebay.ca", "ebay.co.uk", "ebay.de", "ebay.fr", "ebay.es", "ebay.it",
        "ebay.com.au", "ebay.ie", "ebay.at", "ebay.ch", "ebay.be", "ebay.nl", "ebay.pl",
        "ebay.com.hk", "ebay.com.sg", "ebay.com.my", "ebay.ph",
    ),
    "etsy": ("etsy.com",),
    "walmart": ("walmart.com",),
    "chatgpt": ("chatgpt.com", "auth.openai.com", "openai.com"),
    "claude": ("claude.ai",),
    "gemini": ("gemini.google.com", "accounts.google.com"),
    "grok": ("grok.com",),
    "perplexity": ("perplexity.ai",),
    "deepseek": ("chat.deepseek.com", "deepseek.com"),
    "muse": ("muse.ai", "meta.ai", "metaaivm.com"),
    "cue": ("cue.im", "manus.im"),
    "hark": ("app.hark.com", "hark.com"),
    "doubao": ("www.doubao.com", "doubao.com"),
    "outlook": ("outlook.live.com", "outlook.office.com", "login.live.com", "login.microsoftonline.com"),
    "protonmail": ("mail.proton.me", "account.proton.me", "proton.me"),
    "yahoo": ("mail.yahoo.com", "login.yahoo.com"),
    "email": ("mail.163.com", "mail.qq.com", "exmail.qq.com", "qiye.aliyun.com", "mail.zoho.com"),
}


def _matching_platforms(url: str) -> tuple[str, ...]:
    """Most-specific known domain wins. A shared identity provider may have several owners."""
    origin = _parse_origin_host(url)
    if origin is None or origin[0] != "https" or origin[2] is not None:
        return ()
    host = origin[1]
    while "." in host:
        if host in _PLATFORMS_BY_HOST:
            if host in ("myshopify.com", "accounts.google.com") and host != origin[1]:
                return ()
            return _PLATFORMS_BY_HOST[host]
        host = host.partition(".")[2]
    return ()


_PLATFORMS_BY_HOST = {
    host: tuple(key for key, domains in PLATFORM_DOMAINS.items() if host in domains)
    for host in {domain for domains in PLATFORM_DOMAINS.values() for domain in domains}
}


def match_platform_for_url(url: str) -> str:
    """Canonical platform label for display. Autofill disambiguates shared login hosts separately."""
    matched = _matching_platforms(url)
    return matched[0] if matched else ""


def parse_platforms(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Parse single, comma-separated, or list social platform identifiers into canonical list."""
    if not value:
        return []
    raw_items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    out: list[str] = []
    for item in raw_items:
        clean = str(item or "").strip().lower()
        if not clean:
            continue
        clean = _PLATFORM_ALIASES.get(clean, clean)
        if clean not in SOCIAL_PLATFORMS:
            raise ValueError(f"不支持的社媒平台标识：{item}")
        if clean not in out:
            out.append(clean)
    return out


def normalize_platform(value: str | list[str] | tuple[str, ...] | None) -> str:
    return ",".join(parse_platforms(value))


def parse_totp_input(raw: str) -> dict[str, Any]:
    """Parse either a raw Base32 2FA key or an `otpauth://totp/...` QR URI."""
    text = (raw or "").strip()
    if not text:
        raise TOTPError("2FA 密钥不能为空")

    issuer = ""
    account_label = ""
    digits = 6
    period = 30
    algo = "SHA1"

    if text.lower().startswith("otpauth://"):
        parsed = urlparse(text)
        if parsed.scheme.lower() != "otpauth" or parsed.netloc.lower() != "totp":
            raise TOTPError("仅支持 otpauth://totp/ 动态口令格式")
        account_label = unquote(parsed.path.lstrip("/"))
        qs = parse_qs(parsed.query)
        secret_raw = (qs.get("secret") or [""])[0]
        issuer = (qs.get("issuer") or [""])[0]
        if not issuer and ":" in account_label:
            issuer = account_label.split(":", 1)[0]
        if "digits" in qs:
            try:
                digits = int(qs["digits"][0])
            except ValueError as exc:
                raise TOTPError("TOTP 位数无效") from exc
        if "period" in qs:
            try:
                period = int(qs["period"][0])
            except ValueError as exc:
                raise TOTPError("TOTP 周期无效") from exc
        if "algorithm" in qs:
            algo = qs["algorithm"][0].strip().upper()
    else:
        secret_raw = text

    cleaned = _BASE32_CLEAN_RE.sub("", secret_raw).upper().rstrip("=")
    if not cleaned or not re.fullmatch(r"[A-Z2-7]+", cleaned):
        raise TOTPError("2FA 密钥必须是有效的 Base32 字符（A-Z、2-7）或 otpauth:// 链接")
    if digits not in (6, 8):
        raise TOTPError("TOTP 验证码位数仅支持 6 位或 8 位")
    if not 10 <= period <= 120:
        raise TOTPError("TOTP 刷新周期须在 10–120 秒之间")
    if algo not in ("SHA1", "SHA256", "SHA512"):
        raise TOTPError(f"不支持的 TOTP 哈希算法：{algo}")

    padded = cleaned + ("=" * ((8 - len(cleaned) % 8) % 8))
    key_bytes = base64.b32decode(padded, casefold=True)
    return {
        "secret": cleaned,
        "key_bytes": key_bytes,
        "digits": digits,
        "period": period,
        "algorithm": algo,
        "issuer": issuer,
        "label": account_label,
    }


def generate_totp(raw_secret: str, *, timestamp: float | None = None) -> dict[str, Any]:
    """Compute RFC 6238 TOTP code and remaining validity window."""
    spec = parse_totp_input(raw_secret)
    now_ts = time.time() if timestamp is None else float(timestamp)
    period = spec["period"]
    counter = int(now_ts // period)
    remaining = period - int(now_ts % period)

    digest_mod = {
        "SHA1": hashlib.sha1,
        "SHA256": hashlib.sha256,
        "SHA512": hashlib.sha512,
    }[spec["algorithm"]]
    msg = struct.pack(">Q", counter)
    mac = hmac.new(spec["key_bytes"], msg, digest_mod).digest()
    offset = mac[-1] & 0x0F
    binary = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    code = str(binary % (10 ** spec["digits"])).zfill(spec["digits"])

    return {
        "code": code,
        "digits": spec["digits"],
        "period": period,
        "remaining_seconds": remaining,
        "issuer": spec["issuer"],
        "label": spec["label"],
    }


_DETECT_AUTH_FIELDS_JS = """
(() => {
  const isVisible = (el) => {
    if (!el || el.disabled || el.readOnly) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 20 && r.height > 14;
  };
  const cssSelector = (el) => {
    if (el.id && /^[A-Za-z_][A-Za-z0-9_\\-:.]*$/.test(el.id)) {
      const byId = '#' + CSS.escape(el.id);
      if (document.querySelectorAll(byId).length === 1) return byId;
    }
    for (const attr of ['name', 'autocomplete', 'data-testid', 'aria-label', 'placeholder']) {
      const v = el.getAttribute(attr);
      if (v && v.length <= 80) {
        const c = `${el.tagName.toLowerCase()}[${attr}="${CSS.escape(v)}"]`;
        try { if (document.querySelectorAll(c).length === 1) return c; } catch (_) {}
      }
    }
    const all = Array.from(document.querySelectorAll(el.tagName.toLowerCase()));
    const idx = all.indexOf(el);
    return idx >= 0 ? `${el.tagName.toLowerCase()}:nth-of-type(${idx + 1})` : '';
  };
  const inputs = Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="checkbox"]):not([type="radio"])'))
    .filter(isVisible);

  const hintOf = (el) => [
    el.getAttribute('autocomplete') || '',
    el.getAttribute('name') || '',
    el.getAttribute('id') || '',
    el.getAttribute('placeholder') || '',
    el.getAttribute('aria-label') || '',
  ].join(' ').toLowerCase();

  let otpEl = inputs.find((el) => {
    const h = hintOf(el);
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    return ac === 'one-time-code' || /\\b(otp|totp|2fa|mfa|two.?factor|verification.?code|auth.?code|security.?code|验证码|动态码)\\b/.test(h);
  }) || null;

  let passEl = inputs.find((el) => (el.getAttribute('type') || '').toLowerCase() === 'password') || null;

  let userEl = inputs.find((el) => {
    if (el === otpEl || el === passEl) return false;
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (!['text', 'email', 'tel', ''].includes(type)) return false;
    const h = hintOf(el);
    return /\\b(user|username|email|login|account|phone|handle|identifier|账号|邮箱|手机|用户名)\\b/.test(h);
  }) || null;

  if (!userEl && passEl) {
    const passIdx = inputs.indexOf(passEl);
    for (let i = passIdx - 1; i >= 0; i--) {
      const cand = inputs[i];
      const t = (cand.getAttribute('type') || 'text').toLowerCase();
      if (cand !== otpEl && ['text', 'email', 'tel', ''].includes(t)) {
        userEl = cand;
        break;
      }
    }
  }

  const pickUnique = (el) => {
    if (!el) return '';
    if (!el.hasAttribute('data-moltskin-autofill')) {
      el.setAttribute('data-moltskin-autofill', Math.random().toString(36).slice(2, 10));
    }
    return cssSelector(el);
  };
  // Clean temporary attribute immediately; cssSelector uses native DOM attributes/structure
  const res = {
    username_selector: userEl ? cssSelector(userEl) : '',
    password_selector: passEl ? cssSelector(passEl) : '',
    otp_selector: otpEl ? cssSelector(otpEl) : '',
    username_empty: userEl ? !String(userEl.value || '').trim() : false,
    password_empty: passEl ? !String(passEl.value || '') : false,
    otp_empty: otpEl ? !String(otpEl.value || '').trim() : false,
    user_typing: [userEl, passEl, otpEl].some((el) => el && document.activeElement === el && String(el.value || '').length > 0),
    url: location.href,
  };
  return res;
})()
"""


class CredentialScopeError(ValueError):
    """The active tab is outside the credential's configured scope."""


def _site_or_platform_match(
    url: str,
    sites: list[dict[str, Any]],
    platforms: dict[str, tuple[str, str, str]],
    requested_platform: str = "",
) -> tuple[str, str, str] | None:
    """One routing policy for the background watcher and all user-initiated fills."""
    matched = _matching_platforms(url)
    if requested_platform:
        requested = normalize_platform(requested_platform)
        if not requested or requested not in matched:
            return None
        matched = (requested,)
        sites = [s for s in sites if not s.get("platform") or requested in s["platform"].split(",")]
    site = match_site_credential(url, sites)
    if site is not None:
        return site
    options = [platforms[key] for key in matched if key in platforms]
    return options[0] if len(options) == 1 else None


def autofill_credentials(
    profile_dir: str,
    *,
    username: str = "",
    password: str = "",
    totp_secret: str = "",
    target_id: str = "",
    submit: bool = False,
    speed: float = 1.15,
    allowed_platforms: list[str] | tuple[str, ...] | None = None,
    allowed_sites: list[str] | tuple[str, ...] | None = None,
    platform_credentials: dict[str, tuple[str, str, str]] | None = None,
    site_credentials: list[dict[str, Any]] | None = None,
    requested_platform: str = "",
) -> dict[str, Any]:
    """Detect visible login / password / 2FA fields in isolated world and human-type them."""
    with cdp.CDPBrowserSession(profile_dir) as session:
        sid, target = session.attach_page(target_id)
        detected = session.eval_isolated(sid, _DETECT_AUTH_FIELDS_JS) or {}

    target_url = str(detected.get("url") or "")
    origin = _credential_origin(target_url)
    if not origin:
        raise CredentialScopeError("无法核对当前站点，已停止填入")
    if site_credentials or platform_credentials:
        selected = _site_or_platform_match(
            target_url, site_credentials or [], platform_credentials or {}, requested_platform
        )
    else:
        # A site restriction always takes priority over a broader platform tag.
        sites = [{"site_url": url, "username": username, "password": password, "totp_secret": totp_secret}
                 for url in (allowed_sites or [])]
        platforms = {} if sites else {key: (username, password, totp_secret) for key in (allowed_platforms or [])}
        selected = _site_or_platform_match(target_url, sites, platforms, requested_platform)
    if not selected or not any(selected):
        raise CredentialScopeError("当前网站没有匹配的凭证，已停止填入")
    username, password, totp_secret = selected

    tid = target["target_id"]
    filled_fields: list[str] = []

    if username and detected.get("username_selector"):
        cdp.fill(
            profile_dir,
            detected["username_selector"],
            username,
            target_id=tid,
            expected_origin=origin,
            clear=True,
            submit=False,
            humanize_input=True,
            speed=speed,
        )
        filled_fields.append("username")

    if password and detected.get("password_selector"):
        cdp.fill(
            profile_dir,
            detected["password_selector"],
            password,
            target_id=tid,
            expected_origin=origin,
            clear=True,
            submit=False,
            humanize_input=True,
            speed=speed,
        )
        filled_fields.append("password")

    totp_code = None
    if totp_secret and detected.get("otp_selector"):
        totp_code = generate_totp(totp_secret)["code"]
        cdp.fill(
            profile_dir,
            detected["otp_selector"],
            totp_code,
            target_id=tid,
            expected_origin=origin,
            clear=True,
            submit=False,
            humanize_input=True,
            speed=speed,
        )
        filled_fields.append("totp")

    if submit and filled_fields:
        cdp.press_key(profile_dir, "Enter", target_id=tid, expected_origin=origin, humanize_input=True, speed=speed)

    return {
        "target_id": tid,
        "url": detected.get("url", ""),
        "filled_fields": filled_fields,
        "totp_code": totp_code,
    }


_LOGIN_URL_HINT_RE = re.compile(
    r"(login|signin|sign-in|log-in|auth|passport|account|session|sellercentral|oauth|sso)",
    re.IGNORECASE,
)


_SECOND_LEVEL_PUBLIC_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "com.hk", "com.tw", "com.au", "com.br", "com.mx", "com.sg", "com.my", "co.jp", "co.kr",
    "co.in", "co.id", "co.nz", "co.za", "ne.jp", "or.jp", "com.tr", "com.ar", "co.th",
    "github.io", "pages.dev", "appspot.com", "myshopify.com", "vercel.app", "netlify.app", "blogspot.com",
})


def _parse_origin_host(raw_url: str, *, allow_bare: bool = False) -> tuple[str, str, int | None, bool] | None:
    """Return ``(scheme, host, port, had_scheme)`` for an http/https URL, or None."""
    raw = str(raw_url or "").strip()
    if not raw:
        return None
    had_scheme = "://" in raw
    if not had_scheme and not allow_bare:
        return None
    try:
        parsed = urlparse(raw if had_scheme else f"https://{raw}")
        scheme = (parsed.scheme or "").lower()
        if (scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or "\\" in raw or any(c.isspace() for c in parsed.netloc)):
            return None
        host = parsed.hostname.lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return None
    if not host or ".." in host or host.startswith(".") or not host.isascii():
        return None
    if scheme == "http" and host not in ("127.0.0.1", "localhost", "::1"):
        return None
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    return scheme, host, port, had_scheme


def _credential_origin(url: str) -> str:
    parsed = _parse_origin_host(url)
    if parsed is None:
        return ""
    scheme, host, port, _ = parsed
    authority = f"[{host}]" if ":" in host else host
    return f"{scheme}://{authority}" + (f":{port}" if port is not None else "")


def match_site_credential(
    current_url: str,
    site_credentials: list[dict[str, Any]] | None,
) -> tuple[str, str, str] | None:
    """Return the strictest matching ``(username, password, totp_secret)`` for ``current_url``.

    Require matching scheme and port. Exact origins outrank www aliases and parent domains.
    """
    if not site_credentials:
        return None
    cur = _parse_origin_host(current_url, allow_bare=False)
    if cur is None:
        return None
    cur_scheme, cur_host, cur_port, _ = cur

    best_rank = len(cur_host) + 3
    ambiguous = False
    best_creds: tuple[str, str, str] | None = None
    for entry in site_credentials:
        saved = _parse_origin_host(str(entry.get("site_url") or ""), allow_bare=True)
        if saved is None:
            continue
        s_scheme, s_host, s_port, _ = saved
        if s_scheme != cur_scheme or s_port != cur_port:
            continue
        rank: int | None = None
        if cur_host == s_host:
            rank = 0
        elif (s_host in _SECOND_LEVEL_PUBLIC_SUFFIXES or "." not in s_host
              or s_scheme != "https" or s_port is not None or s_host[-1].isdigit()):
            continue
        elif cur_host == f"www.{s_host}" or (s_host == f"www.{cur_host}" and cur_host not in _SECOND_LEVEL_PUBLIC_SUFFIXES):
            rank = 1
        elif cur_host.endswith(f".{s_host}"):
            rank = 2 + len(cur_host) - len(s_host)
        if rank is None or rank > best_rank:
            continue
        creds = (
            str(entry.get("username") or ""),
            str(entry.get("password") or ""),
            str(entry.get("totp_secret") or ""),
        )
        if rank < best_rank:
            best_rank, best_creds, ambiguous = rank, creds, False
        elif creds != best_creds:
            ambiguous = True
    if ambiguous:
        raise CredentialScopeError("当前站点有多条匹配凭证，请从保险箱选择具体账号")
    return best_creds


def auto_autofill_open_tabs(
    profile_dir: str,
    *,
    username: str = "",
    password: str = "",
    totp_secret: str = "",
    platform_credentials: dict[str, tuple[str, str, str]] | None = None,
    site_credentials: list[dict[str, Any]] | None = None,
    seen_keys: set[str] | None = None,
) -> list[str]:
    """Non-intrusively auto-fill empty login fields across open browser tabs (strict origin/platform routing)."""
    plat_map = platform_credentials or {}
    site_list = site_credentials or []
    if not (username or password or totp_secret or plat_map or site_list):
        return []
    seen = seen_keys if seen_keys is not None else set()
    filled_any: list[str] = []

    with cdp.CDPBrowserSession(profile_dir, timeout=3.0) as session:
        targets = session.page_targets()
        candidates: list[tuple[str, dict[str, Any]]] = []
        for t in targets:
            url = str(t.get("url") or "")
            if not url.startswith(("http://", "https://")) or "/workbench/" in url:
                continue
            tid = str(t.get("target_id") or "")
            if not tid:
                continue
            try:
                sid, _ = session.attach_page(tid)
                detected = session.eval_isolated(sid, _DETECT_AUTH_FIELDS_JS) or {}
            except Exception:  # noqa: BLE001
                continue
            if detected.get("user_typing"):
                continue
            has_pw_or_otp = bool(detected.get("password_selector") or detected.get("otp_selector"))
            if not has_pw_or_otp and not _LOGIN_URL_HINT_RE.search(str(detected.get("url") or url)):
                continue
            candidates.append((tid, detected))

    for tid, detected in candidates:
        cur_url = str(detected.get("url") or "")
        page_key = cur_url.split("?")[0][:160]
        origin = _credential_origin(cur_url)
        try:
            selected = _site_or_platform_match(cur_url, site_list, plat_map)
        except CredentialScopeError:
            continue
        if not selected or not origin:
            continue
        eff_user, eff_pass, eff_totp = selected

        if eff_user and detected.get("username_selector") and detected.get("username_empty"):
            ukey = f"{tid}:{page_key}:user"
            if ukey not in seen:
                seen.add(ukey)
                try:
                    cdp.fill(
                        profile_dir,
                        detected["username_selector"],
                        eff_user,
                        target_id=tid,
                        expected_origin=origin,
                        clear=False,
                        submit=False,
                        humanize_input=True,
                        speed=1.35,
                    )
                    filled_any.append("username")
                except Exception:  # noqa: BLE001
                    seen.discard(ukey)

        if eff_pass and detected.get("password_selector") and detected.get("password_empty"):
            pkey = f"{tid}:{page_key}:pass"
            if pkey not in seen:
                seen.add(pkey)
                try:
                    cdp.fill(
                        profile_dir,
                        detected["password_selector"],
                        eff_pass,
                        target_id=tid,
                        expected_origin=origin,
                        clear=False,
                        submit=False,
                        humanize_input=True,
                        speed=1.35,
                    )
                    filled_any.append("password")
                except Exception:  # noqa: BLE001
                    seen.discard(pkey)

        if eff_totp and detected.get("otp_selector") and detected.get("otp_empty"):
            okey = f"{tid}:{page_key}:otp"
            if okey not in seen:
                seen.add(okey)
                try:
                    code = generate_totp(eff_totp)["code"]
                    cdp.fill(
                        profile_dir,
                        detected["otp_selector"],
                        code,
                        target_id=tid,
                        expected_origin=origin,
                        clear=False,
                        submit=False,
                        humanize_input=True,
                        speed=1.35,
                    )
                    filled_any.append("totp")
                except Exception:  # noqa: BLE001
                    seen.discard(okey)

    return filled_any


def paste_as_human_typing(
    profile_dir: str,
    text: str,
    *,
    selector: str = "",
    clear: bool = False,
    submit: bool = False,
    target_id: str = "",
    speed: float = 1.15,
    humanize_input: bool | str | None = True,
) -> dict[str, Any]:
    """Type text without clipboard paste events, respecting explicit or auto biometric/fast mode."""
    if not text:
        raise cdp.CDPError("EMPTY_TEXT", "仿真输入的文本不能为空", 422)
    if selector and selector.strip():
        filled = cdp.fill(
            profile_dir,
            selector.strip(),
            text,
            target_id=target_id,
            clear=clear,
            submit=submit,
            humanize_input=humanize_input,
            speed=speed,
        )
        return {
            **filled,
            "typed": True,
            "length": len(text),
        }

    with cdp.CDPBrowserSession(profile_dir) as session:
        sid, target = session.attach_page(target_id)
        try:
            decision = resolve_input_mode(str(target.get("url") or ""), mode=humanize_input, default="auto")
        except ValueError as exc:
            raise cdp.CDPError("INVALID_INPUT_MODE", str(exc), 422) from exc
        use_human = decision.humanized
        if clear:
            cdp._trusted_clear_focused(session, sid, humanized=use_human)
        if not use_human:
            session.call("Input.insertText", {"text": text}, session_id=sid)
            keystrokes = 1
        elif len(text) <= 400:
            keystrokes = cdp._dispatch_typing_plan(session, sid, text, speed=speed)
        else:
            # Chunk longer essays into natural sentence-sized bursts with brief pauses
            keystrokes = 0
            for idx in range(0, len(text), 120):
                chunk = text[idx : idx + 120]
                keystrokes += cdp._dispatch_typing_plan(session, sid, chunk, speed=max(speed, 1.8))
        if submit:
            if use_human:
                time.sleep(0.05)
            cdp._dispatch_key(session, sid, "Enter", humanized=use_human, speed=speed)
        return {
            "target_id": target["target_id"],
            "typed": True,
            "length": len(text),
            "keystrokes": keystrokes,
            "humanized": use_human,
            "input_mode": decision.mode,
            "input_mode_reason": decision.reason,
        }
