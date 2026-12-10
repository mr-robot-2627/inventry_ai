"""Core database, inventory, billing, and notification logic exposed via Kirana MCP tools."""

from __future__ import annotations

import difflib
import hmac
import json
import re
import sqlite3
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import httpx

from config import (
    get_admin_master_key,
    get_admin_telegram_ids,
    get_admin_whatsapp_numbers,
    get_auto_send_admin_invoice_pdf,
    get_groq_models,
    get_supplier_telegram_id,
    get_telegram_bot_token,
)
from db.database import db_session, get_connection, normalize_query
from db.seed_data import seed_database
from utils.whatsapp_api import is_whatsapp_id, send_whatsapp_document, send_whatsapp_text


_PLACEHOLDER_NAMES = {"customer", "user", "test", "unknown", "none", "na", "n/a", "guest"}
_PLACEHOLDER_ADDRESSES = {"home", "house", "office", "india", "bangalore", "bengaluru", "delhi", "mumbai", "na", "none"}
_ADDRESS_KEYWORDS = {
    "flat", "house", "door", "apt", "apartment", "floor", "plot", "road", "rd",
    "street", "st", "lane", "cross", "main", "sector", "block", "phase", "nagar",
    "colony", "layout", "vihar", "enclave", "tower", "wing", "near", "opp",
    "opposite", "behind", "beside", "pin", "pincode", "bldg", "building",
}


def _validate_name(name: str) -> tuple[bool, str]:
    cleaned = " ".join(name.strip().split())
    if len(cleaned) < 2 or cleaned.lower() in _PLACEHOLDER_NAMES or cleaned.isdigit():
        return False, "Please provide the customer's real full name (at least 2 letters)."
    return True, cleaned


def _validate_phone(phone: str) -> tuple[bool, str]:
    raw = re.sub(r"[\s\-().]+", "", phone.strip())
    if raw.startswith("+91") and len(raw) == 13:
        raw = raw[3:]
    elif raw.startswith("91") and len(raw) == 12:
        raw = raw[2:]
    elif raw.startswith("0") and len(raw) == 11:
        raw = raw[1:]

    if re.fullmatch(r"[6-9]\d{9}", raw):
        return True, f"+91-{raw}"
    if re.fullmatch(r"\+\d{8,15}", raw):
        return True, raw
    return False, "Please provide a valid 10-digit mobile number (e.g., 9876543210 or +91-9876543210)."


def _validate_address(address: str) -> tuple[bool, str]:
    cleaned = " ".join(address.strip().split())
    lowered = cleaned.lower()
    words = [w.strip(",.") for w in cleaned.split() if w.strip(",.")]
    has_digit = any(ch.isdigit() for ch in cleaned)
    has_keyword = any(w.lower() in _ADDRESS_KEYWORDS for w in words)
    if (
        len(cleaned) < 12
        or len(words) < 3
        or lowered in _PLACEHOLDER_ADDRESSES
        or (not has_digit and not has_keyword)
    ):
        return (
            False,
            "Please share an exact delivery address including house/flat number, building/street, area/landmark, and pincode.",
        )
    return True, cleaned


def _missing_profile_fields(cust: sqlite3.Row | dict[str, Any] | None) -> list[str]:
    if not cust:
        return ["name", "phone", "address"]
    missing: list[str] = []
    name_val = str(cust["name"] or "").strip()
    phone_val = str(cust["phone"] or "").strip()
    addr_val = str(cust["address"] or "").strip()
    if not name_val or name_val.lower() in _PLACEHOLDER_NAMES:
        missing.append("name")
    if not phone_val:
        missing.append("phone")
    if not addr_val:
        missing.append("address")
    return missing


def _ensure_seeded(db_path: Path | None = None) -> None:
    seed_database(db_path)


def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "item_id": row["item_id"],
        "sku": row["sku"],
        "name": row["name"],
        "category": row["category"],
        "unit": row["unit"],
        "price": row["price"],
        "gst_rate": row["gst_rate"],
        "stock_qty": row["stock_qty"],
        "in_stock": row["stock_qty"] > 0,
        "reorder_threshold": row["reorder_threshold"],
        "reorder_qty": row["reorder_qty"],
        "supplier_name": row["supplier_name"],
        "is_active": bool(row["is_active"]),
    }


