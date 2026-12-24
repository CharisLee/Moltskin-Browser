"""Tests for Issue #11 (items 1 & 2): global new-profile preference template & IP auto-language."""

from __future__ import annotations

import json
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
            saved_direct_cache = dict(proxy_checker._direct_cache)
            proxy_checker._direct_cache.clear()
            proxy_checker._direct_cache["test|direct"] = (
                time.monotonic(),
                {"ok": True, "exit_ip": "198.51.100.99", "country": "US", "timezone": "America/Los_Angeles"},
            )
        try:
            p_us = client.post("/api/v1/profiles", json={"name": "Direct-US"}, headers=hdr).json()["data"]
            assert p_us["browser_language"] == "en-US"
            assert p_us["browser_timezone"] == "America/Los_Angeles"
            with proxy_checker._direct_cache_lock:
                proxy_checker._direct_cache.clear()
            assert profile_defaults.resolve_ip_locale(allow_cached_direct_ip=True) == ("", "")
        finally:
            with proxy_checker._direct_cache_lock:
                proxy_checker._direct_cache.clear()
                proxy_checker._direct_cache.update(saved_direct_cache)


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


def test_direct_ip_cache_max_age_and_check_and_save_exclude_and_no_fail_overwrite(data_dir: Path, monkeypatch):
    """Issue #14 regressions: short launch cache TTL, exclude_profile_id prevents mid-launch race, save_on_failure=False preserves unchecked proxy."""
    db.init_db()
    hdr = {"Authorization": f"Bearer {security.get_token()}"}

    # 1. Direct IP cache respects custom max_age (e.g. 15s on launch vs 90s default)
    with proxy_checker._direct_cache_lock:
        saved_direct_cache = dict(proxy_checker._direct_cache)
        proxy_checker._direct_cache.clear()
        proxy_checker._direct_cache["ipinfo|age_test"] = (
            time.monotonic() - 30.0,
            {"status": "ok", "exit_ip": "198.51.100.44", "country": "JP", "timezone": "Asia/Tokyo"},
        )
    try:
        assert proxy_checker.cached_direct_ip() is not None
        assert proxy_checker.cached_direct_ip(max_age=15.0) is None
    finally:
        with proxy_checker._direct_cache_lock:
            proxy_checker._direct_cache.clear()
            proxy_checker._direct_cache.update(saved_direct_cache)

    with TestClient(app) as client:
        px_id = client.post(
            "/api/v1/proxies",
            json={"name": "Unchecked-SG", "protocol": "http", "host": "198.51.100.33", "port": 8080},
            headers=hdr,
        ).json()["data"]["id"]
        with db.session() as conn:
            px = dict(conn.execute("SELECT * FROM proxies WHERE id=?", (px_id,)).fetchone())
        p1 = client.post("/api/v1/profiles", json={"name": "P1-Launching", "proxy_id": px["id"]}, headers=hdr).json()["data"]
        p2 = client.post("/api/v1/profiles", json={"name": "P2-Sibling", "proxy_id": px["id"]}, headers=hdr).json()["data"]

        # 2. Failed best-effort probe with save_on_failure=False leaves proxy status untouched
        monkeypatch.setattr(
            proxy_checker,
            "check_proxy",
            lambda *_a, **_kw: {"status": "failed", "exit_ip": None, "country": None, "timezone": None, "locale": None, "latitude": None, "longitude": None, "latency_ms": None, "error": "timeout"},
        )
        res_fail = proxy_checker.check_and_save(px, exclude_profile_id=p1["id"], save_on_failure=False)
        assert res_fail["status"] == "failed"
        with db.session() as conn:
            st = conn.execute("SELECT status FROM proxies WHERE id=?", (px["id"],)).fetchone()["status"]
        assert st == "unchecked"

        # 3. Successful probe with country-only (timezone=None) fills timezone via country fallback,
        #    updates sibling p2, and leaves launching profile p1 untouched (no mid-launch PROFILE_CHANGED).
        monkeypatch.setattr(
            proxy_checker,
            "check_proxy",
            lambda *_a, **_kw: {"status": "ok", "exit_ip": "203.0.113.88", "country": "SG", "timezone": None, "locale": "en-GB", "latitude": 1.35, "longitude": 103.8, "latency_ms": 42, "error": None},
        )
        res_ok = proxy_checker.check_and_save(px, exclude_profile_id=p1["id"], save_on_failure=False)
        assert res_ok["timezone"] == "Asia/Singapore"
        p1_after = client.get(f"/api/v1/profiles/{p1['id']}", headers=hdr).json()["data"]
        p2_after = client.get(f"/api/v1/profiles/{p2['id']}", headers=hdr).json()["data"]
        assert p1_after["browser_language"] == ""
        assert p1_after["browser_timezone"] == ""
        assert p2_after["browser_language"] == "en-GB"
        assert p2_after["browser_timezone"] == "Asia/Singapore"

        # 4. align-proxy endpoint also falls back to country timezone when probe omits timezone
        aligned = client.post(f"/api/v1/profiles/{p1['id']}/align-proxy", headers=hdr)
        assert aligned.status_code == 200, aligned.text
        assert aligned.json()["data"]["browser_timezone"] == "Asia/Singapore"
        assert aligned.json()["data"]["browser_language"] == "en-GB"


