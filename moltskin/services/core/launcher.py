"""Launcher：Moltskin Chromium 环境进程的启动、停止、状态回收。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from threading import Lock, Thread
import time
from typing import Any

from moltskin._platforms import current as host_platform

from . import bookmarks_warmup, cdp, chromium, config, cookies as cookie_store, db, extensions, geoip, observation, profile_defaults, proxy_settings, social_accounts
from .proxy_bridge import ProxyBridge, ProxyBridgeError
from .proxy_settings import chromium_proxy_server
from .secret_store import decrypt

ACTIVE_STATES = ("starting", "running", "stopping")
_active_bridges: dict[str, ProxyBridge] = {}
_window_watch_lock = Lock()
_window_watch_state: dict[str, dict[str, Any]] = {}
_headless_sessions: set[str] = set()
_native_quit_sessions: set[str] = set()
_REAL_EXPORT_LIVE_COOKIES = cdp.export_live_cookies
_REAL_CLOSE_BROWSER = cdp.close_browser


def _close_bridge(session_id: str) -> None:
    bridge = _active_bridges.pop(session_id, None)
    if bridge is not None:
        bridge.close()


def _proxy_hash(proxy) -> str:
    # Hash the stored ciphertext, never persist a second copy of a secret.
    fields = [proxy[k] for k in ("id", "protocol", "host", "port", "username", "password")]
    relay_port = proxy_settings.socks5_preproxy_port(proxy["protocol"], proxy["host"])
    if relay_port is not None:
        fields.append(relay_port)
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


class LaunchError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _pid_alive(pid: int | None) -> bool:
    return host_platform.pid_alive(pid)


SESSION_QUERY = (
    "SELECT s.*, p.engine, p.user_data_dir FROM sessions s "
    "JOIN profiles p ON p.id=s.profile_id "
)


_AUTO_BADGE_PALETTE = (
    "1e6f63",  # Deep Teal (Multilogin/AdsPower signature capsule)
    "2563eb",  # Royal Cobalt Blue
    "6d28d9",  # Indigo Violet
    "b45309",  # Warm Amber
    "be123c",  # Crimson Rose
    "0f766e",  # Ocean Teal
)


def _truncate_visual_width(text: str, max_units: float) -> str:
    """Truncate string by visual width (CJK char = 1.85 units, ASCII = 1.0 unit)."""
    acc = 0.0
    out: list[str] = []
    for ch in text:
        w = 1.85 if ord(ch) > 0x2E7F else 1.0
        if acc + w > max_units and out:
            break
        out.append(ch)
        acc += w
    return "".join(out).strip()


def derive_profile_badges(profile, window_seq: int) -> tuple[str, str, str]:
    """Return `(dock_badge, toolbar_label, badge_color)` for native Chromium UI chrome."""
    keys = profile.keys() if hasattr(profile, "keys") else ()
    raw_color = str((profile["badge_color"] if "badge_color" in keys else "") or "").strip().lstrip("#").lower()
    if raw_color == "none":
        return ("", "", "")

    raw_custom = str((profile["badge_text"] if "badge_text" in keys else "") or "").strip()
    raw_name = str((profile["name"] if "name" in keys else "") or "").strip()

    if raw_custom:
        toolbar_label = _truncate_visual_width(raw_custom, 18.0)
        dock_badge = _truncate_visual_width(raw_custom, 8.5).rstrip(" ·-|/") or _truncate_visual_width(raw_custom, 8.5)
    elif raw_name:
        toolbar_label = _truncate_visual_width(raw_name, 18.0)
        dock_badge = _truncate_visual_width(raw_name, 8.5).rstrip(" ·-|/") or _truncate_visual_width(raw_name, 8.5)
    else:
        toolbar_label = f"#{window_seq}"
        dock_badge = str(window_seq)

    if raw_color in ("plain", "text"):
        eff_color = "plain"
    elif len(raw_color) == 6 and all(c in "0123456789abcdef" for c in raw_color):
        eff_color = raw_color
    else:
        idx = max(0, int(window_seq or 1) - 1) % len(_AUTO_BADGE_PALETTE)
        eff_color = _AUTO_BADGE_PALETTE[idx]

    return (dock_badge, toolbar_label, eff_color)


def _session_alive(session) -> bool:
    if not _pid_alive(session["pid"]):
        return False
    try:
        return chromium.matches_process(Path(session["user_data_dir"]), session["pid"])
    except OSError as exc:
        raise LaunchError("PROCESS_CHECK_FAILED", "无法确认浏览器进程归属，请稍后重试", 503) from exc


def _active_session(conn, profile_id: str):
    placeholders = ",".join("?" for _ in ACTIVE_STATES)
    return conn.execute(
        SESSION_QUERY + f"WHERE s.profile_id=? AND s.state IN ({placeholders}) "
        "ORDER BY started_at DESC LIMIT 1",
        (profile_id, *ACTIVE_STATES),
    ).fetchone()


def _finish_session(
    session_id: str,
    profile_id: str,
    state: str,
    code: str | None = None,
    message: str | None = None,
    *,
    observed_exit: bool = False,
    clean_exit: bool = False,
) -> None:
    _close_bridge(session_id)
    with _window_watch_lock:
        _window_watch_state.pop(session_id, None)
        _headless_sessions.discard(session_id)
        _native_quit_sessions.discard(session_id)
    blocked = ""
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        entry = conn.execute(
            "SELECT s.state,s.error_code,s.error_message,s.started_at,r.lease_hash,r.snapshot_pending,"
            "p.user_data_dir,p.last_session_id FROM sessions s JOIN profiles p ON p.id=s.profile_id "
            "LEFT JOIN session_runtime r ON r.session_id=s.id WHERE s.id=?",
            (session_id,),
        ).fetchone()
        if not entry:
            return
        if entry["error_code"] == "RECOVERY_UNCONFIRMED":
            code, message = entry["error_code"], entry["error_message"]
            blocked = message
        elif entry["snapshot_pending"]:
            code = "SNAPSHOT_UNCONFIRMED"
            message = blocked = "关窗快照未能确认，已保留上一版本。请重新打开窗口并从面板关闭后再同步。"
        elif (state in ("crashed", "killed") or code == "EXIT_UNCONFIRMED"
              or (observed_exit and not clean_exit and entry["state"] != "stopping")):
            blocked = "窗口退出状态未确认，已暂停自动推送，请检查后再同步。"
        elif clean_exit and entry["state"] == "running" and entry["last_session_id"] == session_id:
            try:
                directory = config.stored_profile_directory(profile_id, entry["user_data_dir"])
                cookie_store.confirm_empty_after_exit(directory, entry["started_at"])
            except Exception:
                code = "SNAPSHOT_UNCONFIRMED"
                message = blocked = "无法确认窗口的最后一次保存，已保留上一版本。请从面板重新打开并关闭窗口。"
        changed = conn.execute(
            "UPDATE sessions SET state=?, error_code=?, error_message=?, ended_at=COALESCE(ended_at, ?) "
            "WHERE id=? AND (state IN ('starting','running','stopping') OR (? AND error_code='EXIT_UNCONFIRMED'))",
            (state, code, message, db.now(), session_id, observed_exit),
        )
        if not changed.rowcount:
            return
        conn.execute("DELETE FROM session_runtime WHERE session_id=?", (session_id,))
        profile_status = "ready" if state in ("stopped", "killed") else "crashed"
        latest = conn.execute(
            "UPDATE profiles SET status=?, updated_at=? WHERE id=? AND last_session_id=?",
            (profile_status, db.now(), profile_id, session_id),
        )
    # A failed startup has no browser state to publish. The pending launch
    # releases its own lease only after it has reaped the child.
    if not latest.rowcount or state == "failed" or entry["state"] not in ACTIVE_STATES:
        return
    try:
        from . import team_sync
        team_sync.on_after_close(
            profile_id, session_id, lease_hash=entry["lease_hash"], blocked_reason=blocked,
            confirmed=entry["state"] == "stopping" and entry["snapshot_pending"] == 0,
        )
    except Exception:  # noqa: BLE001
        pass


def _recover_exit(session, code: str, message: str) -> None:
    sid, profile_id = session["id"], session["profile_id"]
    if session["state"] == "stopping":
        _finish_session(sid, profile_id, "stopped")
    else:
        # A restarted service cannot wait() on a browser started by its predecessor.
        _finish_session(sid, profile_id, "stopped", "EXIT_UNCONFIRMED", "浏览器进程已退出，未取得退出码")


def _monitor(
    session_id: str,
    profile_id: str,
    proc: subprocess.Popen,
    _unused: Path | None = None,
) -> None:
    code = proc.wait()
    state = "stopped" if code in (0, -signal.SIGTERM) else "crashed"
    if code in (-getattr(signal, "SIGKILL", 9), -signal.SIGINT):
        with db.session() as conn:
            session = conn.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
        if session and session["state"] == "stopping":
            state = "killed" if code == -getattr(signal, "SIGKILL", 9) else "stopped"
    elif sys.platform == "win32" and state == "crashed":
        # Windows reports TerminateProcess as a positive exit code. A browser
        # that only exits after stop() asked it to is a killed session, not a
        # crash; sessions that died while starting/running keep "crashed".
        with db.session() as conn:
            session = conn.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
        if session and session["state"] == "stopping":
            state = "killed"
    _finish_session(
        session_id,
        profile_id,
        state,
        None,
        f"进程退出码 {code}" if state == "crashed" else None,
        observed_exit=True,
        clean_exit=code == 0,
    )


def _enabled_extension_ids(conn, profile_id: str) -> list[str]:
    return [
        row["ext_id"]
        for row in conn.execute(
            "SELECT pe.ext_id FROM profile_extensions pe "
            "JOIN extensions e ON e.id = pe.ext_id "
            "WHERE pe.profile_id=? AND e.enabled=1 ORDER BY e.created_at ASC, pe.ext_id ASC",
            (profile_id,),
        ).fetchall()
    ]


def _chromium_directory(profile) -> Path:
    try:
        return config.stored_profile_directory(profile["id"], profile["user_data_dir"])
    except (ValueError, OSError, RuntimeError) as exc:
        raise LaunchError("INVALID_PROFILE_DIRECTORY", "环境目录异常，请检查数据目录。") from exc


def capture_frontmost_pid() -> int:
    """Capture the frontmost process PID (distinguishes the panel from profile windows)."""
    if sys.platform == "win32":
        from moltskin._platforms.windows import foreground_pid

        return foreground_pid()
    if sys.platform != "darwin":
        return 0
    try:
        out = subprocess.check_output(
            [
                "osascript",
                "-l",
                "JavaScript",
                "-e",
                'ObjC.import("AppKit"); $.NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier',
            ],
            text=True,
            timeout=1.5,
            stderr=subprocess.DEVNULL,
        ).strip()
        return int(out) if out.isdigit() else 0
    except Exception:
        return 0


_objc_appkit_lock = Lock()
_objc_appkit_fns: tuple[Any, Any, Any] | None = None


def _macos_appkit_fns():
    """Return cached (activate_pid_fn, hide_pid_fn, is_hidden_pid_fn) via in-process AppKit (<5ms)."""
    global _objc_appkit_fns
    if sys.platform != "darwin":
        return None
    if _objc_appkit_fns is not None:
        return _objc_appkit_fns
    with _objc_appkit_lock:
        if _objc_appkit_fns is not None:
            return _objc_appkit_fns
        import ctypes

        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        cls = objc.objc_getClass(b"NSRunningApplication")
        sel_pid = objc.sel_registerName(b"runningApplicationWithProcessIdentifier:")
        sel_act = objc.sel_registerName(b"activateWithOptions:")
        sel_hide = objc.sel_registerName(b"hide")
        sel_unhide = objc.sel_registerName(b"unhide")
        sel_is_hidden = objc.sel_registerName(b"isHidden")
        msg_pid = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)(("objc_msgSend", objc))
        msg_act = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong)(("objc_msgSend", objc))
        msg_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))

        def _do_activate(pid: int) -> bool:
            if pid <= 0:
                return False
            app = msg_pid(cls, sel_pid, int(pid))
            if not app:
                return False
            msg_bool(app, sel_unhide)
            return bool(msg_act(app, sel_act, 3))

        def _do_hide(pid: int) -> bool:
            if pid <= 0:
                return False
            app = msg_pid(cls, sel_pid, int(pid))
            if not app:
                return False
            msg_bool(app, sel_hide)
            return bool(msg_bool(app, sel_is_hidden))

        def _do_is_hidden(pid: int) -> bool:
            if pid <= 0:
                return False
            app = msg_pid(cls, sel_pid, int(pid))
            return bool(msg_bool(app, sel_is_hidden)) if app else False

        _objc_appkit_fns = (_do_activate, _do_hide, _do_is_hidden)
        return _objc_appkit_fns


def activate_pid_fast(pid: int) -> bool:
    """Activate a macOS PID in-process via AppKit (<5ms, zero subprocess)."""
    if sys.platform != "darwin" or pid <= 0:
        return False
    try:
        fns = _macos_appkit_fns()
        return bool(fns and fns[0](pid))
    except Exception:
        return False


def hide_pid_fast(pid: int) -> bool:
    """Hide a macOS GUI app (AppKit hide) so Chromium stays normal-compositing in background without popping up."""
    if sys.platform != "darwin" or pid <= 0:
        return False
    try:
        fns = _macos_appkit_fns()
        return bool(fns and fns[1](pid))
    except Exception:
        return False


def is_pid_hidden_fast(pid: int) -> bool:
    """Return True if a macOS GUI app is currently hidden via AppKit."""
    if sys.platform != "darwin" or pid <= 0:
        return False
    try:
        fns = _macos_appkit_fns()
        return bool(fns and fns[2](pid))
    except Exception:
        return False


def hide_profile_window_fast(profile_dir: Path) -> bool:
    """Hide a running Chromium profile app on macOS without Dock miniaturization."""
    if sys.platform != "darwin":
        return False
    try:
        lock = Path(profile_dir) / "SingletonLock"
        if not lock.is_symlink():
            return False
        pid_str = os.readlink(lock).rsplit("-", 1)[-1]
        if not pid_str.isdigit():
            return False
        return hide_pid_fast(int(pid_str))
    except Exception:
        return False


def _activate_windows_panel() -> bool:
    """Raise the Windows control panel window for its manager profile."""
    from moltskin._platforms.windows import WindowsPlatform

    try:
        pid = WindowsPlatform().find_profile_process(config.DATA_DIR / "manager-desktop")
        if pid is None:
            return False
        from moltskin._platforms.windows import bring_process_to_front

        return bring_process_to_front(pid, timeout=0.4)
    except OSError:
        return False


def activate_panel_window_fast() -> bool:
    """Activate the Moltskin desktop panel in-process (<45ms, zero subprocess)."""
    if sys.platform == "win32":
        return _activate_windows_panel()
    if sys.platform != "darwin":
        return False
    try:
        lock = config.DATA_DIR / "manager-desktop" / "SingletonLock"
        if not lock.is_symlink():
            return False
        pid_str = os.readlink(lock).rsplit("-", 1)[-1]
        if not pid_str.isdigit():
            return False
        return activate_pid_fast(int(pid_str))
    except Exception:
        return False


def restore_frontmost_pid(pid: int, delay: float = 0.0) -> None:
    """Re-activate the exact frontmost PID without Accessibility permissions."""
    if sys.platform == "win32":
        if pid <= 0:
            return
        try:
            if delay > 0:
                time.sleep(delay)
            from moltskin._platforms.windows import bring_process_to_front

            bring_process_to_front(pid, timeout=0.4)
        except OSError:
            pass
        return
    if sys.platform != "darwin" or pid <= 0:
        return
    try:
        if delay > 0:
            time.sleep(delay)
        if activate_pid_fast(pid):
            return
        subprocess.run(
            [
                "osascript",
                "-l",
                "JavaScript",
                "-e",
                f'ObjC.import("AppKit"); const a = $.NSRunningApplication.runningApplicationWithProcessIdentifier({int(pid)}); if (a) a.activateWithOptions(3);',
            ],
            timeout=1.8,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except Exception:
        pass


def _clear_crash_exit_type(profile_dir: Path) -> None:
    """Prevent Chromium from reopening a duplicate crash-restore window when not restoring session."""
    prefs_path = profile_dir / "Default" / "Preferences"
    if not prefs_path.is_file():
        return
    try:
        data = json.loads(prefs_path.read_text(encoding="utf-8"))
        prof_cfg = data.get("profile")
        if isinstance(prof_cfg, dict) and prof_cfg.get("exit_type") == "Crashed":
            prof_cfg["exit_type"] = "Normal"
            prefs_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _resolve_profile_credentials(profile_id: str) -> tuple[str, str, str]:
    """Return `(username, password, totp_secret)` from profile fields or bound Vault item."""
    try:
        with db.session() as conn:
            row = conn.execute(
                "SELECT account_username, account_password, totp_secret FROM profiles WHERE id = ?",
                (profile_id,),
            ).fetchone()
            if row is None:
                return ("", "", "")
            u = str(row["account_username"] or "").strip()
            p = (decrypt(row["account_password"]) or "") if row["account_password"] else ""
            t = (decrypt(row["totp_secret"]) or "") if row["totp_secret"] else ""
            if u or p or t:
                return (u, p, t)
            try:
                vrow = conn.execute(
                    "SELECT username, password_enc, totp_secret_enc FROM vault_items WHERE profile_id = ? "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (profile_id,),
                ).fetchone()
            except Exception:  # noqa: BLE001
                vrow = None
            if vrow is not None:
                vu = str(vrow["username"] or "").strip()
                vp = (decrypt(vrow["password_enc"]) or "") if vrow["password_enc"] else ""
                vt = (decrypt(vrow["totp_secret_enc"]) or "") if vrow["totp_secret_enc"] else ""
                return (vu, vp, vt)
    except Exception:  # noqa: BLE001
        pass
    return ("", "", "")


def _auto_autofill_watcher(profile_id: str, profile_dir: Path, proc: subprocess.Popen) -> None:
    """Automatically fill login/password/2FA inputs (and bound Email / SMS OTP codes) whenever a login form appears."""
    from . import email_otp, sms_otp, vault as secret_vault

    seen_keys: set[str] = set()
    email_attempts: dict[str, int] = {}
    sms_attempts: dict[str, int] = {}
    filled_email_codes: set[str] = set()
    filled_sms_codes: set[str] = set()
    delays = [1.8, 2.2, 3.0, 4.0]
    step = 0
    while proc.poll() is None:
        wait_s = delays[step] if step < len(delays) else 4.5
        step += 1
        time.sleep(wait_s)
        bound_email_pid = ""
        bound_sms_phone = ""
        if proc.poll() is None:
            try:
                (u, p, t), plat_map, site_creds = secret_vault.resolve_profile_autofill(profile_id)
            except Exception:  # noqa: BLE001
                u, p, t, plat_map, site_creds = "", "", "", {}, []
            try:
                with db.session() as conn:
                    erow = conn.execute(
                        "SELECT email_profile_id, email_oauth_enc, sms_phone FROM profiles WHERE id=?", (profile_id,)
                    ).fetchone()
                bound_email_pid = str((erow["email_profile_id"] if erow else "") or "").strip()
                has_bound_email_oauth = bool(erow and erow["email_oauth_enc"])
                bound_sms_phone = str((erow["sms_phone"] if erow else "") or "").strip()
            except Exception:  # noqa: BLE001
                bound_email_pid = ""
                has_bound_email_oauth = False
                bound_sms_phone = ""
        else:
            break
        if not (u or p or t or plat_map or site_creds or bound_email_pid or has_bound_email_oauth or bound_sms_phone):
            if step >= len(delays):
                time.sleep(5.5)
            continue
        filled: list[str] = []
        if plat_map or site_creds:
            try:
                filled = social_accounts.auto_autofill_open_tabs(
                    str(profile_dir),
                    platform_credentials=plat_map,
                    site_credentials=site_creds,
                    seen_keys=seen_keys,
                )
                if filled:
                    db.log("profile.autofill", profile_id, {"filled": filled, "auto": True})
            except Exception:  # noqa: BLE001
                pass

        # Automatic Email / SMS OTP extraction & fill when an empty OTP box is waiting and totp wasn't just filled
        if (bound_email_pid or bound_sms_phone) and "totp" not in filled and proc.poll() is None:
            try:
                det = email_otp.detect_target_otp_field(profile_dir)
                if det.get("found") and det.get("is_empty") and not det.get("user_typing"):
                    cur_url = str(det.get("url") or "")
                    matched_plat = social_accounts.match_platform_for_url(cur_url)
                    has_local_totp = bool(
                        (matched_plat and matched_plat in plat_map and plat_map[matched_plat][2])
                        or (not plat_map and t)
                    )
                    att_key = f"{det.get('target_id')}:{cur_url.split('?')[0][:140]}"
                    otp_filled_now = False

                    # 1. If page explicitly hints SMS (or no email window is bound), try SMS OTP first
                    if bound_sms_phone and (det.get("sms_hint") or (not has_local_totp and not bound_email_pid)):
                        s_tries = sms_attempts.get(att_key, 0)
                        if s_tries < 4:
                            sms_attempts[att_key] = s_tries + 1
                            try:
                                s_res = sms_otp.autofill_sms_otp_for_profile(
                                    profile_id,
                                    target_id=str(det.get("target_id") or ""),
                                    timeout_sec=3.0,
                                    fill_if_possible=False,
                                )
                                sc_key = f"{att_key}:{s_res['code']}"
                                if s_res.get("code") and sc_key not in filled_sms_codes:
                                    if email_otp.fill_otp_into_target(profile_dir, det, s_res["code"], submit=False):
                                        filled_sms_codes.add(sc_key)
                                        otp_filled_now = True
                                        db.log(
                                            "profile.sms_otp_autofill",
                                            profile_id,
                                            {"sms_phone": bound_sms_phone, "auto": True},
                                        )
                            except Exception:  # noqa: BLE001
                                pass

                    # 2. Try Bound Email window OTP
                    if not otp_filled_now and (bound_email_pid or has_bound_email_oauth) and (not has_local_totp or det.get("email_hint")):
                        tries = email_attempts.get(att_key, 0)
                        if tries < 3:
                            email_attempts[att_key] = tries + 1
                            try:
                                res = email_otp.autofill_email_otp_for_profile(
                                    profile_id,
                                    target_id=str(det.get("target_id") or ""),
                                    timeout_sec=5.0,
                                    fill_if_possible=False,
                                    max_age_sec=900.0 if has_bound_email_oauth else None,
                                )
                                code_key = f"{att_key}:{res['code']}"
                                if res.get("code") and code_key not in filled_email_codes:
                                    if email_otp.fill_otp_into_target(profile_dir, det, res["code"], submit=False):
                                        filled_email_codes.add(code_key)
                                        otp_filled_now = True
                                        db.log(
                                            "profile.email_otp_autofill",
                                            profile_id,
                                            {
                                                "email_profile_id": bound_email_pid,
                                                "source": res.get("source") or "email_window",
                                                "auto": True,
                                            },
                                        )
                            except Exception:  # noqa: BLE001
                                pass

                    # 3. Fallback: if both Email and SMS are bound and Email didn't find a code yet, also check SMS
                    if not otp_filled_now and bound_sms_phone and not det.get("email_hint") and not has_local_totp:
                        s_tries = sms_attempts.get(att_key, 0)
                        if s_tries < 4:
                            sms_attempts[att_key] = s_tries + 1
                            try:
                                s_res = sms_otp.autofill_sms_otp_for_profile(
                                    profile_id,
                                    target_id=str(det.get("target_id") or ""),
                                    timeout_sec=2.0,
                                    fill_if_possible=False,
                                )
                                sc_key = f"{att_key}:{s_res['code']}"
                                if s_res.get("code") and sc_key not in filled_sms_codes:
                                    if email_otp.fill_otp_into_target(profile_dir, det, s_res["code"], submit=False):
                                        filled_sms_codes.add(sc_key)
                                        db.log(
                                            "profile.sms_otp_autofill",
                                            profile_id,
                                            {"sms_phone": bound_sms_phone, "auto": True},
                                        )
                            except Exception:  # noqa: BLE001
                                pass
            except Exception:  # noqa: BLE001
                pass


@dataclass
class _PendingLaunch:
    """Own the lease until a running monitor can observe the child's exit."""

    token: str | None = None
    child: tuple[str, subprocess.Popen] | None = None

    def abort(self, profile_id: str) -> None:
        from . import team_sync

        if self.child is not None:
            sid, proc = self.child
            if proc.poll() is None:
                # An exception between Popen and monitor.start() must not
                # leave an unmonitored browser using a released profile.
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    if proc.poll() is None:
                        Thread(target=_monitor, args=(sid, profile_id, proc), daemon=True).start()
                        return
            try:
                _finish_session(sid, profile_id, "failed", "LAUNCH_FAILED", "浏览器启动未完成")
            finally:
                team_sync.on_launch_aborted(profile_id, self.token)
            return
        team_sync.on_launch_aborted(profile_id, self.token)


