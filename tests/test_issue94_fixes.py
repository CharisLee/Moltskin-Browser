"""Regression tests for GitHub Issue #94 (Windows v1.0.17 lab report fixes)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from chromium.native import (
    CANVAS_NOISE_CAPABILITY,
    CLIENT_RECTS_NOISE_CAPABILITY,
    DESKTOP_CAPABILITIES,
    PLATFORM_CAPABILITY,
    SPEECH_VOICES_CAPABILITY,
    WEBGL_GPU_FAMILIES_CAPABILITY,
    WEBGL_INFO_CAPABILITY,
    WEBGL_PARAMS_CAPABILITY,
    WEBGPU_CAPABILITY,
    default_binary,
    probe_capabilities,
)
from moltskin.services.core import chromium, chromium_presets, config, launcher


def _stub_chromium_build(
    tmp_path: Path,
    monkeypatch,
    caps=DESKTOP_CAPABILITIES | frozenset({WEBGL_GPU_FAMILIES_CAPABILITY}),
):
    monkeypatch.setattr(
        chromium,
        "resolve_build",
        lambda _ver: (tmp_path / "Chromium", "159.0.8154.59", caps),
    )
    monkeypatch.setattr(chromium, "check_access_policies", lambda *args: None)
    monkeypatch.setattr(chromium, "chromium_owns_directory", lambda _dir: False)


def test_issue94_same_os_windows_explicit_language_passes_speech_voices(tmp_path, monkeypatch):
    """#94-2: Same-OS Windows profiles with explicit browser_language must synthesize matching voices."""
    _stub_chromium_build(
        tmp_path,
        monkeypatch,
        frozenset({SPEECH_VOICES_CAPABILITY, PLATFORM_CAPABILITY}),
    )
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")

    # Explicit en-US on Windows host (e.g. zh-CN Windows host running en-US profile)
    args_en, _ = chromium.prepare_launch(
        tmp_path / "win_en",
        "standard",
        True,
        browser_language="en-US",
        chromium_platform="windows:15.0.0:x86_64",
    )
    assert "--moltskin-speech-voices=en-US" in args_en

    # Inherited host Windows platform ("") + explicit browser_language="en-US"
    args_inherit_en, _ = chromium.prepare_launch(
        tmp_path / "win_inherit_en",
        "standard",
        True,
        browser_language="en-US",
        chromium_platform="",
    )
    assert "--moltskin-speech-voices=en-US" in args_inherit_en

    # Same-OS Windows with unset browser_language keeps host voices naturally
    args_unset, _ = chromium.prepare_launch(
        tmp_path / "win_unset",
        "standard",
        True,
        browser_language="",
        chromium_platform="windows:15.0.0:x86_64",
    )
    assert not any(a.startswith("--moltskin-speech-voices=") for a in args_unset)


def test_issue94_cross_os_linux_emits_default_mesa_webgl_and_webgpu(tmp_path, monkeypatch):
    """#94-3: Cross-OS Linux profiles without explicit chromium_webgl must not leak host GPU."""
    _stub_chromium_build(
        tmp_path,
        monkeypatch,
        frozenset({
            PLATFORM_CAPABILITY,
            WEBGL_INFO_CAPABILITY,
            WEBGL_PARAMS_CAPABILITY,
            WEBGL_GPU_FAMILIES_CAPABILITY,
            WEBGPU_CAPABILITY,
        }),
    )
    for host in ("windows", "macos"):
        monkeypatch.setattr(chromium, "_host_platform_family", lambda h=host: h)
        args, _ = chromium.prepare_launch(
            tmp_path / f"linux_on_{host}",
            "standard",
            True,
            chromium_platform="linux:6.8.0:x86_64",
            chromium_webgl="",
        )
        assert "--moltskin-webgl-profile=linux-mesa" in args
        assert "--moltskin-webgl-vendor=Google Inc. (Intel)" in args
        assert (
            "--moltskin-webgl-renderer="
            "ANGLE (Intel, Mesa Intel(R) UHD Graphics 630 (CFL GT2), OpenGL 4.6)"
        ) in args
        assert "--moltskin-webgpu-vendor=intel" in args
        assert "--moltskin-webgpu-architecture=gen-9" in args