def test_launcher_partial_manual_locale_and_unchecked_proxy_launch(data_dir: Path, monkeypatch):
    """Issue #14 regressions:
    1) Unchecked proxy launch probes geo without triggering 409 PROFILE_CHANGED.
    2) Partial manual language + empty auto timezone still resolves timezone from exit IP.
    """
    from moltskin.services.core import chromium, launcher

    db.init_db()
    hdr = {"Authorization": f"Bearer {security.get_token()}"}

    captured: dict[str, str] = {}

    class _FakeProc:
        pid = 999999
        def poll(self):
            return None

    def fake_prepare_launch(*_args, **kwargs):
        captured["lang"] = kwargs.get("browser_language", "")
        return ["/bin/true"], "159.0.8154.59"

    def fake_launch_env(tz: str):
        captured["tz"] = tz
        return {"TZ": tz} if tz else None

    with TestClient(app) as client:
        # Case 1: Unchecked proxy launch succeeds without 409 PROFILE_CHANGED
        px = client.post(
            "/api/v1/proxies",
            json={"name": "Live-Unchecked-JP", "protocol": "http", "host": "198.51.100.66", "port": 8080},
            headers=hdr,
        ).json()["data"]
        p_px = client.post("/api/v1/profiles", json={"name": "Unchecked-Proxy-Launch", "proxy_id": px["id"]}, headers=hdr).json()["data"]

        # Case 2 setup: Direct network with manual browser_language="en-GB" and empty browser_timezone=""
        p_partial = client.post(
            "/api/v1/profiles",
            json={"name": "Partial-Manual-Direct", "browser_language": "en-GB", "browser_timezone": ""},
            headers=hdr,
        ).json()["data"]
        assert p_partial["browser_language"] == "en-GB"
        assert p_partial["browser_timezone"] == ""

        monkeypatch.setattr(chromium, "prepare_launch", fake_prepare_launch)
        monkeypatch.setattr(chromium, "launch_environment", fake_launch_env)
        monkeypatch.setattr(chromium, "check_profile_version", lambda *_a, **_kw: None)
        monkeypatch.setattr(chromium, "owns_lock", lambda *_a, **_kw: True)
        monkeypatch.setattr(launcher.subprocess, "Popen", lambda *_a, **_kw: _FakeProc())
        monkeypatch.setattr(launcher, "Thread", type("_NoOpThread", (), {"__init__": lambda self, *a, **kw: None, "start": lambda self: None}))
        monkeypatch.setattr(
            proxy_checker,
            "check_proxy",
            lambda *_a, **_kw: {"status": "ok", "exit_ip": "203.0.113.10", "country": "JP", "timezone": "Asia/Tokyo", "locale": "ja-JP", "latitude": 35.68, "longitude": 139.76, "latency_ms": 35, "error": None},
        )
        # Allow live probe path inside launcher.launch() just like production
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        captured.clear()
        sess1 = launcher.launch(p_px["id"], background=True)
        assert sess1["session_id"]
        assert captured == {"lang": "ja-JP", "tz": "Asia/Tokyo"}
        with db.session() as conn:
            p_px_after = conn.execute("SELECT browser_language, browser_timezone FROM profiles WHERE id=?", (p_px["id"],)).fetchone()
        assert p_px_after["browser_language"] == "ja-JP"
        assert p_px_after["browser_timezone"] == "Asia/Tokyo"

        monkeypatch.setattr(
            proxy_checker,
            "check_direct_ip",
            lambda **_kw: {"status": "ok", "exit_ip": "23.146.40.10", "country": "US", "timezone": "America/Phoenix", "locale": "en-US"},
        )
        with proxy_checker._direct_cache_lock:
            proxy_checker._direct_cache.clear()
        captured.clear()
        sess2 = launcher.launch(p_partial["id"], background=True)
        assert sess2["session_id"]
        assert captured == {"lang": "en-GB", "tz": "America/Phoenix"}
        # DB preserves browser_timezone="" so future launches keep auto-matching IP
        with db.session() as conn:
            p_partial_after = conn.execute("SELECT browser_language, browser_timezone FROM profiles WHERE id=?", (p_partial["id"],)).fetchone()
            conn.execute("UPDATE sessions SET state='stopped' WHERE id IN (?, ?)", (sess1["session_id"], sess2["session_id"]))
            conn.execute("UPDATE profiles SET status='ready' WHERE id IN (?, ?)", (p_px["id"], p_partial["id"]))
        assert p_partial_after["browser_language"] == "en-GB"
        assert p_partial_after["browser_timezone"] == ""


