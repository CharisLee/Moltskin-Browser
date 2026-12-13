"""Source validation, read-only browsing and conversion of existing scraper results."""
from __future__ import annotations

import json
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import cdp, config, db, launcher, memory_governor
from ..scraper_ops.site_hub import get_collect_policies
from . import comment_data as data, comment_dom, radar

MAX_SOURCES = 24
MAX_CONTENT = 5 * 1024 * 1024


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


def prepare(sources, allowed):
    """Validate the whole task before any launch, paid inference or lead write."""
    if not 1 <= len(sources) <= MAX_SOURCES:
        raise ValueError(f"每次请添加 1 至 {MAX_SOURCES} 个来源")
    ready, profile_ids = [], set()
    count = 0
    for source in sources:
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
                    if channel == "douyin":
                        url = "https://www.douyin.com/search/" + quote(query, safe="")
                    else:
                        url = radar.build_platform_radar_url(channel, "keyword_comments", keywords=query)
                    spec = {"kind": "keyword", "title": query, "channel": channel, "url": url}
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
        if records:
            # Retain the empty binding in mixed jobs too. A token restricted to
            # selected windows must not inherit access to an unbound data set.
            profile_ids.update(r["profile_id"] for r in records)
            count += len(records)
        if count > data.MAX_IMPORT:
            raise ValueError(f"单任务导入上限为 {data.MAX_IMPORT} 条评论")
        ready.append((spec, records))
    return ready, profile_ids


def _matches(spec, current):
    if not current.startswith("https://") or data.platform(current) != spec["channel"]:
        return False
    if spec["kind"] == "keyword":
        now, expected = urlsplit(current), urlsplit(spec["url"])
        if unquote(now.path).rstrip("/") != unquote(expected.path).rstrip("/"):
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
    found = {}
    title, first, idle = "", True, 0
    for _ in range(24 if owned else 1):
        if stopped():
            return [], ""
        script = comment_dom.expression(
            channel=spec["channel"], discover=discover, advance=owned, first=first, limit=limit,
            expected=spec["url"],
        )
        try:
            result = cdp.evaluate(path, script, target_id=tid, isolated=True)
        except cdp.CDPError:
            if not owned or not first:
                raise ValueError("标签页已关闭或无法读取，请重新选择来源") from None
            time.sleep(0.4)
            continue
        if result.get("target_id") != tid:
            raise ValueError("所选标签页已变更，请重新选择")
        snap = result.get("result") or {}
        if snap.get("blocked"):
            raise ValueError("平台要求登录或验证，请在所选窗口手动完成后重试")
        current = data.post_url(snap.get("url"))
        if not current and owned and first:
            time.sleep(0.35)
            continue
        if not _matches(spec, current):
            raise ValueError("页面已跳转，请检查原帖链接、登录状态或重新选择标签页")
        if spec["kind"] == "post":
            # Once a short share URL expands, pin both reading and cleanup
            # to that exact post, even if the user starts navigating the tab.
            spec["url"] = current
        first = first and not (snap.get("opened") or snap.get("items"))
        title = str(snap.get("title") or "")[:320]
        before = len(found)
        for item in snap.get("links" if discover else "items", []):
            if discover:
                url = data.post_url(item.get("url"))
                if (url.startswith("https://") and data.platform(url) == spec["channel"]
                        and data.link_type(url) == "post"):
                    found.setdefault(data.canonical(url), {
                        "kind": "post", "channel": spec["channel"], "profile_id": spec["profile_id"],
                        "url": url, "title": data.text(item, "title", limit=120) or url,
                    })
            else:
                try:
                    record = data.normalize(
                        item, channel=spec["channel"], profile_id=spec["profile_id"],
                        source_url=current, context=snap.get("context") or title,
                    )
                except ValueError:
                    continue
                found.setdefault(record["key"], record)
            if len(found) >= limit:
                break
        idle = idle+1 if len(found) == before else 0
        if not owned or len(found) >= limit or (found and idle >= 4):
            break
        time.sleep(0.45)
    if not found:
        if discover:
            raise ValueError("未读到可用作品链接，请检查登录状态或直接粘贴视频、帖子链接")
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
        return _snapshot(path, tid, spec, limit, owned, stopped)
    except ValueError:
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
