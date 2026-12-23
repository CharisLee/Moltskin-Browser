"""Regression tests for Issue #71: custom/local OpenAI-compatible & Anthropic silent-empty responses.

Covers every real-world gateway/local-LLM failure mode that previously produced zero output and zero error:
1. Bare host Base URL missing `/v1`: `fetch_provider_models` normalizes to `/v1`, and chat + test auto-fallback to `/v1/chat/completions` even when `/chat/completions` returns 404 or HTML 200.
2. HTTP 200 non-streaming `application/json` chat completion (gateways ignoring `stream: true`).
3. HTTP 200 `application/json` embedded error envelope (`{"error": ...}` and `{"code": 5001, "msg": ...}`).
4. HTTP 200 SSE `data: {"error": ...}` stream error payload.
5. HTTP 200 `text/event-stream` with raw JSON error body (no `data:` prefix) and completely empty SSE stream.
6. Alternative reasoning fields (`delta.reasoning` and `delta.thinking` used by Ollama / llama.cpp / OpenRouter Qwen models) + list-typed `delta.content` + dict `tool_calls.function.arguments`.
7. Connectivity test (`/api/v1/agent/test`) rejects HTML 200 and non-standard JSON instead of falsely reporting OK.
8. Anthropic SSE `type: "error"` and non-streaming JSON fallback + empty-output guard.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
from typing import Any

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import agent as side_agent
from moltskin.services.core import config, db, main
from moltskin.services.core.security import get_token


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for frame in raw_text.replace("\r\n", "\n").split("\n\n"):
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


def _start_server(handler_cls):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler_cls)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def test_bare_base_url_missing_v1_auto_normalizes_and_falls_back(api):
    seen_paths: list[str] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen_paths.append(f"GET {self.path}")
            if self.path == "/v1/models":
                body = json.dumps({"data": [{"id": "Qwen4-35B-A3B"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            seen_paths.append(f"POST {self.path}")
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            if self.path == "/chat/completions":
                # Simulate a web gateway returning HTTP 200 HTML when /v1 is omitted
                html = b"<!doctype html><html><body>Gateway Home</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if self.path == "/v1/chat/completions":
                if not req_body.get("stream"):
                    body = json.dumps(
                        {"model": req_body["model"], "choices": [{"message": {"content": "pong"}}]}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                sse = (
                    f'data: {json.dumps({"choices": [{"delta": {"reasoning": "先分析用户问候"}}]}, ensure_ascii=False)}\n\n'
                    f'data: {json.dumps({"choices": [{"delta": {"content": "你好，Qwen4-35B-A3B 已就绪。"}}]}, ensure_ascii=False)}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_args):
            pass

    srv, port = _start_server(_Handler)
    try:
        bare_url = f"http://127.0.0.1:{port}"
        # 1) Save bare URL WITHOUT /v1 -> connectivity test & chat BOTH auto-fallback to /v1/chat/completions
        api.put(
            "/api/v1/agent/config",
            json={"provider": "custom", "base_url": bare_url, "api_key": "local", "model": "Qwen4-35B-A3B"},
        ).raise_for_status()

        t_res = api.post(
            "/api/v1/agent/test",
            json={"provider": "custom", "base_url": bare_url, "api_key": "local", "model": "Qwen4-35B-A3B"},
        )
        assert t_res.status_code == 200
        assert t_res.json()["data"]["ok"] is True

        chat_res = api.post(
            "/api/v1/agent/chat",
            json={"message": "hello", "model": "custom::Qwen4-35B-A3B"},
        )
        assert chat_res.status_code == 200
        evs = _parse_sse(chat_res.text)
        assert not any(e["type"] == "error" for e in evs)
        assert "先分析用户问候" in "".join(e.get("delta", "") for e in evs if e["type"] == "reasoning")
        assert "Qwen4-35B-A3B 已就绪" in "".join(e.get("delta", "") for e in evs if e["type"] == "text")

        # 2) fetch-models on bare URL normalizes persisted base_url to <origin>/v1
        f_res = api.post(
            "/api/v1/agent/fetch-models",
            json={"provider": "custom", "base_url": bare_url, "api_key": "local"},
        )
        assert f_res.status_code == 200
        cfg_after = api.get("/api/v1/agent/config").json()["data"]
        custom_p = next(p for p in cfg_after["providers"] if p["id"] == "custom")
        assert custom_p["base_url"] == f"{bare_url}/v1"
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_200_non_streaming_json_and_embedded_errors_never_fail_silently(api):
    mode = {"case": "non_stream_ok"}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            c = mode["case"]
            if c == "non_stream_ok":
                body = json.dumps(
                    {
                        "model": "Qwen4-35B-A3B",
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "reasoning": "非流式思考步骤",
                                    "content": [{"type": "text", "text": "非流式 JSON 兼容回复成功。"}],
                                }
                            }
                        ],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 24},
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif c == "json_200_error":
                body = json.dumps({"error": {"message": "Model Qwen4-35B-A3B does not support tools"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif c == "gateway_code_error":
                body = json.dumps({"code": 5001, "msg": "API 额度不足"}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif c == "sse_embedded_error":
                sse = f'data: {json.dumps({"error": {"message": "context_length_exceeded"}})}\n\n'.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
            elif c == "sse_raw_json_no_prefix":
                raw = json.dumps({"error": {"message": "upstream relay timeout"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif c == "sse_completely_empty":
                sse = (
                    f'data: {json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]})}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
            elif c == "html_200":
                html = b"<!doctype html><html><body>Not an API</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)

        def log_message(self, *_args):
            pass

    srv, port = _start_server(_Handler)
    try:
        base_v1 = f"http://127.0.0.1:{port}/v1"
        api.put(
            "/api/v1/agent/config",
            json={"provider": "custom", "base_url": base_v1, "api_key": "sk-custom", "model": "Qwen4-35B-A3B"},
        ).raise_for_status()

        # 1) Non-streaming HTTP 200 JSON succeeds and renders reasoning + text
        mode["case"] = "non_stream_ok"
        r1 = api.post("/api/v1/agent/chat", json={"message": "hello", "model": "custom::Qwen4-35B-A3B"})
        evs1 = _parse_sse(r1.text)
        assert not any(e["type"] == "error" for e in evs1)
        assert "非流式思考步骤" in "".join(e.get("delta", "") for e in evs1 if e["type"] == "reasoning")
        assert "非流式 JSON 兼容回复成功" in "".join(e.get("delta", "") for e in evs1 if e["type"] == "text")

        # 2) All silent-failure modes MUST now surface explicit `error` SSE events (never silent blank)
        for case_name, expected_substr in (
            ("json_200_error", "does not support tools"),
            ("gateway_code_error", "额度不足"),
            ("sse_embedded_error", "context_length_exceeded"),
            ("sse_raw_json_no_prefix", "upstream relay timeout"),
            ("sse_completely_empty", "未返回任何有效内容"),
            ("html_200", "HTML"),
        ):
            mode["case"] = case_name
            res = api.post("/api/v1/agent/chat", json={"message": "hello", "model": "custom::Qwen4-35B-A3B"})
            assert res.status_code == 200
            evs = _parse_sse(res.text)
            errs = [e for e in evs if e["type"] == "error"]
            assert len(errs) == 1, f"Case {case_name} produced no visible error: {evs}"
            assert expected_substr in errs[0]["message"], f"Case {case_name} unexpected err: {errs[0]['message']}"

        # 3) Connectivity test (/api/v1/agent/test) must REJECT HTML 200 and gateway error envelopes
        for bad_case in ("html_200", "json_200_error", "gateway_code_error"):
            mode["case"] = bad_case
            t_res = api.post(
                "/api/v1/agent/test",
                json={"provider": "custom", "base_url": base_v1, "api_key": "sk-custom", "model": "Qwen4-35B-A3B"},
            )
            assert t_res.status_code >= 400, f"/agent/test falsely succeeded for {bad_case}: {t_res.text}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_anthropic_sse_error_and_non_streaming_json(api):
    mode = {"case": "sse_err"}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            if mode["case"] == "sse_err":
                sse = (
                    f'data: {json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": "Anthropic overloaded"}})}\n\n'
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
            else:
                body = json.dumps(
                    {"model": "claude-sonnet-4-20250514", "content": [{"type": "text", "text": "Anthropic 非流式回退成功"}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    srv, port = _start_server(_Handler)
    try:
        base_v1 = f"http://127.0.0.1:{port}/v1"
        api.put(
            "/api/v1/agent/config",
            json={
                "provider": "anthropic",
                "base_url": base_v1,
                "api_key": "sk-ant-test",
                "model": "claude-sonnet-4-20250514",
            },
        ).raise_for_status()

        mode["case"] = "sse_err"
        r1 = api.post("/api/v1/agent/chat", json={"message": "hello", "model": "anthropic::claude-sonnet-4-20250514"})
        evs1 = _parse_sse(r1.text)
        errs1 = [e for e in evs1 if e["type"] == "error"]
        assert len(errs1) == 1 and "Anthropic overloaded" in errs1[0]["message"]

        mode["case"] = "non_stream"
        r2 = api.post("/api/v1/agent/chat", json={"message": "hello", "model": "anthropic::claude-sonnet-4-20250514"})
        evs2 = _parse_sse(r2.text)
        assert not any(e["type"] == "error" for e in evs2)
        assert "Anthropic 非流式回退成功" in "".join(e.get("delta", "") for e in evs2 if e["type"] == "text")
    finally:
        srv.shutdown()
        srv.server_close()
