"""Tests for external Widevine CDM discovery, shared cache sync, settings API, and native launch."""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from moltskin._chromium import native
from moltskin.services.core import chromium, config, db, main, widevine
from moltskin.services.core.security import get_token


def _make_fake_cdm_dir(
    base: Path,
    *,
    version: str = "4.10.3112.0",
    subdir: str | None = None,
    lib_name: str | None = None,
    include_other_arch: bool = False,
    include_sig: bool = True,
    content: bytes = b"fake-widevine-binary",
) -> Path:
    target = widevine.host_cdm_target()
    assert target is not None
    eff_subdir = subdir or target[0]
    eff_lib = lib_name or target[1]
    base.mkdir(parents=True, exist_ok=True)
    manifest = {
        "manifest_version": 2,
        "name": "WidevineCdm",
        "version": version,
        "x-cdm-module-versions": "4",
        "x-cdm-interface-versions": "10",
        "x-cdm-host-versions": "10,11",
        "x-cdm-codecs": "vp8,vp09,avc1,av01",
    }
    (base / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (base / "LICENSE").write_text("Widevine License", encoding="utf-8")
    arch_dir = base / "_platform_specific" / eff_subdir
    arch_dir.mkdir(parents=True, exist_ok=True)
    (arch_dir / eff_lib).write_bytes(content)
    if include_sig:
        (arch_dir / f"{eff_lib}.sig").write_bytes(b"fake-sig")
    if include_other_arch:
        other = "mac_x64" if eff_subdir == "mac_arm64" else "win_x86"
        other_dir = base / "_platform_specific" / other
        other_dir.mkdir(parents=True, exist_ok=True)
        (other_dir / eff_lib).write_bytes(b"unused-arch-binary")
    return base


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "moltskin.db")
    monkeypatch.setattr(config, "PROFILES_DIR", tmp_path / "profiles")
    monkeypatch.setattr(config, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "SELFTEST_DIR", tmp_path / "selftest")
    monkeypatch.setattr(config, "TOKEN_PATH", tmp_path / "api.token")
    monkeypatch.delenv("MOLTSKIN_WIDEVINE_CDM_PATH", raising=False)
    db.init_db()
    token = get_token()
    client = TestClient(main.app, headers={"Authorization": f"Bearer {token}"})
    return client


def test_validate_cdm_dir_direct_versioned_and_invalid(tmp_path):
    # Direct directory
    direct = _make_fake_cdm_dir(tmp_path / "direct", version="4.10.3112.0")
    info = widevine.validate_cdm_dir(direct)
    assert info is not None
    assert info.version == "4.10.3112.0"
    assert info.library_path.is_file()

    # Versioned parent directory picks highest semver
    parent = tmp_path / "parent"
    _make_fake_cdm_dir(parent / "4.10.2710.0", version="4.10.2710.0")
    _make_fake_cdm_dir(parent / "4.10.3112.0", version="4.10.3112.0")
    picked = widevine.validate_cdm_dir(parent)
    assert picked is not None
    assert picked.version == "4.10.3112.0"

    # Missing manifest or empty binary rejected
    bad_empty = _make_fake_cdm_dir(tmp_path / "empty_bin", content=b"")
    assert widevine.validate_cdm_dir(bad_empty) is None

    bad_manifest = tmp_path / "no_manifest"
    bad_manifest.mkdir()
    assert widevine.validate_cdm_dir(bad_manifest) is None

    # Wrong architecture rejected
    wrong_arch = _make_fake_cdm_dir(tmp_path / "wrong_arch", subdir="nonexistent_arch")
    assert widevine.validate_cdm_dir(wrong_arch) is None


