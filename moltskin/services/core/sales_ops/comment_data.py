"""Normalize a comment without confusing its author, post, and conversation."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

from . import store

HOSTS = {
    "linkedin": ("linkedin.com", "www.linkedin.com"),
    "douyin": ("douyin.com", "www.douyin.com", "v.douyin.com"),
    "tiktok": ("tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"),
    "instagram": ("instagram.com", "www.instagram.com"),
    "youtube": ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"),
}
POST_PATH = {
    "linkedin": r"/(?:posts|feed/update|pulse)/[^/]+",
    "douyin": r"/(?:video|note)/[^/]+",
    "tiktok": r"/(?:@[^/]+/(?:video|photo)|t)/[^/]+",
    "instagram": r"/(?:p|reel|tv)/[^/]+",
    "youtube": r"/(?:shorts|live|post)/[^/]+",
}
PROFILE_PATH = {
    "linkedin": r"/(?:in|company|school)/[^/]+(?:/posts|/recent-activity(?:/all)?)?",
    "douyin": r"/user/[^/]+",
    "tiktok": r"/@[^/]+",
    "instagram": r"/(?!accounts$|explore$|direct$|reels$|stories$|p$|reel$)[\w.]+",
    "youtube": r"/(?:@[^/]+|(?:channel|c|user)/[^/]+)(?:/videos|/shorts)?",
}
MAX_IMPORT = 5000
CONTACT_COLUMNS = {
    "company": "公司", "role_title": "职位", "email": "邮箱", "phone": "电话",
    "whatsapp": "WhatsApp", "followers_count": "粉丝数",
}


def text(item, *keys, limit=500):
    for key in keys:
        value = item.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()[:limit]
    return ""


def web_url(value: str) -> str:
    """Only plain HTTP(S) links are ever presented to the user."""
    if not isinstance(value, str) or not value or len(value) > 2048 or re.search(r"[\x00-\x20\\]", value):
        return ""
    try:
        u = urlsplit(value)
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.port is not None:
            return ""
        return urlunsplit((u.scheme, u.netloc.lower(), u.path, u.query, ""))
    except ValueError:
        return ""


def platform(url: str) -> str:
    host = urlsplit(web_url(url)).hostname
    return next((key for key, hosts in HOSTS.items() if host in hosts), "")


def link_type(url: str) -> str:
    channel = platform(url)
    if not channel:
        return ""
    parsed = urlsplit(url)
    path = parsed.path.rstrip("/")
    if re.search(r"(?:^|/)(?:\.|%2e){1,2}(?:/|$)|%2f|%5c", path, re.I):
        return ""
    if parsed.hostname in ("v.douyin.com", "vm.tiktok.com", "vt.tiktok.com", "youtu.be") and re.fullmatch(r"/[\w-]+", path):
        return "post"
    if channel == "youtube" and path == "/watch" and parse_qs(parsed.query).get("v"):
        return "post"
    if re.fullmatch(POST_PATH[channel], path):
        return "post"
    return "profile" if re.fullmatch(PROFILE_PATH[channel], path) else ""


def post_url(value: str) -> str:
    """A Douyin modal shares the host profile's path, but identifies a specific work."""
    url = web_url(value)
    if url.startswith("https://") and platform(url) == "douyin":
        query = parse_qs(urlsplit(url).query)
        modal = query.get("modal_id", [""])[0]
        if modal.isdigit():
            return "https://www.douyin.com/video/" + modal
    return url


def canonical(url: str) -> str:
    if not url:
        return ""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").removeprefix("www.")
    if host == "linkedin.com":
        activity = re.search(r"(?:-activity-|/urn:li:activity:)(\d{8,})(?:[-/]|$)", unquote(parsed.path))
        if activity:
            return "linkedin.com/feed/update/urn:li:activity:" + activity[1]
    if host == "youtu.be":
        return "youtube.com/watch?v=" + parsed.path.strip("/")
    if host in ("youtube.com", "m.youtube.com") and parsed.path == "/watch":
        return "youtube.com/watch?v=" + parse_qs(parsed.query).get("v", [""])[0]
    return host + parsed.path.rstrip("/")