def test_direct_ip_failure_caching_and_parallel_race(monkeypatch):
    """Issue #21: failed direct-IP probes are cached for cooldown, and endpoints race concurrently."""
    with proxy_checker._direct_cache_lock:
        proxy_checker._direct_cache.clear()
    monkeypatch.setattr(proxy_checker, "_system_proxy_url", lambda: None)

    # 1. Offline/failed probe is cached so back-to-back calls do NOT retry all endpoints serially.
    calls = []

    def fake_race_fail(urls, *, candidate_proxy, timeout):
        calls.append((list(urls), candidate_proxy, timeout))
        return None, None, "network unreachable"

    monkeypatch.setattr(proxy_checker, "_race_direct_probe_urls", fake_race_fail)
    first = proxy_checker.check_direct_ip(channel="ipinfo", timeout=1.5)
    second = proxy_checker.check_direct_ip(channel="ipinfo", timeout=1.5)
    assert first["status"] == "failed"
    assert second["status"] == "failed"
    assert len(calls) == 1
    assert proxy_checker.has_fresh_direct_ip_failure(channel="ipinfo") is True

    # Explicit force_refresh bypasses failure cache.
    proxy_checker.check_direct_ip(channel="ipinfo", force_refresh=True, timeout=1.5)
    assert len(calls) == 2

    # 2. Parallel race: 3 slow/failing endpoints + 1 fast endpoint returns immediately (< 0.8s).
    monkeypatch.undo()
    monkeypatch.setattr(proxy_checker, "_system_proxy_url", lambda: None)
    with proxy_checker._direct_cache_lock:
        proxy_checker._direct_cache.clear()

    class _Resp:
        def __init__(self, body: dict):
            self._body = body
            self.text = json.dumps(body)
        def raise_for_status(self):
            return None
        def json(self):
            return self._body

    class _RaceClient:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get(self, url: str):
            if "ipinfo.io" in url or "decodo" in url or "amazonaws" in url:
                time.sleep(1.2)
                raise RuntimeError("slow endpoint")
            time.sleep(0.03)
            return _Resp({"ip": "198.51.100.99", "country": "US", "timezone": "America/New_York"})

    monkeypatch.setattr(proxy_checker.httpx, "Client", _RaceClient)
    t0 = time.monotonic()
    res = proxy_checker.check_direct_ip(channel="ipinfo", force_refresh=True, timeout=1.5)
    elapsed = time.monotonic() - t0
    assert res["status"] in ("ok", "slow")
    assert res["exit_ip"] == "198.51.100.99"
    assert elapsed < 0.8, f"Expected parallel race < 0.8s, took {elapsed:.2f}s"


