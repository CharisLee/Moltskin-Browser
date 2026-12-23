"""Open-Core extension discovery, runtime lifecycle, and plugin registry for Moltskin.

Allows official optional workspaces (under ``moltskin/plugins/<name>/``) as well as
proprietary or third-party plugins to mount cleanly onto the MIT Moltskin host via:

1. Bundled ``<app_root>/extensions/<name>/moltskin_extension.py`` directories
   (used by packaged desktop apps and local private drop-in installs).
2. Explicit ``MOLTSKIN_EXTENSION_DIRS`` environment variable (``os.pathsep``-separated)
   and user-registered local plugin directories persisted in SQLite settings.
3. Built-in open-source optional plugins under ``moltskin/plugins/<name>/``.
4. Installed Python entry points under group ``moltskin.extensions``.

Set ``MOLTSKIN_DISABLE_EXTENSIONS=1`` to boot strictly in pure Open-Core mode.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from importlib import metadata as importlib_metadata
from importlib import util as importlib_util
import json
import logging
import os
from pathlib import Path
import re
import sys
from threading import RLock
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException

from . import config

logger = logging.getLogger("moltskin.extensions")

_EXT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_EXT_ASSET_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
_EXT_API_PREFIX_RE = re.compile(r"^/api/v1/[a-z0-9][a-z0-9_-]{1,47}(?:/[a-z0-9][a-z0-9_-]{0,47})*$")
_RESERVED_API_PREFIXES = (
    "/api/v1/auth",
    "/api/v1/security",
    "/api/v1/system",
    "/api/v1/vault",
    "/api/v1/backup",
    "/api/v1/sync",
    "/api/v1/plugins",
    "/api/v1/export",
    "/api/v1/settings",
    "/api/v1/profiles",
    "/api/v1/proxies",
    "/api/v1/groups",
    "/api/v1/tags",
    "/api/v1/cookies",
    "/api/v1/extensions",
    "/api/v1/schedules",
    "/api/v1/kernels",
    "/api/v1/table-import",
    "/api/v1/compat",
    "/api/v1/agent",
    "/api/v1/jobs",
    "/api/v1/default-browser",
    "/api/v1/memory-pool",
    "/api/v1/email-otp",
    "/api/v1/sms-inbox",
    "/api/v1/stats",
    "/api/v1/engine",
    "/api/v1/trash",
    "/api/v1/team-sync",
)

_PLUGIN_STATES_SETTING = "moltskin_plugin_states"
_PLUGIN_DIRS_SETTING = "moltskin_plugin_dirs"

_REGISTRY_LOCK = RLock()
_LOADED: list[MoltskinExtension] | None = None
_ALL_RECORDS: dict[str, _PluginRecord] | None = None
_STARTED_IDS: set[str] = set()


@dataclass(frozen=True)
class MoltskinExtension:
    """Declarative descriptor returned by an extension's ``register()`` callable."""

    id: str
    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    default_enabled: bool = True
    routers: tuple[APIRouter, ...] = ()
    api_prefixes: tuple[str, ...] = ()
    on_startup: Callable[[FastAPI], None] | None = None
    on_shutdown: Callable[[FastAPI], None] | None = None
    web_dir: Path | None = None
    stylesheets: tuple[str, ...] = ()
    scripts: tuple[str, ...] = ()
    svg_partials: tuple[str, ...] = ()
    sidebar_partials: tuple[str, ...] = ()
    page_partials: tuple[str, ...] = ()
    modal_partials: tuple[str, ...] = ()
    workspace_modes: tuple[dict[str, Any], ...] = ()
    profile_modules: tuple[dict[str, str], ...] = ()
    mcp_register: Callable[[Any, Callable[..., Any]], None] | None = None
    agent_tools: tuple[dict[str, Any], ...] = ()
    agent_tool_handlers: tuple[tuple[str, Callable[[dict[str, Any]], dict[str, Any]]], ...] = ()
    scheduler_actions: tuple[tuple[str, Callable[..., Any]], ...] = ()


