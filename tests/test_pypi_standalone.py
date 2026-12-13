"""Tests for PyPI standalone launcher (`moltskin.launch_browser`, `moltskin install`, CLI & fallback resolution)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import moltskin
from chromium import native as chromium_native
from moltskin import cli, standalone
from moltskin.services.core import config, kernel_manager


def test_top_level_lazy_exports():
    assert isinstance(moltskin.__version__, str) and "." in moltskin.__version__
    assert moltskin.launch_browser is standalone.launch_browser
    assert moltskin.install_kernel is standalone.install_kernel
    assert moltskin.ensure_kernel is standalone.ensure_kernel
    assert moltskin.StandaloneBrowser is standalone.StandaloneBrowser
    assert moltskin.MoltskinClient is not None
    with pytest.raises(AttributeError):
        getattr(moltskin, "nonexistent_symbol_xyz")


def test_parse_proxy_url_plain_and_authenticated():
    # Empty
    assert standalone._parse_proxy_url("") == ("", None)
    # Unauthenticated HTTP & SOCKS5 pass directly without bridge
    assert standalone._parse_proxy_url("http://127.0.0.1:8080") == ("http://127.0.0.1:8080", None)
    assert standalone._parse_proxy_url("socks5h://10.0.0.2:1080") == ("socks5://10.0.0.2:1080", None)
    # Authenticated proxy starts local ProxyBridge so creds never reach Chromium argv
    proxy_arg, bridge = standalone._parse_proxy_url("socks5://alice:s3cr3t@proxy.example.com:1080")
    try:
        assert bridge is not None
        assert proxy_arg == bridge.url
        assert "alice" not in proxy_arg and "s3cr3t" not in proxy_arg
    finally:
        if bridge is not None:
            bridge.close()

    with pytest.raises(ValueError, match="Unsupported proxy protocol"):
        standalone._parse_proxy_url("ftp://example.com:21")


def test_profile_dir_and_persistent_fingerprint(data_dir):
    pdir, is_temp, name = standalone._resolve_profile_dir("us-shop-01")
    assert is_temp is False
    assert name == "us-shop-01"
    assert pdir.is_dir()
    assert (data_dir / "standalone-profiles") in pdir.parents

    fp1 = standalone._load_or_create_fingerprint(
        pdir,
        os_family="windows",
        chromium_version="159.0.8154.59",
        seed=None,
        language="",
        timezone="",
        window_size="",
    )
    fp2 = standalone._load_or_create_fingerprint(
        pdir,
        os_family="windows",
        chromium_version="159.0.8154.59",
        seed=None,
        language="",
        timezone="",
        window_size="",
    )
    assert fp1 == fp2
    assert (pdir / ".moltskin-fingerprint.json").is_file()
    assert fp1["canvas_noise_seed"] > 0
    assert fp1["hardware_seed"] > 0

    tmp_dir, tmp_flag, _ = standalone._resolve_profile_dir(None)
    assert tmp_flag is True and tmp_dir.is_dir()
    tmp_dir.rmdir()


def test_resolve_build_falls_back_to_managed_kernel_when_default_missing(tmp_path, monkeypatch):
    fake_bin = tmp_path / "chrome"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    managed = chromium_native.InstalledBuild(
        binary=fake_bin,
        version="159.0.8154.59",
        capabilities=frozenset({chromium_native.CAPABILITY}),
    )

    def _raise_missing(_path):
        raise FileNotFoundError("no default binary")

    monkeypatch.setattr(chromium_native, "_read_build", _raise_missing)
    monkeypatch.setattr(
        chromium_native,
        "build_catalog",
        lambda: ({"159.0.8154.59": managed}, "159.0.8154.59", None),
    )
    resolved = chromium_native.resolve_build("")
    assert resolved == managed


def test_launch_browser_end_to_end_mocked_process(data_dir, tmp_path, monkeypatch):
    fake_bin = tmp_path / "chromium-bin"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    caps = chromium_native.DESKTOP_CAPABILITIES | {
        chromium_native.DOCK_BADGE_CAPABILITY,
        chromium_native.PROFILE_BADGE_CAPABILITY,
    }
    fake_build = chromium_native.InstalledBuild(binary=fake_bin, version="159.0.8154.59", capabilities=caps)
    monkeypatch.setattr(standalone, "ensure_kernel", lambda **_kw: fake_build)
    monkeypatch.setattr(standalone.chromium, "resolve_build", lambda _v="": fake_build)
    monkeypatch.setattr(standalone.chromium.macos_bundle, "ensure_browser_app_branded", lambda _b: None)

    captured_cmd: list[str] = []
    fake_proc = MagicMock()
    fake_proc.pid = 42424
    fake_proc.poll.return_value = None
    bind_browser = MagicMock()
    monkeypatch.setattr(standalone.ProxyBridge, "bind_browser", bind_browser)

    def _fake_popen(args, **_kw):
        captured_cmd.extend(args)
        udd = next(a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir="))
        (Path(udd) / "DevToolsActivePort").write_text("54321\n/devtools/browser/test-id\n", encoding="utf-8")
        return fake_proc

    monkeypatch.setattr(standalone.subprocess, "Popen", _fake_popen)

    with standalone.launch_browser(
        profile="davvid",
        proxy="http://pxuser:s3cr3t_px_tok@127.0.0.1:9999",
        os_family="windows",
        headless=False,
        auto_install=False,
    ) as browser:
        assert browser.pid == 42424
        bind_browser.assert_called_once_with(42424)
        assert browser.cdp_url == "http://127.0.0.1:54321"
        assert browser.ws_url == "ws://127.0.0.1:54321/devtools/browser/test-id"
        assert browser.chromium_version == "159.0.8154.59"
        assert "--moltskin-profile-label=davvid" in captured_cmd
        assert "--moltskin-hide-webdriver" in captured_cmd
        assert any(a.startswith("--proxy-server=http://127.0.0.1:") for a in captured_cmd)
        assert not any("s3cr3t_px_tok" in a or "pxuser" in a for a in captured_cmd)

    assert fake_proc.send_signal.called or fake_proc.terminate.called


def test_cli_version_and_kernels_json(data_dir, monkeypatch, capsys):
    def _missing(_ver=""):
        raise FileNotFoundError("no kernel")

    monkeypatch.setattr(chromium_native, "resolve_build", _missing)
    monkeypatch.setattr(
        chromium_native,
        "build_catalog",
        lambda: ({}, None, "not installed"),
    )
    assert cli.main(["version", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["moltskin"] == moltskin.__version__
    assert out["chromium"] is None

    assert cli.main(["kernels", "--json"]) == 0
    k_out = json.loads(capsys.readouterr().out)
    assert "kernels" in k_out
    assert any(k["version"] == "159.0.8154.59" for k in k_out["kernels"])
    assert config.DATA_DIR == data_dir
    assert kernel_manager.load_catalog()


def test_pypi_packaging_avoids_top_level_namespace_pollution():
    import tomllib
    import chromium.native as legacy_native
    import platforms.windows as legacy_windows
    from moltskin._chromium import native as packaged_native
    from moltskin._platforms import windows as packaged_windows

    repo_root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    includes = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    assert includes == ["moltskin*"]

    # Compatibility shims preserve module identity for repo scripts & monkeypatches
    assert legacy_native is packaged_native
    assert legacy_windows is packaged_windows

    # Packaged kernel manifests stay byte-identical to chromium/ sources
    for name in ("kernels_catalog.json", "upstream.json"):
        assert (repo_root / "moltskin" / "_chromium" / name).read_bytes() == (repo_root / "chromium" / name).read_bytes()
