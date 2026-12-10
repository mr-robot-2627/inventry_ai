"""All Stocks & Products management page (single-page live inventory console)."""

from __future__ import annotations

import streamlit as st

from interfaces.dashboard_data import (
    attach_live_watcher,
    get_db_pulse_token,
    load_inventory_df,
    load_stock_movements_df,
)
from mcp_server import tools as db_tools
from utils.documents import export_catalog_template_csv, import_products_csv

attach_live_watcher(bool(st.session_state.get("live_watch", True)))


@st.dialog("Add new product")
def _add_product_dialog() -> None:
    with st.form("dialog_add_product_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        with c1:
            name = st.text_input("Product name *", placeholder="e.g. Amul Taaza Milk 1L")
            sku = st.text_input("SKU *", placeholder="e.g. DAIRY-AMUL-1L")
            category = st.text_input("Category", value="general")
            unit = st.text_input("Unit", value="pack")
        with c2:
            price = st.number_input("Unit price (₹) *", min_value=0.0, value=50.0, step=1.0)
            gst_rate = st.number_input("GST rate (%)", min_value=0.0, max_value=28.0, value=5.0, step=1.0)
            stock_qty = st.number_input("Opening stock *", min_value=0, value=20, step=1)
            reorder_threshold = st.number_input("Low-stock alert at", min_value=0, value=5, step=1)

        reorder_qty = st.number_input("Suggested supplier reorder qty", min_value=1, value=20, step=1)
        aliases_raw = st.text_input(
            "Hinglish / informal aliases (comma-separated)",
            placeholder="e.g. doodh, milk, amul milk",
        )
        submitted = st.form_submit_button("Add product", type="primary", width="stretch")
        if submitted:
            if not name.strip() or not sku.strip():
                st.error("Product name and SKU are required.", title="Missing fields")
                return
            aliases = [a.strip() for a in aliases_raw.split(",") if a.strip()]
            res = db_tools.add_inventory_item(
                name=name,
                sku=sku,
                category=category,
                unit=unit,
                price=float(price),
                stock_qty=int(stock_qty),
                reorder_threshold=int(reorder_threshold),
                reorder_qty=int(reorder_qty),
                gst_rate=float(gst_rate),
                aliases=aliases,
            )
            if res.get("success"):
                st.session_state.pop("manage_stock_item_select", None)
                st.session_state.db_pulse_token = get_db_pulse_token()
                st.rerun()
            else:
                st.error(str(res.get("error")), title="Could not add product")


@st.dialog("Import products from CSV")
def _import_csv_dialog() -> None:
    st.caption("Upload a CSV catalog file or download the blank column template first.")
    st.download_button(
        "Download blank CSV template",
        data=export_catalog_template_csv(),
        file_name="kirana_catalog_template.csv",
        mime="text/csv",
        icon=":material/download:",
    )
    uploaded = st.file_uploader("Choose CSV file", type=["csv"], key="csv_catalog_uploader")
    if uploaded is not None and st.button("Import products", type="primary", width="stretch"):
        res = import_products_csv(uploaded.getvalue())
        st.success(f"Imported {res['added']} product(s).", title="Import complete")
        if res["errors"]:
            st.warning("\n".join(res["errors"][:10]), title="Some rows had issues")
        if res["added"] > 0:
            st.session_state.db_pulse_token = get_db_pulse_token()
            st.rerun()


@st.dialog("Confirm delete product")
def _delete_product_dialog(item_id: int, item_name: str, stock_qty: int) -> None:
    st.warning(
        f"You are about to remove **{item_name}** (current stock: {stock_qty}).",
        title="Delete product?",
    )
    hard_del = st.checkbox(
        "Permanently delete from database (if unreferenced by past orders)",
        value=True,
        key="dialog_hard_del_cb",
    )
    with st.container(horizontal=True, horizontal_alignment="right"):
        if st.button("Cancel", key="dialog_cancel_del"):
            st.rerun()
        if st.button("Confirm delete", type="primary", key="dialog_confirm_del"):
            res = db_tools.delete_inventory_item(str(item_id), hard_delete=hard_del)
            if res.get("success"):
                st.session_state.pop("manage_stock_item_select", None)
                st.session_state.db_pulse_token = get_db_pulse_token()
                st.rerun()
            else:
                st.error(str(res.get("error")), title="Delete failed")


inv_df = load_inventory_df()

# Live KPI strip
total_skus = len(inv_df)
total_units = int(inv_df["stock_qty"].sum()) if not inv_df.empty else 0
low_count = int(((inv_df["stock_qty"] > 0) & (inv_df["stock_qty"] <= inv_df["reorder_threshold"])).sum()) if not inv_df.empty else 0
out_count = int((inv_df["stock_qty"] == 0).sum()) if not inv_df.empty else 0

with st.container(horizontal=True):
    st.metric("Active products", f"{total_skus}", border=True)
    st.metric("Total stock units", f"{total_units:,}", border=True)
    st.metric("Low stock", f"{low_count}", border=True)
    st.metric("Out of stock", f"{out_count}", border=True)

# Toolbar
with st.container(horizontal=True, vertical_alignment="bottom"):
    search_q = st.text_input(
        "Search products",
        type="search",
        placeholder="Search SKU, name, or Hinglish alias...",
        key="inv_search_input",
    )
    categories = ["All"] + sorted(inv_df["category"].dropna().unique().tolist()) if not inv_df.empty else ["All"]
    selected_cat = st.selectbox("Category", options=categories, key="inv_cat_filter")
    status_filter = st.segmented_control(
        "Stock status",
        options=["All", "In stock", "Low stock", "Out of stock"],
        default="All",
        key="inv_status_filter",
    )
    if st.button("Add product", icon=":material/add_box:", type="primary", key="open_add_product_btn"):
        _add_product_dialog()
    if st.button("Import CSV", icon=":material/upload_file:", key="open_import_csv_btn"):
        _import_csv_dialog()

filtered = inv_df.copy()
if not filtered.empty:
    if search_q.strip():
        q = search_q.strip().lower()
        mask = (
            filtered["name"].str.lower().str.contains(q, na=False)
            | filtered["sku"].str.lower().str.contains(q, na=False)
            | filtered["aliases"].str.lower().str.contains(q, na=False)
        )
        filtered = filtered[mask]
    if selected_cat != "All":
        filtered = filtered[filtered["category"] == selected_cat]
    if status_filter == "In stock":
        filtered = filtered[filtered["stock_qty"] > filtered["reorder_threshold"]]
    elif status_filter == "Low stock":
        filtered = filtered[(filtered["stock_qty"] > 0) & (filtered["stock_qty"] <= filtered["reorder_threshold"])]
    elif status_filter == "Out of stock":
        filtered = filtered[filtered["stock_qty"] == 0]

# Master-Detail All-Stocks Layout on One Page
col_table, col_detail = st.columns([2.0, 1.1], gap="medium")

with col_table:
    with st.container(border=True):
        st.subheader("All store stocks")
        if inv_df.empty:
            st.info(
                "Your store catalog is currently empty. Click **Add product** or **Import CSV** above to add real products.",
                title="No products yet",
            )
            table_event = None
        else:
            st.caption("Click any row to add/remove stock, edit pricing, or delete that product.")
            display_df = filtered[
                ["item_id", "sku", "name", "category", "unit", "price", "gst_rate", "stock_qty", "reorder_threshold", "stock_status"]
            ]
            table_event = st.dataframe(
                display_df,
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key="all_stocks_table",
                column_config={
                    "item_id": st.column_config.NumberColumn("ID"),
                    "sku": st.column_config.TextColumn("SKU", pinned=True),
                    "name": st.column_config.TextColumn("Product"),
                    "price": st.column_config.NumberColumn("Price", format="₹%.2f"),
                    "gst_rate": st.column_config.NumberColumn("GST", format="%.1f%%"),
                    "stock_qty": st.column_config.NumberColumn("Stock"),
                    "reorder_threshold": st.column_config.NumberColumn("Alert at"),
                    "stock_status": st.column_config.TextColumn("Status"),
                },
                alt="All store products and current stock levels",
            )

    with st.expander("Live stock movement log (AI orders & admin adjustments)", expanded=False):
        moves_df = load_stock_movements_df(limit=80)
        if moves_df.empty:
            st.caption("No stock movements recorded yet.")
        else:
            st.dataframe(
                moves_df,
                hide_index=True,
                column_config={
                    "delta": st.column_config.NumberColumn("Change (+/-)"),
                    "previous_qty": st.column_config.NumberColumn("Before"),
                    "new_qty": st.column_config.NumberColumn("After"),
                },
                alt="Audit ledger of stock additions, removals, and AI order deductions",
            )

with col_detail:
    with st.container(border=True):
        st.subheader("Manage selected stock")
        if inv_df.empty:
            st.caption("Add a product first to manage stock levels here.")
        else:
            selected_row_idx = None
            if table_event and getattr(table_event, "selection", None) and table_event.selection.rows:
                selected_row_idx = table_event.selection.rows[0]

            source_df = filtered if not filtered.empty else inv_df
            option_ids = source_df["item_id"].tolist()
            id_to_label = {
                int(r["item_id"]): f"{r['name']} ({r['sku']})"
                for _, r in source_df.iterrows()
            }
            default_id = int(source_df.iloc[selected_row_idx]["item_id"]) if selected_row_idx is not None and selected_row_idx < len(source_df) else option_ids[0]
            chosen_id = st.selectbox(
                "Product",
                options=option_ids,
                index=option_ids.index(default_id) if default_id in option_ids else 0,
                format_func=lambda iid: id_to_label.get(int(iid), str(iid)),
                key="manage_stock_item_select",
            )

            item_row = inv_df[inv_df["item_id"] == chosen_id].iloc[0]
            cur_stock = int(item_row["stock_qty"])
            threshold = int(item_row["reorder_threshold"])

            if cur_stock == 0:
                st.badge("Out of stock", color="red", icon=":material/error:")
            elif cur_stock <= threshold:
                st.badge("Low stock", color="orange", icon=":material/warning:")
            else:
                st.badge("In stock", color="green", icon=":material/check_circle:")

            m1, m2 = st.columns(2)
            m1.metric("Current stock", f"{cur_stock} {item_row['unit']}")
            m2.metric("Price", f"₹{float(item_row['price']):.2f}")

            st.markdown("**Quick stock adjustment**")
            with st.container(horizontal=True):
                for delta_val, label in ((1, "+1"), (5, "+5"), (10, "+10"), (-1, "-1"), (-5, "-5")):
                    disabled = delta_val < 0 and cur_stock + delta_val < 0
                    if st.button(label, key=f"qadj_{chosen_id}_{delta_val}", disabled=disabled):
                        res = db_tools.adjust_inventory_stock(
                            str(chosen_id),
                            delta_val,
                            reason="Quick admin adjustment",
                        )
                        if res.get("success"):
                            st.session_state.db_pulse_token = get_db_pulse_token()
                            st.rerun()
                        else:
                            st.error(str(res.get("error")), title="Adjustment failed")

            with st.form(f"custom_stock_adj_form_{chosen_id}"):
                c_mode, c_qty = st.columns(2)
                with c_mode:
                    adj_mode = st.segmented_control(
                        "Action",
                        options=["Add (+)", "Remove (-)"],
                        default="Add (+)",
                        key=f"adj_mode_{chosen_id}",
                    )
                with c_qty:
                    adj_qty = st.number_input("Quantity", min_value=1, value=10, step=1, key=f"adj_qty_{chosen_id}")
                adj_reason = st.text_input(
                    "Reason",
                    value="Supplier restock" if adj_mode != "Remove (-)" else "Damaged / expired",
                    key=f"adj_reason_{chosen_id}",
                )
                if st.form_submit_button("Apply stock change", type="primary", width="stretch"):
                    signed = int(adj_qty) if adj_mode != "Remove (-)" else -int(adj_qty)
                    res = db_tools.adjust_inventory_stock(str(chosen_id), signed, reason=adj_reason)
                    if res.get("success"):
                        st.session_state.db_pulse_token = get_db_pulse_token()
                        st.rerun()
                    else:
                        st.error(str(res.get("error")), title="Adjustment failed")

            with st.expander("Edit price, GST, threshold & aliases", expanded=False):
                with st.form(f"edit_meta_form_{chosen_id}"):
                    ed_price = st.number_input(
                        "Price (₹)", min_value=0.0, value=float(item_row["price"]), step=1.0, key=f"ed_p_{chosen_id}"
                    )
                    ed_gst = st.number_input(
                        "GST (%)", min_value=0.0, max_value=28.0, value=float(item_row["gst_rate"]), step=1.0, key=f"ed_g_{chosen_id}"
                    )
                    ed_thresh = st.number_input(
                        "Low-stock alert at", min_value=0, value=int(item_row["reorder_threshold"]), step=1, key=f"ed_t_{chosen_id}"
                    )
                    ed_aliases = st.text_input(
                        "Aliases (comma-separated)",
                        value=str(item_row["aliases"] or ""),
                        key=f"ed_a_{chosen_id}",
                    )
                    if st.form_submit_button("Save product details", width="stretch"):
                        aliases_list = [a.strip() for a in ed_aliases.split(",") if a.strip()]
                        res = db_tools.update_product_details(
                            str(chosen_id),
                            price=ed_price,
                            gst_rate=ed_gst,
                            reorder_threshold=int(ed_thresh),
                            aliases=aliases_list,
                        )
                        if res.get("success"):
                            st.session_state.db_pulse_token = get_db_pulse_token()
                            st.rerun()
                        else:
                            st.error(str(res.get("error")), title="Update failed")

            if st.button("Delete product", icon=":material/delete:", width="stretch", key=f"del_prod_btn_{chosen_id}"):
                _delete_product_dialog(int(chosen_id), str(item_row["name"]), cur_stock)