@dataclass
class _PluginRecord:
    id: str
    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    default_enabled: bool = True
    source: str = ""
    path: str = ""
    ext: MoltskinExtension | None = None
    workspace_modes: tuple[dict[str, Any], ...] = ()
    profile_modules: tuple[dict[str, str], ...] = ()
    has_mcp_tools: bool = False
    agent_tool_count: int = 0
    entry_point: Any = None


def _record_from_extension(
    ext: MoltskinExtension,
    *,
    source: str,
    path: str = "",
    entry_point: Any = None,
) -> _PluginRecord:
    return _PluginRecord(
        id=ext.id,
        name=ext.name,
        version=ext.version,
        description=ext.description,
        author=ext.author,
        default_enabled=bool(ext.default_enabled),
        source=source,
        path=path,
        ext=ext,
        workspace_modes=tuple(ext.workspace_modes or ()),
        profile_modules=tuple(ext.profile_modules or ()),
        has_mcp_tools=ext.mcp_register is not None,
        agent_tool_count=len(ext.agent_tools or ()),
        entry_point=entry_point,
    )


def _safe_literal_eval(node: ast.AST | None, env: dict[str, Any] | None = None) -> tuple[bool, Any]:
    if node is None:
        return False, None
    if isinstance(node, ast.Name) and env and node.id in env:
        return True, env[node.id]
    try:
        return True, ast.literal_eval(node)
    except (ValueError, TypeError):
        return False, None


def _inspect_directory_metadata(ext_dir: Path, source: str) -> _PluginRecord | None:
    """Extract plugin descriptor metadata without importing or executing any Python code."""
    shim = ext_dir / "moltskin_extension.py"
    if not shim.is_file():
        return None
    resolved = ext_dir.resolve()
    meta: dict[str, Any] = {}

    for manifest_name in ("plugin.json", "manifest.json"):
        manifest_path = resolved / manifest_name
        if manifest_path.is_file():
            try:
                raw = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    meta.update(raw)
                    break
            except (OSError, ValueError):
                pass

    try:
        src_text = shim.read_text(encoding="utf-8")
        tree = ast.parse(src_text, filename=str(shim))
    except (OSError, SyntaxError, UnicodeDecodeError):
        tree = None

    if tree is not None:
        const_env: dict[str, Any] = {}
        for stmt in tree.body:
            target_name: str | None = None
            val_node: ast.AST | None = None
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                target_name = stmt.targets[0].id
                val_node = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                target_name = stmt.target.id
                val_node = stmt.value
            if target_name and val_node is not None:
                ok_val, lit = _safe_literal_eval(val_node)
                if ok_val:
                    const_env[target_name] = lit

        for stmt in tree.body:
            if not isinstance(stmt, ast.FunctionDef) or stmt.name != "register":
                continue
            for node in ast.walk(stmt):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                func_name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else (func.attr if isinstance(func, ast.Attribute) else "")
                )
                if func_name != "MoltskinExtension":
                    continue
                for kw in node.keywords:
                    if not kw.arg:
                        continue
                    if kw.arg == "mcp_register":
                        meta.setdefault(
                            "has_mcp_tools",
                            not (isinstance(kw.value, ast.Constant) and kw.value.value is None),
                        )
                        continue
                    ok_val, lit = _safe_literal_eval(kw.value, const_env)
                    if not ok_val:
                        continue
                    if kw.arg == "agent_tools" and isinstance(lit, (list, tuple)):
                        meta.setdefault("agent_tool_count", len(lit))
                    elif kw.arg in (
                        "id",
                        "name",
                        "version",
                        "description",
                        "author",
                        "default_enabled",
                        "workspace_modes",
                        "profile_modules",
                    ):
                        meta.setdefault(kw.arg, lit)
                break
            break

    ext_id = str(meta.get("id") or "").strip()
    if not ext_id and _EXT_ID_RE.fullmatch(resolved.name):
        ext_id = resolved.name
    if not ext_id or not _EXT_ID_RE.fullmatch(ext_id):
        return None

    raw_ws = meta.get("workspace_modes")
    ws_modes = tuple(x for x in raw_ws if isinstance(x, dict)) if isinstance(raw_ws, (list, tuple)) else ()
    raw_pm = meta.get("profile_modules")
    prof_mods = tuple(x for x in raw_pm if isinstance(x, dict)) if isinstance(raw_pm, (list, tuple)) else ()
    return _PluginRecord(
        id=ext_id,
        name=str(meta.get("name") or ext_id),
        version=str(meta.get("version") or "0.1.0"),
        description=str(meta.get("description") or ""),
        author=str(meta.get("author") or ""),
        default_enabled=bool(meta.get("default_enabled", True)),
        source=source,
        path=str(resolved),
        ext=None,
        workspace_modes=ws_modes,
        profile_modules=prof_mods,
        has_mcp_tools=bool(meta.get("has_mcp_tools", False)),
        agent_tool_count=int(meta.get("agent_tool_count") or 0),
    )


