"""Built-in and custom AI platform provider catalog for the ``ai_accounts`` plugin."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sqlite3
from typing import Any
from urllib.parse import urlparse

_CUSTOM_ID_RE = re.compile(r"^custom-[a-z0-9][a-z0-9_-]{1,39}$")


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    name: str
    short_name: str
    entry_url: str
    homepage_url: str
    allowed_hosts: tuple[str, ...]
    cookie_hosts: tuple[str, ...]
    auth_cookie_hints: tuple[str, ...]
    supports_protocol_quota: bool = False
    color: str = "#3b82f6"
    icon: str = "ai-generic"
    is_custom: bool = False
    overseas: bool = True
    status_text: str = "网页隔离"

    def to_dict(self, *, count: int = 0) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "short_name": self.short_name,
            "entry_url": self.entry_url,
            "homepage_url": self.homepage_url,
            "allowed_hosts": list(self.allowed_hosts),
            "cookie_hosts": list(self.cookie_hosts),
            "supports_protocol_quota": self.supports_protocol_quota,
            "color": self.color,
            "icon": self.icon,
            "is_custom": self.is_custom,
            "overseas": self.overseas,
            "status_text": self.status_text,
            "count": count,
        }


BUILTIN_PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        id="muse",
        name="Muse · Meta",
        short_name="Muse",
        entry_url="https://muse.ai/",
        homepage_url="https://muse.ai/",
        allowed_hosts=(
            "muse.ai",
            "metaaivm.com",
            "hatch.ai",
            "meta.ai",
            "meta.com",
            "facebook.com",
            "instagram.com",
        ),
        cookie_hosts=("muse.ai", "meta.ai", "meta.com", "facebook.com"),
        auth_cookie_hints=("hatch_sess", "hatch_gw", "c_user", "xs", "hatch_native_auth_session", "session", "token", "sid"),
        supports_protocol_quota=True,
        color="#0064E0",
        icon="b-muse-color",
        status_text="协议 + 网页",
    ),
    ProviderSpec(
        id="chatgpt",
        name="ChatGPT · Dot",
        short_name="ChatGPT",
        entry_url="https://chatgpt.com/",
        homepage_url="https://chatgpt.com/",
        allowed_hosts=(
            "chatgpt.com",
            "chat.openai.com",
            "openai.com",
            "auth.openai.com",
            "auth0.openai.com",
        ),
        cookie_hosts=("chatgpt.com", "chat.openai.com", "openai.com"),
        auth_cookie_hints=(
            "__Secure-next-auth.session-token",
            "__Host-next-auth.csrf-token",
            "oai-did",
            "_puid",
            "session-token",
        ),
        supports_protocol_quota=True,
        color="#10a37f",
        icon="b-chatgpt",
        status_text="协议 + 网页",
    ),
    ProviderSpec(
        id="claude",
        name="Claude",
        short_name="Claude",
        entry_url="https://claude.ai/new",
        homepage_url="https://claude.ai/",
        allowed_hosts=("claude.ai", "anthropic.com", "accounts.google.com"),
        cookie_hosts=("claude.ai", "anthropic.com"),
        auth_cookie_hints=("sessionKey", "lastActiveOrg", "__cf_bm", "cf_clearance"),
        supports_protocol_quota=True,
        color="#d97757",
        icon="b-claude",
        status_text="协议 + 网页",
    ),
    ProviderSpec(
        id="hark",
        name="Hark",
        short_name="Hark",
        entry_url="https://app.hark.com/",
        homepage_url="https://hark.com/",
        allowed_hosts=("app.hark.com", "hark.com", "hark.ai"),
        cookie_hosts=("app.hark.com", "hark.com"),
        auth_cookie_hints=("better-auth.session_token", "__Secure-better-auth.session_token", "session", "auth"),
        supports_protocol_quota=True,
        color="#18181b",
        icon="b-hark",
        status_text="协议 + 网页",
    ),
    ProviderSpec(
        id="cue",
        name="Cue · Manus",
        short_name="Cue",
        entry_url="https://cue.im/",
        homepage_url="https://cue.im/",
        allowed_hosts=("cue.im", "manus.im", "api.manus.im", "manus.space"),
        cookie_hosts=("cue.im", "manus.im", "api.manus.im"),
        auth_cookie_hints=("session", "token", "sid", "auth", "uid"),
        supports_protocol_quota=True,
        color="#429DFA",
        icon="b-cue-color",
        status_text="协议 + 网页",
    ),
    ProviderSpec(
        id="gemini",
        name="Gemini · Google",
        short_name="Gemini",
        entry_url="https://gemini.google.com/app",
        homepage_url="https://gemini.google.com/app",
        allowed_hosts=("gemini.google.com", "google.com", "accounts.google.com"),
        cookie_hosts=("gemini.google.com", "google.com"),
        auth_cookie_hints=("__Secure-1PSID", "__Secure-3PSID", "SID", "HSID", "SSID"),
        supports_protocol_quota=False,
        color="#4285f4",
        icon="b-gemini-color",
        status_text="网页隔离",
    ),
    ProviderSpec(
        id="grok",
        name="Grok",
        short_name="Grok",
        entry_url="https://grok.com/",
        homepage_url="https://grok.com/",
        allowed_hosts=("grok.com", "x.com", "x.ai", "twitter.com"),
        cookie_hosts=("grok.com", "x.com", "x.ai"),
        auth_cookie_hints=("sso", "sso-rw", "auth_token", "ct0", "session"),
        supports_protocol_quota=False,
        color="#18181b",
        icon="b-grok",
        status_text="网页隔离",
    ),
    ProviderSpec(
        id="deepseek",
        name="DeepSeek",
        short_name="DeepSeek",
        entry_url="https://chat.deepseek.com/",
        homepage_url="https://chat.deepseek.com/",
        allowed_hosts=("chat.deepseek.com", "deepseek.com"),
        cookie_hosts=("chat.deepseek.com", "deepseek.com"),
        auth_cookie_hints=("ds_session_id", "HWWAFSESID", "session", "token"),
        supports_protocol_quota=False,
        color="#4d6bfe",
        icon="b-deepseek",
        overseas=False,
        status_text="网页隔离",
    ),
    ProviderSpec(
        id="xiaodou",
        name="小豆 · 豆包",
        short_name="豆包",
        entry_url="https://www.doubao.com/",
        homepage_url="https://www.doubao.com/",
        allowed_hosts=("doubao.com", "www.doubao.com", "bytedance.com"),
        cookie_hosts=("doubao.com", "www.doubao.com"),
        auth_cookie_hints=("sessionid", "sessionid_ss", "sid_tt", "uid_tt"),
        supports_protocol_quota=True,
        color="#3b82f6",
        icon="b-doubao",
        overseas=False,
        status_text="协议 + 网页",
    ),
    ProviderSpec(
        id="perplexity",
        name="Perplexity",
        short_name="Perplexity",
        entry_url="https://www.perplexity.ai/",
        homepage_url="https://www.perplexity.ai/",
        allowed_hosts=("perplexity.ai", "www.perplexity.ai"),
        cookie_hosts=("perplexity.ai", "www.perplexity.ai"),
        auth_cookie_hints=("__Secure-next-auth.session-token", "pplx.session-id", "session"),
        supports_protocol_quota=False,
        color="#20808d",
        icon="b-perplexity",
        status_text="网页隔离",
    ),
    ProviderSpec(
        id="instinct",
        name="Instinct",
        short_name="Instinct",
        entry_url="https://app.instinct.com/",
        homepage_url="https://app.instinct.com/",
        allowed_hosts=("app.instinct.com", "instinct.com"),
        cookie_hosts=("app.instinct.com", "instinct.com"),
        auth_cookie_hints=("session", "auth", "token", "sid"),
        supports_protocol_quota=False,
        color="#8b5cf6",
        icon="ai-instinct",
        status_text="网页隔离",
    ),
)

BUILTIN_PROVIDER_MAP: dict[str, ProviderSpec] = {p.id: p for p in BUILTIN_PROVIDERS}

# Map host fragments to built-in provider IDs for automatic profile discovery
_HOST_TO_PROVIDER: tuple[tuple[str, str], ...] = (
    ("muse.ai", "muse"),
    ("chatgpt.com", "chatgpt"),
    ("chat.openai.com", "chatgpt"),
    ("claude.ai", "claude"),
    ("hark.com", "hark"),
    ("cue.im", "cue"),
    ("manus.im", "cue"),
    ("gemini.google.com", "gemini"),
    ("grok.com", "grok"),
    ("deepseek.com", "deepseek"),
    ("doubao.com", "xiaodou"),
    ("perplexity.ai", "perplexity"),
    ("instinct.com", "instinct"),
)


def infer_provider_from_url_or_platform(social_platform: str = "", urls: list[str] | None = None) -> str | None:
    for token in re.split(r"[,;\s]+", (social_platform or "").strip().lower()):
        if not token:
            continue
        if token == "dot":
            return "chatgpt"
        if token == "doubao":
            return "xiaodou"
        if token in BUILTIN_PROVIDER_MAP:
            return token
    for raw_url in urls or ():
        host = (urlparse(str(raw_url or "")).hostname or "").lower()
        if not host:
            continue
        for suffix, pid in _HOST_TO_PROVIDER:
            if host == suffix or host.endswith("." + suffix):
                return pid
    return None


def make_custom_provider_id(name: str, entry_url: str) -> str:
    parsed = urlparse(entry_url.strip())
    seed = (parsed.hostname or name or "site").lower().replace("www.", "")
    slug = re.sub(r"[^a-z0-9]+", "-", seed).strip("-")[:32]
    if len(slug) < 2:
        slug = "site"
    return f"custom-{slug}"


def validate_custom_provider_input(payload: dict[str, Any]) -> tuple[str, str, str, str, list[str], str]:
    name = str(payload.get("name") or "").strip()[:48]
    entry_url = str(payload.get("entry_url") or payload.get("url") or "").strip()
    if not entry_url:
        raise ValueError("请输入自定义站点网址")
    if "://" not in entry_url:
        entry_url = "https://" + entry_url
    parsed = urlparse(entry_url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("自定义站点网址格式无效（需为有效 http/https 链接）")
    host = parsed.hostname.lower().strip(".")
    if not name:
        name = host.removeprefix("www.").split(".")[0].capitalize()[:32] or host[:32]
    short_name = str(payload.get("short_name") or name).strip()[:20] or name[:20]

    raw_id = str(payload.get("id") or "").strip().lower()
    pid = raw_id if raw_id else make_custom_provider_id(name, entry_url)
    if not _CUSTOM_ID_RE.fullmatch(pid):
        raise ValueError("自定义站点 ID 必须以 custom- 开头并仅包含小写字母、数字和连字符")

    raw_hosts = payload.get("allowed_hosts") or []
    if isinstance(raw_hosts, str):
        raw_hosts = [x.strip() for x in re.split(r"[\s,;]+", raw_hosts) if x.strip()]
    hosts: list[str] = [host]
    bare = host.removeprefix("www.")
    if bare and bare not in hosts:
        hosts.append(bare)
    for extra in raw_hosts:
        clean = str(extra or "").strip().lower().lstrip(".")
        if clean and clean not in hosts:
            hosts.append(clean)

    color = str(payload.get("color") or "#6366f1").strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#6366f1"

    return pid, name, short_name, entry_url, hosts, color


def row_to_custom_spec(row: sqlite3.Row) -> ProviderSpec:
    try:
        hosts = tuple(str(h) for h in json.loads(row["allowed_hosts_json"] or "[]") if str(h).strip())
    except ValueError:
        hosts = ()
    parsed_host = (urlparse(str(row["entry_url"] or "")).hostname or "").lower()
    if parsed_host and parsed_host not in hosts:
        hosts = (parsed_host, *hosts)
    return ProviderSpec(
        id=str(row["id"]),
        name=str(row["name"]),
        short_name=str(row["short_name"] or row["name"]),
        entry_url=str(row["entry_url"]),
        homepage_url=str(row["entry_url"]),
        allowed_hosts=hosts,
        cookie_hosts=hosts,
        auth_cookie_hints=("session", "token", "sid", "auth", "uid"),
        supports_protocol_quota=False,
        color=str(row["color"] or "#6366f1"),
        icon="ai-custom",
        is_custom=True,
        overseas=True,
        status_text="自定义站点",
    )


def list_all_providers(conn: sqlite3.Connection) -> list[ProviderSpec]:
    out = list(BUILTIN_PROVIDERS)
    rows = conn.execute("SELECT * FROM ext_ai_custom_providers ORDER BY created_at ASC, id ASC").fetchall()
    for r in rows:
        out.append(row_to_custom_spec(r))
    return out


def resolve_provider(conn: sqlite3.Connection, provider_id: str) -> ProviderSpec | None:
    clean = str(provider_id or "").strip().lower()
    if clean in BUILTIN_PROVIDER_MAP:
        return BUILTIN_PROVIDER_MAP[clean]
    row = conn.execute("SELECT * FROM ext_ai_custom_providers WHERE id = ?", (clean,)).fetchone()
    return row_to_custom_spec(row) if row is not None else None
