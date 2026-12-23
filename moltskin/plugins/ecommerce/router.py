"""跨境电商多店铺工作台 API 路由（防关联门禁 · 静默巡店 · 监控与选品）。"""

from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from moltskin.services.core import db, ecommerce_ops, launcher, security

router = APIRouter(tags=["ecommerce-ops"])


def _lookup_bound_profile(table: str, row_id: str, column: str = "profile_id") -> tuple[bool, str | None]:
    with db.session() as conn:
        row = conn.execute(f"SELECT {column} FROM {table} WHERE id = ?", (row_id,)).fetchone()
    if row is None:
        return False, None
    return True, (str(row[column]).strip() if row[column] else None)


def _require_row_profile_acl(
    request: Request,
    table: str,
    row_id: str,
    *,
    column: str = "profile_id",
    extra_profile_ids: tuple[str, ...] = (),
) -> frozenset[str] | None:
    allowed = security.enforce_plugin_profile_acl(request, profile_ids=extra_profile_ids)
    if allowed is not None:
        exists, bound_pid = _lookup_bound_profile(table, row_id, column=column)
        if exists:
            security.require_bound_profile_acl(allowed, bound_pid)
    return allowed


def _filter_dashboard_for_acl(dash: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    stores = [s for s in (dash.get("stores") or []) if str(s.get("profile_id") or "") in allowed]
    profiles = [p for p in (dash.get("profiles") or []) if str(p.get("id") or "") in allowed]
    listings = [m for m in (dash.get("listings") or []) if str(m.get("scout_profile_id") or "") in allowed]
    voc_tickets = [v for v in (dash.get("voc_tickets") or []) if str(v.get("profile_id") or "") in allowed]
    affiliates = [a for a in (dash.get("affiliates") or []) if str(a.get("store_profile_id") or "") in allowed]
    profit_models: list[dict[str, Any]] = []

    counts_by_plat: dict[str, int] = {}
    for s in stores:
        key = str(s.get("platform") or "").strip().lower().replace(" ", "_")
        if key:
            counts_by_plat[key] = counts_by_plat.get(key, 0) + 1
    catalog = [
        {**c, "count": counts_by_plat.get(str(c.get("key") or ""), 0)}
        for c in (dash.get("catalog") or [])
    ]
    return {
        **dash,
        "summary": {
            "total_stores": len(stores),
            "guarded_stores": sum(1 for s in stores if s.get("store_guard_enabled")),
            "ip_conflict_stores": sum(1 for s in stores if s.get("health_status") == "ip_conflict"),
            "total_orders_today": sum(int(s.get("orders_today") or 0) for s in stores),
            "total_gmv_today": round(sum(float(s.get("gmv_today") or 0.0) for s in stores), 2),
            "total_pending_payout": round(sum(float(s.get("pending_payout") or 0.0) for s in stores), 2),
            "urgent_unshipped": sum(int(s.get("unshipped_urgent") or 0) for s in stores),
            "hijack_alerts": sum(1 for m in listings if m.get("hijack_alert")),
            "total_listings": len(listings),
            "saved_profit_skus": 0,
            "pending_voc_tickets": sum(1 for v in voc_tickets if v.get("status") == "pending"),
            "active_affiliates": len(affiliates),
            "affiliate_gmv_total": round(sum(float(a.get("gmv_driven") or 0.0) for a in affiliates), 2),
        },
        "catalog": catalog,
        "profiles": profiles,
        "stores": stores,
        "listings": listings,
        "profit_models": profit_models,
        "voc_tickets": voc_tickets,
        "affiliates": affiliates,
    }


@router.get("/api/v1/ecommerce-ops/dashboard")
def api_ecommerce_dashboard(request: Request, platform: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    launcher.reap_stale()
    dash = ecommerce_ops.get_ecommerce_dashboard(platform=platform)
    if allowed is not None:
        dash = _filter_dashboard_for_acl(dash, allowed)
    return {"data": dash}


@router.get("/api/v1/ecommerce-ops/stores/export.csv")
def api_export_ecommerce_stores_csv(request: Request):
    allowed = security.enforce_plugin_profile_acl(request)
    if allowed is None:
        csv_text = "\ufeff" + ecommerce_ops.export_stores_csv()
    else:
        dash = _filter_dashboard_for_acl(ecommerce_ops.get_ecommerce_dashboard(), allowed)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "store_name", "platform", "region", "window_name", "store_guard_enabled",
            "bound_exit_ip", "proxy_exit_ip", "health_status", "account_health_score",
            "orders_today", "gmv_today", "pending_payout", "acos", "return_rate",
            "unshipped_urgent", "low_stock_skus", "negative_reviews_7d", "unread_tickets", "last_patrol_at",
        ])
        for s in dash["stores"]:
            writer.writerow([
                s["store_name"], s["platform"], s["region"], s.get("profile_name") or "",
                "yes" if s["store_guard_enabled"] else "no",
                s.get("bound_exit_ip") or "", s.get("proxy_exit_ip") or "",
                s["health_status"], s["account_health_score"], s["orders_today"], s["gmv_today"],
                s.get("pending_payout") or 0.0, s.get("acos") or 0.0, s.get("return_rate") or 0.0,
                s["unshipped_urgent"], s["low_stock_skus"], s["negative_reviews_7d"],
                s["unread_tickets"], s.get("last_patrol_at") or "",
            ])
        csv_text = "\ufeff" + buf.getvalue()
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-ecommerce-stores.csv"'},
    )