def test_issue94_amd_780m_1900_preset_and_windows_19_0_0_coherence(tmp_path, monkeypatch):
    """#94-6: AMD Radeon 780M (0x00001900) and Windows 11 24H2+ (19.0.0) are valid and aligned."""
    preset = (
        "AMD Radeon 780M (1900)|Google Inc. (AMD)|"
        "ANGLE (AMD, AMD Radeon 780M Graphics (0x00001900) Direct3D11 vs_5_0 ps_5_0, D3D11)"
    )
    assert preset in config.CHROMIUM_WEBGL_PRESETS
    assert "windows:19.0.0:x86_64" in config.CHROMIUM_PLATFORM_PRESETS
    assert chromium_presets.compatibility_error("windows:19.0.0:x86_64", preset) == ""

    _stub_chromium_build(tmp_path, monkeypatch)
    monkeypatch.setattr(chromium, "_host_platform_family", lambda: "windows")
    args, _ = chromium.prepare_launch(
        tmp_path / "win19_780m",
        "standard",
        True,
        chromium_platform="windows:19.0.0:x86_64",
        chromium_webgl=preset,
    )
    assert "--moltskin-webgl-vendor=Google Inc. (AMD)" in args
    assert (
        "--moltskin-webgl-renderer="
        "ANGLE (AMD, AMD Radeon 780M Graphics (0x00001900) Direct3D11 vs_5_0 ps_5_0, D3D11)"
    ) in args
    assert "--moltskin-webgl-profile=windows-amd" in args
    assert "--moltskin-webgpu-vendor=amd" in args
    assert "--moltskin-webgpu-architecture=rdna-3" in args


def test_issue94_client_rects_noise_decoupled_from_canvas_noise(tmp_path, monkeypatch):
    """#94-4: Disabling Canvas noise must still keep ClientRects noise active in launcher.py."""
    source = Path(launcher.__file__).read_text(encoding="utf-8")
    assert 'client_rects_noise_seed=chromium.client_rects_noise_seed(profile["id"]),' in source

    _stub_chromium_build(
        tmp_path,
        monkeypatch,
        frozenset({CANVAS_NOISE_CAPABILITY, CLIENT_RECTS_NOISE_CAPABILITY}),
    )
    rects_seed = chromium.client_rects_noise_seed("pf_no_canvas_noise")
    args, _ = chromium.prepare_launch(
        tmp_path / "decoupled",
        "standard",
        True,
        canvas_noise_seed=0,
        client_rects_noise_seed=rects_seed,
    )
    assert not any(a.startswith("--moltskin-canvas-noise=") for a in args)
    assert f"--moltskin-client-rects-noise={rects_seed}" in args


def test_issue94_patch_invariants():
    """Verify 0006 Windows Emoji fallback and 0008 layout_theme platform checks."""
    patches_dir = Path(__file__).resolve().parents[1] / "chromium" / "patches"
    p0006 = (patches_dir / "0006-fonts-filter.patch").read_text(encoding="utf-8")
    assert "font_cache_skia_win.cc" in p0006
    assert "IsNonTextFallbackPriority(fallback_priority)" in p0006
    assert "AlternateFontName::kLastResort" in p0006

    p0008 = (patches_dir / "0008-navigator-screen-platform-and-mobile.patch").read_text(
        encoding="utf-8"
    )
    get_color_os_block = p0008.split("MoltskinColorOs GetMoltskinColorOs()", 1)[1].split(
        "MoltskinSystemColorOverride(", 1
    )[0]
    assert 'platform->platform == "macos"' in get_color_os_block
    assert 'platform->platform == "linux"' in get_color_os_block
    assert "if (os == MoltskinColorOs::kMacos)" not in get_color_os_block
    assert "if (os == MoltskinColorOs::kLinux)" not in get_color_os_block


