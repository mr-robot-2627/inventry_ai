"""Live Meta WhatsApp Cloud API webhook server for Kirana Uncle AI."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import sys
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.orchestrator import KiranaAgent  # noqa: E402
from config import (  # noqa: E402
    get_admin_master_key,
    get_whatsapp_app_secret,
    get_whatsapp_verify_token,
    get_whatsapp_webhook_host,
    get_whatsapp_webhook_port,
)
from db.seed_data import seed_database  # noqa: E402
from mcp_server import tools as db_tools  # noqa: E402
from utils.khata_parser import parse_khata_command  # noqa: E402
from utils.voice import transcribe_voice_audio  # noqa: E402
from utils.whatsapp_api import (  # noqa: E402
    download_whatsapp_media,
    is_whatsapp_configured,
    mark_whatsapp_message_read,
    send_whatsapp_document,
    send_whatsapp_text,
    verify_webhook_signature,
    whatsapp_id_from_phone,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

AGENT = KiranaAgent()
_SEEN_IDS_QUEUE: deque[str] = deque(maxlen=500)
_SEEN_IDS_SET: set[str] = set()
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _is_duplicate_message_id(msg_id: str) -> bool:
    mid = (msg_id or "").strip()
    if not mid:
        return False
    if mid in _SEEN_IDS_SET:
        return True
    if len(_SEEN_IDS_QUEUE) == _SEEN_IDS_QUEUE.maxlen:
        oldest = _SEEN_IDS_QUEUE.popleft()
        _SEEN_IDS_SET.discard(oldest)
    _SEEN_IDS_QUEUE.append(mid)
    _SEEN_IDS_SET.add(mid)
    return False


def extract_whatsapp_events(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Parse Meta WhatsApp Cloud API webhook JSON into normalized incoming message events."""
    events: list[dict[str, str]] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            contacts = {
                str(c.get("wa_id") or ""): str(((c.get("profile") or {}).get("name") or "")).strip()
                for c in (value.get("contacts") or [])
            }
            for msg in value.get("messages") or []:
                from_phone = str(msg.get("from") or "").strip()
                if not from_phone:
                    continue
                msg_type = str(msg.get("type") or "").strip().lower()
                text_body = ""
                media_id = ""
                caption = ""
                if msg_type == "text":
                    text_body = str(((msg.get("text") or {}).get("body") or "")).strip()
                elif msg_type == "audio":
                    audio_obj = msg.get("audio") or {}
                    media_id = str(audio_obj.get("id") or "").strip()
                elif msg_type == "button":
                    text_body = str(((msg.get("button") or {}).get("text") or "")).strip()
                elif msg_type == "interactive":
                    inter = msg.get("interactive") or {}
                    b_reply = inter.get("button_reply") or inter.get("list_reply") or {}
                    text_body = str(b_reply.get("title") or b_reply.get("id") or "").strip()

                events.append(
                    {
                        "message_id": str(msg.get("id") or "").strip(),
                        "from_phone": from_phone,
                        "contact_name": contacts.get(from_phone, ""),
                        "msg_type": msg_type,
                        "text_body": text_body,
                        "media_id": media_id,
                        "caption": caption,
                    }
                )
    return events


