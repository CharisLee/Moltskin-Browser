"""跨境电商多店铺工作台 API 路由（防关联门禁 · 静默巡店 · 监控与选品）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

from moltskin.services.core import ecommerce_ops, launcher

router = APIRouter(tags=["ecommerce-ops"])


@router.get("/api/v1/ecommerce-ops/dashboard")
def api_ecommerce_dashboard(platform: str = "all"):
    launcher.reap_stale()
    return {"data": ecommerce_ops.get_ecommerce_dashboard(platform=platform)}


@router.get("/api/v1/ecommerce-ops/stores/export.csv")
def api_export_ecommerce_stores_csv():
    csv_text = "\ufeff" + ecommerce_ops.export_stores_csv()
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="moltskin-ecommerce-stores.csv"'},
    )


@router.post("/api/v1/ecommerce-ops/stores", status_code=201)
def api_upsert_ecommerce_store(payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.upsert_store(payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/stores/{store_id}")
def api_delete_ecommerce_store(store_id: str):
    ok = ecommerce_ops.delete_store(store_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "店铺记录不存在"}})
    return {"data": {"deleted": True, "id": store_id}}


@router.post("/api/v1/ecommerce-ops/profiles/{profile_id}/store-guard")
def api_configure_store_guard(profile_id: str, payload: dict[str, Any] | None = None):
    try:
        return {"data": ecommerce_ops.configure_store_guard(profile_id, payload or {})}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/{profile_id}/preflight")
def api_preflight_ecommerce_store(profile_id: str, payload: dict[str, Any] | None = None):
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
def api_preflight_all_ecommerce_stores():
    return {"data": ecommerce_ops.run_all_stores_preflight()}


@router.post("/api/v1/ecommerce-ops/proxy-probe")
def api_ecommerce_proxy_probe(payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.probe_candidate_proxy_for_ecommerce(payload or {})}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_PROXY", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/{profile_id}/bind-proxy")
def api_ecommerce_bind_store_proxy(profile_id: str, payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.bind_probed_proxy_to_store(profile_id, payload or {})}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.post("/api/v1/ecommerce-ops/stores/{profile_id}/patrol")
def api_patrol_ecommerce_store(profile_id: str, payload: dict[str, Any] | None = None):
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
def api_patrol_all_ecommerce_stores(payload: dict[str, Any] | None = None):
    body = payload or {}
    return {
        "data": ecommerce_ops.patrol_all_stores(
            auto_launch_slice=bool(body.get("auto_launch_slice", False))
        )
    }


@router.get("/api/v1/ecommerce-ops/listings")
def api_list_ecommerce_listings(platform: str = "all"):
    return {"data": ecommerce_ops.list_listing_monitors(platform=platform)}


@router.post("/api/v1/ecommerce-ops/listings", status_code=201)
def api_create_ecommerce_listing(payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.create_listing_monitor(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/listings/{item_id}")
def api_update_ecommerce_listing(item_id: str, payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.update_listing_monitor(item_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/listings/{item_id}")
def api_delete_ecommerce_listing(item_id: str):
    ok = ecommerce_ops.delete_listing_monitor(item_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "监控商品不存在"}})
    return {"data": {"deleted": True, "id": item_id}}


@router.post("/api/v1/ecommerce-ops/listings/{item_id}/warning-letter")
def api_ecommerce_hijack_letter(item_id: str, payload: dict[str, Any] | None = None):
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
def api_ecommerce_scrape_reviews(item_id: str):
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
def api_list_ecommerce_profit_models(stage: str = "all"):
    return {"data": ecommerce_ops.list_profit_models(stage=stage)}


@router.post("/api/v1/ecommerce-ops/profit-models", status_code=201)
def api_create_ecommerce_profit_model(payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.create_profit_model(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/profit-models/{model_id}")
def api_update_ecommerce_profit_model(model_id: str, payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.update_profit_model_stage(model_id, str(payload.get("stage") or "evaluating"))}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/profit-models/{model_id}")
def api_delete_ecommerce_profit_model(model_id: str):
    ok = ecommerce_ops.delete_profit_model(model_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "选品测算记录不存在"}})
    return {"data": {"deleted": True, "id": model_id}}


@router.get("/api/v1/ecommerce-ops/voc")
def api_list_ecommerce_voc(status: str = "all"):
    return {"data": ecommerce_ops.list_voc_tickets(status=status)}


@router.post("/api/v1/ecommerce-ops/voc", status_code=201)
def api_create_ecommerce_voc(payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.create_voc_ticket(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/voc/{ticket_id}")
def api_update_ecommerce_voc(ticket_id: str, payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.update_voc_ticket(ticket_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/voc/{ticket_id}")
def api_delete_ecommerce_voc(ticket_id: str):
    ok = ecommerce_ops.delete_voc_ticket(ticket_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "售后工单不存在"}})
    return {"data": {"deleted": True, "id": ticket_id}}


@router.get("/api/v1/ecommerce-ops/affiliates")
def api_list_ecommerce_affiliates(stage: str = "all"):
    return {"data": ecommerce_ops.list_affiliate_seeds(stage=stage)}


@router.post("/api/v1/ecommerce-ops/affiliates", status_code=201)
def api_create_ecommerce_affiliate(payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.create_affiliate_seed(payload)}
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.patch("/api/v1/ecommerce-ops/affiliates/{seed_id}")
def api_update_ecommerce_affiliate(seed_id: str, payload: dict[str, Any]):
    try:
        return {"data": ecommerce_ops.update_affiliate_seed(seed_id, payload)}
    except KeyError as exc:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"error": {"code": "INVALID_INPUT", "message": str(exc)}})


@router.delete("/api/v1/ecommerce-ops/affiliates/{seed_id}")
def api_delete_ecommerce_affiliate(seed_id: str):
    ok = ecommerce_ops.delete_affiliate_seed(seed_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": {"code": "NOT_FOUND", "message": "达人寄样记录不存在"}})
    return {"data": {"deleted": True, "id": seed_id}}
