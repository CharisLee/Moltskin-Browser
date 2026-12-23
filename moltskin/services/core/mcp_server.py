"""Moltskin MCP server.

Exposes profile lifecycle, smart proxy parsing/binding, fingerprint verification,
cookie/state sync, and stealth page-level automation operations as MCP tools over
stdio for Moltskin Chromium environments.

Start the Moltskin desktop app or HTTP service first, then point your MCP client
(Claude Code, OpenAI Codex, Claude Desktop, Cursor, etc.) at:

    /path/to/Moltskin/.venv/bin/python /path/to/Moltskin/moltskin/services/core/mcp_server.py
"""

from __future__ import annotations

import base64
import hmac
import os
from pathlib import Path
import secrets
import sys
from typing import Any

import httpx
from mcp.server.mcpserver import Image, MCPServer

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from moltskin.input_mode import normalize_input_mode


def _candidate_data_dirs() -> list[Path]:
    explicit = os.environ.get("MOLTSKIN_DATA_DIR")
    if explicit:
        return [Path(explicit).expanduser()]
    dirs = [ROOT / "data"]
    try:
        from platformdirs import user_data_dir

        os_dir = Path(user_data_dir("Moltskin", appauthor=False))
        if os_dir not in dirs:
            dirs.append(os_dir)
    except Exception:  # noqa: BLE001
        pass
    if sys.platform == "darwin":
        mac_dir = Path.home() / "Library" / "Application Support" / "Moltskin"
        if mac_dir not in dirs:
            dirs.append(mac_dir)
    return dirs


def _probe_live_service(base_url: str, token: str) -> bool:
    challenge = secrets.token_hex(12)
    try:
        res = httpx.get(
            f"{base_url}/api/v1/health",
            params={"panel_challenge": challenge},
            timeout=0.6,
        )
        if res.status_code != 200:
            return False
        proof = res.json().get("panel_proof")
        expected = hmac.digest(
            token.encode("utf-8"),
            b"moltskin-panel-v1\0" + challenge.encode("utf-8"),
            "sha256",
        ).hex()
        return isinstance(proof, str) and hmac.compare_digest(proof, expected)
    except Exception:  # noqa: BLE001
        return False


def _resolve_connection() -> tuple[str, str]:
    """Auto-discover API URL and Bearer token across CLI data/ and macOS desktop installs."""
    explicit_api = os.environ.get("MOLTSKIN_API", "").strip().rstrip("/")
    explicit_token = os.environ.get("MOLTSKIN_TOKEN", "").strip()
    if explicit_api and explicit_token:
        return explicit_api, explicit_token

    candidates: list[tuple[str, str, Path]] = []
    for data_dir in _candidate_data_dirs():
        token_file = data_dir / "api.token"
        if not token_file.is_file():
            continue
        tok = explicit_token or token_file.read_text(encoding="utf-8").strip()
        if not tok:
            continue
        if explicit_api:
            url = explicit_api
        else:
            port = "8765"
            port_file = data_dir / "manager-port"
            if port_file.is_file():
                raw_port = port_file.read_text(encoding="utf-8").strip()
                if raw_port.isdigit():
                    port = raw_port
            url = f"http://127.0.0.1:{port}"
        candidates.append((url, tok, data_dir))

    if explicit_token and not candidates:
        return (explicit_api or "http://127.0.0.1:8765"), explicit_token

    if not candidates:
        expected_path = _candidate_data_dirs()[0] / "api.token"
        raise FileNotFoundError(
            f"Moltskin API token not found at {expected_path}. Start Moltskin first or set MOLTSKIN_DATA_DIR."
        )

    if len(candidates) == 1:
        return candidates[0][0], candidates[0][1]

    for url, tok, _ in candidates:
        if _probe_live_service(url, tok):
            return url, tok
    return candidates[0][0], candidates[0][1]


def _token() -> str:
    return _resolve_connection()[1]


def _api_url() -> str:
    return _resolve_connection()[0]


def _request(method: str, path: str, **kwargs: Any) -> Any:
    api_url, token = _resolve_connection()
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=f"{api_url}/api/v1", headers=headers, timeout=180) as client:
        response = client.request(method, path, **kwargs)
    if response.status_code >= 400:
        try:
            error = response.json().get("error") or {}
        except Exception:  # noqa: BLE001
            error = {}
        raise RuntimeError(f"{error.get('code', 'HTTP_ERROR')}: {error.get('message', response.text)}")
    body = response.json()
    return body.get("data", body)