def launch(profile_id: str, actor: str = "local", *, background: bool = False, temporary_headless: bool = False) -> dict:
    pending = _PendingLaunch()
    try:
        return _launch_impl(profile_id, actor=actor, background=background, pending=pending,
                            temporary_headless=temporary_headless)
    except BaseException:
        try:
            pending.abort(profile_id)
        except Exception:  # noqa: BLE001 - preserve the original launch error
            pass
        raise


def _launch_inputs(profile_id: str):
    with db.session() as conn:
        profile = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if profile is None:
            raise LaunchError("PROFILE_NOT_FOUND", "环境不存在", 404)
        profile_dir = _chromium_directory(profile)
        planned_ext_ids = _enabled_extension_ids(conn, profile_id)
        from . import default_browser as _default_browser

        seq_row = conn.execute(
            "SELECT COUNT(*) AS seq FROM profiles WHERE id != ? AND (created_at < ? OR (created_at = ? AND id <= ?))",
            (_default_browser.DEFAULT_BROWSER_ID, profile["created_at"], profile["created_at"], profile_id),
        ).fetchone()
        window_seq = int(seq_row["seq"]) if seq_row and seq_row["seq"] else 1

        session = _active_session(conn, profile_id)
        if session:
            if _session_alive(session):
                raise LaunchError("PROFILE_LOCKED", "该环境正在运行", 409)
            _recover_exit(session, "STALE_SESSION", "上次会话已失效")

        proxy = None
        if profile["proxy_id"]:
            row = conn.execute("SELECT * FROM proxies WHERE id=?", (profile["proxy_id"],)).fetchone()
            if row is None:
                raise LaunchError("PROXY_FAILED", "绑定的代理不存在", 422)
            # 坏代理一定要拦：带着坏代理打开环境会直接暴露本机 IP
            if row["status"] in ("failed", "mismatch"):
                raise LaunchError("PROXY_FAILED", "代理不可用，请先重新检测", 422)
            if db.get_setting("require_proxy_ok", False) and row["status"] not in ("ok", "slow"):
                raise LaunchError(
                    "PROXY_UNCHECKED", "严格模式下代理必须先检测通过", 422
                )
            proxy = dict(row)
            proxy["_raw_password"] = row["password"]
            try:
                proxy["password"] = decrypt(proxy.get("password"))
            except ValueError as exc:
                raise LaunchError("PROXY_CREDENTIAL", str(exc), 422) from exc

        from . import ai_web_ops, ecommerce_ops
        ecommerce_ops.check_pre_launch_store_guard(conn, profile, proxy)
        ai_web_ops.check_pre_launch_ai_guard(conn, profile, proxy)
        return profile, profile_dir, planned_ext_ids, window_seq, proxy


