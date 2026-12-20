"""Tests for moltskin-browser CLI & heredoc social ops, autofill/2FA, warmup, and multi-window sync."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from moltskin import browser_cli
from moltskin.browser_cli import (
    BrowserCLIError,
    MoltskinBrowserSession,
    format_api_help,
    main as cli_main,
    run_script,
)
from moltskin.client import MoltskinClient, MoltskinError


class _FakeSocialClient:
    def __init__(self) -> None:
        self.base_url = "http://127.0.0.1:8765"
        self.profiles: list[dict[str, Any]] = [
            {"id": "pf_xhs1", "name": "xhs-01", "running": True},
            {"id": "pf_xhs2", "name": "xhs-02", "running": True},
            {"id": "pf_tt1", "name": "TikTok Main", "running": False},
        ]
        self.calls: list[tuple[str, Any]] = []
        self.social_plugin_disabled = False

    def __enter__(self) -> _FakeSocialClient:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def list_profiles(self, *, identity_only: bool = False, page: int = 1, page_size: int = 200) -> list[dict[str, Any]]:
        rows = self.profiles[(page - 1) * page_size : page * page_size]
        if identity_only:
            return [{"id": p["id"], "name": p["name"]} for p in rows]
        return list(rows)

    def snapshot(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "target_id": "tab-1",
            "url": "https://x.com/compose/post",
            "title": "Compose",
            "elements": [
                {"selector": "div[role='textbox']", "tag": "div", "role": "textbox", "label": "Post text"},
            ],
            "text": "What is happening?!",
        }

    def get_totp(self, profile_id: str, *, platform: str = "") -> dict[str, Any]:
        self.calls.append(("get_totp", {"profile_id": profile_id, "platform": platform}))
        return {"code": "654321", "remaining_seconds": 18}

    def autofill(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("autofill", {"profile_id": profile_id, **kwargs}))
        return {"filled_fields": ["username", "password"], "submitted": bool(kwargs.get("submit"))}

    def autofill_email_otp(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("autofill_email_otp", {"profile_id": profile_id, **kwargs}))
        return {"code": "889900", "filled": True}

    def autofill_sms_otp(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("autofill_sms_otp", {"profile_id": profile_id, **kwargs}))
        return {"code": "112233", "filled": True}

    def paste_human(self, profile_id: str, text: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("paste_human", {"profile_id": profile_id, "text": text, **kwargs}))
        return {"typed_chars": len(text)}

    def warmup_profile(self, profile_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("warmup_profile", {"profile_id": profile_id, **kwargs}))
        return {"profile_id": profile_id, "visited": 3}

    def warmup_batch(self, profile_ids: list[str], **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("warmup_batch", {"profile_ids": profile_ids, **kwargs}))
        return {"job_id": "job_w1", "total": len(profile_ids)}

    def broadcast_windows(self, action: str = "navigate", **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("broadcast_windows", {"action": action, **kwargs}))
        return {"ok": len(kwargs.get("profile_ids") or []) or 2, "failed": 0, "results": []}

    def arrange_windows(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("arrange_windows", kwargs))
        return {"count": 2, "items": []}

    def stage_social_media(self, file_path: str) -> dict[str, Any]:
        self.calls.append(("stage_social_media", file_path))
        name = Path(file_path).name
        return {"id": "med_abc", "filename": name, "url": f"/api/v1/social-ops/media/med_abc_{name}"}

    def _guard_social_plugin(self) -> None:
        if self.social_plugin_disabled:
            raise MoltskinError("HTTP_404", "Not Found", status=404)

    def schedule_social_post(self, title: str, **kwargs: Any) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("schedule_social_post", {"title": title, **kwargs}))
        return {"id": "cal_1", "title": title, "status": "scheduled"}

    def fanout_social_post(self, title: str, profile_ids: list[str], **kwargs: Any) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("fanout_social_post", {"title": title, "profile_ids": profile_ids, **kwargs}))
        return {"created_count": len(profile_ids), "skipped_count": 0, "tasks": [{"id": f"cal_{i}"} for i in range(len(profile_ids))]}

    def batch_schedule_social_posts(self, items: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("batch_schedule_social_posts", {"items": items, **kwargs}))
        return {"created_count": len(items), "tasks": [{"id": f"cal_b{i}"} for i in range(len(items))]}

    def list_social_calendar(self, **kwargs: Any) -> list[dict[str, Any]]:
        self._guard_social_plugin()
        self.calls.append(("list_social_calendar", kwargs))
        return [
            {
                "id": "cal_1",
                "status": "scheduled",
                "platform": "Xiaohongshu",
                "scheduled_at": "2026-12-22T18:00",
                "profile_id": "pf_xhs1",
                "profile_name": "xhs-01",
                "title": "New Year Launch",
            }
        ]

    def run_social_calendar_task(self, task_id: str) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("run_social_calendar_task", task_id))
        return {"id": task_id, "status": "completed"}

    def delete_social_calendar_task(self, task_id: str) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("delete_social_calendar_task", task_id))
        return {"id": task_id, "deleted": True}

    def emergency_pause_social_calendar(self, *, profile_id: str | None = None) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("emergency_pause_social_calendar", profile_id))
        return {"paused": 3}

    def resume_paused_social_calendar(self) -> dict[str, Any]:
        self._guard_social_plugin()
        self.calls.append(("resume_paused_social_calendar", None))
        return {"resumed": 3}


@pytest.fixture
def fake_cli_client(monkeypatch: pytest.MonkeyPatch) -> _FakeSocialClient:
    fake = _FakeSocialClient()
    monkeypatch.setattr(browser_cli, "MoltskinClient", lambda **kwargs: fake)
    return fake


def test_cli_autofill_totp_and_paste_human(
    fake_cli_client: _FakeSocialClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_main(["autofill", "--profile", "xhs-01", "--submit", "--platform", "xiaohongshu"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["submitted"] is True
    assert fake_cli_client.calls[-1] == (
        "autofill",
        {"profile_id": "pf_xhs1", "submit": True, "target_id": "", "platform": "xiaohongshu", "speed": 1.15},
    )

    assert cli_main(["autofill", "-p", "pf_xhs2", "--email-otp", "--timeout", "15"]) == 0
    assert json.loads(capsys.readouterr().out)["code"] == "889900"
    assert fake_cli_client.calls[-1][0] == "autofill_email_otp"

    assert cli_main(["autofill", "-p", "tiktok main", "--sms-otp"]) == 0
    assert json.loads(capsys.readouterr().out)["code"] == "112233"
    assert fake_cli_client.calls[-1][1]["profile_id"] == "pf_tt1"

    # Mutually exclusive flags fail cleanly with exit code 1
    assert cli_main(["autofill", "-p", "xhs-01", "--email-otp", "--sms-otp"]) == 1
    assert "Cannot pass both" in capsys.readouterr().err

    assert cli_main(["totp", "--profile", "xhs-01", "--platform", "x"]) == 0
    assert json.loads(capsys.readouterr().out)["code"] == "654321"
    assert fake_cli_client.calls[-1] == ("get_totp", {"profile_id": "pf_xhs1", "platform": "x"})

    caption_file = tmp_path / "caption.txt"
    caption_file.write_text("Hello world\n#moltskin", encoding="utf-8")
    assert cli_main(["paste-human", "-p", "xhs-01", "--text-file", str(caption_file), "--selector", "textarea", "--clear"]) == 0
    assert json.loads(capsys.readouterr().out)["typed_chars"] == len("Hello world\n#moltskin")
    assert fake_cli_client.calls[-1] == (
        "paste_human",
        {
            "profile_id": "pf_xhs1",
            "text": "Hello world\n#moltskin",
            "selector": "textarea",
            "clear": True,
            "submit": False,
            "target_id": "",
            "speed": 1.2,
        },
    )


def test_cli_warmup_broadcast_and_arrange(
    fake_cli_client: _FakeSocialClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Single profile -> warmup_profile
    assert cli_main(["warmup", "-p", "xhs-01", "--preset", "tech_creator", "--dwell", "3.0", "--scroll-rounds", "4"]) == 0
    assert json.loads(capsys.readouterr().out)["visited"] == 3
    assert fake_cli_client.calls[-1] == (
        "warmup_profile",
        {"profile_id": "pf_xhs1", "preset": "tech_creator", "urls": None, "dwell_seconds": 3.0, "scroll_rounds": 4},
    )

    # Multiple profiles (comma-separated + repeated) -> warmup_batch
    assert cli_main(["warmup", "--profiles", "xhs-01,xhs-02", "-p", "TikTok Main", "--url", "https://news.ycombinator.com"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 3
    assert fake_cli_client.calls[-1] == (
        "warmup_batch",
        {
            "profile_ids": ["pf_xhs1", "pf_xhs2", "pf_tt1"],
            "preset": "social_global",
            "urls": ["https://news.ycombinator.com"],
            "dwell_seconds": 2.0,
            "scroll_rounds": 2,
        },
    )

    # Broadcast paste_unique from JSON texts file
    texts_file = tmp_path / "replies.json"
    texts_file.write_text(json.dumps(["Nice post!", "Love this!"]), encoding="utf-8")
    assert (
        cli_main(
            [
                "broadcast",
                "paste_unique",
                "--profiles",
                "xhs-01,xhs-02",
                "--texts-file",
                str(texts_file),
                "--selector",
                "textarea",
                "--submit",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["ok"] == 2
    assert fake_cli_client.calls[-1] == (
        "broadcast_windows",
        {
            "action": "paste_unique",
            "profile_ids": ["pf_xhs1", "pf_xhs2"],
            "url": "",
            "text": "",
            "texts_per_window": ["Nice post!", "Love this!"],
            "selector": "textarea",
            "delta_y": 500.0,
            "clear": False,
            "submit": True,
            "speed": 1.3,
        },
    )

    # Broadcast scroll omitting --profiles targets all running windows (profile_ids=None)
    assert cli_main(["broadcast", "scroll", "--delta-y", "800"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] == 2
    assert fake_cli_client.calls[-1][1]["profile_ids"] is None
    assert fake_cli_client.calls[-1][1]["delta_y"] == 800.0

    # Arrange windows
    assert cli_main(["arrange", "--layout", "horizontal", "--profiles", "xhs-01,xhs-02", "--columns", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2
    assert fake_cli_client.calls[-1] == (
        "arrange_windows",
        {
            "layout": "horizontal",
            "profile_ids": ["pf_xhs1", "pf_xhs2"],
            "screen_width": 1728,
            "screen_height": 1040,
            "columns": 2,
        },
    )


def test_cli_social_calendar_suite_and_plugin_disabled_hint(
    fake_cli_client: _FakeSocialClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"mp4data")

    assert cli_main(["social", "stage", str(clip)]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "med_abc"

    assert (
        cli_main(
            [
                "social",
                "schedule",
                "--title",
                "Launch clip",
                "--body",
                "Check this out #ai",
                "--media",
                str(clip),
                "--profile",
                "TikTok Main",
                "--platform",
                "TikTok",
                "--at",
                "2026-12-22T18:00",
                "--draft",
                "--no-swap-out",
                "--run-now",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["id"] == "cal_1"
    name, kw = fake_cli_client.calls[-1]
    assert name == "schedule_social_post"
    assert kw["profile_id"] == "pf_tt1"
    assert kw["media_paths"] == [str(clip)]
    assert kw["publish_mode"] == "draft"
    assert kw["swap_out_after"] is False
    assert kw["run_now"] is True

    # Fanout resolves comma-separated profile names
    assert (
        cli_main(
            [
                "social",
                "fanout",
                "--title",
                "Cross-post",
                "--profiles",
                "xhs-01,xhs-02",
                "--media",
                str(clip),
                "--stagger",
                "20",
                "--no-auto-match",
                "--platform",
                "Xiaohongshu",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["created_count"] == 2
    name, kw = fake_cli_client.calls[-1]
    assert name == "fanout_social_post"
    assert kw["profile_ids"] == ["pf_xhs1", "pf_xhs2"]
    assert kw["stagger_minutes"] == 20
    assert kw["auto_match_platform"] is False

    # Batch from JSON file resolves per-item "profile" name -> "profile_id"
    batch_file = tmp_path / "posts.json"
    batch_file.write_text(
        json.dumps(
            {
                "items": [
                    {"title": "Post 1", "profile": "xhs-01", "media_paths": [str(clip)]},
                    {"title": "Post 2", "profile_id": "pf_xhs2"},
                ]
            }
        ),
        encoding="utf-8",
    )
    assert cli_main(["social", "batch", "--file", str(batch_file), "--platform", "Xiaohongshu", "--interval", "360"]) == 0
    assert json.loads(capsys.readouterr().out)["created_count"] == 2
    name, kw = fake_cli_client.calls[-1]
    assert name == "batch_schedule_social_posts"
    assert kw["items"][0]["profile_id"] == "pf_xhs1"
    assert "profile" not in kw["items"][0]
    assert kw["items"][1]["profile_id"] == "pf_xhs2"
    assert kw["interval_minutes"] == 360

    # List in table format
    assert cli_main(["social", "list", "--month", "2026-12", "--profile", "xhs-01", "--format", "table"]) == 0
    table_out = capsys.readouterr().out
    assert "cal_1" in table_out
    assert "Xiaohongshu" in table_out
    assert "New Year Launch" in table_out

    # Run, pause, resume, delete
    assert cli_main(["social", "run", "cal_1"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"
    assert cli_main(["social", "pause", "--profile", "xhs-01"]) == 0
    assert json.loads(capsys.readouterr().out)["paused"] == 3
    assert fake_cli_client.calls[-1] == ("emergency_pause_social_calendar", "pf_xhs1")
    assert cli_main(["social", "resume"]) == 0
    assert json.loads(capsys.readouterr().out)["resumed"] == 3
    assert cli_main(["social", "delete", "cal_1"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] is True

    # Disabled social plugin translates HTTP 404 -> friendly SOCIAL_PLUGIN_DISABLED message
    fake_cli_client.social_plugin_disabled = True
    assert cli_main(["social", "list"]) == 1
    err = capsys.readouterr().err
    assert "SOCIAL_PLUGIN_DISABLED" in err
    assert "社媒运营工作台" in err


def test_heredoc_social_helpers_and_help_topic() -> None:
    fake = _FakeSocialClient()
    buf = io.StringIO()
    session = MoltskinBrowserSession(fake, profile_id="pf_xhs1", output_stream=buf)

    assert "[social]" in format_api_help("social")
    assert "fanout_social_post" in format_api_help("social")

    run_script(
        """