mcp = MCPServer(
    "moltskin",
    instructions=(
        "Moltskin manages isolated anti-detect browser environments built on patched Moltskin Chromium "
        "(10 orthogonal C++ subsystem patches 0001..0010). Every profile has its own OS process, user_data_dir, coherent hardware "
        "fingerprint, and optional authenticated HTTP/HTTPS/SOCKS5 proxy bridge.\n"
        "Typical workflow:\n"
        "1. Discover or create an environment (`list_profiles`, `create_profile`), optionally binding a raw "
        "vendor/curl proxy snippet via `assign_profile_proxy` or `proxy_text`.\n"
        "2. Start the window (`launch_profile`), then inspect & drive pages stealthily (`navigate_page`, "
        "`snapshot_page`, `wait_for_page`, `click_page`, `hover_page`, `fill_page`, `upload_file_to_page`, "
        "`scroll_page`, `press_key`, `navigate_history`, `evaluate_page`, `screenshot_page`).\n"
        "3. Push AI-generated videos/images and captions directly into the Social Calendar (`stage_social_media`, "
        "`schedule_social_post`, `batch_schedule_social_posts`, `list_social_calendar`, `run_social_calendar_task`), "
        "which automatically attaches media to Studio upload inputs via stealth DOM.setFileInputFiles.\n"
        "4. `snapshot_page` runs in an isolated world (zero Runtime.enable) and redacts password values; "
        "`screenshot_page` returns a native MCP Image block for visual inspection.\n"
        "5. Least-privilege auth: pass a scoped `MOLTSKIN_TOKEN` (`msk_...`, minted via POST /api/v1/auth/tokens "
        "with scopes such as `read-only`, `browser-control`, `cookies`, `evaluate`, `vault`, `update` and optional "
        "`profile_ids` ACL) instead of the master token whenever connecting untrusted or third-party agents."
    ),
)


# ---------------------------------------------------------------------------
# Profile lifecycle & fingerprint management
# ---------------------------------------------------------------------------


@mcp.tool()
def list_profiles(
    status: str = "",
    q: str = "",
    tag: str = "",
    group_id: str = "",
    sort: str = "last_opened",
    order: str = "desc",
) -> list[dict[str, Any]]:
    """List browser profiles.

    status: ready, running, crashed, draft, opened, unopened, stopped.
    sort: last_opened, created_at, name, status, open_count.
    """
    data = _request(
        "GET",
        "/profiles",
        params={
            "page_size": 200,
            "status": status,
            "q": q,
            "tag": tag,
            "group_id": group_id,
            "sort": sort,
            "order": order,
        },
    )
    return data["items"]


@mcp.tool()
def get_profile(profile_id: str) -> dict[str, Any]:
    """Get one profile, including its fingerprint preview and proxy binding."""
    return _request("GET", f"/profiles/{profile_id}")


@mcp.tool()
def create_profile(
    name: str,
    proxy_id: str | None = None,
    proxy_text: str = "",
    tags: list[str] | None = None,
    remark: str = "",
    group_id: str | None = None,
    headless: bool = False,
    auto_preset: bool = True,
    os_family: str = "auto",
    startup_urls: list[str] | None = None,
    social_platform: str = "",
    account_username: str = "",
    account_password: str = "",
    totp_secret: str = "",
) -> dict[str, Any]:
    """Create an isolated Moltskin Chromium profile with a coherent fingerprint preset.

    Optionally bind a social platform (`x`, `tiktok`, `instagram`, `facebook`, `reddit`, `youtube`,
    `discord`, `linkedin`, `telegram`, `pinterest`, `amazon`), encrypted login credentials,
    Base32/`otpauth://` 2FA TOTP secret, and raw `proxy_text`.
    """
    body: dict[str, Any] = {
        "name": name,
        "engine": "chromium",
        "proxy_id": proxy_id,
        "group_id": group_id,
        "tags": tags or [],
        "remark": remark,
        "headless": headless,
        "social_platform": social_platform,
        "account_username": account_username,
        "account_password": account_password,
        "totp_secret": totp_secret,
    }
    if startup_urls:
        body["startup_page"] = "custom"
        body["startup_urls"] = startup_urls
    if auto_preset:
        preset = _request("POST", "/chromium/fingerprint-preset", json={"os_family": os_family})
        for key in (
            "chromium_platform",
            "chromium_user_agent",
            "chromium_webgl",
            "chromium_screen",
            "browser_window_size",
            "chromium_hardware_concurrency",
            "chromium_device_memory",
            "chromium_canvas_noise",
            "chromium_audio_noise",
            "geolocation",
            "webrtc_policy",
        ):
            if key in preset:
                body[key] = preset[key]
    created = _request("POST", "/profiles", json=body)
    if proxy_text and proxy_text.strip():
        assigned = _request(
            "PUT",
            f"/profiles/{created['id']}/proxy",
            json={"mode": "custom", "text": proxy_text, "auto_check": True},
        )
        return assigned.get("profile", created)
    return created


@mcp.tool()
def update_profile(
    profile_id: str,
    name: str | None = None,
    remark: str | None = None,
    group_id: str | None = None,
    tags: list[str] | None = None,
    headless: bool | None = None,
    startup_page: str | None = None,
    startup_urls: list[str] | None = None,
    browser_language: str | None = None,
    browser_timezone: str | None = None,
) -> dict[str, Any]:
    """Update metadata, startup tabs, or locale/timezone on a stopped profile."""
    payload: dict[str, Any] = {}
    for key, val in (
        ("name", name),
        ("remark", remark),
        ("group_id", group_id),
        ("tags", tags),
        ("headless", headless),
        ("startup_page", startup_page),
        ("startup_urls", startup_urls),
        ("browser_language", browser_language),
        ("browser_timezone", browser_timezone),
    ):
        if val is not None:
            payload[key] = val
    return _request("PATCH", f"/profiles/{profile_id}", json=payload)


@mcp.tool()
def trash_profile(profile_id: str) -> dict[str, Any]:
    """Move a stopped profile to the recycle bin while preserving its local login data."""
    return _request("POST", f"/profiles/{profile_id}/trash")


