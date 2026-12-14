"""Tests for Issue #11 (items 1 & 2): global new-profile preference template & IP auto-language."""

from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient

from moltskin.services.core import db, geoip, profile_defaults, proxy_checker, security
from moltskin.services.core.main import app


def test_geoip_expanded_country_language_mapping():
    assert geoip.locale_for_country("US") == "en-US"
    assert geoip.locale_for_country("JP") == "ja-JP"
    assert geoip.locale_for_country("KR") == "ko-KR"
    assert geoip.locale_for_country("ES") == "es-ES"
    assert geoip.locale_for_country("BR") == "pt-BR"
    assert geoip.locale_for_country("IT") == "it-IT"
    assert geoip.locale_for_country("RU") == "ru-RU"
    assert geoip.locale_for_country("TR") == "tr-TR"
    assert geoip.locale_for_country("VN") == "vi-VN"
    assert geoip.locale_for_country("TH") == "th-TH"
    assert geoip.locale_for_country("ID") == "id-ID"
    assert geoip.locale_for_country("TW") == "zh-TW"


def test_global_profile_defaults_settings_and_new_profile_inheritance(data_dir: Path):
    db.init_db()
    master = security.get_token()
    hdr = {"Authorization": f"Bearer {master}"}

    with TestClient(app) as client:
        # 1. Default settings expose normalized profile_defaults with auto_ip mode
        s0 = client.get("/api/v1/settings", headers=hdr).json()["data"]
        assert s0["profile_defaults"]["language_mode"] == "auto_ip"
        assert s0["profile_defaults"]["startup_page"] == "default"

        # 2. Invalid startup URL or UA is rejected cleanly with 422
        bad = client.put(
            "/api/v1/settings",
            json={"profile_defaults": {"startup_urls": ["javascript:alert(1)"]}},
            headers=hdr,
        )
        assert bad.status_code == 422

        # 3. Save a full global preference template (custom startup URLs, platform, UA, fixed language, noise, mute)
        custom_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
        put_r = client.put(
            "/api/v1/settings",
            json={
                "profile_defaults": {
                    "language_mode": "fixed",
                    "browser_language": "en-US",
                    "browser_timezone": "America/New_York",
                    "startup_page": "custom",
                    "startup_urls": ["https://www.linkedin.com/", "https://x.com/"],
                    "chromium_platform": "windows:10.0.0:x86_64",
                    "chromium_user_agent": custom_ua,
                    "browser_window_size": "1440x900",
                    "chromium_screen": "1920x1080x24@1",
                    "webrtc_policy": "proxy",
                    "geolocation": "blocked",
                    "local_fonts": "restricted",
                    "block_images": True,
                    "chromium_mute_audio": True,
                    "chromium_canvas_noise": True,
                    "chromium_audio_noise": True,
                }
            },
            headers=hdr,
        )
        assert put_r.status_code == 200
        saved_pd = put_r.json()["data"]["profile_defaults"]
        assert saved_pd["browser_language"] == "en-US"
        assert saved_pd["startup_urls"] == ["https://www.linkedin.com/", "https://x.com/"]

        # 4. Creating a minimal profile inherits ALL saved global template defaults automatically
        p_r = client.post("/api/v1/profiles", json={"name": "Auto-Template-Win"}, headers=hdr)
        assert p_r.status_code == 201
        prof = p_r.json()["data"]
        assert prof["browser_language"] == "en-US"
        assert prof["browser_timezone"] == "America/New_York"
        assert prof["startup_page"] == "custom"
        assert prof["startup_urls"] == ["https://www.linkedin.com/", "https://x.com/"]
        assert prof["chromium_platform"] == "windows:10.0.0:x86_64"
        assert prof["chromium_user_agent"] == custom_ua
        assert prof["browser_window_size"] == "1440x900"
        assert prof["chromium_screen"] == "1920x1080x24@1"
        assert prof["webrtc_policy"] == "proxy"
        assert prof["geolocation"] == "blocked"
        assert prof["local_fonts"] == "restricted"
        assert prof["block_images"] is True
        assert prof["chromium_mute_audio"] is True
        assert prof["chromium_canvas_noise"] is True
        assert prof["chromium_audio_noise"] is True

        # 5. Explicit fields on creation still override global defaults
        p_ov = client.post(
            "/api/v1/profiles",
            json={"name": "Override-Win", "browser_language": "ja-JP", "startup_page": "blank", "block_images": False},
            headers=hdr,
        )
        assert p_ov.status_code == 201
        ov = p_ov.json()["data"]
        assert ov["browser_language"] == "ja-JP"
        assert ov["startup_page"] == "blank"
        assert ov["block_images"] is False