def _launch_impl(
    profile_id: str,
    actor: str = "local",
    *,
    background: bool = False,
    pending: _PendingLaunch,
    temporary_headless: bool = False,
) -> dict:
    from . import ai_web_ops, backup as backup_store, ecommerce_ops, team_sync

    if backup_store.is_restore_in_progress():
        raise LaunchError("BACKUP_RESTORE_IN_PROGRESS", "备份恢复正在进行，请等待完成后再启动环境", 409)

    profile, profile_dir, planned_ext_ids, window_seq, proxy = _launch_inputs(profile_id)
    try:
        tok = team_sync.on_before_launch(profile_id)
        pending.token = tok
        if tok:
            # Pull may have changed the profile and its proxy. Revalidate and
            # build arguments from that revision on this very first launch.
            profile, profile_dir, planned_ext_ids, window_seq, proxy = _launch_inputs(profile_id)
    except team_sync.TeamSyncError as exc:
        raise LaunchError(exc.code, exc.message, exc.status) from exc

    from . import memory_governor
    memory_governor.ensure_capacity_for_launch(profile_id)

    session_id = f"ss_{os.urandom(6).hex()}"
    log_path = config.RUN_DIR / f"{session_id}.log"
    launch_settings = db.get_settings({
        "headless": False, "open_manager_on_launch": True,
        "port_scan_protection": True, "port_scan_allowlist": "",
        "widevine_cdm_mode": "auto", "widevine_cdm_path": "",
        "quit_on_last_window_close": True,
        "proxy_relay_mode": "auto",
    })
    headless = temporary_headless or config.FORCE_HEADLESS or bool(profile["headless"]) or bool(launch_settings["headless"])
    relay_mode = proxy_settings.normalize_relay_mode(launch_settings.get("proxy_relay_mode"), default="auto")

    bridge = None
    try:
        preproxy_port = proxy_settings.socks5_preproxy_port(proxy["protocol"], proxy["host"]) if proxy else None
        needs_auth_bridge = bool(proxy and (proxy.get("username") or proxy.get("password")))
        needs_relay_bridge = bool(
            proxy
            and relay_mode != "off"
            and not proxy_settings.is_local_or_non_global_host(str(proxy.get("host") or ""))
            and (relay_mode == "always" or proxy_settings.system_proxy_url())
        )
        if proxy and (needs_auth_bridge or needs_relay_bridge or preproxy_port is not None):
            bridge = ProxyBridge(proxy, relay_mode=relay_mode).start()
            _active_bridges[session_id] = bridge
            proxy_server = bridge.url
        else:
            proxy_server = chromium_proxy_server(proxy) if proxy else None
    except (ValueError, OSError, ProxyBridgeError) as exc:
        if bridge is not None:
            _close_bridge(session_id)
        raise LaunchError("INVALID_CHROMIUM_PROXY", f"无法建立本地代理桥：{exc}", 422) from exc

    effective_timezone = profile["browser_timezone"]
    effective_language = profile["browser_language"]
    locale_auto_flag = bool(profile["locale_auto"]) if "locale_auto" in profile.keys() else True
    resolved_auto_locale: tuple[str, str] | None = None
    # The Personal Browser behaves like the user's everyday Chrome: unless the user explicitly
    # turns IP alignment back on, it keeps the host OS language/timezone (empty = system default).
    from . import default_browser as _default_browser

    follow_system_locale = (not locale_auto_flag) and _default_browser.is_protected_personal_profile(profile_id)
    if follow_system_locale:
        pass
    elif proxy:
        px_lang, px_tz = profile_defaults.resolve_ip_locale(
            proxy_country=str(proxy.get("country") or ""),
            proxy_timezone=str(proxy.get("timezone") or ""),
            proxy_exit_ip=str(proxy.get("exit_ip") or ""),
            allow_cached_direct_ip=False,
        )
        has_proxy_country = bool(str(proxy.get("country") or "").strip())
        needs_proxy_geo = (
            ((locale_auto_flag or not effective_language or not effective_timezone)
             and ((not px_lang and not has_proxy_country) or not px_tz))
            or (profile["webrtc_policy"] == "proxy" and not str(proxy.get("exit_ip") or "").strip())
            or (
                profile["geolocation"] == "auto"
                and proxy.get("latitude") is None
                and not str(proxy.get("exit_ip") or "").strip()
            )
        )
        if needs_proxy_geo and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                from . import proxy_checker as _proxy_checker
                checked = _proxy_checker.check_and_save(
                    dict(proxy),
                    exclude_profile_id=profile_id,
                    save_on_failure=False,
                )
                if checked.get("status") in ("ok", "slow"):
                    proxy = {
                        **proxy,
                        **{
                            k: checked.get(k)
                            for k in ("country", "timezone", "exit_ip", "latitude", "longitude")
                            if checked.get(k) is not None
                        },
                    }
                    px_lang, px_tz = profile_defaults.resolve_ip_locale(
                        proxy_country=str(proxy.get("country") or ""),
                        proxy_timezone=str(proxy.get("timezone") or ""),
                        proxy_exit_ip=str(proxy.get("exit_ip") or ""),
                        allow_cached_direct_ip=False,
                    )
            except Exception:  # noqa: BLE001 - best-effort geo lookup must never block launch
                pass
        if locale_auto_flag:
            effective_timezone = px_tz or effective_timezone
            effective_language = px_lang or effective_language
            if px_lang or px_tz:
                resolved_auto_locale = (effective_language, effective_timezone)
        else:
            effective_timezone = effective_timezone or px_tz
            effective_language = effective_language or px_lang
    elif locale_auto_flag or not effective_language or not effective_timezone:
        defs = profile_defaults.get_profile_defaults()
        lang_mode = defs.get("language_mode", "auto_ip")
        direct_probe_enabled = bool(db.get_setting("direct_ip_probe_enabled", True))
        if lang_mode == "auto_ip" and direct_probe_enabled:
            ip_lang, ip_tz = profile_defaults.resolve_ip_locale(
                allow_cached_direct_ip=True,
                allow_stale_direct_ip=True,
                allow_live_direct_ip=not bool(os.environ.get("PYTEST_CURRENT_TEST")),
                direct_cache_max_age=300.0,
                direct_probe_timeout=1.8,
            )
            if locale_auto_flag:
                effective_language = ip_lang or effective_language
                effective_timezone = ip_tz or effective_timezone
                if ip_lang or ip_tz:
                    resolved_auto_locale = (effective_language, effective_timezone)
            else:
                effective_language = effective_language or ip_lang
                effective_timezone = effective_timezone or ip_tz
        elif lang_mode == "fixed":
            if defs.get("browser_language"):
                effective_language = effective_language or str(defs["browser_language"])
            if not effective_timezone and direct_probe_enabled:
                _, ip_tz = profile_defaults.resolve_ip_locale(
                    allow_cached_direct_ip=True,
                    allow_stale_direct_ip=True,
                    allow_live_direct_ip=not bool(os.environ.get("PYTEST_CURRENT_TEST")),
                    direct_cache_max_age=300.0,
                    direct_probe_timeout=1.8,
                )
                effective_timezone = ip_tz or effective_timezone

    geolocation_coords: tuple[float, float, float] | None = None
    if profile["geolocation"] == "custom":
        lat = profile["geolocation_latitude"]
        lon = profile["geolocation_longitude"]
        if lat is None or lon is None:
            _close_bridge(session_id)
            raise LaunchError("INVALID_GEOLOCATION", "自定义定位模式必须填写经度和纬度", 422)
        acc = float(profile["geolocation_accuracy"] or 25.0)
        geolocation_coords = (float(lat), float(lon), acc)
    elif profile["geolocation"] == "auto" and proxy:
        geolocation_coords = geoip.coordinates_for_profile_proxy(proxy, profile_id)
    elif profile["geolocation"] == "auto" and not proxy:
        from . import proxy_checker as _proxy_checker

        cached_direct = _proxy_checker.cached_direct_ip(max_age=300.0)
        if cached_direct:
            geolocation_coords = geoip.coordinates_for_profile_proxy(cached_direct, profile_id)

    webrtc_policy = profile["webrtc_policy"] or "standard"
    webrtc_public_ip = ""
    if webrtc_policy == "proxy" and proxy:
        candidate_ip = (proxy.get("exit_ip") or "").strip()
        if candidate_ip:
            webrtc_public_ip = candidate_ip
    startup_urls = json.loads(profile["startup_urls"] or "[]")
    hibernated_tabs_raw = json.loads(profile["hibernated_tabs"] or "[]") if profile["hibernated_at"] else []
    restored_hib_urls = []
    for tab in hibernated_tabs_raw:
        if not isinstance(tab, dict):
            continue
        try:
            restored_hib_urls.extend(config.validate_startup_urls([tab.get("url")]))
        except ValueError:
            # One unsupported tab must not make the entire profile unlaunchable.
            continue
    effective_custom_urls = (
        startup_urls
        if profile["startup_page"] == "custom"
        else restored_hib_urls
    )
    cookie_store.scrub_plaintext_cookies(profile_dir)
    pending_session_cookies = cookie_store.read_pending_session_cookies(profile_dir, strict=True)
    # Chromium rejects multiple command-line targets in headless mode. Reuse
    # the existing post-connect path for these and for larger saved tab sets.
    needs_tab_restore = profile["startup_page"] != "restore" and (
        (headless and len(effective_custom_urls) > 1) or len(effective_custom_urls) > config.MAX_STARTUP_URLS
    )
    deferred_startup_urls = list(effective_custom_urls) if pending_session_cookies or needs_tab_restore else []
    restoring_saved_tabs = bool(deferred_startup_urls and restored_hib_urls and profile["startup_page"] != "custom")

    try:
        if deferred_startup_urls and profile["startup_page"] == "custom":
            deferred_startup_urls = config.validate_startup_urls(deferred_startup_urls)
        front_pid = capture_frontmost_pid() if (background and not headless) else 0
        process_env = chromium.launch_environment(effective_timezone)
        store_gate_active = (
            not headless
            and not restored_hib_urls
            and config.OPEN_MANAGER
            and ecommerce_ops.should_open_store_gate_by_id(profile_id)
        )
        open_workbench = store_gate_active or (
            not headless
            and not restored_hib_urls
            and config.OPEN_MANAGER
            and profile["startup_page"] == "default"
            and launch_settings["open_manager_on_launch"]
        )
        workbench_button_url = chromium.workbench_url(session_id)
        eff_dock_badge, eff_toolbar_label, eff_badge_color = derive_profile_badges(profile, window_seq)
        effective_chromium_ua = profile["chromium_user_agent"]
        if not profile["chromium_version"] and effective_chromium_ua:
            try:
                _, resolved_ver, _ = chromium.resolve_build("")
                effective_chromium_ua = chromium.sync_auto_kernel_user_agent(
                    effective_chromium_ua, resolved_ver
                )
            except Exception:  # noqa: BLE001 - defer resolution error to prepare_launch
                pass
        command, browser_version = chromium.prepare_launch(
            profile_dir,
            profile["local_fonts"],
            headless,
            chromium_version=profile["chromium_version"],
            chromium_user_agent=effective_chromium_ua,
            proxy_server=proxy_server,
            open_dashboard=config.OPEN_MANAGER and profile["startup_page"] == "dashboard",
            workbench_session=session_id if open_workbench else None,
            workbench_button_url=workbench_button_url,
            block_images=bool(profile["block_images"]),
            chromium_js_heap_mb=profile["chromium_js_heap_mb"],
            chromium_mute_audio=bool(profile["chromium_mute_audio"]),
            chromium_renderer_limit=profile["chromium_renderer_limit"],
            media_capture=profile["media_capture"],
            geolocation=profile["geolocation"],
            hardware_reporting=profile["hardware_reporting"],
            canvas_readback=profile["canvas_readback"],
            webgl_debug_info=profile["webgl_debug_info"],
            browser_language=effective_language,
            browser_window_size=profile["browser_window_size"],
            chromium_screen=profile["chromium_screen"],
            chromium_platform=profile["chromium_platform"],
            chromium_webgl=profile["chromium_webgl"],
            canvas_noise_seed=chromium.canvas_noise_seed(profile["id"]) if profile["chromium_canvas_noise"] else 0,
            client_rects_noise_seed=chromium.client_rects_noise_seed(profile["id"]),
            audio_noise_seed=chromium.audio_noise_seed(profile["id"]) if profile["chromium_audio_noise"] else 0,
            hardware_concurrency=profile["chromium_hardware_concurrency"],
            device_memory=profile["chromium_device_memory"],
            hardware_seed=chromium.hardware_seed(profile["id"]),
            geolocation_coords=geolocation_coords,
            webrtc_policy=webrtc_policy,
            webrtc_public_ip=webrtc_public_ip,
            restore_last_session=profile["startup_page"] == "restore",
            startup_urls=(
                ()
                if store_gate_active
                else (effective_custom_urls if (effective_custom_urls and not deferred_startup_urls) else ())
            ),
            extension_dirs=extensions.paths_for(planned_ext_ids, engine="chromium"),
            dock_badge=eff_dock_badge,
            profile_label=eff_toolbar_label,
            badge_color=eff_badge_color,
            port_scan_protection=bool(launch_settings["port_scan_protection"]),
            port_scan_allowlist=str(launch_settings["port_scan_allowlist"] or ""),
            widevine_cdm_mode=str(launch_settings["widevine_cdm_mode"] or "auto"),
            widevine_cdm_path=str(launch_settings["widevine_cdm_path"] or ""),
            quit_on_last_window_close=bool(launch_settings["quit_on_last_window_close"]),
            show_bookmark_bar=bool(profile_defaults.get_profile_defaults().get("show_bookmark_bar", True)),
        )
    except BlockingIOError as exc:
        _close_bridge(session_id)
        raise LaunchError("PROFILE_LOCKED", str(exc)) from exc
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        _close_bridge(session_id)
        raise LaunchError("CHROMIUM_UNAVAILABLE", f"无法启动 Moltskin Chromium：{exc}", 503) from exc

    if tok:
        try:
            team_sync.validate_launch_lease(profile_id, tok)
        except team_sync.TeamSyncError as exc:
            _close_bridge(session_id)
            raise LaunchError(exc.code, exc.message, exc.status) from exc

    # Serialize reservation and PID publication across API, batch, and scheduled launches.
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if backup_store.is_restore_in_progress():
            _close_bridge(session_id)
            raise LaunchError("BACKUP_RESTORE_IN_PROGRESS", "备份恢复正在进行，请等待完成后再启动环境", 409)
        current = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if current is None:
            _close_bridge(session_id)
            raise LaunchError("PROFILE_NOT_FOUND", "环境不存在", 404)
        if _active_session(conn, profile_id):
            _close_bridge(session_id)
            raise LaunchError("PROFILE_LOCKED", "该环境正在启动或运行")
        launch_fields = (
            "engine", "chromium_version", "local_fonts", "media_capture", "geolocation",
            "geolocation_latitude", "geolocation_longitude", "geolocation_accuracy", "webrtc_policy",
            "headless", "chromium_user_agent", "chromium_js_heap_mb", "chromium_mute_audio",
            "chromium_renderer_limit", "hardware_reporting", "canvas_readback", "webgl_debug_info",
            "proxy_id", "startup_page", "startup_urls", "block_images", "browser_language",
            "browser_timezone", "browser_window_size", "chromium_screen", "chromium_platform",
            "chromium_webgl", "chromium_canvas_noise", "chromium_audio_noise",
            "chromium_hardware_concurrency", "chromium_device_memory",
        )
        def _launch_field_changed(key: str) -> bool:
            if current[key] == profile[key]:
                return False
            # A background proxy check syncing an auto-following profile's locale/timezone
            # to the same resolved IP locale must not falsely abort launch with PROFILE_CHANGED.
            if (
                key in ("browser_language", "browser_timezone")
                and locale_auto_flag
                and bool(current["locale_auto"] if "locale_auto" in current.keys() else 1)
                and resolved_auto_locale is not None
                and current[key] in ("", resolved_auto_locale[0 if key == "browser_language" else 1])
            ):
                return False
            return True

        if any(_launch_field_changed(k) for k in launch_fields):
            _close_bridge(session_id)
            raise LaunchError("PROFILE_CHANGED", "环境设置已更新，请重新启动")
        if proxy:
            endpoint = conn.execute("SELECT * FROM proxies WHERE id=?", (current["proxy_id"],)).fetchone()
            if (
                not endpoint
                or any(endpoint[k] != proxy[k] for k in ("host", "port", "protocol", "username"))
                or endpoint["password"] != proxy.get("_raw_password")
                or endpoint["status"] in ("failed", "mismatch")
            ):
                _close_bridge(session_id)
                raise LaunchError("PROFILE_CHANGED", "指定代理已更新，请重新启动")
        if _chromium_directory(current) != profile_dir:
            _close_bridge(session_id)
            raise LaunchError("INVALID_PROFILE_DIRECTORY", "环境目录已变更，请检查数据目录。")
        if _enabled_extension_ids(conn, profile_id) != planned_ext_ids:
            _close_bridge(session_id)
            raise LaunchError("PROFILE_CHANGED", "环境扩展设置已更新，请重新启动")

        try:
            ecommerce_ops.check_pre_launch_store_guard(conn, current, proxy)
            ai_web_ops.check_pre_launch_ai_guard(conn, current, proxy)
        except LaunchError:
            _close_bridge(session_id)
            raise

        try:
            chromium.check_profile_version(profile_dir, browser_version, current["browser_version"])
        except (ValueError, OSError) as exc:
            _close_bridge(session_id)
            raise LaunchError("CHROMIUM_PROFILE_VERSION", str(exc), 409) from exc

        active_count = conn.execute(
            "SELECT COUNT(*) AS n FROM sessions WHERE state IN ('starting','running','stopping')"
        ).fetchone()["n"]
        limits = db.get_settings({"max_concurrent": 10, "daily_open_limit": 20000}, conn=conn)
        max_concurrent = int(limits["max_concurrent"])
        if active_count >= max_concurrent:
            _close_bridge(session_id)
            raise LaunchError(
                "MAX_CONCURRENCY",
                f"已达到并发上限（{max_concurrent}），请先关闭其他环境",
                429,
            )

        daily_limit = int(limits["daily_open_limit"])
        if daily_limit > 0:
            opened_today = db.count_launches_since(conn, db.today_start_utc())
            if opened_today >= daily_limit:
                _close_bridge(session_id)
                raise LaunchError(
                    "DAILY_LIMIT",
                    f"今日打开次数已达上限（{daily_limit}），可在设置中调整",
                    429,
                )

        conn.execute(
            "INSERT INTO sessions(id, profile_id, state, started_at, browser_version) VALUES (?, ?, 'starting', ?, ?)",
            (session_id, profile_id, db.now(), browser_version),
        )
        conn.execute(
            "INSERT INTO session_runtime(session_id, owner_pid, lease_hash, bridge_port, proxy_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_id, os.getpid(), team_sync.session_lease_hash(session_id, pending.token),
             bridge.port if bridge else 0, _proxy_hash(endpoint) if bridge else ""),
        )
        conn.execute(
            "UPDATE profiles SET status='running', last_session_id=?, last_opened_at=?, "
            "open_count=COALESCE(open_count, 0) + 1, updated_at=? WHERE id=?",
            (session_id, db.now(), db.now(), profile_id),
        )
        try:
            profile_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            (profile_dir / "DevToolsActivePort").unlink(missing_ok=True)
            if current["startup_page"] != "restore":
                _clear_crash_exit_type(profile_dir)
            bm_rows = conn.execute(
                "SELECT id, title, url, folder FROM bookmarks "
                "WHERE group_id IS NULL OR group_id=? ORDER BY sort_order, created_at",
                (current["group_id"],),
            ).fetchall()
            if bm_rows:
                bookmarks_warmup.sync_bookmarks_to_chromium_profile(
                    profile_dir, [dict(r) for r in bm_rows]
                )
            with log_path.open("w", encoding="utf-8") as log_handle:
                preview = {
                    key: current[key]
                    for key in ("preview_platform", "preview_platform_version", "preview_architecture")
                }
                if any(preview.values()):
                    print(json.dumps({"saved_local_compatibility_preview": preview}), file=log_handle, flush=True)
                proc = subprocess.Popen(
                    command,
                    cwd=config.ROOT,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    env=process_env,
                    **host_platform.process_start_kwargs(),
                )
                pending.child = (session_id, proc)
                if bridge is not None:
                    bridge.bind_browser(proc.pid)
        except (OSError, ProxyBridgeError) as exc:
            _close_bridge(session_id)
            raise LaunchError("LAUNCH_FAILED", f"无法启动浏览器进程：{exc}", 500) from exc
        conn.execute("UPDATE sessions SET pid=? WHERE id=?", (proc.pid, session_id))

    timeout = float(db.get_setting("launch_timeout_sec", 30))
    deadline = time.time() + timeout
    state = None
    while time.time() < deadline:
        if chromium.owns_lock(profile_dir, proc.pid):
            state = "running"
        if state == "running" or proc.poll() is not None:
            break
        time.sleep(0.1)

    if proc.poll() is not None:
        pending.child = None
        message = f"浏览器在启动完成前退出（{proc.returncode}）"
        with db.session() as conn:
            row = conn.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row and row["state"] in ("stopping", "stopped", "killed"):
            _finish_session(session_id, profile_id, "stopped")
            raise LaunchError("LAUNCH_CANCELLED", "启动已取消")
        _finish_session(session_id, profile_id, "failed", "LAUNCH_FAILED", message)
        raise LaunchError("LAUNCH_FAILED", message, 500)

    if state != "running":
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        pending.child = None
        _finish_session(session_id, profile_id, "failed", "LAUNCH_TIMEOUT", "启动超时")
        raise LaunchError("LAUNCH_TIMEOUT", f"启动超时（{timeout} 秒）", 504)

    with db.session() as conn:
        started = conn.execute(
            "UPDATE sessions SET state='running', browser_version=? WHERE id=? AND state='starting'",
            (browser_version, session_id),
        ).rowcount
        if started and restoring_saved_tabs:
            conn.execute(
                "UPDATE profiles SET browser_version=? WHERE id=? AND last_session_id=?",
                (browser_version, profile_id, session_id),
            )
        elif started:
            conn.execute(
                "UPDATE profiles SET browser_version=?, hibernated_at=NULL, hibernated_tabs='[]' WHERE id=? AND last_session_id=?",
                (browser_version, profile_id, session_id),
            )
        if started and resolved_auto_locale is not None and (
            resolved_auto_locale[0] != (profile["browser_language"] or "")
            or resolved_auto_locale[1] != (profile["browser_timezone"] or "")
        ):
            conn.execute(
                "UPDATE profiles SET browser_language=?, browser_timezone=? WHERE id=? AND locale_auto=1",
                (resolved_auto_locale[0], resolved_auto_locale[1], profile_id),
            )
    memory_governor.touch_activity(profile_id)

    native_quit_active = (
        not headless
        and "--moltskin-quit-on-last-window-close" in command
    )
    if headless or native_quit_active:
        with _window_watch_lock:
            if headless:
                _headless_sessions.add(session_id)
            if native_quit_active:
                _native_quit_sessions.add(session_id)
    Thread(target=_monitor, args=(session_id, profile_id, proc, None), daemon=True).start()
    # The monitor now owns final sync and lease release, even if a concurrent
    # stop() won the transition out of "starting" or subsequent UI work fails.
    pending.token = None
    pending.child = None

    if not started:
        raise LaunchError("LAUNCH_CANCELLED", "启动已取消")

    if background and not headless:
        def _keep_background_silent(pid_to_keep: int, browser_pid: int, pdir: Path) -> None:
            if sys.platform == "darwin":
                # On macOS, Dock-minimizing suspends ui::Compositor and forces immediate un-minimize
                # ping-pong whenever live view or screenshots run. Instead, hide via AppKit
                # (NSRunningApplication.hide) so the window stays normal-compositing for 60fps
                # live view & screenshots with zero desktop flash or focus stealing.
                hidden_ticks = 0
                for delay in (0.06, 0.16, 0.28, 0.45):
                    time.sleep(delay)
                    if not os.environ.get("PYTEST_CURRENT_TEST"):
                        if hide_pid_fast(browser_pid):
                            hidden_ticks += 1
                    if pid_to_keep > 0:
                        activate_pid_fast(pid_to_keep)
                    if hidden_ticks >= 2:
                        break
                return
            if pid_to_keep > 0:
                restore_frontmost_pid(pid_to_keep, 0.15)
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                try:
                    cdp.minimize_browser_window(pdir)
                except Exception:  # noqa: BLE001
                    pass
            if pid_to_keep > 0:
                restore_frontmost_pid(pid_to_keep, 0.35)
                restore_frontmost_pid(pid_to_keep, 0.70)

        Thread(target=_keep_background_silent, args=(front_pid, proc.pid, profile_dir), daemon=True).start()
    elif not headless and not os.environ.get("PYTEST_CURRENT_TEST"):
        def _bring_to_foreground(pdir: Path, pid: int) -> None:
            from . import window_manager as _wm

            for delay in (0.18, 0.55):
                time.sleep(delay)
                try:
                    if not _wm.bring_profile_to_front(pdir) and pid > 0:
                        restore_frontmost_pid(pid, 0.0)
                except Exception:  # noqa: BLE001
                    pass

        Thread(target=_bring_to_foreground, args=(profile_dir, proc.pid), daemon=True).start()

    cookie_warnings: list[str] = []
    failed_cookie_count = 0
    if pending_session_cookies or deferred_startup_urls:
        try:
            inject_res = cdp.apply_session_cookies_and_open(
                profile_dir,
                pending_session_cookies,
                deferred_startup_urls,
                timeout=15.0,
            )
            if pending_session_cookies:
                applied_cnt, failed_entries = cookie_store.confirm_pending_result(
                    profile_dir, pending_session_cookies, inject_res
                )
                if failed_entries:
                    failed_cookie_count = len(failed_entries)
                    samples = [
                        f"{e['cookie'].get('domain', '')}/{e['cookie'].get('name', '')}: {str(e.get('reason', ''))[:120]}"
                        for e in failed_entries[:5]
                    ]
                    cookie_warnings.append(
                        f"有 {failed_cookie_count} 条导入的 Cookie 注入失败（已成功 {applied_cnt} 条），已保留在待注入队列中防止丢失"
                    )
                    db.log(
                        "profile.cookie_inject_partial",
                        profile_id,
                        {
                            "session_id": session_id,
                            "applied": applied_cnt,
                            "failed": failed_cookie_count,
                            "samples": samples,
                        },
                        actor=actor,
                    )
            if restoring_saved_tabs:
                with db.session() as conn:
                    conn.execute(
                        "UPDATE profiles SET hibernated_at=NULL, hibernated_tabs='[]' WHERE id=? AND last_session_id=?",
                        (profile_id, session_id),
                    )
        except Exception as exc:  # noqa: BLE001 - fake test binaries without CDP still start cleanly
            if pending_session_cookies:
                cookie_store.record_pending_cookie_errors(
                    profile_dir,
                    [{"cookie": c, "reason": str(exc)[:160]} for c in pending_session_cookies],
                )
                failed_cookie_count = len(pending_session_cookies)
                cookie_warnings.append(
                    f"Cookie 注入失败（{failed_cookie_count} 条待注入 Cookie 已保留，关窗不会覆盖原快照）：{str(exc)[:160]}"
                )
                db.log(
                    "profile.cookie_inject_failed",
                    profile_id,
                    {
                        "session_id": session_id,
                        "pending": failed_cookie_count,
                        "error": str(exc)[:240],
                    },
                    actor=actor,
                )

    Thread(
        target=observation.capture_chromium,
        args=(profile_dir, dict(profile), session_id),
        kwargs={"headless": headless, "timeout": 3.0},
        daemon=True,
    ).start()

    if not os.environ.get("PYTEST_CURRENT_TEST"):
        Thread(
            target=_auto_autofill_watcher,
            args=(profile_id, profile_dir, proc),
            daemon=True,
        ).start()

    db.log("profile.launch", profile_id, {"session_id": session_id}, actor=actor)
    payload: dict[str, Any] = {
        "session_id": session_id,
        "profile_id": profile_id,
        "state": "running",
        "browser_version": browser_version,
    }
    if cookie_warnings:
        payload["cookie_warnings"] = cookie_warnings
        payload["failed_cookie_count"] = failed_cookie_count
    return payload


