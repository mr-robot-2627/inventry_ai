"""Test-only sample catalog and customer fixtures (never loaded into production kirana.db)."""

from __future__ import annotations

import uuid
from pathlib import Path

from db.database import db_session
from db.seed_data import seed_database

TEST_ITEMS = [
    {
        "sku": "NOOD-MAGGI-70",
        "name": "Maggi 2-Minute Masala Noodles 70g",
        "category": "noodles",
        "unit": "pack",
        "price": 14.0,
        "gst_rate": 12.0,
        "stock_qty": 0,
        "reorder_threshold": 10,
        "reorder_qty": 48,
        "aliases": ["maggi", "maggie", "2 min noodles", "masala noodles"],
    },
    {
        "sku": "NOOD-YIPPEE-67",
        "name": "Sunfeast YiPPee! Magic Masala Noodles 67g",
        "category": "noodles",
        "unit": "pack",
        "price": 14.0,
        "gst_rate": 12.0,
        "stock_qty": 24,
        "reorder_threshold": 8,
        "reorder_qty": 36,
        "aliases": ["yippee", "yippe", "sunfeast noodles"],
    },
    {
        "sku": "DAIRY-AMUL-TAAZA-1L",
        "name": "Amul Taaza Toned Milk 1L",
        "category": "dairy",
        "unit": "1L tetra pack",
        "price": 74.0,
        "gst_rate": 0.0,
        "stock_qty": 18,
        "reorder_threshold": 6,
        "reorder_qty": 24,
        "aliases": ["doodh", "dudh", "milk", "amul doodh", "amul milk", "amul taaza"],
    },
    {
        "sku": "BISC-GOODDAY-100",
        "name": "Britannia Good Day Butter Cookies 100g",
        "category": "biscuits",
        "unit": "pack",
        "price": 20.0,
        "gst_rate": 18.0,
        "stock_qty": 16,
        "reorder_threshold": 6,
        "reorder_qty": 30,
        "aliases": ["good day", "goodday", "butter biscuit"],
    },
    {
        "sku": "BISC-PARLEG-100",
        "name": "Parle-G Original Gluco Biscuits 100g",
        "category": "biscuits",
        "unit": "pack",
        "price": 10.0,
        "gst_rate": 18.0,
        "stock_qty": 30,
        "reorder_threshold": 10,
        "reorder_qty": 50,
        "aliases": ["parle g", "parleg", "parle-g", "glucose biscuit"],
    },
    {
        "sku": "STAP-SUGAR-1KG",
        "name": "Madhur Pure & Hygienic Sugar 1kg",
        "category": "staples",
        "unit": "1kg pack",
        "price": 52.0,
        "gst_rate": 5.0,
        "stock_qty": 15,
        "reorder_threshold": 6,
        "reorder_qty": 25,
        "aliases": ["cheeni", "chini", "shakkar", "sugar"],
    },
    {
        "sku": "STAP-OIL-1L",
        "name": "Fortune Sunlite Refined Sunflower Oil 1L",
        "category": "staples",
        "unit": "1L pouch",
        "price": 142.0,
        "gst_rate": 5.0,
        "stock_qty": 6,
        "reorder_threshold": 5,
        "reorder_qty": 20,
        "aliases": ["tel", "cooking oil", "sunflower oil", "fortune oil"],
    },
]


def seed_test_store(db_path: Path) -> None:
    """Populate an isolated temporary test DB with catalog, substitutes, and history."""
    seed_database(db_path, reset=True)
    with db_session(db_path) as conn:
        sku_to_id: dict[str, int] = {}
        for item in TEST_ITEMS:
            cur = conn.execute(
                """
                INSERT INTO inventory (
                    sku, name, category, unit, price, gst_rate,
                    stock_qty, reorder_threshold, reorder_qty
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["sku"],
                    item["name"],
                    item["category"],
                    item["unit"],
                    item["price"],
                    item["gst_rate"],
                    item["stock_qty"],
                    item["reorder_threshold"],
                    item["reorder_qty"],
                ),
            )
            item_id = int(cur.lastrowid)
            sku_to_id[item["sku"]] = item_id
            for alias in item["aliases"]:
                conn.execute(
                    "INSERT OR IGNORE INTO item_aliases (item_id, alias) VALUES (?, ?)",
                    (item_id, alias.lower().strip()),
                )

        conn.execute(
            "INSERT INTO item_substitutes (item_id, substitute_item_id, priority, reason) VALUES (?, ?, 1, 'Popular noodles alternative')",
            (sku_to_id["NOOD-MAGGI-70"], sku_to_id["NOOD-YIPPEE-67"]),
        )
        conn.execute(
            """
            INSERT INTO customers (
                telegram_id, name, phone, address, profile_completed,
                preferred_language, loyalty_discount_pct
            )
            VALUES (
                'cust_rahul', 'Rahul Sharma', '+91-9876543210',
                'Flat 302, Green View Apartments, MG Road, Indiranagar, Bengaluru 560038',
                1, 'hinglish', 5.0
            )
            """
        )
        ord_id = f"ORD-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """
            INSERT INTO orders (
                order_id, telegram_id, status, subtotal, discount_amount, tax_amount, total_amount,
                stock_deducted, customer_name_snapshot, customer_phone_snapshot, delivery_address
            ) VALUES (
                ?, 'cust_rahul', 'delivered', 114.0, 5.70, 7.20, 115.50,
                1, 'Rahul Sharma', '+91-9876543210',
                'Flat 302, Green View Apartments, MG Road, Indiranagar, Bengaluru 560038'
            )
            """,
            (ord_id,),
        )
        conn.execute(
            """
            INSERT INTO order_items (order_id, item_id, item_name_snapshot, qty, unit_price, gst_rate, gst_amount, line_total)
            VALUES
                (?, ?, 'Britannia Good Day Butter Cookies 100g', 2, 20.0, 18.0, 7.20, 47.20),
                (?, ?, 'Amul Taaza Toned Milk 1L', 1, 74.0, 0.0, 0.0, 74.00)
            """,
            (ord_id, sku_to_id["BISC-GOODDAY-100"], ord_id, sku_to_id["DAIRY-AMUL-TAAZA-1L"]),
        )
