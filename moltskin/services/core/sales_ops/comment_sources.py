"""Source validation, read-only browsing and conversion of existing scraper results."""
from __future__ import annotations

import json
import random
import re
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import cdp, config, db, launcher, memory_governor
from ..scraper_ops.site_hub import get_collect_policies
from . import comment_data as data, comment_dom, comment_intent as intent, radar

MAX_SOURCES = 48
MAX_CONTENT = 5 * 1024 * 1024
PACE_CONFIG = {
    "careful": {"scroll_min": 1.15, "scroll_max": 2.1, "rounds": 36, "cooldown_min": 1.2, "cooldown_max": 2.4},
    "standard": {"scroll_min": 0.45, "scroll_max": 0.85, "rounds": 30, "cooldown_min": 0.25, "cooldown_max": 0.65},
    "fast": {"scroll_min": 0.25, "scroll_max": 0.45, "rounds": 24, "cooldown_min": 0.0, "cooldown_max": 0.15},
}


_progress = threading.local()
_COUNT_TITLE = re.compile(r"^[\d.,\s]+[KkMmWw万千]?$")
_LOAD_TIMEOUT = 25.0
_LIST_QUIET = 6.0
_LOGIN_REQUIRED = "该窗口尚未登录目标平台，请打开窗口登录后重试"


def _report(**fields):
    """Forward live progress (stage / tab / items found) to the job runner on this worker thread."""
    fn = getattr(_progress, "fn", None)
    if fn:
        try:
            fn(**fields)
        except Exception:  # noqa: BLE001
            pass


def frame(jid, pid):
    """Only show the current reading tab. The user's front page may be unrelated."""
    with db.session() as conn:
        if not conn.execute(
            "SELECT 1 FROM sales_comment_sources WHERE job_id=? AND profile_id=? LIMIT 1", (jid, pid)
        ).fetchone():
            raise KeyError("该窗口不属于此任务")
        src = conn.execute("""
            SELECT id,target_id FROM sales_comment_sources
            WHERE job_id=? AND profile_id=? AND status='running' AND fetched=0 AND target_id<>''
            ORDER BY id DESC LIMIT 1
        """, (jid, pid)).fetchone()
        row = conn.execute("SELECT status, user_data_dir FROM profiles WHERE id=?", (pid,)).fetchone()
    if not row or row["status"] != "running":
        return {"image": None, "running": False, "live": False}
    unavailable = {"image": None, "running": True, "live": False}
    if not src:
        return unavailable
    path = config.stored_profile_directory(pid, row["user_data_dir"])
    tid = src["target_id"]
    try:
        shot = cdp.screenshot(path, target_id=tid, image_format="jpeg", timeout=2.0)
    except Exception:  # noqa: BLE001 - tab may have just closed
        return unavailable
    if shot.get("target_id") != tid or not shot.get("data_base64"):
        return unavailable
    # A slow screenshot may finish after this window has moved on to the next post.
    with db.session() as conn:
        if not conn.execute("""
            SELECT 1 FROM sales_comment_sources WHERE id=? AND status='running' AND fetched=0 AND target_id=?
        """, (src["id"], tid)).fetchone():
            return unavailable
    return {"image": "data:image/jpeg;base64," + shot["data_base64"], "running": True, "live": True,
            "source_id": src["id"], "target_id": tid}


def _keyword_url(channel: str, query: str) -> str:
    if channel == "douyin":
        return "https://www.douyin.com/search/" + quote(query, safe="")
    if channel == "youtube":
        return "https://www.youtube.com/results?search_query=" + quote(query, safe="")
    return radar.build_platform_radar_url(channel, "keyword_comments", keywords=query)


def parse_seed_queries(raw: str) -> list[str]:
    if not raw or not str(raw).strip():
        return []
    out, seen = [], set()
    for part in re.split(r"[\r\n,，;；]+", str(raw)):
        q = " ".join(part.split())[:80]
        if q and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out[:12]


def check_access(pid, allowed):
    if allowed is not None and pid not in allowed:
        raise PermissionError("当前令牌无权访问该来源的浏览器窗口")


def _profile(pid, allowed=None):
    check_access(pid, allowed)
    if not pid:
        raise ValueError("请为网页来源选择浏览器窗口")
    with db.session() as conn:
        row = conn.execute(
            "SELECT id, status, user_data_dir, store_guard_enabled FROM profiles WHERE id=?", (pid,)
        ).fetchone()
    if not row:
        raise ValueError("所选浏览器窗口不存在，请重新选择")
    if row["store_guard_enabled"] or get_collect_policies().get(pid) == "deny":
        raise ValueError("该窗口已启用店铺保护或禁止采集，请换一个窗口")
    return row


