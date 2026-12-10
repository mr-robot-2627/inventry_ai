"""Orders, fulfillment toggles (Telegram notifications), PDF invoices, Excel export & deletion."""

from __future__ import annotations

import streamlit as st

from interfaces.dashboard_data import (
    attach_live_watcher,
    get_db_pulse_token,
    load_order_items_df,
    load_orders_df,
    load_top_products_df,
)
from mcp_server import tools as db_tools
from utils.documents import export_orders_excel, generate_invoice_pdf, get_invoice_pdf_bytes

attach_live_watcher(bool(st.session_state.get("live_watch", True)))


@st.dialog("Delete order")
def _delete_order_dialog(order_id: str, customer_name: str, stock_deducted: bool, stock_restored: bool) -> None:
    st.warning(
        f"Permanently delete order **{order_id}** for **{customer_name}**?",
        title="Confirm order deletion",
    )
    restore = False
    if stock_deducted and not stock_restored:
        restore = st.checkbox(
            "Restore deducted stock back to inventory",
            value=True,
            key=f"restore_stock_cb_{order_id}",
        )
    with st.container(horizontal=True, horizontal_alignment="right"):
        if st.button("Cancel", key=f"cancel_del_ord_{order_id}"):
            st.rerun()
        if st.button("Delete order", type="primary", key=f"confirm_del_ord_{order_id}"):
            res = db_tools.delete_order(order_id, restore_stock=restore)
            if res.get("success"):
                st.session_state.pop("manage_selected_order_id", None)
                st.session_state.db_pulse_token = get_db_pulse_token()
                st.rerun()
            else:
                st.error(str(res.get("error")), title="Delete failed")


orders_df = load_orders_df()

# KPI Row
total_orders = len(orders_df)
pending_count = int(orders_df["status"].isin(["confirmed", "packed"]).sum()) if not orders_df.empty else 0
out_count = int((orders_df["status"] == "out_for_delivery").sum()) if not orders_df.empty else 0
delivered_count = int((orders_df["status"] == "delivered").sum()) if not orders_df.empty else 0
net_revenue = float(orders_df[orders_df["status"] != "cancelled"]["total_amount"].sum()) if not orders_df.empty else 0.0

with st.container(horizontal=True):
    st.metric("Total orders", f"{total_orders}", border=True)
    st.metric("Confirmed / packed", f"{pending_count}", border=True)
    st.metric("Out for delivery", f"{out_count}", border=True)
    st.metric("Delivered", f"{delivered_count}", border=True)
    st.metric("Net revenue", f"₹{net_revenue:,.2f}", border=True)

# Toolbar + Excel export
with st.container(horizontal=True, vertical_alignment="bottom"):
    ord_search = st.text_input(
        "Search orders",
        type="search",
        placeholder="Search Order ID, customer name, or phone...",
        key="ord_search_input",
    )
    status_filter = st.segmented_control(
        "Order status",
        options=["all", "confirmed", "packed", "out_for_delivery", "delivered", "cancelled"],
        format_func=lambda s: s.replace("_", " ").capitalize(),
        default="all",
        key="ord_status_filter",
    )
    excel_bytes = export_orders_excel(status_filter=status_filter or "all")
    st.download_button(
        "Export Excel (.xlsx)",
        data=excel_bytes,
        file_name=f"kirana_orders_{status_filter or 'all'}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        icon=":material/table_view:",
        type="primary",
        key="export_orders_excel_btn",
    )

filtered = orders_df.copy()
if not filtered.empty:
    if status_filter and status_filter != "all":
        filtered = filtered[filtered["status"] == status_filter]
    if ord_search.strip():
        q = ord_search.strip().lower()
        mask = (
            filtered["order_id"].str.lower().str.contains(q, na=False)
            | filtered["customer_name"].str.lower().str.contains(q, na=False)
            | filtered["phone"].str.lower().str.contains(q, na=False)
        )
        filtered = filtered[mask]

col_orders, col_manage = st.columns([1.75, 1.25], gap="medium")

with col_orders:
    with st.container(border=True):
        st.subheader("Recent orders")
        if orders_df.empty:
            st.info("No orders have been placed yet.", title="Waiting for first order")
            ord_event = None
        else:
            st.caption("Click any order row to toggle status, download its PDF invoice, or delete it.")
            disp_orders = filtered[
                ["order_id", "customer_name", "phone", "total_amount", "status", "created_at"]
            ]
            ord_event = st.dataframe(
                disp_orders,
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key="recent_orders_table",
                column_config={
                    "order_id": st.column_config.TextColumn("Order ID", pinned=True),
                    "customer_name": st.column_config.TextColumn("Customer"),
                    "phone": st.column_config.TextColumn("Phone"),
                    "total_amount": st.column_config.NumberColumn("Total", format="₹%.2f"),
                    "status": st.column_config.TextColumn("Status"),
                    "created_at": st.column_config.TextColumn("Placed at"),
                },
                alt="Recent customer orders with status and totals",
            )

    top_df = load_top_products_df(limit=10)
    if not top_df.empty:
        with st.expander("Top-selling products", expanded=False):
            st.bar_chart(
                top_df,
                x="product",
                y="units_sold",
                alt="Top-selling products by units sold",
            )

