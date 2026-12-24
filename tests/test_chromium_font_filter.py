"""Windows-like CSS font family filtering for Chromium profiles."""

import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from chromium.native import (
    FONT_FILTER_CAPABILITY,
    FONT_FILTER_PROFILES_CAPABILITY,
    PLATFORM_CAPABILITY,
    default_binary,
    probe_capabilities,
)
from moltskin.services.core import chromium

FONT_APIS = """async () => {
  const names = ['PingFang HK', 'Helvetica', 'Apple SD Gothic Neo', 'Futura', 'Arial', 'Georgia'];
  const checks = {};
  for (const name of names) checks[name] = document.fonts.check(`0px "${name}"`);
  const loads = {};
  for (const name of names) {
    try {
      const face = new FontFace(name, `local("${name}")`);
      await face.load();
      loads[name] = face.status;
    } catch {
      loads[name] = 'error';
    }
  }
  return { checks, loads };
}"""

FONT_WIDTHS = """() => {
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d');
  const width = family => {
    context.font = '16px ' + JSON.stringify(family) + ', monospace';
    return context.measureText('mmmmmmmmmmlli').width;
  };
  return {
    monospace: width('monospace'),
    arial: width('Arial'),
    georgia: width('Georgia'),
    pingfang: width('PingFang HK'),
    helvetica: width('Helvetica'),
    appleGothic: width('Apple SD Gothic Neo'),
    futura: width('Futura'),
  };
}"""


def test_launcher_enables_font_filter_for_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (
            tmp_path / "Chromium",
            "158.0.0.0",
            frozenset({FONT_FILTER_CAPABILITY, PLATFORM_CAPABILITY}),
        ),
    )
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)
    args, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_platform="windows:10.0.0:x86_64",
    )
    assert "--moltskin-font-filter=windows" in args


def test_same_os_windows_keeps_host_fonts(tmp_path, monkeypatch):
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (
            tmp_path / "Chromium",
            "158.0.0.0",
            frozenset({FONT_FILTER_CAPABILITY, PLATFORM_CAPABILITY}),
        ),
    )
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)
    args, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_platform="windows:10.0.0:x86_64",
    )
    assert "--moltskin-font-filter=windows" not in args


def test_launcher_keeps_host_fonts_for_macos(tmp_path, monkeypatch):
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (
            tmp_path / "Chromium",
            "158.0.0.0",
            frozenset({FONT_FILTER_CAPABILITY, PLATFORM_CAPABILITY}),
        ),
    )
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)
    args, _ = chromium.prepare_launch(
        tmp_path,
        "standard",
        True,
        chromium_platform="macos:14.6.0:arm64",
    )
    assert "--moltskin-font-filter=windows" not in args


def test_same_os_restricted_enables_platform_font_filter_when_supported(tmp_path, monkeypatch):
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda path: False)

    # Upgraded kernel with moltskin-font-filter-profiles enables target-OS font filtering
    # for same-OS restricted profiles (fixing Issue #14).
    upgraded_caps = frozenset({FONT_FILTER_CAPABILITY, FONT_FILTER_PROFILES_CAPABILITY, PLATFORM_CAPABILITY})
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "159.0.8154.59", upgraded_caps),
    )
    for host, plat, expected in (
        ("macos", "macos:27.2.1:arm64", "--moltskin-font-filter=macos"),
        ("macos", "", "--moltskin-font-filter=macos"),
        ("windows", "windows:15.0.0:x86_64", "--moltskin-font-filter=windows"),
        ("linux", "linux:6.8.0:x86_64", "--moltskin-font-filter=linux"),
    ):
        monkeypatch.setattr(chromium, "_host_platform_family", lambda h=host: h)
        args_res, _ = chromium.prepare_launch(tmp_path, "restricted", True, chromium_platform=plat)
        assert expected in args_res, (host, plat, args_res)
        args_std, _ = chromium.prepare_launch(tmp_path, "standard", True, chromium_platform=plat)
        assert not any(a.startswith("--moltskin-font-filter=") for a in args_std)

    # Legacy pre-upgrade kernel without moltskin-font-filter-profiles must NOT activate
    # Windows-only filtering on same-OS macOS profiles.
    legacy_caps = frozenset({FONT_FILTER_CAPABILITY, PLATFORM_CAPABILITY})
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda version: (tmp_path / "Chromium", "159.0.8154.59", legacy_caps),
    )
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "macos")
    args_legacy, _ = chromium.prepare_launch(
        tmp_path, "restricted", True, chromium_platform="macos:27.2.1:arm64",
    )
    assert not any(a.startswith("--moltskin-font-filter=") for a in args_legacy)


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1" or sys.platform != "darwin",
    reason="needs the installed macOS Chromium and its local fonts",
)
def test_native_font_filter_hides_macos_families():
    binary, _, capabilities = probe_capabilities(default_binary())
    assert FONT_FILTER_CAPABILITY in capabilities

    def read(args, script):
        with sync_playwright() as driver:
            browser = driver.chromium.launch(
                executable_path=str(binary),
                headless=True,
                args=args,
            )
            try:
                page = browser.new_page()
                page.set_content("<html><body>font probe</body></html>")
                return page.evaluate(script)
            finally:
                browser.close()

    def widths(args):
        return read(args, FONT_WIDTHS)

    def apis(args):
        return read(args, FONT_APIS)

    baseline = widths([])
    filtered = widths(["--moltskin-font-filter=windows"])
    baseline_apis = apis([])
    filtered_apis = apis(["--moltskin-font-filter=windows"])

    assert baseline["pingfang"] != baseline["monospace"]
    assert baseline["helvetica"] != baseline["monospace"]
    assert filtered["pingfang"] == filtered["monospace"]
    assert filtered["helvetica"] == filtered["monospace"]
    assert filtered["appleGothic"] == filtered["monospace"]
    assert filtered["futura"] == filtered["monospace"]
    assert filtered["arial"] != filtered["monospace"]
    assert filtered["georgia"] != filtered["monospace"]

    assert baseline_apis["checks"]["PingFang HK"] is True
    # W3C CSS Font Loading: v117+ returns True for unknown/blocked system fonts
    # (matching real Chrome and removing the 1-line document.fonts.check detector),
    # while FontFace(local(...)) and Canvas width fallback strictly enforce blocking.
    assert filtered_apis["checks"]["Arial"] is True
    assert filtered_apis["loads"]["PingFang HK"] == "error"
    assert filtered_apis["loads"]["Helvetica"] == "error"
    assert filtered_apis["loads"]["Arial"] == "loaded"


