"""Starlette REST & WebSocket backend for the Kirana Mobile Admin Expo app."""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.orchestrator import KiranaAgent  # noqa: E402
from config import (  # noqa: E402
    DEFAULT_GROQ_MODELS,
    get_admin_api_host,
    get_admin_api_port,
    get_admin_master_key,
)
from db.seed_data import seed_database  # noqa: E402
from interfaces.dashboard_data import (  # noqa: E402
    get_db_pulse_token,
    load_alerts_df,
    load_audit_df,
    load_customers_df,
    load_inventory_df,
    load_khata_accounts_df,
    load_khata_transactions_df,
    load_notifications_df,
    load_order_items_df,
    load_orders_df,
    load_stock_movements_df,
    load_top_products_df,
)
from mcp_server import tools as db_tools  # noqa: E402
from utils.documents import (  # noqa: E402
    export_catalog_template_csv,
    export_khata_balances_csv,
    export_khata_history_csv,
    export_orders_excel,
    get_invoice_pdf_bytes,
    import_products_csv,
)
from utils.khata_parser import parse_khata_command  # noqa: E402
from utils.voice import transcribe_voice_audio  # noqa: E402

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

AGENT = KiranaAgent()


def _extract_bearer_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.query_params.get("token") or "").strip()


def _authorize_token(token: str) -> Response | None:
    expected = get_admin_master_key()
    if not expected:
        return JSONResponse(
            {"error": "ADMIN_MASTER_KEY is not configured in .env."},
            status_code=503,
        )
    if not token or not hmac.compare_digest(token, expected):
        return JSONResponse({"error": "Unauthorized: invalid master key."}, status_code=401)
    return None


def _require_admin(request: Request) -> Response | None:
    return _authorize_token(_extract_bearer_token(request))


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def health(_request: Request) -> JSONResponse:
    store = db_tools.get_store_profile_settings()
    return JSONResponse(
        {
            "ok": True,
            "service": "kirana-mobile-admin-api",
            "master_key_configured": bool(get_admin_master_key()),
            "store_name": store["store_name"],
        }
    )