def _browser_url(value):
    url = data.post_url(value)
    if not url.startswith("https://") or not data.link_type(url):
        raise ValueError("请使用领英、抖音、TikTok、Instagram 或 YouTube 的 HTTPS 帖子、视频或主页链接")
    return url


def tabs(pid, allowed):
    row = _profile(pid, allowed)
    if row["status"] != "running":
        raise ValueError("请先启动所选窗口并打开评论区")
    try:
        pages = cdp.list_pages(config.stored_profile_directory(pid, row["user_data_dir"]), timeout=4)
    except Exception as exc:
        raise ValueError("无法连接所选窗口，请确认浏览器已就绪") from exc
    result = []
    for page in pages:
        url = data.post_url(page.get("url"))
        if url.startswith("https://") and data.link_type(url) == "post" and page.get("target_id"):
            result.append({
                "target_id": page["target_id"], "url": url,
                "title": str(page.get("title") or url)[:120], "channel": data.platform(url),
            })
    return result


def _scraper(job_id, allowed):
    with db.session() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scraper_jobs'").fetchone():
            raise ValueError("还没有可导入的采集任务")
        job = conn.execute("SELECT name FROM scraper_jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise ValueError("采集任务不存在")
        rows = conn.execute("""
            SELECT source_url, profile_id, data_json FROM scraper_records WHERE job_id=? ORDER BY captured_at, id
        """, (job_id,))
        records = []
        for row in rows:
            pid = str(row["profile_id"] or "")
            check_access(pid, allowed)
            try:
                raw = json.loads(row["data_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            post = data.text(raw, "post_url", "source_url", limit=2048) or row["source_url"]
            if not data.is_comment(raw, post):
                continue
            try:
                records.append(data.normalize(raw, source_url=post, profile_id=pid))
            except ValueError:
                continue
            if len(records) > data.MAX_IMPORT:
                raise ValueError(f"单次最多导入 {data.MAX_IMPORT} 条评论，请分批导入")
    if not records:
        raise ValueError("采集结果中没有带作者和正文的评论，不能把视频或作者列表当成评论")
    return {"kind": "scraper", "title": str(job["name"])[:120], "job_id": job_id}, records


def _import(source, pid):
    text = source.get("content") or ""
    if len(text.encode("utf-8")) > MAX_CONTENT:
        raise ValueError("单次评论文件上限为 5 MB")
    rows = data.parse_import(text)
    if not 1 <= len(rows) <= data.MAX_IMPORT:
        raise ValueError(f"请导入 1 至 {data.MAX_IMPORT} 条评论")
    url = source.get("url", "").strip()
    if url and not data.web_url(url):
        raise ValueError("原帖链接格式错误")
    records = []
    for index, raw in enumerate(rows, 1):
        try:
            records.append(data.normalize(
                raw, channel=source.get("channel", ""), profile_id=pid, source_url=url,
                context=source.get("context", "").strip(),
            ))
        except ValueError as exc:
            raise ValueError(f"第 {index} 条评论无效，{exc}") from exc
    return {
        "kind": "import", "title": source.get("title", "").strip() or f"导入 {len(rows)} 条评论",
        "profile_id": pid, "channel": records[0]["channel"], "url": url,
    }, records


def prepare(
    sources,
    allowed,
    *,
    brief: str = "",
    mode: str = "ai",
    scope: str = "both",
    pace: str = "standard",
    seed_queries: str = "",
):
    """Validate the whole task before any launch, paid inference or lead write."""
    if not 1 <= len(sources) <= MAX_SOURCES:
        raise ValueError(f"每次请添加 1 至 {MAX_SOURCES} 个来源")
    clean_scope = scope if scope in ("both", "authors", "comments") else "both"
    clean_pace = pace if pace in PACE_CONFIG else "standard"
    manual_seeds = parse_seed_queries(seed_queries)

    # Expand AI auto-discovery windows into per-platform planned keyword sources.
    auto_rows = [s for s in sources if s.get("kind") == "auto"]
    planned_queries: list[dict[str, str]] = []
    expanded: list[dict] = []
    if auto_rows:
        if not str(brief or "").strip() and not manual_seeds and not any(str(s.get("query") or "").strip() for s in auto_rows):
            raise ValueError("请先填写产品和目标客户，AI 才能为你自动搜索开发")
        by_channel: dict[str, list[dict]] = {}
        for s in auto_rows:
            pid = str(s.get("profile_id") or "").strip()
            _profile(pid, allowed)
            ch = str(s.get("channel") or "").strip()
            if ch not in data.HOSTS:
                raise ValueError("请为所选开发窗口指定目标社媒平台")
            by_channel.setdefault(ch, []).append(s)
        max_per_ch = max(3, min(6, max(len(v) for v in by_channel.values()) * 2))
        qmap = intent.plan_search_queries(
            brief, list(by_channel), mode=mode, seed_queries=manual_seeds, max_per_channel=max_per_ch
        )
        for ch, win_list in by_channel.items():
            # Allow per-source manual seed override if supplied, else use AI/planned queries.
            ch_queries = qmap.get(ch) or []
            for q in ch_queries:
                planned_queries.append({"channel": ch, "query": q})
            for idx, q in enumerate(ch_queries):
                win = win_list[idx % len(win_list)]
                expanded.append({
                    "kind": "keyword",
                    "profile_id": str(win.get("profile_id") or "").strip(),
                    "channel": ch,
                    "query": q,
                    "origin": "auto",
                })
                if len(expanded) >= MAX_SOURCES:
                    break
            if len(expanded) >= MAX_SOURCES:
                break
        for s in sources:
            if s.get("kind") != "auto" and len(expanded) < MAX_SOURCES:
                expanded.append(s)
    else:
        expanded = list(sources)

    ready, profile_ids = [], set()
    count = 0
    for source in expanded:
        kind = source["kind"]
        pid = source.get("profile_id", "").strip()
        if kind == "scraper":
            spec, records = _scraper(source.get("job_id", ""), allowed)
        else:
            if kind != "import" or pid or allowed is not None:
                _profile(pid, allowed)
            if pid:
                profile_ids.add(pid)
            if kind == "import":
                spec, records = _import(source, pid)
            else:
                records = None
                if kind == "keyword":
                    channel = source.get("channel", "")
                    query = source.get("query", "").strip()
                    if channel not in data.HOSTS or not query or query in (".", ".."):
                        raise ValueError("请选择搜索平台并填写产品关键词")
                    url = _keyword_url(channel, query)
                    spec = {"kind": "keyword", "title": query, "channel": channel, "url": url}
                    if source.get("origin") == "auto":
                        spec["origin"] = "auto"
                elif kind in ("tab", "url"):
                    url = _browser_url(source.get("url", "").strip())
                    spec = {"kind": data.link_type(url), "title": url, "url": url, "channel": data.platform(url)}
                    if kind == "tab":
                        tid = source.get("target_id")
                        if not tid or spec["kind"] != "post":
                            raise ValueError("请指定一个正在显示作品的标签页")
                        spec.update(kind="tab", target_id=tid, title=source.get("title") or url)
                else:
                    raise ValueError("不支持的来源类型")
                spec["profile_id"] = pid
                spec["scope"] = clean_scope
                spec["pace"] = clean_pace
        if records:
            # Retain the empty binding in mixed jobs too. A token restricted to
            # selected windows must not inherit access to an unbound data set.
            profile_ids.update(r["profile_id"] for r in records)
            count += len(records)
        if count > data.MAX_IMPORT:
            raise ValueError(f"单任务导入上限为 {data.MAX_IMPORT} 条评论")
        ready.append((spec, records))
    return ready, profile_ids, planned_queries


def _matches(spec, current):
    if not current.startswith("https://") or data.platform(current) != spec["channel"]:
        return False
    if spec["kind"] == "keyword":
        now, expected = urlsplit(current), urlsplit(spec["url"])
        now_path = unquote(now.path).rstrip("/")
        exp_path = unquote(expected.path).rstrip("/")
        same_path = now_path == exp_path or (
            spec["channel"] == "tiktok" and {now_path, exp_path}.issubset({"/search", "/search/video"})
        )
        if not same_path:
            return False
        query = parse_qs(now.query)
        return all(query.get(k) == v for k, v in parse_qs(expected.query).items() if k in ("q", "keywords", "search_query"))
    if data.canonical(current) == data.canonical(spec["url"]):
        return True
    # Share links expand on arrival. Do not accept an unrelated redirected feed.
    original = urlsplit(spec["url"])
    if original.hostname in ("v.douyin.com", "vm.tiktok.com", "vt.tiktok.com") or original.path.startswith("/t/"):
        return data.link_type(current) == "post"
    return False


def _snapshot(path, tid, spec, limit, owned, stopped):
    discover = spec["kind"] in ("keyword", "profile")
    scope = spec.get("scope", "comments" if not owned else "both")
    pace_name = spec.get("pace", "standard")
    pace = PACE_CONFIG.get(pace_name, PACE_CONFIG["standard"])
    include_author = scope != "comments"
    include_comments = scope != "authors"
    found = {}
    author_captured = False
    title, can_expand = "", True
    idle = rounds = empty_polls = failures = 0
    stage = "loading" if owned else "reading"
    # Initial navigation and asynchronous lists have separate budgets. A
    # permanently busy list must never hold the window lease indefinitely.
    ready = False
    last_change = time.monotonic()
    deadline = last_change + _LOAD_TIMEOUT
    while True:
        if stopped():
            return [], ""
        script = comment_dom.expression(
            channel=spec["channel"], discover=discover, advance=owned, first=can_expand, limit=limit,
            expected=spec["url"], include_author=include_author, include_comments=include_comments,
        )
        try:
            result = cdp.evaluate(path, script, target_id=tid, isolated=True)
        except cdp.CDPError as exc:
            # The isolated world can disappear while Chromium commits a navigation.
            failures += 1
            missing = exc.code in ("TARGET_NOT_FOUND", "NO_PAGE_TARGET")
            exhausted = (ready or missing) and failures >= 3
            if not owned or time.monotonic() >= deadline or (ready and missing) or exhausted:
                raise ValueError("标签页已关闭或无法读取，请重新选择来源") from None
            time.sleep(0.4)
            continue
        failures = 0
        if result.get("target_id") != tid:
            raise ValueError("所选标签页已变更，请重新选择")
        snap = result.get("result") or {}
        if snap.get("net_error"):
            raise ValueError("无法连接目标平台，请检查该窗口的代理 IP 或网络设置")
        if snap.get("captcha_required"):
            raise ValueError("平台触发人机验证，请打开该窗口完成验证后重试")
        if snap.get("login_required"):
            raise ValueError(_LOGIN_REQUIRED)
        if snap.get("blocked"):
            raise ValueError("平台要求登录或验证，请在所选窗口手动完成后重试")
        current = data.post_url(snap.get("url"))
        blank = owned and not ready and snap.get("url", "") in ("", "about:blank")
        if not blank and not _matches(spec, current):
            raise ValueError("页面已跳转，请检查原帖链接、登录状态或重新选择标签页")
        if current and spec["kind"] == "post":
            # Pin an expanded share link even if the document is still loading.
            spec["url"] = current
        now = time.monotonic()
        if owned and (blank or not snap.get("ready", True)):
            if now >= deadline or now - last_change >= _LOAD_TIMEOUT:
                if found:
                    _report(partial_reason="目标页面加载超时")
                    break
                raise ValueError("目标页面加载超时，请检查该窗口代理网络是否通畅")
            time.sleep(0.35)
            continue
        if not ready:
            ready = True
            last_change = now
            deadline = now + _LOAD_TIMEOUT + pace["rounds"] * pace["scroll_max"]
        # Finding the publisher says nothing about whether the comment drawer
        # exists yet. Keep looking for its button, but expand it at most once.
        if snap.get("opened") or snap.get("items"):
            can_expand = False
        title = str(snap.get("title") or "")[:320]
        before = len(found)
        if discover:
            for item in snap.get("links", []):
                url = data.post_url(item.get("url"))
                if (url.startswith("https://") and data.platform(url) == spec["channel"]
                        and data.link_type(url) == "post"):
                    label = data.text(item, "title", limit=120)
                    if not label or len(label) < 4 or _COUNT_TITLE.match(label):
                        label = url
                    found.setdefault(data.canonical(url), {
                        "kind": "post", "channel": spec["channel"], "profile_id": spec["profile_id"],
                        "url": url, "title": label,
                        "scope": scope, "pace": pace_name,
                    })
                if len(found) >= limit:
                    break
        else:
            if include_author and not author_captured and isinstance(snap.get("post_author"), dict):
                try:
                    author_rec = data.normalize(
                        {**snap["post_author"], "item_type": "post_author"},
                        channel=spec["channel"], profile_id=spec["profile_id"],
                        source_url=current, context=title or snap.get("context") or "",
                    )
                    found.setdefault(author_rec["key"], author_rec)
                    author_captured = True
                except ValueError:
                    pass
            if include_comments:
                comment_cap = limit + (1 if author_captured else 0)
                for item in snap.get("items", []):
                    try:
                        record = data.normalize(
                            item, channel=spec["channel"], profile_id=spec["profile_id"],
                            source_url=current, context=snap.get("context") or title,
                        )
                    except ValueError:
                        continue
                    found.setdefault(record["key"], record)
                    if len(found) >= comment_cap:
                        break
        # A publisher never counts toward the comment quota or starts the
        # "no more comments" clock. Discovery counts unique post links only.
        count = len(found) - int(author_captured)
        next_stage = "scroll" if discover else "reading"
        if owned and not discover and include_comments and not count:
            next_stage = "waiting_comments"
        if next_stage != stage or len(found) != before:
            stage = next_stage
            _report(stage=stage, found=len(found))
        if snap.get("comments_login_required"):
            if not found:
                raise ValueError(_LOGIN_REQUIRED)
            _report(partial_reason="查看评论需要登录")
            break
        if not owned or (not discover and not include_comments and author_captured) or count >= limit:
            break
        busy = snap.get("busy")
        empty_polls = empty_polls + 1 if snap.get("empty") and not busy and not count else 0
        # An empty comment list does not rule out a still-loading author.
        if empty_polls >= 2 and (discover or not include_author or author_captured):
            if found:
                break
            raise ValueError("页面显示没有搜索结果" if discover else "页面显示暂无评论或评论已关闭")
        changed = len(found) > before or snap.get("opened")
        if changed:
            last_change = now
        idle = 0 if changed or busy else idle + 1
        if count and not busy:
            rounds += 1
            if rounds >= pace["rounds"] or (idle >= 4 and now - last_change >= _LIST_QUIET):
                break
        if now >= deadline or now - last_change >= _LOAD_TIMEOUT:
            if not found and busy:
                raise ValueError("搜索结果加载超时，请稍后重试" if discover else "评论区加载超时，请稍后重试")
            if found and (busy or not count):
                _report(partial_reason="搜索结果加载超时" if discover else "评论区等待超时")
            break
        time.sleep(random.uniform(pace["scroll_min"], pace["scroll_max"]))
    if not found:
        if discover:
            raise ValueError("未读到可用作品链接，请检查登录状态或换一组搜索词")
        if not include_comments:
            raise ValueError("未读到发帖人信息，请确认窗口已登录且能打开原帖")
        raise ValueError("未读到带作者和正文的评论，请确认原帖有评论、已登录并展开评论区，或改用导入")
    return list(found.values()), title


def collect(spec, limit, stopped):
    """Read a chosen tab as-is or use a new background tab exclusively owned by this task."""
    spec = dict(spec)
    pid = spec["profile_id"]
    row = _profile(pid)
    path = config.stored_profile_directory(pid, row["user_data_dir"])
    owned = spec["kind"] != "tab"
    tid = ""
    if not memory_governor.try_acquire_lease(pid, "sales_comments"):
        raise ValueError("该窗口正在执行其他采集任务，请稍后重试")
    try:
        if row["status"] != "running":
            if not owned:
                raise ValueError("所选窗口已关闭，请重新打开原帖")
            launcher.launch(pid, actor="sales_comments", background=True)
        if stopped():
            return [], ""
        if owned:
            tid = cdp.new_page(path, spec["url"], background=True)["target_id"]
        else:
            tid = spec["target_id"]
        _report(stage="loading" if owned else "reading", target_id=tid)
        return _snapshot(path, tid, spec, limit, owned, stopped)
    except ValueError:
        if tid:
            try:
                shot = cdp.screenshot(path, target_id=tid, image_format="jpeg", timeout=2.0)
                b64 = shot.get("data_base64") or ""
                if shot.get("target_id") == tid and b64 and len(b64) <= 900_000:
                    _report(error_image="data:image/jpeg;base64," + b64)
            except Exception:  # noqa: BLE001 - best-effort diagnostic frame
                pass
        raise
    except Exception as exc:
        raise ValueError("无法连接浏览器，请确认窗口可用、已登录并且能打开原帖") from exc
    finally:
        if owned and tid:
            try:
                page = next((p for p in cdp.list_pages(path, timeout=3) if p["target_id"] == tid), None)
                if page and _matches(spec, data.post_url(page.get("url"))):
                    cdp.close_page(path, tid)
            except Exception:  # The user may already have closed the page or window.
                pass
        memory_governor.release_lease(pid, reason="sales_comments")