@router.post("/api/v1/ecommerce-ops/stores", status_code=201)
def api_upsert_ecommerce_store(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": ecommerce_ops.upsert_store(body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/stores/{store_id}")
def api_delete_ecommerce_store(request: Request, store_id: str):
    _require_row_profile_acl(request, "ecommerce_stores", store_id, column="profile_id")
    ok = ecommerce_ops.delete_store(store_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "店铺记录不存在"}})
    return {"data": {"deleted": True, "id": store_id}}


@router.post("/api/v1/ecommerce-ops/profiles/{profile_id}/store-guard")
def api_configure_store_guard(request: Request, profile_id: str, payload: dict[str, Any] | None = None):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    try:
        return {"data": ecommerce_ops.configure_store_guard(profile_id, payload or {})}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/{profile_id}/preflight")
def api_preflight_ecommerce_store(request: Request, profile_id: str, payload: dict[str, Any] | None = None):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    body = payload or {}
    try:
        return {
            "data": ecommerce_ops.run_store_preflight(
                profile_id,
                align_environment=bool(body.get("align_environment", True)),
            )
        }
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/preflight-all")
def api_preflight_all_ecommerce_stores(request: Request):
    allowed = security.enforce_plugin_profile_acl(request)
    if allowed is None:
        return {"data": ecommerce_ops.run_all_stores_preflight()}
    ecommerce_ops.ensure_discovered_stores()
    with db.session() as conn:
        pids = [
            str(r["profile_id"])
            for r in conn.execute("SELECT profile_id FROM ecommerce_stores ORDER BY created_at ASC").fetchall()
            if str(r["profile_id"]) in allowed
        ]
    results = [ecommerce_ops.run_store_preflight(pid, align_environment=True) for pid in pids]
    return {
        "data": {
            "checked_count": len(results),
            "pass_count": sum(1 for r in results if r["verdict"] == "pass"),
            "warn_count": sum(1 for r in results if r["verdict"] == "warn"),
            "block_count": sum(1 for r in results if r["verdict"] == "block"),
            "results": results,
        }
    }