async def _handle_whatsapp_command(uid: str, text: str) -> str | None:
    """Handle explicit slash commands on WhatsApp; return None for normal conversation."""
    parts = text.strip().split()
    cmd = parts[0].lower()
    args = parts[1:]

    if cmd in ("/start", "/help"):
        is_admin = db_tools.is_admin_user(uid)
        role = "Master Admin" if is_admin else "Customer"
        hist = db_tools.get_customer_history(uid, limit=1)
        cust = hist["customer"]
        if is_admin:
            note = (
                "Master Admin Mode is active. Ask anything about orders, revenue, stock, customers, or invoices!"
            )
        elif hist["missing_profile_fields"]:
            note = (
                "Before placing an order, please share your Full Name, 10-digit Phone Number, "
                "and Exact Delivery Address (house/flat no., street, landmark, pincode)."
            )
        else:
            note = (
                f"Welcome back, {cust.get('name')}! Delivery address:\n"
                f"{cust.get('address')}\nPhone: {cust.get('phone')}"
            )
        admin_help = (
            "\nAdmin commands: /orders, /invoice <id_or_name>, /khata [entry], /status <id> <status>, "
            "/restock <item> <qty>, /model, /setmodel <id>, /lang <mode>, /lock"
            if is_admin
            else ("\nAdmin? Use /unlock <master_key>" if get_admin_master_key() else "")
        )
        return (
            f"Hello! Welcome to Kirana Uncle AI on WhatsApp.\n"
            f"Send text or voice messages in English or Hinglish anytime!\n\n"
            f"{note}\n\n"
            f"Your WhatsApp ID: {uid} ({role})\n"
            f"Commands: /profile, /myid, /clear{admin_help}"
        )

    if cmd == "/myid":
        role = "Master Admin" if db_tools.is_admin_user(uid) else "Customer"
        return f"Your WhatsApp Channel ID is: {uid}\nRole: {role}"

    if cmd == "/unlock":
        if not args:
            return "Usage: /unlock <master_key>"
        res = db_tools.unlock_admin_with_master_key(uid, " ".join(args))
        if res.get("success"):
            return "Master Admin Mode UNLOCKED on WhatsApp! Use /lock to exit."
        return f"Unlock failed: {res.get('error')}"

    if cmd == "/lock":
        res = db_tools.lock_admin_session(uid)
        if res.get("admin"):
            return "Master key session cleared (your number is still in ADMIN_WHATSAPP_NUMBERS)."
        return "Admin session locked. Returned to Customer mode."

    if cmd == "/profile":
        h = db_tools.get_customer_history(uid, limit=1)
        c = h["customer"]
        missing = ", ".join(h["missing_profile_fields"]) or "None (Complete)"
        return (
            f"Your Profile:\n"
            f"- Name: {c.get('name') or 'Not set'}\n"
            f"- Phone: {c.get('phone') or 'Not set'}\n"
            f"- Address: {c.get('address') or 'Not set'}\n"
            f"- Preferred language: {c.get('preferred_language')}\n"
            f"- Missing fields: {missing}"
        )

    if cmd == "/clear":
        AGENT.clear_history(uid)
        return "Conversation history cleared. Your profile and order history remain saved."

    if cmd == "/model":
        cfg = db_tools.get_model_settings()
        return f"Active Groq model: {cfg['active_model']}\nFallback chain: {', '.join(cfg['fallback_models'])}"

    if cmd == "/setmodel":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can change the active AI model."
        if not args:
            return "Usage: /setmodel <model_id>"
        res = db_tools.set_active_model(" ".join(args))
        return (
            f"Active model updated to {res['active_model']}."
            if res.get("success")
            else f"Error: {res.get('error')}"
        )

    if cmd == "/lang":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can change store-wide language mode."
        if not args:
            return f"Current store language mode: {db_tools.get_language_mode()}"
        res = db_tools.set_language_mode(args[0])
        return (
            f"Language mode set to: {res['language_mode']}."
            if res.get("success")
            else f"Error: {res.get('error')}"
        )

    if cmd == "/orders":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can view all store orders."
        res = db_tools.list_orders(limit=10)
        if not res["orders"]:
            return "No orders placed yet."
        lines = ["Recent Orders:"]
        for o in res["orders"]:
            lines.append(
                f"- {o['order_id']} | {o['customer_name']} ({o['customer_phone'] or 'N/A'}) | "
                f"{o['status'].upper()} | ₹{o['total_amount']:.2f}"
            )
        return "\n".join(lines)

    if cmd == "/status":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can update order status."
        if len(args) < 2:
            return "Usage: /status <order_id> <confirmed|packed|out_for_delivery|delivered|cancelled>"
        res = db_tools.update_order_status(args[0], args[1], notify_customer=True)
        if res.get("success"):
            return f"Order {res['order_id']} updated: {res['old_status']} -> {res['new_status']}."
        return f"Error: {res.get('error')}"

    if cmd == "/restock":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can restock inventory."
        if len(args) < 2:
            return "Usage: /restock <item_name_or_sku> <qty>"
        try:
            qty = int(args[-1])
        except ValueError:
            return "Quantity must be a whole number."
        res = db_tools.restock_inventory_item(" ".join(args[:-1]), qty)
        if res.get("success"):
            return f"Restocked {res['name']}: {res['previous_stock']} -> {res['new_stock']}."
        return f"Error: {res.get('error')}"

    if cmd == "/invoice":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can request customer invoices."
        if not args:
            return "Usage: /invoice <order_id or customer name or phone>"
        query = " ".join(args)
        lookup = db_tools.find_customer_orders_and_invoices(query)
        if not lookup.get("success") or lookup["total_matching_orders"] == 0:
            return f"No orders matched '{query}'."
        if lookup["ambiguous"]:
            lines = [f"Multiple orders/customers matched '{query}'. Pick an exact Order ID with `/invoice <ORDER_ID>`:"]
            for c in lookup["customers"]:
                lines.append(f"\n* {c['name'] or c['telegram_id']} ({c['phone'] or 'N/A'})")
                for o in c["orders"]:
                    lines.append(f"  - {o['order_id']} | {o['status'].upper()} | ₹{o['total_amount']:.2f}")
            return "\n".join(lines)
        target_oid = lookup["customers"][0]["orders"][0]["order_id"]
        from utils.documents import generate_invoice_pdf

        pdf_path = generate_invoice_pdf(target_oid)
        ok, status_msg = send_whatsapp_document(uid, pdf_path, caption=f"Tax Invoice {target_oid}")
        if ok:
            return f"Sent PDF invoice for {target_oid}."
        return f"PDF generated at {pdf_path.name} (WhatsApp delivery status: {status_msg})."

    if cmd == "/khata":
        if not db_tools.is_admin_user(uid):
            return "Sorry, only store admins can access the Digital Khata."
        if not args:
            s = db_tools.khata_today_summary()
            return (
                f"Digital Khata Summary:\n"
                f"- Total Baaki (Due): ₹{s['total_outstanding_due']:,.2f} across {s['total_khata_accounts']} account(s)\n"
                f"- Aaj ki Bikri: ₹{s['credit_sales_today']:,.2f}\n"
                f"- Cash Collected Today: ₹{s['cash_collected_today']:,.2f}"
            )
        raw_arg = " ".join(args)
        parsed = parse_khata_command(raw_arg)
        if parsed.intent == "credit" and not parsed.error and parsed.customer_name:
            res = db_tools.khata_record_transaction(
                customer_name=parsed.customer_name,
                tx_type="credit",
                total_amount=parsed.total_amount,
                paid_amount=parsed.paid_amount,
                raw_input=raw_arg,
            )
            if res.get("success"):
                return (
                    f"Khata saved for {res['customer_name']}:\n"
                    f"Total: ₹{res['total_amount']:,.2f} | Paid: ₹{res['paid_amount']:,.2f} | "
                    f"New Baaki: ₹{res['balance_after']:,.2f}"
                )
            return f"Khata error: {res.get('error')}"
        if parsed.intent == "payment" and not parsed.error and parsed.customer_name:
            res = db_tools.khata_record_transaction(
                customer_name=parsed.customer_name,
                tx_type="payment",
                amount=parsed.amount,
                raw_input=raw_arg,
            )
            if res.get("success"):
                return (
                    f"Payment recorded for {res['customer_name']}:\n"
                    f"Received: ₹{res['paid_amount']:,.2f} | Remaining Baaki: ₹{res['balance_after']:,.2f}"
                )
            return f"Khata error: {res.get('error')}"
        bal = db_tools.khata_get_balance(parsed.customer_name or raw_arg)
        if not bal.get("success"):
            return str(bal.get("error"))
        lines = ["Khata Accounts:"]
        for acc in bal["accounts"]:
            lines.append(f"- {acc['customer_name']} ({acc['phone'] or 'no phone'}): ₹{acc['balance_due']:,.2f} due")
        return "\n".join(lines)

    return None