def _probe_system_colors(binary: Path, platform_arg: str) -> dict[str, str]:
    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=[f"--moltskin-platform={platform_arg}"],
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>color probe</body></html>")
            return page.evaluate(
                """() => {
                  const names = ['ActiveText', 'LinkText', 'VisitedText', 'Highlight', 'HighlightText'];
                  const out = {};
                  for (const name of names) {
                    const el = document.createElement('span');
                    el.style.color = name;
                    document.body.appendChild(el);
                    out[name] = getComputedStyle(el).color;
                    el.remove();
                  }
                  return out;
                }"""
            )
        finally:
            browser.close()


_CI_KERNEL_REV = int(os.getenv("MOLTSKIN_CI_KERNEL_REV") or "0")
_SKIP_PRE_V117 = (
    os.getenv("MOLTSKIN_TEST_NATIVE_BROWSERS") != "1"
    or (0 < _CI_KERNEL_REV < 117)
)


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ Chromium build",
)
def test_issue94_native_layout_theme_system_colors_all_desktop_oses():
    """#94-1: Verify layout_theme.cc GetMoltskinColorOs() applies Windows, macOS, and Linux palettes."""
    binary, _, capabilities = probe_capabilities(default_binary())
    assert PLATFORM_CAPABILITY in capabilities

    win_colors = _probe_system_colors(binary, "windows:15.0.0:x86_64")
    assert win_colors["ActiveText"] == "rgb(0, 102, 204)"
    assert win_colors["LinkText"] == "rgb(0, 102, 204)"
    assert win_colors["VisitedText"] == "rgb(0, 102, 204)"
    assert win_colors["Highlight"] == "rgb(0, 120, 215)"
    assert win_colors["HighlightText"] == "rgb(255, 255, 255)"

    mac_colors = _probe_system_colors(binary, "macos:15.4.1:arm64")
    assert mac_colors["ActiveText"] == "rgb(255, 0, 0)"
    assert mac_colors["LinkText"] == "rgb(0, 0, 238)"
    assert mac_colors["VisitedText"] == "rgb(85, 26, 139)"
    assert mac_colors["Highlight"] == "rgb(179, 215, 255)"
    assert mac_colors["HighlightText"] == "rgb(0, 0, 0)"

    linux_colors = _probe_system_colors(binary, "linux:6.8.0:x86_64")
    assert linux_colors["ActiveText"] == "rgb(255, 0, 0)"
    assert linux_colors["LinkText"] == "rgb(0, 0, 238)"
    assert linux_colors["VisitedText"] == "rgb(85, 26, 139)"
    assert linux_colors["Highlight"] == "rgb(25, 103, 210)"
    assert linux_colors["HighlightText"] == "rgb(255, 255, 255)"


_CANVAS_STEALTH_PROBE = """() => {
  // 1. Pure monochrome grayscale AA text + circle on white background.
  const gray = document.createElement('canvas');
  gray.width = 120;
  gray.height = 60;
  const gctx = gray.getContext('2d');
  gctx.fillStyle = '#ffffff';
  gctx.fillRect(0, 0, 120, 60);
  gctx.fillStyle = '#000000';
  gctx.font = '22px Arial';
  gctx.fillText('Grayscale', 6, 36);
  gctx.strokeStyle = '#404040';
  gctx.lineWidth = 2;
  gctx.beginPath();
  gctx.arc(100, 30, 16, 0, Math.PI * 2);
  gctx.stroke();

  // 2. FPJS-style canvas with integer-aligned solid #f60 fillRect + smooth linear gradient + text.
  const fp = document.createElement('canvas');
  fp.width = 160;
  fp.height = 96;
  const fctx = fp.getContext('2d');
  fctx.fillStyle = '#ffffff';
  fctx.fillRect(0, 0, 160, 96);
  fctx.fillStyle = '#069';
  fctx.font = '18px Arial';
  fctx.fillText('Moltskin AA', 4, 24);
  // Solid integer-aligned orange rectangle (y=36..56, x=20..82)
  fctx.fillStyle = '#f60';
  fctx.fillRect(20, 36, 62, 20);
  // Smooth 140px horizontal green->blue linear gradient (y=68..88, x=10..150)
  const grad = fctx.createLinearGradient(10, 68, 150, 68);
  grad.addColorStop(0, '#00ff00');
  grad.addColorStop(1, '#0000ff');
  fctx.fillStyle = grad;
  fctx.fillRect(10, 68, 140, 20);

  return {
    gray: Array.from(gctx.getImageData(0, 0, 120, 60).data),
    fp: Array.from(fctx.getImageData(0, 0, 160, 96).data),
  };
}"""