def _digest(parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def normalize(raw: dict, *, channel="", source_url="", context="", profile_id="") -> dict:
    if not isinstance(raw, dict):
        raise ValueError("每一条评论都必须有作者和正文")
    author = raw.get("author") if isinstance(raw.get("author"), dict) else raw
    name = text(author, "author", "作者", "评论用户", "name", "nickname", "display_name", "displayName", "昵称", limit=120)
    handle = text(author, "social_handle", "username", "unique_id", "handle", "账号", "用户账号", limit=100)
    uid = text(author, "author_id", "user_id", "sec_uid", "uid", "用户ID", limit=180)
    if author is not raw:
        uid = uid or text(author, "id", limit=180) or text(raw, "author_id", "user_id", limit=180)
        handle = handle or text(raw, "handle", "social_handle", limit=100)
    body = text(raw, "text", "comment", "comment_text", "content", "评论", "评论原文", "原评", limit=8001)
    if not handle and re.fullmatch(r"@[\w.-]+", name):
        handle = name
    if not body or not (name or handle or uid):
        raise ValueError("缺少评论作者或评论原文")
    if len(body) > 8000:
        raise ValueError("单条评论超过 8000 字，请分段核对")
    post = post_url(source_url or text(raw, "post_url", "source_url", "来源链接", "原帖", "来源帖子", limit=2048))
    home = web_url(text(author, "profile_url", "author_url", "user_url", "用户主页", "主页", limit=2048))
    if author is not raw and not home:
        home = web_url(text(raw, "profile_url", "author_url", limit=2048))
    # Site CLI records may include the author's link in url. Only promote
    # recognized profile paths, never a link to the discussion itself.
    if not home and raw.get("url") and link_type(raw["url"]) == "profile":
        home = web_url(raw["url"])
    channel = platform(post) or store.normalize_channel(
        text(raw, "platform", "channel", "平台") or platform(home) or channel or "other"
    )
    if home and (canonical(home) == canonical(post) or
                 (channel in HOSTS and (platform(home) != channel or link_type(home) != "profile"))):
        home = ""
    if not handle and home and channel in ("instagram", "tiktok", "linkedin", "youtube"):
        path = urlsplit(home).path.strip("/")
        if channel not in ("linkedin", "youtube") or path.startswith(("in/", "@")):
            handle = path.split("/")[1] if channel == "linkedin" else path.split("/")[0]
    if not home and channel in ("instagram", "tiktok", "youtube") and re.fullmatch(r"@?[\w.-]{2,64}", handle):
        slug = handle.lstrip("@")
        if slug.strip("."):
            home = "https://www." + HOSTS[channel][0] + ("/" if channel == "instagram" else "/@") + slug
    account = ("id:" + uid if uid else "profile:" + canonical(home) if home
               else "handle:" + handle.lstrip("@").casefold() if handle else "")
    comment_id = text(raw, "comment_id", "cid", "评论ID", limit=200)
    permalink = web_url(text(raw, "comment_url", "permalink", "评论链接", limit=2048))
    if permalink and channel in HOSTS and platform(permalink) != channel:
        permalink = ""
    posted_at = text(raw, "posted_at", "published_at", "timestamp", "评论时间", limit=64)
    raw_kind = text(raw, "item_type", "来源类型", limit=32).lower()
    item_type = "post_author" if raw_kind in ("post_author", "author", "post", "发帖人", "帖子作者") else "comment"
    normalized = " ".join(body.split())
    context = (context or text(raw, "context", "post_title", "title", "作品标题", "原帖摘要", limit=600))[:600]
    # Display names are evidence, never a cross-comment customer identity.
    scope = canonical(post) or text(raw, "post_id", "source_ref", "作品ID") or context[:160]
    key_parts = [channel, scope, account or name, comment_id, normalized]
    if item_type == "post_author":
        key_parts = ["post_author", *key_parts]
    key = _digest(key_parts)
    # Preserve explicitly supplied contact fields on import. Do not infer them
    # from a public comment or ask the classifier to fill missing details.
    extras = {k: v for k, label in CONTACT_COLUMNS.items() if (v := text(raw, k, label, limit=200))}
    return {
        **extras,
        "key": key, "account": account, "channel": channel, "name": name or handle or uid,
        "handle": handle[:100], "author_id": uid, "profile_url": home, "text": body,
        "item_type": item_type,
        "comment_id": comment_id, "comment_url": permalink, "source_url": post, "posted_at": posted_at,
        "context": context,
        "profile_id": profile_id,
    }


def is_comment(data: dict, source_url: str) -> bool:
    """Recognize actual comment-shaped scraper records, not a generic list of post authors."""
    action = str(data.get("action") or "")
    if action:
        return action in ("comments", "comment", "search_comments")
    return bool(data.get("comment_text") or data.get("comment_id") or (
        data.get("text") and (data.get("author") or data.get("username")) and link_type(source_url) == "post"
    ))


def parse_import(content: str) -> list[dict]:
    """Accept a quoted CSV, a JSON array, or one tab-separated author/comment pair per line."""
    value = content.lstrip("\ufeff").strip()
    if not value:
        raise ValueError("请粘贴或导入评论")
    if value[:1] in ("[", "{"):
        try:
            data = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"评论 JSON 第 {exc.lineno} 行格式错误") from exc
        if isinstance(data, dict):
            data = data.get("items", [data])
        if not isinstance(data, list):
            raise ValueError("评论 JSON 需要是数组")
        return data
    try:
        first = value.splitlines()[0]
        delimiter = "\t" if "\t" in first else ","
        if any(key.strip().strip('"') in ("text", "comment_text", "comment", "content", "评论原文", "评论", "原评")
               for key in first.split(delimiter)):
            reader = csv.DictReader(io.StringIO(value), delimiter=delimiter, strict=True)
            rows = list(reader)
            if {"客户ID", "判断方式", "评论原文", "发现时间"}.issubset(reader.fieldnames or ()):
                # Only undo the spreadsheet protection on our own evidence exports.
                for row in rows:
                    for k, v in row.items():
                        if isinstance(v, str) and v.startswith("'") and v[1:].lstrip().startswith(("=", "+", "-", "@")):
                            row[k] = v[1:]
            return rows
        result = []
        for line in value.splitlines():
            if not line.strip():
                continue
            sep = "\t" if "\t" in line else "|"
            author, _, comment = line.partition(sep)
            result.append({"author": author, "text": comment})
        return result
    except csv.Error as exc:
        raise ValueError("评论表格格式有误，请检查列名与引号") from exc