snapshot_text()
code = get_totp()["code"]
autofill(submit=True)
paste_human("Hello", target="@1", clear=True)
warmup(preset="social_global", dwell_seconds=1.5)
broadcast("navigate", profiles=["xhs-01", "xhs-02"], url="https://x.com")
arrange_windows(layout="grid", profiles=["xhs-01", "xhs-02"])
res = fanout_social_post("Promo", ["xhs-01", "TikTok Main"], content_body="Hi", stagger_minutes=10)
log(code, res["created_count"])
""",
        session,
    )
    assert "654321 2" in buf.getvalue()
    call_map = {name: payload for name, payload in fake.calls}
    assert call_map["paste_human"]["selector"] == "div[role='textbox']"
    assert call_map["broadcast_windows"]["profile_ids"] == ["pf_xhs1", "pf_xhs2"]
    assert call_map["fanout_social_post"]["profile_ids"] == ["pf_xhs1", "pf_tt1"]

    with pytest.raises(BrowserCLIError, match="PROFILE_NOT_FOUND"):
        session.broadcast("scroll", profiles=["does-not-exist"])


def test_client_batch_and_fanout_stage_media_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    media = tmp_path / "demo.mp4"
    media.write_bytes(b"video")
    client = MoltskinClient(base_url="http://127.0.0.1:8765", token="tok")
    recorded: list[tuple[str, str, Any]] = []

    def fake_request(method: str, path: str, **kwargs: Any) -> Any:
        recorded.append((method, path, kwargs.get("json")))
        if path == "/social-ops/media":
            return {"id": "med_1", "url": "/api/v1/social-ops/media/med_1_demo.mp4"}
        if path == "/social-ops/calendar":
            return {"id": "cal_99", "status": "scheduled"}
        if path == "/social-ops/calendar/cal_99/run":
            return {"id": "cal_99", "status": "completed"}
        return {"ok": True}

    monkeypatch.setattr(client, "_request", fake_request)

    sched = client.schedule_social_post("T1", media_paths=[str(media)], profile_id="pf_1", run_now=True)
    assert sched["task"]["id"] == "cal_99"
    assert sched["execution"]["status"] == "completed"
    assert recorded[0] == ("POST", "/social-ops/media", {"file_path": str(media.resolve())})
    assert recorded[1][1] == "/social-ops/calendar"
    assert recorded[1][2]["media_urls"] == ["/api/v1/social-ops/media/med_1_demo.mp4"]

    recorded.clear()
    client.fanout_social_post("T2", ["pf_1", "pf_2"], media_paths=[str(media)], stagger_minutes=25)
    assert recorded[1][1] == "/social-ops/calendar/fanout"
    assert recorded[1][2]["profile_ids"] == ["pf_1", "pf_2"]
    assert recorded[1][2]["media_urls"] == ["/api/v1/social-ops/media/med_1_demo.mp4"]
    assert recorded[1][2]["stagger_minutes"] == 25

    recorded.clear()
    client.batch_schedule_social_posts([{"title": "B1", "media_paths": [str(media)]}], profile_id="pf_1")
    assert recorded[1][1] == "/social-ops/calendar/batch"
    assert recorded[1][2]["items"][0]["media_urls"] == ["/api/v1/social-ops/media/med_1_demo.mp4"]
    assert "media_paths" not in recorded[1][2]["items"][0]
    client.close()