def stop_profile(profile_id: str, actor: str = "local") -> dict:
    """按环境关闭：找到该环境当前活跃的会话再停。"""
    with db.session() as conn:
        row = conn.execute(
            "SELECT id FROM sessions WHERE profile_id=? AND state IN ('starting','running','stopping') "
            "ORDER BY started_at DESC LIMIT 1",
            (profile_id,),
        ).fetchone()
    if row is None:
        raise LaunchError("NOT_RUNNING", "该环境未在运行", 409)
    return stop(row["id"], actor=actor)


def _save_portable_snapshot(
    profile_dir: Path,
    *,
    retry: bool,
    cdp_deadline: float | None = None,
    endpoint_timeout: float | None = None,
    cdp_state: dict[str, bool] | None = None,
) -> bool:
    # Never overwrite the portable snapshot or drop pending cookies while an earlier
    # launch's cookie injection failed or only partially succeeded (Issue #32).
    if cookie_store.has_pending_session_cookies(profile_dir):
        return False
    is_real_export = cdp.export_live_cookies is _REAL_EXPORT_LIVE_COOKIES
    last_cdp_code = ""
    # Hibernation gets a second chance on failure, never two successful writes.
    for _ in range(2 if retry else 1):
        if is_real_export and cdp_deadline is not None and time.monotonic() >= cdp_deadline:
            last_cdp_code = last_cdp_code or "CDP_TIMEOUT"
            break
        try:
            if is_real_export:
                attempt_timeout = 5.0 if cdp_deadline is None else max(0.2, min(5.0, cdp_deadline - time.monotonic()))
                ep_t = None if endpoint_timeout is None else min(attempt_timeout, endpoint_timeout)
                live = cdp.export_live_cookies(profile_dir, timeout=attempt_timeout, endpoint_timeout=ep_t)
            else:
                live = cdp.export_live_cookies(profile_dir)
            persistent = [item for item in live if item["expires"] != -1]
            # A pending import could arrive during the CDP round trip.
            with cookie_store.pending_lock(profile_dir):
                if cookie_store.has_pending_session_cookies(profile_dir):
                    return False
                cookie_store.save_portable_chromium_cookies(profile_dir, persistent)
            return True
        except cdp.CDPError as exc:
            last_cdp_code = exc.code
            if exc.code == "CDP_UNAVAILABLE":
                break
            continue
        except Exception:  # noqa: BLE001 - shutdown must still work when CDP is gone
            continue
    if cdp_state is not None and last_cdp_code in ("CDP_UNAVAILABLE", "CDP_CONNECT_FAILED"):
        cdp_state["available"] = False
    return False