def _read_db_setting_safe(key: str, default: Any) -> Any:
    """Read a JSON setting without failing before ``db.init_db()`` runs."""
    try:
        from . import db

        if not config.DB_PATH.exists():
            return default
        val = db.get_setting(key, default)
        return val if isinstance(val, type(default)) else default
    except Exception:  # noqa: BLE001 - DB may not be initialized at import time
        return default


def _write_db_setting_safe(key: str, value: Any) -> None:
    from . import db

    db.init_db()
    db.set_setting(key, value)


def _saved_plugin_states() -> dict[str, bool]:
    raw = _read_db_setting_safe(_PLUGIN_STATES_SETTING, {})
    return {str(k): bool(v) for k, v in raw.items() if isinstance(k, str)}


def _is_safe_user_plugin_dir(resolved: Path) -> bool:
    """Reject local plugin dirs located inside ``config.DATA_DIR`` (e.g. untrusted backup/extension uploads)."""
    try:
        data_root = config.DATA_DIR.resolve()
        if resolved == data_root or resolved.is_relative_to(data_root):
            return False
    except OSError:
        return False
    return True


def _saved_user_plugin_dirs() -> list[str]:
    raw = _read_db_setting_safe(_PLUGIN_DIRS_SETTING, [])
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        clean = item.strip()
        if not clean:
            continue
        try:
            resolved = Path(clean).expanduser().resolve()
        except OSError:
            continue
        if not _is_safe_user_plugin_dir(resolved):
            logger.warning("Skipping untrusted user plugin directory inside DATA_DIR: %s", resolved)
            continue
        res_str = str(resolved)
        if res_str not in seen:
            seen.add(res_str)
            out.append(res_str)
    return out


def _builtin_plugins_root() -> Path:
    return Path(__file__).resolve().parents[2] / "plugins"


