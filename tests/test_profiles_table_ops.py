"""Tests for profile sequence sort, move, and reorder exclusion APIs."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from moltskin.services.core import db, default_browser, main, security


@pytest.fixture
def api(data_dir):
    db.init_db()
    with TestClient(
        main.app,
        headers={"Authorization": f"Bearer {security.get_token()}"},
        raise_server_exceptions=True,
    ) as client:
        yield client


def _list_names(api: TestClient, order: str = "asc") -> list[str]:
    rows = (
        api.get(f"/api/v1/profiles?sort=sequence&order={order}&page=1&page_size=100")
        .raise_for_status()
        .json()["data"]["items"]
    )
    return [r["name"] for r in rows]


def test_profile_move_cross_position_clamp_and_default_exclusion(api):
    # Ensure personal browser exists first so we confirm it never participates in numbering
    api.get("/api/v1/default-browser").raise_for_status()

    created = []
    for label in ("Alpha", "Beta", "Gamma", "Delta"):
        p = api.post("/api/v1/profiles", json={"name": label}).raise_for_status().json()["data"]
        created.append(p)
    assert _list_names(api) == ["Alpha", "Beta", "Gamma", "Delta"]

    # Move Delta (4) -> position 1
    res = api.post(f"/api/v1/profiles/{created[3]['id']}/move", json={"position": 1}).raise_for_status().json()["data"]
    assert res["position"] == 1
    assert res["total"] == 4
    assert _list_names(api) == ["Delta", "Alpha", "Beta", "Gamma"]

    # Move Alpha (2) -> position 999 (clamped to end = 4)
    res2 = api.post(f"/api/v1/profiles/{created[0]['id']}/move", json={"position": 999}).raise_for_status().json()["data"]
    assert res2["position"] == 4
    assert _list_names(api) == ["Delta", "Beta", "Gamma", "Alpha"]

    # Invalid position < 1 rejected by schema
    assert api.post(f"/api/v1/profiles/{created[0]['id']}/move", json={"position": 0}).status_code == 422

    # Unknown profile or pf_default_personal returns 404
    assert api.post("/api/v1/profiles/pf_missing_xxx/move", json={"position": 1}).status_code == 404
    assert api.post(f"/api/v1/profiles/{default_browser.DEFAULT_BROWSER_ID}/move", json={"position": 1}).status_code == 404

    # Reorder also excludes pf_default_personal cleanly
    reordered = api.post(
        "/api/v1/profiles/reorder",
        json={"ids": [created[2]["id"], created[1]["id"], created[3]["id"], created[0]["id"]]},
    ).raise_for_status().json()["data"]
    assert reordered["order"] == [created[2]["id"], created[1]["id"], created[3]["id"], created[0]["id"]]
    assert _list_names(api) == ["Gamma", "Beta", "Delta", "Alpha"]
    assert _list_names(api, order="desc") == ["Alpha", "Delta", "Beta", "Gamma"]
