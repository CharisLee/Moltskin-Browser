"""Portable Windows bundle assembly (Phase 5 of the Windows guide)."""

import sys
from pathlib import Path

import pytest

from chromium import windows_bundle


def _fake_runtime(tmp_path: Path) -> Path:
    runtime = tmp_path / "out" / "Moltskin"
    runtime.mkdir(parents=True)
    for name in windows_bundle.REQUIRED_RUNTIME:
        (runtime / name).write_bytes(b"x")
    for name in ("chrome_pwa_launcher.exe", "vk_swiftshader.dll", "vk_swiftshader_icd.json", "dxcompiler.dll"):
        (runtime / name).write_bytes(b"x")
    (runtime / "chrome.pdb").write_bytes(b"x" * 10)
    (runtime / "chrome_proxy.exe.pdb").write_bytes(b"x")
    (runtime / "158.0.8127.88.manifest").write_text(
        "<assembly xmlns='urn:schemas-microsoft-com:asm.v1' manifestVersion='1.0'/>"
    )
    (runtime / "debug.log").write_text("ignore")
    (runtime / "locales").mkdir()
    for locale in ("en-US.pak", "zh-CN.pak", "fr.pak"):
        (runtime / "locales" / locale).write_bytes(b"x")
    (runtime / "gen").mkdir()
    (runtime / "gen" / "leak.dll").write_bytes(b"x")
    return runtime


def _fake_control(root: Path) -> None:
    (root / "moltskin" / "services").mkdir(parents=True)
    (root / "moltskin" / "services" / "main.py").write_text("app = None")
    (root / "moltskin" / "__pycache__").mkdir()
    (root / "moltskin" / "__pycache__" / "main.pyc").write_bytes(b"x")
    (root / "platforms").mkdir()
    (root / "platforms" / "windows.py").write_text("class WindowsPlatform: ...")
    (root / "platforms" / "windows.pyc").write_bytes(b"x")
    (root / "chromium").mkdir()
    (root / "chromium" / "open_panel.py").write_text("print('panel')")
    (root / "chromium" / "libmoltskin_panel_dock.dylib").write_bytes(b"x")
    (root / "chromium" / "patches").mkdir()
    (root / "chromium" / "patches" / "0001.patch").write_text("diff")
    (root / "web").mkdir()
    (root / "web" / "index.html").write_text("<html>")
    (root / "skills" / "moltskin-browser").mkdir(parents=True)
    (root / "skills" / "moltskin-browser" / "SKILL.md").write_text("# skill")
    (root / "run.py").write_text("print('run')")
    (root / "requirements.txt").write_text("fastapi")
    (root / "LICENSE").write_text("MIT")
    (root / "README.md").write_text("# Moltskin")


