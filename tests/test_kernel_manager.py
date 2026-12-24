"""Offline tests for multi-version Chromium kernel catalog, verified install & safe uninstall."""

from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from chromium import native as chromium_native
from moltskin.services.core import db, kernel_manager, main, security
from moltskin.services.core.security import get_token
from platforms import current as host_platform


def test_build_cache_tracks_executable_and_shared_library(tmp_path, monkeypatch):
    binary = tmp_path / "browser"
    library = tmp_path / "engine"
    binary.write_bytes(b"launch")
    library.write_bytes(b"one")
    calls = []

    def probe(path):
        calls.append(path)
        if not library.stat().st_size:
            raise ValueError("incomplete update")
        return path, f"159.0.1.{len(calls)}", frozenset({chromium_native.CAPABILITY})

    monkeypatch.setattr(chromium_native, "probe_capabilities", probe)
    monkeypatch.setattr(chromium_native.host_platform, "chromium_build_files", lambda exe: (exe, library))
    first = chromium_native._read_build(binary)
    assert chromium_native._read_build(binary) == first
    assert len(calls) == 1
    library.write_bytes(b"two changes")
    assert chromium_native._read_build(binary) != first
    replacement = tmp_path / "updated"
    replacement.write_bytes(b"launch")
    replacement.replace(binary)
    assert chromium_native._read_build(binary).version == "159.0.1.3"
    library.write_bytes(b"")
    for _ in range(2):
        with pytest.raises(ValueError, match="incomplete update"):
            chromium_native._read_build(binary)
    assert len(calls) == 5
    library.write_bytes(b"valid")
    binary.write_bytes(b"#!/bin/sh\n")
    assert chromium_native._read_build(binary) != chromium_native._read_build(binary)


def _make_fake_kernel_tar(tmp_path: Path, filename: str = "kernel.tar.gz") -> tuple[Path, str]:
    """Create a valid minimal tar.gz matching the host platform's chromium_catalog_glob()."""
    archive = tmp_path / filename
    fam = getattr(host_platform, "family", "")
    if fam == "macos":
        member_name = "Moltskin Browser.app/Contents/MacOS/Chromium"
    elif fam == "windows":
        member_name = "Browser/chrome.exe"
    else:
        member_name = "chrome/chrome"

    payload = b"#!/bin/sh\necho Chromium 156.0.8078.129\n"
    with tarfile.open(archive, "w:gz") as tf:
        info = tarfile.TarInfo(name=member_name)
        info.size = len(payload)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(payload))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    return archive, digest


def test_list_kernels_api_returns_curated_three_versions():
    unauth = TestClient(main.app)
    assert unauth.get("/api/v1/kernels").status_code == 401

    client = TestClient(main.app, headers={"Authorization": f"Bearer {get_token()}"})
    resp = client.get("/api/v1/kernels")
    assert resp.status_code == 200
    data = resp.json()["data"]
    versions = [k["version"] for k in data["kernels"]]
    assert "159.0.8154.59" in versions
    assert "158.0.8127.88" in versions
    assert "156.0.8078.129" in versions
    es = next(k for k in data["kernels"] if k["version"] == "156.0.8078.129")
    assert es["channel"] == "extended_stable"


