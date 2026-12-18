"""Tests for Side Agent multimodal image understanding (Issue #57).

Covers:
- Vision capability classification & config exposure across providers
- Strict media-vault path security (rejecting path traversal / arbitrary host files)
- Image resizing, EXIF handling, PNG/JPEG encoding, corrupt/video filtering
- Real local HTTP OpenAI-compatible multimodal wire streaming + multi-turn re-hydration
- Real local HTTP Anthropic /v1/messages multimodal wire streaming
- Known text-only model (DeepSeek) fail-soft skip + explicit VISION_UNSUPPORTED notice
- Unknown custom model HTTP 400 vision rejection -> automatic single text-only fallback
- Zero base64 bloat persisted in SQLite agent_threads & realistic token estimation
"""

from __future__ import annotations

import base64
import http.server
from io import BytesIO
import json
import socketserver
import threading
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

from moltskin.services.core import agent as side_agent
from moltskin.services.core import agent_vision, config, db, main, social_ops
from moltskin.services.core.security import get_token


def _make_png_bytes(width: int = 320, height: int = 200, color: tuple[int, int, int] = (24, 118, 210)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, width - 20, height - 20], outline=(255, 255, 255), width=4)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for frame in raw_text.split("\n\n"):
        line = frame.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        events.append(json.loads(payload))
    return events


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "moltskin.db")
    monkeypatch.setattr(config, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "SELFTEST_DIR", tmp_path / "selftest")
    monkeypatch.setattr(config, "TOKEN_PATH", tmp_path / "api.token")
    monkeypatch.setenv("MOLTSKIN_KEY_BACKEND", "file")
    db.init_db()
    with side_agent.orchestrator._lock:
        side_agent.orchestrator._sessions.clear()
    token = get_token()
    return TestClient(main.app, headers={"Authorization": f"Bearer {token}"})


def test_vision_model_classification_and_config_exposure(api):
    # Text-only models
    assert agent_vision.model_vision_support("deepseek", "deepseek-v4-pro") == "no"
    assert agent_vision.model_vision_support("openrouter", "deepseek/deepseek-chat-v3-0324") == "no"
    assert agent_vision.model_vision_support("custom", "deepseek-r1") == "no"
    assert agent_vision.model_vision_support("qwen", "qwen-plus") == "no"
    assert agent_vision.model_vision_support("moonshot", "moonshot-v1-128k") == "no"
    assert agent_vision.model_vision_support("volcengine", "doubao-1-5-pro-32k-250115") == "no"

    # Vision-capable models (including DeepSeek V4.1 Flash & official API aliases)
    assert agent_vision.model_vision_support("deepseek", "deepseek-flash") == "yes"
    assert agent_vision.model_vision_support("deepseek", "deepseek-chat") == "yes"
    assert agent_vision.model_vision_support("deepseek", "deepseek-reasoner") == "yes"
    assert agent_vision.model_vision_support("custom", "deepseek-flash") == "yes"
    assert agent_vision.model_vision_support("openai", "gpt-4o") == "yes"
    assert agent_vision.model_vision_support("openai", "gpt-4.1") == "yes"
    assert agent_vision.model_vision_support("openai", "o4-mini") == "yes"
    assert agent_vision.model_vision_support("anthropic", "claude-sonnet-4-20250514") == "yes"
    assert agent_vision.model_vision_support("gemini", "gemini-2.5-flash") == "yes"
    assert agent_vision.model_vision_support("qwen", "qwen-vl-max") == "yes"
    assert agent_vision.model_vision_support("moonshot", "kimi-latest") == "yes"
    assert agent_vision.model_vision_support("volcengine", "doubao-seed-1-6-250615") == "yes"
    assert agent_vision.model_vision_support("openrouter", "anthropic/claude-sonnet-4") == "yes"
    assert agent_vision.model_vision_support("custom", "llava:latest") == "yes"
    assert agent_vision.model_vision_support("custom", "deepseek-vl2") == "yes"

    # Unknown custom / third-party aliases & future models (optimistic try + HTTP 400 fallback)
    assert agent_vision.model_vision_support("custom", "my-private-model-v1") == "unknown"
    assert agent_vision.model_vision_support("custom", "deepseek-chat") == "unknown"
    assert agent_vision.model_vision_support("deepseek", "deepseek-v5-preview") == "unknown"

    res = api.get("/api/v1/agent/config")
    assert res.status_code == 200
    cfg = res.json()["data"]
    assert cfg["supports_vision"] == "yes"  # default is deepseek::deepseek-chat (V4.1 Flash)
    providers = {p["id"]: p for p in cfg["providers"]}
    ds_models = {m["id"]: m["supports_vision"] for m in providers["deepseek"]["models"]}
    assert ds_models["deepseek-flash"] == "yes"
    assert ds_models["deepseek-chat"] == "yes"
    assert ds_models["deepseek-v4-pro"] == "no"
    qwen_models = {m["id"]: m["supports_vision"] for m in providers["qwen"]["models"]}
    assert qwen_models["qwen-vl-max"] == "yes"
    assert qwen_models["qwen-plus"] == "no"
    openai_models = {m["id"]: m["supports_vision"] for m in providers["openai"]["models"]}
    assert openai_models["gpt-4o"] == "yes"


