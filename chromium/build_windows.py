"""Build the pinned Moltskin Chromium for native Windows x64.

With depot_tools on PATH, run from the repository root:

    python chromium/build_windows.py G:\\chromium-baseline --jobs 12
    python chromium/build_windows.py G:\\chromium-baseline --prepared --jobs 12

The checkout must be a gclient tree at the commit in ``chromium/upstream.json``.
The 39-patch series is committed on top of it, then the four Windows guards are
widened and exported as ``chromium/patches/0040-windows-support.patch``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

if __package__:
    from . import native, windows_support
    from .build_linux import SOURCE_URL
else:
    import native
    import windows_support
    from build_linux import SOURCE_URL

MODULE = Path(__file__).resolve().parent
OUTPUT = Path("out/Moltskin")
ARGS_FILE = MODULE / "args.windows.gn"

# depot_tools ships .bat shims on Windows. CreateProcess cannot resolve the
# extensionless name, so every tool is invoked with its real suffix.
GCLIENT = "gclient.bat"
GN = "gn.bat"
AUTONINJA = "autoninja.bat"


def _git_ok(src: Path, *args: str, patch: Path | None = None) -> bool:
    command = ["git", *args]
    if patch is not None:
        command.append(str(patch))
    return subprocess.run(
        command, cwd=src, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
    ).returncode == 0


def apply_series_committed(src: Path, patches: list[Path]) -> None:
    """Apply 0001-0039 one commit at a time so ``git diff`` starts clean.

    ``build_linux`` folds the series into one working-tree delta, which is fine
    for compiling but would mix the 0040 edits with older hunks when exporting
    the Windows patch. Each patch is committed here instead.
    """
    if not patches:
        raise ValueError("The Moltskin patch series is missing")
    for patch in patches:
        if _git_ok(src, "apply", "--check", "--whitespace=nowarn", patch=patch):
            subprocess.run(
                ["git", "apply", "--index", "--whitespace=nowarn", str(patch)], cwd=src, check=True
            )
            subprocess.run(
                ["git", "commit", "--allow-empty-message", "-m", f"Apply {patch.stem}"],
                cwd=src, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        elif _git_ok(src, "apply", "--reverse", "--check", patch=patch):
            print(f"{patch.name} is already applied", flush=True)
        else:
            raise ValueError(
                f"{patch.name} does not apply to this checkout; reset it to the pinned commit"
            )


def write_args(output: Path) -> None:
    settings = ARGS_FILE.read_bytes()
    target = output / "args.gn"
    if target.exists() and target.read_bytes() != settings:
        raise ValueError(f"Build settings differ at {target}. Review your local args.gn before rebuilding.")
    output.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(settings)


BRANDING_ICON = MODULE.parent / "release" / "windows" / "moltskin.ico"
BRANDING_ICON_TARGETS = (
    "chrome/app/theme/chromium/win/chromium.ico",
    "chrome/app/theme/chromium/win/incognito.ico",
    "chrome/app/theme/chromium/win/chromium_doc.ico",
    "chrome/app/theme/chromium/win/chromium_pdf.ico",
)


def apply_windows_branding(src: Path) -> None:
    """Use the Moltskin icon for Windows browser windows, taskbar and document icons."""
    if not BRANDING_ICON.is_file():
        raise ValueError(f"Windows branding icon is missing: {BRANDING_ICON}")
    icon = BRANDING_ICON.read_bytes()
    changed = False
    for relative in BRANDING_ICON_TARGETS:
        target = src / relative
        if not target.is_file():
            raise ValueError(f"Chromium icon file is missing: {target}")
        if target.read_bytes() != icon:
            target.write_bytes(icon)
            changed = True
    if changed:
        # Resource edits are not always tracked as ninja inputs; refresh mtimes so
        # incremental builds recompile chrome_exe.rc / chrome_dll.rc.
        for relative in ("chrome/app/chrome_exe.rc", "chrome/app/chrome_dll.rc"):
            rc_file = src / relative
            if rc_file.is_file():
                os.utime(rc_file, None)


@contextlib.contextmanager
def build_lock(checkout: Path):
    import msvcrt

    lock_path = checkout / ".moltskin-build.lock"
    with lock_path.open("a") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ValueError(f"Another Moltskin build is using {checkout}") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _head(src: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()


def baseline_state(src: Path, pin: str) -> str:
    """Return ``pristine`` at the pinned commit, or ``patched`` for our commits on top."""
    head = _head(src)
    if head == pin:
        return "pristine"
    if _git_ok(src, "merge-base", "--is-ancestor", pin, "HEAD"):
        return "patched"
    raise ValueError(f"{src} is at {head}, expected {pin}. Select a separate checkout for this release.")


def build(checkout: Path, *, jobs: int, prepared: bool) -> None:
    pin = json.loads((MODULE / "upstream.json").read_text(encoding="utf-8"))
    src = checkout / "src"
    gclient = checkout / ".gclient"
    if not gclient.is_file():
        if prepared:
            raise ValueError("--prepared requires a previously synced gclient checkout")
        if any(entry.name != ".moltskin-build.lock" for entry in checkout.iterdir()):
            raise ValueError("Use an empty directory or an existing Chromium gclient checkout")
        subprocess.run([GCLIENT, "config", "--name=src", SOURCE_URL], cwd=checkout, check=True)
    if not (src / ".git").exists():
        # A fresh gclient checkout has no src/ until the first sync.
        if (src.exists() and any(src.iterdir())) or prepared:
            raise ValueError(f"{src} is not a Git checkout")
        state = "pristine"
    else:
        state = baseline_state(src, pin["commit"])
    if state == "pristine":
        if not prepared:
            subprocess.run(
                [GCLIENT, "sync", "--no-history", "--nohooks", "--revision", "src@" + pin["commit"]],
                cwd=checkout, check=True,
            )
            head = _head(src)
            if head != pin["commit"]:
                raise ValueError(f"{src} is at {head}, expected {pin['commit']} after sync")
        if not prepared:
            subprocess.run([GCLIENT, "runhooks"], cwd=src, check=True)
        series = sorted(
            patch for patch in (MODULE / "patches").glob("*.patch")
            if patch.name != windows_support.PATCH_PATH.name
        )
        apply_series_committed(src, series)
        v8_patches = sorted((MODULE / "patches" / "v8").glob("*.patch"))
        if v8_patches:
            if not (src / "v8" / ".git").exists():
                raise ValueError("V8 patch series exists but src/v8 is not a Git checkout; cannot apply V8 patches")
            apply_series_committed(src / "v8", v8_patches)
        changed = windows_support.apply(src)
        for relative, count in changed.items():
            print(f"{relative}: {count} guard(s) widened", flush=True)
        if any(changed.values()):
            patch = windows_support.export_patch(src)
            print(f"Exported {patch}", flush=True)
            subprocess.run(
                ["git", "commit", "-am", "Add Windows support"],
                cwd=src, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
    else:
        if not windows_support.is_applied(src):
            raise ValueError(
                "this checkout has commits on top of the pinned revision but no Windows support; "
                "reset it to the pinned commit and rerun"
            )
        series = sorted(
            patch for patch in (MODULE / "patches").glob("*.patch")
            if patch.name != windows_support.PATCH_PATH.name
        )
        apply_series_committed(src, series)
        v8_patches = sorted((MODULE / "patches" / "v8").glob("*.patch"))
        if v8_patches:
            if not (src / "v8" / ".git").exists():
                raise ValueError("V8 patch series exists but src/v8 is not a Git checkout; cannot apply V8 patches")
            apply_series_committed(src / "v8", v8_patches)
        print("Moltskin patches verified and up to date; skipping gclient sync.", flush=True)

    apply_windows_branding(src)

    output = src / OUTPUT
    write_args(output)
    subprocess.run([GN, "gen", str(OUTPUT)], cwd=src, check=True)
    subprocess.run([AUTONINJA, "-C", str(OUTPUT), "-j", str(jobs), "chrome"], cwd=src, check=True)
    binary, version, capabilities = native.probe_capabilities(output / "chrome.exe")
    if version != pin["version"]:
        raise ValueError(f"{binary} reports {version}, expected {pin['version']}")
    missing = native.DESKTOP_CAPABILITIES - capabilities
    if missing:
        raise ValueError(f"{binary} is missing: {', '.join(sorted(missing))}")
    print(f"Verified Moltskin Chromium {version}\n{binary}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the pinned Moltskin Chromium for Windows x64.")
    parser.add_argument("checkout", type=Path, help="empty directory or gclient checkout containing src/")
    parser.add_argument("--jobs", type=int, default=12, help="parallel compile jobs (default: 12)")
    parser.add_argument("--prepared", action="store_true",
                        help="reuse an already synced checkout with completed gclient hooks")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if sys.platform != "win32" or os.environ.get("PROCESSOR_ARCHITECTURE", "").lower() not in {"amd64", "x86_64"}:
        parser.error("run this build on Windows x64")
    for tool in ("git", GN, AUTONINJA, *(() if args.prepared else (GCLIENT,))):
        if not shutil.which(tool):
            parser.error(f"{tool} is missing from PATH; install git and depot_tools")
    checkout = args.checkout.expanduser().resolve()
    if any(c.isspace() for c in str(checkout)):
        parser.error("Chromium needs a checkout path without spaces")
    try:
        checkout.mkdir(parents=True, exist_ok=True)
        with build_lock(checkout):
            build(checkout, jobs=args.jobs, prepared=args.prepared)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"Windows build failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