@router.post("/api/v1/ecommerce-ops/proxy-probe")
def api_ecommerce_proxy_probe(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": ecommerce_ops.probe_candidate_proxy_for_ecommerce(body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_PROXY", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/{profile_id}/bind-proxy")
def api_ecommerce_bind_store_proxy(request: Request, profile_id: str, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    try:
        return {"data": ecommerce_ops.bind_probed_proxy_to_store(profile_id, payload or {})}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/{profile_id}/patrol")
def api_patrol_ecommerce_store(request: Request, profile_id: str, payload: dict[str, Any] | None = None):
    security.enforce_plugin_profile_acl(request, profile_ids=(profile_id,))
    body = payload or {}
    try:
        return {
            "data": ecommerce_ops.patrol_store(
                profile_id,
                auto_launch_slice=bool(body.get("auto_launch_slice", False)),
            )
        }
    except launcher.LaunchError as exc:
        return JSONResponse(status_code=exc.status, content={"error": {"code": exc.code, "message": exc.message}})
    except ValueError as exc:
        return JSONResponse(status_code=502, content={"error": {"code": "PATROL_FAILED", "message": str(exc)}})
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/patrol-all")
def api_patrol_all_ecommerce_stores(request: Request, payload: dict[str, Any] | None = None):
    allowed = security.enforce_plugin_profile_acl(request)
    body = payload or {}
    auto_slice = bool(body.get("auto_launch_slice", False))
    if allowed is None:
        return {"data": ecommerce_ops.patrol_all_stores(auto_launch_slice=auto_slice)}
    ecommerce_ops.ensure_discovered_stores()
    with db.session() as conn:
        rows = conn.execute("SELECT profile_id FROM ecommerce_stores ORDER BY created_at ASC").fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        pid = str(r["profile_id"])
        if pid not in allowed:
            continue
        try:
            results.append(ecommerce_ops.patrol_store(pid, auto_launch_slice=auto_slice))
        except Exception:  # noqa: BLE001
            pass
    return {"data": {"patrolled_count": len(results), "stores": results}}


@router.get("/api/v1/ecommerce-ops/listings")
def api_list_ecommerce_listings(request: Request, platform: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    items = ecommerce_ops.list_listing_monitors(platform=platform)
    if allowed is not None:
        items = [m for m in items if str(m.get("scout_profile_id") or "") in allowed]
    return {"data": items}


@router.post("/api/v1/ecommerce-ops/listings", status_code=201)
def api_create_ecommerce_listing(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("scout_profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": ecommerce_ops.create_listing_monitor(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/listings/{item_id}")
def api_update_ecommerce_listing(request: Request, item_id: str, payload: dict[str, Any]):
    body = payload or {}
    extra = (str(body["scout_profile_id"]),) if body.get("scout_profile_id") else ()
    _require_row_profile_acl(
        request, "ecommerce_listing_monitors", item_id, column="scout_profile_id", extra_profile_ids=extra
    )
    try:
        return {"data": ecommerce_ops.update_listing_monitor(item_id, body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/listings/{item_id}")
def api_delete_ecommerce_listing(request: Request, item_id: str):
    _require_row_profile_acl(request, "ecommerce_listing_monitors", item_id, column="scout_profile_id")
    ok = ecommerce_ops.delete_listing_monitor(item_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "监控商品不存在"}})
    return {"data": {"deleted": True, "id": item_id}}


@router.post("/api/v1/ecommerce-ops/listings/{item_id}/warning-letter")
def api_ecommerce_hijack_letter(request: Request, item_id: str, payload: dict[str, Any] | None = None):
    _require_row_profile_acl(request, "ecommerce_listing_monitors", item_id, column="scout_profile_id")
    body = payload or {}
    try:
        return {
            "data": ecommerce_ops.generate_hijack_warning_letter(
                item_id, str(body.get("brand_name") or "Our Registered Brand")
            )
        }
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/listings/{item_id}/scrape-reviews", status_code=201)
def api_ecommerce_scrape_reviews(request: Request, item_id: str):
    _require_row_profile_acl(request, "ecommerce_listing_monitors", item_id, column="scout_profile_id")
    try:
        return {"data": ecommerce_ops.dispatch_listing_review_scrape(item_id)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/profit/calculate")
def api_calculate_ecommerce_profit(payload: dict[str, Any]):
    return {"data": ecommerce_ops.calculate_unit_economics(payload)}


@router.get("/api/v1/ecommerce-ops/profit-models")
def api_list_ecommerce_profit_models(request: Request, stage: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    if allowed is not None:
        return {"data": []}
    return {"data": ecommerce_ops.list_profit_models(stage=stage)}


@router.post("/api/v1/ecommerce-ops/profit-models", status_code=201)
def api_create_ecommerce_profit_model(request: Request, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        return {"data": ecommerce_ops.create_profit_model(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/profit-models/{model_id}")
def api_update_ecommerce_profit_model(request: Request, model_id: str, payload: dict[str, Any]):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    try:
        return {"data": ecommerce_ops.update_profit_model_stage(model_id, str(payload.get("stage") or "evaluating"))}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/profit-models/{model_id}")
def api_delete_ecommerce_profit_model(request: Request, model_id: str):
    security.enforce_plugin_profile_acl(request, require_unscoped=True)
    ok = ecommerce_ops.delete_profit_model(model_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "选品测算记录不存在"}})
    return {"data": {"deleted": True, "id": model_id}}


@router.get("/api/v1/ecommerce-ops/voc")
def api_list_ecommerce_voc(request: Request, status: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    items = ecommerce_ops.list_voc_tickets(status=status)
    if allowed is not None:
        items = [v for v in items if str(v.get("profile_id") or "") in allowed]
    return {"data": items}


@router.post("/api/v1/ecommerce-ops/voc", status_code=201)
def api_create_ecommerce_voc(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": ecommerce_ops.create_voc_ticket(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/voc/{ticket_id}")
def api_update_ecommerce_voc(request: Request, ticket_id: str, payload: dict[str, Any]):
    body = payload or {}
    extra = (str(body["profile_id"]),) if body.get("profile_id") else ()
    _require_row_profile_acl(request, "ecommerce_voc_tickets", ticket_id, column="profile_id", extra_profile_ids=extra)
    try:
        return {"data": ecommerce_ops.update_voc_ticket(ticket_id, body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/voc/{ticket_id}")
def api_delete_ecommerce_voc(request: Request, ticket_id: str):
    _require_row_profile_acl(request, "ecommerce_voc_tickets", ticket_id, column="profile_id")
    ok = ecommerce_ops.delete_voc_ticket(ticket_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "售后工单不存在"}})
    return {"data": {"deleted": True, "id": ticket_id}}


@router.get("/api/v1/ecommerce-ops/affiliates")
def api_list_ecommerce_affiliates(request: Request, stage: str = "all"):
    allowed = security.enforce_plugin_profile_acl(request)
    items = ecommerce_ops.list_affiliate_seeds(stage=stage)
    if allowed is not None:
        items = [a for a in items if str(a.get("store_profile_id") or "") in allowed]
    return {"data": items}


@router.post("/api/v1/ecommerce-ops/affiliates", status_code=201)
def api_create_ecommerce_affiliate(request: Request, payload: dict[str, Any]):
    body = payload or {}
    security.enforce_plugin_profile_acl(
        request,
        profile_ids=(body.get("store_profile_id"),),
        require_nonempty_profiles=True,
    )
    try:
        return {"data": ecommerce_ops.create_affiliate_seed(body)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/affiliates/{seed_id}")
def api_update_ecommerce_affiliate(request: Request, seed_id: str, payload: dict[str, Any]):
    body = payload or {}
    extra = (str(body["store_profile_id"]),) if body.get("store_profile_id") else ()
    _require_row_profile_acl(
        request, "ecommerce_affiliate_seeds", seed_id, column="store_profile_id", extra_profile_ids=extra
    )
    try:
        return {"data": ecommerce_ops.update_affiliate_seed(seed_id, body)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/affiliates/{seed_id}")
def api_delete_ecommerce_affiliate(request: Request, seed_id: str):
    _require_row_profile_acl(request, "ecommerce_affiliate_seeds", seed_id, column="store_profile_id")
    ok = ecommerce_ops.delete_affiliate_seed(seed_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "达人寄样记录不存在"}})
    return {"data": {"deleted": True, "id": seed_id}}
