"""Regression tests for Issue #20: hardware preset diversity, market weighting & sampling without replacement."""

from __future__ import annotations

from collections import Counter

import pytest
from fastapi.testclient import TestClient

from moltskin.services.core import chromium_presets as cp, main, security


@pytest.fixture
def api(data_dir):
    with TestClient(main.app, headers={"Authorization": f"Bearer {security.get_token()}"}) as client:
        yield client


def test_all_os_hardware_templates_validate_and_pool_sizes():
    for osf in ("macos", "windows", "linux", "android", "ios"):
        candidates = cp.enumerate_hardware_candidates(osf)
        assert len(candidates) > 0
        sigs = [cand["hardware_signature"] for cand, _ in candidates]
        assert len(sigs) == len(set(sigs))

    macos_cands = cp.enumerate_hardware_candidates("macos")
    assert len(macos_cands) >= 1500
    assert any("Apple M5 Max" in cand["chromium_webgl"] for cand, _ in macos_cands)

    win_cands = cp.enumerate_hardware_candidates("windows")
    assert len(win_cands) >= 5000


def test_windows_1000_profiles_without_replacement_zero_collisions_and_gpu_routing():
    from moltskin.services.core import chromium

    for tpl in cp._WINDOWS_TEMPLATES:
        wgl = tpl["chromium_webgl"]
        fam = chromium._webgl_profile_family("windows", wgl)
        wgpu = chromium._webgpu_profile(wgl)
        assert fam in ("windows-intel", "windows-nvidia", "windows-amd")
        assert wgpu is not None and wgpu[0] in ("intel", "nvidia", "amd")

    used: Counter[str] = Counter()
    sigs: list[str] = []
    gpu_counts: Counter[str] = Counter()
    exhausted = 0

    for i in range(1000):
        preset = cp.generate_chromium_preset("windows", seed=20265000 + i, exclude_signatures=used)
        sig = preset["hardware_signature"]
        assert sig
        used[sig] += 1
        sigs.append(sig)
        gpu_counts[preset["chromium_webgl"].partition("|")[0]] += 1
        if preset["hardware_pool_exhausted"]:
            exhausted += 1

    assert len(set(sigs)) == 1000
    assert cp.count_collision_pairs(sigs) == 0
    assert exhausted == 0
    # Mainstream Iris Xe / RTX 3060 / UHD must outweigh flagship/newer desktop GPUs
    assert gpu_counts["Intel Iris Xe"] > gpu_counts["NVIDIA GeForce RTX 4070"]
    assert gpu_counts["NVIDIA GeForce RTX 3060"] > gpu_counts["AMD Radeon RX 7600"]


def test_macos_567_profiles_without_replacement_zero_collisions_and_market_weights():
    used: Counter[str] = Counter()
    sigs: list[str] = []
    chip_counts: Counter[str] = Counter()
    exhausted = 0

    for i in range(567):
        preset = cp.generate_chromium_preset("macos", seed=20260000 + i, exclude_signatures=used)
        sig = preset["hardware_signature"]
        assert sig
        used[sig] += 1
        sigs.append(sig)
        chip = preset["chromium_webgl"].partition("|")[0]
        chip_counts[chip] += 1
        if preset["hardware_pool_exhausted"]:
            exhausted += 1

    assert len(set(sigs)) == 567
    assert cp.count_collision_pairs(sigs) == 0
    assert exhausted == 0

    # Mainstream M1/M2/M3/M4 Air/Pro must dominate over newest flagship M5/M5 Pro/M5 Max.
    mainstream = sum(chip_counts[c] for c in ("Apple M1", "Apple M2", "Apple M3", "Apple M4"))
    m5_family = sum(chip_counts[c] for c in ("Apple M5", "Apple M5 Pro", "Apple M5 Max"))
    assert mainstream > 300
    assert m5_family < 50
    assert chip_counts["Apple M2"] > chip_counts["Apple M5 Pro"]


def test_hardware_pool_exhaustion_flags_and_even_tier_spread():
    pool_size = len(cp.enumerate_hardware_candidates("linux"))
    assert pool_size == 4

    used: Counter[str] = Counter()
    results = []
    for i in range(pool_size * 2 + 1):
        preset = cp.generate_chromium_preset("linux", seed=9900 + i, exclude_signatures=used)
        used[preset["hardware_signature"]] += 1
        results.append(preset)

    # First full pass: zero collisions, pool not exhausted.
    assert all(not r["hardware_pool_exhausted"] and not r["hardware_collision"] for r in results[:pool_size])
    assert len({r["hardware_signature"] for r in results[:pool_size]}) == pool_size

    # Second pass: pool exhausted, spreads evenly so every signature reaches count 2 before any reaches 3.
    assert all(r["hardware_pool_exhausted"] and r["hardware_collision"] for r in results[pool_size:])
    counts_after_two = Counter(r["hardware_signature"] for r in results[: pool_size * 2])
    assert set(counts_after_two.values()) == {2}
    assert max(used.values()) == 3


def test_fingerprint_preset_api_avoids_existing_db_and_batch_signatures(api):
    # Exhaust 3 of the 4 Linux hardware combos inside the DB + batch exclusion,
    # then confirm the 4th API draw hits the exact remaining unique signature with no collision,
    # and the 5th draw explicitly flags hardware_pool_exhausted=True.
    batch_sigs: list[str] = []
    seen: list[str] = []

    for idx in range(4):
        resp = api.post(
            "/api/v1/chromium/fingerprint-preset",
            json={"os_family": "linux", "exclude_signatures": batch_sigs, "avoid_existing": True},
        )
        assert resp.status_code == 200, resp.text
        preset = resp.json()["data"]
        assert preset["hardware_pool_exhausted"] is False
        assert preset["hardware_collision"] is False
        assert preset["hardware_signature"] not in seen
        seen.append(preset["hardware_signature"])
        if idx < 2:
            # Persist first 2 into DB to prove avoid_existing reads DB state too.
            create = api.post(
                "/api/v1/profiles",
                json={
                    "name": f"Linux-Existing-{idx}",
                    "chromium_platform": preset["chromium_platform"],
                    "chromium_webgl": preset["chromium_webgl"],
                    "chromium_hardware_concurrency": preset["chromium_hardware_concurrency"],
                    "chromium_device_memory": preset["chromium_device_memory"],
                    "chromium_screen": preset["chromium_screen"],
                    "browser_window_size": preset["browser_window_size"],
                },
            )
            assert create.status_code == 201, create.text
        else:
            # Keep remaining in batch-only exclude_signatures (not yet persisted to DB).
            batch_sigs.append(preset["hardware_signature"])

    # 5th draw must detect exhaustion across DB + batch exclusions.
    overflow = api.post(
        "/api/v1/chromium/fingerprint-preset",
        json={"os_family": "linux", "exclude_signatures": batch_sigs, "avoid_existing": True},
    ).raise_for_status().json()["data"]
    assert overflow["hardware_pool_exhausted"] is True
    assert overflow["hardware_collision"] is True