def test_direct_ip_probe_disabled_setting_and_stale_while_revalidate(data_dir: Path, monkeypatch):
    """Issue #21: disabling direct_ip_probe_enabled skips API/launch probing; stale cache serves non-blocking."""
    db.init_db()
    hdr = {"Authorization": f"Bearer {security.get_token()}"}

    with proxy_checker._direct_cache_lock:
        proxy_checker._direct_cache.clear()

    # 1. Stale-while-revalidate returns cached locale in 0 ms without synchronous check_direct_ip().
    warm_calls = []
    monkeypatch.setattr(proxy_checker, "warm_direct_ip_async", lambda channel="ipinfo": warm_calls.append(channel))
    monkeypatch.setattr(
        proxy_checker,
        "check_direct_ip",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("should not synchronously probe when stale cache exists")),
    )
    with proxy_checker._direct_cache_lock:
        proxy_checker._direct_cache["ipinfo|direct"] = (
            time.monotonic() - 400.0,
            {"status": "ok", "exit_ip": "198.51.100.55", "country": "JP", "timezone": "Asia/Tokyo"},
        )
    try:
        lang, tz = profile_defaults.resolve_ip_locale(
            allow_cached_direct_ip=True,
            allow_stale_direct_ip=True,
            allow_live_direct_ip=True,
            direct_cache_max_age=300.0,
        )
        assert (lang, tz) == ("ja-JP", "Asia/Tokyo")
        assert warm_calls == ["ipinfo"]
    finally:
        with proxy_checker._direct_cache_lock:
            proxy_checker._direct_cache.clear()

    # 2. Setting direct_ip_probe_enabled=False disables silent /api/v1/network/direct-ip without touching network.
    with TestClient(app) as client:
        upd = client.put("/api/v1/settings", json={"direct_ip_probe_enabled": False}, headers=hdr)
        assert upd.status_code == 200
        assert upd.json()["data"]["direct_ip_probe_enabled"] is False

        probe = client.get("/api/v1/network/direct-ip", headers=hdr)
        assert probe.status_code == 200
        pdata = probe.json()["data"]
        assert pdata["status"] == "disabled"
        assert pdata["disabled"] is True
        assert pdata["exit_ip"] is None


