"""Package the native Windows x64 build into a portable dist directory.

Mirrors ``chromium/macos_bundle.py``: the release artifact is a complete
Chromium runtime directory plus the Python control panel, not a bare
``chrome.exe``. The output layout is::

    dist/Moltskin-<version>-Windows-x64/
      Chromium/                chrome.exe, DLLs, PAKs, locales
      moltskin/ platforms/ chromium/ web/
      run.py requirements.txt LICENSE README.md VERSION
      Setup.bat  Start Moltskin.bat  Start Moltskin.vbs

    python chromium/windows_bundle.py C:\\chromium-baseline\\src\\out\\Moltskin
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import sys

MODULE = Path(__file__).resolve().parent
ROOT = MODULE.parent

try:
    with (MODULE / "upstream.json").open(encoding="utf-8") as handle:
        DEFAULT_VERSION = json.load(handle)["version"]
except (OSError, ValueError, KeyError):  # pragma: no cover - broken checkout
    DEFAULT_VERSION = "0.0.0.0"

# Files a Moltskin build always produces; a missing one means the path is not
# a finished out/Moltskin directory.
REQUIRED_RUNTIME = (
    "chrome.exe",
    "chrome.dll",
    "chrome_elf.dll",
    "icudtl.dat",
    "v8_context_snapshot.bin",
    "resources.pak",
    "chrome_100_percent.pak",
    "chrome_200_percent.pak",
    "libEGL.dll",
    "libGLESv2.dll",
    "d3dcompiler_47.dll",
)

# Present in some configurations (SwiftShader/ANGLE backend, crash handler).
# Build-only tools such as mksnapshot.exe and *_generator.exe are deliberately
# absent: they are hundreds of megabytes and never run from the release bundle.
OPTIONAL_RUNTIME = (
    "chrome_pwa_launcher.exe",
    "chrome_proxy.exe",
    "chrome_crashpad_handler.exe",
    "vk_swiftshader.dll",
    "vk_swiftshader_icd.json",
    "vulkan-1.dll",
    "dxcompiler.dll",
    "dxil.dll",
)

EXCLUDED_SUFFIXES = {".pdb", ".dylib", ".lib", ".exp", ".obj", ".pyc", ".pyo", ".patch", ".log"}
EXCLUDED_DIRS = {"obj", "gen", "__pycache__", "out", "dist", "data", ".git", "test_data", "patches"}

CONTROL_DIRS = ("moltskin", "platforms", "chromium", "web", "skills")
CONTROL_FILES = ("run.py", "requirements.txt", "LICENSE", "README.md", "NOTICE", "TRADEMARK.md")

BUNDLE_NAME = "Moltskin-{version}-Windows-x64"

# Windows is case-insensitive: a runtime directory named "Chromium" would merge
# with the Python package "chromium/" and break imports. The release bundle
# therefore stores the browser runtime under "Browser/".
RUNTIME_DIR = "Browser"


class BundleError(RuntimeError):
    pass


@dataclass
class BundleReport:
    destination: Path
    runtime_files: int
    control_files: int
    size_bytes: int
    launcher: bool = False

    @property
    def size_mb(self) -> float:
        return round(self.size_bytes / (1024 * 1024), 1)


def missing_runtime(runtime_dir: Path) -> list[str]:
    runtime_dir = Path(runtime_dir)
    return [name for name in REQUIRED_RUNTIME if not (runtime_dir / name).is_file()]


def runtime_files(runtime_dir: Path) -> list[Path]:
    """Allowlisted runtime binaries plus every locale pak."""
    runtime_dir = Path(runtime_dir)
    missing = missing_runtime(runtime_dir)
    if missing:
        raise BundleError(
            f"{runtime_dir} is not a finished Chromium build (missing {', '.join(missing)})"
        )
    files = [
        runtime_dir / name
        for name in (*REQUIRED_RUNTIME, *OPTIONAL_RUNTIME)
        if (runtime_dir / name).is_file()
    ]
    # chrome.exe embeds an SxS dependency on "<version>.manifest", which also
    # declares chrome_elf.dll as a private assembly. Without this file Windows
    # refuses to start chrome.exe ("side-by-side configuration is incorrect").
    files.extend(sorted(runtime_dir.glob("*.manifest")))
    locales = runtime_dir / "locales"
    if locales.is_dir():
        files.extend(sorted(path for path in locales.glob("*.pak") if path.is_file()))
    return files


def _ignore(directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        path = Path(directory) / name
        if path.is_dir() and name in EXCLUDED_DIRS:
            ignored.add(name)
        elif path.is_file() and path.suffix.lower() in EXCLUDED_SUFFIXES:
            ignored.add(name)
    return ignored


def control_files(root: Path) -> list[Path]:
    root = Path(root)
    found: list[Path] = []
    for name in CONTROL_DIRS:
        directory = root / name
        if not directory.is_dir():
            raise BundleError(f"control panel source directory is missing: {directory}")
        found.extend(path for path in directory.rglob("*") if path.is_file())
    found.extend(root / name for name in CONTROL_FILES if (root / name).is_file())
    return found


def setup_bat() -> str:
    return "\n".join([
        "@echo off",
        "setlocal",
        'cd /d "%~dp0"',
        "where python >nul 2>nul",
        'if errorlevel 1 (echo Python 3.11 or newer is required. & pause & exit /b 1)',
        'if not exist ".venv\\Scripts\\python.exe" (',
        "  python -m venv .venv",
        '  if errorlevel 1 (echo Could not create the Python environment. & pause & exit /b 1)',
        ")",
        '".venv\\Scripts\\python.exe" -m pip install --disable-pip-version-check -r requirements.txt',
        'if errorlevel 1 (echo Dependency installation failed. & pause & exit /b 1)',
        "echo Moltskin is ready. Double-click \"Start Moltskin.bat\".",
        "pause",
        "",
    ])


def start_bat() -> str:
    return "\n".join([
        "@echo off",
        "setlocal",
        'cd /d "%~dp0"',
        'if exist "%~dp0python\\pythonw.exe" (',
        '  set "MOLTSKIN_CHROMIUM_BINARY=%~dp0Browser\\chrome.exe"',
        '  set "MOLTSKIN_DATA_DIR=%~dp0data"',
        '  start "" "%~dp0python\\pythonw.exe" "chromium\\open_panel.py" --show-errors',
        "  exit /b",
        ")",
        'if not exist ".venv\\Scripts\\pythonw.exe" call "%~dp0Setup.bat"',
        'set "MOLTSKIN_CHROMIUM_BINARY=%~dp0Browser\\chrome.exe"',
        'set "MOLTSKIN_DATA_DIR=%~dp0data"',
        '".venv\\Scripts\\pythonw.exe" "chromium\\open_panel.py" --show-errors',
        'if errorlevel 1 pause',
        "",
    ])


def start_vbs() -> str:
    return "\n".join([
        'Set shell = CreateObject("WScript.Shell")',
        'Set fso = CreateObject("Scripting.FileSystemObject")',
        "folder = fso.GetParentFolderName(WScript.ScriptFullName)",
        "shell.CurrentDirectory = folder",
        'If fso.FileExists(folder & "\\Moltskin.exe") Then',
        '  shell.Run """" & folder & "\\Moltskin.exe""", 0, False',
        "Else",
        '  shell.Run """" & folder & "\\python\\pythonw.exe"" ""chromium\\open_panel.py"" --show-errors", 0, False',
        "End If",
        "",
    ])


