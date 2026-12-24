#!/usr/bin/env python3
"""Download, SHA-256 verify, and unpack the Moltskin Chromium kernel for CI native tests.

Reads the pinned download URL and SHA-256 checksum from ``chromium/kernels_catalog.json``,
caches the compressed archive in ``--cache-dir`` (paired with ``actions/cache``),
extracts the binary into ``--dest-dir``, verifies ``--version --moltskin-capabilities``,
and exports ``MOLTSKIN_CHROMIUM_BINARY`` to ``$GITHUB_ENV`` when running in GitHub Actions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "chromium" / "kernels_catalog.json"


def _platform_key() -> str:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "darwin":
        return "macos_arm64"
    if sys_name == "windows":
        return "windows_x64"
    if sys_name == "linux" and machine in ("x86_64", "amd64"):
        return "linux_x86_64"
    raise RuntimeError(f"Unsupported CI host platform: {sys_name}/{machine}")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_with_retries(url: str, dest: Path, expected_sha256: str, attempts: int = 3) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        actual = _sha256_file(dest)
        if actual.lower() == expected_sha256.lower():
            print(f"[ci_fetch_kernel] Cache hit (SHA-256 verified): {dest}")
            return
        print(f"[ci_fetch_kernel] Cached archive checksum mismatch ({actual} != {expected_sha256}); re-downloading")
        dest.unlink(missing_ok=True)

    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.unlink(missing_ok=True)
        try:
            print(f"[ci_fetch_kernel] Downloading ({attempt}/{attempts}): {url}")
            req = urllib.request.Request(url, headers={"User-Agent": "Moltskin-CI-KernelFetcher/1.0"})
            with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as out:
                shutil.copyfileobj(resp, out, length=1024 * 1024)
            actual = _sha256_file(tmp)
            if actual.lower() != expected_sha256.lower():
                raise ValueError(f"SHA-256 mismatch: expected {expected_sha256}, got {actual}")
            tmp.replace(dest)
            print(f"[ci_fetch_kernel] Downloaded & verified SHA-256: {actual}")
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            tmp.unlink(missing_ok=True)
            print(f"[ci_fetch_kernel] Attempt {attempt} failed: {exc}", file=sys.stderr)
    raise RuntimeError(f"Failed to download kernel after {attempts} attempts: {last_err}")


def _extract_archive(archive: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = archive.name.lower()
    if name.endswith((".tar.gz", ".tgz")):
        # Use system tar on POSIX so macOS .app Framework symlinks are preserved verbatim.
        subprocess.run(["tar", "-xzf", str(archive), "-C", str(dest_dir)], check=True)
    elif name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest_dir)
    else:
        raise ValueError(f"Unsupported kernel archive format: {archive.name}")


def _locate_binary(dest_dir: Path, plat_key: str) -> Path:
    if plat_key.startswith("macos"):
        patterns = (
            "Moltskin Browser.app/Contents/MacOS/Chromium",
            "*/Moltskin Browser.app/Contents/MacOS/Chromium",
            "Chromium.app/Contents/MacOS/Chromium",
            "*/Chromium.app/Contents/MacOS/Chromium",
        )
    elif plat_key.startswith("windows"):
        patterns = ("chrome.exe", "*/chrome.exe", "*/*/chrome.exe")
    else:
        patterns = ("chrome", "*/chrome", "*/*/chrome")

    for pat in patterns:
        matches = sorted(dest_dir.glob(pat))
        for m in matches:
            if m.is_file():
                return m.resolve()
    raise FileNotFoundError(f"Could not locate Chromium binary under {dest_dir} for {plat_key}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch & verify Moltskin Chromium kernel for CI.")
    parser.add_argument("--version", default="159.0.8154.59", help="Target kernel version in kernels_catalog.json")
    parser.add_argument("--cache-dir", type=Path, required=True, help="Directory for cached compressed archive")
    parser.add_argument("--dest-dir", type=Path, required=True, help="Directory to unpack the kernel into")
    args = parser.parse_args()

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    kernel = next((k for k in catalog.get("kernels", []) if k.get("version") == args.version), None)
    if kernel is None:
        raise SystemExit(f"Kernel version {args.version} not found in {CATALOG_PATH}")

    plat_key = _platform_key()
    dl = (kernel.get("downloads") or {}).get(plat_key) or {}
    url = str(dl.get("url") or "").strip()
    sha256 = str(dl.get("sha256") or "").strip()
    if not url or not sha256:
        raise SystemExit(f"No published kernel download URL/SHA-256 for {args.version} on {plat_key}")

    archive_name = url.rsplit("/", 1)[-1]
    archive_path = args.cache_dir.expanduser().resolve() / archive_name
    _download_with_retries(url, archive_path, sha256)

    dest_dir = args.dest_dir.expanduser().resolve()
    _extract_archive(archive_path, dest_dir)
    binary = _locate_binary(dest_dir, plat_key)

    if plat_key.startswith("macos"):
        # Clear quarantine extended attributes if present and ensure executable bit
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(dest_dir)], check=False, stderr=subprocess.DEVNULL)
        os.chmod(binary, os.stat(binary).st_mode | 0o111)

    probe = subprocess.run(
        [str(binary), "--version", "--moltskin-capabilities"],
        capture_output=True,
        text=True,
        timeout=25,
        check=True,
    )
    lines = [ln.strip() for ln in probe.stdout.splitlines() if ln.strip()]
    if not lines or "moltskin-disable-local-font-access" not in lines[1:]:
        raise SystemExit(f"Kernel binary missing Moltskin capabilities: {binary}\n{probe.stdout}")
    print(f"[ci_fetch_kernel] Verified binary: {binary}")
    print(f"[ci_fetch_kernel] Version: {lines[0]} ({len(lines) - 1} native C++ capabilities)")

    rev_match = re.search(r"-v(\d+)\.", archive_name)
    kernel_rev = rev_match.group(1) if rev_match else "0"
    gh_env = os.environ.get("GITHUB_ENV")
    if gh_env:
        with open(gh_env, "a", encoding="utf-8") as fh:
            fh.write(f"MOLTSKIN_CHROMIUM_BINARY={binary}\n")
            fh.write(f"MOLTSKIN_CI_KERNEL_REV={kernel_rev}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
