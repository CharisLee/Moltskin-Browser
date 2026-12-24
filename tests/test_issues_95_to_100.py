"""Comprehensive regression tests for GitHub Issues #95, #96, #97, #98, and #100."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from moltskin._chromium import native as chromium_native
from moltskin._platforms import current as host_platform
from moltskin.services.core import (
    ai_web_ops,
    bitbrowser_compat,
    chromium_presets as cp,
    db,
    default_browser,
    security,
    workspace_defaults,
)
from moltskin.services.core.ecommerce_ops import store_ops
from moltskin.services.core.main import app
from moltskin.plugins.ai_accounts import store as ai_accounts_store
from moltskin import standalone


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {security.get_token()}"}


def _mock_modern_catalog(monkeypatch, tmp_path: Path) -> None:
    fake = chromium_native.InstalledBuild(
        tmp_path / "Chromium", "159.0.8154.59", chromium_native.DESKTOP_CAPABILITIES
    )
    monkeypatch.setattr(chromium_native, "build_catalog", lambda: ({fake.version: fake}, fake.version, None))


def test_issue95_factory_defaults_enable_isolation_and_preserve_personal_browser(data_dir: Path, monkeypatch):
    """Issue #95: new profiles default to random same-OS hardware, restricted fonts, and audio noise (canvas off)."""
    _mock_modern_catalog(monkeypatch, data_dir)
    db.init_db()

    with TestClient(app, headers=_headers()) as client:
        # 1. Factory defaults exposed by /api/v1/settings
        pd = client.get("/api/v1/settings").raise_for_status().json()["data"]["profile_defaults"]
        assert pd["hardware_mode"] == "random_auto"
        assert pd["local_fonts"] == "restricted"
        assert pd["chromium_audio_noise"] is True
        assert pd["chromium_canvas_noise"] is False

        # 2. Bare POST /api/v1/profiles gets distinct coherent same-OS hardware, restricted fonts, audio noise
        p1 = client.post("/api/v1/profiles", json={"name": "DefaultIso-1"}).raise_for_status().json()["data"]
        p2 = client.post("/api/v1/profiles", json={"name": "DefaultIso-2"}).raise_for_status().json()["data"]
        expected_os = host_platform.family if host_platform.family in ("macos", "windows", "linux") else "windows"

        for p in (p1, p2):
            assert p["chromium_platform"].startswith(f"{expected_os}:")
            assert p["chromium_screen"]
            assert p["browser_window_size"]
            assert p["chromium_hardware_concurrency"] > 0
            assert p["chromium_device_memory"] > 0
            assert p["local_fonts"] == "restricted"
            assert p["chromium_audio_noise"] is True
            assert p["chromium_canvas_noise"] is False
            assert p["chromium_user_agent"] == ""  # same-OS keeps native reduced UA
            assert cp.compatibility_error(
                p["chromium_platform"],
                p["chromium_webgl"],
                hardware_concurrency=p["chromium_hardware_concurrency"],
                user_agent=p["chromium_user_agent"],
            ) == ""
        assert cp.hardware_signature(p1) != cp.hardware_signature(p2)

        # 3. Caller explicit opt-out still works
        explicit = client.post(
            "/api/v1/profiles",
            json={"name": "ExplicitOptOut", "local_fonts": "standard", "chromium_audio_noise": False},
        ).raise_for_status().json()["data"]
        assert explicit["local_fonts"] == "standard"
        assert explicit["chromium_audio_noise"] is False

        # 4. Personal Browser remains 100% pure native (no spoofed hardware, standard fonts, no noise)
        personal = default_browser.ensure_default_browser(create_if_missing=True)
        assert personal is not None
        assert personal["id"] == default_browser.DEFAULT_BROWSER_ID
        assert personal["chromium_platform"] == ""
        assert personal["chromium_webgl"] == ""
        assert personal["local_fonts"] == "standard"
        assert personal["chromium_audio_noise"] is False
        assert personal["chromium_canvas_noise"] is False


def test_issue95_explicit_cross_os_ua_aligns_random_hardware_instead_of_422(data_dir: Path, monkeypatch):
    """Explicit Windows UA on a macOS host aligns random_auto hardware to Windows instead of 422."""
    _mock_modern_catalog(monkeypatch, data_dir)
    db.init_db()
    win_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"

    with TestClient(app, headers=_headers()) as client:
        p = client.post(
            "/api/v1/profiles",
            json={"name": "ExplicitWinUA", "chromium_user_agent": win_ua},
        ).raise_for_status().json()["data"]
        assert p["chromium_platform"].startswith("windows:")
        assert p["chromium_user_agent"] == win_ua

        # Custom UA containing the word "Window" must NOT be misclassified as Windows OS
        assert cp.infer_os_family('Moltskin-QA/1.0 (Window "A"; argv boundary)') == ""


