"""PDF Tax Invoice generator, Excel workbook exporter, and CSV catalog importer."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from fpdf import FPDF
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from config import ROOT_DIR
from db.database import db_session
from db.seed_data import seed_database

INVOICES_DIR = ROOT_DIR / "invoices"


def _load_store_info(db_path: Path | None = None) -> dict[str, str]:
    seed_database(db_path)
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT key, value FROM store_settings WHERE key IN ('store_name', 'store_address', 'store_phone', 'store_gstin')"
        ).fetchall()
    data = {r["key"]: r["value"] for r in rows}
    return {
        "store_name": data.get("store_name") or "Kirana Mart",
        "store_address": data.get("store_address") or "Neighbourhood Store",
        "store_phone": data.get("store_phone") or "",
        "store_gstin": data.get("store_gstin") or "",
    }


def _find_unicode_fonts() -> tuple[str | None, str | None]:
    candidates = [
        (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
        (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\segoeuib.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    for reg, bold in candidates:
        if Path(reg).exists():
            return reg, bold if Path(bold).exists() else reg
    return None, None


def _safe_text(text: str, *, unicode_font: bool) -> str:
    if unicode_font:
        return text
    cleaned = text.replace("₹", "Rs. ")
    return cleaned.encode("latin-1", errors="replace").decode("latin-1")


def generate_invoice_pdf(
    order_id: str,
    db_path: Path | None = None,
    output_dir: Path | None = None,
) -> Path:
    """Generate (or refresh) a PDF Tax Invoice for an order and return its file path."""
    seed_database(db_path)
    oid = order_id.strip()
    with db_session(db_path) as conn:
        ord_row = conn.execute(
            """
            SELECT o.*, COALESCE(NULLIF(o.customer_name_snapshot, ''), NULLIF(c.name, ''), o.telegram_id) AS cust_name,
                   COALESCE(NULLIF(o.customer_phone_snapshot, ''), c.phone, '') AS cust_phone,
                   COALESCE(NULLIF(o.delivery_address, ''), c.address, '') AS cust_addr
            FROM orders o
            LEFT JOIN customers c ON c.telegram_id = o.telegram_id
            WHERE o.order_id = ?
            """,
            (oid,),
        ).fetchone()
        if not ord_row:
            raise ValueError(f"Order '{oid}' not found.")
        items = conn.execute(
            "SELECT item_name_snapshot, qty, unit_price, gst_rate, gst_amount, line_total FROM order_items WHERE order_id = ? ORDER BY id ASC",
            (oid,),
        ).fetchall()

    store = _load_store_info(db_path)
    target_dir = output_dir or INVOICES_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_oid = re.sub(r"[^A-Za-z0-9_-]", "", oid) or "ORDER"
    pdf_path = target_dir / f"invoice_{safe_oid}.pdf"

    reg_font, bold_font = _find_unicode_fonts()
    use_unicode = reg_font is not None

    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    if use_unicode and reg_font:
        pdf.add_font("StoreFont", "", reg_font)
        pdf.add_font("StoreFont", "B", bold_font or reg_font)
        font_family = "StoreFont"
    else:
        font_family = "Helvetica"

    s = lambda t: _safe_text(str(t), unicode_font=use_unicode)  # noqa: E731
    curr = "₹" if use_unicode else "Rs. "

    # Header
    pdf.set_fill_color(24, 52, 92)
    pdf.rect(0, 0, 210, 32, style="F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_font(font_family, "B", 18)
    pdf.set_xy(12, 8)
    pdf.cell(120, 8, s(store["store_name"]))
    pdf.set_font(font_family, "B", 14)
    pdf.set_xy(135, 8)
    pdf.cell(63, 8, "TAX INVOICE", align="R")

    pdf.set_font(font_family, "", 9)
    sub_parts = [store["store_address"]]
    if store["store_phone"]:
        sub_parts.append(f"Ph: {store['store_phone']}")
    if store["store_gstin"]:
        sub_parts.append(f"GSTIN: {store['store_gstin']}")
    pdf.set_xy(12, 18)
    pdf.multi_cell(125, 4.5, s(" | ".join(p for p in sub_parts if p)))

    pdf.set_xy(135, 18)
    pdf.cell(63, 5, s(f"Invoice #: {oid}"), align="R")

    # Meta + Bill To
    pdf.set_text_color(30, 30, 30)
    pdf.set_y(38)
    pdf.set_font(font_family, "B", 10)
    pdf.cell(95, 6, "BILL TO:")
    pdf.cell(90, 6, "ORDER DETAILS:", align="R", new_x="LMARGIN", new_y="NEXT")

    y_start = pdf.get_y()
    pdf.set_font(font_family, "", 10)
    bill_lines = [
        f"Name: {ord_row['cust_name']}",
        f"Phone: {ord_row['cust_phone'] or 'N/A'}",
        f"Address: {ord_row['cust_addr'] or 'N/A'}",
    ]
    pdf.set_xy(12, y_start)
    pdf.multi_cell(105, 5.5, s("\n".join(bill_lines)))
    y_after_left = pdf.get_y()

    pdf.set_xy(120, y_start)
    status_label = str(ord_row["status"]).replace("_", " ").upper()
    raw_tid = str(ord_row["telegram_id"] or "")
    channel_label = f"WhatsApp: +{raw_tid[3:]}" if raw_tid.startswith("wa:") else f"Telegram ID: {raw_tid}"
    meta_lines = [
        f"Date: {ord_row['created_at']}",
        f"Status: {status_label}",
        channel_label,
    ]
    pdf.multi_cell(78, 5.5, s("\n".join(meta_lines)), align="R")
    pdf.set_y(max(y_after_left, pdf.get_y()) + 6)

    # Table Header
    col_w = [10, 74, 16, 24, 18, 22, 24]
    headers = ["#", "Item Description", "Qty", "Rate", "GST %", "GST", "Total"]
    pdf.set_fill_color(235, 240, 248)
    pdf.set_font(font_family, "B", 9)
    for idx, head in enumerate(headers):
        align = "L" if idx in (0, 1) else "R"
        pdf.cell(col_w[idx], 8, head, border=1, fill=True, align=align)
    pdf.ln()

    # Rows
    pdf.set_font(font_family, "", 9)
    for idx, it in enumerate(items, start=1):
        name_txt = s(it["item_name_snapshot"])
        if len(name_txt) > 42:
            name_txt = name_txt[:39] + "..."
        pdf.cell(col_w[0], 7, str(idx), border=1, align="L")
        pdf.cell(col_w[1], 7, name_txt, border=1, align="L")
        pdf.cell(col_w[2], 7, str(it["qty"]), border=1, align="R")
        pdf.cell(col_w[3], 7, s(f"{curr}{it['unit_price']:.2f}"), border=1, align="R")
        pdf.cell(col_w[4], 7, f"{it['gst_rate']:.1f}%", border=1, align="R")
        pdf.cell(col_w[5], 7, s(f"{curr}{it['gst_amount']:.2f}"), border=1, align="R")
        pdf.cell(col_w[6], 7, s(f"{curr}{it['line_total']:.2f}"), border=1, align="R")
        pdf.ln()

    # Totals Summary
    pdf.ln(4)
    summary_rows = [
        ("Subtotal:", f"{curr}{ord_row['subtotal']:.2f}"),
        ("Discount:", f"-{curr}{ord_row['discount_amount']:.2f}"),
        ("Total GST:", f"{curr}{ord_row['tax_amount']:.2f}"),
    ]
    for label, val in summary_rows:
        pdf.set_font(font_family, "", 10)
        pdf.cell(142, 6.5, label, align="R")
        pdf.cell(46, 6.5, s(val), align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font_family, "B", 12)
    pdf.set_fill_color(240, 245, 255)
    pdf.cell(142, 9, "Grand Total:", align="R")
    pdf.cell(46, 9, s(f"{curr}{ord_row['total_amount']:.2f}"), border=1, fill=True, align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(8)
    pdf.set_font(font_family, "", 9)
    pdf.set_text_color(100, 100, 100)
    pdf.cell(0, 6, s(f"Thank you for shopping with {store['store_name']}!"), align="C")

    pdf.output(str(pdf_path))
    return pdf_path


def get_invoice_pdf_bytes(order_id: str, db_path: Path | None = None) -> bytes:
    path = generate_invoice_pdf(order_id, db_path=db_path)
    return path.read_bytes()


def export_orders_excel(
    status_filter: str | None = None,
    db_path: Path | None = None,
) -> bytes:
    """Export orders, line items, and current inventory snapshot as an .xlsx workbook."""
    seed_database(db_path)
    wb = Workbook()

    header_fill = PatternFill(start_color="18345C", end_color="18345C", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    with db_session(db_path) as conn:
        if status_filter and status_filter.lower() != "all":
            order_rows = conn.execute(
                """
                SELECT o.*, COALESCE(NULLIF(o.customer_name_snapshot, ''), NULLIF(c.name, ''), o.telegram_id) AS cust_name,
                       COALESCE(NULLIF(o.customer_phone_snapshot, ''), c.phone, '') AS cust_phone,
                       COALESCE(NULLIF(o.delivery_address, ''), c.address, '') AS cust_addr
                FROM orders o
                LEFT JOIN customers c ON c.telegram_id = o.telegram_id
                WHERE o.status = ?
                ORDER BY datetime(o.created_at) DESC, o.rowid DESC
                """,
                (status_filter.lower(),),
            ).fetchall()
        else:
            order_rows = conn.execute(
                """
                SELECT o.*, COALESCE(NULLIF(o.customer_name_snapshot, ''), NULLIF(c.name, ''), o.telegram_id) AS cust_name,
                       COALESCE(NULLIF(o.customer_phone_snapshot, ''), c.phone, '') AS cust_phone,
                       COALESCE(NULLIF(o.delivery_address, ''), c.address, '') AS cust_addr
                FROM orders o
                LEFT JOIN customers c ON c.telegram_id = o.telegram_id
                ORDER BY datetime(o.created_at) DESC, o.rowid DESC
                """
            ).fetchall()

        order_ids = [r["order_id"] for r in order_rows]
        if order_ids:
            placeholders = ",".join("?" for _ in order_ids)
            item_rows = conn.execute(
                f"""
                SELECT order_id, item_name_snapshot, qty, unit_price, gst_rate, gst_amount, line_total
                FROM order_items
                WHERE order_id IN ({placeholders})
                ORDER BY order_id, id
                """,
                order_ids,
            ).fetchall()
        else:
            item_rows = []

        inv_rows = conn.execute(
            """
            SELECT item_id, sku, name, category, unit, price, gst_rate, stock_qty, reorder_threshold, is_active
            FROM inventory
            ORDER BY is_active DESC, name ASC
            """
        ).fetchall()

    def _write_styled_sheet(
        ws,
        headers: list[str],
        rows: list[list[Any]],
        money_cols: tuple[int, ...] = (),
    ) -> None:
        ws.append(headers)
        for row_vals in rows:
            ws.append(row_vals)
        ws.freeze_panes = "A2"
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for row in ws.iter_rows(min_row=2):
            for mcol in money_cols:
                row[mcol - 1].number_format = "₹#,##0.00"
        for col_idx in range(1, len(headers) + 1):
            max_len = max(
                (len(str(ws.cell(row=r, column=col_idx).value or "")) for r in range(1, ws.max_row + 1)),
                default=10,
            )
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 3, 12), 48)

    ws_orders = wb.active
    ws_orders.title = "Orders Summary"
    _write_styled_sheet(
        ws_orders,
        [
            "Order ID", "Created At", "Status", "Customer Name", "Phone",
            "Telegram ID", "Delivery Address", "Subtotal", "Discount", "GST",
            "Grand Total", "Stock Deducted", "Stock Restored",
        ],
        [
            [
                r["order_id"], r["created_at"], r["status"], r["cust_name"],
                r["cust_phone"], r["telegram_id"], r["cust_addr"],
                float(r["subtotal"]), float(r["discount_amount"]),
                float(r["tax_amount"]), float(r["total_amount"]),
                "Yes" if r["stock_deducted"] else "No",
                "Yes" if r["stock_restored"] else "No",
            ]
            for r in order_rows
        ],
        money_cols=(8, 9, 10, 11),
    )

    ws_items = wb.create_sheet("Order Line Items")
    _write_styled_sheet(
        ws_items,
        ["Order ID", "Item Name", "Qty", "Unit Price", "GST %", "GST Amount", "Line Total"],
        [
            [
                it["order_id"], it["item_name_snapshot"], int(it["qty"]),
                float(it["unit_price"]), float(it["gst_rate"]),
                float(it["gst_amount"]), float(it["line_total"]),
            ]
            for it in item_rows
        ],
        money_cols=(4, 6, 7),
    )

    ws_inv = wb.create_sheet("Inventory Snapshot")
    _write_styled_sheet(
        ws_inv,
        ["ID", "SKU", "Name", "Category", "Unit", "Price", "GST %", "Stock Qty", "Reorder At", "Active"],
        [
            [
                inv["item_id"], inv["sku"], inv["name"], inv["category"],
                inv["unit"], float(inv["price"]), float(inv["gst_rate"]),
                int(inv["stock_qty"]), int(inv["reorder_threshold"]),
                "Yes" if inv["is_active"] else "No",
            ]
            for inv in inv_rows
        ],
        money_cols=(6,),
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_catalog_template_csv() -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["sku", "name", "category", "unit", "price", "gst_rate", "stock_qty", "reorder_threshold", "reorder_qty", "aliases"]
    )
    return buf.getvalue().encode("utf-8")


def import_products_csv(csv_bytes: bytes, db_path: Path | None = None) -> dict[str, Any]:
    """Import products from CSV bytes into inventory."""
    from mcp_server import tools as db_tools

    text = csv_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    added = 0
    errors: list[str] = []
    for row_num, row in enumerate(reader, start=2):
        name = (row.get("name") or "").strip()
        sku = (row.get("sku") or "").strip()
        if not name or not sku:
            errors.append(f"Row {row_num}: missing name or sku.")
            continue
        try:
            aliases = [a.strip() for a in (row.get("aliases") or "").split(",") if a.strip()]
            res = db_tools.add_inventory_item(
                name=name,
                sku=sku,
                category=(row.get("category") or "general").strip(),
                unit=(row.get("unit") or "pack").strip(),
                price=float(row.get("price") or 0),
                stock_qty=int(float(row.get("stock_qty") or 0)),
                reorder_threshold=int(float(row.get("reorder_threshold") or 5)),
                reorder_qty=int(float(row.get("reorder_qty") or 20)),
                gst_rate=float(row.get("gst_rate") or 5.0),
                aliases=aliases,
                db_path=db_path,
            )
            if res.get("success"):
                added += 1
            else:
                errors.append(f"Row {row_num} ({sku}): {res.get('error')}")
        except Exception as err:
            errors.append(f"Row {row_num}: {err}")
    return {"added": added, "errors": errors}


def export_khata_balances_csv(db_path: Path | None = None) -> bytes:
    """Export digital khata customer balances as UTF-8 BOM CSV."""
    seed_database(db_path)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Account ID", "Customer Name", "Phone", "Balance Due (INR)", "Last Updated"])
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT account_id, customer_name, phone, balance_due, updated_at
            FROM khata_accounts
            ORDER BY balance_due DESC, customer_name ASC
            """
        ).fetchall()
    for r in rows:
        writer.writerow([r["account_id"], r["customer_name"], r["phone"], f"{r['balance_due']:.2f}", r["updated_at"]])
    return buf.getvalue().encode("utf-8-sig")


def export_khata_history_csv(db_path: Path | None = None) -> bytes:
    """Export all khata credit/payment transactions as UTF-8 BOM CSV."""
    seed_database(db_path)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Date", "Customer Name", "Type", "Total (INR)", "Paid (INR)", "Due Delta (INR)", "Balance After (INR)", "Note"])
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.created_at, a.customer_name, t.tx_type, t.total_amount,
                   t.paid_amount, t.due_delta, t.balance_after, t.note
            FROM khata_transactions t
            JOIN khata_accounts a ON a.account_id = t.account_id
            ORDER BY t.id DESC
            """
        ).fetchall()
    for r in rows:
        writer.writerow(
            [
                r["created_at"],
                r["customer_name"],
                r["tx_type"],
                f"{r['total_amount']:.2f}",
                f"{r['paid_amount']:.2f}",
                f"{r['due_delta']:.2f}",
                f"{r['balance_after']:.2f}",
                r["note"],
            ]
        )
    return buf.getvalue().encode("utf-8-sig")