@mcp.tool()
def launch_profile(profile_id: str) -> dict[str, Any]:
    """Launch a profile window. Returns session metadata."""
    return _request("POST", f"/profiles/{profile_id}/launch")


@mcp.tool()
def stop_profile(profile_id: str) -> dict[str, Any]:
    """Stop a running profile and snapshot its live cookies."""
    return _request("POST", f"/profiles/{profile_id}/stop")


@mcp.tool()
def profile_status(profile_id: str) -> dict[str, Any]:
    """Get the live running status and active session info of a profile."""
    return _request("GET", f"/profiles/{profile_id}/status")


@mcp.tool()
def verify_profile(profile_id: str) -> dict[str, Any]:
    """Compare Moltskin Chromium runtime readings with the configured fingerprint and verify proxy alignment."""
    return _request("POST", f"/profiles/{profile_id}/verify")


@mcp.tool()
def run_self_test(profile_id: str) -> dict[str, Any]:
    """Open CreepJS in Moltskin Chromium and return a screenshot URL plus extracted report."""
    return _request("POST", f"/profiles/{profile_id}/self-test")


@mcp.tool()
def reset_fingerprint(profile_id: str, os_family: str = "auto") -> dict[str, Any]:
    """Generate a new coherent Chromium fingerprint bundle for a stopped profile, keeping cookies."""
    return _request("POST", f"/profiles/{profile_id}/randomize-chromium", json={"os_family": os_family})


@mcp.tool()
def sync_profile_state(
    target_profile_id: str,
    source_profile_id: str,
    parts: str = "cookies,storage",
) -> dict[str, Any]:
    """Copy cookies, LocalStorage, and IndexedDB from source_profile_id to target_profile_id (both stopped)."""
    return _request(
        "POST",
        f"/profiles/{target_profile_id}/sync-from/{source_profile_id}",
        params={"parts": parts},
    )


# ---------------------------------------------------------------------------
# Smart proxy parsing, host direct IP, & proxy pool
# ---------------------------------------------------------------------------


@mcp.tool()
def parse_proxy_text(text: str) -> dict[str, Any]:
    """Parse raw proxy text (`curl -U "user:pass" -x "host:port" ...`, `socks5h://...`, `host:port:user:pass`, KV blocks)."""
    return _request("POST", "/proxies/parse", json={"text": text})


@mcp.tool()
def test_proxy(
    proxy_text: str = "",
    protocol: str = "http",
    host: str = "",
    port: int = 0,
    username: str = "",
    password: str = "",
    channel: str = "ipinfo",
) -> dict[str, Any]:
    """Test a proxy's connectivity, exit IP, country, timezone, and latency without saving it.

    channel: ipinfo, decodo, ipapi, or ipify.
    """
    payload: dict[str, Any] = {"channel": channel}
    if proxy_text and proxy_text.strip():
        payload["text"] = proxy_text
    else:
        payload.update(
            {
                "protocol": protocol,
                "host": host,
                "port": port,
                "username": username or None,
                "password": password or None,
            }
        )
    return _request("POST", "/proxies/test", json=payload)


@mcp.tool()
def get_direct_ip(refresh: bool = False, channel: str = "ipinfo") -> dict[str, Any]:
    """Detect the host machine's direct (non-proxied) public exit IP, country, and timezone."""
    return _request("GET", "/network/direct-ip", params={"refresh": refresh, "channel": channel})


@mcp.tool()
def assign_profile_proxy(
    profile_id: str,
    mode: str = "custom",
    proxy_text: str = "",
    proxy_id: str = "",
    protocol: str = "http",
    host: str = "",
    port: int = 0,
    username: str = "",
    password: str = "",
    name: str = "",
    channel: str = "ipinfo",
    auto_check: bool = True,
) -> dict[str, Any]:
    """Bind or switch a stopped profile's proxy (`mode`: `direct`, `pool`, or `custom`).

    - `mode="direct"`: Follow host machine IP (unbind proxy).
    - `mode="pool"`: Bind an existing proxy by `proxy_id`.
    - `mode="custom"`: Pass raw `proxy_text` (e.g. `美国\\ncurl -U "user:pass" -x "host:port" ...`)
      or explicit `protocol`/`host`/`port`/`username`/`password` to upsert and bind in one step.
    """
    payload: dict[str, Any] = {
        "mode": mode,
        "channel": channel,
        "auto_check": auto_check,
    }
    if mode == "pool":
        payload["proxy_id"] = proxy_id or None
    elif mode == "custom":
        if proxy_text and proxy_text.strip():
            payload["text"] = proxy_text
            if name:
                payload["name"] = name
        else:
            payload.update(
                {
                    "name": name or None,
                    "protocol": protocol,
                    "host": host,
                    "port": port,
                    "username": username or None,
                    "password": password or None,
                }
            )
    return _request("PUT", f"/profiles/{profile_id}/proxy", json=payload)


@mcp.tool()
def align_profile_proxy(profile_id: str) -> dict[str, Any]:
    """Probe a profile's bound proxy and align its `browser_timezone` and `browser_language` to the exit IP."""
    return _request("POST", f"/profiles/{profile_id}/align-proxy")


@mcp.tool()
def list_proxies() -> list[dict[str, Any]]:
    """List configured proxies in the proxy pool and their last check result."""
    return _request("GET", "/proxies")


