"""SQLite-backed LLM token usage metering and daily summary aggregation."""

from __future__ import annotations

import json
from typing import Any

from . import db

def _ensure_token_usage_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_token_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0
        )
        """
    )


def _strip_base64_for_estimate(obj: Any) -> tuple[Any, int]:
    """Replace raw base64 image payloads with a compact marker and count image tokens separately."""
    if isinstance(obj, list):
        out = []
        img_tokens = 0
        for item in obj:
            cleaned, extra = _strip_base64_for_estimate(item)
            out.append(cleaned)
            img_tokens += extra
        return out, img_tokens
    if isinstance(obj, dict):
        btype = obj.get("type")
        if btype == "image_url" and isinstance(obj.get("image_url"), dict):
            url = str(obj["image_url"].get("url") or "")
            if url.startswith("data:image/"):
                return {"type": "image_url", "image_url": {"url": "<image>"}}, 800
        if btype == "image" and isinstance(obj.get("source"), dict) and obj["source"].get("type") == "base64":
            return {"type": "image", "source": {"type": "base64", "data": "<image>"}}, 800
        out_d = {}
        img_tokens = 0
        for k, v in obj.items():
            cleaned, extra = _strip_base64_for_estimate(v)
            out_d[k] = cleaned
            img_tokens += extra
        return out_d, img_tokens
    return obj, 0


def _estimate_tokens(obj: Any) -> int:
    cleaned, image_tokens = _strip_base64_for_estimate(obj)
    try:
        raw = cleaned if isinstance(cleaned, str) else json.dumps(cleaned, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        raw = str(cleaned or "")
    text_tokens = max(1, (len(raw) + 2) // 3) if raw else 0
    return text_tokens + image_tokens


def record_token_usage(provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
    in_tok = max(0, int(input_tokens or 0))
    out_tok = max(0, int(output_tokens or 0))
    tot = in_tok + out_tok
    if tot <= 0:
        return
    try:
        with db.session() as conn:
            _ensure_token_usage_table(conn)
            conn.execute(
                "INSERT INTO agent_token_usage (created_at, provider, model, input_tokens, output_tokens, total_tokens) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (db.now(), (provider or "")[:64], (model or "")[:120], in_tok, out_tok, tot),
            )
    except Exception:  # noqa: BLE001
        pass


def _recent_utc_dates(days: int) -> list[str]:
    from datetime import datetime, timedelta, timezone

    n = 30 if int(days or 7) >= 30 else 7
    today = datetime.now(timezone.utc).date()
    return [(today - timedelta(days=n - 1 - i)).isoformat() for i in range(n)]


def get_token_usage_summary(days: int = 7) -> dict[str, Any]:
    today_since = db.today_start_utc()
    dates = _recent_utc_dates(days)
    since_iso = f"{dates[0]}T00:00:00"
    date_idx = {d: i for i, d in enumerate(dates)}
    try:
        with db.session() as conn:
            _ensure_token_usage_table(conn)
            tot_row = conn.execute(
                "SELECT COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o, "
                "COALESCE(SUM(total_tokens),0) AS t, COUNT(*) AS c FROM agent_token_usage"
            ).fetchone()
            day_row = conn.execute(
                "SELECT COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o, "
                "COALESCE(SUM(total_tokens),0) AS t, COUNT(*) AS c FROM agent_token_usage WHERE created_at >= ?",
                (today_since,),
            ).fetchone()
            model_rows = conn.execute(
                "SELECT provider, model, COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o, "
                "COALESCE(SUM(total_tokens),0) AS t, COUNT(*) AS c "
                "FROM agent_token_usage GROUP BY provider, model ORDER BY t DESC LIMIT 8"
            ).fetchall()
            daily_rows = conn.execute(
                "SELECT substr(created_at, 1, 10) AS day, COALESCE(NULLIF(model, ''), NULLIF(provider, ''), 'Unknown') AS m, "
                "COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o, "
                "COALESCE(SUM(total_tokens),0) AS t, COUNT(*) AS c "
                "FROM agent_token_usage WHERE created_at >= ? GROUP BY day, m",
                (since_iso,),
            ).fetchall()
    except Exception:  # noqa: BLE001
        zeros = [0] * len(dates)
        return {
            "today": {"input": 0, "output": 0, "total": 0, "calls": 0},
            "total": {"input": 0, "output": 0, "total": 0, "calls": 0},
            "range_total": 0,
            "by_model": [],
            "daily_by_model": [],
            "daily_io": [
                {"key": "input", "label": "输入 Token", "total": 0, "values": list(zeros)},
                {"key": "output", "label": "输出 Token", "total": 0, "values": list(zeros)},
            ],
        }

    in_vals = [0] * len(dates)
    out_vals = [0] * len(dates)
    per_model: dict[str, dict[str, Any]] = {}
    range_total = 0
    for r in daily_rows:
        idx = date_idx.get(str(r["day"] or ""))
        if idx is None:
            continue
        iv = int(r["i"] or 0)
        ov = int(r["o"] or 0)
        tv = int(r["t"] or 0)
        cv = int(r["c"] or 0)
        in_vals[idx] += iv
        out_vals[idx] += ov
        range_total += tv
        mkey = str(r["m"] or "Unknown")
        entry = per_model.setdefault(mkey, {"key": mkey, "label": mkey, "total": 0, "calls": 0, "values": [0] * len(dates)})
        entry["values"][idx] += tv
        entry["total"] += tv
        entry["calls"] += cv

    sorted_models = sorted(per_model.values(), key=lambda x: x["total"], reverse=True)
    if len(sorted_models) > 5:
        top5 = sorted_models[:5]
        other_vals = [0] * len(dates)
        other_total = 0
        other_calls = 0
        for extra in sorted_models[5:]:
            other_total += extra["total"]
            other_calls += extra["calls"]
            for i, v in enumerate(extra["values"]):
                other_vals[i] += v
        top5.append({"key": "_other", "label": "其他", "total": other_total, "calls": other_calls, "values": other_vals})
        daily_by_model = top5
    else:
        daily_by_model = sorted_models

    return {
        "today": {
            "input": int(day_row["i"] or 0),
            "output": int(day_row["o"] or 0),
            "total": int(day_row["t"] or 0),
            "calls": int(day_row["c"] or 0),
        },
        "total": {
            "input": int(tot_row["i"] or 0),
            "output": int(tot_row["o"] or 0),
            "total": int(tot_row["t"] or 0),
            "calls": int(tot_row["c"] or 0),
        },
        "range_total": range_total,
        "by_model": [
            {
                "provider": r["provider"] or "",
                "model": r["model"] or "",
                "input": int(r["i"] or 0),
                "output": int(r["o"] or 0),
                "total": int(r["t"] or 0),
                "calls": int(r["c"] or 0),
            }
            for r in model_rows
        ],
        "daily_by_model": daily_by_model,
        "daily_io": [
            {"key": "input", "label": "输入 Token", "total": sum(in_vals), "values": in_vals},
            {"key": "output", "label": "输出 Token", "total": sum(out_vals), "values": out_vals},
        ],
    }


def reset_token_usage() -> None:
    with db.session() as conn:
        _ensure_token_usage_table(conn)
        conn.execute("DELETE FROM agent_token_usage")