def stop(session_id: str, actor: str = "local", *, retry_snapshot: bool = False) -> dict:
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        session = conn.execute(
            SESSION_QUERY + "WHERE s.id=?", (session_id,),
        ).fetchone()
        if session is None:
            raise LaunchError("SESSION_NOT_FOUND", "会话不存在", 404)
        if session["state"] not in ACTIVE_STATES:
            return {"session_id": session_id, "state": session["state"]}
        was_starting = session["state"] == "starting"
        pid = session["pid"]
        alive = _session_alive(session)
        if alive:
            if not chromium.owns_lock(Path(session["user_data_dir"]), pid):
                if session["state"] == "starting":
                    raise LaunchError("PROFILE_STARTING", "浏览器正在初始化，请稍后再关闭")
                if session["state"] == "stopping":
                    return {"session_id": session_id, "state": "stopping"}
                raise LaunchError("PROCESS_CHANGED", "进程与当前环境不匹配，未发送关闭信号")
            conn.execute("UPDATE sessions SET state='stopping' WHERE id=?", (session_id,))
            conn.execute("UPDATE session_runtime SET snapshot_pending=1 WHERE session_id=?", (session_id,))

    forced = False
    if not alive:
        _recover_exit(session, "PROCESS_GONE", "进程已退出")
    elif _session_alive(session):
        profile_dir = Path(session["user_data_dir"])
        cdp_deadline = time.monotonic() + (6.0 if retry_snapshot else 3.5)
        ep_timeout = 2.0 if was_starting else 0.25
        cdp_state = {"available": True}
        if _save_portable_snapshot(
            profile_dir,
            retry=retry_snapshot,
            cdp_deadline=cdp_deadline,
            endpoint_timeout=ep_timeout,
            cdp_state=cdp_state,
        ):
            with db.session() as conn:
                conn.execute("UPDATE session_runtime SET snapshot_pending=0 WHERE session_id=?", (session_id,))
        elif cookie_store.has_pending_session_cookies(profile_dir):
            db.log(
                "profile.cookie_snapshot_skipped",
                session["profile_id"],
                {"session_id": session_id, "reason": "pending_cookies_present"},
                actor=actor,
            )
        # CDP Browser.close is graceful on every platform and is the only
        # graceful option for headless profiles, which have no window to close.
        cdp_closed = False
        if cdp_state["available"]:
            if cdp.close_browser is _REAL_CLOSE_BROWSER:
                close_timeout = max(0.25, min(2.0, cdp_deadline - time.monotonic()))
                cdp_closed = bool(
                    cdp.close_browser(profile_dir, timeout=close_timeout, endpoint_timeout=min(close_timeout, ep_timeout))
                )
            else:
                cdp_closed = bool(cdp.close_browser(profile_dir))
        if cdp_closed:
            graceful_deadline = time.monotonic() + 2.0
            while _session_alive(session) and time.monotonic() < graceful_deadline:
                time.sleep(0.1)
        if _session_alive(session):
            host_platform.send_stop(pid, "chromium")
        timeout = float(db.get_setting("stop_timeout_sec", 8))
        deadline = time.monotonic() + timeout
        while _session_alive(session) and time.monotonic() < deadline:
            time.sleep(0.1)
        if _session_alive(session) and chromium.owns_lock(profile_dir, pid):
            host_platform.send_kill(pid)
            forced = True

    if alive and not _session_alive(session):
        _finish_session(session_id, session["profile_id"], "killed" if forced else "stopped")
    db.log("session.stop", session["profile_id"], {"session_id": session_id}, actor=actor)
    with db.session() as conn:
        result = conn.execute("SELECT state FROM sessions WHERE id=?", (session_id,)).fetchone()
    return {"session_id": session_id, "state": result["state"] if result else "stopped"}