FONT_WEB = """async (dataUri) => {
  const width = family => {
    const context = document.createElement('canvas').getContext('2d');
    context.font = '32px ' + JSON.stringify(family) + ', monospace';
    return context.measureText('mmmmmmmmmmlli').width;
  };
  const fallback = width('InterMoltskinWeb');
  const face = new FontFace('InterMoltskinWeb', `url(${dataUri})`);
  await face.load();
  document.fonts.add(face);
  const loadedWidth = width('InterMoltskinWeb');
  const remotePingFang = new FontFace('PingFang HK', `url(${dataUri})`);
  await remotePingFang.load();

  const style = document.createElement('style');
  style.textContent = `@font-face { font-family: InterMoltskinCss; src: url(${dataUri}); }`;
  document.head.append(style);
  await document.fonts.load('32px InterMoltskinCss');
  const cssWidth = width('InterMoltskinCss');
  return {
    fallback,
    loadedWidth,
    cssWidth,
    checkLoaded: document.fonts.check('32px InterMoltskinWeb'),
    checkCss: document.fonts.check('32px InterMoltskinCss'),
    faceStatus: face.status,
    remotePingFangStatus: remotePingFang.status,
    remotePingFangCheck: document.fonts.check('32px "PingFang HK"'),
  };
}"""


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1" or sys.platform != "darwin",
    reason="needs the installed macOS Chromium and its local fonts",
)
def test_native_font_filter_keeps_remote_web_fonts():
    import base64

    binary, _, capabilities = probe_capabilities(default_binary())
    assert FONT_FILTER_CAPABILITY in capabilities
    font = (Path(__file__).resolve().parents[1] / "web" / "fonts" / "inter-400.woff2").read_bytes()
    data_uri = "data:font/woff2;base64," + base64.b64encode(font).decode("ascii")

    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=["--moltskin-font-filter=windows"],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>web font probe</body></html>")
            result = page.evaluate(FONT_WEB, data_uri)
        finally:
            browser.close()

    assert result["faceStatus"] == "loaded"
    assert result["checkLoaded"] is True
    assert result["checkCss"] is True
    assert result["remotePingFangStatus"] == "loaded"
    assert result["loadedWidth"] != result["fallback"]
    assert result["cssWidth"] != result["fallback"]