def test_profile_defaults_hardware_mode_random_coherent_and_preserves_fixed_recipe(data_dir: Path):
    """Issue #22: random hardware_mode draws coherent non-colliding hardware while preserving fixed recipe."""
    from moltskin._platforms import current as host_platform
    from moltskin.services.core import chromium_presets as cp

    db.init_db()
    hdr = {"Authorization": f"Bearer {security.get_token()}"}

    with TestClient(app) as client:
        # 1) Alias 'random' normalizes cleanly to 'random_auto' and clears stale fixed hardware fields
        alias_resp = client.put(
            "/api/v1/settings",
            json={
                "profile_defaults": {
                    "hardware_mode": "random",
                    "chromium_platform": "macos:15.5.0:arm64",
                    "chromium_webgl": "Apple M3|Google Inc. (Apple)|ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)",
                }
            },
            headers=hdr,
        )
        assert alias_resp.status_code == 200, alias_resp.text
        pd_alias = alias_resp.json()["data"]["profile_defaults"]
        assert pd_alias["hardware_mode"] == "random_auto"
        assert pd_alias["chromium_platform"] == ""
        assert pd_alias["chromium_webgl"] == ""

        # 2) Configure Issue #22 real recipe: random macOS hardware + fixed privacy/fonts/noise/locale/blank UA
        set_resp = client.put(
            "/api/v1/settings",
            json={
                "profile_limit": 200,
                "profile_defaults": {
                    "hardware_mode": "random_macos",
                    "language_mode": "auto_ip",
                    "browser_language": "",
                    "browser_timezone": "",
                    "chromium_user_agent": "",
                    "local_fonts": "restricted",
                    "webrtc_policy": "proxy",
                    "geolocation": "auto",
                    "chromium_canvas_noise": True,
                    "chromium_audio_noise": False,
                    "block_images": True,
                    "chromium_mute_audio": True,
                },
            },
            headers=hdr,
        )
        assert set_resp.status_code == 200, set_resp.text

        # 3) Single-create 20 profiles with bare {"name": ...}: every profile draws unique coherent macOS hardware
        # while keeping UA empty (on macOS host), locale auto-by-IP, local_fonts=restricted, canvas=True, audio=False
        single_sigs: list[str] = []
        same_os_mac = host_platform.family == "macos"
        for i in range(20):
            cr = client.post("/api/v1/profiles", json={"name": f"RandSingle-{i:02d}"}, headers=hdr)
            assert cr.status_code == 201, cr.text
            p = cr.json()["data"]
            assert p["chromium_platform"].startswith("macos:")
            assert p["chromium_webgl"].startswith("Apple M")
            assert p["chromium_screen"]
            assert p["browser_window_size"]
            assert p["chromium_hardware_concurrency"] > 0
            assert p["chromium_device_memory"] == 8
            assert cp.compatibility_error(
                p["chromium_platform"],
                p["chromium_webgl"],
                hardware_concurrency=p["chromium_hardware_concurrency"],
                user_agent=p["chromium_user_agent"],
            ) == ""
            # Fixed recipe strictly preserved
            if same_os_mac:
                assert p["chromium_user_agent"] == ""
            assert p["browser_language"] == ""
            assert p["browser_timezone"] == ""
            assert p["local_fonts"] == "restricted"
            assert p["webrtc_policy"] == "proxy"
            assert p["geolocation"] == "auto"
            assert p["chromium_canvas_noise"] is True
            assert p["chromium_audio_noise"] is False
            assert p["block_images"] is True
            assert p["chromium_mute_audio"] is True
            single_sigs.append(cp.hardware_signature(p))

        assert len(set(single_sigs)) == 20
        assert cp.count_collision_pairs(single_sigs) == 0

        # 4) Table import (even with randomize_fingerprint=False) inherits template random hardware
        # and avoids all 20 existing single-created profiles + preserves exact fixed recipe (audio_noise=False!)
        csv_text = "acc_id,name\n" + "\n".join(f"rm_{i:02d},RandImport-{i:02d}" for i in range(15)) + "\n"
        imp = client.post(
            "/api/v1/import/table/commit",
            json={"pasted_text": csv_text, "randomize_fingerprint": False},
            headers=hdr,
        )
        assert imp.status_code == 200, imp.text
        imp_data = imp.json()["data"]
        assert imp_data["created"] == 15
        assert imp_data["hardware_collision_pairs"] == 0

        import_sigs: list[str] = []
        for item in imp_data["created_profiles"]:
            p = client.get(f"/api/v1/profiles/{item['id']}", headers=hdr).raise_for_status().json()["data"]
            assert p["chromium_platform"].startswith("macos:")
            assert p["chromium_webgl"].startswith("Apple M")
            if same_os_mac:
                assert p["chromium_user_agent"] == ""
            assert p["local_fonts"] == "restricted"
            assert p["chromium_canvas_noise"] is True
            assert p["chromium_audio_noise"] is False
            assert p["webrtc_policy"] == "proxy"
            assert p["geolocation"] == "auto"
            import_sigs.append(cp.hardware_signature(p))

        assert len(set(single_sigs + import_sigs)) == 35
        assert cp.count_collision_pairs(single_sigs + import_sigs) == 0

        # 5) Cross-OS random_windows on macOS populates coherent Windows UA while preserving fixed recipe
        client.put(
            "/api/v1/settings",
            json={
                "profile_defaults": {
                    "hardware_mode": "random_windows",
                    "local_fonts": "restricted",
                    "chromium_canvas_noise": True,
                    "chromium_audio_noise": False,
                }
            },
            headers=hdr,
        ).raise_for_status()
        win_p = client.post("/api/v1/profiles", json={"name": "RandWin-01"}, headers=hdr).raise_for_status().json()["data"]
        assert win_p["chromium_platform"].startswith("windows:")
        assert win_p["local_fonts"] == "restricted"
        assert win_p["chromium_audio_noise"] is False
        if host_platform.family != "windows":
            assert "Windows NT 10.0" in win_p["chromium_user_agent"]


