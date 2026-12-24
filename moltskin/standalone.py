"""Standalone zero-daemon Python API for Moltskin Chromium.

Allows developers to launch isolated, C++-patched anti-detect Chromium profiles
in 3 lines of Python without running the desktop Control Panel or FastAPI server:

    from moltskin import launch_browser

    with launch_browser(profile="us-demo-1", proxy="socks5://user:pass@1.2.3.4:1080") as browser:
        print(browser.cdp_url)   # Pass directly to Playwright / browser-use / Stagehand
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit

from moltskin._chromium import native as chromium_native
from moltskin._platforms import current as host_platform

from .services.core import cdp, chromium, chromium_presets, config, kernel_manager
from .services.core.proxy_bridge import ProxyBridge

_SAFE_PROFILE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_FINGERPRINT_FILE = ".moltskin-fingerprint.json"


def _stderr_progress(stage: str, downloaded: int, total: int, pct: float) -> None:
    if stage == "downloading":
        if total > 0:
            mb_done = downloaded / (1024 * 1024)
            mb_tot = total / (1024 * 1024)
            sys.stderr.write(f"\r[moltskin] Downloading kernel: {pct:5.1f}% ({mb_done:.1f} / {mb_tot:.1f} MB)")
        else:
            mb_done = downloaded / (1024 * 1024)
            sys.stderr.write(f"\r[moltskin] Downloading kernel: {mb_done:.1f} MB")
        sys.stderr.flush()
    elif stage == "verifying":
        sys.stderr.write("\n[moltskin] Verifying SHA-256 digest...\n")
        sys.stderr.flush()
    elif stage == "extracting":
        sys.stderr.write("[moltskin] Extracting & probing native capabilities...\n")
        sys.stderr.flush()
    elif stage == "installed":
        sys.stderr.write("[moltskin] Kernel installed and verified.\n")
        sys.stderr.flush()


def recommended_kernel_version() -> str:
    """Return the recommended Chromium kernel version from the bundled catalog."""
    catalog = kernel_manager.load_catalog()
    pkey = kernel_manager.platform_key()
    for item in catalog:
        if item.get("recommended"):
            dl = (item.get("downloads") or {}).get(pkey) or {}
            if dl.get("url"):
                return str(item["version"])
    for item in catalog:
        if item.get("recommended"):
            return str(item["version"])
    if catalog:
        return str(catalog[0]["version"])
    return "159.0.8154.59"


def install_kernel(
    version: str = "",
    *,
    force: bool = False,
    show_progress: bool = True,
) -> chromium_native.InstalledBuild:
    """Download, SHA-256 verify, and install a patched Moltskin Chromium kernel."""
    target = (version or "").strip() or recommended_kernel_version()
    if not force:
        try:
            return chromium_native.resolve_build(target)
        except (FileNotFoundError, ValueError):
            pass

    if show_progress:
        sys.stderr.write(f"[moltskin] Installing Chromium {target} for {kernel_manager.platform_key()}...\n")
        sys.stderr.flush()
    result = kernel_manager.start_install(
        target,
        sync=True,
        on_progress=_stderr_progress if show_progress else None,
    )
    if result.get("state") != "installed":
        err = result.get("error") or "Unknown kernel installation error"
        raise kernel_manager.KernelError(f"Failed to install Chromium {target}: {err}")
    return chromium_native.resolve_build(target)


def ensure_kernel(
    version: str = "",
    *,
    auto_install: bool = True,
    show_progress: bool = True,
) -> chromium_native.InstalledBuild:
    """Return an installed Moltskin Chromium build, optionally auto-downloading if absent."""
    req_ver = (version or "").strip()
    try:
        return chromium_native.resolve_build(req_ver)
    except (FileNotFoundError, ValueError) as exc:
        if not auto_install:
            raise RuntimeError(
                f"Moltskin Chromium kernel not installed ({exc}). "
                "Run `moltskin install` or set MOLTSKIN_CHROMIUM_BINARY."
            ) from exc
    return install_kernel(req_ver, force=False, show_progress=show_progress)


def _parse_proxy_url(proxy_url: str) -> tuple[str, ProxyBridge | None]:
    """Return `(chromium_proxy_arg, optional_bridge)` keeping credentials off Chromium argv."""
    raw = (proxy_url or "").strip()
    if not raw:
        return "", None
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlsplit(raw)
    scheme = (parsed.scheme or "http").lower()
    if scheme == "socks5h":
        scheme = "socks5"
    if scheme not in ("http", "https", "socks5"):
        raise ValueError(f"Unsupported proxy protocol: {scheme!r} (expected http, https, or socks5)")
    host = parsed.hostname
    if not host:
        raise ValueError(f"Invalid proxy URL (missing host): {proxy_url!r}")
    port = parsed.port or (1080 if scheme == "socks5" else 443 if scheme == "https" else 8080)
    username = unquote(parsed.username) if parsed.username is not None else ""
    password = unquote(parsed.password) if parsed.password is not None else ""

    if username or password or scheme == "https":
        bridge = ProxyBridge({
            "protocol": scheme,
            "host": host,
            "port": port,
            "username": username,
            "password": password,
        }).start()
        return bridge.url, bridge

    host_fmt = f"[{host}]" if ":" in host else host
    return f"{scheme}://{host_fmt}:{port}", None


def _resolve_profile_dir(profile: str | Path | None) -> tuple[Path, bool, str]:
    """Return `(profile_dir, is_temporary, display_name)`."""
    if profile is None:
        tmp = Path(tempfile.mkdtemp(prefix="moltskin-profile-"))
        return tmp, True, ""
    if isinstance(profile, Path):
        p = profile.expanduser().resolve()
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        return p, False, p.name
    raw = str(profile).strip()
    if not raw:
        tmp = Path(tempfile.mkdtemp(prefix="moltskin-profile-"))
        return tmp, True, ""
    # Treat explicit paths (containing path separators or starting with ~ / .) as directories.
    if "/" in raw or "\\" in raw or raw.startswith((".", "~")):
        p = Path(raw).expanduser().resolve()
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        return p, False, p.name
    safe = _SAFE_PROFILE_RE.sub("_", raw).strip("._-") or "default"
    base = (config.DATA_DIR / "standalone-profiles").resolve()
    p = (base / safe).resolve()
    if base not in p.parents:
        raise ValueError(f"Invalid profile name: {profile!r}")
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    return p, False, raw


def _deterministic_u32(seed_text: str, salt: str) -> int:
    digest = hashlib.sha256(f"{seed_text}:{salt}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return val if val != 0 else 1


def _sibling_hardware_signatures(profile_dir: Path) -> dict[str, int]:
    """Collect hardware signatures of sibling standalone profiles to avoid collisions."""
    counts: dict[str, int] = {}
    parent = profile_dir.parent
    try:
        if not parent.is_dir():
            return counts
        for child in parent.iterdir():
            if child == profile_dir or not child.is_dir():
                continue
            fp_file = child / _FINGERPRINT_FILE
            if not fp_file.is_file():
                continue
            try:
                loaded = json.loads(fp_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(loaded, dict):
                sig = chromium_presets.hardware_signature(loaded)
                if sig:
                    counts[sig] = counts.get(sig, 0) + 1
    except OSError:
        pass
    return counts


def _load_or_create_fingerprint(
    profile_dir: Path,
    *,
    os_family: str,
    chromium_version: str,
    seed: int | None,
    language: str,
    timezone: str,
    window_size: str,
    exclude_signatures: dict[str, int] | None = None,
) -> dict[str, Any]:
    fp_path = profile_dir / _FINGERPRINT_FILE
    fp: dict[str, Any] | None = None
    if fp_path.is_file() and seed is None:
        try:
            loaded = json.loads(fp_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("chromium_platform"):
                fp = loaded
        except (OSError, ValueError):
            fp = None

    if fp is None:
        effective_seed = seed if seed is not None else _deterministic_u32(str(profile_dir), "preset")
        eff_exclude = (
            exclude_signatures
            if exclude_signatures is not None
            else (_sibling_hardware_signatures(profile_dir) if seed is None else None)
        )
        fp = chromium_presets.generate_chromium_preset(
            os_family=os_family,
            chromium_version=chromium_version,
            seed=effective_seed,
            exclude_signatures=eff_exclude or None,
        )
        fp["canvas_noise_seed"] = _deterministic_u32(str(effective_seed), "canvas")
        fp["client_rects_noise_seed"] = _deterministic_u32(str(effective_seed), "rects")
        fp["audio_noise_seed"] = _deterministic_u32(str(effective_seed), "audio")
        fp["hardware_seed"] = _deterministic_u32(str(effective_seed), "hardware")
        try:
            fp_path.write_text(json.dumps(fp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            try:
                os.chmod(fp_path, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    if language:
        fp = {**fp, "browser_language": language}
    if timezone:
        fp = {**fp, "browser_timezone": timezone}
    if window_size:
        fp = {**fp, "browser_window_size": window_size}
    return fp


class StandaloneBrowser:
    """Running Moltskin Chromium instance managed without a background daemon."""

    def __init__(
        self,
        *,
        process: subprocess.Popen[bytes],
        profile_dir: Path,
        temporary_profile: bool,
        port: int,
        ws_path: str,
        chromium_version: str,
        capabilities: frozenset[str],
        fingerprint: dict[str, Any],
        bridge: ProxyBridge | None = None,
    ) -> None:
        self.process = process
        self.profile_dir = profile_dir
        self._temporary_profile = temporary_profile
        self.port = port
        self.ws_path = ws_path
        self.chromium_version = chromium_version
        self.capabilities = capabilities
        self.fingerprint = fingerprint
        self._bridge = bridge
        self._closed = False

    @property
    def pid(self) -> int:
        return int(self.process.pid)

    @property
    def cdp_url(self) -> str:
        """Loopback HTTP endpoint compatible with `playwright.chromium.connect_over_cdp(browser.cdp_url)`."""
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self) -> str:
        """Loopback WebSocket DevTools endpoint for raw CDP clients."""
        return f"ws://127.0.0.1:{self.port}{self.ws_path}"

    def is_running(self) -> bool:
        return self.process.poll() is None

    def connect_playwright(self, playwright: Any, **kwargs: Any) -> Any:
        """Connect a sync or async Playwright instance to this stealth browser over CDP."""
        return playwright.chromium.connect_over_cdp(self.cdp_url, **kwargs)

    def close(self, *, timeout: float = 5.0) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.process.poll() is None:
                try:
                    if sys.platform == "win32":
                        self.process.terminate()
                    else:
                        self.process.send_signal(signal.SIGTERM)
                    self.process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=3.0)
                except OSError:
                    pass
        finally:
            if self._bridge is not None:
                try:
                    self._bridge.close()
                except Exception:  # noqa: BLE001
                    pass
                self._bridge = None
            if self._temporary_profile:
                shutil.rmtree(self.profile_dir, ignore_errors=True)

    def __enter__(self) -> StandaloneBrowser:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    async def __aenter__(self) -> StandaloneBrowser:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def launch_browser(
    *,
    profile: str | Path | None = None,
    proxy: str = "",
    os_family: str = "auto",
    kernel_version: str = "",
    headless: bool = False,
    language: str = "",
    timezone: str = "",
    window_size: str = "",
    block_images: bool = False,
    startup_urls: Iterable[str] = (),
    extensions: Iterable[str | Path] = (),
    badge_text: str = "",
    badge_color: str = "",
    seed: int | None = None,
    auto_install: bool = True,
    show_progress: bool = True,
    cdp_timeout: float = 20.0,
) -> StandaloneBrowser:
    """Launch a standalone stealth Moltskin Chromium profile and return a CDP-ready handle.

    Automatically downloads and SHA-256 verifies the patched Chromium kernel on first run
    when `auto_install=True`.
    """
    build = ensure_kernel(
        version=kernel_version,
        auto_install=auto_install,
        show_progress=show_progress,
    )
    profile_dir, is_temp, display_name = _resolve_profile_dir(profile)
    bridge: ProxyBridge | None = None
    proc: subprocess.Popen[bytes] | None = None
    try:
        proxy_server, bridge = _parse_proxy_url(proxy)
        fp = _load_or_create_fingerprint(
            profile_dir,
            os_family=os_family,
            chromium_version=build.version,
            seed=seed,
            language=language,
            timezone=timezone,
            window_size=window_size,
        )

        eff_label = (badge_text or display_name).strip()[:32]
        eff_dock = eff_label[:8].strip() if eff_label else ""
        eff_color = badge_color or ("1e6f63" if eff_label else "")
        if eff_color == "none":
            eff_label = eff_dock = eff_color = ""

        args, version = chromium.prepare_launch(
            profile_dir,
            local_fonts="restricted" if fp.get("local_fonts") == "restricted" else "standard",
            headless=headless,
            proxy_server=proxy_server or None,
            chromium_version=build.version,
            chromium_user_agent=str(fp.get("chromium_user_agent") or ""),
            block_images=block_images,
            open_dashboard=False,
            media_capture="standard",
            geolocation="blocked",
            hardware_reporting="standard",
            canvas_readback="standard",
            webgl_debug_info="standard",
            browser_language=str(fp.get("browser_language") or ""),
            browser_window_size=str(fp.get("browser_window_size") or ""),
            chromium_screen=str(fp.get("chromium_screen") or ""),
            chromium_platform=str(fp.get("chromium_platform") or ""),
            chromium_webgl=str(fp.get("chromium_webgl") or ""),
            canvas_noise_seed=int(fp.get("canvas_noise_seed") or 0),
            client_rects_noise_seed=int(fp.get("client_rects_noise_seed") or 0),
            audio_noise_seed=int(fp.get("audio_noise_seed") or 0),
            hardware_concurrency=int(fp.get("chromium_hardware_concurrency") or 0),
            device_memory=int(fp.get("chromium_device_memory") or 0),
            hardware_seed=int(fp.get("hardware_seed") or 0),
            webrtc_policy="proxy" if proxy_server else "standard",
            startup_urls=tuple(startup_urls),
            extension_dirs=tuple(extensions),
            dock_badge=eff_dock,
            profile_label=eff_label,
            badge_color=eff_color,
            port_scan_protection=True,
        )

        env = host_platform.launch_environment(str(fp.get("browser_timezone") or ""))
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            **host_platform.process_start_kwargs(),
        )
        if bridge is not None:
            bridge.bind_browser(proc.pid)
        port, ws_path = cdp.read_devtools_endpoint(profile_dir, timeout=cdp_timeout)
        return StandaloneBrowser(
            process=proc,
            profile_dir=profile_dir,
            temporary_profile=is_temp,
            port=port,
            ws_path=ws_path,
            chromium_version=version,
            capabilities=build.capabilities,
            fingerprint=fp,
            bridge=bridge,
        )
    except Exception:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if bridge is not None:
            try:
                bridge.close()
            except Exception:  # noqa: BLE001
                pass
        if is_temp:
            shutil.rmtree(profile_dir, ignore_errors=True)
        raise