def test_issue96_duplicate_preserves_locale_auto_and_supports_randomize_hardware(data_dir: Path, monkeypatch):
    """Issue #96: duplicate preserves locale_auto=0 and optionally draws fresh distinct hardware."""
    _mock_modern_catalog(monkeypatch, data_dir)
    db.init_db()

    with TestClient(app, headers=_headers()) as client:
        px_us = client.post(
            "/api/v1/proxies",
            json={"name": "US-Node", "protocol": "http", "host": "198.51.100.1", "port": 8080},
        ).raise_for_status().json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE proxies SET country='US', timezone='America/New_York' WHERE id=?", (px_us,))

        src = client.post(
            "/api/v1/profiles",
            json={
                "name": "JP-Manual-Src",
                "browser_language": "ja-JP",
                "browser_timezone": "Asia/Tokyo",
                "local_fonts": "restricted",
                "geolocation": "blocked",
                "webrtc_policy": "disabled",
                "chromium_audio_noise": True,
                "chromium_canvas_noise": False,
            },
        ).raise_for_status().json()["data"]
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (src["id"],)).fetchone()["locale_auto"]) == 0

        # 1. Default duplicate preserves locale_auto=0 and manual locale even when rebound to US proxy!
        dup_exact = client.post(f"/api/v1/profiles/{src['id']}/duplicate").raise_for_status().json()["data"]
        assert dup_exact["browser_language"] == "ja-JP"
        assert dup_exact["browser_timezone"] == "Asia/Tokyo"
        assert cp.hardware_signature(dup_exact) == cp.hardware_signature(src)
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (dup_exact["id"],)).fetchone()["locale_auto"]) == 0

        rebound = client.patch(f"/api/v1/profiles/{dup_exact['id']}", json={"proxy_id": px_us}).raise_for_status().json()["data"]
        assert rebound["browser_language"] == "ja-JP"
        assert rebound["browser_timezone"] == "Asia/Tokyo"

        # 2. Duplicate with randomize_hardware=True draws fresh hardware while preserving locale_auto=0 & policies
        dup_fresh = client.post(
            f"/api/v1/profiles/{src['id']}/duplicate",
            json={"randomize_hardware": True},
        ).raise_for_status().json()["data"]
        assert cp.hardware_signature(dup_fresh) != cp.hardware_signature(src)
        assert dup_fresh["browser_language"] == "ja-JP"
        assert dup_fresh["browser_timezone"] == "Asia/Tokyo"
        assert dup_fresh["local_fonts"] == "restricted"
        assert dup_fresh["geolocation"] == "blocked"
        assert dup_fresh["webrtc_policy"] == "disabled"
        assert dup_fresh["chromium_audio_noise"] is True
        assert dup_fresh["chromium_canvas_noise"] is False
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (dup_fresh["id"],)).fetchone()["locale_auto"]) == 0


