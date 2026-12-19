"""Lightweight zero-build HTML partial assembler for the local Control Panel.

Allows ``web/index.html`` to stay a small, readable shell that composes
domain-scoped partials under ``web/partials/`` via ``<!-- @include path -->``
directives — and optionally mounts installed Open-Core extensions via
``<!-- @extensions <slot> -->`` slots — with zero frontend build step and
strict ``script-src 'self'`` CSP compliance.
"""

from __future__ import annotations

from html import escape
import os
from pathlib import Path
import re

from moltskin import __version__
from . import config, extensions_loader

_INCLUDE_RE = re.compile(r"<!--\s*@include\s+([A-Za-z0-9_./-]+)\s*-->")
_EXT_SLOT_RE = re.compile(r"<!--\s*@extensions\s+(styles|sprites|sidebar|pages|modals|scripts)\s*-->")
_STATIC_ASSET_RE = re.compile(r'((?:href|src)="/(?:(?:ext/[a-z0-9_-]+/)?(?:styles|js))/[A-Za-z0-9_./-]+\.(?:css|js))(")')


def _compute_asset_stamp(root: Path, extensions: tuple[extensions_loader.MoltskinExtension, ...]) -> str:
    """Return a short mtime-based version stamp so updated CSS/JS bypass Blink MemoryCache."""
    max_ns = 0
    roots = [root, *[Path(ext.web_dir).resolve() for ext in extensions if ext.web_dir and Path(ext.web_dir).is_dir()]]
    for base in roots:
        for sub in ("styles", "js"):
            d = base / sub
            if not d.is_dir():
                continue
            for p in d.iterdir():
                if p.is_file():
                    try:
                        max_ns = max(max_ns, p.stat().st_mtime_ns)
                    except OSError:
                        pass
    return f"{__version__}-{max_ns // 1_000_000:x}" if max_ns else __version__


def _render_extension_slot(slot: str, extensions: tuple[extensions_loader.MoltskinExtension, ...]) -> str:
    chunks: list[str] = []
    for ext in extensions:
        if slot == "styles":
            for stem in ext.stylesheets:
                chunks.append(f'<link rel="stylesheet" href="/ext/{ext.id}/styles/{stem}.css">')
        elif slot == "scripts":
            for stem in ext.scripts:
                chunks.append(f'<script src="/ext/{ext.id}/js/{stem}.js" defer></script>')
        elif slot == "sprites":
            for rel in ext.svg_partials:
                p = extensions_loader.resolve_extension_web_file(ext, rel)
                if p is not None:
                    chunks.append(p.read_text(encoding="utf-8"))
        elif slot == "sidebar":
            for rel in ext.sidebar_partials:
                p = extensions_loader.resolve_extension_web_file(ext, rel)
                if p is not None:
                    chunks.append(p.read_text(encoding="utf-8"))
        elif slot == "pages":
            for rel in ext.page_partials:
                p = extensions_loader.resolve_extension_web_file(ext, rel)
                if p is not None:
                    chunks.append(p.read_text(encoding="utf-8"))
        elif slot == "modals":
            for rel in ext.modal_partials:
                p = extensions_loader.resolve_extension_web_file(ext, rel)
                if p is not None:
                    chunks.append(p.read_text(encoding="utf-8"))
    return "\n".join(chunks)


def render_index_html(web_dir: Path | None = None) -> str:
    """Assemble ``web/index.html`` by expanding local ``@include`` and ``@extensions`` slots."""
    root = (web_dir or config.WEB_DIR).resolve()
    raw = (root / "index.html").read_text(encoding="utf-8")
    extensions = extensions_loader.loaded_extensions()

    def _expand(text: str, depth: int = 0) -> str:
        if depth > 5:
            raise ValueError("HTML @include nesting depth exceeded")

        def _replace(match: re.Match[str]) -> str:
            rel = match.group(1)
            target = (root / rel).resolve()
            if not str(target).startswith(str(root) + os.sep) or not target.is_file():
                raise FileNotFoundError(f"Invalid HTML partial include: {rel}")
            return _expand(target.read_text(encoding="utf-8"), depth + 1)

        return _INCLUDE_RE.sub(_replace, text)

    stamp = _compute_asset_stamp(root, extensions)
    expanded = _expand(raw)
    expanded = _EXT_SLOT_RE.sub(lambda m: _render_extension_slot(m.group(1), extensions), expanded)
    manifest_attr = escape(extensions_loader.extension_manifest_json(), quote=True)
    expanded = expanded.replace("__MOLTSKIN_VERSION__", f"v{__version__}")
    expanded = expanded.replace("__MOLTSKIN_EXTENSIONS_JSON__", manifest_attr)
    return _STATIC_ASSET_RE.sub(rf"\1?v={stamp}\2", expanded)