def write_launchers(destination: Path) -> None:
    destination = Path(destination)
    (destination / "Setup.bat").write_text(setup_bat(), encoding="ascii", newline="\r\n")
    (destination / "Start Moltskin.bat").write_text(start_bat(), encoding="ascii", newline="\r\n")
    (destination / "Start Moltskin.vbs").write_text(start_vbs(), encoding="ascii", newline="\r\n")


def _copy_runtime(runtime_dir: Path, destination: Path) -> int:
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    files = runtime_files(runtime_dir)
    for source in files:
        target = destination / source.relative_to(runtime_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return len(files)


def _copy_control(root: Path, destination: Path) -> int:
    root = Path(root)
    destination = Path(destination)
    count = 0
    for name in CONTROL_DIRS:
        shutil.copytree(root / name, destination / name, ignore=_ignore, dirs_exist_ok=True)
    for name in CONTROL_FILES:
        source = root / name
        if source.is_file():
            shutil.copy2(source, destination / name)
            count += 1
    return count


PYTHON_EXCLUDED = {"test", "tests", "idlelib", "tkinter", "turtledemo", "lib2to3", "ensurepip", "pydoc_data"}


def _python_ignore(directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    parent = Path(directory)
    for name in names:
        path = parent / name
        if name == "__pycache__" or path.suffix.lower() in {".pdb", ".pyo"}:
            ignored.add(name)
        elif parent.name == "Lib" and name in PYTHON_EXCLUDED:
            ignored.add(name)
    return ignored


def _copy_python(python_dir: Path, destination: Path) -> None:
    python_dir = Path(python_dir)
    if not (python_dir / "pythonw.exe").is_file():
        raise BundleError(f"{python_dir} is not a portable Python with pythonw.exe")
    shutil.copytree(python_dir, destination, ignore=_python_ignore, dirs_exist_ok=True)


def build_bundle(
    runtime_dir: Path,
    version: str = DEFAULT_VERSION,
    destination: Path | None = None,
    *,
    root: Path = ROOT,
    python_dir: Path | None = None,
    launcher: Path | None = None,
) -> BundleReport:
    """Assemble the portable Windows directory and return a size report."""
    root = Path(root)
    runtime_dir = Path(runtime_dir)
    destination = Path(destination) if destination else root / "dist" / BUNDLE_NAME.format(version=version)
    missing = missing_runtime(runtime_dir)
    if missing:
        raise BundleError(
            f"{runtime_dir} is not a finished Chromium build (missing {', '.join(missing)})"
        )
    if launcher is not None and not Path(launcher).is_file():
        raise BundleError(f"launcher executable is missing: {launcher}")
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    runtime_count = _copy_runtime(runtime_dir, destination / RUNTIME_DIR)
    control_count = _copy_control(root, destination)
    if python_dir is not None:
        _copy_python(Path(python_dir), destination / "python")
    if launcher is not None:
        shutil.copy2(Path(launcher), destination / "Moltskin.exe")
    icon = root / "release" / "windows" / "moltskin.ico"
    if icon.is_file():
        shutil.copy2(icon, destination / "moltskin.ico")
    (destination / "VERSION").write_text(f"{version}\n", encoding="ascii", newline="\r\n")
    write_launchers(destination)
    size = sum(path.stat().st_size for path in destination.rglob("*") if path.is_file())
    return BundleReport(destination, runtime_count, control_count, size, launcher=launcher is not None)


def verify_bundle(destination: Path, *, launcher: bool = False) -> list[str]:
    """Return missing expected entries (empty list means the bundle is complete)."""
    destination = Path(destination)
    expected = [
        f"{RUNTIME_DIR}/chrome.exe",
        f"{RUNTIME_DIR}/resources.pak",
        "chromium/open_panel.py",
        "platforms/windows.py",
        "web/index.html",
        "skills/moltskin-browser/SKILL.md",
        "VERSION",
        "Setup.bat",
        "Start Moltskin.bat",
    ]
    if launcher:
        expected.extend(["Moltskin.exe", "python/pythonw.exe"])
    missing = [name for name in expected if not (destination / name).is_file()]
    if not list((destination / RUNTIME_DIR).glob("*.manifest")):
        missing.append(f"{RUNTIME_DIR}/*.manifest")
    return missing


def main() -> int:
    parser = argparse.ArgumentParser(description="Package the native Windows x64 Moltskin build.")
    parser.add_argument("runtime", type=Path, help="Chromium output directory (out\\Moltskin)")
    parser.add_argument("--version", default=DEFAULT_VERSION, help=f"build version (default: {DEFAULT_VERSION})")
    parser.add_argument("--output", type=Path, help="destination directory")
    parser.add_argument("--python", type=Path, help="portable Python root to embed (contains pythonw.exe)")
    parser.add_argument("--launcher", type=Path, help="prebuilt Moltskin.exe launcher")
    args = parser.parse_args()
    if sys.platform != "win32":
        print("Run this packaging step on Windows x64: the bundle contains chrome.exe.", file=sys.stderr)
        return 2
    try:
        report = build_bundle(
            args.runtime.expanduser().resolve(),
            args.version,
            args.output,
            python_dir=args.python.expanduser().resolve() if args.python else None,
            launcher=args.launcher.expanduser().resolve() if args.launcher else None,
        )
        missing = verify_bundle(report.destination, launcher=report.launcher)
        if missing:
            raise BundleError(f"bundle is incomplete: {', '.join(missing)}")
        print(
            f"Packaged {report.destination}\n"
            f"{report.runtime_files} runtime files, {report.control_files} control files, "
            f"{report.size_mb} MB"
        )
        if report.launcher:
            print("Double-click Moltskin.exe to open the control panel.")
        if report.size_mb > 700:
            print("Warning: the runtime is larger than expected; check for debug symbols.", file=sys.stderr)
        return 0
    except (OSError, BundleError, shutil.Error) as exc:
        print(f"Windows packaging failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