def _resolve_single_item(
    conn: sqlite3.Connection,
    item_ref: int | str,
    *,
    include_inactive: bool = False,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Resolve an item by ID, SKU, alias, or fuzzy name match."""
    active_filter = "" if include_inactive else "AND i.is_active = 1"

    if isinstance(item_ref, int) or (isinstance(item_ref, str) and item_ref.strip().isdigit()):
        item_id = int(item_ref)
        row = conn.execute(
            f"SELECT * FROM inventory i WHERE i.item_id = ? {active_filter}",
            (item_id,),
        ).fetchone()
        return (_row_to_item(row), [_row_to_item(row)]) if row else (None, [])

    raw_query = str(item_ref).strip()
    lowered = raw_query.lower()
    norm = normalize_query(raw_query)

    # Exact SKU match
    sku_row = conn.execute(
        f"SELECT * FROM inventory i WHERE LOWER(i.sku) = ? {active_filter}",
        (lowered,),
    ).fetchone()
    if sku_row:
        item = _row_to_item(sku_row)
        return item, [item]

    rows = conn.execute(f"SELECT * FROM inventory i WHERE 1=1 {active_filter}").fetchall()
    alias_rows = conn.execute("SELECT item_id, alias FROM item_aliases").fetchall()
    aliases_by_item: dict[int, list[str]] = {}
    for a in alias_rows:
        aliases_by_item.setdefault(a["item_id"], []).append(a["alias"].lower())

    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        item = _row_to_item(row)
        name_lower = row["name"].lower()
        item_aliases = aliases_by_item.get(row["item_id"], [])
        candidates = [name_lower, row["category"].lower(), *item_aliases]

        best_score = 0.0
        for cand in candidates:
            if lowered == cand or (norm and norm == cand):
                best_score = max(best_score, 1.0)
            elif norm and (norm in cand or cand in norm):
                best_score = max(best_score, 0.90)
            elif lowered and (lowered in cand or cand in lowered):
                best_score = max(best_score, 0.85)
            else:
                target = norm or lowered
                ratio = difflib.SequenceMatcher(None, target, cand).ratio()
                if norm:
                    token_scores = [
                        difflib.SequenceMatcher(None, tok, cand).ratio()
                        for tok in norm.split()
                        if len(tok) >= 3
                    ]
                    if token_scores:
                        ratio = max(ratio, max(token_scores))
                if ratio >= 0.58:
                    best_score = max(best_score, ratio)

        if best_score >= 0.58:
            item_copy = dict(item)
            item_copy["match_score"] = round(best_score, 3)
            scored.append((best_score, item_copy))

    scored.sort(key=lambda pair: (-pair[0], -pair[1]["stock_qty"], pair[1]["name"]))
    matches = [item for _, item in scored]
    if not matches:
        return None, []
    return matches[0], matches[:5]


CUSTOMER_SENSITIVE_KEYS = frozenset(
    {
        "stock_qty",
        "available_qty",
        "current_stock",
        "reorder_threshold",
        "reorder_qty",
        "supplier_name",
        "supplier_contact",
        "admin_notified",
        "low_stock_items",
        "reorder_alerts_sent",
        "invoice_pdf",
        "pdf_path",
        "stock_deducted",
        "stock_restored",
    }
)


def sanitize_customer_payload(data: Any) -> Any:
    """Recursively remove internal warehouse/admin/stock fields from customer-facing responses."""
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            if k in CUSTOMER_SENSITIVE_KEYS:
                continue
            cleaned[k] = sanitize_customer_payload(v)
        return cleaned
    if isinstance(data, list):
        return [sanitize_customer_payload(item) for item in data]
    return data


def get_customer_history(
    telegram_id: str,
    limit: int = 10,
    include_stock_counts: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Retrieve customer profile, past orders, and frequently purchased items."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    if not tid:
        return {"error": "telegram_id is required."}

    with db_session(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO customers (telegram_id, preferred_language) VALUES (?, 'english')",
            (tid,),
        )
        cust = conn.execute(
            """
            SELECT telegram_id, name, phone, address, profile_completed,
                   preferred_language, loyalty_discount_pct, created_at
            FROM customers
            WHERE telegram_id = ?
            """,
            (tid,),
        ).fetchone()

        order_rows = conn.execute(
            """
            SELECT order_id, status, subtotal, discount_amount, tax_amount, total_amount,
                   delivery_address, notes, created_at
            FROM orders
            WHERE telegram_id = ?
            ORDER BY datetime(created_at) DESC, rowid DESC
            LIMIT ?
            """,
            (tid, max(1, min(limit, 25))),
        ).fetchall()

        recent_orders: list[dict[str, Any]] = []
        for ord_row in order_rows:
            items = conn.execute(
                """
                SELECT oi.item_id, oi.item_name_snapshot AS name, oi.qty, oi.unit_price, oi.line_total, i.category
                FROM order_items oi
                LEFT JOIN inventory i ON i.item_id = oi.item_id
                WHERE oi.order_id = ?
                """,
                (ord_row["order_id"],),
            ).fetchall()
            recent_orders.append(
                {
                    "order_id": ord_row["order_id"],
                    "status": ord_row["status"],
                    "total_amount": ord_row["total_amount"],
                    "delivery_address": ord_row["delivery_address"],
                    "created_at": ord_row["created_at"],
                    "items": [dict(i) for i in items],
                }
            )

        freq_rows = conn.execute(
            """
            SELECT
                oi.item_id,
                oi.item_name_snapshot AS name,
                COALESCE(i.category, 'general') AS category,
                SUM(oi.qty) AS total_qty_bought,
                COUNT(DISTINCT o.order_id) AS order_count,
                MAX(o.created_at) AS last_bought_at,
                COALESCE(i.stock_qty, 0) AS current_stock,
                COALESCE(i.price, oi.unit_price) AS current_price
            FROM order_items oi
            JOIN orders o ON o.order_id = oi.order_id
            LEFT JOIN inventory i ON i.item_id = oi.item_id
            WHERE o.telegram_id = ? AND o.status != 'cancelled'
            GROUP BY oi.item_id, oi.item_name_snapshot
            ORDER BY order_count DESC, datetime(last_bought_at) DESC
            LIMIT 10
            """,
            (tid,),
        ).fetchall()

        missing_fields = _missing_profile_fields(cust)
        cust_dict = dict(cust) if cust else {"telegram_id": tid}
        cust_dict["profile_completed"] = len(missing_fields) == 0

        frequent_items = []
        for r in freq_rows:
            entry = dict(r)
            entry["available"] = int(entry.get("current_stock", 0)) > 0
            if not include_stock_counts:
                entry.pop("current_stock", None)
            frequent_items.append(entry)

        return {
            "customer": cust_dict,
            "profile_completed": len(missing_fields) == 0,
            "missing_profile_fields": missing_fields,
            "recent_orders": recent_orders,
            "frequent_items": frequent_items,
            "has_history": len(recent_orders) > 0,
        }


def save_customer_profile(
    telegram_id: str,
    name: str | None = None,
    phone: str | None = None,
    address: str | None = None,
    preferred_language: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Validate and save/update mandatory customer details (name, phone, exact address)."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    if not tid:
        return {"success": False, "error": "telegram_id is required."}

    updates: dict[str, Any] = {}
    validation_errors: dict[str, str] = {}

    if name is not None and name.strip():
        ok, val = _validate_name(name)
        if ok:
            updates["name"] = val
        else:
            validation_errors["name"] = val

    if phone is not None and phone.strip():
        ok, val = _validate_phone(phone)
        if ok:
            updates["phone"] = val
        else:
            validation_errors["phone"] = val

    if address is not None and address.strip():
        ok, val = _validate_address(address)
        if ok:
            updates["address"] = val
        else:
            validation_errors["address"] = val

    if preferred_language is not None and preferred_language.strip():
        lang_clean = preferred_language.strip().lower()
        if lang_clean in ("english", "hinglish"):
            updates["preferred_language"] = lang_clean

    with db_session(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO customers (telegram_id, preferred_language) VALUES (?, 'english')",
            (tid,),
        )
        if updates:
            set_clauses = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE customers SET {set_clauses}, updated_at = datetime('now') WHERE telegram_id = ?",
                (*updates.values(), tid),
            )

        cust = conn.execute(
            """
            SELECT telegram_id, name, phone, address, profile_completed,
                   preferred_language, loyalty_discount_pct
            FROM customers
            WHERE telegram_id = ?
            """,
            (tid,),
        ).fetchone()
        missing_fields = _missing_profile_fields(cust)
        completed = 1 if not missing_fields else 0
        conn.execute(
            "UPDATE customers SET profile_completed = ? WHERE telegram_id = ?",
            (completed, tid),
        )
        cust_dict = dict(cust)
        cust_dict["profile_completed"] = bool(completed)

    return {
        "success": len(validation_errors) == 0,
        "validation_errors": validation_errors,
        "profile_completed": bool(completed),
        "missing_profile_fields": missing_fields,
        "customer": cust_dict,
    }


def _compact_candidate(
    item: dict[str, Any] | None,
    *,
    include_stock_counts: bool = True,
) -> dict[str, Any] | None:
    if not item:
        return None
    out = {
        "item_id": item["item_id"],
        "name": item["name"],
        "unit": item["unit"],
        "price": item["price"],
        "gst_rate": item["gst_rate"],
        "in_stock": item["in_stock"],
        "available": item["in_stock"],
    }
    if include_stock_counts:
        out["stock_qty"] = item["stock_qty"]
    return out


def _extract_entry_qty(entry: dict[str, Any]) -> int:
    """Safely parse positive integer quantity from qty/quantity/count aliases."""
    raw_qty = entry.get("qty")
    if raw_qty is None:
        raw_qty = entry.get("quantity")
    if raw_qty is None:
        raw_qty = entry.get("count")
    try:
        return int(raw_qty if raw_qty is not None else 0)
    except (TypeError, ValueError):
        return 0


def check_inventory(
    queries: list[str] | str,
    include_stock_counts: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Check availability and pricing for casual/Hinglish item queries (max 10 per call)."""
    _ensure_seeded(db_path)
    raw_list = [queries] if isinstance(queries, str) else list(queries or [])
    cleaned_queries = [str(q).strip() for q in raw_list if str(q).strip()][:10]

    # Admin inventory lookup supports listing all active items explicitly
    list_all_tokens = {"all", "all items", "all stock", "full inventory", "inventory", "*"}
    if include_stock_counts and (not cleaned_queries or any(q.lower() in list_all_tokens for q in cleaned_queries)):
        with db_session(db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM inventory WHERE is_active = 1 ORDER BY name ASC LIMIT 50"
            ).fetchall()
        all_items = [_compact_candidate(_row_to_item(r), include_stock_counts=True) for r in rows]
        return {
            "results": [
                {
                    "query": "all",
                    "found": bool(all_items),
                    "best_match": all_items[0] if all_items else None,
                    "all_items": all_items,
                }
            ]
        }

    results: list[dict[str, Any]] = []
    with db_session(db_path) as conn:
        for q in cleaned_queries:
            best, candidates = _resolve_single_item(conn, q)
            results.append(
                {
                    "query": q,
                    "found": best is not None,
                    "best_match": _compact_candidate(best, include_stock_counts=include_stock_counts),
                    "other_matches": [
                        _compact_candidate(c, include_stock_counts=include_stock_counts)
                        for c in candidates[1:3]
                        if c and best and c["item_id"] != best["item_id"]
                    ],
                }
            )

    return {"results": results}


def get_substitutes(
    item_query: str,
    telegram_id: str | None = None,
    include_stock_counts: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Find in-stock substitutes for an item, prioritized by customer history."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        target, _ = _resolve_single_item(conn, item_query)
        if not target:
            return {"found_target": False, "query": item_query, "substitutes": []}

        bought_before: dict[int, int] = {}
        if telegram_id:
            hist_rows = conn.execute(
                """
                SELECT oi.item_id, SUM(oi.qty) AS total_qty
                FROM order_items oi
                JOIN orders o ON o.order_id = oi.order_id
                WHERE o.telegram_id = ? AND o.status != 'cancelled'
                GROUP BY oi.item_id
                """,
                (str(telegram_id).strip(),),
            ).fetchall()
            bought_before = {r["item_id"]: int(r["total_qty"]) for r in hist_rows}

        explicit_rows = conn.execute(
            """
            SELECT i.*, s.priority, s.reason
            FROM item_substitutes s
            JOIN inventory i ON i.item_id = s.substitute_item_id
            WHERE s.item_id = ? AND i.is_active = 1 AND i.stock_qty > 0
            ORDER BY s.priority ASC
            """,
            (target["item_id"],),
        ).fetchall()

        substitutes: list[dict[str, Any]] = []
        seen_ids = {target["item_id"]}
        for row in explicit_rows:
            item = _row_to_item(row)
            item["reason"] = row["reason"]
            item["bought_before_qty"] = bought_before.get(item["item_id"], 0)
            substitutes.append(item)
            seen_ids.add(item["item_id"])

        same_cat_rows = conn.execute(
            """
            SELECT * FROM inventory
            WHERE category = ? AND is_active = 1 AND stock_qty > 0
            ORDER BY stock_qty DESC
            """,
            (target["category"],),
        ).fetchall()

        for row in same_cat_rows:
            if row["item_id"] in seen_ids:
                continue
            item = _row_to_item(row)
            item["reason"] = f"Same category ({target['category']})"
            item["bought_before_qty"] = bought_before.get(item["item_id"], 0)
            substitutes.append(item)
            seen_ids.add(item["item_id"])

        substitutes.sort(key=lambda s: (-int(s["bought_before_qty"] > 0), -s["bought_before_qty"], -s["stock_qty"]))
        top_subs = substitutes[:5]
        target_out = target if include_stock_counts else _compact_candidate(target, include_stock_counts=False)
        if not include_stock_counts:
            top_subs = [
                {
                    "item_id": s["item_id"],
                    "name": s["name"],
                    "category": s["category"],
                    "unit": s["unit"],
                    "price": s["price"],
                    "gst_rate": s["gst_rate"],
                    "in_stock": s["in_stock"],
                    "reason": s["reason"],
                    "bought_before_qty": s["bought_before_qty"],
                }
                for s in top_subs
            ]
        return {
            "found_target": True,
            "target_item": target_out,
            "substitutes": top_subs,
        }


def _log_stock_movement(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    item_name: str,
    delta: int,
    previous_qty: int,
    new_qty: int,
    actor: str,
    reason: str,
) -> None:
    conn.execute(
        """
        INSERT INTO stock_movements (item_id, item_name, delta, previous_qty, new_qty, actor, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (item_id, item_name, delta, previous_qty, new_qty, actor, reason),
    )


def update_inventory_stock(
    items: list[dict[str, Any]],
    order_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Atomically deduct stock for confirmed items and report low-stock items."""
    _ensure_seeded(db_path)
    if not items:
        return {"success": False, "error": "No items supplied."}

    with db_session(db_path, immediate=True) as conn:
        if order_id:
            ord_row = conn.execute(
                "SELECT stock_deducted FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if ord_row and ord_row["stock_deducted"] == 1:
                return {
                    "success": True,
                    "already_deducted": True,
                    "order_id": order_id,
                    "updated": [],
                    "low_stock_items": [],
                }

        resolved_updates: list[tuple[dict[str, Any], int]] = []
        errors: list[str] = []

        for entry in items:
            ref = entry.get("item_id") if entry.get("item_id") is not None else entry.get("item_query") or entry.get("name")
            qty = _extract_entry_qty(entry)
            if ref is None or qty <= 0:
                errors.append(f"Invalid item/qty entry: {entry}")
                continue
            item, _ = _resolve_single_item(conn, ref)
            if not item:
                errors.append(f"Item not found: {ref}")
                continue
            if item["stock_qty"] < qty:
                errors.append(
                    f"Insufficient stock for {item['name']} (requested {qty}, available {item['stock_qty']})"
                )
                continue
            resolved_updates.append((item, qty))

        if errors:
            return {"success": False, "errors": errors}

        updated: list[dict[str, Any]] = []
        low_stock_items: list[dict[str, Any]] = []

        for item, qty in resolved_updates:
            new_stock = item["stock_qty"] - qty
            conn.execute(
                "UPDATE inventory SET stock_qty = ?, updated_at = datetime('now') WHERE item_id = ?",
                (new_stock, item["item_id"]),
            )
            _log_stock_movement(
                conn,
                item_id=item["item_id"],
                item_name=item["name"],
                delta=-qty,
                previous_qty=item["stock_qty"],
                new_qty=new_stock,
                actor="ai_order",
                reason=f"Order {order_id}" if order_id else "Order deduction",
            )
            record = {
                "item_id": item["item_id"],
                "name": item["name"],
                "deducted_qty": qty,
                "previous_stock": item["stock_qty"],
                "new_stock": new_stock,
                "reorder_threshold": item["reorder_threshold"],
            }
            updated.append(record)
            if new_stock <= item["reorder_threshold"]:
                low_stock_items.append(
                    {
                        "item_id": item["item_id"],
                        "name": item["name"],
                        "current_stock": new_stock,
                        "reorder_threshold": item["reorder_threshold"],
                        "reorder_qty": item["reorder_qty"],
                        "supplier_name": item["supplier_name"],
                    }
                )

        if order_id:
            conn.execute("UPDATE orders SET stock_deducted = 1 WHERE order_id = ?", (order_id,))

        return {
            "success": True,
            "order_id": order_id,
            "updated": updated,
            "low_stock_items": low_stock_items,
        }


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
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Add a new inventory item (store admin operation)."""
    _ensure_seeded(db_path)
    if price < 0 or stock_qty < 0 or reorder_threshold < 0 or reorder_qty < 1:
        return {"success": False, "error": "Price, stock, and threshold must be non-negative."}

    with db_session(db_path) as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO inventory (
                    sku, name, category, unit, price, gst_rate,
                    stock_qty, reorder_threshold, reorder_qty
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sku.strip().upper(),
                    name.strip(),
                    category.strip().lower(),
                    unit.strip(),
                    round(float(price), 2),
                    round(float(gst_rate), 2),
                    int(stock_qty),
                    int(reorder_threshold),
                    int(reorder_qty),
                ),
            )
        except sqlite3.IntegrityError as err:
            return {"success": False, "error": f"Duplicate or invalid item data: {err}"}

        item_id = int(cur.lastrowid)
        alias_set = {name.lower().strip()}
        if aliases:
            alias_set.update(a.lower().strip() for a in aliases if a.strip())
        for alias in alias_set:
            conn.execute(
                "INSERT OR IGNORE INTO item_aliases (item_id, alias) VALUES (?, ?)",
                (item_id, alias),
            )

        row = conn.execute("SELECT * FROM inventory WHERE item_id = ?", (item_id,)).fetchone()
        return {"success": True, "item": _row_to_item(row), "aliases": sorted(alias_set)}


def modify_item_price(
    item_query: str,
    new_price: float,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update the unit price of an inventory item (store admin operation)."""
    _ensure_seeded(db_path)
    if new_price < 0:
        return {"success": False, "error": "new_price must be non-negative."}

    with db_session(db_path) as conn:
        item, _ = _resolve_single_item(conn, item_query)
        if not item:
            return {"success": False, "error": f"Item '{item_query}' not found."}

        rounded = round(float(new_price), 2)
        conn.execute(
            "UPDATE inventory SET price = ?, updated_at = datetime('now') WHERE item_id = ?",
            (rounded, item["item_id"]),
        )
        return {
            "success": True,
            "item_id": item["item_id"],
            "name": item["name"],
            "old_price": item["price"],
            "new_price": rounded,
        }


def delete_inventory_item(
    item_query: str,
    hard_delete: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Deactivate (soft-delete) or hard-delete an inventory item (store admin operation)."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        item, _ = _resolve_single_item(conn, item_query, include_inactive=True)
        if not item:
            return {"success": False, "error": f"Item '{item_query}' not found."}

        referenced = conn.execute(
            "SELECT COUNT(*) FROM order_items WHERE item_id = ?",
            (item["item_id"],),
        ).fetchone()[0]

        if hard_delete and referenced == 0:
            conn.execute("DELETE FROM inventory WHERE item_id = ?", (item["item_id"],))
            return {"success": True, "action": "hard_deleted", "item_id": item["item_id"], "name": item["name"]}

        conn.execute(
            "UPDATE inventory SET is_active = 0, updated_at = datetime('now') WHERE item_id = ?",
            (item["item_id"],),
        )
        return {
            "success": True,
            "action": "deactivated",
            "item_id": item["item_id"],
            "name": item["name"],
            "note": "Soft-deleted because order history references this item." if hard_delete and referenced else None,
        }


def generate_bill(
    telegram_id: str,
    items: list[dict[str, Any]],
    confirm_order: bool = False,
    discount_pct: float | None = None,
    notes: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Compute itemized quote or confirm and persist a customer bill."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    if not tid or not items:
        return {"success": False, "error": "telegram_id and at least one item are required."}

    with db_session(db_path, immediate=confirm_order) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO customers (telegram_id, preferred_language) VALUES (?, 'english')",
            (tid,),
        )
        cust = conn.execute(
            "SELECT loyalty_discount_pct, name, phone, address, profile_completed FROM customers WHERE telegram_id = ?",
            (tid,),
        ).fetchone()

        if confirm_order:
            missing_fields = _missing_profile_fields(cust)
            if missing_fields:
                return {
                    "success": False,
                    "error": (
                        "PROFILE_INCOMPLETE: Mandatory customer details missing before order confirmation: "
                        + ", ".join(missing_fields)
                    ),
                    "missing_profile_fields": missing_fields,
                }

        effective_discount_pct = (
            float(discount_pct)
            if discount_pct is not None
            else float(cust["loyalty_discount_pct"] if cust else 0.0)
        )
        effective_discount_pct = max(0.0, min(effective_discount_pct, 50.0))

        line_items: list[dict[str, Any]] = []
        out_of_stock: list[dict[str, Any]] = []

        for entry in items:
            ref = entry.get("item_id") if entry.get("item_id") is not None else entry.get("item_query") or entry.get("name")
            qty = _extract_entry_qty(entry)
            if ref is None or qty <= 0 or qty > 100:
                return {
                    "success": False,
                    "error": f"Invalid quantity for '{ref}': must be between 1 and 100 per item.",
                }

            item, _ = _resolve_single_item(conn, ref)
            if not item:
                return {"success": False, "error": f"Item not found: {ref}"}

            if item["stock_qty"] < qty:
                out_of_stock.append(
                    {
                        "item_id": item["item_id"],
                        "name": item["name"],
                        "requested_qty": qty,
                        "status": "out_of_stock" if item["stock_qty"] == 0 else "insufficient_stock",
                    }
                )
                continue

            base_amount = round(item["price"] * qty, 2)
            disc_amount = round(base_amount * (effective_discount_pct / 100.0), 2)
            taxable = round(base_amount - disc_amount, 2)
            gst_amount = round(taxable * (item["gst_rate"] / 100.0), 2)
            line_total = round(taxable + gst_amount, 2)

            line_items.append(
                {
                    "item_id": item["item_id"],
                    "name": item["name"],
                    "unit": item["unit"],
                    "qty": qty,
                    "unit_price": item["price"],
                    "gst_rate": item["gst_rate"],
                    "base_amount": base_amount,
                    "discount_amount": disc_amount,
                    "gst_amount": gst_amount,
                    "line_total": line_total,
                    "_prev_stock": item["stock_qty"],
                    "_reorder_threshold": item["reorder_threshold"],
                    "_reorder_qty": item["reorder_qty"],
                }
            )

        if out_of_stock:
            return {
                "success": False,
                "error": "Insufficient stock for one or more items. Suggest substitutes and confirm with customer first.",
                "out_of_stock": out_of_stock,
            }

        subtotal = round(sum(li["base_amount"] for li in line_items), 2)
        discount_total = round(sum(li["discount_amount"] for li in line_items), 2)
        tax_total = round(sum(li["gst_amount"] for li in line_items), 2)
        grand_total = round(sum(li["line_total"] for li in line_items), 2)

        order_id = f"ORD-{uuid.uuid4().hex[:8].upper()}" if confirm_order else "PREVIEW"
        low_stock_items: list[dict[str, Any]] = []
        if confirm_order:
            cust_name = (cust["name"] if cust else "") or "Customer"
            cust_phone = (cust["phone"] if cust else "") or ""
            cust_addr = (cust["address"] if cust else "") or ""
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, telegram_id, status, subtotal, discount_amount, tax_amount,
                    total_amount, stock_deducted, stock_restored,
                    customer_name_snapshot, customer_phone_snapshot, delivery_address, notes
                )
                VALUES (?, ?, 'confirmed', ?, ?, ?, ?, 1, 0, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    tid,
                    subtotal,
                    discount_total,
                    tax_total,
                    grand_total,
                    cust_name,
                    cust_phone,
                    cust_addr,
                    notes,
                ),
            )
            for li in line_items:
                conn.execute(
                    """
                    INSERT INTO order_items (order_id, item_id, item_name_snapshot, qty, unit_price, gst_rate, gst_amount, line_total)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        li["item_id"],
                        li["name"],
                        li["qty"],
                        li["unit_price"],
                        li["gst_rate"],
                        li["gst_amount"],
                        li["line_total"],
                    ),
                )
                new_stock = li["_prev_stock"] - li["qty"]
                conn.execute(
                    "UPDATE inventory SET stock_qty = ?, updated_at = datetime('now') WHERE item_id = ?",
                    (new_stock, li["item_id"]),
                )
                _log_stock_movement(
                    conn,
                    item_id=li["item_id"],
                    item_name=li["name"],
                    delta=-li["qty"],
                    previous_qty=li["_prev_stock"],
                    new_qty=new_stock,
                    actor="ai_order",
                    reason=f"Order {order_id}",
                )
                if new_stock <= li["_reorder_threshold"]:
                    low_stock_items.append(
                        {
                            "item_id": li["item_id"],
                            "name": li["name"],
                            "current_stock": new_stock,
                            "reorder_threshold": li["_reorder_threshold"],
                            "reorder_qty": li["_reorder_qty"],
                        }
                    )

    for li in line_items:
        li.pop("_prev_stock", None)
        li.pop("_reorder_threshold", None)
        li.pop("_reorder_qty", None)

    admin_alert_res: dict[str, Any] | None = None
    reorder_alerts_sent: list[dict[str, Any]] = []
    if confirm_order:
        for low in low_stock_items:
            reorder_alerts_sent.append(
                send_supplier_reorder_alert(
                    item_id=low["item_id"],
                    current_stock=low["current_stock"],
                    reorder_qty=low["reorder_qty"],
                    db_path=db_path,
                )
            )
        admin_alert_res = notify_admin_new_order(order_id=order_id, db_path=db_path)

    return {
        "success": True,
        "status": "confirmed" if confirm_order else "preview",
        "order_id": order_id,
        "telegram_id": tid,
        "customer_name": (cust["name"] if cust and cust["name"] else "Customer"),
        "customer_phone": cust["phone"] if cust else "",
        "delivery_address": cust["address"] if cust else "",
        "discount_pct": effective_discount_pct,
        "line_items": line_items,
        "subtotal": subtotal,
        "discount_amount": discount_total,
        "tax_amount": tax_total,
        "total_amount": grand_total,
        "currency": "INR",
        "stock_deducted": bool(confirm_order),
        "low_stock_items": low_stock_items,
        "reorder_alerts_sent": reorder_alerts_sent,
        "admin_notified": admin_alert_res,
    }


def _send_telegram_api_message(chat_id: str, text: str) -> tuple[bool, str]:
    token = get_telegram_bot_token()
    cleaned = chat_id.strip()
    is_numeric_chat = cleaned.lstrip("-").isdigit()
    if not token or not is_numeric_chat:
        return False, "simulated_local"

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = [text[i : i + 4000] for i in range(0, len(text), 4000)] or [""]
    try:
        for chunk in chunks:
            resp = httpx.post(url, json={"chat_id": cleaned, "text": chunk}, timeout=15.0)
            if resp.status_code != 200 or not resp.json().get("ok"):
                return False, f"telegram_error_{resp.status_code}"
        return True, "delivered_telegram"
    except Exception as err:
        return False, f"telegram_exception:{err}"


def _send_telegram_api_document(chat_id: str, file_path: Path, caption: str = "") -> tuple[bool, str]:
    token = get_telegram_bot_token()
    cleaned = chat_id.strip()
    is_numeric_chat = cleaned.lstrip("-").isdigit()
    if not token or not is_numeric_chat:
        return False, "simulated_local"

    url = f"https://api.telegram.org/bot{token}/sendDocument"
    try:
        with file_path.open("rb") as fh:
            resp = httpx.post(
                url,
                data={"chat_id": cleaned, "caption": caption[:1000]},
                files={"document": (file_path.name, fh, "application/pdf")},
                timeout=20.0,
            )
        if resp.status_code == 200 and resp.json().get("ok"):
            return True, "delivered_telegram"
        return False, f"telegram_error_{resp.status_code}"
    except Exception as err:
        return False, f"telegram_exception:{err}"


def _send_channel_api_message(recipient_id: str, text: str) -> tuple[bool, str]:
    """Dispatch text notifications to either WhatsApp (`wa:<digits>`) or Telegram (`chat_id`)."""
    if is_whatsapp_id(recipient_id):
        return send_whatsapp_text(recipient_id, text)
    return _send_telegram_api_message(recipient_id, text)


def _send_channel_api_document(recipient_id: str, file_path: Path, caption: str = "") -> tuple[bool, str]:
    """Dispatch PDF documents to either WhatsApp (`wa:<digits>`) or Telegram (`chat_id`)."""
    if is_whatsapp_id(recipient_id):
        return send_whatsapp_document(recipient_id, file_path, caption=caption)
    return _send_telegram_api_document(recipient_id, file_path, caption=caption)


def send_supplier_reorder_alert(
    item_id: int,
    current_stock: int | None = None,
    reorder_qty: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Create a supplier reorder alert when stock drops at or below threshold."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM inventory WHERE item_id = ?", (int(item_id),)).fetchone()
        if not row:
            return {"success": False, "error": f"Item ID {item_id} not found."}

        stock_now = int(current_stock if current_stock is not None else row["stock_qty"])
        if stock_now > row["reorder_threshold"]:
            return {
                "success": True,
                "skipped": True,
                "reason": (
                    f"{row['name']} stock ({stock_now}) is above reorder threshold "
                    f"({row['reorder_threshold']})."
                ),
            }
        suggested_qty = int(reorder_qty if reorder_qty is not None else row["reorder_qty"])

        recent_dup = conn.execute(
            """
            SELECT alert_id FROM reorder_alerts
            WHERE item_id = ? AND status = 'sent' AND stock_at_alert = ?
              AND datetime(created_at) >= datetime('now', '-1 hour')
            """,
            (row["item_id"], stock_now),
        ).fetchone()
        if recent_dup:
            return {
                "success": True,
                "deduplicated": True,
                "alert_id": recent_dup["alert_id"],
                "item_name": row["name"],
            }

        cur = conn.execute(
            """
            INSERT INTO reorder_alerts (item_id, stock_at_alert, threshold, suggested_reorder_qty, status)
            VALUES (?, ?, ?, ?, 'sent')
            """,
            (row["item_id"], stock_now, row["reorder_threshold"], suggested_qty),
        )
        alert_id = int(cur.lastrowid)

        msg = (
            f"[REORDER ALERT #{alert_id}] {row['name']} (SKU: {row['sku']}) "
            f"is low: {stock_now} left (threshold {row['reorder_threshold']}). "
            f"Suggested reorder: {suggested_qty} {row['unit']} from {row['supplier_name']}."
        )
        supplier_chat = get_supplier_telegram_id()
        channel_status = "logged_only"
        if supplier_chat:
            _, channel_status = _send_channel_api_message(supplier_chat, msg)

        conn.execute(
            """
            INSERT INTO notifications_log (telegram_id, order_id, channel, status, message)
            VALUES (?, NULL, 'supplier_alert', ?, ?)
            """,
            (supplier_chat or row["supplier_contact"], channel_status, msg),
        )

        return {
            "success": True,
            "alert_id": alert_id,
            "item_id": row["item_id"],
            "item_name": row["name"],
            "stock_at_alert": stock_now,
            "suggested_reorder_qty": suggested_qty,
            "supplier_name": row["supplier_name"],
            "delivery_status": channel_status,
        }


def send_telegram_notification(
    telegram_id: str,
    message: str,
    order_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Send an order confirmation / receipt to a customer (Telegram or WhatsApp `wa:<digits>`) and log it."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    if not tid or not message.strip():
        return {"success": False, "error": "telegram_id and message are required."}

    channel = "whatsapp" if is_whatsapp_id(tid) else "telegram"
    delivered, status = _send_channel_api_message(tid, message)
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO notifications_log (telegram_id, order_id, channel, status, message)
            VALUES (?, ?, ?, ?, ?)
            """,
            (tid, order_id, channel, status, message),
        )

    return {
        "success": True,
        "telegram_id": tid,
        "order_id": order_id,
        "channel": channel,
        "delivered_via_telegram_api": delivered,
        "delivered": delivered,
        "status": status,
    }


def log_tool_audit(
    *,
    telegram_id: str | None,
    model_used: str | None,
    tool_name: str,
    arguments: dict[str, Any],
    result: Any,
    is_error: bool = False,
    db_path: Path | None = None,
) -> None:
    """Persist an audit record of an MCP tool call."""
    _ensure_seeded(db_path)
    summary = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    if len(summary) > 1200:
        summary = summary[:1197] + "..."
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO tool_audit_log (telegram_id, model_used, tool_name, arguments_json, result_summary, is_error)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_id,
                model_used,
                tool_name,
                json.dumps(arguments, ensure_ascii=False),
                summary,
                1 if is_error else 0,
            ),
        )


def get_model_settings(db_path: Path | None = None) -> dict[str, Any]:
    """Return active Groq model and fallback chain from store_settings."""
    _ensure_seeded(db_path)
    env_models = get_groq_models()
    with db_session(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM store_settings").fetchall()
        settings = {r["key"]: r["value"] for r in rows}

    active = settings.get("active_model") or env_models[0]
    raw_fallback = settings.get("fallback_models") or ",".join(env_models)
    fallback = [m.strip() for m in raw_fallback.split(",") if m.strip()] or list(env_models)
    if active not in fallback:
        fallback.insert(0, active)
    return {"active_model": active, "fallback_models": fallback}


def set_active_model(
    model_name: str,
    fallback_models: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Set the active Groq model (and optional fallback order) in store_settings."""
    _ensure_seeded(db_path)
    cleaned = model_name.strip()
    if not cleaned:
        return {"success": False, "error": "Model name cannot be empty."}

    current = get_model_settings(db_path)
    chain = list(fallback_models) if fallback_models else list(current["fallback_models"])
    if cleaned not in chain:
        chain.insert(0, cleaned)
    else:
        chain = [cleaned] + [m for m in chain if m != cleaned]

    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO store_settings (key, value, updated_at)
            VALUES ('active_model', ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
            """,
            (cleaned,),
        )
        conn.execute(
            """
            INSERT INTO store_settings (key, value, updated_at)
            VALUES ('fallback_models', ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
            """,
            (",".join(chain),),
        )

    return {"success": True, "active_model": cleaned, "fallback_models": chain}


VALID_LANGUAGE_MODES = ("auto_per_user", "english_only", "hinglish_only")


def get_language_mode(db_path: Path | None = None) -> str:
    """Return store language mode ('auto_per_user', 'english_only', or 'hinglish_only')."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM store_settings WHERE key = 'language_mode'"
        ).fetchone()
    mode = row["value"] if row else "auto_per_user"
    return mode if mode in VALID_LANGUAGE_MODES else "auto_per_user"


def set_language_mode(mode: str, db_path: Path | None = None) -> dict[str, Any]:
    """Persist admin reply language mode in store_settings."""
    _ensure_seeded(db_path)
    cleaned = mode.strip().lower()
    if cleaned not in VALID_LANGUAGE_MODES:
        return {
            "success": False,
            "error": f"Invalid language mode '{mode}'. Choose from: {', '.join(VALID_LANGUAGE_MODES)}.",
        }
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO store_settings (key, value, updated_at)
            VALUES ('language_mode', ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
            """,
            (cleaned,),
        )
    return {"success": True, "language_mode": cleaned}


def get_customer_language(telegram_id: str, db_path: Path | None = None) -> str:
    """Return a customer's preferred language ('english' by default)."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO customers (telegram_id, preferred_language) VALUES (?, 'english')",
            (tid,),
        )
        row = conn.execute(
            "SELECT preferred_language FROM customers WHERE telegram_id = ?",
            (tid,),
        ).fetchone()
    lang = (row["preferred_language"] if row else "english").lower()
    return lang if lang in ("english", "hinglish") else "english"


def set_customer_language(telegram_id: str, language: str, db_path: Path | None = None) -> str:
    """Persist a customer's dynamically detected or requested language preference."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    lang = language.strip().lower()
    if lang not in ("english", "hinglish"):
        lang = "english"
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO customers (telegram_id, preferred_language) VALUES (?, ?)",
            (tid, lang),
        )
        conn.execute(
            "UPDATE customers SET preferred_language = ?, updated_at = datetime('now') WHERE telegram_id = ?",
            (lang, tid),
        )
    return lang


