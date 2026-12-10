"""Shared database query and async helpers for the Kirana Uncle AI Streamlit dashboard."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from db.database import db_session  # noqa: E402
from db.seed_data import seed_database  # noqa: E402


def run_async(coro):
    return asyncio.run(coro)


def load_inventory_df() -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        df = pd.read_sql_query(
            """
            SELECT i.item_id, i.sku, i.name, i.category, i.unit, i.price, i.gst_rate,
                   i.stock_qty, i.reorder_threshold, i.reorder_qty, i.supplier_name,
                   COALESCE(GROUP_CONCAT(a.alias, ', '), '') AS aliases
            FROM inventory i
            LEFT JOIN item_aliases a ON a.item_id = i.item_id
            WHERE i.is_active = 1
            GROUP BY i.item_id
            ORDER BY i.stock_qty ASC, i.name ASC
            """,
            conn,
        )
    if not df.empty:
        def _status_label(row) -> str:
            if row["stock_qty"] == 0:
                return "Out of stock"
            if row["stock_qty"] <= row["reorder_threshold"]:
                return "Low stock"
            return "In stock"

        df["stock_status"] = df.apply(_status_label, axis=1)
    else:
        df["stock_status"] = pd.Series(dtype="string")
    return df


def load_stock_movements_df(limit: int = 100) -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT id, created_at, item_name, delta, previous_qty, new_qty, actor, reason
            FROM stock_movements
            ORDER BY id DESC
            LIMIT ?
            """,
            conn,
            params=(limit,),
        )


def load_orders_df(limit: int = 200) -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT o.order_id, o.created_at, o.status,
                   COALESCE(NULLIF(o.customer_name_snapshot, ''), NULLIF(c.name, ''), o.telegram_id) AS customer_name,
                   COALESCE(NULLIF(o.customer_phone_snapshot, ''), c.phone, '') AS phone,
                   COALESCE(NULLIF(o.delivery_address, ''), c.address, '') AS delivery_address,
                   o.telegram_id, o.subtotal, o.discount_amount, o.tax_amount, o.total_amount,
                   o.stock_deducted, o.stock_restored
            FROM orders o
            LEFT JOIN customers c ON c.telegram_id = o.telegram_id
            ORDER BY datetime(o.created_at) DESC, o.rowid DESC
            LIMIT ?
            """,
            conn,
            params=(limit,),
        )


def load_order_items_df(order_id: str) -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT item_name_snapshot AS item_name, qty, unit_price, gst_rate, gst_amount, line_total
            FROM order_items
            WHERE order_id = ?
            ORDER BY id ASC
            """,
            conn,
            params=(order_id,),
        )


def load_top_products_df(limit: int = 10) -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT oi.item_name_snapshot AS product, SUM(oi.qty) AS units_sold, SUM(oi.line_total) AS revenue
            FROM order_items oi
            JOIN orders o ON o.order_id = oi.order_id
            WHERE o.status != 'cancelled'
            GROUP BY oi.item_name_snapshot
            ORDER BY units_sold DESC
            LIMIT ?
            """,
            conn,
            params=(limit,),
        )


def load_customers_df() -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT c.telegram_id, c.name, c.phone, c.address, c.profile_completed,
                   c.preferred_language, c.loyalty_discount_pct,
                   COUNT(o.order_id) AS order_count,
                   COALESCE(SUM(CASE WHEN o.status != 'cancelled' THEN o.total_amount ELSE 0 END), 0.0) AS total_spent
            FROM customers c
            LEFT JOIN orders o ON o.telegram_id = c.telegram_id
            GROUP BY c.telegram_id
            ORDER BY datetime(c.updated_at) DESC
            """,
            conn,
        )


def load_alerts_df() -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT r.alert_id, i.name AS item_name, i.sku, r.stock_at_alert,
                   r.threshold, r.suggested_reorder_qty, r.status, r.created_at
            FROM reorder_alerts r
            JOIN inventory i ON i.item_id = r.item_id
            ORDER BY datetime(r.created_at) DESC, r.alert_id DESC
            LIMIT 100
            """,
            conn,
        )


def load_notifications_df() -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT id, created_at, telegram_id, order_id, channel, status, message
            FROM notifications_log
            ORDER BY id DESC
            LIMIT 100
            """,
            conn,
        )


def get_db_pulse_token() -> tuple[str, int, str, int, int]:
    """Return a lightweight fingerprint of DB mutations for change-driven live UI updates."""
    seed_database()
    with db_session() as conn:
        inv_ts = conn.execute("SELECT COALESCE(MAX(updated_at), '') FROM inventory").fetchone()[0]
        move_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM stock_movements").fetchone()[0]
        ord_sig = conn.execute(
            "SELECT COUNT(*) || ':' || COALESCE(MAX(updated_at), '') FROM orders"
        ).fetchone()[0]
        audit_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM tool_audit_log").fetchone()[0]
        khata_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM khata_transactions").fetchone()[0]
    return (str(inv_ts), int(move_id), str(ord_sig), int(audit_id), int(khata_id))


def attach_live_watcher(enabled: bool) -> None:
    """Poll DB pulse every 4s and trigger an app rerun only when AI/DB changes occur."""
    import streamlit as st

    if "db_pulse_token" not in st.session_state:
        st.session_state.db_pulse_token = get_db_pulse_token()

    @st.fragment(run_every=4 if enabled else None)
    def _watcher() -> None:
        if not enabled:
            return
        latest = get_db_pulse_token()
        if latest != st.session_state.db_pulse_token:
            st.session_state.db_pulse_token = latest
            st.rerun(scope="app")

    _watcher()


def load_khata_accounts_df() -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT account_id, customer_name, phone, balance_due, updated_at
            FROM khata_accounts
            ORDER BY balance_due DESC, customer_name ASC
            """,
            conn,
        )


def load_khata_transactions_df(limit: int = 100) -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT t.id, t.created_at, a.customer_name, t.tx_type, t.total_amount,
                   t.paid_amount, t.due_delta, t.balance_after, t.note
            FROM khata_transactions t
            JOIN khata_accounts a ON a.account_id = t.account_id
            ORDER BY t.id DESC
            LIMIT ?
            """,
            conn,
            params=(limit,),
        )


def load_audit_df() -> pd.DataFrame:
    seed_database()
    with db_session() as conn:
        return pd.read_sql_query(
            """
            SELECT id, created_at, telegram_id, model_used, tool_name,
                   arguments_json, result_summary, is_error
            FROM tool_audit_log
            ORDER BY id DESC
            LIMIT 120
            """,
            conn,
        )