def test_normalize_attached_media_blocks_path_traversal_and_forged_kinds(api):
    png = _make_png_bytes()
    up_img = api.post(
        "/api/v1/social-ops/media?filename=panel_shot.png",
        content=png,
        headers={"Content-Type": "image/png"},
    )
    assert up_img.status_code == 201
    img_asset = up_img.json()["data"]

    up_vid = api.post(
        "/api/v1/social-ops/media?filename=clip.mp4",
        content=b"\x00\x00\x00\x18ftypmp42fakevideo",
        headers={"Content-Type": "video/mp4"},
    )
    assert up_vid.status_code == 201
    vid_asset = up_vid.json()["data"]

    normalized = agent_vision.normalize_attached_media(
        [
            {"url": "/etc/passwd", "filename": "passwd", "kind": "image"},
            {"url": "/api/v1/social-ops/media/../moltskin.db", "filename": "db", "kind": "image"},
            {"url": "https://example.com/ssrf.png", "filename": "ssrf.png", "kind": "image"},
            {"url": "/api/v1/social-ops/media/med_000000000000_missing.png", "filename": "missing.png", "kind": "image"},
            {"url": img_asset["url"] + "?token=secret", "filename": "panel_shot.png", "kind": "image"},
            # Forged kind='image' on an actual .mp4 must be corrected to 'video'
            {"url": vid_asset["url"], "filename": "clip.mp4", "kind": "image"},
            # Duplicate of img_asset must be deduplicated
            {"url": img_asset["url"], "filename": "dup.png", "kind": "image"},
        ]
    )
    assert len(normalized) == 2
    assert normalized[0]["url"] == img_asset["url"]
    assert normalized[0]["kind"] == "image"
    assert normalized[1]["url"] == vid_asset["url"]
    assert normalized[1]["kind"] == "video"

    # Backward-compatible inline URL extraction when attached_media is omitted
    inline = agent_vision.normalize_attached_media(
        None,
        inline_text=f"请看截图 {img_asset['url']} 以及非法路径 /etc/passwd",
    )
    assert [x["url"] for x in inline] == [img_asset["url"]]


def test_load_image_for_vision_downscales_large_png_and_handles_corrupt(api):
    # Large 3200x2000 PNG downscales to <= 1568px long edge
    big_png = _make_png_bytes(3200, 2000, color=(15, 118, 110))
    big_asset = social_ops.save_media_bytes("retina_panel.png", big_png)
    loaded_big = agent_vision.load_image_for_vision(big_asset["url"])
    assert loaded_big is not None
    assert max(loaded_big.width, loaded_big.height) <= agent_vision.MAX_IMAGE_EDGE
    assert loaded_big.byte_size <= agent_vision.MAX_ENCODED_IMAGE_BYTES
    decoded = Image.open(BytesIO(base64.b64decode(loaded_big.data_base64)))
    assert decoded.size == (loaded_big.width, loaded_big.height)

    # Corrupt PNG bytes fail safely with None
    corrupt_asset = social_ops.save_media_bytes("broken.png", b"not-a-real-png-file")
    assert agent_vision.load_image_for_vision(corrupt_asset["url"]) is None

    # Arbitrary non-vault path rejected
    assert agent_vision.load_image_for_vision("/etc/hosts") is None