def test_sync_shared_cache_copies_only_host_arch_and_falls_back_to_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("MOLTSKIN_WIDEVINE_CDM_PATH", raising=False)
    src = _make_fake_cdm_dir(tmp_path / "chrome_cdm", version="4.10.3112.0", include_other_arch=True)
    info = widevine.validate_cdm_dir(src, source="Google Chrome")
    assert info is not None

    cache_root = tmp_path / "data_widevine"
    cached = widevine.sync_shared_cache(info, cache_root=cache_root)
    assert cached == (cache_root / "4.10.3112.0").resolve()
    assert (cached / "manifest.json").is_file()
    assert (cached / "LICENSE").is_file()
    assert (cached / "_platform_specific" / info.platform_subdir / info.library_name).is_file()
    assert (cached / "_platform_specific" / info.platform_subdir / f"{info.library_name}.sig").is_file()
    # Unused arch directory was NOT copied
    subdirs = [p.name for p in (cached / "_platform_specific").iterdir() if p.is_dir()]
    assert subdirs == [info.platform_subdir]

    # Second sync is an idempotent fast-path (no rewrite)
    mtime_before = (cached / "_platform_specific" / info.platform_subdir / info.library_name).stat().st_mtime_ns
    cached2 = widevine.sync_shared_cache(info, cache_root=cache_root)
    assert cached2 == cached
    assert (cached / "_platform_specific" / info.platform_subdir / info.library_name).stat().st_mtime_ns == mtime_before

    # If system browser is later absent, auto mode reuses the existing shared cache
    monkeypatch.setattr(widevine, "discover_system_cdm", lambda **kw: None)
    resolved, cached_info, reason = widevine.resolve_cdm_dir(mode="auto", cache_root=cache_root)
    assert reason == ""
    assert resolved == cached
    assert cached_info is not None and cached_info.source == "cached"


def test_prepare_launch_widevine_flag_and_capability_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.delenv("MOLTSKIN_WIDEVINE_CDM_PATH", raising=False)
    fake_cdm = _make_fake_cdm_dir(tmp_path / "sys_chrome_cdm", version="4.10.3112.0")
    fake_info = widevine.validate_cdm_dir(fake_cdm, source="Google Chrome")
    monkeypatch.setattr(widevine, "discover_system_cdm", lambda **kw: fake_info)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _p: False)

    fake_bin = tmp_path / "Chromium"
    fake_bin.write_text("", encoding="utf-8")
    base_caps = frozenset({
        native.CAPABILITY,
        native.WEBDRIVER_CAPABILITY,
        native.BRAND_CAPABILITY,
        native.WIDEVINE_CDM_PATH_CAPABILITY,
    })
    monkeypatch.setattr(chromium, "resolve_build", lambda _v="": (fake_bin, "159.0.8154.59", base_caps))

    profile_dir = tmp_path / "pf_1"
    profile_dir.mkdir()

    # Auto mode appends --moltskin-widevine-cdm-path pointing to DATA_DIR/widevine/<ver>
    args_auto, _ = chromium.prepare_launch(profile_dir, "standard", True, widevine_cdm_mode="auto")
    wv_args = [a for a in args_auto if a.startswith("--moltskin-widevine-cdm-path=")]
    assert len(wv_args) == 1
    assert str((tmp_path / "widevine" / "4.10.3112.0").resolve()) in wv_args[0]

    # Off mode omits the switch
    args_off, _ = chromium.prepare_launch(profile_dir, "standard", True, widevine_cdm_mode="off")
    assert not any(a.startswith("--moltskin-widevine-cdm-path=") for a in args_off)

    # Env override MOLTSKIN_WIDEVINE_CDM_PATH=off disables even in auto mode
    monkeypatch.setenv("MOLTSKIN_WIDEVINE_CDM_PATH", "off")
    args_env_off, _ = chromium.prepare_launch(profile_dir, "standard", True, widevine_cdm_mode="auto")
    assert not any(a.startswith("--moltskin-widevine-cdm-path=") for a in args_env_off)
    monkeypatch.delenv("MOLTSKIN_WIDEVINE_CDM_PATH", raising=False)

    # Older 38/38 kernel without capability omits the switch cleanly
    old_caps = base_caps - {native.WIDEVINE_CDM_PATH_CAPABILITY}
    monkeypatch.setattr(chromium, "resolve_build", lambda _v="": (fake_bin, "159.0.8154.59", old_caps))
    args_old, _ = chromium.prepare_launch(profile_dir, "standard", True, widevine_cdm_mode="auto")
    assert not any(a.startswith("--moltskin-widevine-cdm-path=") for a in args_old)