async def process_whatsapp_event(ev: dict[str, str]) -> str | None:
    """Process one normalized WhatsApp message event and send its WhatsApp reply."""
    msg_id = ev.get("message_id", "")
    if _is_duplicate_message_id(msg_id):
        return None

    uid = whatsapp_id_from_phone(ev["from_phone"])
    if not uid:
        return None

    await asyncio.to_thread(mark_whatsapp_message_read, msg_id)
    msg_type = ev.get("msg_type", "")

    if msg_type == "audio":
        media_id = ev.get("media_id", "")
        audio_bytes, fname, err = await asyncio.to_thread(download_whatsapp_media, media_id)
        if err or not audio_bytes:
            reply_txt = "Sorry, I couldn't download that voice note. Please type your message or resend it."
            await asyncio.to_thread(send_whatsapp_text, uid, reply_txt)
            return reply_txt
        tr = await asyncio.to_thread(transcribe_voice_audio, audio_bytes, filename=fname, mode="store")
        if not tr.get("success"):
            reply_txt = "Sorry, I couldn't hear that voice note clearly. Please type your message."
            await asyncio.to_thread(send_whatsapp_text, uid, reply_txt)
            return reply_txt
        transcript = str(tr["text"])
        agent_input = str(tr.get("agent_text") or transcript)
        result = await AGENT.handle_message(telegram_id=uid, user_message=agent_input)
        reply_txt = f'Heard: "{transcript}"\n\n{result.reply}'
        await asyncio.to_thread(send_whatsapp_text, uid, reply_txt)
        return reply_txt

    text = (ev.get("text_body") or "").strip()
    if not text:
        reply_txt = "I currently understand text and voice messages. Send your order or question in English or Hinglish!"
        await asyncio.to_thread(send_whatsapp_text, uid, reply_txt)
        return reply_txt

    if text.startswith("/"):
        cmd_reply = await _handle_whatsapp_command(uid, text)
        if cmd_reply is not None:
            await asyncio.to_thread(send_whatsapp_text, uid, cmd_reply)
            return cmd_reply

    try:
        result = await AGENT.handle_message(telegram_id=uid, user_message=text)
        reply_txt = result.reply
    except Exception as err:
        logger.exception("Error handling WhatsApp message from %s", uid)
        reply_txt = f"Sorry, we ran into a temporary issue while processing your request: {err}"

    await asyncio.to_thread(send_whatsapp_text, uid, reply_txt)
    return reply_txt