def test_build_bundle_copies_runtime_and_control(tmp_path):
    runtime = _fake_runtime(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    _fake_control(root)
    destination = tmp_path / "dist" / "bundle"

    report = windows_bundle.build_bundle(runtime, "158.0.8127.88", destination, root=root)

    assert report.destination == destination
    chromium_dir = destination / "Browser"
    assert (chromium_dir / "chrome.exe").is_file()
    assert (chromium_dir / "locales" / "zh-CN.pak").is_file()
    assert (chromium_dir / "158.0.8127.88.manifest").is_file()
    assert not (chromium_dir / "chrome.pdb").exists()
    assert not (chromium_dir / "debug.log").exists()
    assert not (chromium_dir / "gen").exists()
    assert not (destination / "chromium" / "libmoltskin_panel_dock.dylib").exists()
    assert not (destination / "chromium" / "patches").exists()
    assert not (destination / "moltskin" / "__pycache__").exists()
    assert (destination / "platforms" / "windows.py").is_file()
    assert (destination / "web" / "index.html").is_file()
    assert (destination / "skills" / "moltskin-browser" / "SKILL.md").is_file()
    assert (destination / "VERSION").read_text(encoding="ascii").strip() == "158.0.8127.88"
    assert windows_bundle.verify_bundle(destination) == []
    assert report.size_bytes > 0


def test_build_bundle_rejects_incomplete_runtime(tmp_path):
    runtime = tmp_path / "out" / "Moltskin"
    runtime.mkdir(parents=True)
    (runtime / "chrome.exe").write_bytes(b"x")
    with pytest.raises(windows_bundle.BundleError, match="missing"):
        windows_bundle.build_bundle(runtime, "1.2.3.4", tmp_path / "dist", root=tmp_path)


def test_runtime_files_keeps_optional_graphics_dependencies(tmp_path):
    runtime = _fake_runtime(tmp_path)
    (runtime / "mksnapshot.exe").write_bytes(b"x" * 10)
    (runtime / "v8_context_snapshot_generator.exe").write_bytes(b"x" * 10)
    (runtime / "siso_trace.0.json").write_text("{}")
    (runtime / "VkLayer_khronos_validation.dll").write_bytes(b"x")
    names = {path.name for path in windows_bundle.runtime_files(runtime)}
    assert {"vk_swiftshader.dll", "dxcompiler.dll", "chrome_pwa_launcher.exe"} <= names
    assert "chrome.pdb" not in names
    assert "mksnapshot.exe" not in names
    assert "v8_context_snapshot_generator.exe" not in names
    assert "siso_trace.0.json" not in names
    assert "VkLayer_khronos_validation.dll" not in names


def test_build_bundle_embeds_python_and_launcher(tmp_path):
    runtime = _fake_runtime(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    _fake_control(root)
    python_dir = tmp_path / "python-portable"
    python_dir.mkdir()
    (python_dir / "python.exe").write_bytes(b"MZ")
    (python_dir / "pythonw.exe").write_bytes(b"MZ")
    (python_dir / "Lib" / "site-packages").mkdir(parents=True)
    (python_dir / "Lib" / "test").mkdir()
    (python_dir / "Lib" / "test" / "huge.py").write_bytes(b"x")
    (python_dir / "Lib" / "site-packages" / "__pycache__").mkdir()
    (python_dir / "Lib" / "site-packages" / "__pycache__" / "a.pyc").write_bytes(b"x")
    launcher = tmp_path / "Moltskin.exe"
    launcher.write_bytes(b"MZ")

    destination = tmp_path / "bundle"
    report = windows_bundle.build_bundle(
        runtime, "158.0.8127.88", destination, root=root,
        python_dir=python_dir, launcher=launcher,
    )

    assert report.launcher is True
    assert (destination / "Moltskin.exe").is_file()
    assert (destination / "python" / "pythonw.exe").is_file()
    assert not (destination / "python" / "Lib" / "test").exists()
    assert not (destination / "python" / "Lib" / "site-packages" / "__pycache__").exists()
    assert windows_bundle.verify_bundle(destination, launcher=True) == []


def test_build_bundle_rejects_python_without_pythonw(tmp_path):
    runtime = _fake_runtime(tmp_path)
    root = tmp_path / "repo"
    root.mkdir()
    _fake_control(root)
    python_dir = tmp_path / "python-only"
    python_dir.mkdir()
    (python_dir / "python.exe").write_bytes(b"MZ")
    with pytest.raises(windows_bundle.BundleError, match="pythonw"):
        windows_bundle.build_bundle(
            runtime, "1.2.3.4", tmp_path / "bundle", root=root, python_dir=python_dir
        )


def test_launchers_set_portable_environment(tmp_path):
    destination = tmp_path / "bundle"
    destination.mkdir()
    windows_bundle.write_launchers(destination)
    start = (destination / "Start Moltskin.bat").read_text(encoding="ascii")
    assert "MOLTSKIN_CHROMIUM_BINARY=%~dp0Browser\\chrome.exe" in start
    assert "MOLTSKIN_DATA_DIR=%~dp0data" in start
    assert "chromium\\open_panel.py" in start
    setup = (destination / "Setup.bat").read_text(encoding="ascii")
    assert "python -m venv .venv" in setup
    assert "-r requirements.txt" in setup
    vbs = (destination / "Start Moltskin.vbs").read_text(encoding="ascii")
    assert "pythonw.exe" in vbs and ", 0, False" in vbs


def test_bat_files_use_crlf_for_cmd(tmp_path):
    destination = tmp_path / "bundle"
    destination.mkdir()
    windows_bundle.write_launchers(destination)
    assert b"\r\n" in (destination / "Setup.bat").read_bytes()


def test_main_requires_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "argv", ["windows_bundle.py", str(tmp_path)])
    assert windows_bundle.main() == 2


def test_windows_release_assets_and_ico_copy(tmp_path):
    import struct

    repo_root = Path(__file__).resolve().parent.parent
    win_dir = repo_root / "release" / "windows"
    ico = win_dir / "moltskin.ico"
    assert ico.is_file()
    reserved, ico_type, count = struct.unpack("<HHH", ico.read_bytes()[:6])
    assert (reserved, ico_type) == (0, 1)
    assert count >= 6

    assert (win_dir / "launcher.rc").is_file()
    assert (win_dir / "launcher.manifest").is_file()
    assert (win_dir / "MoltskinSetup.iss").is_file()
    assert (win_dir / "build_release.ps1").is_file()

    launcher_src = (win_dir / "launcher.cpp").read_text(encoding="utf-8")
    assert ".moltskin-acl-ok" in launcher_src
    assert "CREATE_NO_WINDOW" in launcher_src

    iss_src = (win_dir / "MoltskinSetup.iss").read_text(encoding="utf-8")
    assert "Moltskin.exe" in iss_src and "moltskin.ico" in iss_src and "Software\\Classes\\moltskin" in iss_src

    # Verify build_bundle copies moltskin.ico when present under release/windows/
    runtime = _fake_runtime(tmp_path)
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    _fake_control(fake_repo)
    (fake_repo / "release" / "windows").mkdir(parents=True)
    (fake_repo / "release" / "windows" / "moltskin.ico").write_bytes(ico.read_bytes())

    dest = tmp_path / "bundle_with_icon"
    windows_bundle.build_bundle(runtime, "158.0.8127.88", dest, root=fake_repo)
    assert (dest / "moltskin.ico").is_file()


def test_build_windows_applies_new_patches_on_already_patched_tree():
    build_win_src = (Path(__file__).resolve().parent.parent / "chromium" / "build_windows.py").read_text(encoding="utf-8")
    assert "Moltskin patches verified and up to date" in build_win_src
    assert build_win_src.count("apply_series_committed(src, series)") == 2
