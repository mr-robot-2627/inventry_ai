"""Live Telegram Bot interface for Kirana Uncle AI."""

from __future__ import annotations

import asyncio
import io
import logging
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update  # noqa: E402
from telegram.constants import ChatAction  # noqa: E402
from telegram.ext import (  # noqa: E402
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from agent.orchestrator import KiranaAgent  # noqa: E402
from config import get_admin_master_key, get_telegram_bot_token  # noqa: E402
from db.seed_data import seed_database  # noqa: E402
from mcp_server import tools as db_tools  # noqa: E402
from utils.documents import export_orders_excel, get_invoice_pdf_bytes  # noqa: E402
from utils.khata_parser import parse_khata_command  # noqa: E402
from utils.voice import MAX_AUDIO_BYTES, transcribe_voice_audio  # noqa: E402

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

AGENT = KiranaAgent()


async def _send_chunked_reply(message: Message, text: str) -> None:
    chunks = [text[i : i + 4000] for i in range(0, len(text), 4000)] or [""]
    for chunk in chunks:
        await message.reply_text(chunk)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    is_admin = db_tools.is_admin_user(uid)
    role = "Master Admin" if is_admin else "Customer"
    hist = db_tools.get_customer_history(uid, limit=1)
    cust = hist["customer"]
    missing = hist["missing_profile_fields"]

    if is_admin:
        onboarding_note = (
            "Master Admin Mode is active. You can ask anything about orders, revenue, stock, customers, "
            "or invoices directly in chat!"
        )
    elif missing:
        onboarding_note = (
            "Before we place an order, please share your Full Name, 10-digit Phone Number, "
            "and Exact Delivery Address (house/flat no., street, landmark, pincode)."
        )
    else:
        onboarding_note = (
            f"Welcome back, {cust.get('name')}! Your saved delivery address is:\n"
            f"{cust.get('address')}\nPhone: {cust.get('phone')}"
        )

    admin_help = (
        "\nAdmin commands: /orders, /export [status], /invoice <order_id or name>, /khata [entry or name], "
        "/status <order_id> <status>, /restock <item> <qty>, /model, /setmodel <model_id>, "
        "/lang <mode>, /lock"
        if is_admin
        else ("\nAdmin? Use /unlock <master_key>" if get_admin_master_key() else "")
    )
    await _send_chunked_reply(
        update.message,
        f"Hello! Welcome to Kirana Uncle AI.\n"
        f"You can message me in English or Hinglish, or send a voice message anytime!\n\n"
        f"{onboarding_note}\n\n"
        f"Your Telegram ID: {uid} ({role})\n"
        f"Commands: /profile, /myid, /clear{admin_help}",
    )


async def myid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    is_admin = db_tools.is_admin_user(uid)
    await _send_chunked_reply(
        update.message,
        f"Your Telegram ID: {uid}\nAdmin access: {'Yes (Master Admin)' if is_admin else 'No'}",
    )


async def unlock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not context.args:
        await _send_chunked_reply(update.message, "Usage: /unlock <ADMIN_MASTER_KEY>")
        return
    provided_key = " ".join(context.args).strip()
    try:
        # Remove user's secret message from chat if Telegram permits
        await update.message.delete()
    except Exception:
        pass
    res = db_tools.unlock_admin_with_master_key(uid, provided_key)
    if res.get("success"):
        await update.effective_chat.send_message(
            f"Master Admin Mode unlocked for {uid}. You can now ask anything, manage orders/stock, "
            "or use /orders, /export, /invoice <name_or_id>, /lock."
        )
    else:
        await update.effective_chat.send_message(f"Unlock failed: {res.get('error')}")


async def lock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    res = db_tools.lock_admin_session(uid)
    if res.get("admin"):
        await _send_chunked_reply(
            update.message,
            "Master key session cleared, though your Telegram ID is still configured in ADMIN_TELEGRAM_IDS.",
        )
    else:
        await _send_chunked_reply(update.message, "Admin session locked. Switched back to Customer mode.")


async def profile_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    hist = db_tools.get_customer_history(uid, limit=1)
    cust = hist["customer"]
    missing = hist["missing_profile_fields"]
    status_line = "Complete" if not missing else f"Incomplete (missing: {', '.join(missing)})"
    await _send_chunked_reply(
        update.message,
        f"Profile Status: {status_line}\n"
        f"Name: {cust.get('name') or 'Not set'}\n"
        f"Phone: {cust.get('phone') or 'Not set'}\n"
        f"Address: {cust.get('address') or 'Not set'}\n"
        f"Preferred Language: {cust.get('preferred_language') or 'english'}",
    )


async def clear_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    AGENT.clear_history(uid)
    pref = db_tools.get_customer_language(uid)
    msg = (
        "Ji Bhaiya, aapki chat memory clear kar di gayi hai!"
        if pref == "hinglish"
        else "Your conversation history has been cleared!"
    )
    await _send_chunked_reply(update.message, msg)


async def model_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can view or change the AI model.")
        return
    cfg = db_tools.get_model_settings()
    await _send_chunked_reply(
        update.message,
        f"Active model: {cfg['active_model']}\n"
        f"Fallback chain: {', '.join(cfg['fallback_models'])}\n\n"
        f"Change with: /setmodel <model_id>",
    )


async def setmodel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can change the AI model.")
        return
    if not context.args:
        await _send_chunked_reply(update.message, "Usage: /setmodel <model_id>")
        return
    new_model = " ".join(context.args).strip()
    res = db_tools.set_active_model(new_model)
    if res.get("success"):
        await _send_chunked_reply(
            update.message,
            f"Active model updated to {res['active_model']}.\n"
            f"Fallback chain: {', '.join(res['fallback_models'])}",
        )
    else:
        await _send_chunked_reply(update.message, f"Error: {res.get('error')}")


async def lang_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can change reply language mode.")
        return
    if not context.args:
        cur = db_tools.get_language_mode()
        await _send_chunked_reply(
            update.message,
            f"Current language mode: {cur}\n"
            f"Options: auto_per_user, english_only, hinglish_only\n"
            f"Usage: /lang auto_per_user",
        )
        return
    res = db_tools.set_language_mode(context.args[0])
    if res.get("success"):
        await _send_chunked_reply(update.message, f"Store language mode updated to {res['language_mode']}.")
    else:
        await _send_chunked_reply(update.message, f"Error: {res.get('error')}")


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can export orders.")
        return
    status_filter = context.args[0].strip().lower() if context.args else "all"
    try:
        xlsx_bytes = export_orders_excel(status_filter=status_filter)
        filename = f"kirana_orders_{status_filter}.xlsx"
        await update.message.reply_document(
            document=io.BytesIO(xlsx_bytes),
            filename=filename,
            caption=f"Store orders Excel export (filter: {status_filter}).",
        )
    except Exception as err:
        await _send_chunked_reply(update.message, f"Export failed: {err}")


async def _send_pdf_to_message(message: Message, order_id: str, caption_prefix: str = "Tax invoice") -> None:
    pdf_bytes = get_invoice_pdf_bytes(order_id)
    await message.reply_document(
        document=io.BytesIO(pdf_bytes),
        filename=f"invoice_{order_id}.pdf",
        caption=f"{caption_prefix}: {order_id}",
    )


async def invoice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can download order invoices.")
        return
    if not context.args:
        await _send_chunked_reply(update.message, "Usage: /invoice <order_id or customer name or phone>")
        return

    query = " ".join(context.args).strip()
    # Direct Order ID lookup
    if query.upper().startswith("ORD-"):
        oid = query.upper()
        try:
            await _send_pdf_to_message(update.message, oid)
            return
        except Exception as err:
            await _send_chunked_reply(update.message, f"Could not generate invoice for {oid}: {err}")
            return

    # Search by Customer Name / Phone / Partial Order ID
    lookup = db_tools.find_customer_orders_and_invoices(query)
    customers = lookup.get("customers", [])
    if not customers:
        await _send_chunked_reply(update.message, f"No customers or orders matched '{query}'.")
        return

    if len(customers) == 1 and len(customers[0]["orders"]) == 1:
        cust = customers[0]
        ord_info = cust["orders"][0]
        try:
            await _send_pdf_to_message(
                update.message,
                ord_info["order_id"],
                caption_prefix=f"Invoice for {cust['full_name']} ({cust['phone'] or 'N/A'})",
            )
        except Exception as err:
            await _send_chunked_reply(update.message, f"Invoice error: {err}")
        return

    # Multiple customers sharing a name OR multiple orders -> show full names & interactive buttons
    lines = [f"Found {lookup['total_matching_orders']} order(s) across {len(customers)} customer(s) for '{query}':\n"]
    buttons: list[list[InlineKeyboardButton]] = []
    for cust in customers:
        lines.append(
            f"Customer: {cust['full_name']} | Phone: {cust['phone'] or 'N/A'}\n"
            f"Address: {cust['delivery_address'] or 'N/A'}"
        )
        for o in cust["orders"]:
            lines.append(
                f"  - {o['order_id']} [{o['status']}] ₹{o['total_amount']:.2f} ({o['created_at']})\n"
                f"    Items: {o['items_summary']}"
            )
            buttons.append(
                [
                    InlineKeyboardButton(
                        f"PDF: {o['order_id']} - {cust['full_name']} (₹{o['total_amount']:.0f})",
                        callback_data=f"invoice:{o['order_id']}",
                    )
                ]
            )
        lines.append("")
    lines.append("Tap a button below or send `/invoice <ORDER_ID>` to download.")
    await update.message.reply_text(
        "\n".join(lines)[:4000],
        reply_markup=InlineKeyboardMarkup(buttons[:20]),
    )


async def invoice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not update.effective_user:
        return
    await query.answer()
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await query.edit_message_reply_markup(reply_markup=None)
        return
    data = query.data or ""
    if data.startswith("invoice:") and query.message:
        oid = data.split(":", 1)[1].strip().upper()
        try:
            await _send_pdf_to_message(query.message, oid)
        except Exception as err:
            await query.message.reply_text(f"Invoice error for {oid}: {err}")


async def orders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can view store orders.")
        return
    status_filter = context.args[0] if context.args else None
    res = db_tools.list_orders(status_filter=status_filter, limit=10)
    orders = res.get("orders", [])
    if not orders:
        await _send_chunked_reply(update.message, "No orders found.")
        return
    lines = ["Recent Store Orders:"]
    for o in orders:
        lines.append(
            f"- {o['order_id']} [{o['status']}] ₹{o['total_amount']:.2f} | "
            f"{o['customer_name_snapshot'] or o['telegram_id']} ({o['customer_phone_snapshot'] or 'N/A'})\n"
            f"  Address: {o['delivery_address'] or 'N/A'}"
        )
    await _send_chunked_reply(update.message, "\n".join(lines))


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can update order status.")
        return
    if len(context.args) < 2:
        await _send_chunked_reply(
            update.message,
            "Usage: /status <order_id> <confirmed|packed|out_for_delivery|delivered|cancelled>",
        )
        return
    res = db_tools.update_order_status(context.args[0], context.args[1], notify_customer=True)
    if res.get("success"):
        restored = res.get("restored_items") or []
        extra = f"\nRestored stock for {len(restored)} item(s)." if restored else ""
        await _send_chunked_reply(
            update.message,
            f"Order {res['order_id']} updated: {res['old_status']} -> {res['new_status']}.{extra}",
        )
    else:
        await _send_chunked_reply(update.message, f"Error: {res.get('error')}")


async def restock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can restock inventory.")
        return
    if len(context.args) < 2 or not context.args[-1].isdigit():
        await _send_chunked_reply(update.message, "Usage: /restock <item name or SKU> <qty>")
        return
    qty = int(context.args[-1])
    item_query = " ".join(context.args[:-1])
    res = db_tools.restock_inventory_item(item_query, qty)
    if res.get("success"):
        await _send_chunked_reply(
            update.message,
            f"Restocked {res['name']}: {res['previous_stock']} -> {res['new_stock']} "
            f"(alerts closed: {res['alerts_closed']}).",
        )
    else:
        await _send_chunked_reply(update.message, f"Error: {res.get('error')}")


async def khata_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    uid = str(update.effective_user.id)
    if not db_tools.is_admin_user(uid):
        await _send_chunked_reply(update.message, "Sorry, only store admins can access the Digital Khata.")
        return

    if not context.args:
        s = db_tools.khata_today_summary()
        await _send_chunked_reply(
            update.message,
            f"Digital Khata Summary:\n"
            f"- Total Baaki (Due): ₹{s['total_outstanding_due']:,.2f} across {s['total_khata_accounts']} account(s)\n"
            f"- Aaj ki Bikri: ₹{s['credit_sales_today']:,.2f}\n"
            f"- Cash Collected Today: ₹{s['cash_collected_today']:,.2f}\n"
            f"- New Udhaar Today: ₹{s['new_udhaar_today']:,.2f}\n\n"
            f'Examples:\n'
            f'/khata Ramesh ji ne 450 ka saman liya, 200 diye\n'
            f'/khata Ramesh ne 200 diye\n'
            f'/khata Ramesh',
        )
        return

    raw_arg = " ".join(context.args).strip()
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
            await _send_chunked_reply(
                update.message,
                f"Khata saved for {res['customer_name']}:\n"
                f"Total: ₹{res['total_amount']:,.2f} | Paid: ₹{res['paid_amount']:,.2f} | "
                f"New Baaki: ₹{res['balance_after']:,.2f}",
            )
        else:
            await _send_chunked_reply(update.message, f"Khata error: {res.get('error')}")
        return

    if parsed.intent == "payment" and not parsed.error and parsed.customer_name:
        res = db_tools.khata_record_transaction(
            customer_name=parsed.customer_name,
            tx_type="payment",
            amount=parsed.amount,
            raw_input=raw_arg,
        )
        if res.get("success"):
            await _send_chunked_reply(
                update.message,
                f"Payment recorded for {res['customer_name']}:\n"
                f"Received: ₹{res['paid_amount']:,.2f} | Remaining Baaki: ₹{res['balance_after']:,.2f}",
            )
        else:
            await _send_chunked_reply(update.message, f"Khata error: {res.get('error')}")
        return

    if parsed.intent == "remind" and parsed.customer_name:
        rem = db_tools.khata_prepare_whatsapp_reminder(parsed.customer_name)
        if rem.get("success") and not rem.get("nothing_due"):
            await _send_chunked_reply(
                update.message,
                f"WhatsApp Reminder for {rem['customer_name']} (₹{rem['balance_due']:,.2f}):\n"
                f"{rem['reminder_text']}\n\n{rem['whatsapp_url']}",
            )
        else:
            await _send_chunked_reply(update.message, str(rem.get("message") or rem.get("error")))
        return

    # Fallback: treat raw argument as customer balance lookup
    bal = db_tools.khata_get_balance(parsed.customer_name or raw_arg)
    if not bal.get("success"):
        await _send_chunked_reply(update.message, str(bal.get("error")))
        return
    lines = ["Khata Accounts:"]
    for acc in bal["accounts"]:
        lines.append(f"- {acc['customer_name']} ({acc['phone'] or 'no phone'}): ₹{acc['balance_due']:,.2f} due")
    await _send_chunked_reply(update.message, "\n".join(lines))


def _extract_audio_attachment(message: Message) -> tuple[str, str, int | None] | None:
    """Extract (file_id, filename, file_size) from Telegram voice, audio, or video note messages."""
    voice = getattr(message, "voice", None)
    if voice:
        return voice.file_id, "telegram_voice.ogg", getattr(voice, "file_size", None)
    audio = getattr(message, "audio", None)
    if audio:
        fname = getattr(audio, "file_name", None) or "telegram_audio.mp3"
        return audio.file_id, fname, getattr(audio, "file_size", None)
    video_note = getattr(message, "video_note", None)
    if video_note:
        return video_note.file_id, "telegram_video_note.mp4", getattr(video_note, "file_size", None)
    return None


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    attachment = _extract_audio_attachment(update.message)
    if not attachment:
        return
    file_id, filename, file_size = attachment
    uid = str(update.effective_user.id)

    if file_size and file_size > MAX_AUDIO_BYTES:
        await _send_chunked_reply(update.message, "Audio file is too large (max 25 MB). Please send a shorter clip.")
        return

    try:
        chat = getattr(update.message, "chat", None)
        if chat and hasattr(chat, "send_action"):
            await chat.send_action(ChatAction.TYPING)
    except Exception:
        pass

    try:
        tg_file = await context.bot.get_file(file_id)
        audio_bytes = bytes(await tg_file.download_as_bytearray())
        tr = await asyncio.to_thread(transcribe_voice_audio, audio_bytes, filename=filename, mode="store")
        if not tr.get("success"):
            await _send_chunked_reply(
                update.message,
                "Sorry, I couldn't hear that clearly. Please try a clearer voice note or type your message.",
            )
            return

        transcript = tr["text"]
        caption = (getattr(update.message, "caption", None) or "").strip()
        if caption.lower().startswith(("/transcribe", "transcribe")):
            extra = f"\nRomanized: {tr['romanized_text']}" if tr.get("has_devanagari") else ""
            await _send_chunked_reply(
                update.message,
                f"Transcript ({tr['model_used']}):\n{transcript}{extra}",
            )
            return

        agent_input = str(tr.get("agent_text") or transcript)
        if caption:
            agent_input = f"{agent_input}\nNote: {caption}"
        result = await AGENT.handle_message(telegram_id=uid, user_message=agent_input)
        await _send_chunked_reply(update.message, f"Heard: \"{transcript}\"\n\n{result.reply}")
    except Exception as err:
        logger.exception("Error handling voice from %s", uid)
        await _send_chunked_reply(update.message, f"Could not process voice message: {err}")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message or not update.message.text:
        return
    uid = str(update.effective_user.id)
    user_text = update.message.text.strip()
    if not user_text:
        return

    try:
        result = await AGENT.handle_message(telegram_id=uid, user_message=user_text)
        if result.fallback_events:
            logger.warning("Model fallback triggered for %s: %s", uid, result.fallback_events)
        await _send_chunked_reply(update.message, result.reply)
    except Exception as err:
        logger.exception("Error handling message from %s", uid)
        await _send_chunked_reply(
            update.message,
            f"Sorry, we ran into a temporary issue while processing your request: {err}",
        )


def main() -> None:
    seed_database()
    token = get_telegram_bot_token()
    if not token:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is empty in .env. Paste your @BotFather token first, "
            "or run `python interfaces/cli_demo.py` for local testing."
        )

    app = ApplicationBuilder().token(token).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("myid", myid_cmd))
    app.add_handler(CommandHandler("unlock", unlock_cmd))
    app.add_handler(CommandHandler("lock", lock_cmd))
    app.add_handler(CommandHandler("profile", profile_cmd))
    app.add_handler(CommandHandler("clear", clear_cmd))
    app.add_handler(CommandHandler("model", model_cmd))
    app.add_handler(CommandHandler("setmodel", setmodel_cmd))
    app.add_handler(CommandHandler("lang", lang_cmd))
    app.add_handler(CommandHandler("orders", orders_cmd))
    app.add_handler(CommandHandler("export", export_cmd))
    app.add_handler(CommandHandler("download_orders", export_cmd))
    app.add_handler(CommandHandler("invoice", invoice_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("restock", restock_cmd))
    app.add_handler(CommandHandler("khata", khata_cmd))
    app.add_handler(CallbackQueryHandler(invoice_callback, pattern=r"^invoice:"))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO_NOTE, handle_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    logger.info("Kirana Uncle AI Telegram bot started (polling)...")
    app.run_polling()


if __name__ == "__main__":
    main()
