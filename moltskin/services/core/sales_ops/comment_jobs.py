"""Bounded, checkpointed background work for the local sales workspace."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import random
from threading import Event, Lock
import time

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
                    store.add_source(conn, jid, item)
                    existing.add(key)
            conn.execute("UPDATE sales_comment_sources SET fetched=1,seen=? WHERE id=?", (len(items), sid))
        else:
            store.stage(conn, jid, sid, items)
            if title:
                conn.execute("UPDATE sales_comment_sources SET title=? WHERE id=?", (title[:120], sid))


def _judge(job, rows):
    brief, mode = job["brief"], job["mode"]
    if mode == "local":
        return intent.classify(rows, brief, mode), [""] * len(rows)
    target = agent_providers.resolve_model_target()
    keys = intent.inference_keys(rows, brief, target)
    known = store.previous_decisions(keys)
    pending = [row for row, key in zip(rows, keys, strict=True) if key not in known]
    fresh = iter(intent.classify(pending, brief, mode, target=target))
    return [known[key] if key in known else next(fresh) for key in keys], keys


def _work(job, source, stopped, release_window):
    sid, jid = source["id"], job["id"]
    if not source["fetched"]:
        discover = source["kind"] in ("keyword", "profile")
        limit = job["post_limit"] if discover else job["per_post"]
        spec = json.loads(source["spec"])
        spec.setdefault("scope", job.get("scope", "both"))
        spec.setdefault("pace", job.get("pace", "standard"))
        items, title = comment_sources.collect(spec, limit, stopped)
        if not items:
            return "queued"  # cooperatively paused inside the page reader
        _save_input(jid, sid, discover, items, title)
        if discover:
            return "completed"
        pace = comment_sources.PACE_CONFIG.get(spec.get("pace", "standard"), comment_sources.PACE_CONFIG["standard"])
        if pace["cooldown_max"] > 0 and source["kind"] == "post" and not stopped():
            time.sleep(random.uniform(pace["cooldown_min"], pace["cooldown_max"]))
        release_window()
    while not stopped():
        batch = _pending(sid, job["mode"])
        if not batch:
            return "completed"
        decisions, keys = _judge(job, [item for _, item in batch])
        # An in-flight model response always commits as one unit, even when
        # paused. A retry then starts at the first pending record only.
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            writer = store.LeadWriter(conn, set(json.loads(job["profile_ids"])) if job["scoped"] else None)
            for (rid, item), decision, key in zip(batch, decisions, keys, strict=True):
                writer.write(rid, item, decision, inference_key=key)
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
                        UPDATE sales_comment_sources SET status='queued',error=''
                        WHERE job_id=? AND status='failed'
                    """, (jid,))
                state = "paused" if action == "pause" else "running"
                if scoped and state == "running":
                    conn.execute("UPDATE sales_comment_jobs SET scoped=1 WHERE id=?", (jid,))
                conn.execute("UPDATE sales_comment_jobs SET status=?,updated_at=? WHERE id=?", (state, db.now(), jid))
            self._pump()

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
                        conn.execute(
                            "UPDATE sales_comment_sources SET status='completed' WHERE job_id=? AND status='queued'",
                            (jid,),
                        )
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
                    UPDATE sales_comment_sources SET status='running',attempts=attempts+1 WHERE id=?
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
                return store.get_job(conn, jid)["status"] != "running"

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
                conn.execute("UPDATE sales_comment_sources SET status=?,error=? WHERE id=?", (result, error, sid))
                states = {r[0] for r in conn.execute(
                    "SELECT DISTINCT status FROM sales_comment_sources WHERE job_id=?", (jid,)
                )}
                if not states.intersection(("running", "queued")):
                    status = "failed" if "failed" in states else "completed"
                    conn.execute("UPDATE sales_comment_jobs SET status=?,updated_at=? WHERE id=?", (status, db.now(), jid))
            self._pump()