def _bundled_root() -> Path:
    return config.WEB_DIR.resolve().parent / "extensions"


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
    try:
        builtin_root = _builtin_plugins_root().resolve()
        if resolved.parent == builtin_root and (resolved / "__init__.py").is_file():
            mod = import_module(f"moltskin.plugins.{resolved.name}.moltskin_extension")
            register_fn = getattr(mod, "register", None)
            if not callable(register_fn):
                logger.warning("Extension shim %s has no callable register()", shim)
                return None
            return _validate_extension(register_fn(), str(shim))
    except Exception as exc:  # noqa: BLE001 - built-in plugin errors must not break core host
        logger.warning("Failed to load built-in extension from %s: %s", shim, exc)
        return None

    if str(resolved) not in sys.path:
        sys.path.insert(0, str(resolved))
    pkg_name = f"_moltskin_ext_{re.sub(r'[^a-zA-Z0-9_]', '_', resolved.name)}"
    try:
        if (resolved / "__init__.py").is_file():
            pkg_spec = importlib_util.spec_from_file_location(
                pkg_name,
                resolved / "__init__.py",
                submodule_search_locations=[str(resolved)],
            )
            if pkg_spec is not None and pkg_spec.loader is not None:
                pkg_mod = importlib_util.module_from_spec(pkg_spec)
                sys.modules[pkg_name] = pkg_mod
                pkg_spec.loader.exec_module(pkg_mod)
            mod_name = f"{pkg_name}.moltskin_extension"
        else:
            mod_name = pkg_name
        spec = importlib_util.spec_from_file_location(mod_name, shim)
        if spec is None or spec.loader is None:
            return None
        mod = importlib_util.module_from_spec(spec)
        sys.modules[mod_name] = mod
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
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        try:
            res = p.resolve()
        except OSError:
            return
        if res not in seen and res.is_dir():
            seen.add(res)
            dirs.append(res)

    # 1. Bundled <app_root>/extensions/* (private/commercial drop-ins take highest precedence)
    bundled = _bundled_root()
    if bundled.is_dir():
        for child in sorted(bundled.iterdir()):
            if child.is_dir() and not child.name.startswith("."):
                _add(child)

    # 2. Explicit MOLTSKIN_EXTENSION_DIRS env var
    raw_env = os.environ.get("MOLTSKIN_EXTENSION_DIRS", "").strip()
    if raw_env:
        for entry in raw_env.split(os.pathsep):
            p = Path(entry.strip()).expanduser()
            _add(p)

    # 3. User-registered local plugin directories persisted in SQLite settings
    for entry in _saved_user_plugin_dirs():
        _add(Path(entry).expanduser())

    # 4. Built-in official optional plugins under moltskin/plugins/*
    builtin_root = _builtin_plugins_root()
    if builtin_root.is_dir():
        for child in sorted(builtin_root.iterdir()):
            if child.is_dir() and not child.name.startswith((".", "_")):
                _add(child)

    return dirs


def _classify_dir_source(ext_dir: Path) -> str:
    resolved = ext_dir.resolve()
    try:
        bundled = _bundled_root().resolve()
        if resolved.parent == bundled:
            return "bundled"
    except OSError:
        pass
    try:
        builtin = _builtin_plugins_root().resolve()
        if resolved.parent == builtin:
            return "builtin"
    except OSError:
        pass
    for raw in _saved_user_plugin_dirs():
        try:
            if Path(raw).expanduser().resolve() == resolved:
                return "user_dir"
        except OSError:
            continue
    return "env"


def _is_enabled_in_states(ext: MoltskinExtension, states: dict[str, bool]) -> bool:
    if ext.id in states:
        return bool(states[ext.id])
    return bool(ext.default_enabled)


def _is_record_enabled(rec: _PluginRecord, states: dict[str, bool]) -> bool:
    if rec.id in states:
        return bool(states[rec.id])
    return bool(rec.default_enabled)


def _materialize_record(rec: _PluginRecord) -> MoltskinExtension | None:
    """Import and register a previously unloaded plugin record on demand."""
    if rec.ext is not None:
        return rec.ext
    ext: MoltskinExtension | None = None
    if rec.source == "entry_point" and rec.entry_point is not None:
        try:
            register_fn = rec.entry_point.load()
            ext = _validate_extension(register_fn(), f"entry_point:{rec.entry_point.name}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to load entry_point extension %s: %s", rec.entry_point.name, exc)
            return None
    elif rec.path:
        ext = _load_from_directory(Path(rec.path))
    if ext is None:
        return None
    rec.ext = ext
    rec.name = ext.name
    rec.version = ext.version
    rec.description = ext.description
    rec.author = ext.author
    rec.default_enabled = bool(ext.default_enabled)
    rec.workspace_modes = tuple(ext.workspace_modes or ())
    rec.profile_modules = tuple(ext.profile_modules or ())
    rec.has_mcp_tools = ext.mcp_register is not None
    rec.agent_tool_count = len(ext.agent_tools or ())
    return ext