def test_settings_api_widevine_roundtrip_and_validation(api, tmp_path, monkeypatch):
    custom_dir = _make_fake_cdm_dir(tmp_path / "custom_wv", version="4.10.3112.0")
    fake_bin = tmp_path / "Chromium"
    fake_bin.write_text("", encoding="utf-8")
    caps = frozenset({native.CAPABILITY, native.WIDEVINE_CDM_PATH_CAPABILITY})
    monkeypatch.setattr(chromium, "resolve_build", lambda _v="": (fake_bin, "159.0.8154.59", caps))
    monkeypatch.setattr(widevine, "discover_system_cdm", lambda **kw: None)

    res = api.get("/api/v1/settings")
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["widevine_cdm_mode"] == "auto"
    assert data["widevine_status"]["kernel_supported"] is True
    assert data["widevine_status"]["ready"] is False
    assert data["widevine_status"]["reason"] == "not_found"

    # Invalid mode rejected
    bad_mode = api.put("/api/v1/settings", json={"widevine_cdm_mode": "invalid"})
    assert bad_mode.status_code == 422

    # Invalid custom path rejected
    bad_path = api.put(
        "/api/v1/settings",
        json={"widevine_cdm_mode": "custom", "widevine_cdm_path": str(tmp_path / "missing")},
    )
    assert bad_path.status_code == 422
    assert bad_path.json()["error"]["code"] == "INVALID_WIDEVINE_PATH"

    # Valid custom path accepted & reports ready
    ok = api.put(
        "/api/v1/settings",
        json={"widevine_cdm_mode": "custom", "widevine_cdm_path": str(custom_dir)},
    )
    assert ok.status_code == 200
    st = ok.json()["data"]["widevine_status"]
    assert st["mode"] == "custom"
    assert st["ready"] is True
    assert st["version"] == "4.10.3112.0"

    # Off mode accepted & reports disabled
    off = api.put("/api/v1/settings", json={"widevine_cdm_mode": "off"})
    assert off.status_code == 200
    assert off.json()["data"]["widevine_status"]["reason"] == "disabled"
    assert off.json()["data"]["widevine_status"]["env_override"] is False


def test_discover_system_cdm_prefers_stable_chrome_over_canary_and_beta(tmp_path, monkeypatch):
    stable = _make_fake_cdm_dir(tmp_path / "chrome_stable", version="4.10.3112.0")
    beta = _make_fake_cdm_dir(tmp_path / "chrome_beta", version="4.10.3180.0")
    canary = _make_fake_cdm_dir(tmp_path / "chrome_canary", version="4.10.3200.0")
    edge = _make_fake_cdm_dir(tmp_path / "edge_stable", version="4.10.3150.0")

    monkeypatch.setattr(
        widevine,
        "system_cdm_candidates",
        lambda **_kw: [
            ("Google Chrome Canary", canary),
            ("Google Chrome Beta", beta),
            ("Microsoft Edge", edge),
            ("Google Chrome", stable),
        ],
    )
    picked = widevine.discover_system_cdm()
    assert picked is not None
    assert picked.source == "Google Chrome"
    assert picked.version == "4.10.3112.0"

    # When only Canary is installed, it still works as a fallback
    monkeypatch.setattr(widevine, "system_cdm_candidates", lambda **_kw: [("Google Chrome Canary", canary)])
    fallback = widevine.discover_system_cdm()
    assert fallback is not None
    assert fallback.source == "Google Chrome Canary"
    assert fallback.version == "4.10.3200.0"


def test_widevine_status_exposes_env_override_consistent_with_launch(tmp_path, monkeypatch):
    env_dir = _make_fake_cdm_dir(tmp_path / "env_wv", version="4.10.3112.0")
    caps = frozenset({native.CAPABILITY, native.WIDEVINE_CDM_PATH_CAPABILITY})

    # Env path active while Settings mode is "off": status must match launch (ready + env_override)
    monkeypatch.setenv("MOLTSKIN_WIDEVINE_CDM_PATH", str(env_dir))
    st_active = widevine.get_status(mode="off", capabilities=caps, cache_root=tmp_path / "cache")
    assert st_active["env_override"] is True
    assert st_active["effective_mode"] == "env"
    assert st_active["ready"] is True
    assert st_active["source"] == "env"
    assert st_active["reason"] == ""

    # Env set to "off" while Settings mode is "auto": status must report disabled via env override
    monkeypatch.setenv("MOLTSKIN_WIDEVINE_CDM_PATH", "off")
    st_off = widevine.get_status(mode="auto", capabilities=caps, cache_root=tmp_path / "cache")
    assert st_off["env_override"] is True
    assert st_off["effective_mode"] == "env_off"
    assert st_off["ready"] is False
    assert st_off["reason"] == "disabled"

    # Invalid env path while Settings mode is "off": reports invalid_custom_path via env override
    monkeypatch.setenv("MOLTSKIN_WIDEVINE_CDM_PATH", str(tmp_path / "missing"))
    st_bad = widevine.get_status(mode="off", capabilities=caps, cache_root=tmp_path / "cache")
    assert st_bad["env_override"] is True
    assert st_bad["ready"] is False
    assert st_bad["reason"] == "invalid_custom_path"