async def auth_verify(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return JSONResponse(
        {
            "ok": True,
            "store": db_tools.get_store_profile_settings(),
            "pulse": list(get_db_pulse_token()),
        }
    )


async def get_pulse(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return JSONResponse({"pulse": list(get_db_pulse_token())})


async def ws_live(websocket: WebSocket) -> None:
    expected = get_admin_master_key()
    token = (websocket.query_params.get("token") or "").strip()
    if not expected or not token or not hmac.compare_digest(token, expected):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    last_pulse = get_db_pulse_token()
    await websocket.send_json({"type": "pulse", "pulse": list(last_pulse)})
    try:
        while True:
            await asyncio.sleep(3.0)
            latest = get_db_pulse_token()
            if latest != last_pulse:
                last_pulse = latest
                await websocket.send_json({"type": "pulse", "pulse": list(latest)})
    except WebSocketDisconnect:
        return
    except Exception:
        return


# --- Stocks & Products ---


async def list_inventory(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    inv_df = load_inventory_df()
    total_skus = int(len(inv_df))
    total_units = int(inv_df["stock_qty"].sum()) if not inv_df.empty else 0
    low_count = (
        int(((inv_df["stock_qty"] > 0) & (inv_df["stock_qty"] <= inv_df["reorder_threshold"])).sum())
        if not inv_df.empty
        else 0
    )
    out_count = int((inv_df["stock_qty"] == 0).sum()) if not inv_df.empty else 0
    categories = sorted(inv_df["category"].dropna().unique().tolist()) if not inv_df.empty else []

    filtered = inv_df.copy()
    q = (request.query_params.get("q") or "").strip().lower()
    cat = (request.query_params.get("category") or "").strip()
    status = (request.query_params.get("status") or "").strip()
    if not filtered.empty:
        if q:
            mask = (
                filtered["name"].str.lower().str.contains(q, na=False)
                | filtered["sku"].str.lower().str.contains(q, na=False)
                | filtered["aliases"].str.lower().str.contains(q, na=False)
            )
            filtered = filtered[mask]
        if cat and cat.lower() != "all":
            filtered = filtered[filtered["category"] == cat]
        if status == "In stock":
            filtered = filtered[filtered["stock_qty"] > filtered["reorder_threshold"]]
        elif status == "Low stock":
            filtered = filtered[(filtered["stock_qty"] > 0) & (filtered["stock_qty"] <= filtered["reorder_threshold"])]
        elif status == "Out of stock":
            filtered = filtered[filtered["stock_qty"] == 0]

    return JSONResponse(
        {
            "kpis": {
                "active_products": total_skus,
                "total_units": total_units,
                "low_stock": low_count,
                "out_of_stock": out_count,
            },
            "categories": categories,
            "items": filtered.to_dict(orient="records"),
        }
    )


async def add_inventory(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    name = str(body.get("name") or "").strip()
    sku = str(body.get("sku") or "").strip()
    if not name or not sku:
        return JSONResponse({"success": False, "error": "name and sku are required."}, status_code=400)
    aliases_raw = body.get("aliases")
    if isinstance(aliases_raw, str):
        aliases = [a.strip() for a in aliases_raw.split(",") if a.strip()]
    elif isinstance(aliases_raw, list):
        aliases = [str(a).strip() for a in aliases_raw if str(a).strip()]
    else:
        aliases = None

    res = db_tools.add_inventory_item(
        name=name,
        sku=sku,
        category=str(body.get("category") or "general"),
        unit=str(body.get("unit") or "pack"),
        price=float(body.get("price") or 0),
        stock_qty=int(body.get("stock_qty") or 0),
        reorder_threshold=int(body.get("reorder_threshold") or 5),
        reorder_qty=int(body.get("reorder_qty") or 20),
        gst_rate=float(body.get("gst_rate") if body.get("gst_rate") is not None else 5.0),
        aliases=aliases,
    )
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def patch_inventory(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    item_id = request.path_params["item_id"]
    body = await _json_body(request)
    aliases = body.get("aliases")
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.split(",") if a.strip()]
    res = db_tools.update_product_details(
        item_id,
        name=body.get("name"),
        category=body.get("category"),
        unit=body.get("unit"),
        price=float(body["price"]) if "price" in body and body["price"] is not None else None,
        gst_rate=float(body["gst_rate"]) if "gst_rate" in body and body["gst_rate"] is not None else None,
        reorder_threshold=int(body["reorder_threshold"])
        if "reorder_threshold" in body and body["reorder_threshold"] is not None
        else None,
        reorder_qty=int(body["reorder_qty"]) if "reorder_qty" in body and body["reorder_qty"] is not None else None,
        aliases=aliases,
    )
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def adjust_inventory(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    item_id = request.path_params["item_id"]
    body = await _json_body(request)
    try:
        delta = int(body.get("delta") or 0)
    except (TypeError, ValueError):
        return JSONResponse({"success": False, "error": "delta must be a whole number."}, status_code=400)
    reason = str(body.get("reason") or ("Restock" if delta > 0 else "Stock removal"))
    res = db_tools.adjust_inventory_stock(item_id, delta, reason=reason, actor="mobile_admin")
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def remove_inventory(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    item_id = request.path_params["item_id"]
    hard = (request.query_params.get("hard") or "true").lower() in ("1", "true", "yes")
    res = db_tools.delete_inventory_item(item_id, hard_delete=hard)
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def import_inventory_csv(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    ctype = (request.headers.get("content-type") or "").lower()
    raw_bytes = b""
    if "multipart/form-data" in ctype:
        form = await request.form()
        try:
            up = form.get("file")
            if up is not None and hasattr(up, "read"):
                raw_bytes = await up.read()
        finally:
            await form.close()
    else:
        body = await _json_body(request)
        csv_text = str(body.get("csv_text") or "")
        raw_bytes = csv_text.encode("utf-8")
    if not raw_bytes:
        return JSONResponse({"added": 0, "errors": ["CSV file/content is empty."]}, status_code=400)
    return JSONResponse(import_products_csv(raw_bytes))


async def download_inventory_template(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return Response(
        export_catalog_template_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="kirana_catalog_template.csv"'},
    )


async def list_movements(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    limit = min(max(int(request.query_params.get("limit") or 80), 1), 200)
    return JSONResponse({"movements": load_stock_movements_df(limit=limit).to_dict(orient="records")})


# --- Orders, Status Toggles, PDF & Excel ---


async def list_orders_ep(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    orders_df = load_orders_df()
    total_orders = int(len(orders_df))
    pending_count = int(orders_df["status"].isin(["confirmed", "packed"]).sum()) if not orders_df.empty else 0
    out_count = int((orders_df["status"] == "out_for_delivery").sum()) if not orders_df.empty else 0
    delivered_count = int((orders_df["status"] == "delivered").sum()) if not orders_df.empty else 0
    net_revenue = float(orders_df[orders_df["status"] != "cancelled"]["total_amount"].sum()) if not orders_df.empty else 0.0

    filtered = orders_df.copy()
    status_f = (request.query_params.get("status") or "all").strip().lower()
    q = (request.query_params.get("q") or "").strip().lower()
    if not filtered.empty:
        if status_f and status_f != "all":
            filtered = filtered[filtered["status"] == status_f]
        if q:
            mask = (
                filtered["order_id"].str.lower().str.contains(q, na=False)
                | filtered["customer_name"].str.lower().str.contains(q, na=False)
                | filtered["phone"].str.lower().str.contains(q, na=False)
            )
            filtered = filtered[mask]

    top_df = load_top_products_df(limit=10)
    return JSONResponse(
        {
            "kpis": {
                "total_orders": total_orders,
                "confirmed_packed": pending_count,
                "out_for_delivery": out_count,
                "delivered": delivered_count,
                "net_revenue": round(net_revenue, 2),
            },
            "orders": filtered.to_dict(orient="records"),
            "top_products": top_df.to_dict(orient="records"),
        }
    )


async def export_orders_xlsx_ep(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    status_filter = (request.query_params.get("status") or "all").strip().lower()
    data = export_orders_excel(status_filter=status_filter)
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="kirana_orders_{status_filter}.xlsx"'},
    )


async def get_order_detail(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    oid = request.path_params["order_id"].strip()
    orders_df = load_orders_df()
    row_df = orders_df[orders_df["order_id"] == oid] if not orders_df.empty else orders_df
    if row_df.empty:
        return JSONResponse({"error": f"Order '{oid}' not found."}, status_code=404)
    items = load_order_items_df(oid).to_dict(orient="records")
    return JSONResponse({"order": row_df.iloc[0].to_dict(), "items": items})


async def set_order_status(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    oid = request.path_params["order_id"].strip()
    body = await _json_body(request)
    new_status = str(body.get("status") or "").strip()
    notify = bool(body.get("notify_customer", True))
    res = db_tools.update_order_status(oid, new_status, notify_customer=notify)
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def delete_order_ep(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    oid = request.path_params["order_id"].strip()
    restore = (request.query_params.get("restore_stock") or "true").lower() in ("1", "true", "yes")
    res = db_tools.delete_order(oid, restore_stock=restore)
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def download_order_pdf(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    oid = request.path_params["order_id"].strip()
    try:
        pdf_bytes = get_invoice_pdf_bytes(oid)
    except ValueError as err_nf:
        return JSONResponse({"error": str(err_nf)}, status_code=404)
    return Response(
        pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="invoice_{oid}.pdf"'},
    )


async def send_order_pdf_customer(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    oid = request.path_params["order_id"].strip()
    orders_df = load_orders_df()
    row_df = orders_df[orders_df["order_id"] == oid] if not orders_df.empty else orders_df
    if row_df.empty:
        return JSONResponse({"success": False, "error": f"Order '{oid}' not found."}, status_code=404)
    customer_tid = str(row_df.iloc[0]["telegram_id"])
    res = db_tools.send_invoice_pdf(oid, recipient_telegram_id=customer_tid)
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


# --- Digital Khata & Voice ---


async def get_khata(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return JSONResponse(
        {
            "summary": db_tools.khata_today_summary(),
            "accounts": load_khata_accounts_df().to_dict(orient="records"),
            "transactions": load_khata_transactions_df().to_dict(orient="records"),
        }
    )


async def parse_khata(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    text = str(body.get("text") or "").strip()
    parsed = parse_khata_command(text)
    if parsed.error or not parsed.intent:
        return JSONResponse({"success": False, "error": parsed.error or "Could not understand entry."}, status_code=400)

    res: dict[str, Any] = {
        "success": True,
        "intent": parsed.intent,
        "customer_name": parsed.customer_name,
        "total_amount": parsed.total_amount,
        "paid_amount": parsed.paid_amount,
        "amount": parsed.amount,
        "normalized_text": parsed.normalized_text,
    }
    if parsed.intent == "summary":
        res["summary"] = db_tools.khata_today_summary()
    elif parsed.intent == "query" and parsed.customer_name:
        res["balance"] = db_tools.khata_get_balance(parsed.customer_name)
    elif parsed.intent == "remind" and parsed.customer_name:
        res["reminder"] = db_tools.khata_prepare_whatsapp_reminder(parsed.customer_name)
    elif parsed.intent in ("credit", "payment") and parsed.customer_name:
        bal = db_tools.khata_get_balance(parsed.customer_name)
        if bal.get("success") and bal.get("ambiguous"):
            return JSONResponse(
                {
                    "success": False,
                    "ambiguous": True,
                    "error": "Multiple customers match that name.",
                    "matches": bal["accounts"],
                },
                status_code=409,
            )
        if bal.get("success") and bal.get("accounts"):
            res["customer_name"] = bal["accounts"][0]["customer_name"]
        elif parsed.intent == "payment":
            return JSONResponse({"success": False, "error": bal.get("error") or "Account not found."}, status_code=404)
    return JSONResponse(res)


async def create_khata_tx(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    res = db_tools.khata_record_transaction(
        customer_name=str(body.get("customer_name") or ""),
        tx_type=str(body.get("tx_type") or "credit"),
        total_amount=float(body.get("total_amount") or 0.0),
        paid_amount=float(body.get("paid_amount") or 0.0),
        amount=float(body.get("amount") or 0.0),
        phone=body.get("phone"),
        note=str(body.get("note") or ""),
        raw_input=str(body.get("raw_input") or ""),
    )
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def khata_reminder(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    name = (request.query_params.get("customer_name") or "").strip()
    res = db_tools.khata_prepare_whatsapp_reminder(name)
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def download_khata_balances_csv(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return Response(
        export_khata_balances_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="khata-balances.csv"'},
    )


async def download_khata_history_csv(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return Response(
        export_khata_history_csv(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="khata-history.csv"'},
    )


async def transcribe_voice_ep(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    mode = (request.query_params.get("mode") or "store").strip().lower()
    ctype = (request.headers.get("content-type") or "").lower()
    audio_bytes = b""
    filename = "mobile_voice.m4a"
    if "multipart/form-data" in ctype:
        form = await request.form()
        try:
            up = form.get("file")
            if up is not None and hasattr(up, "read"):
                audio_bytes = await up.read()
                filename = getattr(up, "filename", None) or filename
            if form.get("mode"):
                mode = str(form.get("mode")).strip().lower()
        finally:
            await form.close()
    else:
        body = await _json_body(request)
        b64 = str(body.get("audio_base64") or "").strip()
        if b64:
            audio_bytes = base64.b64decode(b64)
        filename = str(body.get("filename") or filename)
        if body.get("mode"):
            mode = str(body.get("mode")).strip().lower()

    tr = await asyncio.to_thread(transcribe_voice_audio, audio_bytes, filename=filename, mode=mode)
    return JSONResponse(tr, status_code=200 if tr.get("success") else 400)


# --- CRM, Alerts, Logs, Settings & Master AI Chat ---


async def list_customers(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return JSONResponse({"customers": load_customers_df().to_dict(orient="records")})


async def set_discount(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    tid = request.path_params["tid"]
    body = await _json_body(request)
    res = db_tools.set_customer_discount(tid, float(body.get("discount_pct") or 0.0))
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def list_alerts(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return JSONResponse({"alerts": load_alerts_df().to_dict(orient="records")})


async def restock_alert(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    res = db_tools.restock_inventory_item(
        str(body.get("item_query") or ""),
        int(body.get("add_qty") or 20),
        ack_alerts=True,
    )
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def list_notifications(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    chan = (request.query_params.get("channel") or "all").strip().lower()
    df = load_notifications_df()
    if not df.empty and chan and chan != "all":
        df = df[df["channel"] == chan]
    return JSONResponse({"notifications": df.to_dict(orient="records")})


async def list_audit_logs(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    return JSONResponse({"audit_logs": load_audit_df().to_dict(orient="records")})


async def get_settings(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    model_cfg = db_tools.get_model_settings()
    return JSONResponse(
        {
            "known_models": list(dict.fromkeys([*DEFAULT_GROQ_MODELS, *model_cfg["fallback_models"]])),
            "model_settings": model_cfg,
            "language_mode": db_tools.get_language_mode(),
            "store_profile": db_tools.get_store_profile_settings(),
        }
    )


async def put_model_settings(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    res = db_tools.set_active_model(
        str(body.get("active_model") or ""),
        body.get("fallback_models"),
    )
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def put_language_settings(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    res = db_tools.set_language_mode(str(body.get("language_mode") or ""))
    return JSONResponse(res, status_code=200 if res.get("success") else 400)


async def put_store_settings(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    res = db_tools.update_store_profile_settings(
        store_name=str(body.get("store_name") or "Kirana Mart"),
        store_address=str(body.get("store_address") or "Neighbourhood Store"),
        store_phone=str(body.get("store_phone") or ""),
        store_gstin=str(body.get("store_gstin") or ""),
    )
    return JSONResponse(res)


async def admin_chat(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    msg = str(body.get("message") or "").strip()
    session_id = str(body.get("session_id") or "mobile_admin").strip() or "mobile_admin"
    if not msg:
        return JSONResponse({"error": "message is required."}, status_code=400)
    try:
        res = await AGENT.handle_message(telegram_id=session_id, user_message=msg, force_admin=True)
        return JSONResponse(
            {
                "reply": res.reply,
                "model_used": res.model_used,
                "effective_language": res.effective_language,
                "fallback_events": res.fallback_events,
                "tool_calls_made": res.tool_calls_made,
            }
        )
    except Exception as err_chat:
        return JSONResponse({"error": str(err_chat)}, status_code=500)


async def admin_chat_clear(request: Request) -> Response:
    err = _require_admin(request)
    if err:
        return err
    body = await _json_body(request)
    session_id = str(body.get("session_id") or "mobile_admin").strip() or "mobile_admin"
    AGENT.clear_history(session_id)
    return JSONResponse({"ok": True})


@asynccontextmanager
async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
    seed_database()
    yield


app = Starlette(
    routes=[
        Route("/health", health, methods=["GET"]),
        Route("/api/auth/verify", auth_verify, methods=["POST"]),
        Route("/api/pulse", get_pulse, methods=["GET"]),
        WebSocketRoute("/ws/live", ws_live),
        Route("/api/inventory", list_inventory, methods=["GET"]),
        Route("/api/inventory", add_inventory, methods=["POST"]),
        Route("/api/inventory/movements", list_movements, methods=["GET"]),
        Route("/api/inventory/template.csv", download_inventory_template, methods=["GET"]),
        Route("/api/inventory/import-csv", import_inventory_csv, methods=["POST"]),
        Route("/api/inventory/{item_id}", patch_inventory, methods=["PATCH"]),
        Route("/api/inventory/{item_id}", remove_inventory, methods=["DELETE"]),
        Route("/api/inventory/{item_id}/adjust", adjust_inventory, methods=["POST"]),
        Route("/api/orders", list_orders_ep, methods=["GET"]),
        Route("/api/orders/export.xlsx", export_orders_xlsx_ep, methods=["GET"]),
        Route("/api/orders/{order_id}", get_order_detail, methods=["GET"]),
        Route("/api/orders/{order_id}", delete_order_ep, methods=["DELETE"]),
        Route("/api/orders/{order_id}/status", set_order_status, methods=["PATCH"]),
        Route("/api/orders/{order_id}/invoice.pdf", download_order_pdf, methods=["GET"]),
        Route("/api/orders/{order_id}/send-invoice", send_order_pdf_customer, methods=["POST"]),
        Route("/api/khata", get_khata, methods=["GET"]),
        Route("/api/khata/parse", parse_khata, methods=["POST"]),
        Route("/api/khata/transactions", create_khata_tx, methods=["POST"]),
        Route("/api/khata/reminder", khata_reminder, methods=["GET"]),
        Route("/api/khata/balances.csv", download_khata_balances_csv, methods=["GET"]),
        Route("/api/khata/history.csv", download_khata_history_csv, methods=["GET"]),
        Route("/api/voice/transcribe", transcribe_voice_ep, methods=["POST"]),
        Route("/api/customers", list_customers, methods=["GET"]),
        Route("/api/customers/{tid}/discount", set_discount, methods=["PATCH"]),
        Route("/api/alerts", list_alerts, methods=["GET"]),
        Route("/api/alerts/restock", restock_alert, methods=["POST"]),
        Route("/api/notifications", list_notifications, methods=["GET"]),
        Route("/api/audit-logs", list_audit_logs, methods=["GET"]),
        Route("/api/settings", get_settings, methods=["GET"]),
        Route("/api/settings/model", put_model_settings, methods=["PUT"]),
        Route("/api/settings/language", put_language_settings, methods=["PUT"]),
        Route("/api/settings/store", put_store_settings, methods=["PUT"]),
        Route("/api/admin/chat", admin_chat, methods=["POST"]),
        Route("/api/admin/chat/clear", admin_chat_clear, methods=["POST"]),
    ],
    lifespan=_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def main() -> None:
    seed_database()
    host = get_admin_api_host()
    port = get_admin_api_port()
    logger.info("Kirana Mobile Admin API starting on http://%s:%s ...", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
