"""Customers CRM, supplier reorder alerts, and notification delivery log."""

from __future__ import annotations

import streamlit as st

from interfaces.dashboard_data import (
    attach_live_watcher,
    get_db_pulse_token,
    load_alerts_df,
    load_customers_df,
    load_notifications_df,
)
from mcp_server import tools as db_tools

attach_live_watcher(bool(st.session_state.get("live_watch", True)))

cust_df = load_customers_df()
alerts_df = load_alerts_df()
notifs_df = load_notifications_df()

with st.container(border=True):
    st.subheader("Registered customers & loyalty discounts")
    if cust_df.empty:
        st.info("No customers registered yet. Customers appear here once they message your Telegram bot.", title="No customers")
    else:
        st.dataframe(
            cust_df,
            hide_index=True,
            column_config={
                "profile_completed": st.column_config.CheckboxColumn("Profile complete"),
                "loyalty_discount_pct": st.column_config.NumberColumn("Discount", format="%.1f%%"),
                "total_spent": st.column_config.NumberColumn("Total spent", format="₹%.2f"),
            },
            alt="Customer profiles, delivery addresses, language preferences, and spend",
        )
        with st.form("crm_loyalty_form"):
            c1, c2, c3 = st.columns([2, 1, 1], vertical_alignment="bottom")
            with c1:
                sel_tid = st.selectbox(
                    "Customer",
                    options=cust_df["telegram_id"].tolist(),
                    format_func=lambda tid: f"{cust_df[cust_df['telegram_id'] == tid]['name'].iloc[0] or 'Unnamed'} ({tid})",
                    key="crm_loyalty_tid",
                )
            with c2:
                disc_pct = st.number_input("Loyalty discount (%)", min_value=0.0, max_value=50.0, value=5.0, step=1.0)
            with c3:
                if st.form_submit_button("Save discount", type="primary", width="stretch"):
                    res = db_tools.set_customer_discount(sel_tid, disc_pct)
                    if res.get("success"):
                        st.success(f"Updated discount for {sel_tid} to {res['loyalty_discount_pct']}%", title="Saved")
                        st.rerun()
                    else:
                        st.error(str(res.get("error")), title="Failed")

col_a, col_n = st.columns(2, gap="medium")

with col_a:
    with st.container(border=True):
        st.subheader("Supplier low-stock reorder alerts")
        if alerts_df.empty:
            st.caption("No supplier reorder alerts triggered yet.")
        else:
            st.dataframe(
                alerts_df,
                hide_index=True,
                alt="Supplier low-stock reorder alerts",
            )
            open_alerts = alerts_df[alerts_df["status"] == "sent"]
            if not open_alerts.empty:
                with st.form("quick_restock_alert_form"):
                    sel_sku = st.selectbox("Quick restock open alert", options=open_alerts["sku"].tolist())
                    qty_add = st.number_input("Add stock qty", min_value=1, value=20, step=1)
                    if st.form_submit_button("Restock & close alert", type="primary", width="stretch"):
                        res = db_tools.restock_inventory_item(sel_sku, int(qty_add), ack_alerts=True)
                        if res.get("success"):
                            st.session_state.db_pulse_token = get_db_pulse_token()
                            st.rerun()
                        else:
                            st.error(str(res.get("error")), title="Failed")

with col_n:
    with st.container(border=True):
        st.subheader("Notification delivery log")
        chan_filter = st.segmented_control(
            "Channel",
            options=["all", "telegram", "whatsapp", "admin_order_alert", "supplier_alert"],
            default="all",
            key="notif_channel_filter",
        )
        filtered_n = notifs_df if chan_filter == "all" or not chan_filter else notifs_df[notifs_df["channel"] == chan_filter]
        if filtered_n.empty:
            st.caption("No notifications logged for this filter yet.")
        else:
            st.dataframe(
                filtered_n,
                hide_index=True,
                alt="Outgoing customer, admin, and supplier notifications log",
            )