def stop_all_active(actor: str = "shutdown") -> dict:
    """Gracefully stop all running browser environments and checkpoint SQLite."""
    with db.session() as conn:
        rows = conn.execute(
            "SELECT id, profile_id FROM sessions WHERE state IN ('starting', 'running', 'stopping') ORDER BY started_at DESC"
        ).fetchall()
    stopped_ids: list[str] = []
    errors: list[dict[str, str]] = []
    for row in rows:
        sid = row["id"]
        try:
            stop(sid, actor=actor)
            stopped_ids.append(sid)
        except Exception as exc:  # noqa: BLE001
            errors.append({"session_id": sid, "error": str(exc)})
    try:
        from . import team_sync
        team_sync.release_all_my_locks()
    except Exception:  # noqa: BLE001
        pass
    try:
        with db.session() as conn:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except Exception:  # noqa: BLE001
        pass
    return {"stopped_count": len(stopped_ids), "stopped_sessions": stopped_ids, "errors": errors}


def status(profile_id: str) -> dict:
    with db.session() as conn:
        profile = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if profile is None:
            raise LaunchError("PROFILE_NOT_FOUND", "环境不存在", 404)
        session = _active_session(conn, profile_id)
        if session and not _session_alive(session):
            _recover_exit(session, "PROCESS_GONE", "进程已退出")
            profile = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
            session = None
    return {
        "profile_id": profile_id,
        "status": profile["status"],
        "session_id": session["id"] if session else None,
        "pid": session["pid"] if session else None,
        "browser_version": session["browser_version"] if session else None,
        "state": session["state"] if session else None,
    }


