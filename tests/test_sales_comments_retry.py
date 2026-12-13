"""Offline checks for bounded AI retries against staged, disposable sales data."""
from __future__ import annotations

import json
import ssl
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from moltskin.services.core import agent_providers, db
from moltskin.services.core.sales_ops import comment_data, comment_jobs as jobs, comment_store as store


def _reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def _success():
    return _reply(json.dumps([{"id": 0, "state": "accepted", "intent": "询价", "reason": "询问价格"}]))


@pytest.fixture
def batch(data_dir, monkeypatch):
    target = dict(api_key="stub-secret", model="stub", base_url="https://stub.invalid/v1", provider_name="stub")
    monkeypatch.setattr(agent_providers, "resolve_model_target", lambda: target)
    http, waits = Mock(), []
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", http)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(sleep=waits.append))
    spec = {"kind": "tab", "title": "Offline", "url": "https://www.douyin.com/video/123"}
    row = comment_data.normalize({"author": "@buyer", "text": "怎么卖？"}, source_url=spec["url"])
    collect = Mock(return_value=([row], "Offline"))
    monkeypatch.setattr(jobs.comment_sources, "collect", collect)
    with db.session() as conn:
        conn.executescript(db.SCHEMA)
        store.ensure_tables(conn)
        jid = store.new_job(conn, name="offline", brief="鞋子", mode="ai", parallel=1, per_post=10,
                            post_limit=1, sources=[(spec, None)], profile_ids=[])
        job = dict(store.get_job(conn, jid))

    def run(stopped=lambda: False):
        with db.session() as conn:
            source = dict(conn.execute("SELECT * FROM sales_comment_sources WHERE job_id=?", (jid,)).fetchone())
        return jobs._work(job, source, stopped, lambda: None)

    return SimpleNamespace(http=http, collect=collect, waits=waits, run=run)


@pytest.mark.parametrize("failure", [
    httpx.ReadTimeout("timeout"), httpx.ConnectError("reset"), httpx.Response(408),
    httpx.Response(502), httpx.Response(503), httpx.Response(504), httpx.Response(529),
    httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}, headers={"Retry-After": "2"}),
])
def test_transient_failure_retries_only_inference(batch, failure):
    batch.http.side_effect = [failure, _success()]
    assert batch.run() == "completed"
    assert batch.collect.call_count == 1 and batch.http.call_count == 2
    first, second = (call.args[0] for call in batch.http.call_args_list)
    assert first.url == second.url and first.content == second.content
    if isinstance(failure, httpx.Response) and failure.status_code == 429:
        assert sum(batch.waits) == pytest.approx(2)
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sales_leads").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sales_activities").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sales_comment_events WHERE kind='judge'").fetchone()[0] == 1


def test_transient_failure_is_bounded_and_preserves_checkpoint(batch):
    batch.http.side_effect = [httpx.Response(503, text="private-body") for _ in range(2)]
    with pytest.raises(ValueError, match="HTTP 503") as error:
        batch.run()
    assert "private-body" not in str(error.value.__cause__) and "stub-secret" not in str(error.value.__cause__)
    assert batch.http.call_count == 2
    with db.session() as conn:
        assert conn.execute("SELECT state FROM sales_comment_items").fetchone()[0] == "pending"
        assert not conn.execute("SELECT 1 FROM sales_leads").fetchone()
    batch.http.side_effect = [_success()]
    assert batch.run() == "completed"
    assert batch.collect.call_count == 1 and batch.http.call_count == 3


def test_retry_excludes_previous_batches_and_cached_decisions(batch, monkeypatch):
    monkeypatch.setattr(jobs.intent, "BATCH_SIZE", 2)
    rows = batch.collect.return_value[0]
    for i in range(1, 4):
        rows.append(comment_data.normalize({"author": f"@buyer{i}", "text": f"报价 {i} 件？"},
                                           source_url=rows[0]["source_url"]))
    cached = jobs.intent.Decision("review", "待核实", "cached", "stub")
    lookup = Mock(side_effect=lambda keys: {keys[0]: cached})
    monkeypatch.setattr(store, "previous_decisions", lookup)
    batch.http.side_effect = [_success(), httpx.Response(500), _success()]
    assert batch.run() == "completed"
    assert batch.collect.call_count == 1 and lookup.call_count == 2
    prompts = [json.loads(call.args[0].content)["messages"][-1]["content"] for call in batch.http.call_args_list]
    assert [[row["comment"] for row in json.loads(p)["comments"]] for p in prompts] == [
        ["报价 1 件？"], ["报价 3 件？"], ["报价 3 件？"],
    ]
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sales_activities").fetchone()[0] == 2


def test_pause_interrupts_backoff_and_resume_uses_checkpoint(batch):
    batch.http.side_effect = [httpx.Response(503, headers={"Retry-After": "5"}), _success()]
    assert batch.run(lambda: bool(batch.waits)) == "queued"
    assert sum(batch.waits) <= 0.2 and batch.http.call_count == 1
    with db.session() as conn:
        assert conn.execute("SELECT state FROM sales_comment_items").fetchone()[0] == "pending"
    assert batch.run() == "completed"
    assert batch.collect.call_count == 1 and batch.http.call_count == 2


@pytest.mark.parametrize("failure", [
    httpx.Response(400), httpx.Response(401), httpx.Response(402), httpx.Response(403),
    httpx.Response(429), httpx.Response(429, json={"error": {"code": "insufficient_quota"}}),
    httpx.Response(429, json={"error": {"type": "insufficient_quota", "code": "rate_limit_exceeded"}}),
    httpx.Response(500, json={"error": {"type": "authentication_error"}}),
    httpx.Response(503, json={"error": {"code": "insufficient_balance"}}),
    httpx.Response(503, headers={"Retry-After": "60"}), httpx.Response(200, text="bad JSON"),
    _reply(""), _reply("invalid"), _reply('[{"id":42}]'),
])
def test_permanent_and_invalid_responses_are_not_retried(batch, failure):
    batch.http.side_effect = [failure, _success()]
    with pytest.raises(ValueError):
        batch.run()
    assert batch.http.call_count == 1 and not batch.waits


@pytest.mark.parametrize(("reason", "diagnostic"), [("length", "输出长度上限"), ("stop", "未返回可用正文")])
def test_empty_answer_is_distinct_from_browser_and_network_failure(batch, reason, diagnostic):
    response = {"choices": [{"message": {"content": ""}, "finish_reason": reason}]}
    batch.http.side_effect = [httpx.Response(200, json=response)]
    with pytest.raises(ValueError, match=diagnostic):
        batch.run()
    assert batch.http.call_count == 1
    with db.session() as conn:
        assert conn.execute("SELECT state FROM sales_comment_items").fetchone()[0] == "pending"


def test_certificate_error_is_not_retried(batch):
    error = httpx.ConnectError("TLS failure")
    error.__cause__ = ssl.SSLCertVerificationError()
    batch.http.side_effect = error
    with pytest.raises(ValueError):
        batch.run()
    assert batch.http.call_count == 1 and not batch.waits