def test_bookmark_bar_default_enabled_and_respects_manual_hide(data_dir: Path, tmp_path: Path):
    import json
    from moltskin.services.core import chromium, local_profile_import as lpi, profile_defaults

    db.init_db()
    defs = profile_defaults.get_profile_defaults()
    assert defs["show_bookmark_bar"] is True

    # 1) Brand-new profile gets bookmark_bar.show_on_all_tabs = True
    p_new = tmp_path / "p_new"
    assert chromium.ensure_bookmark_bar_preference(p_new, enabled=True, overwrite_existing=False) is True
    prefs = json.loads((p_new / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs["bookmark_bar"]["show_on_all_tabs"] is True

    # 2) Existing profile with no bookmark_bar key gets it enabled automatically
    p_existing = tmp_path / "p_existing"
    (p_existing / "Default").mkdir(parents=True)
    (p_existing / "Default" / "Preferences").write_text('{"browser":{"window_placement":{}}}', encoding="utf-8")
    assert chromium.ensure_bookmark_bar_preference(p_existing, enabled=True, overwrite_existing=False) is True
    prefs2 = json.loads((p_existing / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs2["bookmark_bar"]["show_on_all_tabs"] is True

    # 3) Profile where user manually pressed Cmd/Ctrl+Shift+B (show_on_all_tabs=False) is NOT overwritten
    p_manual = tmp_path / "p_manual"
    (p_manual / "Default").mkdir(parents=True)
    (p_manual / "Default" / "Preferences").write_text('{"bookmark_bar":{"show_on_all_tabs":false}}', encoding="utf-8")
    assert chromium.ensure_bookmark_bar_preference(p_manual, enabled=True, overwrite_existing=False) is False
    prefs3 = json.loads((p_manual / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs3["bookmark_bar"]["show_on_all_tabs"] is False

    # 4) Importing Bookmarks via local_profile_import enables bookmark bar when Preferences exists,
    # while leaving a brand-new target clean until prepare_launch() writes Moltskin's Preferences.
    src = tmp_path / "src_bm"
    (src / "Default").mkdir(parents=True)
    (src / "Default" / "Bookmarks").write_text(
        json.dumps({"version": 1, "roots": {"bookmark_bar": {"children": [{"type": "url", "name": "eBay", "url": "https://ebay.com"}]}}}),
        encoding="utf-8",
    )
    dst = tmp_path / "dst_bm"
    (dst / "Default").mkdir(parents=True)
    (dst / "Default" / "Preferences").write_text('{"profile":{"name":"Moltskin"}}', encoding="utf-8")
    res = lpi.import_local_profile_dir(dst, str(src), parts=("bookmarks",))
    assert "bookmarks" in res["imported_parts"]
    dst_prefs = json.loads((dst / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert dst_prefs["bookmark_bar"]["show_on_all_tabs"] is True