def notify_admin_new_order(order_id: str, db_path: Path | None = None) -> dict[str, Any]:
    """Notify all configured store admins via Telegram (and log) when an order is placed."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        existing = conn.execute(
            """
            SELECT id, status FROM notifications_log
            WHERE order_id = ? AND channel = 'admin_order_alert'
            LIMIT 1
            """,
            (order_id,),
        ).fetchone()
        if existing:
            return {"success": True, "deduplicated": True, "order_id": order_id}

        ord_row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if not ord_row:
            return {"success": False, "error": f"Order '{order_id}' not found."}

        items = conn.execute(
            "SELECT item_name_snapshot, qty, line_total FROM order_items WHERE order_id = ?",
            (order_id,),
        ).fetchall()

        lines = [
            f"NEW ORDER RECEIVED: {order_id}",
            f"Customer: {ord_row['customer_name_snapshot'] or ord_row['telegram_id']} ({ord_row['customer_phone_snapshot'] or 'N/A'})",
            f"Telegram ID: {ord_row['telegram_id']}",
            f"Address: {ord_row['delivery_address'] or 'N/A'}",
            "Items:",
        ]
        for it in items:
            lines.append(f"- {it['qty']}x {it['item_name_snapshot']} = ₹{it['line_total']:.2f}")
        lines.append(
            f"Subtotal: ₹{ord_row['subtotal']:.2f} | Discount: ₹{ord_row['discount_amount']:.2f} | "
            f"GST: ₹{ord_row['tax_amount']:.2f} | TOTAL: ₹{ord_row['total_amount']:.2f}\n"
            f"Reply `/invoice {order_id}` anytime if you need the PDF invoice."
        )
        alert_msg = "\n".join(lines)

        admin_ids = sorted(get_all_admin_recipient_ids(db_path))
        auto_send_pdf = get_auto_send_admin_invoice_pdf()
        deliveries: list[dict[str, Any]] = []
        pdf_path: Path | None = None
        try:
            from utils.documents import generate_invoice_pdf

            pdf_path = generate_invoice_pdf(order_id, db_path=db_path)
        except Exception:
            pdf_path = None

        if not admin_ids:
            conn.execute(
                """
                INSERT INTO notifications_log (telegram_id, order_id, channel, status, message)
                VALUES ('ADMIN_UNCONFIGURED', ?, 'admin_order_alert', 'logged_only', ?)
                """,
                (order_id, alert_msg),
            )
            deliveries.append({"admin_id": None, "delivered": False, "status": "logged_only"})
        else:
            for admin_id in admin_ids:
                delivered, status = _send_channel_api_message(admin_id, alert_msg)
                if auto_send_pdf and pdf_path and pdf_path.exists():
                    _send_channel_api_document(admin_id, pdf_path, caption=f"Invoice {order_id}")
                conn.execute(
                    """
                    INSERT INTO notifications_log (telegram_id, order_id, channel, status, message)
                    VALUES (?, ?, 'admin_order_alert', ?, ?)
                    """,
                    (admin_id, order_id, status, alert_msg),
                )
                deliveries.append({"admin_id": admin_id, "delivered": delivered, "status": status})

    return {
        "success": True,
        "order_id": order_id,
        "invoice_pdf": str(pdf_path) if pdf_path else None,
        "deliveries": deliveries,
    }


def adjust_inventory_stock(
    item_query: str,
    delta: int,
    reason: str = "Admin adjustment",
    actor: str = "admin",
    ack_alerts: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Add (+delta) or remove (-delta) stock for an item and log to stock_movements."""
    _ensure_seeded(db_path)
    delta_int = int(delta)
    if delta_int == 0:
        return {"success": False, "error": "Quantity change cannot be zero."}

    with db_session(db_path, immediate=True) as conn:
        item, _ = _resolve_single_item(conn, item_query)
        if not item:
            return {"success": False, "error": f"Item '{item_query}' not found."}
        new_stock = item["stock_qty"] + delta_int
        if new_stock < 0:
            return {
                "success": False,
                "error": f"Cannot remove {abs(delta_int)} units from {item['name']} (only {item['stock_qty']} in stock).",
            }
        conn.execute(
            "UPDATE inventory SET stock_qty = ?, updated_at = datetime('now') WHERE item_id = ?",
            (new_stock, item["item_id"]),
        )
        _log_stock_movement(
            conn,
            item_id=item["item_id"],
            item_name=item["name"],
            delta=delta_int,
            previous_qty=item["stock_qty"],
            new_qty=new_stock,
            actor=actor,
            reason=reason.strip() or ("Restock" if delta_int > 0 else "Stock removal"),
        )
        acked = 0
        if ack_alerts and delta_int > 0 and new_stock > item["reorder_threshold"]:
            cur = conn.execute(
                "UPDATE reorder_alerts SET status = 'restocked' WHERE item_id = ? AND status = 'sent'",
                (item["item_id"],),
            )
            acked = cur.rowcount

    return {
        "success": True,
        "item_id": item["item_id"],
        "name": item["name"],
        "previous_stock": item["stock_qty"],
        "delta": delta_int,
        "added_qty": delta_int if delta_int > 0 else 0,
        "new_stock": new_stock,
        "alerts_closed": acked,
        "is_low_stock": new_stock <= item["reorder_threshold"],
    }