with col_manage:
    with st.container(border=True):
        st.subheader("Order controls & invoice")
        if orders_df.empty:
            st.caption("Order controls, status toggles, and PDF invoice download appear here once an order arrives.")
        else:
            src_df = filtered if not filtered.empty else orders_df
            order_ids = src_df["order_id"].tolist()
            sel_idx = None
            if ord_event and getattr(ord_event, "selection", None) and ord_event.selection.rows:
                sel_idx = ord_event.selection.rows[0]
            default_oid = (
                str(src_df.iloc[sel_idx]["order_id"])
                if sel_idx is not None and sel_idx < len(src_df)
                else order_ids[0]
            )
            oid_labels = {
                str(r["order_id"]): f"{r['order_id']} — {r['customer_name']} ({r['phone'] or 'N/A'}) [₹{float(r['total_amount']):.2f}]"
                for _, r in src_df.iterrows()
            }
            chosen_oid = st.selectbox(
                "Order",
                options=order_ids,
                index=order_ids.index(default_oid) if default_oid in order_ids else 0,
                format_func=lambda oid: oid_labels.get(str(oid), str(oid)),
                key="manage_selected_order_id",
            )
            row = orders_df[orders_df["order_id"] == chosen_oid].iloc[0]
            cur_status = str(row["status"])

            badge_colors = {
                "confirmed": "blue",
                "packed": "violet",
                "out_for_delivery": "orange",
                "delivered": "green",
                "cancelled": "red",
            }
            st.badge(
                cur_status.replace("_", " ").upper(),
                color=badge_colors.get(cur_status, "gray"),
                icon=":material/local_shipping:" if cur_status == "out_for_delivery" else ":material/receipt:",
            )

            st.markdown(
                f"**Customer:** {row['customer_name']} (`{row['telegram_id']}`)  \n"
                f"**Phone:** {row['phone'] or 'N/A'}  \n"
                f"**Address:** {row['delivery_address'] or 'N/A'}"
            )

            items_df = load_order_items_df(chosen_oid)
            st.dataframe(
                items_df,
                hide_index=True,
                column_config={
                    "item_name": st.column_config.TextColumn("Item"),
                    "qty": st.column_config.NumberColumn("Qty"),
                    "unit_price": st.column_config.NumberColumn("Rate", format="₹%.2f"),
                    "gst_rate": st.column_config.NumberColumn("GST", format="%.1f%%"),
                    "gst_amount": st.column_config.NumberColumn("Tax", format="₹%.2f"),
                    "line_total": st.column_config.NumberColumn("Total", format="₹%.2f"),
                },
                alt=f"Line items for order {chosen_oid}",
            )

            st.markdown(
                f"Subtotal: ₹{float(row['subtotal']):.2f} | "
                f"Discount: -₹{float(row['discount_amount']):.2f} | "
                f"GST: ₹{float(row['tax_amount']):.2f} | "
                f"**Grand Total: ₹{float(row['total_amount']):.2f}**"
            )

            st.divider()
            st.markdown("**Customer status toggles (sends Telegram notification automatically)**")
            notify_cust = st.toggle(
                "Notify customer on Telegram when status changes",
                value=True,
                key=f"notify_cust_toggle_{chosen_oid}",
            )
            with st.container(horizontal=True):
                for status_key, label, icon in (
                    ("packed", "Packed", ":material/inventory:"),
                    ("out_for_delivery", "Out for delivery", ":material/local_shipping:"),
                    ("delivered", "Delivered", ":material/check_circle:"),
                    ("cancelled", "Cancel order", ":material/cancel:"),
                ):
                    is_current = cur_status == status_key
                    btn_type = "primary" if status_key in ("out_for_delivery", "delivered") and not is_current else "secondary"
                    if st.button(
                        label,
                        icon=icon,
                        type=btn_type,
                        disabled=is_current,
                        key=f"status_btn_{chosen_oid}_{status_key}",
                    ):
                        res = db_tools.update_order_status(chosen_oid, status_key, notify_customer=notify_cust)
                        if res.get("success"):
                            st.session_state.db_pulse_token = get_db_pulse_token()
                            notif = res.get("customer_notification") or {}
                            if notify_cust and notif:
                                st.toast(f"Order {chosen_oid} → {status_key} (Customer alert: {notif.get('status')})")
                            st.rerun()
                        else:
                            st.error(str(res.get("error")), title="Status update failed")

            st.divider()
            with st.container(horizontal=True):
                pdf_bytes = get_invoice_pdf_bytes(chosen_oid)
                st.download_button(
                    "Download PDF invoice",
                    data=pdf_bytes,
                    file_name=f"invoice_{chosen_oid}.pdf",
                    mime="application/pdf",
                    icon=":material/picture_as_pdf:",
                    type="primary",
                    key=f"dl_pdf_{chosen_oid}",
                )
                if st.button(
                    "Send PDF to customer",
                    icon=":material/send:",
                    key=f"send_pdf_cust_{chosen_oid}",
                ):
                    pdf_path = generate_invoice_pdf(chosen_oid)
                    ok, st_code = db_tools._send_channel_api_document(
                        str(row["telegram_id"]),
                        pdf_path,
                        caption=f"Tax Invoice for Order {chosen_oid}",
                    )
                    if ok:
                        st.success(f"Sent PDF invoice to {row['customer_name']} ({st_code})!", title="Sent")
                    else:
                        st.warning(
                            f"Could not deliver invoice ({st_code}). Customer can receive PDFs once bot chat/token is active.",
                            title="Not delivered",
                        )

                if st.button(
                    "Delete order",
                    icon=":material/delete_forever:",
                    key=f"open_del_ord_{chosen_oid}",
                ):
                    _delete_order_dialog(
                        chosen_oid,
                        str(row["customer_name"]),
                        bool(row["stock_deducted"]),
                        bool(row["stock_restored"]),
                    )
