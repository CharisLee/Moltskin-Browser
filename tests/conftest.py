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
