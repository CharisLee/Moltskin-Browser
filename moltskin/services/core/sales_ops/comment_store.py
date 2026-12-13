"""Durable comment checkpoints and atomic writes to the existing sales lead table."""
from __future__ import annotations

from collections import defaultdict
import csv
import io
import json
from uuid import uuid4

from .. import db
from . import store
from .comment_data import CONTACT_COLUMNS
from .comment_intent import Decision


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def ensure_tables(conn):
    store._ensure_tables(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sales_comment_jobs(
            id TEXT PRIMARY KEY, name TEXT NOT NULL, brief TEXT NOT NULL, mode TEXT NOT NULL,
            parallel INTEGER NOT NULL, per_post INTEGER NOT NULL, post_limit INTEGER NOT NULL,
            scope TEXT NOT NULL DEFAULT 'both', pace TEXT NOT NULL DEFAULT 'standard',
            target_leads INTEGER NOT NULL DEFAULT 0, planned_queries TEXT NOT NULL DEFAULT '[]',
            profile_ids TEXT NOT NULL, scoped INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sales_comment_sources(
            id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES sales_comment_jobs ON DELETE CASCADE,
            kind TEXT NOT NULL, title TEXT NOT NULL, profile_id TEXT NOT NULL, spec TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', fetched INTEGER NOT NULL DEFAULT 0,
            seen INTEGER NOT NULL DEFAULT 0, duplicates INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0)
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS sales_sources_job ON sales_comment_sources(job_id,status)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sales_comment_items(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT REFERENCES sales_comment_jobs ON DELETE CASCADE,
            source_id INTEGER REFERENCES sales_comment_sources ON DELETE CASCADE,
            fingerprint TEXT NOT NULL, channel TEXT NOT NULL, account TEXT NOT NULL, raw TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending', intent TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
            engine TEXT NOT NULL DEFAULT '', lead_id TEXT REFERENCES sales_leads(id) ON DELETE CASCADE,
            effect TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, inference_key TEXT NOT NULL DEFAULT '',
            UNIQUE(job_id,fingerprint))
    """)
    job_cols = {row[1] for row in conn.execute("PRAGMA table_info(sales_comment_jobs)")}
    for col, ddl in (
        ("scoped", "INTEGER NOT NULL DEFAULT 0"),
        ("scope", "TEXT NOT NULL DEFAULT 'both'"),
        ("pace", "TEXT NOT NULL DEFAULT 'standard'"),
        ("target_leads", "INTEGER NOT NULL DEFAULT 0"),
        ("planned_queries", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        if col not in job_cols:
            conn.execute(f"ALTER TABLE sales_comment_jobs ADD COLUMN {col} {ddl}")
    if "inference_key" not in {row[1] for row in conn.execute("PRAGMA table_info(sales_comment_items)")}:
        conn.execute("ALTER TABLE sales_comment_items ADD COLUMN inference_key TEXT NOT NULL DEFAULT ''")
    conn.execute("""CREATE INDEX IF NOT EXISTS sales_comments_inference
                    ON sales_comment_items(inference_key) WHERE inference_key<>'' AND lead_id IS NOT NULL""")
    for name, columns in (
        ("batch", "source_id,state,id"), ("view", "job_id,state,lead_id,id"),
        ("prior", "fingerprint,lead_id"), ("author", "channel,account,lead_id"), ("customer", "lead_id,id"),
    ):
        conn.execute(f"CREATE INDEX IF NOT EXISTS sales_comments_{name} ON sales_comment_items({columns})")


def new_job(
    conn,
    *,
    name,
    brief,
    mode,
    parallel,
    per_post,
    post_limit,
    sources,
    profile_ids,
    scoped=False,
    scope="both",
    pace="standard",
    target_leads=0,
    planned_queries=(),
):
    jid = "cj_" + uuid4().hex[:16]
    now = db.now()
    conn.execute("""
        INSERT INTO sales_comment_jobs(
            id,name,brief,mode,parallel,per_post,post_limit,scope,pace,target_leads,planned_queries,
            profile_ids,scoped,status,created_at,updated_at
        )
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'running',?,?)
    """, (
        jid, name, brief, mode, parallel, per_post, post_limit, scope, pace, int(target_leads or 0),
        encode(list(planned_queries or ())), encode(sorted(profile_ids)), scoped, now, now,
    ))
    for spec, records in sources:
        source_id = add_source(conn, jid, spec)
        if records is not None:
            stage(conn, jid, source_id, records)
    return jid


def add_source(conn, jid, spec):
    return conn.execute("""
        INSERT INTO sales_comment_sources(job_id,kind,title,profile_id,spec) VALUES(?,?,?,?,?)
    """, (jid, spec["kind"], spec["title"], spec.get("profile_id", ""), encode(spec))).lastrowid


def stage(conn, jid, sid, records):
    """Checkpoint the input before starting paid inference. A replay cannot duplicate rows."""
    inserted = 0
    now = db.now()
    for r in records:
        inserted += conn.execute("""
            INSERT INTO sales_comment_items(job_id,source_id,fingerprint,channel,account,raw,created_at)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(job_id,fingerprint) DO NOTHING
        """, (jid, sid, r["key"], r["channel"], r["account"], encode(r), now)).rowcount
    conn.execute("""
        UPDATE sales_comment_sources SET seen=?,duplicates=?,fetched=1 WHERE id=?
    """, (len(records), len(records)-inserted, sid))


def previous_decisions(keys):
    """Reuse a prior accepted judgment only while the corresponding customer still exists."""
    if not keys:
        return {}
    placeholders = ",".join("?" for _ in keys)
    with db.session() as conn:
        rows = conn.execute(f"""
            SELECT inference_key, intent, reason, engine FROM sales_comment_items
            WHERE inference_key<>'' AND lead_id IS NOT NULL AND inference_key IN ({placeholders})
        """, keys)
        return {row[0]: Decision("accepted", row[1], row[2], row[3]) for row in rows}


def _contact_keys(r):
    return store.compute_dedupe_keys(
        social_handle=r["handle"], channel=r["channel"], profile_url=r["profile_url"],
        email=r.get("email", ""), whatsapp=r.get("whatsapp", ""), phone=r.get("phone", ""),
    )


class LeadWriter:
    """One transaction and one contact lookup per batch, including concurrent first sightings."""

    def __init__(self, conn, allowed=None):
        self.conn = conn
        self.allowed = allowed
        self._by_channel = {}

    def matches(self, r):
        channel = r["channel"]
        if r["account"]:
            prior = self.conn.execute("""
                SELECT DISTINCT lead_id FROM sales_comment_items
                WHERE channel=? AND account=? AND lead_id IS NOT NULL LIMIT 2
            """, (channel, r["account"])).fetchall()
            if prior:
                return {row[0] for row in prior}
        keys = _contact_keys(r)
        if not keys:
            return set()
        if channel not in self._by_channel:
            index = defaultdict(set)
            for row in self.conn.execute(
                "SELECT id,dedupe_keys_json,phone,whatsapp FROM sales_leads WHERE channel=?", (channel,)
            ):
                for key in store._stored_keys(row):
                    index[key].add(row["id"])
            self._by_channel[channel] = index
        matches = {lead for key in keys for lead in self._by_channel[channel].get(key, ())}
        if r["author_id"] and matches:
            # A reused handle must not merge two distinct platform IDs.
            matches = {lead for lead in matches if not self.conn.execute("""
                SELECT 1 FROM sales_comment_items
                WHERE lead_id=? AND channel=? AND account LIKE 'id:%' AND account!=? LIMIT 1
            """, (lead, channel, r["account"])).fetchone()}
        return matches

    def write(self, row_id, r, decision, *, tier="", inference_key=""):
        conn = self.conn
        effect, lead_id = "", None
        if decision.state == "accepted":
            previous = conn.execute("""
                SELECT lead_id FROM sales_comment_items WHERE fingerprint=? AND lead_id IS NOT NULL LIMIT 1
            """, (r["key"],)).fetchone()
            matches = {previous[0]} if previous else self.matches(r)
            target = next(iter(matches), None)
            if len(matches) > 1:
                decision = Decision("review", "身份冲突", "匹配到多个客户，请先在客户档案中处理重复身份。", decision.engine)
            elif target and self.allowed is not None and conn.execute(
                "SELECT profile_id FROM sales_leads WHERE id=?", (target,)
            ).fetchone()[0] not in self.allowed:
                decision = Decision("review", "待核实", "需由有权访问原客户档案的成员确认。", decision.engine)
            elif previous:
                lead_id, effect = target, "known"
            else:
                effect = "appended" if target else "created"
                lead_id = self._save_evidence(r, decision, target, tier)
        conn.execute("""
            UPDATE sales_comment_items SET state=?,intent=?,reason=?,engine=?,lead_id=?,effect=?,inference_key=? WHERE id=?
        """, (decision.state, decision.intent, decision.reason, decision.engine, lead_id, effect, inference_key, row_id))
        return lead_id, effect

    def _save_evidence(self, r, decision, lead_id, tier):
        conn = self.conn
        pid = r["profile_id"]
        now = db.now()
        is_author = r.get("item_type") == "post_author"
        summary = f"【{decision.intent}】{decision.reason}"
        source = r["comment_url"] or r["source_url"]
        body_label = "原帖内容" if is_author else "评论原文"
        content = f"{summary}\n{body_label}　{r['text']}"
        if source:
            content += f"\n来源　{source}"
        if lead_id is None:
            tags = ["客户开发", "发帖人", decision.intent] if is_author else ["评论区找客", decision.intent]
            lead_id = store._insert_lead(conn, {
                **{k: r[k] for k in CONTACT_COLUMNS if k in r},
                "name": r["name"], "channel": r["channel"], "social_handle": r["handle"],
                "profile_url": r["profile_url"], "source_type": "post_author" if is_author else "comment",
                "source_ref": source,
                "profile_id": pid, "stage": "to_contact", "intent_tier": tier or "A",
                "tags": tags, "signal_reasons": [decision.reason],
                "notes": content[:2000],
            })
            if r["channel"] in self._by_channel:
                for key in _contact_keys(r):
                    self._by_channel[r["channel"]][key].add(lead_id)
        else:
            # A public comment is not a message addressed to our team. Keep reminders,
            # manual notes, customer stage, binding and send/reply timestamps intact.
            conn.execute("UPDATE sales_leads SET updated_at=? WHERE id=?", (now, lead_id))
        meta = {k: r[k] for k in ("key", "comment_id", "posted_at", "source_url", "comment_url")}
        meta.update(
            source="sales_post_author" if is_author else "sales_comment",
            item_type="post_author" if is_author else "comment",
            intent=decision.intent, reason=decision.reason,
        )
        conn.execute("""
            INSERT INTO sales_activities(id,lead_id,kind,direction,content,profile_id,meta_json,created_at)
            VALUES(?,?,'note','internal',?,?,?,?)
        """, ("sa_"+uuid4().hex[:12], lead_id, content, pid, encode(meta), now))
        return lead_id


def import_comment(writer, record, decision, tier):
    """Explicit import of raw scraper rows shares the same identity and evidence rules."""
    conn = writer.conn
    previous = conn.execute(
        "SELECT lead_id FROM sales_comment_items WHERE fingerprint=? AND lead_id IS NOT NULL LIMIT 1",
        (record["key"],),
    ).fetchone()
    if previous:
        return previous[0], "known"
    rid = conn.execute("""
        INSERT INTO sales_comment_items(fingerprint,channel,account,raw,created_at) VALUES(?,?,?,?,?)
    """, (record["key"], record["channel"], record["account"], encode(record), db.now())).lastrowid
    return writer.write(rid, record, decision, tier=tier)


def review(jid, row_id, action, reason="", *, allowed=None):
    if action not in ("accept", "ignore"):
        raise ValueError("请选择确认录入或忽略")
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM sales_comment_items WHERE job_id=? AND id=?", (jid, row_id)
        ).fetchone()
        if not row:
            raise KeyError("未找到评论")
        if row["state"] not in ("review", "ignored"):
            raise ValueError("评论已处理或仍在分析，请刷新")
        if action == "accept":
            reason = str(reason or "").strip()[:300]
            if not reason:
                raise ValueError("请填写人工确认的录入理由")
            judgment = Decision("accepted", "人工确认", reason, "manual")
        else:
            judgment = Decision("ignored", "已忽略", "人工核实后忽略。", "manual")
        lead_id, effect = LeadWriter(conn, allowed).write(row_id, json.loads(row["raw"]), judgment)
        if action == "accept" and not lead_id:
            raise ValueError("请检查原客户档案的访问权限和重复身份")
        conn.execute("UPDATE sales_comment_jobs SET updated_at=? WHERE id=?", (db.now(), jid))
    return {"lead_id": lead_id, "effect": effect}


def get_job(conn, jid):
    job = conn.execute("SELECT * FROM sales_comment_jobs WHERE id=?", (jid,)).fetchone()
    if not job:
        raise KeyError("未找到找客任务")
    return dict(job)


def visible(conn, job, allowed):
    if allowed is None:
        return True
    profiles = json.loads(job["profile_ids"])
    if not profiles or not set(profiles).issubset(allowed):
        return False
    # Leads can be rebound after a job has finished or manually confirmed by
    # a member with broader access. Check current bindings before showing IDs.
    return all(row[0] in allowed for row in conn.execute("""
        SELECT DISTINCT l.profile_id FROM sales_comment_items i
        JOIN sales_leads l ON i.lead_id=l.id WHERE i.job_id=? AND i.state='accepted'
    """, (job["id"],)))


def check_access(jid, allowed):
    with db.session() as conn:
        if not visible(conn, get_job(conn, jid), allowed):
            raise PermissionError("当前令牌无权访问该任务")


def history(allowed):
    with db.session() as conn:
        records = []
        for row in conn.execute("SELECT * FROM sales_comment_jobs ORDER BY created_at DESC"):
            if visible(conn, row, allowed):
                records.append({k: row[k] for k in ("id", "name", "mode", "status", "created_at")})
                if len(records) == 100:
                    break
    return records


def describe(jid):
    with db.session() as conn:
        conn.execute("BEGIN")
        job = get_job(conn, jid)
        job.pop("profile_ids")
        job.pop("scoped")
        try:
            job["planned_queries"] = json.loads(job.get("planned_queries") or "[]")
        except (TypeError, ValueError):
            job["planned_queries"] = []
        sources = conn.execute("""
            SELECT s.id,s.kind,s.title,s.profile_id,s.status,s.seen,s.duplicates,s.error,s.attempts,s.spec,
                COUNT(i.id) AS total,COUNT(CASE WHEN i.state!='pending' THEN 1 END) AS analyzed
            FROM sales_comment_sources s LEFT JOIN sales_comment_items i ON i.source_id=s.id
            WHERE s.job_id=? GROUP BY s.id ORDER BY s.id
        """, (jid,)).fetchall()
        job["sources"] = []
        for row in sources:
            source = dict(row)
            spec = json.loads(source.pop("spec"))
            source.update(channel=spec.get("channel", ""), url=spec.get("url", ""))
            job["sources"].append(source)
        job["summary"] = dict(conn.execute("""
            SELECT COUNT(*) AS total, COUNT(CASE WHEN state!='pending' THEN 1 END) AS analyzed,
                COUNT(DISTINCT lead_id) AS accepted, COUNT(CASE WHEN state='review' THEN 1 END) AS review,
                COUNT(CASE WHEN state='ignored' THEN 1 END) AS ignored,
                COUNT(CASE WHEN effect='created' THEN 1 END) AS created,
                COUNT(CASE WHEN effect='appended' THEN 1 END) AS appended,
                COUNT(CASE WHEN effect='known' THEN 1 END) AS known
            FROM sales_comment_items WHERE job_id=?
        """, (jid,)).fetchone())
        job["summary"]["duplicates"] = sum(s["duplicates"] for s in sources)
    return job


def _serialize(row):
    item = json.loads(row["raw"])
    item.pop("key", None)
    item.pop("account", None)
    item.setdefault("item_type", "comment")
    for k in ("id", "state", "intent", "reason", "engine", "effect", "lead_id", "created_at", "count"):
        if k in row.keys():
            item[k] = row[k]
    return item


def _filter(jid, state, q="", channel="", intent="", lead_id="", item_type=""):
    if state not in ("accepted", "review", "ignored"):
        raise ValueError("筛选状态无效")
    conditions, params = ["job_id=?", "state=?"], [jid, state]
    for name, value in (("channel", channel), ("intent", intent), ("lead_id", lead_id)):
        if value:
            conditions.append(name + "=?")
            params.append(value)
    if item_type in ("post_author", "comment"):
        conditions.append("COALESCE(json_extract(raw,'$.item_type'),'comment')=?")
        params.append(item_type)
    if q.strip():
        conditions.append("""instr(lower(
            json_extract(raw,'$.name') || ' ' || json_extract(raw,'$.handle') || ' ' ||
            json_extract(raw,'$.text') || ' ' || json_extract(raw,'$.context') || ' ' ||
            json_extract(raw,'$.author_id') || ' ' || intent || ' ' || reason
        ),lower(?))>0""")
        params.append(q.strip()[:160])
    return " AND ".join(conditions), params


def results(jid, state="accepted", *, page=1, limit=40, **filters):
    where, params = _filter(jid, state, **filters)
    group = "lead_id" if state == "accepted" and not filters.get("lead_id") else "id"
    with db.session() as conn:
        conn.execute("BEGIN")
        total = conn.execute(f"SELECT COUNT(DISTINCT {group}) FROM sales_comment_items WHERE {where}", params).fetchone()[0]
        rows = conn.execute(f"""
            SELECT i.*, matches.n AS count FROM sales_comment_items i JOIN (
                SELECT MAX(id) AS last_id, COUNT(*) AS n FROM sales_comment_items
                WHERE {where} GROUP BY {group}
            ) matches ON matches.last_id=i.id ORDER BY i.id DESC LIMIT ? OFFSET ?
        """, [*params, limit, (page-1)*limit]).fetchall()
    return {"items": [_serialize(item) for item in rows], "total": total, "page": page, "limit": limit}


def export_csv(jid, state="accepted", **filters):
    where, params = _filter(jid, state, **filters)
    columns = {
        "lead_id": "客户ID", "channel": "平台", "item_type_label": "来源类型",
        "name": "评论用户", "handle": "账号", "author_id": "用户ID",
        "profile_url": "用户主页", "text": "评论原文", "intent": "意向类型", "reason": "判断理由",
        "source_url": "原帖", "comment_url": "评论链接", "comment_id": "评论ID", "posted_at": "评论时间",
        "context": "原帖摘要", "profile_id": "窗口ID", "created_at": "发现时间", "engine": "判断方式",
        **CONTACT_COLUMNS,
    }
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(columns.values())
    with db.session() as conn:
        for row in conn.execute(f"SELECT * FROM sales_comment_items WHERE {where} ORDER BY id", params):
            item = _serialize(row)
            item["item_type_label"] = "发帖人" if item.get("item_type") == "post_author" else "评论区"
            cells = [str(item.get(k) or "") for k in columns]
            writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value for value in cells])
    return buffer.getvalue()
