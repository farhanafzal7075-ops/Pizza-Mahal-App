"""Starlette REST + WebSocket API for Pizza Mahal menu, live admin dashboard, visual ingestion, and WhatsApp orders."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from admin_auth import (
    ADMIN_COOKIE_NAME,
    TOKEN_TTL_SECONDS,
    clear_failed_logins,
    create_session_token,
    get_admin_route_path,
    is_authorized,
    is_https_request,
    is_rate_limited,
    record_failed_login,
    verify_password,
)
from database import (
    has_db_snapshot,
    is_postgres_enabled,
    list_orders_from_db,
    load_brand_asset,
    load_snapshot_from_db,
    save_brand_asset,
    save_order_to_db,
    save_snapshot_to_db,
)
from realtime import hub
from schemas import BranchUpdate, MenuItem, MenuItemUpsert, MenuSnapshot, OrderResponse, OrderSubmission
from visual_ingestion import extract_brand_identity, ingest_visual_inputs

BASE_DIR = Path(__file__).resolve().parent
SEED_DIR = BASE_DIR / "seed_inputs"
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
WRITABLE_DIR = Path("/tmp/pizza-mahal") if os.getenv("VERCEL") else BASE_DIR
SNAPSHOT_PATH = DATA_DIR / "menu_snapshot.json"
WRITABLE_SNAPSHOT_PATH = WRITABLE_DIR / "data" / "menu_snapshot.json"
ORDERS_LOG_PATH = WRITABLE_DIR / "data" / "orders.jsonl"
ADMIN_HTML_PATH = BASE_DIR / "admin_ui.html"


def _seed_brand_assets_to_db() -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    for fname in ("logo_dark.png", "logo_header.png"):
        fpath = STATIC_DIR / "brand" / fname
        if fpath.exists():
            save_brand_asset(fname, fpath.read_bytes(), "image/png", now_iso)


def ensure_snapshot() -> MenuSnapshot:
    """Load persisted menu snapshot from central DB (or fast-bootstrap from bundled JSON/seed)."""
    if has_db_snapshot():
        loaded = load_snapshot_from_db()
        if loaded is not None:
            return loaded

    for candidate in (WRITABLE_SNAPSHOT_PATH, SNAPSHOT_PATH):
        if candidate.exists():
            loaded = MenuSnapshot.model_validate_json(candidate.read_text(encoding="utf-8"))
            save_snapshot_to_db(loaded)
            _seed_brand_assets_to_db()
            return loaded

    snap = ingest_visual_inputs(
        pdf_path=SEED_DIR / "menu.pdf",
        logo_path=SEED_DIR / "logo.jpg",
        static_dir=WRITABLE_DIR / "static",
        snapshot_path=WRITABLE_SNAPSHOT_PATH,
        current_version=0,
    )
    save_snapshot_to_db(snap)
    for fname in ("logo_dark.png", "logo_header.png"):
        fpath = WRITABLE_DIR / "static" / "brand" / fname
        if fpath.exists():
            save_brand_asset(fname, fpath.read_bytes(), "image/png", snap.updatedAt)
    return snap


def _save_and_bump(snapshot: MenuSnapshot) -> MenuSnapshot:
    snapshot.version += 1
    snapshot.updatedAt = datetime.now(timezone.utc).isoformat()
    save_snapshot_to_db(snapshot)
    try:
        WRITABLE_SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        WRITABLE_SNAPSHOT_PATH.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
    except OSError:
        pass
    return snapshot


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or f"item-{uuid.uuid4().hex[:6]}"


NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _no_cache_json(data: object, status_code: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status_code, headers=NO_CACHE_HEADERS)


def _unauthorized() -> JSONResponse:
    return JSONResponse({"detail": "Admin authentication required."}, status_code=401)


def format_whatsapp_message(order: OrderSubmission, order_ref: str, branch_address: str) -> tuple[str, int]:
    """Build a crisp, itemized WhatsApp message and return (message_text, grand_total)."""
    total = sum(item.unitPrice * item.quantity for item in order.items)
    lines: list[str] = [
        "👑 *PIZZA MAHAL — NEW ORDER* 🍕",
        f"*Order Ref:* #{order_ref}",
        f"*Order Type:* {'Home Delivery 🛵' if order.deliveryType == 'delivery' else 'Self Pickup 🏪'}",
        "",
        "*━━━ ORDER ITEMS ━━━*",
    ]

    for idx, item in enumerate(order.items, start=1):
        line_total = item.unitPrice * item.quantity
        lines.append(f"{idx}. *{item.quantity}x {item.name} ({item.size})*")
        if item.flavor:
            lines.append(f"   • Flavor: {item.flavor}")
        if item.notes:
            lines.append(f"   • Note: {item.notes}")
        lines.append(f"   • Price: Rs. {line_total:,}")

    lines.extend(
        [
            "",
            "*━━━ BILL SUMMARY ━━━*",
            f"*Total Amount:* Rs. {total:,}",
            "",
            "*━━━ CUSTOMER DETAILS ━━━*",
            f"*Name:* {order.customerName.strip()}",
            f"*Phone:* {order.customerPhone.strip()}",
        ]
    )

    if order.deliveryType == "delivery":
        lines.append(f"*Address:* {(order.deliveryAddress or '').strip()}")
    else:
        lines.append(f"*Pickup Branch:* {branch_address}")

    if order.orderNotes and order.orderNotes.strip():
        lines.append(f"*Order Notes:* {order.orderNotes.strip()}")

    lines.extend(["", "_Sent via Pizza Mahal Mobile App_"])
    return "\n".join(lines), total


async def health(_: Request) -> JSONResponse:
    snapshot = ensure_snapshot()
    return _no_cache_json(
        {
            "status": "ok",
            "menuVersion": snapshot.version,
            "brand": snapshot.branch.brandName,
            "database": "postgresql" if is_postgres_enabled() else "sqlite",
        }
    )


async def get_brand_asset(request: Request) -> Response:
    """Serve dynamic brand logos stored in the central database (survives stateless cloud deploys)."""
    asset_name = request.path_params["asset_name"]
    stored = load_brand_asset(asset_name)
    if stored is not None:
        raw, content_type = stored
    else:
        fallback = STATIC_DIR / "brand" / Path(asset_name).name
        if not fallback.exists():
            return JSONResponse({"detail": "Brand asset not found."}, status_code=404)
        raw = fallback.read_bytes()
        content_type = "image/png"

    headers = (
        {"Cache-Control": "public, max-age=31536000, immutable"}
        if request.query_params.get("v")
        else NO_CACHE_HEADERS
    )
    return Response(content=raw, media_type=content_type, headers=headers)


async def admin_dashboard(_: Request) -> HTMLResponse:
    return HTMLResponse(ADMIN_HTML_PATH.read_text(encoding="utf-8"))


async def admin_session(request: Request) -> JSONResponse:
    return JSONResponse({"authenticated": is_authorized(request)})


async def admin_login(request: Request) -> JSONResponse:
    limited, retry_after = is_rate_limited(request)
    if limited:
        return JSONResponse(
            {"detail": f"Too many failed attempts. Try again in {retry_after}s."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    body = await request.json()
    password = str(body.get("password") or "")
    owner_key = str(body.get("ownerKey") or "")
    if not verify_password(password, owner_key):
        record_failed_login(request)
        return JSONResponse({"detail": "Invalid owner credentials."}, status_code=401)

    clear_failed_logins(request)
    token = create_session_token("owner")
    resp = JSONResponse({"authenticated": True, "token": token})
    resp.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=token,
        max_age=TOKEN_TTL_SECONDS,
        httponly=True,
        secure=is_https_request(request),
        samesite="strict",
    )
    return resp


async def admin_logout(_: Request) -> JSONResponse:
    resp = JSONResponse({"authenticated": False})
    resp.delete_cookie(ADMIN_COOKIE_NAME)
    return resp


async def admin_stats(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    snapshot = ensure_snapshot()
    return JSONResponse({"menuVersion": snapshot.version, "connectedClients": hub.client_count})


async def get_brand_config(_: Request) -> JSONResponse:
    snapshot = ensure_snapshot()
    return _no_cache_json(snapshot.branch.model_dump())


async def get_menu(_: Request) -> JSONResponse:
    snapshot = ensure_snapshot()
    return _no_cache_json(snapshot.model_dump())


async def get_menu_version(_: Request) -> JSONResponse:
    snapshot = ensure_snapshot()
    return _no_cache_json({"version": snapshot.version, "updatedAt": snapshot.updatedAt})


async def admin_create_item(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    payload = MenuItemUpsert.model_validate(await request.json())
    snapshot = ensure_snapshot()

    new_id = _slugify(payload.name)
    existing_ids = {i.id for i in snapshot.items}
    if new_id in existing_ids:
        new_id = f"{new_id}-{uuid.uuid4().hex[:4]}"

    image_val = payload.image.strip()
    if not image_val.startswith("/") and not image_val.startswith("http"):
        image_val = f"/static/menu_images/{image_val}"

    new_item = MenuItem(
        id=new_id,
        name=payload.name.strip(),
        categoryId=payload.categoryId,
        subCategory=payload.subCategory.strip(),
        description=payload.description.strip(),
        image=image_val,
        flavors=payload.flavors,
        prices=payload.prices,
        badge=payload.badge,
        isDeal=payload.isDeal or payload.categoryId == "deals",
        dealIncludes=payload.dealIncludes,
    )
    snapshot.items.insert(0, new_item)
    updated = _save_and_bump(snapshot)
    data = updated.model_dump()
    delivered = await hub.broadcast_snapshot(data, event="item_created")
    return _no_cache_json({**data, "broadcastClients": delivered}, status_code=201)


async def admin_update_item(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    item_id = request.path_params["item_id"]
    payload = MenuItemUpsert.model_validate(await request.json())
    snapshot = ensure_snapshot()

    idx = next((i for i, item in enumerate(snapshot.items) if item.id == item_id), None)
    if idx is None:
        return JSONResponse({"detail": "Menu item not found."}, status_code=404)

    image_val = payload.image.strip()
    if not image_val.startswith("/") and not image_val.startswith("http"):
        image_val = f"/static/menu_images/{image_val}"

    existing = snapshot.items[idx]
    snapshot.items[idx] = existing.model_copy(
        update={
            "name": payload.name.strip(),
            "categoryId": payload.categoryId,
            "subCategory": payload.subCategory.strip(),
            "description": payload.description.strip(),
            "image": image_val,
            "flavors": payload.flavors,
            "prices": payload.prices,
            "badge": payload.badge,
            "isDeal": payload.isDeal or payload.categoryId == "deals",
        }
    )
    updated = _save_and_bump(snapshot)
    data = updated.model_dump()
    delivered = await hub.broadcast_snapshot(data, event="item_updated")
    return _no_cache_json({**data, "broadcastClients": delivered})


async def admin_delete_item(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    item_id = request.path_params["item_id"]
    snapshot = ensure_snapshot()
    before = len(snapshot.items)
    snapshot.items = [item for item in snapshot.items if item.id != item_id]
    if len(snapshot.items) == before:
        return JSONResponse({"detail": "Menu item not found."}, status_code=404)

    updated = _save_and_bump(snapshot)
    data = updated.model_dump()
    delivered = await hub.broadcast_snapshot(data, event="item_deleted")
    return _no_cache_json({**data, "broadcastClients": delivered})


async def admin_update_branch(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    payload = BranchUpdate.model_validate(await request.json())
    snapshot = ensure_snapshot()
    clean_wa = re.sub(r"\D", "", payload.primaryWhatsApp)
    snapshot.branch = snapshot.branch.model_copy(
        update={
            "brandName": payload.brandName.strip(),
            "tagline": payload.tagline.strip(),
            "address": payload.address.strip(),
            "primaryPhone": payload.primaryPhone.strip(),
            "primaryWhatsApp": clean_wa,
            "secondaryPhone": payload.secondaryPhone.strip(),
        }
    )
    updated = _save_and_bump(snapshot)
    data = updated.model_dump()
    delivered = await hub.broadcast_snapshot(data, event="branch_updated")
    return _no_cache_json({**data, "broadcastClients": delivered})


async def admin_update_logo(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    snapshot = ensure_snapshot()
    form = await request.form()
    brand_logo = form.get("brand_logo")
    if brand_logo is None or not hasattr(brand_logo, "read"):
        return JSONResponse({"detail": "brand_logo file is required."}, status_code=422)

    logo_bytes = await brand_logo.read()
    if not logo_bytes:
        return JSONResponse({"detail": "Uploaded logo file is empty."}, status_code=422)

    uploads_dir = WRITABLE_DIR / "data" / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    logo_name = getattr(brand_logo, "filename", None) or "dynamic_logo.png"
    logo_path = uploads_dir / logo_name
    logo_path.write_bytes(logo_bytes)

    brand_out = WRITABLE_DIR / "static" / "brand"
    tokens, logo_paths = extract_brand_identity(logo_path, brand_out)
    now_iso = datetime.now(timezone.utc).isoformat()
    for fname in ("logo_dark.png", "logo_header.png"):
        fpath = brand_out / fname
        if fpath.exists():
            save_brand_asset(fname, fpath.read_bytes(), "image/png", now_iso)

    bust = int(time.time())
    snapshot.sourceLogo = logo_name
    snapshot.branch = snapshot.branch.model_copy(
        update={
            "logoPath": f"/api/v1/brand-assets/logo_dark.png?v={bust}",
            "headerLogoPath": f"/api/v1/brand-assets/logo_header.png?v={bust}",
            "theme": tokens,
        }
    )
    updated = _save_and_bump(snapshot)
    data = updated.model_dump()
    delivered = await hub.broadcast_snapshot(data, event="logo_updated")
    return _no_cache_json({**data, "broadcastClients": delivered})


async def ingest_brand_assets(request: Request) -> JSONResponse:
    """Accept multipart menu_pdf and/or brand_logo uploads and rebuild MenuSnapshot."""
    if not is_authorized(request):
        return _unauthorized()
    current = ensure_snapshot()
    form = await request.form()

    uploads_dir = WRITABLE_DIR / "data" / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    pdf_path = SEED_DIR / "menu.pdf"
    logo_path = SEED_DIR / "logo.jpg"

    menu_pdf = form.get("menu_pdf")
    if menu_pdf is not None and hasattr(menu_pdf, "read"):
        pdf_bytes = await menu_pdf.read()
        if pdf_bytes:
            pdf_path = uploads_dir / (getattr(menu_pdf, "filename", None) or "uploaded_menu.pdf")
            pdf_path.write_bytes(pdf_bytes)

    brand_logo = form.get("brand_logo")
    if brand_logo is not None and hasattr(brand_logo, "read"):
        logo_bytes = await brand_logo.read()
        if logo_bytes:
            logo_path = uploads_dir / (getattr(brand_logo, "filename", None) or "uploaded_logo.png")
            logo_path.write_bytes(logo_bytes)

    writable_static = WRITABLE_DIR / "static"
    snapshot = ingest_visual_inputs(
        pdf_path=pdf_path,
        logo_path=logo_path,
        static_dir=writable_static,
        snapshot_path=WRITABLE_SNAPSHOT_PATH,
        current_version=current.version,
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    for fname in ("logo_dark.png", "logo_header.png"):
        fpath = writable_static / "brand" / fname
        if fpath.exists():
            save_brand_asset(fname, fpath.read_bytes(), "image/png", now_iso)

    bust = int(time.time())
    snapshot.branch.logoPath = f"/api/v1/brand-assets/logo_dark.png?v={bust}"
    snapshot.branch.headerLogoPath = f"/api/v1/brand-assets/logo_header.png?v={bust}"
    save_snapshot_to_db(snapshot)
    try:
        WRITABLE_SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        WRITABLE_SNAPSHOT_PATH.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")
    except OSError:
        pass

    data = snapshot.model_dump()
    delivered = await hub.broadcast_snapshot(data, event="assets_ingested")
    return _no_cache_json({**data, "broadcastClients": delivered}, status_code=201)


async def admin_list_orders(request: Request) -> JSONResponse:
    if not is_authorized(request):
        return _unauthorized()
    orders = list_orders_from_db(limit=30)
    if orders:
        return _no_cache_json({"orders": orders})
    if not ORDERS_LOG_PATH.exists():
        return _no_cache_json({"orders": []})
    lines = ORDERS_LOG_PATH.read_text(encoding="utf-8").splitlines()
    orders = [json.loads(line) for line in reversed(lines[-30:]) if line.strip()]
    return _no_cache_json({"orders": orders})


async def create_order(request: Request) -> JSONResponse:
    """Validate order, persist order audit record, and return pre-filled WhatsApp links."""
    snapshot = ensure_snapshot()
    payload = await request.json()
    order = OrderSubmission.model_validate(payload)

    if order.deliveryType == "delivery" and not (order.deliveryAddress and order.deliveryAddress.strip()):
        return JSONResponse({"detail": "Delivery address is required for home delivery."}, status_code=422)

    order_ref = f"PM-{uuid.uuid4().hex[:5].upper()}"
    message, total = format_whatsapp_message(order, order_ref, snapshot.branch.address)
    encoded = quote(message, safe="")
    wa_number = snapshot.branch.primaryWhatsApp

    response = OrderResponse(
        orderRef=order_ref,
        totalAmount=total,
        whatsappNumber=wa_number,
        whatsappMessage=message,
        whatsappDeepLink=f"whatsapp://send?phone={wa_number}&text={encoded}",
        whatsappWebLink=f"https://wa.me/{wa_number}?text={encoded}",
    )

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    created_at = datetime.now(timezone.utc).isoformat()
    record = {
        "orderRef": order_ref,
        "createdAt": created_at,
        "totalAmount": total,
        "order": order.model_dump(),
    }
    save_order_to_db(order_ref, created_at, total, record)
    try:
        ORDERS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with ORDERS_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        pass

    return JSONResponse(response.model_dump(), status_code=201)


async def stream_menu_updates(request: Request) -> StreamingResponse:
    """Server-Sent Events (SSE) stream compatible with HTTPS serverless proxies."""

    async def event_gen():
        last_version = -1
        for _ in range(25):
            if await request.is_disconnected():
                break
            snap = ensure_snapshot()
            if snap.version != last_version:
                last_version = snap.version
                yield f"data: {json.dumps({'event': 'menu_updated', 'snapshot': snap.model_dump()})}\n\n"
            else:
                yield ": keepalive\n\n"
            await asyncio.sleep(2.0)

    return StreamingResponse(event_gen(), media_type="text/event-stream", headers=NO_CACHE_HEADERS)


async def ws_menu_updates(websocket: WebSocket) -> None:
    """Real-time WebSocket stream pushing MenuSnapshot updates to mobile & admin clients."""
    role = websocket.query_params.get("role", "mobile")
    await hub.connect(websocket, role=role)
    try:
        snapshot = ensure_snapshot()
        await websocket.send_text(
            json.dumps({"event": "connected", "snapshot": snapshot.model_dump(), "clients": hub.client_count})
        )
        await hub.broadcast_client_count()
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text(
                    json.dumps({"event": "pong", "version": ensure_snapshot().version, "clients": hub.client_count})
                )
    except WebSocketDisconnect:
        hub.disconnect(websocket)
        await hub.broadcast_client_count()
    except Exception:
        hub.disconnect(websocket)
        await hub.broadcast_client_count()


try:
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

app = Starlette(
    debug=False,
    routes=[
        Route("/health", health, methods=["GET"]),
        Route(get_admin_route_path(), admin_dashboard, methods=["GET"]),
        Route("/api/admin/session", admin_session, methods=["GET"]),
        Route("/api/admin/login", admin_login, methods=["POST"]),
        Route("/api/admin/logout", admin_logout, methods=["POST"]),
        Route("/api/admin/stats", admin_stats, methods=["GET"]),
        Route("/api/admin/items", admin_create_item, methods=["POST"]),
        Route("/api/admin/items/{item_id}", admin_update_item, methods=["PUT"]),
        Route("/api/admin/items/{item_id}", admin_delete_item, methods=["DELETE"]),
        Route("/api/admin/branch", admin_update_branch, methods=["PUT"]),
        Route("/api/admin/logo", admin_update_logo, methods=["POST"]),
        Route("/api/admin/orders", admin_list_orders, methods=["GET"]),
        Route("/api/admin/ingest-brand-assets", ingest_brand_assets, methods=["POST"]),
        Route("/api/v1/brand-config", get_brand_config, methods=["GET"]),
        Route("/api/v1/brand-assets/{asset_name}", get_brand_asset, methods=["GET"]),
        Route("/api/v1/menu", get_menu, methods=["GET"]),
        Route("/api/v1/menu/version", get_menu_version, methods=["GET"]),
        Route("/api/v1/menu/stream", stream_menu_updates, methods=["GET"]),
        Route("/api/v1/orders", create_order, methods=["POST"]),
        WebSocketRoute("/ws/menu", ws_menu_updates),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ],
    middleware=[
        Middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["*"],
            allow_headers=["*"],
        )
    ],
)