@mcp.tool()
def create_proxy(
    name: str,
    host: str,
    port: int,
    protocol: str = "http",
    username: str | None = None,
    password: str | None = None,
) -> dict[str, Any]:
    """Add a proxy (http, https or socks5) to the proxy pool."""
    return _request(
        "POST",
        "/proxies",
        json={
            "name": name,
            "protocol": protocol,
            "host": host,
            "port": port,
            "username": username,
            "password": password,
        },
    )


@mcp.tool()
def check_proxy(proxy_id: str, channel: str = "ipinfo") -> dict[str, Any]:
    """Check a saved proxy's exit IP, country, timezone and latency."""
    return _request("POST", f"/proxies/{proxy_id}/check", params={"channel": channel})


# ---------------------------------------------------------------------------
# Cookies, extensions, groups, schedules & system telemetry
# ---------------------------------------------------------------------------


@mcp.tool()
def get_cookies(profile_id: str, domain: str = "") -> dict[str, Any]:
    """Read a profile's cookies (live via CDP when running, or from disk when stopped)."""
    return _request("GET", f"/profiles/{profile_id}/cookies", params={"domain": domain})


@mcp.tool()
def set_cookies(profile_id: str, cookies_json: str, mode: str = "merge") -> dict[str, Any]:
    """Import cookies into a stopped profile from JSON, Playwright storage_state, Hubstudio, or Netscape text."""
    import json as _json

    try:
        cookies = _json.loads(cookies_json)
        payload: dict[str, Any] = {"cookies": cookies, "mode": mode}
    except _json.JSONDecodeError:
        payload = {"text": cookies_json, "mode": mode}
    return _request("PUT", f"/profiles/{profile_id}/cookies", json=payload)


@mcp.tool()
def copy_cookies(target_profile_id: str, source_profile_id: str) -> dict[str, Any]:
    """Copy cookies from one profile to another (merge)."""
    return _request("POST", f"/profiles/{target_profile_id}/cookies/copy-from/{source_profile_id}")


@mcp.tool()
def list_extensions() -> list[dict[str, Any]]:
    """List uploaded browser extensions (.crx / .zip)."""
    return _request("GET", "/extensions")


@mcp.tool()
def set_profile_extensions(profile_id: str, extension_ids: list[str]) -> dict[str, Any]:
    """Choose which extensions a stopped profile loads on next launch."""
    return _request("PUT", f"/profiles/{profile_id}/extensions", json={"ids": extension_ids})


@mcp.tool()
def list_schedules() -> list[dict[str, Any]]:
    """List scheduled launch/stop tasks."""
    return _request("GET", "/schedules")