def test_extract_kernel_archive_blocks_path_traversal_and_symlink_escape(tmp_path: Path):
    bad_tar = tmp_path / "traversal.tar.gz"
    with tarfile.open(bad_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../evil.txt")
        info.size = 4
        tf.addfile(info, io.BytesIO(b"evil"))
    with pytest.raises(kernel_manager.KernelError, match="Unsafe archive member"):
        kernel_manager.extract_kernel_archive(bad_tar, tmp_path / "out1")

    sym_tar = tmp_path / "symlink.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(kernel_manager.KernelError, match="Absolute symlink blocked"):
        kernel_manager.extract_kernel_archive(sym_tar, tmp_path / "out2")


_ORIG_HTTPX_CLIENT = httpx.Client


def _patch_https_download(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """Route kernel_manager httpx downloads through an in-memory MockTransport (no real network)."""
    transport = httpx.MockTransport(handler)

    def _mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return _ORIG_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(kernel_manager.httpx, "Client", _mock_client)
    monkeypatch.setattr(
        kernel_manager.socket,
        "getaddrinfo",
        lambda host, port, **_kw: [(2, 1, 6, "", ("93.184.216.34", port))],
    )


def test_install_verifies_sha256_installs_and_uninstalls_cleanly(tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    db.init_db()
    archive, good_sha = _make_fake_kernel_tar(tmp_path)
    archive_bytes = archive.read_bytes()
    https_url = "https://releases.example.com/moltskin-kernel-156.0.8078.129.tar.gz"
    _patch_https_download(
        monkeypatch,
        lambda req: httpx.Response(200, content=archive_bytes, headers={"Content-Length": str(len(archive_bytes))}),
    )

    # 1) Wrong SHA-256 must fail cleanly without touching data/kernels/
    bad_res = kernel_manager.start_install(
        "156.0.8078.129",
        download_url=https_url,
        sha256="0" * 64,
        allow_custom_source=True,
        sync=True,
    )
    assert bad_res["state"] == "failed"
    assert "SHA-256 mismatch" in bad_res["error"]
    assert not (data_dir / "kernels" / "156.0.8078.129").exists()

    # 2) Valid SHA-256 + probed Moltskin binary installs cleanly into data/kernels/156.0.8078.129/
    fake_caps = frozenset({chromium_native.CAPABILITY, chromium_native.CANVAS_NOISE_CAPABILITY})
    def _fake_probe(path):
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(p)
        return (p, "156.0.8078.129", fake_caps)

    monkeypatch.setattr(chromium_native, "probe_capabilities", _fake_probe)
    monkeypatch.setattr(
        chromium_native,
        "default_binary",
        lambda: tmp_path / "nonexistent-default",
    )

    ok_res = kernel_manager.start_install(
        "156.0.8078.129",
        download_url=https_url,
        sha256=good_sha,
        allow_custom_source=True,
        sync=True,
    )
    assert ok_res["state"] == "installed", ok_res
    assert (data_dir / "kernels" / "156.0.8078.129").is_dir()

    # Auto-discovered via chromium.native.build_catalog() & kernel_manager.list_kernels()
    listed = kernel_manager.list_kernels()
    es = next(k for k in listed["kernels"] if k["version"] == "156.0.8078.129")
    assert es["installed"] is True
    assert es["can_uninstall"] is True
    assert es["capabilities_count"] == 2

    # 3) Uninstall cleanly removes managed kernel directory
    unres = kernel_manager.uninstall_kernel("156.0.8078.129")
    assert unres["uninstalled"] is True
    assert not (data_dir / "kernels" / "156.0.8078.129").exists()


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "http://releases.example.com/kernel.tar.gz",
        "ftp://releases.example.com/kernel.tar.gz",
        "https://user:pass@releases.example.com/kernel.tar.gz",
        "https://localhost/kernel.tar.gz",
        "https://sub.localhost/kernel.tar.gz",
        "https://127.0.0.1/kernel.tar.gz",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/kernel.tar.gz",
        "https://192.168.1.2/kernel.tar.gz",
        "https://[::1]/kernel.tar.gz",
        "https://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_issue87_validate_download_url_blocks_file_http_and_ssrf_targets(bad_url: str):
    with pytest.raises(kernel_manager.KernelError):
        kernel_manager.validate_download_url(bad_url)


def test_issue87_blocks_dns_ssrf_and_unsafe_redirects(tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    db.init_db()
    # DNS resolving to loopback/metadata IP must be rejected
    monkeypatch.setattr(
        kernel_manager.socket,
        "getaddrinfo",
        lambda host, port, **_kw: [(2, 1, 6, "", ("169.254.169.254", port))],
    )
    with pytest.raises(kernel_manager.KernelError, match="blocked non-public IP"):
        kernel_manager.validate_download_url("https://rebind.example.com/kernel.tar.gz")

    # Redirect from public HTTPS to file://, http://, or 127.0.0.1 must be blocked before following
    for redirect_target in (
        "file:///etc/passwd",
        "http://releases.example.com/kernel.tar.gz",
        "https://127.0.0.1:8443/kernel.tar.gz",
    ):
        visited: list[str] = []

        def _redirect_handler(req: httpx.Request, target: str = redirect_target) -> httpx.Response:
            visited.append(str(req.url))
            return httpx.Response(302, headers={"Location": target})

        _patch_https_download(monkeypatch, _redirect_handler)
        res = kernel_manager.start_install(
            "156.0.8078.129",
            download_url="https://releases.example.com/start.tar.gz",
            sha256="a" * 64,
            allow_custom_source=True,
            sync=True,
        )
        assert res["state"] == "failed"
        assert len(visited) == 1, f"Redirect target {redirect_target} must never be requested"

    # Official catalog redirect to a non-GitHub domain must be blocked
    _patch_https_download(
        monkeypatch,
        lambda req: httpx.Response(302, headers={"Location": "https://evil.example.com/fake.tar.gz"}),
    )
    with pytest.raises(kernel_manager.KernelError, match="Official kernel download host is not allowed"):
        kernel_manager._download_kernel_archive(
            "156.0.8078.129",
            "https://github.com/yushui2022/Moltskin-Browser/releases/download/k/k.tar.gz",
            tmp_path / "out.tar.gz",
            official_only=True,
        )


def test_issue87_update_scope_restricted_to_official_catalog_and_admin_enforces_https(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    db.init_db()
    update_tok = security.create_scoped_token("updater-only", ["update"])["token"]
    admin_headers = {"Authorization": f"Bearer {get_token()}"}
    update_headers = {"Authorization": f"Bearer {update_tok}"}

    # 1) update-only token CANNOT pass custom download_url or sha256 (403 SCOPE_DENIED)
    with TestClient(main.app, headers=update_headers) as upd_client:
        r1 = upd_client.post(
            "/api/v1/kernels/install",
            json={
                "version": "156.0.8078.129",
                "download_url": "https://evil.example.com/kernel.tar.gz",
                "sha256": "a" * 64,
            },
        )
        assert r1.status_code == 403
        assert r1.json()["error"]["code"] == "SCOPE_DENIED"

        r2 = upd_client.post(
            "/api/v1/kernels/install",
            json={"version": "156.0.8078.129", "sha256": "b" * 64},
        )
        assert r2.status_code == 403
        assert r2.json()["error"]["code"] == "SCOPE_DENIED"

        # Official catalog install (no custom URL/sha256) IS allowed for update scope
        captured: dict[str, object] = {}
        with monkeypatch.context() as scoped_mp:
            scoped_mp.setattr(
                kernel_manager,
                "start_install",
                lambda ver, **kw: captured.update(version=ver, **kw) or {"version": ver, "state": "downloading"},
            )
            r3 = upd_client.post("/api/v1/kernels/install", json={"version": "156.0.8078.129"})
            assert r3.status_code == 200
            assert captured["version"] == "156.0.8078.129"
            assert captured["download_url"] == ""
            assert captured["sha256"] == ""
            assert captured["allow_custom_source"] is False

    # 2) Even admin cannot install file://, http://, or partial custom params (422)
    with TestClient(main.app, headers=admin_headers) as adm_client:
        for bad_payload in (
            {"version": "156.0.8078.129", "download_url": "file:///etc/passwd", "sha256": "a" * 64},
            {"version": "156.0.8078.129", "download_url": "http://example.com/k.tar.gz", "sha256": "a" * 64},
            {"version": "156.0.8078.129", "download_url": "https://example.com/k.tar.gz"},
        ):
            r = adm_client.post("/api/v1/kernels/install", json=bad_payload)
            assert r.status_code == 422, f"Expected 422 for {bad_payload}, got {r.status_code}: {r.text}"
