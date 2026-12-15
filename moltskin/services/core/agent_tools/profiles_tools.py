"""Profile lifecycle, multi-window batch orchestration, proxy assignment, and window memory tools."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any
import uuid

from moltskin.input_mode import parse_request_input_mode

from .. import (
    bookmarks_warmup,
    cdp,
    config,
    db,
    geoip,
    launcher,
    live_view,
    proxy_checker,
    proxy_parser,
    social_accounts,
    window_manager,
)
from ..agent_memory import (
    _ordered_profiles_with_seq,
    _profile_brief,
    _strip_dir,
    get_window_memory,
    infer_platforms_from_signals,
    normalize_platform_alias,
    probe_running_tabs_for_rows,
    upsert_window_memory,
)
from ..agent_providers import AgentError
from ..agent_tools_schema import _MAX_SNAPSHOT_WINDOWS
from ..secret_store import decrypt, encrypt
from .common import (
    _capture_preview_jpeg,
    _extract_target_profile_ids,
    _hook,
    _running_profile_dir,
    _validate_agent_navigation_url,
)

def _enrich_profiles_with_live_context(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    live_tabs = probe_running_tabs_for_rows(items)
    enriched: list[dict[str, Any]] = []
    for item in items:
        pid = item["id"]
        tabs = live_tabs.get(pid) or []
        inferred = infer_platforms_from_signals(
            social_platforms=item.get("social_platforms") or [],
            urls=[*(item.get("startup_urls") or []), *(t.get("url", "") for t in tabs)],
            texts=[item.get("name") or "", item.get("remark") or "", *(t.get("title", "") for t in tabs)],
        )
        enriched.append(
            {
                **item,
                "open_tabs": tabs,
                "inferred_platforms": inferred,
            }
        )
    return enriched


def _profile_matches_platform(item: dict[str, Any], norm_plat: str) -> bool:
    if not norm_plat:
        return True
    if norm_plat in (item.get("social_platforms") or []) or item.get("social_platform", "").lower() == norm_plat:
        return True
    if norm_plat in (item.get("inferred_platforms") or []):
        return True
    return False


def _profile_matches_query(item: dict[str, Any], q: str, q_plat: str) -> bool:
    if not q:
        return True
    if (
        q in item["name"].lower()
        or q in item["account_username"].lower()
        or q in item["social_platform"].lower()
        or q in item["remark"].lower()
        or q in item["group"].lower()
    ):
        return True
    if any(q in str(u).lower() for u in (item.get("startup_urls") or [])):
        return True
    for tab in item.get("open_tabs") or []:
        if q in str(tab.get("url") or "").lower() or q in str(tab.get("title") or "").lower():
            return True
    if q_plat and _profile_matches_platform(item, q_plat):
        return True
    return False


def _tool_list_profiles(args: dict[str, Any]) -> dict[str, Any]:
    items = _enrich_profiles_with_live_context(_ordered_profiles_with_seq())
    q = str(args.get("query") or "").strip().lower()
    raw_plat = str(args.get("platform") or "").strip().lower()
    plat = normalize_platform_alias(raw_plat) if raw_plat else ""
    q_plat = normalize_platform_alias(q) if q else ""
    if plat:
        items = [x for x in items if _profile_matches_platform(x, plat)]
    if q:
        items = [x for x in items if _profile_matches_query(x, q, q_plat)]
    # Surface currently running windows first so the Agent reuses live sessions instead of opening duplicates.
    items.sort(key=lambda x: (0 if x["status"] == "running" else 1, x["seq"]))
    public_items = [_strip_dir(x) for x in items[:40]]
    running_count = sum(1 for x in public_items if x and x.get("status") == "running")
    summary = (
        f"找到 {len(public_items)} 个匹配窗口（其中 {running_count} 个正在运行）"
        if running_count
        else f"找到 {len(public_items)} 个匹配窗口"
    )
    return {
        "result": {"total": len(public_items), "running_count": running_count, "profiles": public_items},
        "summary": summary,
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_load_skill(args: dict[str, Any]) -> dict[str, Any]:
    from .. import agent_skills

    data = agent_skills.render_for_tool(str(args.get("name") or ""))
    return {
        "result": data,
        "summary": f"已加载技能「{data.get('title')}」" if data.get("found") else "未找到该技能",
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_create_profile(args: dict[str, Any]) -> dict[str, Any]:
    from .. import main as _main
    from .. import scraper_ops

    base_name = str(args.get("name") or "AI 采集窗口").strip()[:80] or "AI 采集窗口"
    mod = str(args.get("module") or "scraper").strip().lower()
    if mod not in db.PROFILE_MODULES:
        mod = "scraper"
    startup_url = str(args.get("startup_url") or "").strip()
    allow_collect = bool(args.get("allow_collect", True))
    force_new = bool(args.get("force_new", False))

    if not force_new:
        target_platforms = infer_platforms_from_signals(
            urls=[startup_url] if startup_url else [],
            texts=[base_name],
        )
        if target_platforms:
            running_items = [x for x in _ordered_profiles_with_seq() if x["status"] == "running"]
            if running_items:
                enriched_running = _enrich_profiles_with_live_context(running_items)
                matches = [
                    _strip_dir(x)
                    for x in enriched_running
                    if any(_profile_matches_platform(x, tp) for tp in target_platforms)
                ]
                matches = [m for m in matches if m]
                if matches:
                    first = matches[0]
                    return {
                        "result": {
                            "ok": False,
                            "reused_existing": True,
                            "reason": "EXISTING_RUNNING_PLATFORM_WINDOW",
                            "message": (
                                f"检测到已有正在运行的同平台窗口 #{first['seq']}「{first['name']}」(`{first['id']}`)，"
                                "请直接复用该运行中窗口而不要重复新建；如用户明确要求再开一个全新窗口，请传 force_new=true。"
                            ),
                            "recommended_profile_id": first["id"],
                            "existing_profiles": matches[:5],
                        },
                        "summary": f"检测到运行中的同平台窗口 #{first['seq']}「{first['name']}」，已提示直接复用",
                        "profile": first,
                        "preview_image": None,
                        "window_frames": [],
                        "card": None,
                    }

    # Auto-deduplicate name if it already exists
    with db.session() as conn:
        existing = {str(r["name"]).strip() for r in conn.execute("SELECT name FROM profiles").fetchall()}
    final_name = base_name
    idx = 2
    while final_name in existing:
        final_name = f"{base_name}-{idx}"
        idx += 1

    new_req = _main.NewProfile(
        name=final_name,
        engine="chromium",
        module=mod,
        chromium_canvas_noise=True,
        chromium_audio_noise=True,
        startup_page="custom" if startup_url else "blank",
        startup_urls=[startup_url] if startup_url else [],
        remark="由 AI 助手自动生成的独立指纹窗口",
    )
    created = _main.create_profile(new_req)["data"]
    if mod == "scraper" and allow_collect:
        try:
            scraper_ops.set_collect_window({"profile_id": created["id"], "policy": "allow"})
        except Exception:  # noqa: BLE001
            pass
    brief = _strip_dir(_hook("_profile_brief", _profile_brief)(created["id"]))
    return {
        "result": {"ok": True, "profile": brief},
        "summary": f"已创建新窗口：#{brief['seq']} {brief['name']}（{mod}）" if brief else f"已创建新窗口：{final_name}",
        "profile": brief,
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_read_window_memory(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args["profile_id"])
    mem = get_window_memory(pid)
    sop_tag = "已存 SOP" if mem.get("sop_playbook") else "无 SOP"
    return {
        "result": mem,
        "summary": f"已读取记忆（人设 {'已设' if mem['persona'] else '空'} · {sop_tag} · {len(mem['facts'])} 条规则 · {len(mem['recent'])} 条轨迹）",
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_save_window_memory(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args["profile_id"])
    persona_arg = args.get("persona")
    sop_arg = args.get("sop_playbook")
    mem = _hook("upsert_window_memory", upsert_window_memory)(
        pid,
        persona=str(persona_arg) if persona_arg is not None and str(persona_arg).strip() else None,
        sop_playbook=str(sop_arg) if sop_arg is not None and str(sop_arg).strip() else None,
        fact_key=str(args.get("key") or ""),
        fact_value=str(args.get("value") or ""),
    )
    return {
        "result": mem,
        "summary": "已持久化保存至该窗口独立记忆库",
        "preview_image": None,
        "window_frames": [],
        "card": {
            "card_type": "memory_saved",
            "profile": mem["profile"],
            "persona": mem["persona"],
            "sop_playbook": mem["sop_playbook"],
            "facts": mem["facts"],
        },
    }



def _tool_launch_profile(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args["profile_id"])
    prof = _hook("_profile_brief", _profile_brief)(pid)
    if not prof:
        raise AgentError(f"未找到环境：{pid}")
    was_running = prof["status"] == "running"
    if not was_running:
        launcher.launch(pid, background=True)
    if not prof["headless"]:
        launcher.activate_panel_window_fast()
    prof_now = _strip_dir(_hook("_profile_brief", _profile_brief)(pid)) or _strip_dir(prof)
    snap = _hook("_capture_preview_jpeg", _capture_preview_jpeg)(pid)
    _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent="启动浏览器窗口")
    frames = [{"profile": prof_now, "preview_image": snap}] if snap else []
    return {
        "result": {"state": "running", "profile_id": pid},
        "summary": f"窗口 #{prof['seq']}「{prof['name']}」已就绪",
        "preview_image": snap,
        "window_frames": frames,
        "card": None,
    }



def _tool_batch_launch_profiles(args: dict[str, Any]) -> dict[str, Any]:
    raw_ids = [str(x).strip() for x in (args.get("profile_ids") or []) if str(x).strip()]
    layout = str(args.get("arrange_layout") or "none")
    launched_items: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []

    for pid in raw_ids[:10]:
        prof = _hook("_profile_brief", _profile_brief)(pid)
        if not prof:
            launched_items.append({"profile_id": pid, "ok": False, "error": "窗口不存在"})
            continue
        try:
            was_running = prof["status"] == "running"
            if not was_running:
                launcher.launch(pid, background=True)
            _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent="批量启动窗口")
            launched_items.append({"profile_id": pid, "name": prof["name"], "seq": prof["seq"], "ok": True})
        except Exception as exc:  # noqa: BLE001
            launched_items.append({"profile_id": pid, "name": prof["name"], "seq": prof["seq"], "ok": False, "error": str(exc)})

    if layout not in ("grid", "horizontal", "cascade"):
        launcher.activate_panel_window_fast()
    time.sleep(0.15)
    desktop_targets = []
    for item in launched_items:
        if item.get("ok"):
            b = _hook("_profile_brief", _profile_brief)(item["profile_id"])
            if b and not b["headless"]:
                desktop_targets.append((b["id"], config.stored_profile_directory(b["id"], b["user_data_dir"])))
    if desktop_targets and layout in ("grid", "horizontal", "cascade"):
        window_manager.arrange_browser_windows(desktop_targets, layout=layout)

    for item in launched_items:
        if item.get("ok"):
            pid = item["profile_id"]
            snap = _hook("_capture_preview_jpeg", _capture_preview_jpeg)(pid)
            prof_pub = _strip_dir(_hook("_profile_brief", _profile_brief)(pid))
            item["preview_image"] = snap
            if snap and prof_pub:
                frames.append({"profile": prof_pub, "preview_image": snap})

    ok_cnt = sum(1 for x in launched_items if x.get("ok"))
    return {
        "result": {"launched": ok_cnt, "total": len(launched_items), "items": [{k: v for k, v in x.items() if k != "preview_image"} for x in launched_items]},
        "summary": f"已并发就绪 {ok_cnt}/{len(launched_items)} 个浏览器窗口",
        "preview_image": frames[0]["preview_image"] if frames else None,
        "window_frames": frames,
        "card": {"card_type": "batch_report", "title": f"多窗口批量启动（{ok_cnt}/{len(launched_items)}）", "items": launched_items},
    }



def _tool_batch_dispatch_windows(args: dict[str, Any]) -> dict[str, Any]:
    tasks = [t for t in (args.get("tasks") or []) if isinstance(t, dict) and t.get("profile_id")]
    layout = str(args.get("arrange_layout") or "none")
    try:
        batch_mode = parse_request_input_mode(args, default="auto")
    except ValueError as exc:
        raise AgentError(str(exc)) from exc

    # Ensure target windows are launched quietly in background first
    for t in tasks[:10]:
        pid = str(t["profile_id"])
        prof = _hook("_profile_brief", _profile_brief)(pid)
        if prof and prof["status"] != "running":
            launcher.launch(pid, background=True)
    if layout not in ("grid", "horizontal", "cascade"):
        launcher.activate_panel_window_fast()

    if layout in ("grid", "horizontal", "cascade"):
        desktop_targets = []
        for t in tasks[:10]:
            b = _hook("_profile_brief", _profile_brief)(str(t["profile_id"]))
            if b and b["status"] == "running" and not b["headless"]:
                desktop_targets.append((b["id"], config.stored_profile_directory(b["id"], b["user_data_dir"])))
        if desktop_targets:
            window_manager.arrange_browser_windows(desktop_targets, layout=layout)

    def _run_one_window_task(task: dict[str, Any]) -> dict[str, Any]:
        pid = str(task["profile_id"])
        prof = _hook("_profile_brief", _profile_brief)(pid)
        if not prof:
            return {"profile_id": pid, "ok": False, "error": "窗口不存在"}
        steps_done: list[str] = []
        last_u: str | None = None
        try:
            pdir = _hook("_running_profile_dir", _running_profile_dir)(pid)
            live_view.live_manager.ensure_passive_ready(pid, pdir, wait_client_ms=140)
            if task.get("url"):
                u = _validate_agent_navigation_url(str(task["url"]))
                cdp.navigate(pdir, u, wait_until="domcontentloaded", timeout=20.0)
                time.sleep(0.3)
                last_u = u
                steps_done.append(f"打开 {u}")
            if task.get("autofill"):
                with db.session() as conn:
                    r = conn.execute("SELECT account_username, account_password, totp_secret FROM profiles WHERE id=?", (pid,)).fetchone()
                if r and (r["account_username"] or r["account_password"] or r["totp_secret"]):
                    af = social_accounts.autofill_credentials(
                        str(pdir),
                        username=r["account_username"] or "",
                        password=(decrypt(r["account_password"]) or "") if r["account_password"] else "",
                        totp_secret=(decrypt(r["totp_secret"]) or "") if r["totp_secret"] else "",
                        submit=False,
                        speed=1.2,
                    )
                    steps_done.append("填入 " + "/".join(af.get("filled_fields") or ["账密"]))
            task_mode = parse_request_input_mode(task, default=batch_mode)
            if task.get("click_selector"):
                csel = str(task["click_selector"]).strip()
                click_res = cdp.click(pdir, selector=csel, humanize_input=task_mode, speed=1.1)
                used_human = bool(click_res.get("humanized", True))
                time.sleep(0.25 if used_human else 0.05)
                steps_done.append(f"{'拟人' if used_human else '快速'}点击 {csel}")
            if task.get("text"):
                txt = str(task["text"])
                type_res = social_accounts.paste_as_human_typing(
                    str(pdir),
                    txt,
                    selector=str(task.get("selector") or ""),
                    clear=bool(task.get("clear", False)),
                    submit=False,
                    speed=1.25,
                    humanize_input=task_mode,
                )
                used_human = bool(type_res.get("humanized", True))
                steps_done.append(f"{'拟人' if used_human else '快速'}输入「{txt[:28]}{'…' if len(txt) > 28 else ''}」")
            if task.get("scroll_y") is not None:
                dy = float(task["scroll_y"])
                cdp.scroll(pdir, delta_y=dy, humanize_input=task_mode, speed=1.15)
                steps_done.append(f"滑动 {int(dy)}px")
            if task.get("key"):
                k_val = str(task["key"])
                cdp.press_key(pdir, k_val, humanize_input=task_mode, speed=1.15)
                steps_done.append(f"按键 {k_val}")
            snap = _hook("_capture_preview_jpeg", _capture_preview_jpeg)(pid)
            cur = live_view.live_manager.get_last_cursor(pid)
            action_note = " → ".join(steps_done) or "窗口就绪"
            _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent=action_note, last_url=last_u)
            return {
                "profile_id": pid,
                "seq": prof["seq"],
                "name": prof["name"],
                "social_platform": prof["social_platform"],
                "account_username": prof["account_username"],
                "ok": True,
                "detail": action_note,
                "preview_image": snap,
                "cursor": cur,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "profile_id": pid,
                "seq": prof["seq"],
                "name": prof["name"],
                "ok": False,
                "error": str(exc),
            }

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(tasks)))) as pool:
        results = list(pool.map(_run_one_window_task, tasks[:10]))

    frames = []
    cursors_map: dict[str, Any] = {}
    for r in results:
        if r.get("ok") and r.get("cursor"):
            cursors_map[r["profile_id"]] = r["cursor"]
        if r.get("ok") and r.get("preview_image"):
            prof_pub = _strip_dir(_hook("_profile_brief", _profile_brief)(r["profile_id"]))
            if prof_pub:
                frames.append({"profile": prof_pub, "preview_image": r["preview_image"]})

    ok_cnt = sum(1 for r in results if r.get("ok"))
    llm_clean = [{k: v for k, v in r.items() if k not in ("preview_image", "cursor")} for r in results]
    card_items = [{k: v for k, v in r.items() if k != "cursor"} for r in results]
    return {
        "result": {"ok": ok_cnt, "total": len(results), "results": llm_clean},
        "summary": f"多窗口并发任务完成（成功 {ok_cnt}/{len(results)} 个窗口）",
        "preview_image": frames[0]["preview_image"] if frames else None,
        "window_frames": frames,
        "cursors": cursors_map,
        "card": {"card_type": "batch_report", "title": f"多窗口并发执行结果（{ok_cnt}/{len(results)}）", "items": card_items},
    }



def _tool_compare_windows_snapshots(args: dict[str, Any]) -> dict[str, Any]:
    raw_ids = args.get("profile_ids")
    if (not isinstance(raw_ids, list) or not raw_ids
            or any(not isinstance(pid, str) or not pid.strip() for pid in raw_ids)):
        raise AgentError("请选择要读取的窗口，profile_ids 须为非空窗口 ID 列表。")
    pids = _extract_target_profile_ids("compare_windows_snapshots", {"profile_ids": raw_ids})
    if len(pids) > _MAX_SNAPSHOT_WINDOWS:
        raise AgentError(f"本次指定了 {len(pids)} 个不同窗口，超过单批上限。请分批读取，每批最多 {_MAX_SNAPSHOT_WINDOWS} 个窗口。")
    fields = cdp.normalize_snapshot_fields(args.get("requested_fields"))

    def _snap_one(pid: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        row = {"profile_id": pid, "name": pid, "ok": False, "has_preview": False}
        target_id = ""
        try:
            prof = _strip_dir(_hook("_profile_brief", _profile_brief)(pid))
            if prof:
                row.update(name=prof["name"], seq=prof["seq"])
            pdir = _hook("_running_profile_dir", _running_profile_dir)(pid)
        except Exception as exc:  # noqa: BLE001
            row["error"] = str(exc)
            return row, None
        try:
            scope = str(args.get("scope") or "all")
            snap_kw: dict[str, Any] = {
                "max_elements": 20,
                "text_offset": args.get("text_offset", 0),
                "requested_fields": fields,
            }
            if scope != "all":
                snap_kw["scope"] = scope
            page = cdp.snapshot(pdir, **snap_kw)
            target_id = page["target_id"]
            row.update(target_id=target_id, url=page["url"], title=page["title"], text_excerpt=page["text"],
                       text_offset=page["text_offset"], next_text_offset=page["next_text_offset"],
                       elements=page["elements"])
            if fields:
                row["field_matches"] = page["field_matches"]
            row["ok"] = True
        except Exception as exc:  # noqa: BLE001
            row["error"] = str(exc)
        image = _hook("_capture_preview_jpeg", _capture_preview_jpeg)(pid, target_id=target_id)
        if image and prof:
            row["has_preview"] = True
            return row, {"profile": prof, "preview_image": image, "url": row.get("url", "")}
        return row, None

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(pids)))) as pool:
        pairs = list(pool.map(_snap_one, pids))
    snapshots = [p[0] for p in pairs]
    frames = [p[1] for p in pairs if p[1] is not None]
    read_count = sum(1 for entry in snapshots if entry["ok"])
    summary = f"已读取 {read_count}/{len(pids)} 个窗口的页面，已获取 {len(frames)}/{len(pids)} 张截图"
    card_items = []
    for row in snapshots:
        item = {k: v for k, v in row.items() if k not in ("target_id", "text_excerpt", "elements", "field_matches")}
        if "field_matches" in row:
            item["matched_fields"] = [m["label"] for m in row["field_matches"] if m["excerpt"] is not None]
            item["missing_fields"] = [m["label"] for m in row["field_matches"] if m["excerpt"] is None]
        card_items.append(item)
    card = {"card_type": "snapshot_report", "title": "多窗口页面读取", "items": card_items}
    if fields:
        card["requested_fields"] = fields
    return {
        "result": {"windows": snapshots, "pages_read": read_count, "screenshots": len(frames)},
        "summary": summary,
        "preview_image": frames[0]["preview_image"] if frames else None,
        "window_frames": frames,
        "card": card,
    }



def _tool_stop_profile(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args["profile_id"])
    prof = _hook("_profile_brief", _profile_brief)(pid)
    res = launcher.stop_profile(pid)
    _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent="关闭浏览器窗口")
    return {
        "result": {"state": res.get("state", "stopped"), "profile_id": pid},
        "summary": f"已关闭窗口「{prof['name'] if prof else pid}」",
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_arrange_windows(args: dict[str, Any]) -> dict[str, Any]:
    layout = str(args.get("layout") or "grid")
    running = [
        (x["id"], config.stored_profile_directory(x["id"], x["user_data_dir"]))
        for x in _ordered_profiles_with_seq()
        if x["status"] == "running" and not x["headless"]
    ]
    if not running:
        return {
            "result": {"count": 0, "message": "当前没有正在运行的桌面窗口"},
            "summary": "暂无可排列的桌面窗口",
            "preview_image": None,
            "window_frames": [],
            "card": None,
        }
    arranged = window_manager.arrange_browser_windows(running, layout=layout)
    return {
        "result": {"count": len(arranged), "layout": layout},
        "summary": f"已按 {layout} 排列 {len(arranged)} 个窗口",
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_assign_profile_proxy(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args["profile_id"])
    prof = _hook("_profile_brief", _profile_brief)(pid)
    if not prof:
        raise AgentError(f"环境不存在：{pid}")
    if prof["status"] == "running":
        raise AgentError("修改代理前请先关闭该浏览器窗口")
    mode_val = str(args.get("mode") or "direct")
    if mode_val == "direct":
        with db.session() as conn:
            conn.execute(
                "UPDATE profiles SET proxy_id=NULL, "
                "browser_timezone=CASE WHEN COALESCE(locale_auto, 1)=1 THEN '' ELSE browser_timezone END, "
                "browser_language=CASE WHEN COALESCE(locale_auto, 1)=1 THEN '' ELSE browser_language END, "
                "updated_at=? WHERE id=?",
                (db.now(), pid),
            )
        _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent="切换代理为直连模式")
        return {
            "result": {"mode": "direct", "profile_id": pid},
            "summary": "已切换为直连模式（跟随本机 IP）",
            "preview_image": None,
            "window_frames": [],
            "card": None,
        }
    raw_txt = str(args.get("proxy_text") or "").strip()
    parsed = proxy_parser.parse_proxy_text(raw_txt)
    enc_pw = encrypt(parsed["password"]) if parsed.get("password") else None
    probe = proxy_checker.check_proxy(
        parsed["protocol"],
        parsed["host"],
        parsed["port"],
        parsed["username"],
        enc_pw,
        channel=parsed.get("channel") or "ipinfo",
    )
    px_id = f"px_{uuid.uuid4().hex[:12]}"
    ts = db.now()
    px_name = parsed.get("name") or f"{parsed['host']}:{parsed['port']}"
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxies(id, name, protocol, host, port, username, password, exit_ip, country, timezone, latitude, longitude, latency_ms, status, last_checked_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                px_id, px_name, parsed["protocol"], parsed["host"], parsed["port"],
                parsed.get("username"), enc_pw, probe.get("exit_ip"), probe.get("country"),
                probe.get("timezone"), probe.get("latitude"), probe.get("longitude"),
                probe.get("latency_ms"), probe.get("status", "unchecked"), ts, ts, ts,
            ),
        )
        tz_val = probe.get("timezone") or ""
        loc_val = geoip.locale_for_country(probe.get("country")) or ""
        conn.execute(
            "UPDATE profiles SET proxy_id=?, "
            "browser_timezone=CASE WHEN COALESCE(locale_auto, 1)=1 OR browser_timezone='' THEN ? ELSE browser_timezone END, "
            "browser_language=CASE WHEN COALESCE(locale_auto, 1)=1 OR browser_language='' THEN ? ELSE browser_language END, "
            "updated_at=? WHERE id=?",
            (px_id, tz_val, loc_val, ts, pid),
        )
    _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent=f"绑定代理 {probe.get('exit_ip') or parsed['host']} ({probe.get('country') or ''})")
    return {
        "result": {"mode": "custom", "proxy_id": px_id, "exit_ip": probe.get("exit_ip"), "country": probe.get("country")},
        "summary": f"已绑定代理 {probe.get('exit_ip') or parsed['host']} ({probe.get('country') or ''})",
        "preview_image": None,
        "window_frames": [],
        "card": None,
    }



def _tool_warmup_profile(args: dict[str, Any]) -> dict[str, Any]:
    pid = str(args["profile_id"])
    preset = str(args.get("preset") or "social_global")
    urls = bookmarks_warmup.WARMUP_PRESETS.get(preset, bookmarks_warmup.WARMUP_PRESETS["social_global"])[:3]
    pdir = _hook("_running_profile_dir", _running_profile_dir)(pid)
    live_view.live_manager.ensure_passive_ready(pid, pdir, wait_client_ms=120)
    rep = bookmarks_warmup.run_cookie_robot_on_directory(pdir, urls, dwell_seconds=1.2, scroll_rounds=1)
    ts = db.now()
    with db.session() as conn:
        conn.execute("UPDATE profiles SET cookie_robot_warmed_at=?, updated_at=? WHERE id=?", (ts, ts, pid))
    snap = _hook("_capture_preview_jpeg", _capture_preview_jpeg)(pid)
    _hook("upsert_window_memory", upsert_window_memory)(pid, append_recent=f"执行 Cookie Robot 养号 ({preset})")
    prof_pub = _strip_dir(_hook("_profile_brief", _profile_brief)(pid))
    return {
        "result": rep,
        "summary": f"已完成养号预热（访问 {rep['succeeded']}/{rep['visited_total']} 个站点）",
        "preview_image": snap,
        "window_frames": [{"profile": prof_pub, "preview_image": snap}] if (snap and prof_pub) else [],
        "card": None,
    }



HANDLERS = {
    "list_profiles": _tool_list_profiles,
    "load_skill": _tool_load_skill,
    "create_profile": _tool_create_profile,
    "read_window_memory": _tool_read_window_memory,
    "save_window_memory": _tool_save_window_memory,
    "launch_profile": _tool_launch_profile,
    "batch_launch_profiles": _tool_batch_launch_profiles,
    "batch_dispatch_windows": _tool_batch_dispatch_windows,
    "compare_windows_snapshots": _tool_compare_windows_snapshots,
    "stop_profile": _tool_stop_profile,
    "arrange_windows": _tool_arrange_windows,
    "assign_profile_proxy": _tool_assign_profile_proxy,
    "warmup_profile": _tool_warmup_profile,
}