@mcp.tool()
def create_schedule(
    name: str,
    action: str = "launch",
    time_of_day: str = "09:00",
    weekdays: list[int] | None = None,
    target_type: str = "all",
    target_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Create a daily task. action: launch|stop; target_type: all|group|ids."""
    return _request(
        "POST",
        "/schedules",
        json={
            "name": name,
            "action": action,
            "time_of_day": time_of_day,
            "weekdays": weekdays or [1, 2, 3, 4, 5, 6, 7],
            "target_type": target_type,
            "target_ids": target_ids or [],
        },
    )


@mcp.tool()
def run_schedule(schedule_id: str) -> dict[str, Any]:
    """Run a scheduled task immediately."""
    return _request("POST", f"/schedules/{schedule_id}/run")


@mcp.tool()
def list_tags() -> list[dict[str, Any]]:
    """List every tag with the number of profiles using it."""
    return _request("GET", "/tags")


@mcp.tool()
def stats() -> dict[str, Any]:
    """Counts for profiles, running sessions, today's launches and proxy health."""
    return _request("GET", "/stats")


@mcp.tool()
def list_groups() -> list[dict[str, Any]]:
    """List profile groups."""
    return _request("GET", "/groups")


@mcp.tool()
def create_group(name: str) -> dict[str, Any]:
    """Create a profile group."""
    return _request("POST", "/groups", json={"name": name})


@mcp.tool()
def batch_profiles(
    action: str,
    ids: list[str],
    group_id: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Batch action: launch, stop, trash, delete, move or tag."""
    return _request(
        "POST",
        "/profiles/batch",
        json={"action": action, "ids": ids, "group_id": group_id, "tags": tags},
    )


@mcp.tool()
def engine_info() -> dict[str, Any]:
    """Installed Moltskin Chromium builds and C++ kernel capabilities."""
    return _request("GET", "/engine")


# ---------------------------------------------------------------------------
# Stealth page-level automation (running Moltskin Chromium windows)
# ---------------------------------------------------------------------------


def _resolve_profile_id(profile_id: str = "", *, auto_launch: bool = True) -> str:
    """Resolve explicit ``profile_id`` or default to the personal Default Main Browser."""
    clean = str(profile_id or "").strip()
    if clean:
        return clean
    if auto_launch:
        res = _request("POST", "/default-browser/launch", json={"focus": False, "actor": "mcp"})
    else:
        res = _request("GET", "/default-browser")
    pid = str((res.get("profile") or {}).get("id") or res.get("profile_id") or "").strip()
    if not pid:
        raise RuntimeError("DEFAULT_BROWSER_UNAVAILABLE: Unable to resolve Default Main Browser")
    return pid


@mcp.tool()
def get_default_browser() -> dict[str, Any]:
    """Get the personal Default Main Browser profile (auto-created if absent) used whenever profile_id is omitted."""
    return _request("GET", "/default-browser")


@mcp.tool()
def list_pages(profile_id: str = "") -> list[dict[str, Any]]:
    """List open tabs in a Chromium profile (defaults to the personal Default Main Browser when profile_id is omitted)."""
    pid = _resolve_profile_id(profile_id)
    return _request("GET", f"/profiles/{pid}/pages")["pages"]


@mcp.tool()
def new_page(profile_id: str = "", url: str = "about:blank") -> dict[str, Any]:
    """Open a new tab in a Chromium profile (defaults to the personal Default Main Browser when profile_id is omitted)."""
    pid = _resolve_profile_id(profile_id)
    return _request("POST", f"/profiles/{pid}/pages", json={"url": url})


@mcp.tool()
def close_page(profile_id: str = "", target_id: str = "") -> dict[str, Any]:
    """Close a tab by target_id in a Chromium profile (defaults to the personal Default Main Browser when profile_id is omitted)."""
    pid = _resolve_profile_id(profile_id)
    return _request("DELETE", f"/profiles/{pid}/pages/{target_id}")


@mcp.tool()
def navigate_page(
    profile_id: str = "",
    url: str = "",
    target_id: str = "",
    wait_until: str = "load",
) -> dict[str, Any]:
    """Navigate a tab in a Chromium profile (defaults to the Default Main Browser when profile_id is omitted; wait_until: none|domcontentloaded|load)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/navigate",
        json={"url": url, "target_id": target_id, "wait_until": wait_until},
    )


@mcp.tool()
def navigate_history(
    profile_id: str = "",
    action: str = "back",
    target_id: str = "",
) -> dict[str, Any]:
    """Navigate browser history or reload a tab (`action`: `back`, `forward`, or `reload`; defaults to Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/history",
        json={"action": action, "target_id": target_id},
    )


@mcp.tool()
def wait_for_page(
    profile_id: str = "",
    selector: str = "",
    text: str = "",
    url_contains: str = "",
    state: str = "visible",
    timeout: float = 15.0,
    target_id: str = "",
) -> dict[str, Any]:
    """Wait in an isolated world until a selector (`CSS` or `text=...`), visible text, or URL substring matches.

    `state`: `visible` (default), `attached`, or `hidden`. Omit `profile_id` to target the Default Main Browser.
    """
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/wait",
        json={
            "selector": selector,
            "text": text,
            "url_contains": url_contains,
            "state": state,
            "timeout": timeout,
            "target_id": target_id,
        },
    )


@mcp.tool()
def snapshot_page(
    profile_id: str = "",
    target_id: str = "",
    max_elements: int = 120,
    include_text: bool = True,
    text_offset: int = 0,
    requested_fields: list[str] | None = None,
    scope: str = "all",
) -> dict[str, Any]:
    """Read tab text and interactive selectors. Omit `profile_id` to target the Default Main Browser.

    Supply requested_fields to locate literal labels in the page text and retrieve their context.
    Set scope="viewport" to limit controls to the visible area before applying max_elements.
    """
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/snapshot",
        json={
            "target_id": target_id,
            "max_elements": max_elements,
            "include_text": include_text,
            "text_offset": text_offset,
            "requested_fields": requested_fields,
            "scope": scope,
        },
    )


def _mcp_input_payload(
    payload: dict[str, Any],
    *,
    humanize: bool | None = None,
    input_mode: str = "auto",
) -> dict[str, Any]:
    raw_mode: bool | str | None = humanize if humanize is not None else input_mode
    mode = normalize_input_mode(raw_mode, default="auto")
    payload["input_mode"] = mode
    if mode == "human":
        payload["humanize"] = True
    elif mode == "fast":
        payload["humanize"] = False
    return payload


@mcp.tool()
def move_mouse(
    profile_id: str = "",
    x: float = 0.0,
    y: float = 0.0,
    target_id: str = "",
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Move the mouse cursor to `(x, y)` (omit `profile_id` to target the Default Main Browser; `input_mode`: `auto`|`human`|`fast`)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/move",
        json=_mcp_input_payload(
            {"x": x, "y": y, "target_id": target_id, "speed": speed},
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def click_page(
    profile_id: str = "",
    selector: str = "",
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    button: str = "left",
    click_count: int = 1,
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Click an element (`CSS` or `text=...`) or `(x, y)` (omit `profile_id` to target the Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/click",
        json=_mcp_input_payload(
            {
                "selector": selector or None,
                "x": x,
                "y": y,
                "target_id": target_id,
                "button": button,
                "click_count": click_count,
                "speed": speed,
            },
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def hover_page(
    profile_id: str = "",
    selector: str = "",
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Glide the cursor onto an element (`CSS` or `text=...`) or `(x, y)` (omit `profile_id` to target Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/hover",
        json=_mcp_input_payload(
            {
                "selector": selector or None,
                "x": x,
                "y": y,
                "target_id": target_id,
                "speed": speed,
            },
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def drag_page(
    profile_id: str = "",
    source_selector: str = "",
    target_selector: str = "",
    source_x: float | None = None,
    source_y: float | None = None,
    target_x: float | None = None,
    target_y: float | None = None,
    target_id: str = "",
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Drag from `source_selector` / `(source_x, source_y)` to `target_selector` / `(target_x, target_y)` (omit `profile_id` for Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/drag",
        json=_mcp_input_payload(
            {
                "source_selector": source_selector or None,
                "target_selector": target_selector or None,
                "source_x": source_x,
                "source_y": source_y,
                "target_x": target_x,
                "target_y": target_y,
                "target_id": target_id,
                "speed": speed,
            },
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def scroll_page(
    profile_id: str = "",
    delta_x: float = 0.0,
    delta_y: float = 600.0,
    selector: str = "",
    x: float | None = None,
    y: float | None = None,
    target_id: str = "",
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Scroll the page (or container `selector`; `delta_y > 0` scrolls down; omit `profile_id` for Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/scroll",
        json=_mcp_input_payload(
            {
                "delta_x": delta_x,
                "delta_y": delta_y,
                "selector": selector or None,
                "x": x,
                "y": y,
                "target_id": target_id,
                "speed": speed,
            },
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def fill_page(
    profile_id: str = "",
    selector: str = "",
    value: str = "",
    target_id: str = "",
    clear: bool = True,
    submit: bool = False,
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Focus, clear via trusted key commands, and input text (omit `profile_id` for Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/fill",
        json=_mcp_input_payload(
            {
                "selector": selector,
                "value": value,
                "target_id": target_id,
                "clear": clear,
                "submit": submit,
                "speed": speed,
            },
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def press_key(
    profile_id: str = "",
    key: str = "",
    target_id: str = "",
    humanize: bool | None = None,
    input_mode: str = "auto",
    speed: float = 1.0,
) -> dict[str, Any]:
    """Press a keyboard key (e.g. Enter, Tab, Escape, Backspace; omit `profile_id` for Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/press",
        json=_mcp_input_payload(
            {"key": key, "target_id": target_id, "speed": speed},
            humanize=humanize,
            input_mode=input_mode,
        ),
    )


@mcp.tool()
def evaluate_page(
    profile_id: str = "",
    expression: str = "",
    target_id: str = "",
    isolated: bool = False,
    await_promise: bool = True,
) -> dict[str, Any]:
    """Evaluate JavaScript in a Chromium tab without enabling Runtime.enable (omit `profile_id` for Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    return _request(
        "POST",
        f"/profiles/{pid}/pages/evaluate",
        json={
            "expression": expression,
            "target_id": target_id,
            "isolated": isolated,
            "await_promise": await_promise,
        },
    )


@mcp.tool()
def screenshot_page(
    profile_id: str = "",
    target_id: str = "",
    full_page: bool = False,
    format: str = "png",
) -> Image:
    """Capture a visual screenshot of a Chromium tab as a native MCP Image block (omit `profile_id` for Default Main Browser)."""
    pid = _resolve_profile_id(profile_id)
    res = _request(
        "POST",
        f"/profiles/{pid}/pages/screenshot",
        json={"target_id": target_id, "full_page": full_page, "format": format},
    )
    fmt = str(res.get("format") or ("jpeg" if format == "jpeg" else "png")).lower()
    raw = base64.b64decode(res["data_base64"])
    return Image(data=raw, format=fmt)


# ---------------------------------------------------------------------------
# Social media 2FA, biometric autofill, Synchronizer, Bookmarks & Cookie Robot
# ---------------------------------------------------------------------------


@mcp.tool()
def get_profile_totp(profile_id: str) -> dict[str, Any]:
    """Generate the current 6-digit RFC 6238 2FA TOTP verification code for a profile."""
    return _request("GET", f"/profiles/{profile_id}/totp")


@mcp.tool()
def autofill_profile_login(
    profile_id: str,
    submit: bool = False,
    target_id: str = "",
) -> dict[str, Any]:
    """Detect visible username, password, or 2FA OTP inputs on the active page and human-type saved credentials."""
    return _request(
        "POST",
        f"/profiles/{profile_id}/autofill",
        json={"submit": submit, "target_id": target_id},
    )


@mcp.tool()
def paste_as_human(
    profile_id: str,
    text: str,
    selector: str = "",
    clear: bool = False,
    submit: bool = False,
    target_id: str = "",
    speed: float = 1.2,
) -> dict[str, Any]:
    """Type clipboard/post text character-by-character with biometric keystroke cadence (avoids Ctrl+V paste events)."""
    return _request(
        "POST",
        f"/profiles/{profile_id}/paste-human",
        json={
            "text": text,
            "selector": selector,
            "clear": clear,
            "submit": submit,
            "target_id": target_id,
            "speed": speed,
        },
    )


@mcp.tool()
def arrange_windows(
    layout: str = "grid",
    profile_ids: list[str] | None = None,
    screen_width: int = 1728,
    screen_height: int = 1040,
    columns: int = 0,
) -> dict[str, Any]:
    """Tile or cascade open browser windows (`layout`: `grid`, `horizontal`, or `cascade`)."""
    return _request(
        "POST",
        "/windows/arrange",
        json={
            "layout": layout,
            "profile_ids": profile_ids or [],
            "screen_width": screen_width,
            "screen_height": screen_height,
            "columns": columns,
        },
    )


@mcp.tool()
def broadcast_windows(
    action: str = "navigate",
    profile_ids: list[str] | None = None,
    url: str = "",
    text: str = "",
    texts_per_window: list[str] | None = None,
    selector: str = "",
    delta_y: float = 500.0,
    submit: bool = False,
) -> dict[str, Any]:
    """Synchronize an action across multiple open windows (`navigate`, `paste_same`, `paste_unique`, `scroll`)."""
    return _request(
        "POST",
        "/synchronizer/broadcast",
        json={
            "action": action,
            "profile_ids": profile_ids or [],
            "url": url,
            "text": text,
            "texts_per_window": texts_per_window or [],
            "selector": selector,
            "delta_y": delta_y,
            "submit": submit,
        },
    )


@mcp.tool()
def warmup_profile(
    profile_id: str,
    preset: str = "social_global",
    urls: list[str] | None = None,
    dwell_seconds: float = 2.0,
) -> dict[str, Any]:
    """Run Cookie Robot warm-up (`social_global`, `ecommerce_us`, `tech_creator`, or custom `urls`) to build organic browsing history."""
    return _request(
        "POST",
        f"/profiles/{profile_id}/warmup",
        json={"preset": preset, "urls": urls or [], "dwell_seconds": dwell_seconds},
    )


@mcp.tool()
def manage_bookmarks(
    action: str = "list",
    title: str = "",
    url: str = "",
    folder: str = "",
    group_id: str = "",
    bookmark_id: str = "",
    bulk_text: str = "",
) -> Any:
    """Manage shared browser bookmarks (`action`: `list`, `create`, `bulk_import`, `delete`)."""
    if action == "list":
        return _request("GET", "/bookmarks", params={"group_id": group_id})
    if action == "create":
        return _request("POST", "/bookmarks", json={"title": title, "url": url, "folder": folder, "group_id": group_id})
    if action == "bulk_import":
        return _request("POST", "/bookmarks/bulk", json={"text": bulk_text, "folder": folder, "group_id": group_id})
    if action == "delete":
        return _request("DELETE", f"/bookmarks/{bookmark_id}")
    raise ValueError(f"Unsupported bookmark action: {action}")


# ---------------------------------------------------------------------------
# Social Media Asset Staging, Calendar Scheduling & Direct File Upload
# (Designed for Claude Code, Codex & AI Video/Content Pipelines)
# ---------------------------------------------------------------------------


def _stage_local_or_remote_media(
    *,
    file_path: str = "",
    filename: str = "",
    data_base64: str = "",
) -> dict[str, Any]:
    api_url, _ = _resolve_connection()
    is_local_daemon = "127.0.0.1" in api_url or "localhost" in api_url
    clean_path = str(file_path or "").strip()
    if clean_path:
        src = Path(clean_path).expanduser().resolve()
        if is_local_daemon and src.is_file():
            return _request("POST", "/social-ops/media", json={"file_path": str(src)})
        if src.is_file():
            return _request(
                "POST",
                "/social-ops/media",
                params={"filename": src.name},
                content=src.read_bytes(),
                headers={"Content-Type": "application/octet-stream"},
            )
        # Fallback: path may exist on the Moltskin host machine directly
        return _request("POST", "/social-ops/media", json={"file_path": clean_path})
    if data_base64:
        return _request(
            "POST",
            "/social-ops/media",
            json={"filename": filename or "media.mp4", "data_base64": data_base64},
        )
    raise ValueError("Provide either `file_path` (path to .mp4/.mov/.png/.jpg/.webp) or `data_base64`.")


@mcp.tool()
def upload_file_to_page(
    profile_id: str,
    file_paths: list[str],
    selector: str = "input[type='file']",
    target_id: str = "",
) -> dict[str, Any]:
    """Attach local video/image files directly into a running browser tab's `<input type='file'>` via stealth CDP DOM.setFileInputFiles (zero Runtime.enable).

    Works across React, Shadow DOM, and iframes (TikTok Studio, YouTube Studio, X, Instagram, Reddit).
    """
    return _request(
        "POST",
        f"/profiles/{profile_id}/pages/upload",
        json={"files": file_paths, "selector": selector, "target_id": target_id},
    )


@mcp.tool()
def stage_social_media(
    file_path: str = "",
    filename: str = "",
    data_base64: str = "",
) -> dict[str, Any]:
    """Ingest a rendered video (`.mp4`/`.mov`/`.webm`) or image (`.png`/`.jpg`/`.webp`/`.gif`) into Moltskin's local media vault.

    Returns `{id, filename, kind, mime, size_bytes, url}` ready for `schedule_social_post` or `batch_schedule_social_posts`.
    """
    return _stage_local_or_remote_media(file_path=file_path, filename=filename, data_base64=data_base64)


@mcp.tool()
def schedule_social_post(
    title: str,
    content_body: str = "",
    media_paths: list[str] | None = None,
    media_urls: list[str] | None = None,
    profile_id: str = "",
    platform: str = "TikTok",
    scheduled_at: str = "",
    target_url: str = "",
    jitter_minutes: int = 12,
    slice_duration_min: int = 10,
    swap_out_after: bool = True,
    run_now: bool = False,
) -> dict[str, Any]:
    """Push a finished video/image post + caption/hashtags from Claude Code or Codex into Moltskin's Social Calendar (`#/social-calendar`).

    - Pass `media_paths=["/abs/path/to/video.mp4"]` (automatically staged into Moltskin's media vault) and/or `media_urls`.
    - `scheduled_at`: ISO local time `YYYY-MM-DDTHH:MM` (defaults to current time if omitted).
    - Set `run_now=True` to immediately launch the profile in a time-slice, open the platform's creator upload page,
      inject the video/images into `<input type='file'>`, and human-type `content_body`.
    """
    staged_urls: list[str] = list(media_urls or [])
    for fp in media_paths or []:
        if str(fp or "").strip():
            asset = _stage_local_or_remote_media(file_path=str(fp).strip())
            if asset["url"] not in staged_urls:
                staged_urls.append(asset["url"])
    created = _request(
        "POST",
        "/social-ops/calendar",
        json={
            "domain": "social",
            "task_type": "post",
            "title": title,
            "content_body": content_body,
            "media_urls": staged_urls,
            "profile_id": profile_id or None,
            "platform": platform,
            "scheduled_at": scheduled_at,
            "target_url": target_url,
            "jitter_minutes": jitter_minutes,
            "slice_duration_min": slice_duration_min,
            "swap_out_after": swap_out_after,
        },
    )
    if run_now:
        exec_res = _request("POST", f"/social-ops/calendar/{created['id']}/run", json={})
        return {"task": created, "execution": exec_res}
    return created


@mcp.tool()
def batch_schedule_social_posts(
    items: list[dict[str, Any]],
    profile_id: str = "",
    platform: str = "TikTok",
    start_at: str = "",
    interval_minutes: int = 720,
    jitter_minutes: int = 12,
    swap_out_after: bool = True,
) -> dict[str, Any]:
    """Batch-push multiple generated videos/images + captions into the Social Calendar with automatic staggered intervals.

    Each element in `items` supports `{title, content_body, media_paths: [...], media_urls: [...], scheduled_at?, profile_id?, platform?}`.
    """
    normalized_items: list[dict[str, Any]] = []
    for raw in items:
        entry = dict(raw)
        urls = list(entry.get("media_urls") or [])
        for fp in entry.pop("media_paths", None) or []:
            if str(fp or "").strip():
                asset = _stage_local_or_remote_media(file_path=str(fp).strip())
                if asset["url"] not in urls:
                    urls.append(asset["url"])
        entry["media_urls"] = urls
        normalized_items.append(entry)
    return _request(
        "POST",
        "/social-ops/calendar/batch",
        json={
            "items": normalized_items,
            "profile_id": profile_id or None,
            "platform": platform,
            "start_at": start_at,
            "interval_minutes": interval_minutes,
            "jitter_minutes": jitter_minutes,
            "swap_out_after": swap_out_after,
        },
    )


@mcp.tool()
def list_social_calendar(
    month: str = "",
    profile_id: str = "",
    status: str = "all",
) -> list[dict[str, Any]]:
    """List scheduled or completed social posts and warm-up tasks in the Social Calendar (`month`: `YYYY-MM`)."""
    params: dict[str, Any] = {"domain": "social", "status": status}
    if month:
        params["month"] = month
    if profile_id:
        params["profile_id"] = profile_id
    return _request("GET", "/social-ops/calendar", params=params)


@mcp.tool()
def run_social_calendar_task(task_id: str) -> dict[str, Any]:
    """Immediately execute a scheduled Social Calendar task inside a managed time-slice (attaches media & types caption)."""
    return _request("POST", f"/social-ops/calendar/{task_id}/run", json={})


def register_plugin_mcp_tools(
    server: Any | None = None,
    request_fn: Any | None = None,
    *,
    query_remote: bool = True,
) -> list[str]:
    """Dynamically register MCP tools declared by currently enabled Moltskin plugins."""
    target_server = server if server is not None else mcp
    req_callable = request_fn if request_fn is not None else _request
    registered: set[str] = getattr(target_server, "_moltskin_plugin_mcp_ids", set())
    if not hasattr(target_server, "_moltskin_plugin_mcp_ids"):
        setattr(target_server, "_moltskin_plugin_mcp_ids", registered)

    enabled_remote_ids: set[str] | None = None
    if query_remote:
        try:
            status = req_callable("GET", "/plugins")
            if isinstance(status, dict):
                if status.get("disabled_by_env"):
                    return []
                enabled_remote_ids = {
                    str(p.get("id"))
                    for p in (status.get("plugins") or [])
                    if isinstance(p, dict) and p.get("enabled")
                }
        except Exception:  # noqa: BLE001 - fall back to local plugin discovery when daemon isn't up yet
            enabled_remote_ids = None

    try:
        from moltskin.services.core import extensions_loader

        exts = (
            [
                ext
                for pid in enabled_remote_ids
                if (ext := extensions_loader.ensure_extension_loaded(pid)) is not None
            ]
            if enabled_remote_ids is not None
            else list(extensions_loader.discover_extensions())
        )
    except Exception:  # noqa: BLE001
        return []

    added: list[str] = []
    for ext in exts:
        if ext.id in registered or not callable(ext.mcp_register):
            continue
        try:
            ext.mcp_register(target_server, req_callable)
            registered.add(ext.id)
            added.append(ext.id)
        except Exception:  # noqa: BLE001 - faulty plugin must never prevent MCP startup
            continue
    return added


def main() -> None:
    """Console entry point for `moltskin-mcp` (stdio MCP server)."""
    register_plugin_mcp_tools()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