def test_openai_multimodal_wire_payload_multiturn_and_zero_db_base64_bloat(api):
    recorded_requests: list[dict[str, Any]] = []

    class _MockOpenAI(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded_requests.append(body)
            reply_txt = "截图是蓝色背景的面板界面，包含「代理 IP」「设置」等选项。"
            sse_body = (
                f'data: {json.dumps({"choices": [{"delta": {"content": reply_txt}}]}, ensure_ascii=False)}\n\n'
                f'data: {json.dumps({"choices": [], "usage": {"prompt_tokens": 920, "completion_tokens": 28}})}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(sse_body)))
            self.end_headers()
            self.wfile.write(sse_body)

        def log_message(self, *_args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _MockOpenAI)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # Configure OpenAI provider pointing to local mock vision server
        cfg_res = api.put(
            "/api/v1/agent/config",
            json={
                "provider": "openai",
                "model": "gpt-4o",
                "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "sk-test-vision-key",
            },
        )
        assert cfg_res.status_code == 200
        assert cfg_res.json()["data"]["supports_vision"] == "yes"

        # Upload real PNG
        png_bytes = _make_png_bytes(400, 260, color=(20, 90, 200))
        up = api.post(
            "/api/v1/social-ops/media?filename=panel.png",
            content=png_bytes,
            headers={"Content-Type": "image/png"},
        )
        assert up.status_code == 201
        asset = up.json()["data"]

        # Turn 1: send question + image attachment
        r1 = api.post(
            "/api/v1/agent/chat",
            json={
                "message": "面板上有哪些选项？",
                "model": "openai::gpt-4o",
                "attached_media": [{"url": asset["url"], "filename": asset["filename"], "kind": "image"}],
            },
        )
        assert r1.status_code == 200
        evs1 = _parse_sse(r1.text)
        session_id = next(e["session_id"] for e in evs1 if e["type"] == "session")
        assert not any(e["type"] == "notice" for e in evs1)
        assert "蓝色背景" in "".join(e.get("delta", "") for e in evs1 if e["type"] == "text")

        # Verify wire payload sent to OpenAI contained real multimodal image_url & no internal 'attachments' key
        assert len(recorded_requests) == 1
        wire_msgs = recorded_requests[0]["messages"]
        assert all("attachments" not in m for m in wire_msgs)
        user_msg = wire_msgs[-1]
        assert user_msg["role"] == "user"
        assert isinstance(user_msg["content"], list)
        assert user_msg["content"][0]["type"] == "text"
        assert "面板上有哪些选项" in user_msg["content"][0]["text"]
        assert asset["url"] in user_msg["content"][0]["text"]
        assert user_msg["content"][1]["type"] == "image_url"
        data_uri = user_msg["content"][1]["image_url"]["url"]
        assert data_uri.startswith("data:image/png;base64,")
        img_back = Image.open(BytesIO(base64.b64decode(data_uri.split(",", 1)[1])))
        assert img_back.size == (400, 260)
        # Pixel check (RGB near (20, 90, 200))
        assert img_back.getpixel((5, 5))[:3] == (20, 90, 200)

        # Realistic token estimator must not blow up on base64 image payloads
        est_tokens = side_agent._estimate_tokens([user_msg])
        assert 800 <= est_tokens < 2500

        # Turn 2: follow-up question in same thread without re-uploading still re-hydrates recent image
        r2 = api.post(
            "/api/v1/agent/chat",
            json={
                "message": "再帮我确认一下刚才那张图的颜色",
                "session_id": session_id,
                "model": "openai::gpt-4o",
            },
        )
        assert r2.status_code == 200
        assert len(recorded_requests) == 2
        turn2_user_msgs = [m for m in recorded_requests[1]["messages"] if m["role"] == "user"]
        assert len(turn2_user_msgs) == 2
        assert isinstance(turn2_user_msgs[0]["content"], list)
        assert turn2_user_msgs[0]["content"][1]["type"] == "image_url"
        assert isinstance(turn2_user_msgs[1]["content"], str)

        # Verify SQLite persistence contains ZERO raw base64 blobs while preserving media metadata
        with db.session() as conn:
            row = conn.execute(
                "SELECT messages_json, ui_events_json FROM agent_threads WHERE id=?", (session_id,)
            ).fetchone()
        assert row is not None
        assert "data:image/" not in row["messages_json"]
        assert "data:image/" not in row["ui_events_json"]
        ui_events = json.loads(row["ui_events_json"])
        first_user_ev = next(e for e in ui_events if e["type"] == "user")
        assert first_user_ev["media"][0]["url"] == asset["url"]
        assert first_user_ev["text"] == "面板上有哪些选项？"
    finally:
        server.shutdown()
        server.server_close()


def test_anthropic_multimodal_wire_payload_real_http_streaming(api):
    recorded_requests: list[dict[str, Any]] = []

    class _MockAnthropic(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded_requests.append(body)
            sse_lines = [
                {"type": "message_start", "message": {"usage": {"input_tokens": 850}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Claude 已看到截图中的绿色方块。"}},
                {"type": "message_delta", "usage": {"output_tokens": 20}},
                {"type": "message_stop"},
            ]
            raw = "".join(f"data: {json.dumps(x, ensure_ascii=False)}\n\n" for x in sse_lines).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _MockAnthropic)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        api.put(
            "/api/v1/agent/config",
            json={
                "provider": "anthropic",
                "model": "claude-sonnet-4-20250514",
                "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "sk-ant-test-key",
            },
        )
        asset = social_ops.save_media_bytes("claude_shot.png", _make_png_bytes(240, 160, color=(16, 163, 127)))

        # Also verifies empty message + image attachment is accepted (no 422)
        res = api.post(
            "/api/v1/agent/chat",
            json={
                "message": "",
                "model": "anthropic::claude-sonnet-4-20250514",
                "attached_media": [{"url": asset["url"], "filename": asset["filename"], "kind": "image"}],
            },
        )
        assert res.status_code == 200
        evs = _parse_sse(res.text)
        assert "绿色方块" in "".join(e.get("delta", "") for e in evs if e["type"] == "text")

        assert len(recorded_requests) == 1
        user_blocks = recorded_requests[0]["messages"][-1]["content"]
        assert isinstance(user_blocks, list)
        assert user_blocks[0]["type"] == "text"
        assert user_blocks[1]["type"] == "image"
        src = user_blocks[1]["source"]
        assert src["type"] == "base64"
        assert src["media_type"] == "image/png"
        decoded = Image.open(BytesIO(base64.b64decode(src["data"])))
        assert decoded.size == (240, 160)
    finally:
        server.shutdown()
        server.server_close()


def test_text_only_model_skips_vision_and_emits_explicit_notice(api):
    recorded_requests: list[dict[str, Any]] = []

    class _MockDeepSeek(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded_requests.append(body)
            reply = "当前模型不支持看图，请切换视觉模型。"
            sse_body = (
                f'data: {json.dumps({"choices": [{"delta": {"content": reply}}]}, ensure_ascii=False)}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(sse_body)))
            self.end_headers()
            self.wfile.write(sse_body)

        def log_message(self, *_args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _MockDeepSeek)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        api.put(
            "/api/v1/agent/config",
            json={
                "provider": "deepseek",
                "model": "deepseek-v4-pro",
                "base_url": f"http://127.0.0.1:{port}",
                "api_key": "sk-ds-test",
            },
        )
        asset = social_ops.save_media_bytes("ds_shot.png", _make_png_bytes(200, 120))
        res = api.post(
            "/api/v1/agent/chat",
            json={
                "message": "帮我看下这张图",
                "model": "deepseek::deepseek-v4-pro",
                "attached_media": [{"url": asset["url"], "filename": asset["filename"], "kind": "image"}],
            },
        )
        assert res.status_code == 200
        evs = _parse_sse(res.text)
        notices = [e for e in evs if e["type"] == "notice"]
        assert len(notices) == 1
        assert notices[0]["code"] == "VISION_UNSUPPORTED"
        assert "deepseek-v4-pro" in notices[0]["message"]

        # DeepSeek received plain string content (never image_url array) + honest system note
        assert len(recorded_requests) == 1
        user_msg = recorded_requests[0]["messages"][-1]
        assert isinstance(user_msg["content"], str)
        assert "不支持多模态视觉输入" in user_msg["content"]
        assert asset["url"] in user_msg["content"]
    finally:
        server.shutdown()
        server.server_close()


def test_unknown_custom_model_400_automatically_falls_back_to_text_with_notice(api):
    recorded_requests: list[dict[str, Any]] = []

    class _MockCustomRejectsVision(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded_requests.append(body)
            user_content = body["messages"][-1]["content"]
            if isinstance(user_content, list):
                err = json.dumps({"error": {"message": "unknown variant `image_url`, expected string"}}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return
            sse_body = (
                f'data: {json.dumps({"choices": [{"delta": {"content": "已自动降级为纯文本回复。"}}]}, ensure_ascii=False)}\n\n'
                "data: [DONE]\n\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(sse_body)))
            self.end_headers()
            self.wfile.write(sse_body)

        def log_message(self, *_args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _MockCustomRejectsVision)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        api.put(
            "/api/v1/agent/config",
            json={
                "provider": "custom",
                "model": "my-private-text-model",
                "base_url": f"http://127.0.0.1:{port}/v1",
                "api_key": "local",
            },
        )
        asset = social_ops.save_media_bytes("custom_shot.png", _make_png_bytes(180, 120))
        res = api.post(
            "/api/v1/agent/chat",
            json={
                "message": "图里是什么？",
                "model": "custom::my-private-text-model",
                "attached_media": [{"url": asset["url"], "filename": asset["filename"], "kind": "image"}],
            },
        )
        assert res.status_code == 200
        evs = _parse_sse(res.text)
        assert not any(e["type"] == "error" for e in evs)
        notices = [e for e in evs if e["type"] == "notice"]
        assert len(notices) == 1
        assert notices[0]["code"] == "VISION_UNSUPPORTED"
        assert "已自动降级为纯文本回复" in "".join(e.get("delta", "") for e in evs if e["type"] == "text")

        # Attempt 1 was multimodal list, attempt 2 automatically retried as string
        assert len(recorded_requests) == 2
        assert isinstance(recorded_requests[0]["messages"][-1]["content"], list)
        assert isinstance(recorded_requests[1]["messages"][-1]["content"], str)
    finally:
        server.shutdown()
        server.server_close()