def cleanup_browser_orphans() -> int:
    """Stop orphaned Moltskin Chromium main processes whose profile has no active session."""
    try:
        processes = host_platform.process_list()
    except OSError:
        return 0

    root_prefix = str(config.PROFILES_DIR.resolve())
    re_flags = re.IGNORECASE if host_platform.family == "windows" else 0
    owned_profile = re.compile(
        r'(?:^| )"?--user-data-dir="?(?P<dir>' + re.escape(root_prefix) + r'[\\/][^\\/\s"]+)"? '
        r"--no-first-run --no-default-browser-check(?: |$)",
        re_flags,
    )
    cleaned = 0
    for pid, command_line in processes:
        if " --type=" in command_line:
            continue
        match = owned_profile.search(command_line)
        if not match:
            continue
        profile_dir = Path(match.group("dir"))
        profile_id = profile_dir.name
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            profile = conn.execute("SELECT id, user_data_dir FROM profiles WHERE id=?", (profile_id,)).fetchone()
            if not profile or _active_session(conn, profile["id"]):
                continue
            try:
                if not chromium.owns_lock(profile_dir, pid):
                    continue
                current = host_platform.process_command(pid)
                if current != command_line:
                    continue
                host_platform.send_stop(pid, "chromium")
                cleaned += 1
            except (OSError, NotImplementedError):
                continue
    return cleaned


