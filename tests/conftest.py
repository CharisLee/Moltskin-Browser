"""Offline pytest fixtures. Live-service checks run via their script entry points."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Core repo tests validate pure Open-Core mode even when commercial extensions are installed in .venv.
os.environ.setdefault("MOLTSKIN_DISABLE_EXTENSIONS", "1")

collect_ignore = ["test_m0.py", "test_edge.py", "test_e2e.py", "test_runtime.py"]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLTSKIN_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MOLTSKIN_DISABLE_STARTER_GROUPS", "1")
    from moltskin.services.core import config

    for name in ("DB_PATH", "PROFILES_DIR", "RUN_DIR", "LOG_DIR", "SELFTEST_DIR", "TOKEN_PATH"):
        monkeypatch.setattr(config, name, tmp_path / getattr(config, name).name)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def disposable_chromium_keychain(monkeypatch):
    """Use the platform's disposable OS store for the native profile fixtures."""
    from moltskin._platforms import current
    from moltskin.services.core import chromium

    prepare = chromium.prepare_launch

    def isolated_launch(*args, **kwargs):
        argv, version = prepare(*args, **kwargs)
        argv[1:1] = current.disposable_keychain_args()
        return argv, version

    monkeypatch.setattr(chromium, "prepare_launch", isolated_launch)


@pytest.fixture
def builtin_plugins(data_dir, monkeypatch):
    """Mount open-source built-in plugins (excluding private/commercial extensions) for workbench tests."""
    from moltskin.services.core import db, extensions_loader, main

    plugins_root = Path(__file__).resolve().parents[1] / "moltskin" / "plugins"
    builtin_dirs = sorted(
        p for p in plugins_root.iterdir() if p.is_dir() and (p / "moltskin_extension.py").is_file()
    )
    db.init_db()
    monkeypatch.delenv("MOLTSKIN_DISABLE_EXTENSIONS", raising=False)
    monkeypatch.setattr(extensions_loader, "_bundled_extension_dirs", lambda: list(builtin_dirs))
    monkeypatch.setattr(extensions_loader.importlib_metadata, "entry_points", lambda **kw: ())
    extensions_loader.mount_all_extensions(main.app, force_reload=True)
    try:
        yield builtin_dirs
    finally:
        monkeypatch.setenv("MOLTSKIN_DISABLE_EXTENSIONS", "1")
        extensions_loader.discover_all_records(force_reload=True)