def ensure_extension_loaded(ext_id: str) -> MoltskinExtension | None:
    """Return a loaded MoltskinExtension by id, materializing it on demand if discovered."""
    with _REGISTRY_LOCK:
        records = discover_all_records(force_reload=False)
        rec = records.get(ext_id)
        if rec is None:
            return None
        return _materialize_record(rec)


def discover_all_records(*, force_reload: bool = False) -> dict[str, _PluginRecord]:
    """Discover all installed/bundled/builtin Moltskin plugins without executing disabled ones."""
    global _ALL_RECORDS, _LOADED
    with _REGISTRY_LOCK:
        if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
            _ALL_RECORDS = {}
            _LOADED = []
            return {}
        if _ALL_RECORDS is not None and not force_reload:
            return dict(_ALL_RECORDS)

        states = _saved_plugin_states()
        found: dict[str, _PluginRecord] = {}

        # 1. Directory-based extensions (bundled, env, user_dir, builtin).
        # Inspect static metadata first so disabled plugins are NEVER imported or executed.
        for ext_dir in _bundled_extension_dirs():
            source = _classify_dir_source(ext_dir)
            meta = _inspect_directory_metadata(ext_dir, source)
            if meta is not None:
                if meta.id in found:
                    continue
                if not _is_record_enabled(meta, states):
                    found[meta.id] = meta
                    continue
                ext = _load_from_directory(ext_dir)
                if ext and ext.id not in found:
                    found[ext.id] = _record_from_extension(
                        ext, source=source, path=str(ext_dir.resolve())
                    )
                continue

            # Fallback for dynamic-id plugins only if the directory name isn't explicitly disabled.
            if states.get(ext_dir.name) is False:
                continue
            ext = _load_from_directory(ext_dir)
            if ext and ext.id not in found:
                found[ext.id] = _record_from_extension(
                    ext, source=source, path=str(ext_dir.resolve())
                )

        # 2. Installed Python package entry points (`moltskin.extensions`)
        try:
            eps = importlib_metadata.entry_points(group="moltskin.extensions")
        except Exception:  # noqa: BLE001
            eps = ()
        for ep in eps:
            ep_id = str(getattr(ep, "name", "") or "").strip()
            if ep_id in found:
                continue
            if ep_id and states.get(ep_id) is False:
                found[ep_id] = _PluginRecord(
                    id=ep_id,
                    name=ep_id,
                    source="entry_point",
                    path=f"entry_point:{ep_id}",
                    ext=None,
                    entry_point=ep,
                )
                continue
            try:
                register_fn = ep.load()
                ext = _validate_extension(register_fn(), f"entry_point:{ep.name}")
                if ext and ext.id not in found:
                    found[ext.id] = _record_from_extension(
                        ext,
                        source="entry_point",
                        path=f"entry_point:{ep.name}",
                        entry_point=ep,
                    )
            except Exception as exc:  # noqa: BLE001 - never break core host
                logger.warning("Failed to load entry_point extension %s: %s", ep.name, exc)

        _ALL_RECORDS = found
        _LOADED = [
            rec.ext
            for rec in found.values()
            if rec.ext is not None and _is_record_enabled(rec, states)
        ]
        return dict(found)


def discover_extensions(*, force_reload: bool = False) -> tuple[MoltskinExtension, ...]:
    """Discover and return currently enabled Moltskin extensions."""
    global _LOADED
    with _REGISTRY_LOCK:
        if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
            _LOADED = []
            return ()
        if _LOADED is not None and not force_reload:
            return tuple(_LOADED)
        records = discover_all_records(force_reload=force_reload)
        states = _saved_plugin_states()
        _LOADED = [
            rec.ext
            for rec in records.values()
            if rec.ext is not None and _is_record_enabled(rec, states)
        ]
        return tuple(_LOADED)


def loaded_extensions() -> tuple[MoltskinExtension, ...]:
    """Return currently enabled extensions (discovering lazily if needed)."""
    return discover_extensions(force_reload=False)


def get_extension(ext_id: str) -> MoltskinExtension | None:
    for ext in loaded_extensions():
        if ext.id == ext_id:
            return ext
    return None


