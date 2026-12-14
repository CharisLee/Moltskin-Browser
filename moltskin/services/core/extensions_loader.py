"""Open-Core extension discovery and lifecycle registry for Moltskin.

Allows proprietary or third-party vertical workspace modules (e.g. Moltskin Sales Pro)
to live in independent repositories and mount cleanly onto the MIT Moltskin host via:

1. Bundled ``<app_root>/extensions/<name>/moltskin_extension.py`` directories
   (used by packaged desktop apps and local drop-in installs).
2. Explicit ``MOLTSKIN_EXTENSION_DIRS`` environment variable (``os.pathsep``-separated).
3. Installed Python entry points under group ``moltskin.extensions``.

Set ``MOLTSKIN_DISABLE_EXTENSIONS=1`` to boot strictly in pure Open-Core mode.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from importlib import util as importlib_util
import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Any

from fastapi import APIRouter, FastAPI

from . import config

logger = logging.getLogger("moltskin.extensions")

_EXT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_EXT_ASSET_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")

_LOADED: list[MoltskinExtension] | None = None


@dataclass(frozen=True)
class MoltskinExtension:
    """Declarative descriptor returned by an extension's ``register()`` callable."""

    id: str
    name: str
    version: str = "0.1.0"
    routers: tuple[APIRouter, ...] = ()
    on_startup: Callable[[FastAPI], None] | None = None
    on_shutdown: Callable[[FastAPI], None] | None = None
    web_dir: Path | None = None
    stylesheets: tuple[str, ...] = ()
    scripts: tuple[str, ...] = ()
    svg_partials: tuple[str, ...] = ()
    sidebar_partials: tuple[str, ...] = ()
    page_partials: tuple[str, ...] = ()
    workspace_modes: tuple[dict[str, Any], ...] = ()
    profile_modules: tuple[dict[str, str], ...] = ()


def _validate_extension(ext: Any, source: str) -> MoltskinExtension | None:
    if not isinstance(ext, MoltskinExtension):
        logger.warning("Ignoring invalid Moltskin extension from %s: expected MoltskinExtension", source)
        return None
    if not _EXT_ID_RE.fullmatch(ext.id or ""):
        logger.warning("Ignoring extension with invalid id %r from %s", ext.id, source)
        return None
    for stem in (*ext.stylesheets, *ext.scripts):
        if not _EXT_ASSET_STEM_RE.fullmatch(stem):
            logger.warning("Ignoring extension %s: invalid asset stem %r", ext.id, stem)
            return None
    if ext.web_dir is not None and not Path(ext.web_dir).is_dir():
        logger.warning("Extension %s declared missing web_dir %s", ext.id, ext.web_dir)
    return ext


def _load_from_directory(ext_dir: Path) -> MoltskinExtension | None:
    shim = ext_dir / "moltskin_extension.py"
    if not shim.is_file():
        return None
    resolved = ext_dir.resolve()
    if str(resolved) not in sys.path:
        sys.path.insert(0, str(resolved))
    mod_name = f"_moltskin_ext_{re.sub(r'[^a-zA-Z0-9_]', '_', resolved.name)}"
    try:
        spec = importlib_util.spec_from_file_location(mod_name, shim)
        if spec is None or spec.loader is None:
            return None
        mod = importlib_util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        register_fn = getattr(mod, "register", None)
        if not callable(register_fn):
            logger.warning("Extension shim %s has no callable register()", shim)
            return None
        return _validate_extension(register_fn(), str(shim))
    except Exception as exc:  # noqa: BLE001 - third-party extension errors must not break core host
        logger.warning("Failed to load extension from %s: %s", shim, exc)
        return None


def _bundled_extension_dirs() -> list[Path]:
    dirs: list[Path] = []
    app_root = config.WEB_DIR.resolve().parent
    bundled = app_root / "extensions"
    if bundled.is_dir():
        for child in sorted(bundled.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                dirs.append(child)
    raw_env = os.environ.get("MOLTSKIN_EXTENSION_DIRS", "").strip()
    if raw_env:
        for entry in raw_env.split(os.pathsep):
            p = Path(entry.strip()).expanduser()
            if p.is_dir():
                dirs.append(p)
    return dirs


def discover_extensions(*, force_reload: bool = False) -> tuple[MoltskinExtension, ...]:
    """Discover and cache installed Moltskin extensions."""
    global _LOADED
    if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
        _LOADED = []
        return ()
    if _LOADED is not None and not force_reload:
        return tuple(_LOADED)

    found: dict[str, MoltskinExtension] = {}

    # 1. Bundled <app_root>/extensions/* and explicit MOLTSKIN_EXTENSION_DIRS
    for ext_dir in _bundled_extension_dirs():
        ext = _load_from_directory(ext_dir)
        if ext and ext.id not in found:
            found[ext.id] = ext

    # 2. Installed Python package entry points (`moltskin.extensions`)
    try:
        eps = importlib_metadata.entry_points(group="moltskin.extensions")
    except Exception:  # noqa: BLE001
        eps = ()
    for ep in eps:
        try:
            register_fn = ep.load()
            ext = _validate_extension(register_fn(), f"entry_point:{ep.name}")
            if ext and ext.id not in found:
                found[ext.id] = ext
        except Exception as exc:  # noqa: BLE001 - never break core host
            logger.warning("Failed to load entry_point extension %s: %s", ep.name, exc)

    _LOADED = list(found.values())
    return tuple(_LOADED)


def loaded_extensions() -> tuple[MoltskinExtension, ...]:
    """Return currently loaded extensions (discovering lazily if needed)."""
    return discover_extensions(force_reload=False)


def get_extension(ext_id: str) -> MoltskinExtension | None:
    for ext in loaded_extensions():
        if ext.id == ext_id:
            return ext
    return None


def resolve_extension_web_file(ext: MoltskinExtension, rel_path: str) -> Path | None:
    """Safely resolve a file path strictly contained inside ``ext.web_dir``."""
    if ext.web_dir is None:
        return None
    root = Path(ext.web_dir).resolve()
    target = (root / rel_path).resolve()
    if not str(target).startswith(str(root) + os.sep) or not target.is_file():
        return None
    return target


def extension_manifest() -> list[dict[str, Any]]:
    """Return CSP-safe frontend metadata for all active extensions."""
    out: list[dict[str, Any]] = []
    for ext in loaded_extensions():
        out.append(
            {
                "id": ext.id,
                "name": ext.name,
                "version": ext.version,
                "workspace_modes": list(ext.workspace_modes),
                "profile_modules": list(ext.profile_modules),
            }
        )
    return out


def extension_manifest_json() -> str:
    return json.dumps(extension_manifest(), ensure_ascii=False, separators=(",", ":"))


def run_startup_hooks(app: FastAPI) -> None:
    for ext in loaded_extensions():
        if ext.on_startup is not None:
            try:
                ext.on_startup(app)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Extension %s startup hook failed: %s", ext.id, exc)


def run_shutdown_hooks(app: FastAPI) -> None:
    for ext in reversed(loaded_extensions()):
        if ext.on_shutdown is not None:
            try:
                ext.on_shutdown(app)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Extension %s shutdown hook failed: %s", ext.id, exc)
