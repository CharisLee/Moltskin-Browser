"""External Widevine CDM discovery, validation, and shared cache sync.

Moltskin never bundles or redistributes Google's proprietary Widevine CDM
binaries. When the compiled Chromium kernel advertises the
``moltskin-widevine-cdm-path`` capability and Widevine reuse is enabled
(default ``auto``), this module detects a locally installed browser's
application-level ``WidevineCdm`` folder (never reading user profile folders,
avoiding macOS TCC prompts), mirrors only the current host architecture into a
single shared cache under ``DATA_DIR/widevine/<version>/``, and returns that
directory for ``--moltskin-widevine-cdm-path=<dir>``.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import threading
import uuid
from typing import Any

from moltskin._platforms import locks
from . import config

_log = logging.getLogger(__name__)
_SYNC_LOCK = threading.Lock()

VALID_MODES = ("auto", "custom", "off")
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,4}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class WidevineInfo:
    path: Path
    version: str
    library_path: Path
    source: str
    platform_subdir: str
    library_name: str


def normalize_mode(value: Any) -> str:
    mode = str(value or "auto").strip().lower()
    if mode in VALID_MODES:
        return mode
    return "auto"


def sanitize_custom_path(value: Any) -> str:
    cleaned = _CONTROL_RE.sub("", str(value or "")).strip()
    return cleaned[:512]


def _version_key(ver: str) -> tuple[int, ...]:
    if not _VERSION_RE.fullmatch(ver):
        return ()
    return tuple(int(part) for part in ver.split("."))


def host_cdm_target(
    *,
    sys_platform: str | None = None,
    machine: str | None = None,
) -> tuple[str, str] | None:
    """Return ``(platform_subdir, native_lib_filename)`` matching Chromium ``cdm_paths.gni``."""
    plat = (sys_platform or sys.platform).lower()
    arch = (machine or platform.machine()).lower()
    if plat == "darwin":
        if arch in ("arm64", "aarch64"):
            return ("mac_arm64", "libwidevinecdm.dylib")
        if arch in ("x86_64", "amd64"):
            return ("mac_x64", "libwidevinecdm.dylib")
        return None
    if plat == "win32":
        if arch in ("amd64", "x86_64"):
            return ("win_x64", "widevinecdm.dll")
        if arch in ("arm64", "aarch64"):
            return ("win_arm64", "widevinecdm.dll")
        if arch in ("x86", "i386", "i686"):
            return ("win_x86", "widevinecdm.dll")
        return None
    if plat.startswith("linux"):
        if arch in ("x86_64", "amd64"):
            return ("linux_x64", "libwidevinecdm.so")
        if arch in ("arm64", "aarch64"):
            return ("linux_arm64", "libwidevinecdm.so")
        return None
    return None


def _validate_single_dir(
    candidate: Path,
    *,
    source: str,
    target: tuple[str, str],
) -> WidevineInfo | None:
    try:
        resolved = candidate.expanduser().resolve()
    except OSError:
        return None
    if not resolved.is_dir():
        return None
    manifest_path = resolved / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    version = str(manifest.get("version") or "").strip()
    if not _VERSION_RE.fullmatch(version):
        return None
    if not manifest.get("x-cdm-module-versions") or not manifest.get("x-cdm-interface-versions"):
        return None
    subdir, lib_name = target
    lib_path = resolved / "_platform_specific" / subdir / lib_name
    try:
        if not lib_path.is_file() or lib_path.stat().st_size <= 0:
            return None
    except OSError:
        return None
    return WidevineInfo(
        path=resolved,
        version=version,
        library_path=lib_path,
        source=source,
        platform_subdir=subdir,
        library_name=lib_name,
    )


def validate_cdm_dir(
    path: str | Path,
    *,
    source: str = "custom",
    target: tuple[str, str] | None = None,
) -> WidevineInfo | None:
    """Validate a WidevineCdm directory (or a parent containing ``<version>/`` subdirectories)."""
    raw = str(path or "").strip()
    if not raw or _CONTROL_RE.search(raw):
        return None
    effective_target = target or host_cdm_target()
    if effective_target is None:
        return None
    base = Path(raw).expanduser()
    direct = _validate_single_dir(base, source=source, target=effective_target)
    if direct is not None:
        return direct
    # Also accept a parent folder containing versioned WidevineCdm subdirectories (e.g. data/widevine/)
    try:
        if not base.is_dir():
            return None
        children = [child for child in base.iterdir() if child.is_dir() and _version_key(child.name)]
    except OSError:
        return None
    children.sort(key=lambda p: _version_key(p.name), reverse=True)
    for child in children:
        info = _validate_single_dir(child, source=source, target=effective_target)
        if info is not None:
            return info
    return None


def _macos_app_candidates(app_name: str, framework_name: str) -> list[Path]:
    out: list[Path] = []
    for apps_root in (Path("/Applications"), Path.home() / "Applications"):
        versions_dir = (
            apps_root / app_name / "Contents" / "Frameworks" / framework_name / "Versions"
        )
        current = versions_dir / "Current" / "Libraries" / "WidevineCdm"
        out.append(current)
        try:
            if versions_dir.is_dir():
                ver_dirs = [
                    d for d in versions_dir.iterdir()
                    if d.is_dir() and not d.is_symlink() and _version_key(d.name)
                ]
                ver_dirs.sort(key=lambda p: _version_key(p.name), reverse=True)
                for vd in ver_dirs[:2]:
                    out.append(vd / "Libraries" / "WidevineCdm")
        except OSError:
            pass
    return out


def _windows_app_candidates(rel_app_dir: str) -> list[Path]:
    out: list[Path] = []
    roots = [
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("LocalAppData", ""),
    ]
    seen_roots: set[str] = set()
    for root in roots:
        root = root.strip()
        if not root or root.lower() in seen_roots:
            continue
        seen_roots.add(root.lower())
        app_dir = Path(root) / rel_app_dir
        try:
            if not app_dir.is_dir():
                continue
            ver_dirs = [d for d in app_dir.iterdir() if d.is_dir() and _version_key(d.name)]
            ver_dirs.sort(key=lambda p: _version_key(p.name), reverse=True)
            for vd in ver_dirs[:2]:
                out.append(vd / "WidevineCdm")
        except OSError:
            continue
    return out


_SOURCE_PRIORITY: dict[str, int] = {
    "Google Chrome": 50,
    "Microsoft Edge": 40,
    "Brave Browser": 30,
    "Chromium": 25,
    "Google Chrome Beta": 20,
    "Google Chrome Canary": 10,
}


def _source_priority(label: str) -> int:
    return _SOURCE_PRIORITY.get(label, 0)


def system_cdm_candidates(*, sys_platform: str | None = None) -> list[tuple[str, Path]]:
    """Return ``(browser_label, widevine_dir)`` candidates in application install directories only."""
    plat = (sys_platform or sys.platform).lower()
    candidates: list[tuple[str, Path]] = []
    if plat == "darwin":
        apps = (
            ("Google Chrome", "Google Chrome.app", "Google Chrome Framework.framework"),
            ("Microsoft Edge", "Microsoft Edge.app", "Microsoft Edge Framework.framework"),
            ("Brave Browser", "Brave Browser.app", "Brave Browser Framework.framework"),
            ("Google Chrome Beta", "Google Chrome Beta.app", "Google Chrome Framework.framework"),
            ("Google Chrome Canary", "Google Chrome Canary.app", "Google Chrome Framework.framework"),
        )
        for label, app_name, fw_name in apps:
            for path in _macos_app_candidates(app_name, fw_name):
                candidates.append((label, path))
    elif plat == "win32":
        apps = (
            ("Google Chrome", r"Google\Chrome\Application"),
            ("Microsoft Edge", r"Microsoft\Edge\Application"),
            ("Brave Browser", r"BraveSoftware\Brave-Browser\Application"),
            ("Google Chrome Beta", r"Google\Chrome Beta\Application"),
        )
        for label, rel in apps:
            for path in _windows_app_candidates(rel):
                candidates.append((label, path))
    elif plat.startswith("linux"):
        linux_paths = (
            ("Google Chrome", Path("/opt/google/chrome/WidevineCdm")),
            ("Microsoft Edge", Path("/opt/microsoft/msedge/WidevineCdm")),
            ("Brave Browser", Path("/opt/brave.com/brave/WidevineCdm")),
            ("Chromium", Path("/usr/lib/chromium/WidevineCdm")),
            ("Chromium", Path("/usr/lib64/chromium/WidevineCdm")),
            ("Chromium", Path("/usr/lib/chromium-browser/WidevineCdm")),
            ("Google Chrome Beta", Path("/opt/google/chrome-beta/WidevineCdm")),
        )
        candidates.extend(linux_paths)
    return candidates


def discover_system_cdm(
    *,
    sys_platform: str | None = None,
    target: tuple[str, str] | None = None,
) -> WidevineInfo | None:
    """Find the best valid WidevineCdm installed by a local desktop browser.

    Prefers stable browser channels (Google Chrome > Edge > Brave > Chromium)
    over Beta/Canary channels so profiles match mainstream stable Widevine
    versions, picking the newest version within the highest available channel.
    """
    effective_target = target or host_cdm_target(sys_platform=sys_platform)
    if effective_target is None:
        return None
    best: WidevineInfo | None = None
    best_rank: tuple[int, tuple[int, ...]] | None = None
    seen: set[Path] = set()
    for label, cand in system_cdm_candidates(sys_platform=sys_platform):
        info = _validate_single_dir(cand, source=label, target=effective_target)
        if info is None or info.path in seen:
            continue
        seen.add(info.path)
        rank = (_source_priority(info.source), _version_key(info.version))
        if best is None or best_rank is None or rank > best_rank:
            best = info
            best_rank = rank
    return best


def _cache_matches(target_dir: Path, source: WidevineInfo) -> bool:
    dst_manifest = target_dir / "manifest.json"
    dst_lib = target_dir / "_platform_specific" / source.platform_subdir / source.library_name
    try:
        if not dst_manifest.is_file() or not dst_lib.is_file():
            return False
        if dst_lib.stat().st_size != source.library_path.stat().st_size:
            return False
        if dst_manifest.read_bytes() != (source.path / "manifest.json").read_bytes():
            return False
        src_sig = source.library_path.with_name(source.library_name + ".sig")
        dst_sig = dst_lib.with_name(source.library_name + ".sig")
        if src_sig.is_file() and (not dst_sig.is_file() or dst_sig.stat().st_size != src_sig.stat().st_size):
            return False
        return True
    except OSError:
        return False


def sync_shared_cache(source: WidevineInfo, *, cache_root: Path | None = None) -> Path:
    """Mirror only the current host architecture into ``DATA_DIR/widevine/<version>/``."""
    root = (cache_root or (config.DATA_DIR / "widevine")).expanduser()
    target_dir = root / source.version
    if _cache_matches(target_dir, source):
        return target_dir.resolve()

    with _SYNC_LOCK:
        if _cache_matches(target_dir, source):
            return target_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)
        lock_path = root / ".sync.lock"
        with lock_path.open("a+", encoding="utf-8") as lock_fh:
            locks.acquire(lock_fh, blocking=True)
            if _cache_matches(target_dir, source):
                return target_dir.resolve()

            staging = root / f".tmp-{source.version}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
            try:
                arch_dir = staging / "_platform_specific" / source.platform_subdir
                arch_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source.path / "manifest.json", staging / "manifest.json")
                src_license = source.path / "LICENSE"
                if src_license.is_file():
                    shutil.copy2(src_license, staging / "LICENSE")
                shutil.copy2(source.library_path, arch_dir / source.library_name)
                src_sig = source.library_path.with_name(source.library_name + ".sig")
                if src_sig.is_file():
                    shutil.copy2(src_sig, arch_dir / (source.library_name + ".sig"))

                if target_dir.exists():
                    if _cache_matches(target_dir, source):
                        shutil.rmtree(staging, ignore_errors=True)
                        return target_dir.resolve()
                    stale = root / f".old-{source.version}-{uuid.uuid4().hex[:6]}"
                    try:
                        target_dir.replace(stale)
                    except OSError:
                        shutil.rmtree(target_dir, ignore_errors=True)
                    else:
                        shutil.rmtree(stale, ignore_errors=True)
                staging.replace(target_dir)
                return target_dir.resolve()
            except Exception:
                shutil.rmtree(staging, ignore_errors=True)
                raise


def resolve_cdm_dir(
    mode: str = "auto",
    custom_path: str = "",
    *,
    cache_root: Path | None = None,
    sync_cache: bool = True,
) -> tuple[Path | None, WidevineInfo | None, str]:
    """Resolve the active WidevineCdm directory to pass to Chromium.

    Returns ``(resolved_dir, source_info, reason)``.
    ``reason`` is ``""`` when resolved, otherwise one of:
    ``"disabled"``, ``"unsupported_platform"``, ``"invalid_custom_path"``, ``"not_found"``.
    """
    env_val = os.environ.get("MOLTSKIN_WIDEVINE_CDM_PATH", "").strip()
    if env_val:
        if env_val.lower() in ("0", "off", "false", "none", "disabled"):
            return (None, None, "disabled")
        env_info = validate_cdm_dir(env_val, source="env")
        if env_info is None:
            _log.warning("Ignoring invalid MOLTSKIN_WIDEVINE_CDM_PATH=%r", env_val)
            return (None, None, "invalid_custom_path")
        return (_finalize_resolved(env_info, cache_root=cache_root, sync_cache=sync_cache), env_info, "")

    norm_mode = normalize_mode(mode)
    if norm_mode == "off":
        return (None, None, "disabled")
    if host_cdm_target() is None:
        return (None, None, "unsupported_platform")

    root = (cache_root or (config.DATA_DIR / "widevine")).expanduser()

    if norm_mode == "custom":
        clean = sanitize_custom_path(custom_path)
        info = validate_cdm_dir(clean, source="custom") if clean else None
        if info is None:
            return (None, None, "invalid_custom_path")
        return (_finalize_resolved(info, cache_root=root, sync_cache=sync_cache), info, "")

    # Auto mode: prefer locally installed browser, falling back to an existing shared cache
    info = discover_system_cdm()
    if info is None and root.is_dir():
        info = validate_cdm_dir(root, source="cached")
    if info is None:
        return (None, None, "not_found")
    return (_finalize_resolved(info, cache_root=root, sync_cache=sync_cache), info, "")


def _finalize_resolved(
    info: WidevineInfo,
    *,
    cache_root: Path | None,
    sync_cache: bool,
) -> Path:
    if not sync_cache or info.source == "cached":
        return info.path
    try:
        return sync_shared_cache(info, cache_root=cache_root)
    except OSError as exc:
        _log.warning("Widevine shared cache sync failed (%s); falling back to source dir %s", exc, info.path)
        return info.path


def get_status(
    *,
    mode: str = "auto",
    custom_path: str = "",
    capabilities: frozenset[str] | set[str] | None = None,
    cache_root: Path | None = None,
) -> dict[str, Any]:
    """Return UI/API-friendly Widevine CDM readiness status without writing to disk."""
    from moltskin._chromium.native import WIDEVINE_CDM_PATH_CAPABILITY

    norm_mode = normalize_mode(mode)
    clean_custom = sanitize_custom_path(custom_path)
    kernel_supported = bool(capabilities and WIDEVINE_CDM_PATH_CAPABILITY in capabilities)
    env_override = bool(os.environ.get("MOLTSKIN_WIDEVINE_CDM_PATH", "").strip())

    resolved_dir, info, reason = resolve_cdm_dir(
        mode=norm_mode,
        custom_path=clean_custom,
        cache_root=cache_root,
        sync_cache=False,
    )
    root = (cache_root or (config.DATA_DIR / "widevine")).expanduser()
    cached_dir = (root / info.version) if info is not None else None
    has_cache = bool(cached_dir and info is not None and _cache_matches(cached_dir, info))

    if env_override:
        effective_mode = "env_off" if reason == "disabled" else "env"
        if reason:
            effective_reason = reason
        elif not kernel_supported:
            effective_reason = "kernel_unsupported"
        else:
            effective_reason = ""
    else:
        effective_mode = norm_mode
        if norm_mode == "off":
            effective_reason = "disabled"
        elif reason:
            effective_reason = reason
        elif not kernel_supported:
            effective_reason = "kernel_unsupported"
        else:
            effective_reason = ""

    return {
        "mode": norm_mode,
        "effective_mode": effective_mode,
        "env_override": env_override,
        "custom_path": clean_custom,
        "kernel_supported": kernel_supported,
        "ready": bool(kernel_supported and resolved_dir is not None and effective_reason == ""),
        "detected": info is not None,
        "source": info.source if info else "",
        "version": info.version if info else "",
        "source_path": str(info.path) if info else "",
        "cache_path": str(cached_dir) if has_cache else "",
        "reason": effective_reason,
    }