def test_issue97_randomize_chromium_excludes_existing_and_preserves_manual_locale_and_policies(data_dir: Path, monkeypatch):
    """Issue #97: randomize-chromium excludes existing hardware and keeps manual locale/geolocation/webrtc."""
    _mock_modern_catalog(monkeypatch, data_dir)
    db.init_db()

    with TestClient(app, headers=_headers()) as client:
        # Exhaust 3 of 4 Linux hardware presets in DB so only 1 remains unused
        linux_cands = [c for c, _ in cp.enumerate_hardware_candidates("linux")]
        assert len(linux_cands) == 4
        for idx, cand in enumerate(linux_cands[:3]):
            client.post(
                "/api/v1/profiles",
                json={
                    "name": f"Linux-Taken-{idx}",
                    "chromium_platform": cand["chromium_platform"],
                    "chromium_webgl": cand["chromium_webgl"],
                    "chromium_hardware_concurrency": cand["chromium_hardware_concurrency"],
                    "chromium_device_memory": cand["chromium_device_memory"],
                    "chromium_screen": cand["chromium_screen"],
                    "browser_window_size": cand["browser_window_size"],
                },
            ).raise_for_status()
        remaining_sig = linux_cands[3]["hardware_signature"]

        # Create a target profile with manual ja-JP locale and explicit blocked/disabled policies
        target = client.post(
            "/api/v1/profiles",
            json={
                "name": "Manual-Policy-Target",
                "browser_language": "ja-JP",
                "browser_timezone": "Asia/Tokyo",
                "geolocation": "blocked",
                "webrtc_policy": "disabled",
            },
        ).raise_for_status().json()["data"]

        # Re-randomize targeting linux: MUST pick the exact remaining unused Linux hardware signature
        # AND MUST NOT clobber manual ja-JP/Asia/Tokyo, locale_auto=0, geolocation=blocked, or webrtc=disabled!
        rerolled = client.post(
            f"/api/v1/profiles/{target['id']}/randomize-chromium",
            json={"os_family": "linux"},
        ).raise_for_status().json()["data"]
        assert cp.hardware_signature(rerolled) == remaining_sig
        assert rerolled["browser_language"] == "ja-JP"
        assert rerolled["browser_timezone"] == "Asia/Tokyo"
        assert rerolled["geolocation"] == "blocked"
        assert rerolled["webrtc_policy"] == "disabled"
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (target["id"],)).fetchone()["locale_auto"]) == 0

        # Also test custom geolocation coordinates are preserved
        custom_geo = client.post(
            "/api/v1/profiles",
            json={
                "name": "Custom-Geo-Target",
                "geolocation": "custom",
                "geolocation_latitude": 35.6895,
                "geolocation_longitude": 139.6917,
                "geolocation_accuracy": 25.0,
            },
        ).raise_for_status().json()["data"]
        rerolled_geo = client.post(
            f"/api/v1/profiles/{custom_geo['id']}/randomize-chromium",
            json={"os_family": "macos"},
        ).raise_for_status().json()["data"]
        assert rerolled_geo["geolocation"] == "custom"
        assert rerolled_geo["geolocation_latitude"] == 35.6895
        assert rerolled_geo["geolocation_longitude"] == 139.6917


def test_issue98_create_profile_never_promotes_locale_auto_in_system_or_fixed_mode(data_dir: Path, monkeypatch):
    """Issue #98: binding a proxy in system or fixed language_mode must keep locale_auto=0."""
    _mock_modern_catalog(monkeypatch, data_dir)
    db.init_db()

    with TestClient(app, headers=_headers()) as client:
        px_us = client.post(
            "/api/v1/proxies",
            json={"name": "US-Px", "protocol": "http", "host": "198.51.100.11", "port": 8080},
        ).raise_for_status().json()["data"]["id"]
        px_jp = client.post(
            "/api/v1/proxies",
            json={"name": "JP-Px", "protocol": "http", "host": "198.51.100.12", "port": 8080},
        ).raise_for_status().json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE proxies SET country='US', timezone='America/New_York' WHERE id=?", (px_us,))
            conn.execute("UPDATE proxies SET country='JP', timezone='Asia/Tokyo' WHERE id=?", (px_jp,))

        # 1. language_mode == "system" + bound US proxy -> locale_auto MUST stay 0, lang/tz empty
        client.put("/api/v1/settings", json={"profile_defaults": {"language_mode": "system"}}).raise_for_status()
        p_sys = client.post("/api/v1/profiles", json={"name": "SysMode", "proxy_id": px_us}).raise_for_status().json()["data"]
        assert p_sys["browser_language"] == ""
        assert p_sys["browser_timezone"] == ""
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (p_sys["id"],)).fetchone()["locale_auto"]) == 0

        # 2. language_mode == "fixed" (en-US) + bound US proxy (matching en-US!) -> locale_auto MUST stay 0
        # so rebinding to JP proxy later NEVER overwrites fixed en-US to ja-JP!
        client.put(
            "/api/v1/settings",
            json={"profile_defaults": {"language_mode": "fixed", "browser_language": "en-US", "browser_timezone": ""}},
        ).raise_for_status()
        p_fix = client.post("/api/v1/profiles", json={"name": "FixedMode", "proxy_id": px_us}).raise_for_status().json()["data"]
        assert p_fix["browser_language"] == "en-US"
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (p_fix["id"],)).fetchone()["locale_auto"]) == 0
        p_fix_rebound = client.patch(f"/api/v1/profiles/{p_fix['id']}", json={"proxy_id": px_jp}).raise_for_status().json()["data"]
        assert p_fix_rebound["browser_language"] == "en-US"

        # 3. language_mode == "auto_ip" + manual browser_language="en-US" matching US proxy -> locale_auto MUST stay 0
        client.put("/api/v1/settings", json={"profile_defaults": {"language_mode": "auto_ip"}}).raise_for_status()
        p_man = client.post(
            "/api/v1/profiles",
            json={"name": "ManualEnUS", "proxy_id": px_us, "browser_language": "en-US"},
        ).raise_for_status().json()["data"]
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (p_man["id"],)).fetchone()["locale_auto"]) == 0

        # 4. language_mode == "auto_ip" + NO manual locale + bound US proxy -> locale_auto == 1 & follows JP rebind
        p_auto = client.post("/api/v1/profiles", json={"name": "AutoIP", "proxy_id": px_us}).raise_for_status().json()["data"]
        assert p_auto["browser_language"] == "en-US"
        assert p_auto["browser_timezone"] == "America/New_York"
        with db.session() as conn:
            assert int(conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (p_auto["id"],)).fetchone()["locale_auto"]) == 1
        p_auto_jp = client.patch(f"/api/v1/profiles/{p_auto['id']}", json={"proxy_id": px_jp}).raise_for_status().json()["data"]
        assert p_auto_jp["browser_language"] == "ja-JP"
        assert p_auto_jp["browser_timezone"] == "Asia/Tokyo"