def is_extension_enabled(ext_id: str) -> bool:
    if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
        return False
    return get_extension(ext_id) is not None


def _make_enabled_gate(ext_id: str) -> Callable[[], None]:
    def _gate() -> None:
        if not is_extension_enabled(ext_id):
            raise HTTPException(
                status_code=404,
                detail={"code": "PLUGIN_DISABLED", "message": f"插件 {ext_id} 未启用或已卸载"},
            )

    return _gate


def mount_extension_routers(app: FastAPI, ext: MoltskinExtension) -> bool:
    """Idempotently mount an extension's routers onto ``app`` with a runtime active gate."""
    mounted: set[str] | None = getattr(app.state, "_moltskin_mounted_extensions", None)
    if mounted is None:
        mounted = set()
        app.state._moltskin_mounted_extensions = mounted
    if ext.id in mounted:
        return False
    gate = Depends(_make_enabled_gate(ext.id))
    for ext_router in ext.routers:
        app.include_router(ext_router, dependencies=[gate])
    mounted.add(ext.id)
    return True


def mount_all_extensions(app: FastAPI, *, force_reload: bool = False) -> None:
    """Discover plugins and mount gated routers only for loaded/enabled extensions."""
    records = discover_all_records(force_reload=force_reload)
    for rec in records.values():
        if rec.ext is not None:
            mount_extension_routers(app, rec.ext)


def _normalize_safe_extension_api_prefix(raw: Any) -> str | None:
    """Validate and normalize a plugin-declared API prefix so it can never shadow core/admin routes."""
    pref = str(raw or "").strip().rstrip("/")
    if not pref or not _EXT_API_PREFIX_RE.fullmatch(pref):
        return None
    for reserved in _RESERVED_API_PREFIXES:
        if (
            pref == reserved
            or pref.startswith(reserved + "/")
            or reserved.startswith(pref + "/")
        ):
            return None
    return pref


def allowed_extension_api_prefixes() -> tuple[str, ...]:
    """Return safe API prefixes declared by enabled plugins for ``browser-control`` ACL."""
    out: list[str] = []
    for ext in loaded_extensions():
        for raw in ext.api_prefixes:
            pref = _normalize_safe_extension_api_prefix(raw)
            if not pref:
                continue
            if pref not in out:
                out.append(pref)
    return tuple(out)