@pytest.mark.skipif(
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1" or sys.platform != "darwin",
    reason="needs the installed macOS Chromium and its local fonts",
)
def test_native_macos_font_filter_preserves_factory_baseline_and_varies_optional_per_seed():
    binary, _, capabilities = probe_capabilities(default_binary())
    if FONT_FILTER_PROFILES_CAPABILITY not in capabilities:
        pytest.skip("installed Chromium binary predates 0006 multi-OS font filter profiles")

    probe_js = """() => {
      const ctx = document.createElement('canvas').getContext('2d');
      const w = fam => {
        ctx.font = '24px ' + JSON.stringify(fam) + ', monospace';
        return ctx.measureText('mmmmmmmmmmlli中文').width;
      };
      const mono = w('monospace');
      const fonts = [
        'Helvetica', 'PingFang SC', 'Arial', 'Georgia',
        'Chalkduster', 'Luminari', 'Papyrus', 'Zapfino',
        'Avenir Next Demi Bold', 'Hiragino Sans W3',
        'Athelas', 'Iowan Old Style', 'Marion', 'Rockwell', 'Seravek', 'Superclarendon',
        'STFangsong', 'STKaiti', 'Baoli SC', 'Baoli TC', 'Kaiti SC', 'Kaiti TC',
        'Hannotate SC', 'Hannotate TC', 'HanziPen SC', 'HanziPen TC',
        'Segoe UI', 'MoltskinPrivateUnlistedFont',
      ];
      const out = {};
      for (const f of fonts) {
        out[f] = { canvas: w(f) !== mono, check: document.fonts.check('16px ' + JSON.stringify(f)) };
      }
      return out;
    }"""

    def run(args):
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=str(binary), headless=True, args=args)
            try:
                page = browser.new_page()
                page.set_content("<html><body>macos font filter probe</body></html>")
                return page.evaluate(probe_js)
            finally:
                browser.close()

    unfiltered = run([])
    pure_factory = run(["--moltskin-font-filter=macos"])
    seed_a1 = run(["--moltskin-font-filter=macos", "--moltskin-hardware-seed=100001", "--moltskin-client-rects-noise=100001"])
    seed_a2 = run(["--moltskin-font-filter=macos", "--moltskin-hardware-seed=100001", "--moltskin-client-rects-noise=100001"])
    seed_b = run(["--moltskin-font-filter=macos", "--moltskin-hardware-seed=300003", "--moltskin-client-rects-noise=300003"])
    win_seeded = run(["--moltskin-font-filter=windows", "--moltskin-hardware-seed=300003"])

    # Full macOS stock factory baseline & weight subfamilies must remain intact (Issue #16).
    for factory in ("Helvetica", "PingFang SC", "Arial", "Georgia", "Chalkduster", "Papyrus", "Zapfino",
                    "Avenir Next Demi Bold", "Hiragino Sans W3"):
        if unfiltered[factory]["canvas"]:
            assert pure_factory[factory]["canvas"] is True, (factory, pure_factory[factory])
            assert pure_factory[factory]["check"] is True, (factory, pure_factory[factory])
            assert seed_a1[factory]["canvas"] is True, (factory, seed_a1[factory])

    # Unlisted/private and Windows-only fonts remain strictly blocked.
    for blocked in ("Segoe UI", "MoltskinPrivateUnlistedFont"):
        assert pure_factory[blocked]["canvas"] is False
        assert seed_a1[blocked]["canvas"] is False
        assert seed_b[blocked]["canvas"] is False

    # Cross-OS Windows profile (even when seeded) must still hide macOS-exclusive fonts.
    for mac_only in ("Helvetica", "PingFang SC", "Chalkduster", "Papyrus", "Zapfino"):
        assert win_seeded[mac_only]["canvas"] is False, (mac_only, win_seeded[mac_only])

    # Same seed is bit-for-bit deterministic; different seeds produce distinct optional subsets.
    opt_names = [
        "Athelas", "Iowan Old Style", "Marion", "Rockwell", "Seravek", "Superclarendon",
        "STFangsong", "STKaiti", "Baoli SC", "Baoli TC", "Kaiti SC", "Kaiti TC",
        "Hannotate SC", "Hannotate TC", "HanziPen SC", "HanziPen TC",
    ]
    present_opt = [f for f in opt_names if unfiltered[f]["canvas"]]
    if present_opt:
        assert [seed_a1[f]["canvas"] for f in present_opt] == [seed_a2[f]["canvas"] for f in present_opt]
        assert [seed_a1[f]["canvas"] for f in present_opt] != [seed_b[f]["canvas"] for f in present_opt]
        # Paired .ttc assets must toggle together.
        for sc, tc in (("Baoli SC", "Baoli TC"), ("Kaiti SC", "Kaiti TC"),
                       ("Hannotate SC", "Hannotate TC"), ("HanziPen SC", "HanziPen TC")):
            if sc in present_opt and tc in present_opt:
                assert seed_a1[sc]["canvas"] == seed_a1[tc]["canvas"]
                assert seed_b[sc]["check"] == seed_b[tc]["check"]