def restock_inventory_item(
    item_query: str,
    add_qty: int,
    ack_alerts: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Add stock when supplier delivery arrives and resolve open reorder alerts."""
    if int(add_qty) <= 0:
        return {"success": False, "error": "add_qty must be positive."}
    return adjust_inventory_stock(
        item_query=item_query,
        delta=int(add_qty),
        reason="Supplier restock",
        actor="admin",
        ack_alerts=ack_alerts,
        db_path=db_path,
    )


def update_product_details(
    item_query: str,
    *,
    name: str | None = None,
    category: str | None = None,
    unit: str | None = None,
    price: float | None = None,
    gst_rate: float | None = None,
    reorder_threshold: int | None = None,
    reorder_qty: int | None = None,
    aliases: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Update editable product catalog metadata and Hinglish aliases."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        item, _ = _resolve_single_item(conn, item_query)
        if not item:
            return {"success": False, "error": f"Item '{item_query}' not found."}

        fields: dict[str, Any] = {}
        if name is not None and name.strip():
            fields["name"] = name.strip()
        if category is not None and category.strip():
            fields["category"] = category.strip().lower()
        if unit is not None and unit.strip():
            fields["unit"] = unit.strip()
        if price is not None:
            if price < 0:
                return {"success": False, "error": "Price must be non-negative."}
            fields["price"] = round(float(price), 2)
        if gst_rate is not None:
            if gst_rate < 0:
                return {"success": False, "error": "GST rate must be non-negative."}
            fields["gst_rate"] = round(float(gst_rate), 2)
        if reorder_threshold is not None:
            fields["reorder_threshold"] = max(0, int(reorder_threshold))
        if reorder_qty is not None:
            fields["reorder_qty"] = max(1, int(reorder_qty))

        if fields:
            set_sql = ", ".join(f"{col} = ?" for col in fields)
            conn.execute(
                f"UPDATE inventory SET {set_sql}, updated_at = datetime('now') WHERE item_id = ?",
                (*fields.values(), item["item_id"]),
            )
        if aliases is not None:
            conn.execute("DELETE FROM item_aliases WHERE item_id = ?", (item["item_id"],))
            alias_set = {(fields.get("name") or item["name"]).lower().strip()}
            alias_set.update(a.lower().strip() for a in aliases if a.strip())
            for al in alias_set:
                conn.execute(
                    "INSERT OR IGNORE INTO item_aliases (item_id, alias) VALUES (?, ?)",
                    (item["item_id"], al),
                )

        updated_row = conn.execute("SELECT * FROM inventory WHERE item_id = ?", (item["item_id"],)).fetchone()
    return {"success": True, "item": _row_to_item(updated_row)}


VALID_ORDER_STATUSES = ("confirmed", "packed", "out_for_delivery", "delivered", "cancelled")


def update_order_status(
    order_id: str,
    new_status: str,
    notify_customer: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Transition an order's fulfillment status; restores stock atomically on cancellation."""
    _ensure_seeded(db_path)
    status_clean = new_status.strip().lower()
    if status_clean not in VALID_ORDER_STATUSES:
        return {
            "success": False,
            "error": f"Invalid status '{new_status}'. Choose from: {', '.join(VALID_ORDER_STATUSES)}.",
        }

    with db_session(db_path, immediate=True) as conn:
        ord_row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id.strip(),)).fetchone()
        if not ord_row:
            return {"success": False, "error": f"Order '{order_id}' not found."}

        old_status = ord_row["status"]
        restored_items: list[dict[str, Any]] = []
        if status_clean == "cancelled" and ord_row["stock_deducted"] == 1 and ord_row["stock_restored"] == 0:
            items = conn.execute(
                "SELECT item_id, item_name_snapshot, qty FROM order_items WHERE order_id = ?",
                (ord_row["order_id"],),
            ).fetchall()
            for it in items:
                inv_row = conn.execute("SELECT stock_qty FROM inventory WHERE item_id = ?", (it["item_id"],)).fetchone()
                prev_qty = int(inv_row["stock_qty"]) if inv_row else 0
                new_qty = prev_qty + int(it["qty"])
                conn.execute(
                    "UPDATE inventory SET stock_qty = ?, updated_at = datetime('now') WHERE item_id = ?",
                    (new_qty, it["item_id"]),
                )
                _log_stock_movement(
                    conn,
                    item_id=it["item_id"],
                    item_name=it["item_name_snapshot"],
                    delta=int(it["qty"]),
                    previous_qty=prev_qty,
                    new_qty=new_qty,
                    actor="admin",
                    reason=f"Order {ord_row['order_id']} cancelled",
                )
                restored_items.append({"item_id": it["item_id"], "name": it["item_name_snapshot"], "qty": it["qty"]})
            conn.execute(
                "UPDATE orders SET status = ?, stock_restored = 1, updated_at = datetime('now') WHERE order_id = ?",
                (status_clean, ord_row["order_id"]),
            )
        else:
            conn.execute(
                "UPDATE orders SET status = ?, updated_at = datetime('now') WHERE order_id = ?",
                (status_clean, ord_row["order_id"]),
            )

        cust_row = conn.execute(
            "SELECT preferred_language FROM customers WHERE telegram_id = ?",
            (ord_row["telegram_id"],),
        ).fetchone()
        pref_lang = (cust_row["preferred_language"] if cust_row else "english").lower()

    try:
        from utils.documents import generate_invoice_pdf

        generate_invoice_pdf(ord_row["order_id"], db_path=db_path)
    except Exception:
        pass

    notif_res = None
    if notify_customer and old_status != status_clean:
        addr_note = ord_row["delivery_address"] or "your address"
        if status_clean == "out_for_delivery":
            msg = (
                f"Khushkhabri Bhaiya! Aapka order {ord_row['order_id']} delivery ke liye nikal chuka hai ({addr_note}). Thodi der mein pahunch jayega!"
                if pref_lang == "hinglish"
                else f"Good news! Your order {ord_row['order_id']} is OUT FOR DELIVERY to {addr_note}. It will reach you shortly!"
            )
        elif status_clean == "delivered":
            msg = (
                f"Aapka order {ord_row['order_id']} deliver ho gaya hai! Shopping ke liye shukriya Bhaiya!"
                if pref_lang == "hinglish"
                else f"Your order {ord_row['order_id']} has been DELIVERED! Thank you for shopping with us."
            )
        elif status_clean == "cancelled":
            msg = (
                f"Aapka order {ord_row['order_id']} cancel kar diya gaya hai."
                if pref_lang == "hinglish"
                else f"Your order {ord_row['order_id']} has been cancelled."
            )
        else:
            msg = (
                f"Update Bhaiya! Aapka order {ord_row['order_id']} ab '{status_clean}' status par hai."
                if pref_lang == "hinglish"
                else f"Order update: Your order {ord_row['order_id']} is now '{status_clean}'."
            )
        notif_res = send_telegram_notification(
            telegram_id=ord_row["telegram_id"],
            message=msg,
            order_id=ord_row["order_id"],
            db_path=db_path,
        )

    return {
        "success": True,
        "order_id": ord_row["order_id"],
        "old_status": old_status,
        "new_status": status_clean,
        "restored_items": restored_items,
        "customer_notification": notif_res,
    }