def active_agent_tool_schemas() -> list[dict[str, Any]]:
    """Return OpenAI-format agent tool schemas contributed by currently enabled plugins."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ext in loaded_extensions():
        for schema in ext.agent_tools or ():
            if not isinstance(schema, dict):
                continue
            fn = schema.get("function") or {}
            name = str(fn.get("name") or "").strip()
            if name and name not in seen:
                seen.add(name)
                out.append(schema)
    return out


def resolve_agent_tool_handler(tool_name: str) -> Callable[[dict[str, Any]], dict[str, Any]] | None:
    """Resolve an active plugin-provided Side Agent tool handler by tool name."""
    target = str(tool_name or "").strip()
    if not target:
        return None
    for ext in loaded_extensions():
        for name, fn in ext.agent_tool_handlers or ():
            if name == target and callable(fn):
                return fn
    return None


def _register_extension_runtime_hooks(ext: MoltskinExtension) -> None:
    if not ext.scheduler_actions:
        return
    try:
        from . import scheduler

        for action_name, handler in ext.scheduler_actions:
            scheduler.register_action(action_name, handler)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to register scheduler actions for %s: %s", ext.id, exc)


def _unregister_extension_runtime_hooks(ext: MoltskinExtension) -> None:
    if not ext.scheduler_actions:
        return
    try:
        from . import scheduler

        for action_name, _ in ext.scheduler_actions:
            scheduler.unregister_action(action_name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to unregister scheduler actions for %s: %s", ext.id, exc)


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
    """Return CSP-safe frontend metadata for all enabled extensions."""
    out: list[dict[str, Any]] = []
    for ext in loaded_extensions():
        out.append(
            {
                "id": ext.id,
                "name": ext.name,
                "version": ext.version,
                "description": ext.description,
                "workspace_modes": list(ext.workspace_modes),
                "profile_modules": list(ext.profile_modules),
            }
        )
    return out


def extension_manifest_json() -> str:
    return json.dumps(extension_manifest(), ensure_ascii=False, separators=(",", ":"))


def list_extensions_status() -> dict[str, Any]:
    """Return full status of all discovered plugins for the Plugin Manager UI/API."""
    disabled_by_env = os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1"
    if disabled_by_env:
        return {"disabled_by_env": True, "plugins": []}
    records = discover_all_records(force_reload=False)
    states = _saved_plugin_states()
    items: list[dict[str, Any]] = []
    for rec in records.values():
        enabled = _is_record_enabled(rec, states)
        items.append(
            {
                "id": rec.id,
                "name": rec.name,
                "version": rec.version,
                "description": rec.description,
                "author": rec.author,
                "source": rec.source,
                "path": rec.path if rec.source == "user_dir" else "",
                "removable": rec.source == "user_dir",
                "enabled": enabled,
                "default_enabled": bool(rec.default_enabled),
                "workspace_modes": list(rec.workspace_modes),
                "profile_modules": list(rec.profile_modules),
                "has_mcp_tools": bool(rec.has_mcp_tools),
                "agent_tool_count": int(rec.agent_tool_count),
            }
        )
    return {"disabled_by_env": False, "plugins": items}


def set_extension_enabled(app: FastAPI, ext_id: str, enabled: bool) -> dict[str, Any]:
    """Enable or disable a discovered plugin at runtime and persist the preference."""
    global _LOADED
    if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
        raise RuntimeError("当前以 MOLTSKIN_DISABLE_EXTENSIONS=1 纯核心模式运行，无法切换插件")
    with _REGISTRY_LOCK:
        records = discover_all_records(force_reload=False)
        rec = records.get(ext_id)
        if rec is None:
            raise KeyError(f"插件不存在：{ext_id}")
        ext = rec.ext
        if enabled and ext is None:
            ext = _materialize_record(rec)
            if ext is None:
                raise ValueError(f"插件 {ext_id} 入口加载失败或未返回有效的 MoltskinExtension 描述对象")
        states = _saved_plugin_states()
        states[ext_id] = bool(enabled)
        _write_db_setting_safe(_PLUGIN_STATES_SETTING, states)
        _LOADED = [
            r.ext
            for r in records.values()
            if r.ext is not None and _is_record_enabled(r, states)
        ]
        if enabled and ext is not None:
            mount_extension_routers(app, ext)
            _register_extension_runtime_hooks(ext)
            if ext.on_startup is not None and ext.id not in _STARTED_IDS:
                try:
                    ext.on_startup(app)
                    _STARTED_IDS.add(ext.id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Extension %s startup hook failed: %s", ext.id, exc)
        elif not enabled and ext is not None:
            _unregister_extension_runtime_hooks(ext)
            if ext.on_shutdown is not None and ext.id in _STARTED_IDS:
                try:
                    ext.on_shutdown(app)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Extension %s shutdown hook failed: %s", ext.id, exc)
                finally:
                    _STARTED_IDS.discard(ext.id)
    return next(p for p in list_extensions_status()["plugins"] if p["id"] == ext_id)


def load_user_extension_dir(app: FastAPI, raw_path: str) -> dict[str, Any]:
    """Validate, register, mount, and enable a local plugin directory at runtime."""
    if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
        raise RuntimeError("当前以 MOLTSKIN_DISABLE_EXTENSIONS=1 纯核心模式运行，无法加载插件")
    clean = str(raw_path or "").strip()
    if not clean:
        raise ValueError("插件目录路径不能为空")
    target = Path(clean).expanduser()
    if not target.is_dir():
        raise ValueError(f"插件目录不存在：{clean}")
    resolved = target.resolve()
    if not _is_safe_user_plugin_dir(resolved):
        raise ValueError("不允许从数据目录（DATA_DIR）加载本地应用插件，请放置到独立的受信任目录")
    shim = resolved / "moltskin_extension.py"
    if not shim.is_file():
        raise ValueError("该目录缺少 moltskin_extension.py 入口文件")
    ext = _load_from_directory(resolved)
    if ext is None:
        raise ValueError("插件入口加载失败或未返回有效的 MoltskinExtension 描述对象")

    with _REGISTRY_LOCK:
        dirs = _saved_user_plugin_dirs()
        res_str = str(resolved)
        if res_str not in dirs:
            dirs.append(res_str)
            _write_db_setting_safe(_PLUGIN_DIRS_SETTING, dirs)
        states = _saved_plugin_states()
        states[ext.id] = True
        _write_db_setting_safe(_PLUGIN_STATES_SETTING, states)
        records = discover_all_records(force_reload=True)
        loaded_rec = records.get(ext.id)
        if loaded_rec is None or loaded_rec.ext is None:
            raise ValueError(f"未能注册插件 {ext.id}")
        mount_extension_routers(app, loaded_rec.ext)
        _register_extension_runtime_hooks(loaded_rec.ext)
        if loaded_rec.ext.on_startup is not None and loaded_rec.ext.id not in _STARTED_IDS:
            try:
                loaded_rec.ext.on_startup(app)
                _STARTED_IDS.add(loaded_rec.ext.id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Extension %s startup hook failed: %s", loaded_rec.ext.id, exc)
    return next(p for p in list_extensions_status()["plugins"] if p["id"] == ext.id)


def unload_user_extension_dir(app: FastAPI, ext_id: str) -> dict[str, Any]:
    """Unregister a user-added local plugin directory and disable it."""
    if os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") == "1":
        raise RuntimeError("当前以 MOLTSKIN_DISABLE_EXTENSIONS=1 纯核心模式运行")
    with _REGISTRY_LOCK:
        records = discover_all_records(force_reload=False)
        rec = records.get(ext_id)
        if rec is None:
            raise KeyError(f"插件不存在：{ext_id}")
        if rec.source != "user_dir":
            raise ValueError("仅支持移除手动加载的本地目录插件；内置或打包插件请使用停用开关")
        if rec.ext is not None:
            _unregister_extension_runtime_hooks(rec.ext)
            if rec.ext.on_shutdown is not None and rec.ext.id in _STARTED_IDS:
                try:
                    rec.ext.on_shutdown(app)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Extension %s shutdown hook failed: %s", rec.ext.id, exc)
                finally:
                    _STARTED_IDS.discard(rec.ext.id)
        target_path = Path(rec.path).resolve()
        dirs = [d for d in _saved_user_plugin_dirs() if Path(d).expanduser().resolve() != target_path]
        _write_db_setting_safe(_PLUGIN_DIRS_SETTING, dirs)
        states = _saved_plugin_states()
        states.pop(ext_id, None)
        _write_db_setting_safe(_PLUGIN_STATES_SETTING, states)
        discover_all_records(force_reload=True)
    return {"id": ext_id, "removed": True}


def run_startup_hooks(app: FastAPI) -> None:
    with _REGISTRY_LOCK:
        mount_all_extensions(app, force_reload=True)
        for ext in loaded_extensions():
            _register_extension_runtime_hooks(ext)
            if ext.on_startup is not None and ext.id not in _STARTED_IDS:
                try:
                    ext.on_startup(app)
                    _STARTED_IDS.add(ext.id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Extension %s startup hook failed: %s", ext.id, exc)


def run_shutdown_hooks(app: FastAPI) -> None:
    with _REGISTRY_LOCK:
        for ext in reversed(loaded_extensions()):
            _unregister_extension_runtime_hooks(ext)
            if ext.on_shutdown is not None and ext.id in _STARTED_IDS:
                try:
                    ext.on_shutdown(app)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Extension %s shutdown hook failed: %s", ext.id, exc)
                finally:
                    _STARTED_IDS.discard(ext.id)