def test_auto_ip_language_resolves_proxy_country_exit_ip_and_cached_direct_ip(data_dir: Path, monkeypatch):
    db.init_db()
    master = security.get_token()
    hdr = {"Authorization": f"Bearer {master}"}

    with TestClient(app) as client:
        # Ensure auto_ip language mode
        assert client.put(
            "/api/v1/settings",
            json={"profile_defaults": {"language_mode": "auto_ip"}},
            headers=hdr,
        ).status_code == 200

        # Case A: Proxy with KR country -> auto-sets ko-KR
        px_kr = client.post(
            "/api/v1/proxies",
            json={"name": "Seoul-Res", "protocol": "http", "host": "198.51.100.10", "port": 8080},
            headers=hdr,
        ).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE proxies SET country='KR', timezone='Asia/Seoul' WHERE id=?", (px_kr,))

        p_kr = client.post("/api/v1/profiles", json={"name": "KR-Shop", "proxy_id": px_kr}, headers=hdr).json()["data"]
        assert p_kr["browser_language"] == "ko-KR"
        assert p_kr["browser_timezone"] == "Asia/Seoul"

        # Case B: Proxy with empty country but known exit_ip -> offline GeoIP resolves language & timezone
        px_jp = client.post(
            "/api/v1/proxies",
            json={"name": "Tokyo-Unchecked", "protocol": "http", "host": "198.51.100.20", "port": 8080},
            headers=hdr,
        ).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE proxies SET country='', timezone='', exit_ip='203.0.113.55' WHERE id=?", (px_jp,))

        monkeypatch.setattr(geoip, "country_and_timezone_for_ip", lambda ip: ("JP", "Asia/Tokyo") if ip == "203.0.113.55" else ("", ""))
        p_jp = client.post("/api/v1/profiles", json={"name": "JP-Shop", "proxy_id": px_jp}, headers=hdr).json()["data"]
        assert p_jp["browser_language"] == "ja-JP"
        assert p_jp["browser_timezone"] == "Asia/Tokyo"

        # Case C: Direct network (no proxy) with cached host direct IP -> auto-matches cached exit IP language
        with proxy_checker._direct_cache_lock:
            proxy_checker._direct_cache["test|direct"] = (
                time.monotonic(),
                {"ok": True, "exit_ip": "198.51.100.99", "country": "US", "timezone": "America/Los_Angeles"},
            )
        try:
            p_us = client.post("/api/v1/profiles", json={"name": "Direct-US"}, headers=hdr).json()["data"]
            assert p_us["browser_language"] == "en-US"
            assert p_us["browser_timezone"] == "America/Los_Angeles"
        finally:
            with proxy_checker._direct_cache_lock:
                proxy_checker._direct_cache.pop("test|direct", None)
            assert profile_defaults.resolve_ip_locale(allow_cached_direct_ip=True) == ("", "")


def test_direct_ip_cache_accepts_status_ok_and_country_timezone_fallback(data_dir: Path):
    """Issue #14 regression: real check_direct_ip() stores status='ok' (no 'ok' key) and country->TZ fallback."""
    assert geoip.timezone_for_country("SG") == "Asia/Singapore"
    assert geoip.timezone_for_country("JP") == "Asia/Tokyo"
    assert geoip.timezone_for_country("DE") == "Europe/Berlin"

    # Country-only proxy geo (timezone empty) must still derive the country's timezone, never random NY/London.
    assert profile_defaults.resolve_ip_locale(proxy_country="SG", proxy_timezone="", allow_cached_direct_ip=False) == (
        "en-GB",
        "Asia/Singapore",
    )

    # Real proxy_checker._enrich_with_local_geo() records status='ok' without an 'ok' boolean key.
    with proxy_checker._direct_cache_lock:
        proxy_checker._direct_cache["ipinfo|direct_real"] = (
            time.monotonic(),
            {"status": "ok", "exit_ip": "198.51.100.88", "country": "SG", "timezone": "Asia/Singapore"},
        )
    try:
        cached = proxy_checker.cached_direct_ip()
        assert cached is not None
        assert cached["country"] == "SG"
        assert profile_defaults.resolve_ip_locale(allow_cached_direct_ip=True) == ("en-GB", "Asia/Singapore")
    finally:
        with proxy_checker._direct_cache_lock:
            proxy_checker._direct_cache.pop("ipinfo|direct_real", None)


def test_preset_draft_plus_proxy_never_locks_random_locale(data_dir: Path):
    """Issue #14 regression: previewing a preset draft before picking a proxy must still auto-align to the proxy IP."""
    db.init_db()
    hdr = {"Authorization": f"Bearer {security.get_token()}"}
    with TestClient(app) as client:
        draft_id = "11111111-1111-4111-8111-111111111111"
        prev = client.post(
            "/api/v1/profile-preset-preview",
            json={"draft_id": draft_id, "os": "macos"},
            headers=hdr,
        )
        assert prev.status_code == 200, prev.text
        preset = prev.json()["data"]["preset"]
        assert preset["browser_language"] == ""
        assert preset["browser_timezone"] == ""

        px_sg = client.post(
            "/api/v1/proxies",
            json={"name": "SG-Node", "protocol": "http", "host": "198.51.100.77", "port": 8080},
            headers=hdr,
        ).json()["data"]["id"]
        with db.session() as conn:
            conn.execute("UPDATE proxies SET country='SG', timezone='Asia/Singapore' WHERE id=?", (px_sg,))

        created = client.post(
            "/api/v1/profiles",
            json={
                "name": "SG-From-Draft",
                "proxy_id": px_sg,
                "preset_draft_id": draft_id,
                "preset_selection_id": preset["preset_selection_id"],
            },
            headers=hdr,
        )
        assert created.status_code == 201, created.text
        prof = created.json()["data"]
        assert prof["browser_language"] == "en-GB"
        assert prof["browser_timezone"] == "Asia/Singapore"
        with db.session() as conn:
            row = conn.execute("SELECT locale_auto FROM profiles WHERE id=?", (prof["id"],)).fetchone()
        assert int(row["locale_auto"]) == 1
