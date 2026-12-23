"""Fingerprint self-test: open CreepJS in Moltskin Chromium and capture screenshot + text."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import time

from moltskin._platforms import current as host_platform

from . import cdp, chromium, config, db, extensions, geoip, proxy_settings
from .proxy_bridge import ProxyBridge
from .proxy_settings import chromium_proxy_server
from .secret_store import decrypt

TEST_URL = "https://abrahamjuliot.github.io/creepjs/"


def run(profile: dict, proxy: dict | None = None) -> dict:
    config.ensure_dirs()
    config.SELFTEST_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)

    profile_id = profile["id"]
    profile_dir = config.stored_profile_directory(profile_id, profile["user_data_dir"])
    profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    (profile_dir / "DevToolsActivePort").unlink(missing_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = f"{profile_id}-{stamp}.png"
    image_path = config.SELFTEST_DIR / name

    bridge: ProxyBridge | None = None
    proxy_server: str | None = None
    effective_timezone = profile.get("browser_timezone") or ""
    effective_language = profile.get("browser_language") or ""
    geolocation_coords: tuple[float, float, float] | None = None
    webrtc_policy = profile.get("webrtc_policy") or "standard"
    webrtc_public_ip = ""

    if proxy:
        resolved_proxy = dict(proxy)
        resolved_proxy["password"] = decrypt(resolved_proxy.get("password"))
        relay_mode = proxy_settings.normalize_relay_mode(
            db.get_setting("proxy_relay_mode", "auto"), default="auto"
        )
        preproxy_port = proxy_settings.socks5_preproxy_port(resolved_proxy["protocol"], resolved_proxy["host"])
        needs_auth_bridge = bool(resolved_proxy.get("username") or resolved_proxy.get("password"))
        needs_relay_bridge = bool(
            relay_mode != "off"
            and not proxy_settings.is_local_or_non_global_host(str(resolved_proxy.get("host") or ""))
            and (relay_mode == "always" or proxy_settings.system_proxy_url())
        )
        if needs_auth_bridge or needs_relay_bridge or preproxy_port is not None:
            bridge = ProxyBridge(resolved_proxy, relay_mode=relay_mode).start()
            proxy_server = bridge.url
        else:
            proxy_server = chromium_proxy_server(resolved_proxy)
        effective_timezone = effective_timezone or resolved_proxy.get("timezone") or ""
        effective_language = effective_language or geoip.locale_for_country(resolved_proxy.get("country"))
        if webrtc_policy == "proxy" and resolved_proxy.get("exit_ip"):
            webrtc_public_ip = str(resolved_proxy["exit_ip"]).strip()

    if profile.get("geolocation") == "custom":
        lat = profile.get("geolocation_latitude")
        lon = profile.get("geolocation_longitude")
        if lat is not None and lon is not None:
            geolocation_coords = (float(lat), float(lon), float(profile.get("geolocation_accuracy") or 25.0))
    elif profile.get("geolocation") == "auto" and proxy:
        geolocation_coords = geoip.coordinates_for_profile_proxy(proxy, profile_id)

    with db.session() as conn:
        ext_ids = [
            row["ext_id"]
            for row in conn.execute(
                "SELECT pe.ext_id FROM profile_extensions pe JOIN extensions e ON e.id=pe.ext_id "
                "WHERE pe.profile_id=? AND e.enabled=1 ORDER BY e.created_at ASC",
                (profile_id,),
            ).fetchall()
        ]

    try:
        process_env = chromium.launch_environment(effective_timezone)
        command, _ = chromium.prepare_launch(
            profile_dir,
            profile.get("local_fonts") or "standard",
            True,
            chromium_version=profile.get("chromium_version") or "",
            chromium_user_agent=profile.get("chromium_user_agent") or "",
            proxy_server=proxy_server,
            block_images=bool(profile.get("block_images")),
            chromium_js_heap_mb=int(profile.get("chromium_js_heap_mb") or 0),
            chromium_mute_audio=True,
            chromium_renderer_limit=int(profile.get("chromium_renderer_limit") or 0),
            media_capture=profile.get("media_capture") or "standard",
            geolocation=profile.get("geolocation") or "standard",
            hardware_reporting=profile.get("hardware_reporting") or "standard",
            canvas_readback=profile.get("canvas_readback") or "standard",
            webgl_debug_info=profile.get("webgl_debug_info") or "standard",
            browser_language=effective_language,
            browser_window_size=profile.get("browser_window_size") or "1280x800",
            chromium_screen=profile.get("chromium_screen") or "",
            chromium_platform=profile.get("chromium_platform") or "",
            chromium_webgl=profile.get("chromium_webgl") or "",
            canvas_noise_seed=chromium.canvas_noise_seed(profile_id) if profile.get("chromium_canvas_noise") else 0,
            client_rects_noise_seed=chromium.client_rects_noise_seed(profile_id) if profile.get("chromium_canvas_noise") else 0,
            audio_noise_seed=chromium.audio_noise_seed(profile_id) if profile.get("chromium_audio_noise") else 0,
            hardware_concurrency=int(profile.get("chromium_hardware_concurrency") or 0),
            device_memory=int(profile.get("chromium_device_memory") or 0),
            hardware_seed=chromium.hardware_seed(profile_id),
            geolocation_coords=geolocation_coords,
            webrtc_policy=webrtc_policy,
            webrtc_public_ip=webrtc_public_ip,
            extension_dirs=extensions.paths_for(ext_ids, engine="chromium"),
        )
        proc = subprocess.Popen(
            command,
            cwd=config.ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=process_env,
            **host_platform.process_start_kwargs(),
        )
        try:
            if bridge is not None:
                bridge.bind_browser(proc.pid)
            cdp.navigate(profile_dir, TEST_URL, wait_until="domcontentloaded", timeout=45.0)
            time.sleep(10.0)
            shot = cdp.screenshot(profile_dir, full_page=False, image_format="png")
            image_path.write_bytes(base64.b64decode(shot["data_base64"]))
            try:
                snap = cdp.snapshot(profile_dir, max_elements=10, include_text=True)
                text = str(snap.get("text") or "")[:4000]
            except Exception:  # noqa: BLE001
                text = ""
        finally:
            host_platform.send_stop(proc.pid, "chromium")
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                host_platform.send_kill(proc.pid)
                proc.wait()
    finally:
        if bridge is not None:
            bridge.close()

    meta = {
        "profile_id": profile_id,
        "image": name,
        "url": TEST_URL,
        "created_at": db.now(),
        "text": text,
    }
    Path(str(image_path) + ".json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta
