"""FastMCP stdio server exposing Kirana Uncle AI's inventory, memory, billing, and notification tools."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# Ensure project root is importable when launched as a subprocess (`python -m mcp_server.server` or `python mcp_server/server.py`)
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from db.seed_data import seed_database  # noqa: E402
from mcp_server import tools  # noqa: E402

mcp = MCPServer("kirana-uncle-mcp")


@mcp.tool()
def get_customer_history(telegram_id: str, limit: int = 10) -> dict[str, Any]:
    """Fetch customer profile, past orders, and frequent items (no warehouse counts exposed)."""
    return tools.get_customer_history(telegram_id=telegram_id, limit=limit, include_stock_counts=False)


@mcp.tool()
def save_customer_profile(
    telegram_id: str,
    name: str | None = None,
    phone: str | None = None,
    address: str | None = None,
    preferred_language: str | None = None,
) -> dict[str, Any]:
    """Validate and save/update customer's mandatory name, 10-digit phone number, and exact delivery address."""
    return tools.save_customer_profile(
        telegram_id=telegram_id,
        name=name,
        phone=phone,
        address=address,
        preferred_language=preferred_language,
    )


@mcp.tool()
def check_inventory(queries: list[str]) -> dict[str, Any]:
    """Check item availability (in_stock bool), unit, and price for casual English/Hindi/Hinglish item names."""
    return tools.check_inventory(queries=queries, include_stock_counts=False)


@mcp.tool()
def admin_check_inventory(queries: list[str] | None = None) -> dict[str, Any]:
    """[ADMIN] Check exact stock counts, pricing, and availability. Pass ['all'] or omit queries to list all active products."""
    return tools.check_inventory(queries=queries or ["all"], include_stock_counts=True)


@mcp.tool()
def get_substitutes(item_query: str, telegram_id: str | None = None) -> dict[str, Any]:
    """Suggest available substitute products for an out-of-stock item, ranked by customer purchase history."""
    return tools.get_substitutes(item_query=item_query, telegram_id=telegram_id, include_stock_counts=False)


@mcp.tool()
def update_inventory_stock(items: list[dict[str, Any]], order_id: str | None = None) -> dict[str, Any]:
    """[ADMIN] Deduct stock atomically for confirmed items (each dict needs item_id or item_query, and qty)."""
    return tools.update_inventory_stock(items=items, order_id=order_id)


@mcp.tool()
def add_inventory_item(
    name: str,
    sku: str,
    category: str,
    unit: str,
    price: float,
    stock_qty: int,
    reorder_threshold: int = 5,
    reorder_qty: int = 20,
    gst_rate: float = 5.0,
    aliases: list[str] | None = None,
) -> dict[str, Any]:
    """[ADMIN] Add a new item and optional Hinglish aliases to the store inventory."""
    return tools.add_inventory_item(
        name=name,
        sku=sku,
        category=category,
        unit=unit,
        price=price,
        stock_qty=stock_qty,
        reorder_threshold=reorder_threshold,
        reorder_qty=reorder_qty,
        gst_rate=gst_rate,
        aliases=aliases,
    )


@mcp.tool()
def modify_item_price(item_query: str, new_price: float) -> dict[str, Any]:
    """[ADMIN] Update the price of an existing inventory item."""
    return tools.modify_item_price(item_query=item_query, new_price=new_price)


@mcp.tool()
def delete_inventory_item(item_query: str, hard_delete: bool = False) -> dict[str, Any]:
    """[ADMIN] Deactivate (or hard-delete if unreferenced) an inventory item."""
    return tools.delete_inventory_item(item_query=item_query, hard_delete=hard_delete)


@mcp.tool()
def restock_inventory_item(item_query: str, add_qty: int, ack_alerts: bool = True) -> dict[str, Any]:
    """[ADMIN] Add incoming supplier stock to an inventory item and mark open reorder alerts restocked."""
    return tools.restock_inventory_item(item_query=item_query, add_qty=add_qty, ack_alerts=ack_alerts)


@mcp.tool()
def adjust_inventory_stock(item_query: str, delta: int, reason: str = "Admin adjustment") -> dict[str, Any]:
    """[ADMIN] Add (+delta) or remove (-delta) stock for an item with stock ledger logging."""
    return tools.adjust_inventory_stock(item_query=item_query, delta=delta, reason=reason)


@mcp.tool()
def update_order_status(order_id: str, new_status: str, notify_customer: bool = True) -> dict[str, Any]:
    """[ADMIN] Update order status (confirmed, packed, out_for_delivery, delivered, cancelled). Cancelling restores stock."""
    return tools.update_order_status(order_id=order_id, new_status=new_status, notify_customer=notify_customer)


@mcp.tool()
def delete_order(order_id: str, restore_stock: bool = True) -> dict[str, Any]:
    """[ADMIN] Delete an order permanently (optionally restoring deducted stock)."""
    return tools.delete_order(order_id=order_id, restore_stock=restore_stock)


@mcp.tool()
def list_orders(status_filter: str | None = None, limit: int = 20) -> dict[str, Any]:
    """[ADMIN] List recent store orders with customer delivery details and statuses."""
    return tools.list_orders(status_filter=status_filter, limit=limit)


@mcp.tool()
def set_customer_discount(telegram_id: str, discount_pct: float) -> dict[str, Any]:
    """[ADMIN] Set a customer's loyalty discount percentage (0-50%)."""
    return tools.set_customer_discount(telegram_id=telegram_id, discount_pct=discount_pct)


@mcp.tool()
def find_customer_orders_and_invoices(query: str, limit: int = 25) -> dict[str, Any]:
    """[ADMIN] Find customers and their orders by Order ID, full/partial Customer Name, or Phone."""
    return tools.find_customer_orders_and_invoices(query=query, limit=limit)


@mcp.tool()
def send_invoice_pdf(order_id: str, recipient_telegram_id: str | None = None) -> dict[str, Any]:
    """[ADMIN] Generate an order's PDF tax invoice and send it on Telegram."""
    return tools.send_invoice_pdf(order_id=order_id, recipient_telegram_id=recipient_telegram_id)


@mcp.tool()
def get_store_analytics_summary(days: int = 30) -> dict[str, Any]:
    """[ADMIN] Get store revenue, order status breakdown, top items, low-stock items, and customer counts."""
    return tools.get_store_analytics_summary(days=days)


@mcp.tool()
def run_admin_readonly_query(sql_select: str) -> dict[str, Any]:
    """[ADMIN] Read-only SQL SELECT on: inventory(item_id,sku,name,category,price,stock_qty), customers(telegram_id,name,phone,address), orders(order_id,telegram_id,status,total_amount,created_at), order_items(order_id,item_name_snapshot,qty,line_total), khata_accounts, khata_transactions."""
    return tools.run_admin_readonly_query(sql_select=sql_select)


@mcp.tool()
def khata_record_transaction(
    customer_name: str,
    tx_type: str,
    total_amount: float = 0.0,
    paid_amount: float = 0.0,
    amount: float = 0.0,
    phone: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """[ADMIN] Record a digital khata credit ('credit') or payment ('payment') entry for a customer."""
    return tools.khata_record_transaction(
        customer_name=customer_name,
        tx_type=tx_type,
        total_amount=total_amount,
        paid_amount=paid_amount,
        amount=amount,
        phone=phone,
        note=note,
    )


@mcp.tool()
def khata_get_balance(customer_name: str) -> dict[str, Any]:
    """[ADMIN] Check a customer's outstanding khata (udhaar) balance and recent ledger entries."""
    return tools.khata_get_balance(customer_name=customer_name)


@mcp.tool()
def khata_today_summary() -> dict[str, Any]:
    """[ADMIN] Get today's digital khata sales, cash collected, new udhaar, and total outstanding due."""
    return tools.khata_today_summary()


@mcp.tool()
def khata_prepare_whatsapp_reminder(customer_name: str) -> dict[str, Any]:
    """[ADMIN] Generate a WhatsApp payment reminder message and wa.me link for a customer's due balance."""
    return tools.khata_prepare_whatsapp_reminder(customer_name=customer_name)


@mcp.tool()
def generate_bill(
    telegram_id: str,
    items: list[dict[str, Any]],
    confirm_order: bool = False,
    discount_pct: float | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Compute itemized GST bill. items=[{'item_query':'<name>' or 'item_id':int, 'qty':int}]. Set confirm_order=True ONLY after customer confirms."""
    return tools.generate_bill(
        telegram_id=telegram_id,
        items=items,
        confirm_order=confirm_order,
        discount_pct=discount_pct,
        notes=notes,
    )


@mcp.tool()
def send_supplier_reorder_alert(
    item_id: int,
    current_stock: int | None = None,
    reorder_qty: int | None = None,
) -> dict[str, Any]:
    """[ADMIN] Trigger and log a supplier reorder alert when stock drops at or below reorder_threshold."""
    return tools.send_supplier_reorder_alert(
        item_id=item_id,
        current_stock=current_stock,
        reorder_qty=reorder_qty,
    )


@mcp.tool()
def send_telegram_notification(
    telegram_id: str,
    message: str,
    order_id: str | None = None,
) -> dict[str, Any]:
    """Send an order confirmation and digital receipt to the customer's channel ID (Telegram or WhatsApp)."""
    return tools.send_telegram_notification(
        telegram_id=telegram_id,
        message=message,
        order_id=order_id,
    )


if __name__ == "__main__":
    seed_database()
    mcp.run(transport="stdio")