def test_issue100_macos_pure_hardware_tuple_pool_and_preview_reservation_and_call_sites(data_dir: Path, monkeypatch, tmp_path: Path):
    """Issue #100: macOS pure hardware tuples exceed 1,500, previews reserve signatures, and all preset entrypoints exclude existing."""
    _mock_modern_catalog(monkeypatch, data_dir)
    db.init_db()

    # 1. Pure macOS hardware tuples (excluding OS minor version) must exceed 1,500 and have 0 collisions on 567 draws
    cands = cp.enumerate_hardware_candidates("macos")
    pure_tuples = {cp.hardware_tuple_signature(c["hardware_signature"]) for c, _ in cands}
    assert len(pure_tuples) >= 1500
    used: Counter[str] = Counter()
    drawn_tuples: list[str] = []
    for i in range(567):
        preset = cp.generate_chromium_preset("macos", seed=20261000 + i, exclude_signatures=used)
        sig = preset["hardware_signature"]
        used[sig] += 1
        drawn_tuples.append(cp.hardware_tuple_signature(sig))
    assert len(set(drawn_tuples)) == 567

    # 2. Concurrent /api/v1/profile-preset-preview drafts reserve hardware signatures so 4 Linux previews never collide
    with TestClient(app, headers=_headers()) as client:
        draft_sigs: list[str] = []
        for _ in range(4):
            did = str(uuid4())
            resp = client.post("/api/v1/profile-preset-preview", json={"draft_id": did, "os": "linux"})
            assert resp.status_code == 200, resp.text
            draft_sigs.append(resp.json()["data"]["preset"]["hardware_signature"])
        assert len(set(draft_sigs)) == 4

    # 3. Standalone sibling exclusion prevents colliding profiles under the same parent directory
    root = tmp_path / "standalone_profiles"
    root.mkdir()
    standalone_sigs: list[str] = []
    for idx in range(4):
        pdir = root / f"linux_{idx}"
        pdir.mkdir()
        fp = standalone._load_or_create_fingerprint(
            pdir,
            os_family="linux",
            chromium_version="159.0.8154.59",
            seed=None,
            language="",
            timezone="",
            window_size="",
        )
        standalone_sigs.append(cp.hardware_signature(fp))
    assert len(set(standalone_sigs)) == 4

    # 4. Internal entrypoints (ai_web_ops, ecommerce store_ops, bitbrowser_compat, db starter bundle) pass exclude_signatures
    with db.session():
        linux_cands = [c for c, _ in cp.enumerate_hardware_candidates("linux")]
        # Seed 3 of 4 Linux hardware combos directly and verify _build_starter_fingerprint_bundle + ai_web_ops avoid them
        monkeypatch.setattr(cp, "resolve_os_family", lambda _os="auto": "linux")
        used_map = {c["hardware_signature"]: 1 for c in linux_cands[:3]}
        fp_starter = db._build_starter_fingerprint_bundle("social", ver_hint="159.0.8154.59", exclude_signatures=dict(used_map))
        assert cp.hardware_signature(fp_starter) == linux_cands[3]["hardware_signature"]

    # Verify helper modules actually wire load_existing_hardware_signatures
    for mod in (ai_web_ops, store_ops, ai_accounts_store, bitbrowser_compat, workspace_defaults):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "load_existing_hardware_signatures" in src, f"{mod.__name__} missing load_existing_hardware_signatures"