async def process_whatsapp_payload(payload: dict[str, Any]) -> list[str]:
    """Process all message events inside a webhook payload synchronously (used for tests & direct hooks)."""
    replies: list[str] = []
    for ev in extract_whatsapp_events(payload):
        rep = await process_whatsapp_event(ev)
        if rep is not None:
            replies.append(rep)
    return replies


async def health_endpoint(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "service": "kirana-whatsapp-webhook",
            "whatsapp_configured": is_whatsapp_configured(),
            "verify_token_set": bool(get_whatsapp_verify_token()),
            "app_secret_set": bool(get_whatsapp_app_secret()),
        }
    )


async def webhook_verify(request: Request) -> Response:
    mode = request.query_params.get("hub.mode", "")
    token = request.query_params.get("hub.verify_token", "")
    challenge = request.query_params.get("hub.challenge", "")
    expected = get_whatsapp_verify_token()

    if not expected:
        return PlainTextResponse("WHATSAPP_VERIFY_TOKEN is not configured in .env.", status_code=503)
    if mode == "subscribe" and hmac.compare_digest(token, expected):
        return PlainTextResponse(challenge, status_code=200)
    return PlainTextResponse("Verification failed.", status_code=403)


async def webhook_receive(request: Request) -> Response:
    raw_body = await request.body()
    sig = request.headers.get("X-Hub-Signature-256")
    if not verify_webhook_signature(raw_body, sig, get_whatsapp_app_secret()):
        return JSONResponse({"error": "Invalid webhook signature."}, status_code=403)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return JSONResponse({"error": "Malformed JSON payload."}, status_code=400)

    for ev in extract_whatsapp_events(payload):
        task = asyncio.create_task(process_whatsapp_event(ev))
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    return JSONResponse({"status": "accepted"}, status_code=200)


@asynccontextmanager
async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
    seed_database()
    yield


app = Starlette(
    routes=[
        Route("/health", health_endpoint, methods=["GET"]),
        Route("/webhook", webhook_verify, methods=["GET"]),
        Route("/webhook", webhook_receive, methods=["POST"]),
        Route("/", health_endpoint, methods=["GET"]),
    ],
    lifespan=_lifespan,
)


def main() -> None:
    seed_database()
    host = get_whatsapp_webhook_host()
    port = get_whatsapp_webhook_port()
    logger.info("Kirana Uncle AI WhatsApp webhook starting on http://%s:%s/webhook ...", host, port)
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
