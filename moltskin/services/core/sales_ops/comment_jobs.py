"""Bounded, checkpointed background work for the local sales workspace."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import random
import socket
import ssl
from threading import Event, Lock
import time

import httpx

from .. import agent_providers, db
from . import comment_data, comment_intent as intent, comment_sources, comment_store as store

MAX_WORKERS = 8
LOCAL_BATCH_SIZE = 128


def _pending(sid, mode):
    batch = []
    size = 0
    limit = LOCAL_BATCH_SIZE if mode == "local" else intent.BATCH_SIZE
    with db.session() as conn:
        for row in conn.execute("""
            SELECT id, raw FROM sales_comment_items
            WHERE source_id=? AND state='pending' ORDER BY id LIMIT ?
        """, (sid, limit)):
            item = json.loads(row["raw"])
            size += len(item["text"]) + len(item["context"])
            if mode == "ai" and batch and size > intent.PROMPT_CHARS:
                break
            batch.append((row["id"], item))
    return batch


def _save_input(jid, sid, discover, items, title):
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if discover:
            existing = {
                comment_data.canonical(json.loads(r[0])["url"])
                for r in conn.execute(
                    "SELECT spec FROM sales_comment_sources WHERE job_id=? AND kind IN ('post','tab')", (jid,)
                )
            }
            for item in items:
                key = comment_data.canonical(item["url"])
                if key not in existing:
                    store.add_source(conn, jid, item, parent_id=sid)
                    existing.add(key)
            conn.execute("UPDATE sales_comment_sources SET fetched=1,seen=? WHERE id=?", (len(items), sid))
        else:
            store.stage(conn, jid, sid, items)
            if title:
                conn.execute("UPDATE sales_comment_sources SET title=? WHERE id=?", (title[:120], sid))


def _judge_retry_delay(cause):
    """Retry only known transient transport/provider failures, never a bad model answer."""
    if isinstance(cause, httpx.HTTPStatusError):
        response = cause.response
        if response.status_code not in (408, 429, 500, 502, 503, 504, 529):
            return None
        # Gateways can wrap a permanent provider error in a 5xx. A bare 429 is ambiguous too.
        try:
            body = response.json()
        except ValueError:
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        code, kind = (error.get("code"), error.get("type")) if isinstance(error, dict) else (None, None)
        if any(tag in ("insufficient_quota", "insufficient_balance", "billing_hard_limit_reached",
                       "invalid_api_key", "authentication_error", "permission_error", "invalid_request_error")
               for tag in (code, kind)):
            return None
        if response.status_code == 429 and (code or kind) not in ("rate_limit_exceeded", "rate_limit_error"):
            return None
        after = response.headers.get("Retry-After")
        if after is not None:
            # Do not occupy a worker indefinitely or retry before the provider allows it.
            if not after.isdecimal() or len(after) > 2 or int(after) > 5:
                return None
            return max(int(after), 1)
    elif isinstance(cause, httpx.ConnectError):
        while cause:
            if isinstance(cause, ssl.SSLError) or (isinstance(cause, socket.gaierror) and cause.errno != socket.EAI_AGAIN):
                return None
            cause = cause.__cause__
    elif not isinstance(cause, (httpx.TimeoutException, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)):
        return None
    return random.uniform(0.8, 1.2)


def _judge(job, rows, stopped):
    brief, mode = job["brief"], job["mode"]
    if mode == "local":
        return intent.classify(rows, brief, mode), [""] * len(rows)
    target = agent_providers.resolve_model_target()
    keys = intent.inference_keys(rows, brief, target)
    known = store.previous_decisions(keys)
    pending = [row for row, key in zip(rows, keys, strict=True) if key not in known]
    # One extra call at most, on the same uncached rows and model. No browser or database writes here.
    for attempt in range(2):
        try:
            fresh = iter(intent.classify(pending, brief, mode, target=target))
            break
        except ValueError as exc:
            delay = _judge_retry_delay(exc.__cause__)
            if delay is None:
                raise
            if stopped():
                return None
            if attempt:
                raise
            while delay > 0:
                step = min(0.2, delay)
                time.sleep(step)
                if stopped():
                    return None
                delay -= step
    return [known[key] if key in known else next(fresh) for key in keys], keys


PLATFORM_NAMES = {"linkedin": "LinkedIn", "douyin": "抖音", "tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube"}
LEAD_EVENTS_PER_BATCH = 6


def _work(job, source, stopped, release_window):
    sid, jid = source["id"], job["id"]
    pid = source.get("profile_id") or ""
    if not source["fetched"]:
        discover = source["kind"] in ("keyword", "profile")
        limit = job["post_limit"] if discover else job["per_post"]
        spec = json.loads(source["spec"])
        spec.setdefault("scope", job.get("scope", "both"))
        spec.setdefault("pace", job.get("pace", "standard"))
        platform = PLATFORM_NAMES.get(spec.get("channel", ""), spec.get("channel", ""))
        if source["kind"] == "keyword":
            store.set_live(sid, stage="searching", found=0)
            store.log_event(jid, "search", f"在 {platform} 搜索「{spec.get('title', '')}」", source_id=sid, profile_id=pid)
        elif source["kind"] == "profile":
            store.set_live(sid, stage="searching", found=0)
            store.log_event(jid, "search", f"打开 {platform} 主页，收集可见作品", source_id=sid, profile_id=pid)
        elif source["kind"] in ("post", "tab"):
            store.set_live(sid, stage="opening", found=0)
            store.log_event(jid, "open", f"打开 {platform} 帖子，准备读取发帖人与评论区", source_id=sid, profile_id=pid,
                            meta={"url": spec.get("url", "")})
        partial = ""

        def progress(*, partial_reason="", **fields):
            nonlocal partial
            if partial_reason:
                partial = partial_reason
            store.set_live(sid, **fields)

        comment_sources._progress.fn = progress
        try:
            items, title = comment_sources.collect(spec, limit, stopped)
        finally:
            comment_sources._progress.fn = None
        if not items:
            store.set_live(sid, stage="", target_id="")
            return "queued"  # cooperatively paused inside the page reader
        _save_input(jid, sid, discover, items, title)
        note = f"{partial}，已保留读到的内容。" if partial else ""
        pace = comment_sources.PACE_CONFIG.get(spec.get("pace", "standard"), comment_sources.PACE_CONFIG["standard"])
        if discover:
            store.log_event(jid, "found", note + f"「{spec.get('title', '')}」找到 {len(items)} 个相关帖子，已加入阅读队列",
                            source_id=sid, profile_id=pid, meta={"count": len(items)})
            store.set_live(sid, stage="cooldown", target_id="")
            if pace["cooldown_max"] > 0 and not stopped():
                time.sleep(random.uniform(pace["cooldown_min"], pace["cooldown_max"]))
            store.set_live(sid, stage="")
            return "completed"
        authors = sum(1 for it in items if it.get("item_type") == "post_author")
        parts = [f"发帖人 {authors} 位"] if authors else []
        parts.append(f"评论 {len(items) - authors} 条")
        store.log_event(jid, "read", (note or "读完帖子：") + " · ".join(parts), source_id=sid, profile_id=pid,
                        meta={"count": len(items), "authors": authors, "url": spec.get("url", "")})
        if pace["cooldown_max"] > 0 and source["kind"] == "post" and not stopped():
            store.set_live(sid, stage="cooldown", target_id="")
            time.sleep(random.uniform(pace["cooldown_min"], pace["cooldown_max"]))
        release_window()
    while not stopped():
        batch = _pending(sid, job["mode"])
        if not batch:
            store.set_live(sid, stage="", target_id="")
            return "completed"
        store.set_live(sid, stage="judging", target_id="")
        judged = _judge(job, [item for _, item in batch], stopped)
        if judged is None:
            break  # Paused during retry backoff; resume from the saved batch.
        decisions, keys = judged
        # An in-flight model response always commits as one unit, even when
        # paused. A retry then starts at the first pending record only.
        tally, leads = Counter(), []
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            writer = store.LeadWriter(conn, set(json.loads(job["profile_ids"])) if job["scoped"] else None)
            for (rid, item), decision, key in zip(batch, decisions, keys, strict=True):
                lead_id, effect = writer.write(rid, item, decision, inference_key=key)
                tally["accepted" if lead_id else ("review" if decision.state == "accepted" else decision.state)] += 1
                if effect in ("created", "appended"):
                    leads.append((item, decision, lead_id, effect))
            for item, decision, lead_id, effect in leads[:LEAD_EVENTS_PER_BATCH]:
                who = "发帖人" if item.get("item_type") == "post_author" else "评论者"
                verb = "已录入客户表" if effect == "created" else "已追加到原客户档案"
                store.log_event(
                    jid, "lead", f"AI 判定{who}「{item.get('name', '')}」为「{decision.intent}」，{verb}",
                    source_id=sid, profile_id=pid, conn=conn,
                    meta={"lead_id": lead_id, "item_type": item.get("item_type", "comment"), "channel": item.get("channel", ""),
                          "reason": decision.reason},
                )
            store.log_event(
                jid, "judge",
                f"AI 判定 {len(batch)} 条：录入 {tally['accepted']} · 待核实 {tally['review']} · 忽略 {tally['ignored']}",
                source_id=sid, profile_id=pid, conn=conn, meta=dict(tally),
            )
    store.set_live(sid, stage="", target_id="")
    return "queued"


class CommentRunner:
    """One event-driven queue per local service, with workers started on demand."""

    def __init__(self):
        self._lock = Lock()
        self._closed = Event()
        self._pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="sales-comments")
        self._active = {}
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            store.ensure_tables(conn)
            # A service restart must never silently reopen tabs or spend model quota.
            conn.execute("UPDATE sales_comment_jobs SET status='paused',updated_at=? WHERE status='running'", (db.now(),))
            conn.execute("UPDATE sales_comment_sources SET status='queued' WHERE status='running'")

    def close(self):
        with self._lock:
            self._closed.set()
            with db.session() as conn:
                conn.execute("UPDATE sales_comment_jobs SET status='paused',updated_at=? WHERE status='running'", (db.now(),))
        self._pool.shutdown(wait=True, cancel_futures=False)

    def start(
        self,
        *,
        name,
        brief,
        mode,
        parallel,
        per_post,
        post_limit,
        sources,
        allowed,
        scope="both",
        pace="standard",
        target_leads=0,
        seed_queries="",
    ):
        if mode == "ai" and not intent.model_available():
            raise ValueError("请先在 AI 中控配置模型和 API Key，或明确选择本地规则")
        prepared, profile_ids, planned_queries = comment_sources.prepare(
            sources, allowed, brief=brief, mode=mode, scope=scope, pace=pace, seed_queries=seed_queries,
        )
        name = name.strip() or brief.strip()[:45] or prepared[0][0]["title"][:60]
        with self._lock:
            if self._closed.is_set():
                raise ValueError("服务正在退出")
            with db.session() as conn:
                jid = store.new_job(
                    conn, name=name, brief=brief.strip(), mode=mode, parallel=parallel, per_post=per_post,
                    post_limit=post_limit, sources=prepared, profile_ids=profile_ids, scoped=allowed is not None,
                    scope=scope, pace=pace, target_leads=target_leads, planned_queries=planned_queries,
                )
                windows = {spec.get("profile_id") for spec, _ in prepared if spec.get("profile_id")}
                if planned_queries:
                    store.log_event(
                        jid, "plan",
                        f"AI 拆解出 {len(planned_queries)} 组搜索词，派出 {len(windows)} 个窗口并行找客",
                        conn=conn, meta={"queries": [q["query"] for q in planned_queries]},
                    )
                else:
                    store.log_event(jid, "plan", f"任务开始：{len(prepared)} 个来源" + (
                        f"，{len(windows)} 个窗口" if windows else ""), conn=conn)
            self._pump()
        return jid

    def control(self, jid, action, *, scoped=False):
        with self._lock:
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                job = store.get_job(conn, jid)
                required = {"pause": "running", "resume": "paused", "retry": "failed"}
                if self._closed.is_set() or job["status"] != required.get(action):
                    raise ValueError("当前任务状态不允许该操作，请刷新")
                if action == "retry":
                    conn.execute("""
                        UPDATE sales_comment_sources SET status='queued',error='',error_image=''
                        WHERE job_id=? AND status='failed'
                    """, (jid,))
                state = "paused" if action == "pause" else "running"
                if scoped and state == "running":
                    conn.execute("UPDATE sales_comment_jobs SET scoped=1 WHERE id=?", (jid,))
                conn.execute("UPDATE sales_comment_jobs SET status=?,updated_at=? WHERE id=?", (state, db.now(), jid))
                store.log_event(jid, "control", {"pause": "任务已暂停", "resume": "任务继续执行", "retry": "重试失败的来源"}[action],
                                conn=conn)
            self._pump()

    def delete(self, jid):
        deadline = time.monotonic() + 3.0
        paused_running = False
        while True:
            with self._lock:
                if self._closed.is_set():
                    raise ValueError("服务正在退出")
                with db.session() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    job = store.get_job(conn, jid)
                    if job["status"] == "running":
                        conn.execute(
                            "UPDATE sales_comment_jobs SET status='paused',updated_at=? WHERE id=?",
                            (db.now(), jid),
                        )
                        store.log_event(jid, "control", "任务已暂停（准备删除）", conn=conn)
                        paused_running = True
                active = any(active_jid == jid for active_jid, _ in self._active.values())
                if not active:
                    with db.session() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        store.delete_job(conn, jid)
                    return
            if time.monotonic() >= deadline:
                raise ValueError(
                    "已暂停该任务，当前窗口正在收尾，请稍后再点一次删除"
                    if paused_running
                    else "任务正在收尾暂停，请稍后再试"
                )
            time.sleep(0.05)

    def _pump(self):
        """Claim only runnable units. A busy window never blocks an unrelated free one."""
        if self._closed.is_set() or len(self._active) >= MAX_WORKERS:
            return
        counts = Counter(jid for jid, _ in self._active.values())
        busy = {pid for _, pid in self._active.values() if pid}
        selected = []
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            jobs = {j["id"]: dict(j) for j in conn.execute("SELECT * FROM sales_comment_jobs WHERE status='running'")}
            reached_jobs = set()
            for jid, jdata in list(jobs.items()):
                goal = int(jdata.get("target_leads") or 0)
                if goal > 0:
                    acc = conn.execute(
                        "SELECT COUNT(DISTINCT lead_id) FROM sales_comment_items WHERE job_id=? AND state='accepted'",
                        (jid,),
                    ).fetchone()[0]
                    if acc >= goal:
                        reached_jobs.add(jid)
                        skipped = conn.execute(
                            "UPDATE sales_comment_sources SET status='completed' WHERE job_id=? AND status='queued'",
                            (jid,),
                        ).rowcount
                        if skipped:
                            store.log_event(jid, "goal", f"已达到目标 {goal} 位客户，停止剩余 {skipped} 个待处理来源", conn=conn)
                        still_running = conn.execute(
                            "SELECT 1 FROM sales_comment_sources WHERE job_id=? AND status='running' LIMIT 1",
                            (jid,),
                        ).fetchone()
                        if not still_running:
                            conn.execute(
                                "UPDATE sales_comment_jobs SET status='completed',updated_at=? WHERE id=?",
                                (db.now(), jid),
                            )
                            del jobs[jid]
            for row in conn.execute("""
                SELECT s.* FROM sales_comment_sources s JOIN sales_comment_jobs j ON j.id=s.job_id
                WHERE j.status='running' AND s.status='queued' ORDER BY s.id
            """):
                jid = row["job_id"]
                if jid in reached_jobs or jid not in jobs:
                    continue
                pid = row["profile_id"] if not row["fetched"] else ""
                if counts[jid] >= jobs[jid]["parallel"] or pid in busy:
                    continue
                if pid:
                    busy.add(pid)
                counts[jid] += 1
                selected.append((jobs[jid], dict(row), pid))
                if len(self._active)+len(selected) >= MAX_WORKERS:
                    break
            for _, source, _ in selected:
                conn.execute("""
                    UPDATE sales_comment_sources SET status='running',stage='',target_id='',error_image='',attempts=attempts+1 WHERE id=?
                """, (source["id"],))
        for job, source, pid in selected:
            self._active[source["id"]] = (job["id"], pid)
            self._pool.submit(self._run, job, source)

    def _run(self, job, source):
        jid, sid = job["id"], source["id"]

        def release_window():
            # Collection has closed its own tab and saved the input. A slow model
            # should occupy one worker, without keeping the next post from loading.
            with self._lock:
                self._active[sid] = (jid, "")
                self._pump()

        def stopped():
            if self._closed.is_set():
                return True
            with db.session() as conn:
                row = conn.execute("SELECT status FROM sales_comment_jobs WHERE id=?", (jid,)).fetchone()
                return not row or row["status"] != "running"

        error = ""
        try:
            result = "queued" if stopped() else _work(job, source, stopped, release_window)
        except ValueError as exc:
            result, error = "failed", str(exc)[:300]
        except Exception:
            result, error = "failed", "此来源处理失败，已保留完成的批次，请检查窗口与数据后重试"
        with self._lock:
            del self._active[sid]
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if result == "completed":
                    conn.execute(
                        "UPDATE sales_comment_sources SET status=?,error=?,stage='',target_id='',error_image='' WHERE id=?",
                        (result, error, sid),
                    )
                else:
                    conn.execute(
                        "UPDATE sales_comment_sources SET status=?,error=?,stage='',target_id='' WHERE id=?",
                        (result, error, sid),
                    )
                if error:
                    store.log_event(jid, "error", error, source_id=sid, profile_id=source.get("profile_id") or "", conn=conn)
                states = {r[0] for r in conn.execute(
                    "SELECT DISTINCT status FROM sales_comment_sources WHERE job_id=?", (jid,)
                )}
                if not states.intersection(("running", "queued")):
                    status = "failed" if "failed" in states else "completed"
                    prior = conn.execute("SELECT status FROM sales_comment_jobs WHERE id=?", (jid,)).fetchone()
                    conn.execute("UPDATE sales_comment_jobs SET status=?,updated_at=? WHERE id=?", (status, db.now(), jid))
                    if prior and prior[0] == "running":
                        s = conn.execute("""
                            SELECT COUNT(CASE WHEN effect='created' THEN 1 END), COUNT(CASE WHEN state='review' THEN 1 END)
                            FROM sales_comment_items WHERE job_id=?
                        """, (jid,)).fetchone()
                        store.log_event(
                            jid, "done" if status == "completed" else "error",
                            (f"任务完成：新录入 {s[0]} 位客户 · 待核实 {s[1]} 条" if status == "completed"
                             else f"部分来源失败：已录入 {s[0]} 位客户，可修复窗口后重试"),
                            conn=conn,
                        )
            self._pump()
