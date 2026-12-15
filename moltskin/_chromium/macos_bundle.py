"""macOS application bundle branding and dual-app separation (Panel vs Browser).

Separates the desktop Control Panel (`Moltskin.app`, emerald chameleon icon) from
isolated fingerprint browser windows (`Moltskin Browser.app`, cobalt orbital globe
icon) so macOS Dock, Cmd+Tab, and Menu Bar never show duplicate chameleon icons
or the upstream `Chromium` name.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

_HERE = Path(__file__).resolve()
ROOT = _HERE.parents[2] if _HERE.parent.name == '_chromium' else _HERE.parents[1]

PANEL_APP_NAME = "Moltskin"
PANEL_BUNDLE_ID = "org.moltskin.panel"
PANEL_ICON_PNG = ROOT / "web" / "logo-panel.png"

BROWSER_APP_NAME = "Moltskin Browser"
BROWSER_BUNDLE_ID = "org.moltskin.browser"
BROWSER_ICON_PNG = ROOT / "web" / "logo-browser.png"

_LSREGISTER = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def enclosing_app_bundle(binary: Path | str) -> Path | None:
    """Return `/path/to/Foo.app` when `binary` is `/path/to/Foo.app/Contents/MacOS/...`."""
    resolved = Path(binary).expanduser()
    if resolved.suffix == ".app":
        return resolved
    if len(resolved.parts) >= 4 and resolved.parent.name == "MacOS" and resolved.parent.parent.name == "Contents":
        app = resolved.parent.parent.parent
        if app.suffix == ".app":
            return app
    return None


def _build_icns(icon_png: Path, destination_icns: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="moltskin-icns-") as tmp:
        iconset = Path(tmp) / "App.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            subprocess.run(
                ["/usr/bin/sips", "-z", str(size), str(size), str(icon_png), "--out", str(iconset / f"icon_{size}x{size}.png")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            double = size * 2
            subprocess.run(
                ["/usr/bin/sips", "-z", str(double), str(double), str(icon_png), "--out", str(iconset / f"icon_{size}x{size}@2x.png")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        subprocess.run(
            ["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(destination_icns)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def _update_localized_strings(resources_dir: Path, app_name: str) -> None:
    for strings_file in resources_dir.glob("*.lproj/InfoPlist.strings"):
        try:
            raw = strings_file.read_bytes()
            data = plistlib.loads(raw)
            if not isinstance(data, dict):
                continue
            changed = False
            for key in ("CFBundleName", "CFBundleDisplayName"):
                if data.get(key) != app_name:
                    data[key] = app_name
                    changed = True
            info_str = data.get("CFBundleGetInfoString")
            if isinstance(info_str, str) and "Chromium" in info_str:
                data["CFBundleGetInfoString"] = info_str.replace("Chromium", app_name)
                changed = True
            if changed:
                strings_file.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
        except Exception:  # noqa: BLE001
            continue


def brand_app_bundle(
    app_bundle: Path,
    *,
    app_name: str,
    bundle_id: str,
    icon_png: Path,
    requires_aqua: bool = False,
    register: bool = True,
) -> None:
    """Apply product name, bundle identifier, and `.icns` icon to a macOS `.app` bundle."""
    if sys.platform != "darwin" or not app_bundle.is_dir():
        return
    contents = app_bundle / "Contents"
    resources = contents / "Resources"
    info_path = contents / "Info.plist"
    if not resources.is_dir() or not info_path.is_file():
        return

    stamp_path = resources / ".moltskin-brand.json"
    icon_stat = icon_png.stat() if icon_png.is_file() else None
    desired_stamp = {
        "app_name": app_name,
        "bundle_id": bundle_id,
        "icon_size": icon_stat.st_size if icon_stat else 0,
        "requires_aqua": requires_aqua,
    }
    try:
        if stamp_path.is_file() and json.loads(stamp_path.read_text(encoding="utf-8")) == desired_stamp:
            current_plist = plistlib.loads(info_path.read_bytes())
            if (
                current_plist.get("CFBundleDisplayName") == app_name
                and current_plist.get("CFBundleName") == app_name
                and current_plist.get("CFBundleIdentifier") == bundle_id
                and bool(current_plist.get("NSRequiresAquaSystemAppearance", False)) == requires_aqua
                and "CFBundleIconName" not in current_plist
            ):
                return
    except Exception:  # noqa: BLE001
        pass

    if icon_png.is_file():
        _build_icns(icon_png, resources / "app.icns")

    info = plistlib.loads(info_path.read_bytes())
    info["CFBundleName"] = app_name
    info["CFBundleDisplayName"] = app_name
    info["CFBundleIdentifier"] = bundle_id
    info["CFBundleIconFile"] = "app.icns"
    info.pop("CFBundleIconName", None)
    if requires_aqua:
        info["NSRequiresAquaSystemAppearance"] = True
    else:
        info.pop("NSRequiresAquaSystemAppearance", None)
    info_path.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML))

    _update_localized_strings(resources, app_name)
    stamp_path.write_text(json.dumps(desired_stamp), encoding="utf-8")

    try:
        os.utime(app_bundle, None)
        if register and _LSREGISTER.is_file():
            subprocess.run(
                [str(_LSREGISTER), "-f", str(app_bundle)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
    except OSError:
        pass


def ensure_browser_app_branded(browser_binary: Path) -> None:
    """Ensure the browser engine `.app` displays `Moltskin Browser` and the browser icon."""
    if sys.platform != "darwin":
        return
    app = enclosing_app_bundle(browser_binary)
    if app is None:
        return
    icon = BROWSER_ICON_PNG if BROWSER_ICON_PNG.is_file() else PANEL_ICON_PNG
    try:
        brand_app_bundle(
            app,
            app_name=BROWSER_APP_NAME,
            bundle_id=BROWSER_BUNDLE_ID,
            icon_png=icon,
        )
    except OSError:
        pass


def _clone_bundle(source_app: Path, target_app: Path) -> None:
    if target_app.exists() or target_app.is_symlink():
        shutil.rmtree(target_app)
    res = subprocess.run(
        ["/bin/cp", "-cR", str(source_app), str(target_app)],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        if target_app.exists():
            shutil.rmtree(target_app)
        shutil.copytree(source_app, target_app, symlinks=True)


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_panel_branding() -> tuple[str, str, Path]:
    """Resolve Control Panel Dock name, bundle ID, and PNG icon (OSS default or Pro extension)."""
    default_icon = PANEL_ICON_PNG if PANEL_ICON_PNG.is_file() else (ROOT / "web" / "logo.png")
    env_icon = os.environ.get("MOLTSKIN_PANEL_ICON_PNG", "").strip()
    pro_icon: Path | None = Path(env_icon).expanduser() if env_icon else None
    if (pro_icon is None or not pro_icon.is_file()) and os.environ.get("MOLTSKIN_DISABLE_EXTENSIONS") != "1":
        pro_icon = None
        ext_root = ROOT / "extensions"
        if ext_root.is_dir():
            for cand in sorted(ext_root.glob("*/assets/logo-panel-pro.png")) + sorted(
                ext_root.glob("*/*/web/assets/logo-panel-pro.png")
            ):
                if cand.is_file():
                    pro_icon = cand
                    break
    if pro_icon is not None and pro_icon.is_file():
        app_name = os.environ.get("MOLTSKIN_PANEL_APP_NAME", "").strip() or "Moltskin Pro"
        bundle_id = os.environ.get("MOLTSKIN_PANEL_BUNDLE_ID", "").strip() or "org.moltskin.pro.panel"
        return app_name, bundle_id, pro_icon
    app_name = os.environ.get("MOLTSKIN_PANEL_APP_NAME", "").strip() or PANEL_APP_NAME
    bundle_id = os.environ.get("MOLTSKIN_PANEL_BUNDLE_ID", "").strip() or PANEL_BUNDLE_ID
    return app_name, bundle_id, default_icon


def ensure_panel_app(browser_binary: Path, data_dir: Path) -> Path:
    """Return a dedicated `Moltskin.app` (or `Moltskin Pro.app`) executable for the Control Panel window."""
    if sys.platform != "darwin":
        return browser_binary
    source_app = enclosing_app_bundle(browser_binary)
    if source_app is None:
        return browser_binary

    panel_name, panel_bundle_id, panel_icon = resolve_panel_branding()
    panel_app = data_dir / f"{panel_name}.app"
    panel_exec = panel_app / "Contents" / "MacOS" / browser_binary.name
    framework = source_app / "Contents/Frameworks/Chromium Framework.framework/Chromium Framework"
    with browser_binary.open("rb") as stream:
        is_script = stream.read(2) == b"#!"
    # Signing the branded copy changes its bytes. Record the source digests
    # inside that copy, including the framework that contains Chromium itself.
    identity = {
        "app_name": panel_name,
        "bundle_id": panel_bundle_id,
        "launcher": _file_digest(browser_binary),
        "framework": _file_digest(framework) if not is_script or framework.is_file() else None,
        "icon": _file_digest(panel_icon) if panel_icon.is_file() else None,
        "info": _file_digest(source_app / "Contents/Info.plist"),
    }
    resource_seal = source_app / "Contents/_CodeSignature/CodeResources"
    if resource_seal.is_file():
        identity["resources"] = _file_digest(resource_seal)
    stamp = Path("Contents/Resources/.moltskin-panel-source.json")
    try:
        matches = panel_exec.is_file() and json.loads((panel_app / stamp).read_text()) == identity
    except (OSError, ValueError):
        matches = False
    if matches and not is_script:
        matches = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(panel_app)],
            capture_output=True, check=False,
        ).returncode == 0
    if not matches:
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=data_dir, prefix=".panel-app-") as tmp:
            staged = Path(tmp) / f"{panel_name}.app"
            _clone_bundle(source_app, staged)
            brand_app_bundle(
                staged,
                app_name=panel_name,
                bundle_id=panel_bundle_id,
                icon_png=panel_icon,
                requires_aqua=True,
                register=False,
            )
            (staged / stamp).write_text(json.dumps(identity), encoding="utf-8")
            if not is_script:
                subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(staged)], check=True)
                subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(staged)], check=True)
            if panel_app.exists() or panel_app.is_symlink():
                # macOS RENAME_SWAP exchanges two nonempty bundles atomically.
                # TemporaryDirectory now owns the previous panel for cleanup.
                libc = ctypes.CDLL(None, use_errno=True)
                if libc.renamex_np(os.fsencode(staged), os.fsencode(panel_app), 0x2) != 0:
                    error = ctypes.get_errno()
                    raise OSError(error, os.strerror(error), panel_app)
            else:
                staged.rename(panel_app)

    # Keep the internal panel Chromium wrapper unregistered from LaunchServices so macOS
    # Spotlight / Apps does not display a duplicate app icon alongside /Applications/Moltskin*.app.
    # open_panel.py launches panel_exec directly via subprocess, which reads app.icns from the bundle.
    if _LSREGISTER.is_file():
        subprocess.run(
            [str(_LSREGISTER), "-u", str(panel_app)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    return panel_exec
