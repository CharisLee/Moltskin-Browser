"""Offline doc-drift guard: keeps key metrics across README, AGENTS, SLA, coverage & API docs synced with code."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def _patch_stats() -> tuple[int, int, int, int, int, tuple[int, int]]:
    patches = sorted((ROOT / "chromium" / "patches").glob("*.patch"))
    unique_files: set[str] = set()
    ins = dels = total_lines = 0
    p0010_lines = p0010_files = 0
    for p in patches:
        lines = p.read_text(encoding="utf-8").splitlines()
        total_lines += len(lines)
        pfiles: set[str] = set()
        for ln in lines:
            if ln.startswith("+++ b/"):
                f = ln[6:].strip()
                pfiles.add(f)
                unique_files.add(f)
            elif ln.startswith("+") and not ln.startswith("+++ "):
                ins += 1
            elif ln.startswith("-") and not ln.startswith("--- "):
                dels += 1
        if p.name.startswith("0010-"):
            p0010_lines = len(lines)
            p0010_files = len(pfiles)
    return len(patches), len(unique_files), ins, dels, total_lines, (p0010_lines, p0010_files)


def _declared_capabilities() -> list[str]:
    p0001 = (ROOT / "chromium" / "patches" / "0001-moltskin-switches-and-flags.patch").read_text(encoding="utf-8")
    return re.findall(r'^\+\s*puts\("(moltskin-[a-z0-9-]+)"\);', p0001, re.M)


def _mcp_tool_count() -> int:
    mcp_src = (ROOT / "moltskin" / "services" / "core" / "mcp_server.py").read_text(encoding="utf-8")
    return len(re.findall(r"@mcp\.tool\b", mcp_src))


def _router_count() -> int:
    routers_dir = ROOT / "moltskin" / "services" / "routers"
    return sum(
        1
        for p in routers_dir.glob("*.py")
        if p.name not in ("__init__.py", "common.py") and "APIRouter(" in p.read_text(encoding="utf-8")
    )


def test_patch_and_capability_metrics_stay_synced_across_docs():
    patch_count, file_count, ins, dels, total_lines, (p0010_lines, p0010_files) = _patch_stats()
    caps = _declared_capabilities()
    cap_count = len(caps)
    assert patch_count == 10
    assert cap_count >= 35

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_zh = (ROOT / "docs" / "i18n" / "README.zh-CN.md").read_text(encoding="utf-8")
    cov_en = (ROOT / "chromium" / "fingerprint-coverage.md").read_text(encoding="utf-8")
    cov_zh = (ROOT / "docs" / "i18n" / "fingerprint-coverage.zh-CN.md").read_text(encoding="utf-8")
    sla = (ROOT / "chromium" / "UPSTREAM_SLA.md").read_text(encoding="utf-8")
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    chromium_readme = (ROOT / "chromium" / "README.md").read_text(encoding="utf-8")

    # Capability counts match 0001 everywhere
    assert f"{cap_count}/{cap_count}" in readme
    assert f"{cap_count}/{cap_count}" in readme_zh
    assert f"{cap_count} native capability probes" in cov_en
    assert f"**{cap_count} 项**" in cov_zh
    assert f"**{cap_count} native capability probes**" in sla
    assert f"**{cap_count} 项**" in agents
    for cap in caps:
        assert cap in agents, f"Capability {cap!r} missing from AGENTS.md"

    # Patch file count & diff line stats match actual chromium/patches/*.patch
    ins_fmt = f"+{ins:,}"
    for doc_name, text in (
        ("chromium/UPSTREAM_SLA.md", sla),
        ("chromium/fingerprint-coverage.md", cov_en),
        ("docs/i18n/fingerprint-coverage.zh-CN.md", cov_zh),
        ("AGENTS.md", agents),
    ):
        assert str(file_count) in text, f"{doc_name} missing current patched file count {file_count}"
        assert ins_fmt in text, f"{doc_name} missing current diff insertions {ins_fmt}"
        assert f"{total_lines:,}" in text, f"{doc_name} missing current total patch lines {total_lines:,}"

    # 0010 line/file counts match across coverage & chromium README
    assert f"{p0010_lines} lines, {p0010_files} files" in cov_en
    assert f"{p0010_lines} 行，{p0010_files} 个文件" in cov_zh
    assert f"{p0010_lines} lines, {p0010_files} files" in chromium_readme

    # Legacy patch ranges & stale counts must never creep back in
    for stale in ("0001..0031", "0001..0022", "0031-geolocation", "0040-windows-support"):
        assert stale not in agents, f"Stale patch reference {stale!r} found in AGENTS.md"
    assert "5,786" not in sla and "93 Chromium files" not in sla


def test_mcp_tool_router_version_and_catalog_parity():
    mcp_count = _mcp_tool_count()
    router_count = _router_count()

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_zh = (ROOT / "docs" / "i18n" / "README.zh-CN.md").read_text(encoding="utf-8")
    api_doc = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")

    assert f"({mcp_count})" in readme
    assert f"{mcp_count} 个内置 MCP 工具" in readme_zh
    assert f"{mcp_count} tools exposed:" in api_doc

    assert f"{router_count} Modular APIRouters" in readme
    assert f"{router_count} modular FastAPI domain APIRouters" in readme
    assert f"{router_count} 个模块化 APIRouter" in readme_zh
    assert f"{router_count} 个模块化业务域 FastAPI APIRouter" in readme_zh

    # Package versions match across Python & JS
    init_py = (ROOT / "moltskin" / "__init__.py").read_text(encoding="utf-8")
    m_ver = re.search(r'__version__\s*=\s*"([^"]+)"', init_py)
    assert m_ver is not None
    py_ver = m_ver.group(1)
    pyproject_ver = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    js_ver = json.loads((ROOT / "packages" / "js" / "package.json").read_text(encoding="utf-8"))["version"]
    assert py_ver == pyproject_ver == js_ver

    # All three kernels_catalog.json copies stay byte-identical
    cat_main = (ROOT / "chromium" / "kernels_catalog.json").read_text(encoding="utf-8")
    cat_pkg = (ROOT / "moltskin" / "_chromium" / "kernels_catalog.json").read_text(encoding="utf-8")
    cat_js = (ROOT / "packages" / "js" / "kernels_catalog.json").read_text(encoding="utf-8")
    assert cat_main == cat_pkg == cat_js


def test_architecture_module_links():
    architecture = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    paths = re.findall(r"`((?:moltskin|web|scripts)/[A-Za-z0-9_./-]+)`", architecture)
    assert {"moltskin/services/core/extensions_loader.py", "moltskin/services/core/web_templates.py", "web/js/workspaces.js"} <= set(paths)
    assert not [path for path in paths if not (ROOT / path).exists()]
