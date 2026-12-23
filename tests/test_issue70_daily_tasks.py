"""Regression tests for GitHub Issue #70:
Optional daily task checkmark & completion-time columns, automatic daily reset,
progress bar, combined filtering, batch toggle, clear-today, and Profile ACL.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
import pytest

from chromium.native import default_binary, probe
from moltskin.services.core import db, security
from moltskin.services.core.main import app


def _master_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {security.get_token()}"}


def _scoped_headers(profile_ids: list[str]) -> dict[str, str]:
    tok = security.create_scoped_token(
        "issue70-acl",
        ["browser-control", "read-only"],
        profile_ids=profile_ids,
    )
    return {"Authorization": f"Bearer {tok['token']}"}


def _set_task_checked_at(profile_id: str, iso_ts: str | None) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE profiles SET task_checked_at=? WHERE id=?",
            (iso_ts, profile_id),
        )


def test_issue70_daily_check_api_and_clear_today_preserves_yesterday(data_dir: Path):
    with TestClient(app, headers=_master_headers()) as client:
        p1 = client.post("/api/v1/profiles", json={"name": "Task Alpha"}).raise_for_status().json()["data"]["id"]
        p2 = client.post("/api/v1/profiles", json={"name": "Task Beta"}).raise_for_status().json()["data"]["id"]
        p3 = client.post("/api/v1/profiles", json={"name": "Task Gamma"}).raise_for_status().json()["data"]["id"]

        # Single check & uncheck
        r_on = client.patch(f"/api/v1/profiles/{p1}/daily-check", json={"checked": True}).raise_for_status().json()["data"]
        assert r_on["task_checked_at"]
        r_off = client.patch(f"/api/v1/profiles/{p1}/daily-check", json={"checked": False}).raise_for_status().json()["data"]
        assert r_off["task_checked_at"] is None
        assert client.patch("/api/v1/profiles/pf_missing_xyz/daily-check", json={"checked": True}).status_code == 404

        # Batch check & validation
        assert client.post("/api/v1/profiles/daily-check/batch", json={"ids": [], "checked": True}).status_code == 422
        b_res = client.post(
            "/api/v1/profiles/daily-check/batch",
            json={"ids": [p1, p2], "checked": True},
        ).raise_for_status().json()["data"]
        assert b_res["updated"] == 2
        assert b_res["checked"] is True
        assert b_res["task_checked_at"]

        # Backdate p2 to yesterday and p3 to 3 days ago (in UTC)
        now_utc = datetime.now(timezone.utc)
        yesterday_iso = (now_utc - timedelta(days=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        three_days_iso = (now_utc - timedelta(days=3)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        _set_task_checked_at(p2, yesterday_iso)
        _set_task_checked_at(p3, three_days_iso)

        # Sorting by task_checked_at succeeds cleanly
        listed = client.get("/api/v1/profiles?sort=task_checked_at&order=desc").raise_for_status().json()["data"]["items"]
        by_id = {row["id"]: row for row in listed}
        assert by_id[p1]["task_checked_at"]
        assert by_id[p2]["task_checked_at"] == yesterday_iso
        assert by_id[p3]["task_checked_at"] == three_days_iso

        # clear-today clears ONLY today's row (p1), preserving p2 and p3 history
        cleared = client.post(
            "/api/v1/profiles/daily-check/clear-today",
            json={"tz_offset_minutes": 0},
        ).raise_for_status().json()["data"]
        assert cleared["cleared"] == 1
        assert cleared["ids"] == [p1]

        after = {
            row["id"]: row
            for row in client.get("/api/v1/profiles").raise_for_status().json()["data"]["items"]
        }
        assert after[p1]["task_checked_at"] is None
        assert after[p2]["task_checked_at"] == yesterday_iso
        assert after[p3]["task_checked_at"] == three_days_iso


def test_issue70_daily_check_enforces_profile_acl(data_dir: Path):
    with TestClient(app, headers=_master_headers()) as admin:
        p1 = admin.post("/api/v1/profiles", json={"name": "ACL Allowed"}).raise_for_status().json()["data"]["id"]
        p2 = admin.post("/api/v1/profiles", json={"name": "ACL Denied"}).raise_for_status().json()["data"]["id"]
        admin.post("/api/v1/profiles/daily-check/batch", json={"ids": [p1, p2], "checked": True}).raise_for_status()

    with TestClient(app, headers=_scoped_headers([p1])) as scoped:
        # Allowed single toggle works
        assert scoped.patch(f"/api/v1/profiles/{p1}/daily-check", json={"checked": False}).status_code == 200
        assert scoped.patch(f"/api/v1/profiles/{p1}/daily-check", json={"checked": True}).status_code == 200

        # Foreign single toggle & batch including foreign profile are blocked with 403
        res_single = scoped.patch(f"/api/v1/profiles/{p2}/daily-check", json={"checked": False})
        assert res_single.status_code == 403
        assert res_single.json()["error"]["code"] == "PROFILE_ACL_DENIED"

        res_batch = scoped.post("/api/v1/profiles/daily-check/batch", json={"ids": [p1, p2], "checked": False})
        assert res_batch.status_code == 403
        assert res_batch.json()["error"]["code"] == "PROFILE_ACL_DENIED"

        # clear-today with scoped token clears ONLY p1, never p2
        res_clear = scoped.post(
            "/api/v1/profiles/daily-check/clear-today",
            json={"tz_offset_minutes": 0},
        ).raise_for_status().json()["data"]
        assert res_clear["cleared"] == 1
        assert res_clear["ids"] == [p1]

    with TestClient(app, headers=_master_headers()) as admin:
        rows = {r["id"]: r for r in admin.get("/api/v1/profiles").raise_for_status().json()["data"]["items"]}
        assert rows[p1]["task_checked_at"] is None
        assert rows[p2]["task_checked_at"] is not None


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="needs the installed Chromium build",
)
def test_issue70_daily_task_columns_filters_progress_and_reset_in_ui(data_dir: Path):
    with TestClient(app) as server:
        auth = _master_headers()
        p1 = server.post("/api/v1/profiles", headers=auth, json={"name": "TikTok · 账号 01"}).raise_for_status().json()["data"]["id"]
        p2 = server.post("/api/v1/profiles", headers=auth, json={"name": "X · 账号 02"}).raise_for_status().json()["data"]["id"]
        p3 = server.post("/api/v1/profiles", headers=auth, json={"name": "Instagram · 账号 03"}).raise_for_status().json()["data"]["id"]
        p4 = server.post("/api/v1/profiles", headers=auth, json={"name": "YouTube · 账号 04"}).raise_for_status().json()["data"]["id"]

        now_local = datetime.now().astimezone()
        today_iso = now_local.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        yesterday_iso = (now_local - timedelta(days=1)).astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        three_days_iso = (now_local - timedelta(days=3)).astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        _set_task_checked_at(p1, today_iso)
        _set_task_checked_at(p2, yesterday_iso)
        _set_task_checked_at(p4, three_days_iso)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=str(probe(default_binary())[0]))
            page = browser.new_page(viewport={"width": 1440, "height": 900})

            def serve(route):
                request = route.request
                url = urlsplit(request.url)
                target = url.path + ("?" + url.query if url.query else "")
                fwd_headers = {
                    k: v for k, v in request.headers.items()
                    if k.lower() not in ("host", "origin", "referer")
                }
                response = server.request(
                    request.method,
                    target,
                    headers=fwd_headers,
                    content=request.post_data_buffer,
                )
                route.fulfill(
                    status=response.status_code,
                    headers=dict(response.headers),
                    body=response.content,
                )

            page.route("http://panel.test/**", serve)
            page.goto("http://panel.test/#/windows")
            expect(page.locator("#rows tr")).to_have_count(4)

            # 1. Default view: zero visual footprint (columns OFF, bar hidden)
            expect(page.locator("#dailyTaskBar")).to_be_hidden()
            expect(page.locator("#theadRow")).not_to_contain_text("今日任务")
            expect(page.locator("#theadRow")).not_to_contain_text("完成时间")
            expect(page.locator(".daily-check-btn")).to_have_count(0)

            # 2. Enable optional columns via #columnsBtn
            page.locator("#columnsBtn").click()
            page.locator('#pop input[data-col="daily_task"]').check()
            page.locator('#pop input[data-col="task_checked_at"]').check()
            page.keyboard.press("Escape")

            expect(page.locator("#dailyTaskBar")).to_be_visible()
            expect(page.locator("#theadRow")).to_contain_text("今日任务")
            expect(page.locator("#theadRow")).to_contain_text("完成时间")
            expect(page.locator("#dailyTaskCount")).to_have_text("今日完成 1 / 4")

            # p1 done today; p2 yesterday auto-reset to unchecked today yet shows 昨天
            expect(page.locator(f'tr[data-profile-id="{p1}"] .daily-check-btn')).to_have_class(
                "daily-check-btn is-done"
            )
            expect(page.locator(f'tr[data-profile-id="{p2}"] .daily-check-btn')).not_to_have_class(
                "daily-check-btn is-done"
            )
            expect(page.locator(f'tr[data-profile-id="{p2}"] .task-done-time')).to_contain_text("昨天")
            expect(page.locator(f'tr[data-profile-id="{p4}"] .task-done-time')).to_contain_text("3 天前")

            # 3. Click check on p3 -> updates progress to 2 / 4 & persists across reload
            with page.expect_response(f"**/api/v1/profiles/{p3}/daily-check"):
                page.locator(f'tr[data-profile-id="{p3}"] .daily-check-btn').click()
            expect(page.locator("#dailyTaskCount")).to_have_text("今日完成 2 / 4")
            expect(page.locator(f'tr[data-profile-id="{p3}"] .daily-check-btn')).to_have_class(
                "daily-check-btn is-done"
            )

            page.reload()
            expect(page.locator("#dailyTaskBar")).to_be_visible()
            expect(page.locator("#dailyTaskCount")).to_have_text("今日完成 2 / 4")

            # 4. Combined filters: unchecked + date=yesterday + sequence range
            page.locator("#taskStatusFilter").select_option("unchecked")
            expect(page.locator("#rows tr")).to_have_count(2)
            expect(page.locator("#filterChips")).to_contain_text("任务：未打勾")

            page.locator("#taskDateFilter").select_option("yesterday")
            expect(page.locator("#rows tr")).to_have_count(1)
            expect(page.locator("#rows tr").first).to_have_attribute("data-profile-id", p2)

            # Clear taskDate chip and test sequence range + unchecked together
            page.locator('#filterChips button[data-clear="taskDate"]').click()
            expect(page.locator("#rows tr")).to_have_count(2)
            page.locator("#searchField").select_option("sequence")
            page.locator("#searchInput").fill("1-2")
            expect(page.locator("#rows tr")).to_have_count(1)
            expect(page.locator("#rows tr").first).to_have_attribute("data-profile-id", p2)

            # Reset search & filters
            page.locator("#searchInput").fill("")
            page.locator("#searchField").select_option("all")
            page.locator("#taskStatusFilter").select_option("all")
            expect(page.locator("#rows tr")).to_have_count(4)

            # 5. Clear today resets only today's rows (p1, p3) while preserving p2 (昨天) & p4 (3 天前)
            page.locator("#clearTodayTasksBtn").click()
            expect(page.locator("#confirmMask")).to_be_visible()
            with page.expect_response("**/api/v1/profiles/daily-check/clear-today"):
                page.locator("#confirmOk").click()

            expect(page.locator("#dailyTaskCount")).to_have_text("今日完成 0 / 4")
            expect(page.locator(f'tr[data-profile-id="{p2}"] .task-done-time')).to_contain_text("昨天")
            expect(page.locator(f'tr[data-profile-id="{p4}"] .task-done-time')).to_contain_text("3 天前")

            # 6. Turning both columns OFF hides the bar and clears task filters
            page.locator("#taskStatusFilter").select_option("unchecked")
            page.locator("#columnsBtn").click()
            page.locator('#pop input[data-col="daily_task"]').uncheck()
            page.locator('#pop input[data-col="task_checked_at"]').uncheck()
            page.keyboard.press("Escape")

            expect(page.locator("#dailyTaskBar")).to_be_hidden()
            expect(page.locator("#rows tr")).to_have_count(4)
            browser.close()
