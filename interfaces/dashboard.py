"""Multi-page Streamlit Store Admin & Live MCP Dashboard for Kirana Uncle AI."""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from db.seed_data import seed_database  # noqa: E402
from mcp_server import tools as db_tools  # noqa: E402

st.set_page_config(
    page_title="Kirana Uncle AI - Store Console",
    page_icon=":material/storefront:",
    layout="wide",
)

seed_database()

if "live_watch" not in st.session_state:
    st.session_state.live_watch = True

with st.sidebar:
    store_info = db_tools.get_store_profile_settings()
    st.markdown(f"### :material/storefront: {store_info['store_name']}")
    st.caption(store_info["store_address"] or "Store Operations Console")
    st.session_state.live_watch = st.toggle(
        "Live auto-refresh (4s)",
        value=st.session_state.live_watch,
        key="global_live_watch_toggle",
        help="Automatically refresh stock, orders, and AI activity every 4 seconds.",
    )
    if st.button("Refresh now", icon=":material/refresh:", width="stretch", key="global_refresh_btn"):
        st.rerun()

page = st.navigation(
    [
        st.Page(
            "app_pages/inventory_page.py",
            title="Stocks & products",
            icon=":material/inventory_2:",
            help=(
                "View all store stock on one page, add or delete products, "
                "adjust stock (+/-), and watch AI stock deductions live."
            ),
        ),
        st.Page(
            "app_pages/orders_page.py",
            title="Orders & invoices",
            icon=":material/receipt_long:",
            help=(
                "Manage recent orders, toggle Out for Delivery / Delivered with Telegram alerts, "
                "download PDF invoices, export to Excel, and delete orders."
            ),
        ),
        st.Page(
            "app_pages/khata_page.py",
            title="Digital Khata",
            icon=":material/menu_book:",
            help=(
                "Voice & Hinglish digital udhaar ledger, customer payment tracking, "
                "daily credit sales summary, CSV export, and WhatsApp payment reminders."
            ),
        ),
        st.Page(
            "app_pages/customers_alerts_page.py",
            title="Customers & alerts",
            icon=":material/group:",
            help=(
                "Manage customer profiles, loyalty discounts, low-stock reorder alerts, "
                "and outgoing Telegram notifications."
            ),
        ),
        st.Page(
            "app_pages/ai_admin_page.py",
            title="AI monitor & settings",
            icon=":material/smart_toy:",
            help=(
                "Inspect live MCP tool logs, configure Groq models and store language policy, "
                "edit store invoice details, and run test chats."
            ),
        ),
    ],
    position="top",
)

st.title(page.title, icon=page.icon)
page.run()