@pytest.mark.skipif(
    os.environ.get("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1",
    reason="Set MOLTSKIN_TEST_NATIVE_BROWSERS=1 to run native Chromium Widevine probe",
)
def test_native_widevine_cdm_registration_and_create_media_keys(tmp_path):
    """End-to-end probe on a real Widevine-enabled Chromium 159 build + real local Chrome WidevineCdm."""
    binary, _ver, caps = chromium.resolve_build("")
    if native.WIDEVINE_CDM_PATH_CAPABILITY not in caps:
        pytest.skip("Current Chromium binary does not advertise moltskin-widevine-cdm-path yet")

    cdm_dir, info, reason = widevine.resolve_cdm_dir(mode="auto", cache_root=tmp_path / "wv_cache")
    if cdm_dir is None or info is None:
        pytest.skip(f"No local Chrome/Edge/Brave WidevineCdm detected on host ({reason})")

    import http.server
    import socketserver
    import threading
    from playwright.sync_api import sync_playwright

    html = b"<!doctype html><html><body>widevine-probe</body></html>"

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *_args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    probe_js = """
    async () => {
      try {
        const access = await navigator.requestMediaKeySystemAccess('com.widevine.alpha', [{
          initDataTypes: ['cenc'],
          videoCapabilities: [{ contentType: 'video/mp4; codecs="avc1.42E01E"', robustness: 'SW_SECURE_CRYPTO' }]
        }]);
        const keys = await access.createMediaKeys();
        const session = keys.createSession();
        // Minimal Widevine PSSH box (systemID edef8ba9-79d6-4ace-a3c8-27dcd51d21ed)
        // Forces Chromium to launch the sandboxed CDM utility process and load libwidevinecdm.
        const pssh = new Uint8Array([
          0x00,0x00,0x00,0x24, 0x70,0x73,0x73,0x68, 0x00,0x00,0x00,0x00,
          0xed,0xef,0x8b,0xa9, 0x79,0xd6,0x4a,0xce, 0xa3,0xc8,0x27,0xdc, 0xd5,0x1d,0x21,0xed,
          0x00,0x00,0x00,0x04, 0x08,0x01,0x12,0x00
        ]);
        const msg = await new Promise((resolve) => {
          const timer = setTimeout(() => resolve({ event: 'timeout' }), 5000);
          session.addEventListener('message', (ev) => {
            clearTimeout(timer);
            resolve({
              event: 'message',
              messageType: ev.messageType,
              byteLength: ev.message ? ev.message.byteLength : 0
            });
          });
          session.generateRequest('cenc', pssh).catch((err) => {
            clearTimeout(timer);
            resolve({ event: 'error', message: String(err) });
          });
        });
        return {
          ok: true,
          keySystem: access.keySystem,
          hasMediaKeys: !!keys,
          hasSession: !!session,
          msg,
          cfg: access.getConfiguration()
        };
      } catch (e) {
        return { ok: false, name: e && e.name, message: String(e) };
      }
    }
    """

    def _run_probe(extra_args: list[str], udir: Path) -> dict:
        udir.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                str(udir),
                executable_path=str(binary),
                headless=True,
                args=["--disable-component-update", *extra_args],
            )
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
                return page.evaluate(probe_js)
            finally:
                ctx.close()

    try:
        # 1. With --moltskin-widevine-cdm-path: Widevine registers AND createMediaKeys() loads the real dylib
        with_wv = _run_probe([f"--moltskin-widevine-cdm-path={cdm_dir}"], tmp_path / "pf_with_wv")
        assert with_wv.get("ok") is True, f"Widevine probe failed: {with_wv}"
        assert with_wv.get("keySystem") == "com.widevine.alpha"
        assert with_wv.get("hasMediaKeys") is True
        assert with_wv.get("hasSession") is True
        msg = with_wv.get("msg") or {}
        assert msg.get("event") == "message", f"CDM utility process failed to generate license-request: {msg}"
        assert msg.get("messageType") == "license-request"
        assert (msg.get("byteLength") or 0) > 0

        # 2. Without --moltskin-widevine-cdm-path (and --disable-component-update): stays unbundled / absent
        without_wv = _run_probe([], tmp_path / "pf_without_wv")
        assert without_wv.get("ok") is False
    finally:
        server.shutdown()
        server.server_close()
