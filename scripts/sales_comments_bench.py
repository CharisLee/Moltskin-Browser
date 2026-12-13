"""Compare local comment batch sizes with disposable SQLite databases and synthetic authors.

From the checkout run python -m scripts.sales_comments_bench. No remote pages or model calls.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch

from fastapi.testclient import TestClient

JOBS = "/api/v1/sales-ops/comments/jobs"
COUNT = 5000


def measure(client, db, payload, replay):
    start = perf_counter()
    response = client.post(JOBS, json=payload)
    response.raise_for_status()
    jid = response.json()["data"]["id"]
    with db.session() as conn:
        while True:
            status = conn.execute("SELECT status FROM sales_comment_jobs WHERE id=?", (jid,)).fetchone()[0]
            if status != "running" or perf_counter() - start > 90:
                break
            sleep(0.025)
        elapsed = perf_counter() - start
        if status != "completed":
            raise RuntimeError(f"Unexpected job status {status}")
        for table in ("sales_leads", "sales_activities"):
            if conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != COUNT:
                raise RuntimeError(f"Unexpected number of records in {table}")
    summary = client.get(f"{JOBS}/{jid}").json()["data"]["summary"]
    expected = (0, COUNT, COUNT) if replay else (COUNT, 0, COUNT)
    if (summary["created"], summary["known"], summary["accepted"]) != expected:
        raise RuntimeError(f"Incorrect results {summary}")
    return elapsed


def main():
    rows = [
        {"author": f"Buyer {i}", "profile_url": f"https://www.linkedin.com/in/buyer-{i}",
         "comment_id": str(i), "text": "How much for 500 pieces?"}
        for i in range(COUNT)
    ]
    payload = {"mode": "local", "sources": [{
        "kind": "import", "channel": "linkedin", "url": "https://www.linkedin.com/posts/abc",
        "content": json.dumps(rows),
    }]}
    # Load the service only after assigning the isolated test directory.
    with TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "MOLTSKIN_DATA_DIR": tmp, "MOLTSKIN_DISABLE_STARTER_GROUPS": "1",
        "MOLTSKIN_SEED_DEFAULTS": "0", "PYTEST_CURRENT_TEST": "sales_comments_bench",
    }):
        from moltskin.services.core import config, db
        from moltskin.services.core.main import app, get_token
        from moltskin.services.core.sales_ops import comment_jobs

        if config.DATA_DIR.resolve() != Path(tmp).resolve() or config.DB_PATH.parent != config.DATA_DIR:
            raise RuntimeError("Run in a new Python process to isolate the local service")
        small, default = 16, comment_jobs.LOCAL_BATCH_SIZE
        times = {small: [], default: []}
        for i, batch in enumerate((small, default, default, small, small, default)):
            with (
                patch.object(config, "DB_PATH", Path(tmp) / f"run-{i}.db"),
                patch.object(comment_jobs, "LOCAL_BATCH_SIZE", batch),
                TestClient(app) as client,
            ):
                client.headers.update({"Authorization": "Bearer " + get_token()})
                first = measure(client, db, payload, False)
                replay = measure(client, db, payload, True)
                times[batch].append((first, replay))
                print(f"batch {batch}   first {first:.3f}s   replay {replay:.3f}s", flush=True)
        for batch, pairs in times.items():
            firsts, replays = zip(*pairs, strict=True)
            print(f"median {batch}   first {median(firsts):.3f}s   replay {median(replays):.3f}s")


if __name__ == "__main__":
    main()