def _reap_missing(code: str, message: str, profile_ids: list[str] | None = None) -> int:
    query = SESSION_QUERY + "WHERE s.state IN ('starting','running','stopping')"
    params = ()
    if profile_ids is not None:
        if not profile_ids:
            return 0
        query += " AND s.profile_id IN (SELECT value FROM json_each(?))"
        params = (json.dumps(profile_ids),)
    with db.session() as conn:
        rows = conn.execute(query, params).fetchall()
    cleaned = 0
    for row in rows:
        if not _session_alive(row):
            _recover_exit(row, code, message)
            cleaned += 1
    return cleaned


def check_closed_macos_windows(*, force_platform: bool = False) -> list[str]:
    """Auto-quit macOS windowed Chromium sessions whose last window was closed via red X.

    On macOS, clicking the red close button (or closing the last tab via Cmd+W) destroys
    every page target while leaving the Chromium process idle in the Dock. We probe
    ``Target.getTargets`` (zero ``Runtime.enable``, zero page attachment) and require
    sustained zero-page readings (2 consecutive ticks after seeing a page, or 4 ticks
    otherwise) before gracefully calling ``stop()`` to flush cookies and release locks.
    """
    if not force_platform and sys.platform != "darwin":
        return []
    if config.FORCE_HEADLESS or not bool(db.get_setting("quit_on_last_window_close", True)):
        with _window_watch_lock:
            _window_watch_state.clear()
        return []

    with db.session() as conn:
        rows = conn.execute(
            "SELECT s.id, s.profile_id, s.pid, p.engine, p.user_data_dir, p.headless "
            "FROM sessions s JOIN profiles p ON p.id=s.profile_id "
            "WHERE s.state='running' AND p.engine='chromium' AND COALESCE(p.headless, 0)=0"
        ).fetchall()

    active_ids = {row["id"] for row in rows}
    with _window_watch_lock:
        for stale_sid in list(_window_watch_state):
            if stale_sid not in active_ids:
                _window_watch_state.pop(stale_sid, None)
        for stale_sid in list(_native_quit_sessions):
            if stale_sid not in active_ids:
                _native_quit_sessions.discard(stale_sid)
        headless_snapshot = set(_headless_sessions)
        native_quit_snapshot = set(_native_quit_sessions)

    if not rows:
        return []

    to_close: list[str] = []
    exited_profile_ids: list[str] = []
    for row in rows:
        sid = row["id"]
        if sid in headless_snapshot or bool(row["headless"]):
            continue
        try:
            alive = _session_alive(row)
        except LaunchError:
            continue
        if not alive:
            if sid in native_quit_snapshot:
                exited_profile_ids.append(str(row["profile_id"]))
            continue
        # Kernels launched with `--moltskin-quit-on-last-window-close` (Patch 0002) exit
        # natively on last window close; skip serial CDP polling on every 1.2s tick (Issue #80).
        if sid in native_quit_snapshot:
            continue
        page_count = cdp.count_open_pages(Path(row["user_data_dir"]), timeout=1.2)
        if page_count is None:
            continue
        with _window_watch_lock:
            entry = _window_watch_state.setdefault(sid, {"saw_page": False, "zero_streak": 0})
            if page_count > 0:
                entry["saw_page"] = True
                entry["zero_streak"] = 0
            else:
                entry["zero_streak"] += 1
                threshold = 2 if entry["saw_page"] else 4
                if entry["zero_streak"] >= threshold:
                    _window_watch_state.pop(sid, None)
                    to_close.append(sid)

    if exited_profile_ids:
        try:
            reap_stale(profile_ids=exited_profile_ids)
        except Exception:  # noqa: BLE001 - best-effort quick reap
            pass

    closed_ids: list[str] = []
    for sid in to_close:
        try:
            stop(sid, actor="window-close")
            closed_ids.append(sid)
        except Exception:  # noqa: BLE001 - best-effort auto-quit must never crash watcher
            pass
    return closed_ids


def reap_stale(*, profile_ids: list[str] | None = None) -> int:
    """Check only the requested windows on targeted reads. Lifecycle sweeps still check all."""
    return _reap_missing("PROCESS_GONE", "进程已退出", profile_ids)


def _resume_session(row) -> None:
    """Recover only this desktop's original lease and original loopback endpoint."""
    from . import task_state, team_sync

    sid, profile_id = row["id"], row["profile_id"]
    if row["owner_pid"] and task_state.is_moltskin_owner_alive(row["owner_pid"]):
        return
    message = "无法确认原窗口的管理权，已暂停自动推送。请检查团队占用状态并重新打开窗口。"
    try:
        if not chromium.owns_lock(Path(row["user_data_dir"]), row["pid"]):
            raise LaunchError("PROCESS_CHANGED", message)
        if row["lease_hash"]:
            team_sync.resume_session_lease(profile_id, sid, row["lease_hash"])
        else:
            cfg = team_sync.get_public_config()
            if cfg["enabled"] and cfg["auto_lock_pull"]:
                raise LaunchError("TEAM_LEASE_LOST", message)
        port = row["bridge_port"]
        if port:
            message = "原代理桥无法恢复，已暂停自动推送。请关闭后重新打开窗口。"
            command = host_platform.process_command(row["pid"]) or ""
            if not 1024 <= port <= 65535 or f"--proxy-server=http://127.0.0.1:{port}" not in command.split():
                raise LaunchError("PROXY_CHANGED", message)
            with db.session() as conn:
                proxy = conn.execute(
                    "SELECT px.* FROM proxies px JOIN profiles p ON p.proxy_id=px.id "
                    "WHERE p.id=? AND p.last_session_id=?", (profile_id, sid),
                ).fetchone()
            if not proxy or _proxy_hash(proxy) != row["proxy_hash"] or proxy["status"] in ("failed", "mismatch"):
                raise LaunchError("PROXY_CHANGED", message)
            upstream = dict(proxy)
            upstream["password"] = decrypt(proxy["password"])
            resume_relay_mode = proxy_settings.normalize_relay_mode(
                db.get_setting("proxy_relay_mode", "auto"), default="auto"
            )
            bridge = ProxyBridge(upstream, bind_port=port, relay_mode=resume_relay_mode)
            bridge.bind_browser(row["pid"])
            _active_bridges[sid] = bridge.start()
        with db.session() as conn:
            conn.execute("UPDATE session_runtime SET owner_pid=? WHERE session_id=?", (os.getpid(), sid))
        db.log("session.resumed", profile_id, {"session_id": sid, "bridge": bool(port), "lease": bool(row["lease_hash"])})
    except Exception:  # One unavailable endpoint must not prevent panel startup.
        with db.session() as conn:
            conn.execute(
                "UPDATE sessions SET error_code='RECOVERY_UNCONFIRMED', error_message=? "
                "WHERE id=? AND state IN ('starting','running','stopping')", (message, sid),
            )
        team_sync._record_sync_error(profile_id, message, needs_review=True)
        db.log("session.recovery_failed", profile_id, {"session_id": sid, "message": message})


def cleanup_orphans() -> int:
    """Reconcile a previous supervisor's sessions before accepting launches."""
    cleaned = _reap_missing("ORPHAN", "服务重启时发现进程已不存在")
    with db.session() as conn:
        rows = conn.execute(
            "SELECT s.id,s.pid,s.profile_id,p.user_data_dir,r.owner_pid,r.lease_hash,r.proxy_hash,r.bridge_port "
            "FROM sessions s JOIN profiles p ON p.id=s.profile_id AND p.last_session_id=s.id "
            "LEFT JOIN session_runtime r ON r.session_id=s.id "
            "WHERE s.state IN ('starting','running','stopping') AND p.status='running'"
        ).fetchall()
    for row in rows:
        _resume_session(row)
    return cleaned
