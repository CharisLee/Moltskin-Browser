"""Tests for fetching remote model lists from Base URL (POST /api/v1/agent/fetch-models)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from moltskin.services.core import agent as side_agent
from moltskin.services.core import db, main
from moltskin.services.core.security import get_token


@pytest.fixture
def api(data_dir):
    db.init_db()
    with TestClient(
        main.app,
        headers={"Authorization": f"Bearer {get_token()}"},
        raise_server_exceptions=True,
    ) as client:
        yield client


def test_fetch_models_v1_fallback_and_persistence(api, monkeypatch):
    seen_urls: list[str] = []
    seen_auth: list[str] = []

    def fake_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_auth.append(request.headers.get("Authorization", ""))
        if request.url.path == "/models":
            return httpx.Response(404, text="not found")
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [
                        {"id": "deepseek-v3.2-exp", "object": "model"},
                        {"id": "gpt-4.1-mini", "object": "model"},
                        {"id": "claude-sonnet-4", "object": "model"},
                    ],
                },
            )
        return httpx.Response(500)

    orig_client = httpx.Client

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake_handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(side_agent.httpx, "Client", patched_client)

    resp = api.post(
        "/api/v1/agent/fetch-models",
        json={
            "provider": "custom",
            "base_url": "https://relay.example.com",
            "api_key": "sk-test-relay-12345678",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["count"] == 3
    assert [m["id"] for m in data["models"]] == ["deepseek-v3.2-exp", "gpt-4.1-mini", "claude-sonnet-4"]
    assert seen_urls == ["https://relay.example.com/models", "https://relay.example.com/v1/models"]
    assert seen_auth[-1] == "Bearer sk-test-relay-12345678"

    # Verify persistence across subsequent GET /api/v1/agent/config calls
    # (bare host normalized to /v1 when /models 404ed and /v1/models succeeded)
    cfg = api.get("/api/v1/agent/config").json()["data"]
    custom_prov = next(p for p in cfg["providers"] if p["id"] == "custom")
    assert custom_prov["fetched_count"] == 3
    assert custom_prov["base_url"] == "https://relay.example.com/v1"
    assert custom_prov["has_api_key"] is True
    assert [m["id"] for m in custom_prov["models"]] == ["deepseek-v3.2-exp", "gpt-4.1-mini", "claude-sonnet-4"]


def test_multiple_custom_compatible_providers_crud_fetch_and_switch(api, monkeypatch):
    """Issue #71: users can configure multiple independent OpenAI/Anthropic-compatible custom providers."""
    # 1. Create two independent custom providers
    c1 = api.post(
        "/api/v1/agent/providers",
        json={
            "name": "中转站 A",
            "protocol": "openai",
            "base_url": "https://relay-a.example/v1",
            "api_key": "sk-relay-a-11112222",
            "model": "gpt-4.1-mini",
        },
    )
    assert c1.status_code == 200, c1.text
    p1_id = c1.json()["data"]["id"]
    assert p1_id.startswith("custom_")

    c2 = api.post(
        "/api/v1/agent/providers",
        json={
            "name": "Claude 中转 B",
            "protocol": "anthropic",
            "base_url": "https://relay-b.example/v1",
            "api_key": "sk-ant-relay-b-9999",
            "model": "claude-sonnet-4-20250514",
        },
    )
    assert c2.status_code == 200, c2.text
    p2_id = c2.json()["data"]["id"]
    assert p2_id != p1_id

    # Both custom providers + built-in custom coexist cleanly in GET /api/v1/agent/config
    cfg = api.get("/api/v1/agent/config").json()["data"]
    assert cfg["provider"] == p2_id
    by_id = {p["id"]: p for p in cfg["providers"]}
    assert by_id[p1_id]["name"] == "中转站 A"
    assert by_id[p1_id]["protocol"] == "openai"
    assert by_id[p1_id]["base_url"] == "https://relay-a.example/v1"
    assert by_id[p1_id]["has_api_key"] is True
    assert by_id[p1_id]["deletable"] is True

    assert by_id[p2_id]["name"] == "Claude 中转 B"
    assert by_id[p2_id]["protocol"] == "anthropic"
    assert by_id[p2_id]["base_url"] == "https://relay-b.example/v1"
    assert by_id[p2_id]["has_api_key"] is True
    assert by_id[p2_id]["deletable"] is True
    assert by_id["custom"]["deletable"] is False

    # 2. Switch directly to provider 1 via `provider::model` syntax (composer dropdown)
    sw = api.put("/api/v1/agent/config", json={"model": f"{p1_id}::gpt-4.1-mini"})
    assert sw.status_code == 200, sw.text
    sw_cfg = sw.json()["data"]
    assert sw_cfg["provider"] == p1_id
    assert sw_cfg["provider_name"] == "中转站 A"
    assert sw_cfg["base_url"] == "https://relay-a.example/v1"

    # 3. Rename provider 1 and verify independent key stays intact
    ren = api.put("/api/v1/agent/config", json={"provider": p1_id, "name": "自建网关 A", "model": "deepseek-v3"})
    assert ren.status_code == 200
    assert ren.json()["data"]["provider_name"] == "自建网关 A"
    target1 = side_agent.resolve_model_target(f"{p1_id}::deepseek-v3")
    target2 = side_agent.resolve_model_target(f"{p2_id}::claude-sonnet-4-20250514")
    assert target1["api_key"] == "sk-relay-a-11112222"
    assert target1["base_url"] == "https://relay-a.example/v1"
    assert target2["api_key"] == "sk-ant-relay-b-9999"
    assert target2["protocol"] == "anthropic"

    # 4. Fetch models on custom_xxx works cleanly without polluting with dummy example models
    def fake_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3-coder"}, {"id": "deepseek-r1"}]})
        return httpx.Response(404)

    orig_client = httpx.Client
    monkeypatch.setattr(
        side_agent.httpx,
        "Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(fake_handler)}),
    )
    fetched = api.post("/api/v1/agent/fetch-models", json={"provider": p1_id})
    assert fetched.status_code == 200, fetched.text
    assert [m["id"] for m in fetched.json()["data"]["models"]] == ["qwen3-coder", "deepseek-r1"]

    # 5. Built-in providers cannot be deleted; deleting active custom provider falls back cleanly
    assert api.delete("/api/v1/agent/providers/custom").status_code == 422
    assert api.delete("/api/v1/agent/providers/deepseek").status_code == 422
    del_res = api.delete(f"/api/v1/agent/providers/{p1_id}")
    assert del_res.status_code == 200, del_res.text
    after_cfg = del_res.json()["data"]["config"]
    assert p1_id not in {p["id"] for p in after_cfg["providers"]}
    assert after_cfg["provider"] == p2_id  # fell back to remaining configured provider!
