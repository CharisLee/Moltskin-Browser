"""代理池管理、智能解析、测速探针与环境代理绑定 API 路由。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field

from ..core import db, geoip, launcher, proxy_checker, proxy_parser, social_accounts
from ..core.profile_helpers import get_profile_row, serialize_profile
from ..core.proxy_settings import chromium_proxy_server, normalize_host
from ..core.schemas import ProxyCreate, ProxyUpdate
from ..core.secret_store import decrypt, encrypt
from .common import new_id

router = APIRouter(tags=["proxies"])


class ProxyParseRequest(BaseModel):
    model_config = {"extra": "forbid"}
    text: str = Field(min_length=1, max_length=4096)


class ProxyTestRequest(BaseModel):
    model_config = {"extra": "forbid"}
    text: str | None = Field(default=None, max_length=4096)
    protocol: str = "http"
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    channel: Literal["ipinfo", "decodo", "ipapi", "ipify"] = "ipinfo"


class ProfileProxyAssignRequest(BaseModel):
    model_config = {"extra": "forbid"}
    mode: Literal["direct", "pool", "custom"]
    proxy_id: str | None = None
    text: str | None = Field(default=None, max_length=4096)
    name: str | None = Field(default=None, max_length=80)
    protocol: str = "http"
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    channel: Literal["ipinfo", "decodo", "ipapi", "ipify"] = "ipinfo"
    auto_check: bool = True


def serialize_proxy(row: sqlite3.Row) -> dict[str, Any]:
    try:
        chromium_proxy_server(row)
        compatible = True
    except ValueError:
        compatible = False
    row_keys = set(row.keys())
    ip_type = row["ip_type"] if "ip_type" in row_keys else None
    isp_org = row["isp_org"] if "isp_org" in row_keys else None
    purity_score = row["purity_score"] if "purity_score" in row_keys else None
    usage_label = row["usage_label"] if "usage_label" in row_keys else None
    return {
        "id": row["id"],
        "name": row["name"],
        "protocol": row["protocol"],
        "host": row["host"],
        "port": row["port"],
        "username": row["username"],
        "has_password": bool(row["password"]),
        "chromium_compatible": compatible,
        "exit_ip": row["exit_ip"],
        "country": row["country"],
        "timezone": row["timezone"],
        "latitude": row["latitude"],
        "longitude": row["longitude"],
        "latency_ms": row["latency_ms"],
        "isp_org": isp_org,
        "ip_type": ip_type,
        "ip_type_label": proxy_checker.IP_TYPE_LABELS.get(ip_type or "", "") if ip_type else None,
        "purity_score": purity_score,
        "usage_label": usage_label,
        "status": row["status"],
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"],
    }


def _bulk_proxy_fields(item: Any) -> dict:
    if not isinstance(item, dict):
        raise ValueError("代理条目必须为对象")
    protocol = item.get("protocol", "http")
    if not isinstance(protocol, str) or protocol.lower() not in ("http", "https", "socks5"):
        raise ValueError("协议必须是 HTTP、HTTPS 或 SOCKS5")
    protocol = protocol.lower()
    host = normalize_host(item.get("host"))
    port = item.get("port")
    if isinstance(port, str) and re.fullmatch(r"[0-9]{1,5}", port.strip()):
        port = int(port.strip())
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("端口应为 1 至 65535 的整数")
    name, username, password = (item.get(k) for k in ("name", "username", "password"))
    for value in (name, username, password):
        if value is not None and (not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", value)):
            raise ValueError("名称或凭据含无效字符")
    if password and not username:
        raise ValueError("提供密码时需要填写用户名")
    if username and ":" in username and protocol != "socks5":
        raise ValueError("HTTP 代理用户名不能包含冒号")
    return {"name": name or f"{host}:{port}", "protocol": protocol, "host": host,
            "port": port, "username": username or None, "password": password or None}


def _chromium_proxy_in_use(conn: sqlite3.Connection, proxy_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM profiles WHERE proxy_id=? UNION ALL "
        "SELECT 1 FROM trashed_profiles WHERE purge_started=0 "
        "AND json_extract(profile_json, '$.proxy_id')=? LIMIT 1", (proxy_id, proxy_id),
    ).fetchone() is not None


def _upsert_custom_proxy(
    conn: sqlite3.Connection,
    *,
    name: str | None,
    protocol: str,
    host: str,
    port: int,
    username: str | None,
    password: str | None,
) -> str:
    clean_proto = (protocol or "http").strip().lower()
    if clean_proto == "socks5h":
        clean_proto = "socks5"
    try:
        clean_host = normalize_host(host)
        chromium_proxy_server({"protocol": clean_proto, "host": clean_host, "port": int(port)})
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_CHROMIUM_PROXY", "message": str(exc)}) from exc

    clean_user = (username or "").strip() or None
    clean_pass = password if password else None
    if clean_pass and not clean_user:
        raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "提供代理密码时必须填写用户名"})
    if clean_user and ":" in clean_user and clean_proto != "socks5":
        raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "HTTP/HTTPS 代理用户名不能包含冒号"})

    candidates = conn.execute(
        "SELECT * FROM proxies WHERE protocol=? AND LOWER(host)=? AND port=?",
        (clean_proto, clean_host.lower(), int(port)),
    ).fetchall()
    for row in candidates:
        row_user = row["username"] or None
        try:
            row_pass = decrypt(row["password"]) if row["password"] else None
        except ValueError:
            row_pass = None
        if row_user == clean_user and row_pass == clean_pass:
            if name and name.strip() and row["name"] == f"{clean_host}:{port}":
                conn.execute("UPDATE proxies SET name=?, updated_at=? WHERE id=?", (name.strip()[:80], db.now(), row["id"]))
            return row["id"]

    proxy_id = new_id("px")
    ts = db.now()
    final_name = (name or "").strip()[:80] or proxy_parser._build_smart_name("", clean_host, int(port), clean_user)
    conn.execute(
        "INSERT INTO proxies(id, name, protocol, host, port, username, password, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'unchecked', ?, ?)",
        (proxy_id, final_name, clean_proto, clean_host, int(port), clean_user, encrypt(clean_pass), ts, ts),
    )
    return proxy_id


@router.get("/api/v1/proxies")
def list_proxies():
    with db.session() as conn:
        rows = conn.execute(
            "SELECT px.*, (SELECT COUNT(*) FROM profiles p WHERE p.proxy_id = px.id) AS used_by "
            "FROM proxies px ORDER BY px.created_at DESC"
        ).fetchall()
    data = []
    for row in rows:
        item = serialize_proxy(row)
        item["used_by"] = row["used_by"]
        data.append(item)
    return {"data": data}


@router.post("/api/v1/proxies", status_code=201)
def create_proxy(payload: ProxyCreate):
    if payload.protocol not in ("http", "https", "socks5"):
        raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "协议必须是 http/https/socks5"})
    proxy_id = new_id("px")
    ts = db.now()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO proxies(id, name, protocol, host, port, username, password, "
            "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'unchecked', ?, ?)",
            (proxy_id, payload.name, payload.protocol, payload.host, payload.port,
             payload.username, encrypt(payload.password), ts, ts),
        )
    db.log("proxy.create", proxy_id, {"name": payload.name})
    return {"data": {"id": proxy_id, "name": payload.name, "status": "unchecked"}}


@router.post("/api/v1/proxies/bulk")
def bulk_create_proxies(payload: Any = Body(default=None)):
    """Import up to 500 proxy rows and report individual failures without exposing credentials."""
    items = payload.get("proxies") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise HTTPException(422, detail={"code": "INVALID_PAYLOAD", "message": "proxies 不能为空"})
    if len(items) > 500:
        raise HTTPException(422, detail={"code": "PROXY_BATCH_LIMIT", "message": "每次最多导入 500 条代理"})
    created, skipped = [], []
    ts = db.now()
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = set()
        for row in conn.execute("SELECT protocol, host, port FROM proxies"):
            try:
                host = normalize_host(row["host"])
            except ValueError:
                continue
            existing.add((row["protocol"], host, row["port"]))
        for index, item in enumerate(items, start=1):
            line = item.get("line") if isinstance(item, dict) else None
            if type(line) is not int or line < 1:
                line = index
            try:
                values = _bulk_proxy_fields(item)
            except ValueError as exc:
                skipped.append({"line": line, "status": "invalid", "reason": str(exc)})
                continue
            key = (values["protocol"], values["host"], values["port"])
            if key in existing:
                skipped.append({"line": line, "status": "duplicate", "reason": "已存在"})
                continue
            proxy_id = new_id("px")
            conn.execute(
                "INSERT INTO proxies(id, name, protocol, host, port, username, password, "
                "status, created_at, updated_at) VALUES (:id, :name, :protocol, :host, :port, "
                ":username, :password, 'unchecked', :ts, :ts)",
                {**values, "id": proxy_id, "ts": ts,
                 "password": encrypt(values["password"])},
            )
            existing.add(key)
            created.append({"id": proxy_id, "name": values["name"], "line": line})
    if created:
        db.log("proxy.bulk_create", None, {"count": len(created)})
    return {"data": {"created": len(created), "items": created, "skipped": skipped}}


@router.patch("/api/v1/proxies/{proxy_id}")
def update_proxy(proxy_id: str, payload: ProxyUpdate):
    fields = payload.model_dump(exclude_unset=True)
    if "password" in fields:
        fields["password"] = encrypt(fields["password"])
    if fields:
        fields["updated_at"] = db.now()
        fields["status"] = "unchecked"
        assignments = ", ".join(f"{k}=?" for k in fields)
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
            if row is None:
                raise HTTPException(404, detail={"code": "PROXY_NOT_FOUND", "message": "代理不存在"})
            endpoint_changed = any(k in fields and fields[k] != row[k] for k in
                                   ("host", "port", "protocol", "username", "password"))
            if endpoint_changed and _chromium_proxy_in_use(conn, proxy_id):
                try:
                    chromium_proxy_server({**dict(row), **fields})
                except ValueError as exc:
                    raise HTTPException(422, detail={"code": "INVALID_CHROMIUM_PROXY", "message": str(exc)}) from exc
                if conn.execute(
                    "SELECT 1 FROM profiles WHERE proxy_id=? AND status='running'",
                    (proxy_id,),
                ).fetchone():
                    raise HTTPException(409, detail={"code": "PROFILE_RUNNING", "message": "请先关闭使用此代理的浏览器窗口"})
            conn.execute(f"UPDATE proxies SET {assignments} WHERE id=?", (*fields.values(), proxy_id))
    return {"data": {"id": proxy_id}}


@router.delete("/api/v1/proxies/{proxy_id}")
def delete_proxy(proxy_id: str):
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if _chromium_proxy_in_use(conn, proxy_id):
            raise HTTPException(409, detail={
                "code": "PROXY_IN_USE", "message": "请先解绑使用此代理的环境。回收站内的环境可先恢复后解绑。",
            })
        conn.execute("UPDATE profiles SET proxy_id=NULL WHERE proxy_id=?", (proxy_id,))
        conn.execute("DELETE FROM proxies WHERE id=?", (proxy_id,))
    return {"data": {"id": proxy_id, "deleted": True}}


@router.post("/api/v1/proxies/{proxy_id}/check")
def check_proxy(proxy_id: str, channel: str | None = None):
    with db.session() as conn:
        row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "PROXY_NOT_FOUND", "message": "代理不存在"})
    result = proxy_checker.check_and_save(dict(row), channel=channel)
    db.log("proxy.check", proxy_id, {"status": result["status"]})
    return {"data": result}


@router.post("/api/v1/proxies/parse")
def parse_proxy_input(payload: ProxyParseRequest):
    try:
        parsed = proxy_parser.parse_proxy_text(payload.text)
    except proxy_parser.ProxyParseError as exc:
        raise HTTPException(422, detail={"code": "INVALID_PROXY_TEXT", "message": str(exc)}) from exc
    return {"data": parsed}


@router.post("/api/v1/proxies/test")
def test_proxy_endpoint(payload: ProxyTestRequest):
    if payload.text and payload.text.strip() and not payload.host:
        try:
            parsed = proxy_parser.parse_proxy_text(payload.text)
        except proxy_parser.ProxyParseError as exc:
            raise HTTPException(422, detail={"code": "INVALID_PROXY_TEXT", "message": str(exc)}) from exc
        protocol = parsed["protocol"]
        host = parsed["host"]
        port = parsed["port"]
        username = parsed["username"]
        password = parsed["password"]
    else:
        if not payload.host or not payload.port:
            raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "请填写代理主机和端口"})
        protocol = (payload.protocol or "http").strip().lower()
        if protocol == "socks5h":
            protocol = "socks5"
        if protocol not in ("http", "https", "socks5"):
            raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "协议必须是 http/https/socks5"})
        try:
            host = normalize_host(payload.host)
        except ValueError as exc:
            raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": str(exc)}) from exc
        port = int(payload.port)
        username = (payload.username or "").strip() or None
        password = payload.password if payload.password else None

    result = proxy_checker.check_proxy(
        protocol,
        host,
        port,
        username,
        encrypt(password) if password else None,
        channel=payload.channel,
    )
    return {"data": result}


@router.get("/api/v1/network/direct-ip")
def get_direct_ip(refresh: bool = False, channel: str = "ipinfo"):
    if not refresh and not bool(db.get_setting("direct_ip_probe_enabled", True)):
        return {
            "data": {
                "status": "disabled",
                "disabled": True,
                "exit_ip": None,
                "country": None,
                "region": None,
                "city": None,
                "timezone": None,
                "locale": None,
                "latitude": None,
                "longitude": None,
                "latency_ms": None,
                "error": None,
            }
        }
    return {"data": proxy_checker.check_direct_ip(channel=channel, force_refresh=refresh)}


@router.get("/api/v1/network/system-proxy")
def get_system_proxy(probe: bool = False, channel: str = "ipinfo"):
    if probe:
        return {"data": proxy_checker.check_system_proxy(channel=channel)}
    sys_proxy = proxy_checker._system_proxy_url()
    from ..core import proxy_settings

    return {
        "data": {
            "configured": bool(sys_proxy),
            "system_proxy": proxy_settings.redact_proxy_url(sys_proxy),
        }
    }


@router.put("/api/v1/profiles/{profile_id}/proxy")
def assign_profile_proxy(profile_id: str, payload: ProfileProxyAssignRequest):
    check_res: dict[str, Any] | None = None
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        profile = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if profile is None:
            raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": "环境不存在"})
        if profile["status"] == "running" or launcher._active_session(conn, profile_id):
            raise HTTPException(409, detail={"code": "PROFILE_RUNNING", "message": "请先关闭该浏览器窗口再修改代理"})

        if payload.mode == "direct":
            target_proxy_id = None
        elif payload.mode == "pool":
            if not payload.proxy_id:
                target_proxy_id = None
            else:
                px = conn.execute("SELECT * FROM proxies WHERE id=?", (payload.proxy_id,)).fetchone()
                if px is None:
                    raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "所选代理不存在"})
                try:
                    chromium_proxy_server(px)
                except ValueError as exc:
                    raise HTTPException(422, detail={"code": "INVALID_CHROMIUM_PROXY", "message": str(exc)}) from exc
                target_proxy_id = payload.proxy_id
        else:
            if payload.text and payload.text.strip() and not payload.host:
                try:
                    parsed = proxy_parser.parse_proxy_text(payload.text)
                except proxy_parser.ProxyParseError as exc:
                    raise HTTPException(422, detail={"code": "INVALID_PROXY_TEXT", "message": str(exc)}) from exc
                target_proxy_id = _upsert_custom_proxy(
                    conn,
                    name=payload.name or parsed["name"],
                    protocol=parsed["protocol"],
                    host=parsed["host"],
                    port=parsed["port"],
                    username=parsed["username"],
                    password=parsed["password"],
                )
            else:
                if not payload.host or not payload.port:
                    raise HTTPException(422, detail={"code": "INVALID_PROXY", "message": "请填写代理主机和端口"})
                target_proxy_id = _upsert_custom_proxy(
                    conn,
                    name=payload.name,
                    protocol=payload.protocol,
                    host=payload.host,
                    port=int(payload.port),
                    username=payload.username,
                    password=payload.password,
                )

        conn.execute(
            "UPDATE profiles SET proxy_id=?, updated_at=? WHERE id=?",
            (target_proxy_id, db.now(), profile_id),
        )

    if target_proxy_id and payload.auto_check:
        with db.session() as conn:
            px_row = conn.execute("SELECT * FROM proxies WHERE id=?", (target_proxy_id,)).fetchone()
        if px_row is not None and (payload.mode == "custom" or px_row["status"] == "unchecked"):
            check_res = proxy_checker.check_and_save(dict(px_row), channel=payload.channel)

    db.log("profile.proxy_assign", profile_id, {"mode": payload.mode, "proxy_id": target_proxy_id})
    updated = get_profile_row(profile_id)
    return {"data": {"profile": serialize_profile(updated), "check": check_res}}


@router.post("/api/v1/profiles/{profile_id}/align-proxy")
def align_profile_proxy(profile_id: str):
    with db.session() as conn:
        profile = conn.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if profile is None:
            raise HTTPException(404, detail={"code": "PROFILE_NOT_FOUND", "message": "环境不存在"})
        if not profile["proxy_id"]:
            raise HTTPException(422, detail={"code": "NO_PROXY", "message": "环境未绑定代理"})
        proxy = conn.execute("SELECT * FROM proxies WHERE id=?", (profile["proxy_id"],)).fetchone()
    if proxy is None:
        raise HTTPException(422, detail={"code": "PROXY_FAILED", "message": "绑定的代理不存在"})
    result = proxy_checker.check_and_save(dict(proxy))
    if result["status"] in ("failed", "mismatch"):
        raise HTTPException(422, detail={
            "code": "PROXY_UNAVAILABLE",
            "message": result.get("error") or "代理不可用",
        })
    timezone_val = result.get("timezone") or geoip.timezone_for_country(result.get("country"))
    language = geoip.locale_for_country(result.get("country"), result.get("locale"))
    if not timezone_val or not language:
        raise HTTPException(422, detail={
            "code": "GEOIP_UNAVAILABLE",
            "message": "代理出口地区缺少可用的时区或语言",
        })
    with db.session() as conn:
        conn.execute(
            "UPDATE profiles SET browser_timezone=?, browser_language=?, locale_auto=1, updated_at=? WHERE id=?",
            (timezone_val, language, db.now(), profile_id),
        )
    db.log("profile.align_proxy", profile_id,
           {"country": result.get("country"), "timezone": timezone_val, "language": language})
    return {"data": {
        "profile_id": profile_id,
        "country": result.get("country"),
        "exit_ip": result.get("exit_ip"),
        "latitude": result.get("latitude"),
        "longitude": result.get("longitude"),
        "browser_timezone": timezone_val,
        "browser_language": language,
    }}


@router.post("/api/v1/proxies/check-batch")
def check_proxies(payload: dict[str, Any]):
    ids = payload.get("ids") or []
    workers = int(db.get_setting("batch_concurrency", 5))

    def run(proxy_id: str) -> dict:
        with db.session() as conn:
            row = conn.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
        if row is None:
            return {"id": proxy_id, "status": "failed", "error": "not found"}
        return proxy_checker.check_and_save(dict(row))

    if not ids:
        return {"data": []}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return {"data": list(pool.map(run, ids))}


@router.get("/api/v1/proxies/conflicts")
def list_proxy_conflicts():
    """Detect same-platform profiles sharing a proxy or identical exit IP (anti-association guard)."""
    with db.session() as conn:
        proxy_rows = conn.execute("SELECT id, name, exit_ip FROM proxies").fetchall()
        proxies = {r["id"]: {"id": r["id"], "name": r["name"], "exit_ip": (r["exit_ip"] or "").strip()} for r in proxy_rows}
        profiles = conn.execute(
            "SELECT id, name, proxy_id, social_platform FROM profiles WHERE COALESCE(proxy_id, '') != ''"
        ).fetchall()

    # Group by (platform, ip_or_proxy_key)
    buckets: dict[tuple[str, str], list[dict[str, str]]] = {}
    for p in profiles:
        pid = p["proxy_id"]
        if pid not in proxies:
            continue
        raw_plats = [
            social_accounts.normalize_platform(x)
            for x in str(p["social_platform"] or "").split(",")
            if x.strip()
        ]
        plats = [x for x in raw_plats if x and x != "custom"]
        if not plats:
            continue
        exit_ip = proxies[pid]["exit_ip"]
        net_key = f"ip:{exit_ip}" if exit_ip else f"proxy:{pid}"
        for plat in plats:
            buckets.setdefault((plat, net_key), []).append(
                {"id": p["id"], "name": p["name"], "proxy_id": pid, "exit_ip": exit_ip}
            )

    conflicts: list[dict[str, Any]] = []
    by_proxy: dict[str, list[dict[str, Any]]] = {}
    for (plat, net_key), members in buckets.items():
        if len(members) < 2:
            continue
        proxy_ids = sorted({m["proxy_id"] for m in members})
        exit_ip = members[0]["exit_ip"]
        item = {
            "platform": plat,
            "platform_label": social_accounts.SOCIAL_PLATFORMS.get(plat, {}).get("label", plat),
            "net_key": net_key,
            "exit_ip": exit_ip,
            "proxy_ids": proxy_ids,
            "profiles": [{"id": m["id"], "name": m["name"], "proxy_id": m["proxy_id"]} for m in members],
        }
        conflicts.append(item)
        for px_id in proxy_ids:
            by_proxy.setdefault(px_id, []).append(item)
    return {"data": {"conflicts": conflicts, "by_proxy": by_proxy}}