def _read_canvas_stealth_probe(binary: Path, args: list[str]) -> dict[str, list[int]]:
    with sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=str(binary),
            headless=True,
            args=args,
        )
        try:
            page = browser.new_page()
            page.set_content("<html><body>canvas stealth probe</body></html>")
            return page.evaluate(_CANVAS_STEALTH_PROBE)
        finally:
            browser.close()


@pytest.mark.skipif(
    _SKIP_PRE_V117,
    reason="needs a locally compiled or v117+ Chromium build",
)
def test_issue94_native_canvas_noise_preserves_grayscale_rect_borders_and_smooth_gradients():
    """#94-4: Canvas noise preserves grayscale R==G==B, solid fillRect borders, and smooth gradients."""
    binary, _, capabilities = probe_capabilities(default_binary())
    assert CANVAS_NOISE_CAPABILITY in capabilities

    base = _read_canvas_stealth_probe(binary, [])
    noisy1 = _read_canvas_stealth_probe(binary, ["--moltskin-canvas-noise=12345"])
    noisy2 = _read_canvas_stealth_probe(binary, ["--moltskin-canvas-noise=67890"])

    # 1. Grayscale canvas still decorrelates across seeds while preserving exact achromatic R==G==B
    #    on every baseline-achromatic pixel.
    assert noisy1["gray"] != base["gray"]
    assert noisy1["gray"] != noisy2["gray"]
    for i in range(0, len(base["gray"]), 4):
        br, bg, bb, ba = base["gray"][i:i + 4]
        nr, ng, nb, na = noisy1["gray"][i:i + 4]
        assert na == ba
        if br == bg == bb:
            assert nr == ng == nb, f"Chromatic tint leaked at pixel {i // 4}: {(br, bg, bb)} -> {(nr, ng, nb)}"

    # 2. Integer-aligned solid #f60 fillRect (including its 1px border and immediate white border)
    #    must stay 100% byte-identical to baseline.
    for y in range(35, 57):
        for x in range(19, 83):
            idx = (y * 160 + x) * 4
            assert noisy1["fp"][idx:idx + 4] == base["fp"][idx:idx + 4], (
                f"Solid rect/border pixel ({x}, {y}) mutated: "
                f"{base['fp'][idx:idx + 4]} -> {noisy1['fp'][idx:idx + 4]}"
            )

    # 3. Smooth 140px green->blue linear gradient interior must stay 100% byte-identical
    #    (no red channel corruption, no salt-and-pepper speckles).
    for y in range(68, 88):
        for x in range(10, 150):
            idx = (y * 160 + x) * 4
            assert noisy1["fp"][idx:idx + 4] == base["fp"][idx:idx + 4], (
                f"Smooth linear gradient pixel ({x}, {y}) mutated: "
                f"{base['fp'][idx:idx + 4]} -> {noisy1['fp'][idx:idx + 4]}"
            )

    # Meanwhile the antialiased text region on the same canvas is deterministically perturbed.
    assert noisy1["fp"] != base["fp"]
    assert noisy1["fp"] != noisy2["fp"]