def delete_order(
    order_id: str,
    restore_stock: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Permanently delete an order (optionally restoring deducted stock)."""
    _ensure_seeded(db_path)
    oid = order_id.strip()
    with db_session(db_path, immediate=True) as conn:
        ord_row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (oid,)).fetchone()
        if not ord_row:
            return {"success": False, "error": f"Order '{oid}' not found."}

        restored_items: list[dict[str, Any]] = []
        if restore_stock and ord_row["stock_deducted"] == 1 and ord_row["stock_restored"] == 0:
            items = conn.execute(
                "SELECT item_id, item_name_snapshot, qty FROM order_items WHERE order_id = ?",
                (oid,),
            ).fetchall()
            for it in items:
                if it["item_id"] is None:
                    continue
                inv_row = conn.execute("SELECT stock_qty FROM inventory WHERE item_id = ?", (it["item_id"],)).fetchone()
                if not inv_row:
                    continue
                prev_qty = int(inv_row["stock_qty"])
                new_qty = prev_qty + int(it["qty"])
                conn.execute(
                    "UPDATE inventory SET stock_qty = ?, updated_at = datetime('now') WHERE item_id = ?",
                    (new_qty, it["item_id"]),
                )
                _log_stock_movement(
                    conn,
                    item_id=it["item_id"],
                    item_name=it["item_name_snapshot"],
                    delta=int(it["qty"]),
                    previous_qty=prev_qty,
                    new_qty=new_qty,
                    actor="admin",
                    reason=f"Order {oid} deleted",
                )
                restored_items.append({"item_id": it["item_id"], "name": it["item_name_snapshot"], "qty": it["qty"]})

        conn.execute("UPDATE notifications_log SET order_id = NULL WHERE order_id = ?", (oid,))
        conn.execute("DELETE FROM order_items WHERE order_id = ?", (oid,))
        conn.execute("DELETE FROM orders WHERE order_id = ?", (oid,))

    try:
        from utils.documents import INVOICES_DIR

        pdf_file = INVOICES_DIR / f"invoice_{oid}.pdf"
        if pdf_file.exists():
            pdf_file.unlink()
    except Exception:
        pass

    return {"success": True, "order_id": oid, "restored_items": restored_items}


def get_store_profile_settings(db_path: Path | None = None) -> dict[str, str]:
    _ensure_seeded(db_path)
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


def update_store_profile_settings(
    *,
    store_name: str,
    store_address: str,
    store_phone: str = "",
    store_gstin: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    _ensure_seeded(db_path)
    pairs = {
        "store_name": store_name.strip() or "Kirana Mart",
        "store_address": store_address.strip() or "Neighbourhood Store",
        "store_phone": store_phone.strip(),
        "store_gstin": store_gstin.strip().upper(),
    }
    with db_session(db_path) as conn:
        for k, v in pairs.items():
            conn.execute(
                """
                INSERT INTO store_settings (key, value, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
                """,
                (k, v),
            )
    return {"success": True, **pairs}


def list_orders(
    status_filter: str | None = None,
    limit: int = 20,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] List recent store orders with customer delivery info."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        if status_filter and status_filter.strip().lower() in VALID_ORDER_STATUSES:
            rows = conn.execute(
                """
                SELECT order_id, telegram_id, status, total_amount,
                       customer_name_snapshot, customer_phone_snapshot, delivery_address,
                       stock_deducted, stock_restored, created_at
                FROM orders
                WHERE status = ?
                ORDER BY datetime(created_at) DESC, rowid DESC
                LIMIT ?
                """,
                (status_filter.strip().lower(), max(1, min(limit, 50))),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT order_id, telegram_id, status, total_amount,
                       customer_name_snapshot, customer_phone_snapshot, delivery_address,
                       stock_deducted, stock_restored, created_at
                FROM orders
                ORDER BY datetime(created_at) DESC, rowid DESC
                LIMIT ?
                """,
                (max(1, min(limit, 50)),),
            ).fetchall()
    return {"orders": [dict(r) for r in rows]}


def set_customer_discount(
    telegram_id: str,
    discount_pct: float,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Configure loyalty discount percentage (0-50%) for a customer."""
    _ensure_seeded(db_path)
    pct = float(discount_pct)
    if pct < 0 or pct > 50:
        return {"success": False, "error": "discount_pct must be between 0 and 50."}
    tid = str(telegram_id).strip()
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO customers (telegram_id, preferred_language) VALUES (?, 'english')",
            (tid,),
        )
        conn.execute(
            "UPDATE customers SET loyalty_discount_pct = ?, updated_at = datetime('now') WHERE telegram_id = ?",
            (round(pct, 2), tid),
        )
    return {"success": True, "telegram_id": tid, "loyalty_discount_pct": round(pct, 2)}


def get_conversation_messages(
    telegram_id: str,
    limit: int = 20,
    db_path: Path | None = None,
) -> list[dict[str, str]]:
    """Load persisted recent conversation messages for a user."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT role, content
            FROM (
                SELECT id, role, content
                FROM conversation_messages
                WHERE telegram_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) sub
            ORDER BY id ASC
            """,
            (tid, limit),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def append_conversation_turn(
    telegram_id: str,
    user_message: str,
    assistant_reply: str,
    keep_last: int = 24,
    db_path: Path | None = None,
) -> None:
    """Persist a user+assistant exchange and prune older turns per user."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO conversation_messages (telegram_id, role, content) VALUES (?, 'user', ?)",
            (tid, user_message),
        )
        conn.execute(
            "INSERT INTO conversation_messages (telegram_id, role, content) VALUES (?, 'assistant', ?)",
            (tid, assistant_reply),
        )
        conn.execute(
            """
            DELETE FROM conversation_messages
            WHERE telegram_id = ?
              AND id NOT IN (
                  SELECT id FROM conversation_messages
                  WHERE telegram_id = ?
                  ORDER BY id DESC
                  LIMIT ?
              )
            """,
            (tid, tid, keep_last),
        )


def clear_conversation_messages(telegram_id: str, db_path: Path | None = None) -> None:
    """Clear persisted chat messages for a user."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        conn.execute("DELETE FROM conversation_messages WHERE telegram_id = ?", (str(telegram_id).strip(),))


def get_all_admin_recipient_ids(db_path: Path | None = None) -> set[str]:
    """Return configured ADMIN_TELEGRAM_IDS, ADMIN_WHATSAPP_NUMBERS, plus unlocked master-key admin sessions."""
    _ensure_seeded(db_path)
    ids = set(get_admin_telegram_ids()) | set(get_admin_whatsapp_numbers())
    with db_session(db_path) as conn:
        rows = conn.execute("SELECT telegram_id FROM admin_sessions").fetchall()
        ids.update(str(r["telegram_id"]).strip() for r in rows if r["telegram_id"])
    return ids


def is_admin_user(telegram_id: str, db_path: Path | None = None) -> bool:
    """Return True if user is listed in ADMIN_TELEGRAM_IDS, ADMIN_WHATSAPP_NUMBERS, or unlocked via master key."""
    tid = str(telegram_id).strip()
    if not tid:
        return False
    if tid in get_admin_telegram_ids() or tid in get_admin_whatsapp_numbers():
        return True
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM admin_sessions WHERE telegram_id = ?",
            (tid,),
        ).fetchone()
    return row is not None


def unlock_admin_with_master_key(
    telegram_id: str,
    master_key: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Authenticate a user as Master Admin using ADMIN_MASTER_KEY."""
    _ensure_seeded(db_path)
    configured = get_admin_master_key()
    if not configured:
        return {
            "success": False,
            "error": "ADMIN_MASTER_KEY is not configured in .env yet.",
        }
    provided = (master_key or "").strip()
    if not provided or not hmac.compare_digest(provided, configured):
        return {"success": False, "error": "Invalid master key."}

    tid = str(telegram_id).strip()
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO admin_sessions (telegram_id, unlocked_at)
            VALUES (?, datetime('now'))
            ON CONFLICT(telegram_id) DO UPDATE SET unlocked_at = datetime('now')
            """,
            (tid,),
        )
    return {"success": True, "telegram_id": tid, "admin": True}


def lock_admin_session(telegram_id: str, db_path: Path | None = None) -> dict[str, Any]:
    """Revoke master-key admin session for a user."""
    _ensure_seeded(db_path)
    tid = str(telegram_id).strip()
    with db_session(db_path) as conn:
        conn.execute("DELETE FROM admin_sessions WHERE telegram_id = ?", (tid,))
    return {
        "success": True,
        "telegram_id": tid,
        "admin": tid in get_admin_telegram_ids() or tid in get_admin_whatsapp_numbers(),
    }


def find_customer_orders_and_invoices(
    query: str,
    limit: int = 25,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Look up orders and customer details by Order ID, full/partial Customer Name, or Phone."""
    _ensure_seeded(db_path)
    q = (query or "").strip()
    if not q:
        return {"success": False, "error": "Please provide an order ID, customer name, or phone number."}

    like_pat = f"%{q.lower()}%"
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT o.order_id, o.telegram_id, o.status, o.total_amount, o.created_at,
                   COALESCE(NULLIF(o.customer_name_snapshot, ''), NULLIF(c.name, ''), o.telegram_id) AS full_name,
                   COALESCE(NULLIF(o.customer_phone_snapshot, ''), c.phone, '') AS phone,
                   COALESCE(NULLIF(o.delivery_address, ''), c.address, '') AS delivery_address
            FROM orders o
            LEFT JOIN customers c ON c.telegram_id = o.telegram_id
            WHERE LOWER(o.order_id) LIKE ?
               OR LOWER(COALESCE(o.customer_name_snapshot, '')) LIKE ?
               OR LOWER(COALESCE(c.name, '')) LIKE ?
               OR LOWER(COALESCE(o.customer_phone_snapshot, '')) LIKE ?
               OR LOWER(COALESCE(c.phone, '')) LIKE ?
               OR LOWER(o.telegram_id) = ?
            ORDER BY datetime(o.created_at) DESC, o.rowid DESC
            LIMIT ?
            """,
            (like_pat, like_pat, like_pat, like_pat, like_pat, q.lower(), max(1, min(limit, 50))),
        ).fetchall()

        grouped: dict[str, dict[str, Any]] = {}
        for r in rows:
            tid = str(r["telegram_id"])
            if tid not in grouped:
                grouped[tid] = {
                    "telegram_id": tid,
                    "full_name": r["full_name"],
                    "phone": r["phone"],
                    "delivery_address": r["delivery_address"],
                    "orders": [],
                }
            items = conn.execute(
                "SELECT item_name_snapshot, qty, line_total FROM order_items WHERE order_id = ?",
                (r["order_id"],),
            ).fetchall()
            grouped[tid]["orders"].append(
                {
                    "order_id": r["order_id"],
                    "status": r["status"],
                    "total_amount": float(r["total_amount"]),
                    "created_at": r["created_at"],
                    "items_summary": ", ".join(f"{it['qty']}x {it['item_name_snapshot']}" for it in items),
                }
            )

    customers_list = list(grouped.values())
    total_orders = sum(len(c["orders"]) for c in customers_list)
    return {
        "success": True,
        "query": q,
        "total_matching_customers": len(customers_list),
        "total_matching_orders": total_orders,
        "ambiguous": len(customers_list) > 1 or total_orders > 1,
        "customers": customers_list,
    }


def send_invoice_pdf(
    order_id: str,
    recipient_telegram_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Generate an order's PDF invoice and send it to the admin/recipient on Telegram."""
    _ensure_seeded(db_path)
    oid = order_id.strip().upper()
    try:
        from utils.documents import generate_invoice_pdf

        pdf_path = generate_invoice_pdf(oid, db_path=db_path)
    except Exception as err:
        return {"success": False, "error": str(err)}

    targets: list[str]
    if recipient_telegram_id and str(recipient_telegram_id).strip():
        targets = [str(recipient_telegram_id).strip()]
    else:
        targets = sorted(get_all_admin_recipient_ids(db_path))

    deliveries: list[dict[str, Any]] = []
    for tid in targets:
        ok, status = _send_channel_api_document(tid, pdf_path, caption=f"Tax Invoice {oid}")
        deliveries.append({"telegram_id": tid, "delivered": ok, "status": status})

    return {
        "success": True,
        "order_id": oid,
        "pdf_path": str(pdf_path),
        "deliveries": deliveries,
    }


def get_store_analytics_summary(
    days: int = 30,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Return store-wide revenue, order breakdown, top items, low-stock items, and customer counts."""
    _ensure_seeded(db_path)
    window = max(1, min(int(days), 365))
    with db_session(db_path) as conn:
        status_rows = conn.execute(
            """
            SELECT status, COUNT(*) AS cnt, COALESCE(SUM(total_amount), 0.0) AS amount
            FROM orders
            WHERE datetime(created_at) >= datetime('now', ?)
            GROUP BY status
            """,
            (f"-{window} days",),
        ).fetchall()
        top_items = conn.execute(
            """
            SELECT oi.item_name_snapshot AS name, SUM(oi.qty) AS qty_sold, SUM(oi.line_total) AS revenue
            FROM order_items oi
            JOIN orders o ON o.order_id = oi.order_id
            WHERE o.status != 'cancelled' AND datetime(o.created_at) >= datetime('now', ?)
            GROUP BY oi.item_name_snapshot
            ORDER BY qty_sold DESC
            LIMIT 10
            """,
            (f"-{window} days",),
        ).fetchall()
        low_stock = conn.execute(
            """
            SELECT item_id, sku, name, stock_qty, reorder_threshold
            FROM inventory
            WHERE is_active = 1 AND stock_qty <= reorder_threshold
            ORDER BY stock_qty ASC
            """
        ).fetchall()
        cust_count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        completed_cust = conn.execute("SELECT COUNT(*) FROM customers WHERE profile_completed = 1").fetchone()[0]
        total_skus = conn.execute("SELECT COUNT(*) FROM inventory WHERE is_active = 1").fetchone()[0]

    by_status = {r["status"]: {"count": r["cnt"], "revenue": round(float(r["amount"]), 2)} for r in status_rows}
    net_revenue = round(sum(v["revenue"] for st_name, v in by_status.items() if st_name != "cancelled"), 2)
    return {
        "window_days": window,
        "net_revenue": net_revenue,
        "orders_by_status": by_status,
        "top_selling_items": [dict(r) for r in top_items],
        "low_or_out_of_stock_items": [dict(r) for r in low_stock],
        "active_skus": total_skus,
        "total_customers": cust_count,
        "onboarded_customers": completed_cust,
    }


_SQL_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|TRIGGER|LOAD_EXTENSION)\b",
    re.IGNORECASE,
)


def run_admin_readonly_query(
    sql_select: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Execute a safe single-statement read-only SQL SELECT/WITH query (max 50 rows)."""
    _ensure_seeded(db_path)
    raw = (sql_select or "").strip().rstrip(";").strip()
    if not raw:
        return {"success": False, "error": "SQL query is empty."}
    if not re.match(r"^(SELECT|WITH)\b", raw, re.IGNORECASE):
        return {"success": False, "error": "Only read-only SELECT or WITH queries are permitted."}
    # Strip quoted string literals before checking delimiters, comments, and DDL/DML keywords
    unquoted = re.sub(r"'([^']|'')*'|\"([^\"]|\"\")*\"", " ", raw)
    if ";" in unquoted:
        return {"success": False, "error": "Only a single SELECT statement is allowed."}
    if "--" in unquoted or "/*" in unquoted:
        return {"success": False, "error": "SQL comments are not permitted in read-only queries."}
    if _SQL_FORBIDDEN_RE.search(unquoted):
        return {"success": False, "error": "Forbidden SQL keyword detected; read-only SELECT only."}

    conn = get_connection(db_path)
    try:
        conn.execute("PRAGMA query_only = ON;")
        rows = conn.execute(raw).fetchmany(51)
        truncated = len(rows) > 50
        result_rows = [dict(r) for r in rows[:50]]
        return {
            "success": True,
            "row_count": len(result_rows),
            "truncated": truncated,
            "rows": result_rows,
        }
    except Exception as err:
        return {"success": False, "error": f"Query error: {err}"}
    finally:
        conn.close()


def _find_khata_matches(conn: sqlite3.Connection, customer_name: str) -> list[sqlite3.Row]:
    cleaned = " ".join(customer_name.strip().split())
    lowered = cleaned.lower()
    exact = conn.execute(
        "SELECT * FROM khata_accounts WHERE customer_name_lower = ?",
        (lowered,),
    ).fetchall()
    if exact:
        return exact
    return conn.execute(
        "SELECT * FROM khata_accounts WHERE customer_name_lower LIKE ? ORDER BY customer_name ASC",
        (f"{lowered}%",),
    ).fetchall()


def khata_record_transaction(
    customer_name: str,
    tx_type: str,
    total_amount: float = 0.0,
    paid_amount: float = 0.0,
    amount: float = 0.0,
    phone: str | None = None,
    note: str = "",
    raw_input: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """[ADMIN] Record a credit (udhaar) or payment (jama) entry in the digital khata ledger."""
    _ensure_seeded(db_path)
    cleaned_name = " ".join((customer_name or "").strip().split())
    if not cleaned_name:
        return {"success": False, "error": "Customer name is required."}

    kind = (tx_type or "").strip().lower()
    if kind not in ("credit", "payment"):
        return {"success": False, "error": "tx_type must be 'credit' or 'payment'."}

    with db_session(db_path, immediate=True) as conn:
        matches = _find_khata_matches(conn, cleaned_name)
        if len(matches) > 1:
            return {
                "success": False,
                "ambiguous": True,
                "error": "Multiple customers match that name. Please pick the full name.",
                "matches": [dict(m) for m in matches],
            }

        account = matches[0] if matches else None
        if kind == "payment":
            pay_amt = round(float(amount or paid_amount), 2)
            if pay_amt <= 0:
                return {"success": False, "error": "Payment amount must be positive."}
            if not account:
                return {
                    "success": False,
                    "error": f"'{cleaned_name}' ka khata account nahi mila. Pehle udhaar entry banayein.",
                }
            prev_bal = float(account["balance_due"])
            applied = min(pay_amt, prev_bal)
            new_bal = round(max(0.0, prev_bal - applied), 2)
            total_val = 0.0
            paid_val = pay_amt
            due_delta = -round(applied, 2)
        else:
            tot_val = round(float(total_amount), 2)
            paid_val = round(float(paid_amount), 2)
            if tot_val <= 0:
                return {"success": False, "error": "Total credit amount must be positive."}
            if paid_val < 0 or paid_val > tot_val:
                return {"success": False, "error": "Paid amount cannot be negative or exceed total."}
            due_delta = round(tot_val - paid_val, 2)
            total_val = tot_val
            if not account:
                phone_clean = (phone or "").strip()
                if not phone_clean:
                    cust_row = conn.execute(
                        "SELECT phone FROM customers WHERE LOWER(name) = ? AND phone != '' LIMIT 1",
                        (cleaned_name.lower(),),
                    ).fetchone()
                    if cust_row:
                        phone_clean = cust_row["phone"]
                cur = conn.execute(
                    """
                    INSERT INTO khata_accounts (customer_name, customer_name_lower, phone, balance_due)
                    VALUES (?, ?, ?, 0.0)
                    """,
                    (cleaned_name, cleaned_name.lower(), phone_clean),
                )
                account = conn.execute(
                    "SELECT * FROM khata_accounts WHERE account_id = ?",
                    (int(cur.lastrowid),),
                ).fetchone()
            prev_bal = float(account["balance_due"])
            new_bal = round(prev_bal + due_delta, 2)

        if phone and phone.strip() and not account["phone"]:
            conn.execute(
                "UPDATE khata_accounts SET phone = ?, updated_at = datetime('now') WHERE account_id = ?",
                (phone.strip(), account["account_id"]),
            )

        conn.execute(
            "UPDATE khata_accounts SET balance_due = ?, updated_at = datetime('now') WHERE account_id = ?",
            (new_bal, account["account_id"]),
        )
        conn.execute(
            """
            INSERT INTO khata_transactions (account_id, tx_type, total_amount, paid_amount, due_delta, balance_after, note, raw_input)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (account["account_id"], kind, total_val, paid_val, due_delta, new_bal, note.strip(), raw_input.strip()),
        )

    return {
        "success": True,
        "account_id": account["account_id"],
        "customer_name": account["customer_name"],
        "tx_type": kind,
        "total_amount": total_val,
        "paid_amount": paid_val,
        "due_delta": due_delta,
        "previous_balance": prev_bal,
        "balance_after": new_bal,
    }


def khata_get_balance(customer_name: str, db_path: Path | None = None) -> dict[str, Any]:
    """[ADMIN] Query outstanding udhaar balance and recent ledger entries for a customer."""
    _ensure_seeded(db_path)
    q = (customer_name or "").strip()
    if not q:
        return {"success": False, "error": "Customer name is required."}

    with db_session(db_path) as conn:
        matches = _find_khata_matches(conn, q)
        if not matches:
            return {"success": False, "found": False, "error": f"No khata account found for '{q}'."}
        results: list[dict[str, Any]] = []
        for acc in matches:
            txs = conn.execute(
                """
                SELECT tx_type, total_amount, paid_amount, due_delta, balance_after, note, created_at
                FROM khata_transactions
                WHERE account_id = ?
                ORDER BY id DESC
                LIMIT 5
                """,
                (acc["account_id"],),
            ).fetchall()
            results.append(
                {
                    "account_id": acc["account_id"],
                    "customer_name": acc["customer_name"],
                    "phone": acc["phone"],
                    "balance_due": float(acc["balance_due"]),
                    "recent_transactions": [dict(t) for t in txs],
                }
            )

    return {
        "success": True,
        "found": True,
        "ambiguous": len(results) > 1,
        "accounts": results,
    }


def khata_today_summary(db_path: Path | None = None) -> dict[str, Any]:
    """[ADMIN] Return today's khata sales, payments collected, and total outstanding due."""
    _ensure_seeded(db_path)
    with db_session(db_path) as conn:
        today_row = conn.execute(
            """
            SELECT
                COUNT(*) AS tx_count,
                COALESCE(SUM(CASE WHEN tx_type = 'credit' THEN total_amount ELSE 0 END), 0.0) AS credit_sales_today,
                COALESCE(SUM(paid_amount), 0.0) AS cash_collected_today,
                COALESCE(SUM(CASE WHEN tx_type = 'credit' THEN due_delta ELSE 0 END), 0.0) AS new_udhaar_today
            FROM khata_transactions
            WHERE date(created_at) = date('now')
            """
        ).fetchone()
        total_due = conn.execute(
            "SELECT COALESCE(SUM(balance_due), 0.0) AS total_due, COUNT(*) AS accounts FROM khata_accounts"
        ).fetchone()

    return {
        "success": True,
        "tx_count_today": int(today_row["tx_count"]),
        "credit_sales_today": round(float(today_row["credit_sales_today"]), 2),
        "cash_collected_today": round(float(today_row["cash_collected_today"]), 2),
        "new_udhaar_today": round(float(today_row["new_udhaar_today"]), 2),
        "total_outstanding_due": round(float(total_due["total_due"]), 2),
        "total_khata_accounts": int(total_due["accounts"]),
    }


def khata_prepare_whatsapp_reminder(customer_name: str, db_path: Path | None = None) -> dict[str, Any]:
    """[ADMIN] Build a Hinglish WhatsApp payment reminder message and wa.me click-to-chat URL."""
    bal_res = khata_get_balance(customer_name, db_path=db_path)
    if not bal_res.get("success"):
        return bal_res
    if bal_res.get("ambiguous"):
        return {
            "success": False,
            "ambiguous": True,
            "error": "Multiple customers match. Choose the exact full name.",
            "accounts": bal_res["accounts"],
        }
    acc = bal_res["accounts"][0]
    due = float(acc["balance_due"])
    if due <= 0:
        return {
            "success": True,
            "nothing_due": True,
            "customer_name": acc["customer_name"],
            "balance_due": 0.0,
            "message": f"{acc['customer_name']} ka kuch baaki nahi hai.",
        }

    text = f"Namaste {acc['customer_name']} ji, aapka ₹{due:,.2f} baaki hai. Dhanyavaad."
    digits = re.sub(r"\D+", "", acc.get("phone") or "")
    if len(digits) == 10:
        digits = "91" + digits
    wa_url = (
        f"https://wa.me/{digits}?text={urllib.parse.quote(text)}"
        if digits
        else f"https://wa.me/?text={urllib.parse.quote(text)}"
    )
    return {
        "success": True,
        "nothing_due": False,
        "customer_name": acc["customer_name"],
        "phone": acc.get("phone") or "",
        "balance_due": due,
        "reminder_text": text,
        "whatsapp_url": wa_url,
    }
