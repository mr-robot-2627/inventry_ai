"""Voice-first Digital Khata (Udhaar & Payment Ledger + WhatsApp Reminders)."""

from __future__ import annotations

import streamlit as st

from interfaces.dashboard_data import (
    attach_live_watcher,
    get_db_pulse_token,
    load_khata_accounts_df,
    load_khata_transactions_df,
)
from mcp_server import tools as db_tools
from utils.documents import export_khata_balances_csv, export_khata_history_csv
from utils.khata_parser import parse_khata_command, transcribe_khata_audio

attach_live_watcher(bool(st.session_state.get("live_watch", True)))

if "khata_pending" not in st.session_state:
    st.session_state.khata_pending = None
if "khata_fails" not in st.session_state:
    st.session_state.khata_fails = 0
if "khata_feedback" not in st.session_state:
    st.session_state.khata_feedback = None
if "khata_wa_reminder" not in st.session_state:
    st.session_state.khata_wa_reminder = None
if "khata_last_audio_hash" not in st.session_state:
    st.session_state.khata_last_audio_hash = None


def _process_khata_utterance(raw_text: str) -> None:
    parsed = parse_khata_command(raw_text)
    st.session_state.khata_wa_reminder = None

    if parsed.intent == "confirm" and st.session_state.khata_pending:
        p = st.session_state.khata_pending
        res = db_tools.khata_record_transaction(**p)
        st.session_state.khata_pending = None
        if res.get("success"):
            st.session_state.db_pulse_token = get_db_pulse_token()
            st.session_state.khata_feedback = (
                "success",
                f"Saved! {res['customer_name']} ka naya baaki: ₹{res['balance_after']:,.2f}",
            )
        else:
            st.session_state.khata_feedback = ("error", str(res.get("error")))
        return

    if parsed.intent == "cancel" and st.session_state.khata_pending:
        st.session_state.khata_pending = None
        st.session_state.khata_feedback = ("info", "Entry cancel kar di gayi.")
        return

    if parsed.error or not parsed.intent:
        st.session_state.khata_fails += 1
        st.session_state.khata_feedback = ("warning", parsed.error or "Awaaz samajh nahi aayi, dobara try karein.")
        return

    st.session_state.khata_fails = 0

    if parsed.intent == "summary":
        s = db_tools.khata_today_summary()
        st.session_state.khata_feedback = (
            "info",
            f"Aaj ki bikri: ₹{s['credit_sales_today']:,.2f} | "
            f"Cash mila: ₹{s['cash_collected_today']:,.2f} | "
            f"Naya udhaar: ₹{s['new_udhaar_today']:,.2f} | "
            f"Kul baaki: ₹{s['total_outstanding_due']:,.2f}",
        )
        return

    if parsed.intent == "query":
        if not parsed.customer_name:
            st.session_state.khata_feedback = ("warning", "Customer ka naam batayein.")
            return
        bal = db_tools.khata_get_balance(parsed.customer_name)
        if not bal.get("success"):
            st.session_state.khata_feedback = ("warning", str(bal.get("error")))
            return
        lines = [
            f"**{acc['customer_name']}** ({acc['phone'] or 'no phone'}): ₹{acc['balance_due']:,.2f} baaki"
            for acc in bal["accounts"]
        ]
        st.session_state.khata_feedback = ("info", " | ".join(lines))
        return

    if parsed.intent == "remind":
        if not parsed.customer_name:
            st.session_state.khata_feedback = ("warning", "Kis customer ko reminder bhejna hai?")
            return
        rem = db_tools.khata_prepare_whatsapp_reminder(parsed.customer_name)
        if not rem.get("success"):
            if rem.get("ambiguous"):
                names = ", ".join(a["customer_name"] for a in rem.get("accounts", []))
                st.session_state.khata_feedback = ("warning", f"Kaunsa customer? {names}")
            else:
                st.session_state.khata_feedback = ("warning", str(rem.get("error")))
            return
        if rem.get("nothing_due"):
            st.session_state.khata_feedback = ("info", str(rem.get("message")))
            return
        st.session_state.khata_wa_reminder = rem
        st.session_state.khata_feedback = (
            "success",
            f"WhatsApp reminder ready for **{rem['customer_name']}** (₹{rem['balance_due']:,.2f}).",
        )
        return

    if parsed.intent == "payment":
        bal = db_tools.khata_get_balance(parsed.customer_name or "")
        if not bal.get("success"):
            st.session_state.khata_feedback = ("warning", str(bal.get("error")))
            return
        if bal.get("ambiguous"):
            names = ", ".join(a["customer_name"] for a in bal["accounts"])
            st.session_state.khata_feedback = ("warning", f"Kaunsa customer? Full name likhein: {names}")
            return
        full_name = bal["accounts"][0]["customer_name"]
        st.session_state.khata_pending = {
            "customer_name": full_name,
            "tx_type": "payment",
            "amount": parsed.amount,
            "raw_input": raw_text,
        }
        return

    if parsed.intent == "credit":
        bal = db_tools.khata_get_balance(parsed.customer_name or "")
        if bal.get("success") and bal.get("ambiguous"):
            names = ", ".join(a["customer_name"] for a in bal["accounts"])
            st.session_state.khata_feedback = ("warning", f"Kaunsa customer? Full name likhein: {names}")
            return
        who = bal["accounts"][0]["customer_name"] if bal.get("success") and bal.get("accounts") else parsed.customer_name
        st.session_state.khata_pending = {
            "customer_name": who,
            "tx_type": "credit",
            "total_amount": parsed.total_amount,
            "paid_amount": parsed.paid_amount,
            "raw_input": raw_text,
        }


summary = db_tools.khata_today_summary()

# KPI Strip
with st.container(horizontal=True):
    st.metric("Total baaki (Due)", f"₹{summary['total_outstanding_due']:,.2f}", border=True)
    st.metric("Aaj ki bikri", f"₹{summary['credit_sales_today']:,.2f}", border=True)
    st.metric("Cash collected today", f"₹{summary['cash_collected_today']:,.2f}", border=True)
    st.metric("Khata customers", f"{summary['total_khata_accounts']}", border=True)

# Voice & Text Command Box
with st.container(border=True):
    st.subheader("Voice & Hinglish Khata assistant")
    st.caption('Try: "Ramesh ji ne 450 ka saman liya, 200 diye, baaki udhaar" | "Ramesh ne 200 diye" | "Ramesh ka kitna baaki hai?" | "Ramesh ko yaad dila"')

    col_mic, col_type = st.columns([1.0, 1.8], gap="medium")
    with col_mic:
        audio_val = st.audio_input("Speak in Hindi / Hinglish", key="khata_voice_mic")
        if audio_val is not None:
            raw_bytes = audio_val.getvalue()
            audio_sig = hash(raw_bytes)
            if audio_sig != st.session_state.khata_last_audio_hash:
                st.session_state.khata_last_audio_hash = audio_sig
                with st.spinner("Transcribing voice via Groq Whisper..."):
                    tr = transcribe_khata_audio(raw_bytes, filename="khata.wav")
                if tr.get("success"):
                    st.info(f"Heard ({tr['model_used']}): \"{tr['text']}\"", title="Voice recognized")
                    _process_khata_utterance(tr["text"])
                else:
                    st.session_state.khata_fails += 1
                    st.session_state.khata_feedback = ("error", f"Voice transcription error: {tr.get('error')}")

    with col_type:
        with st.form("khata_typed_cmd_form", clear_on_submit=True):
            typed_cmd = st.text_input(
                "Type Hinglish / Hindi / English command",
                placeholder="e.g. Ramesh ji ne 450 ka saman liya, 200 diye, baaki udhaar",
                key="khata_typed_cmd_input",
            )
            if st.form_submit_button("Process entry", type="primary", icon=":material/send:"):
                if typed_cmd.strip():
                    _process_khata_utterance(typed_cmd.strip())

    # Confirmation card (Dukaan-Awaaz confirm step)
    if st.session_state.khata_pending:
        p = st.session_state.khata_pending
        with st.container(border=True):
            if p["tx_type"] == "credit":
                due_amt = p["total_amount"] - p["paid_amount"]
                st.markdown(
                    f"**Confirm Credit Entry:** {p['customer_name']} — Total **₹{p['total_amount']:,.2f}**, "
                    f"Diye **₹{p['paid_amount']:,.2f}**, Baaki **₹{due_amt:,.2f}**. Sahi hai?"
                )
            else:
                st.markdown(
                    f"**Confirm Payment Entry:** {p['customer_name']} ne **₹{p['amount']:,.2f}** diye. Sahi hai?"
                )
            with st.container(horizontal=True):
                if st.button("Haan, save karo", type="primary", icon=":material/check:", key="khata_confirm_yes"):
                    res = db_tools.khata_record_transaction(**p)
                    st.session_state.khata_pending = None
                    if res.get("success"):
                        st.session_state.db_pulse_token = get_db_pulse_token()
                        st.session_state.khata_feedback = (
                            "success",
                            f"Saved! {res['customer_name']} ka naya baaki: ₹{res['balance_after']:,.2f}",
                        )
                    else:
                        st.session_state.khata_feedback = ("error", str(res.get("error")))
                    st.rerun()
                if st.button("Nahi, cancel", icon=":material/close:", key="khata_confirm_no"):
                    st.session_state.khata_pending = None
                    st.rerun()

    # Feedback banner
    if st.session_state.khata_feedback:
        level, msg = st.session_state.khata_feedback
        if level == "success":
            st.success(msg, title="Khata updated")
        elif level == "warning":
            st.warning(msg, title="Check entry")
        elif level == "error":
            st.error(msg, title="Error")
        else:
            st.info(msg, title="Khata info")

    # WhatsApp reminder link banner
    if st.session_state.khata_wa_reminder:
        rem = st.session_state.khata_wa_reminder
        with st.container(horizontal=True, vertical_alignment="center"):
            st.markdown(f"**Reminder text:** `{rem['reminder_text']}`")
            st.link_button(
                "Open WhatsApp Reminder",
                url=rem["whatsapp_url"],
                icon=":material/chat:",
                type="primary",
            )

# Manual entry fallback (auto-expanded after 2 recognition failures, or toggleable anytime)
with st.expander("Manual Khata entry form", expanded=st.session_state.khata_fails >= 2):
    with st.form("khata_manual_form", clear_on_submit=True):
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            m_name = st.text_input("Customer name *", placeholder="e.g. Ramesh Kumar")
        with c2:
            m_phone = st.text_input("Phone (for WhatsApp)", placeholder="e.g. 9876543210")
        with c3:
            m_type = st.segmented_control("Entry type", options=["credit", "payment"], default="credit")
        with c4:
            m_total = st.number_input("Total / Amount (₹) *", min_value=1.0, value=100.0, step=10.0)
        c5, c6 = st.columns([1, 2])
        with c5:
            m_paid = st.number_input("Paid now (₹, for credit)", min_value=0.0, value=0.0, step=10.0)
        with c6:
            m_note = st.text_input("Note (optional)", placeholder="e.g. Monthly groceries")
        if st.form_submit_button("Save Khata entry", type="primary"):
            if m_type == "payment":
                res = db_tools.khata_record_transaction(
                    customer_name=m_name, tx_type="payment", amount=m_total, phone=m_phone, note=m_note
                )
            else:
                res = db_tools.khata_record_transaction(
                    customer_name=m_name,
                    tx_type="credit",
                    total_amount=m_total,
                    paid_amount=m_paid,
                    phone=m_phone,
                    note=m_note,
                )
            if res.get("success"):
                st.session_state.khata_fails = 0
                st.session_state.db_pulse_token = get_db_pulse_token()
                st.success(f"Saved for {res['customer_name']} (Baaki: ₹{res['balance_after']:,.2f})", title="Saved")
                st.rerun()
            else:
                st.error(str(res.get("error")), title="Failed")

# Ledger Tables & Export
accounts_df = load_khata_accounts_df()
tx_df = load_khata_transactions_df()

col_led, col_tx = st.columns(2, gap="medium")

with col_led:
    with st.container(border=True):
        st.subheader("Customer Khata balances")
        if accounts_df.empty:
            st.info("No khata entries recorded yet.", title="Empty ledger")
        else:
            st.dataframe(
                accounts_df,
                hide_index=True,
                column_config={
                    "balance_due": st.column_config.NumberColumn("Baaki (INR)", format="₹%.2f"),
                },
                alt="Digital khata customer balances",
            )
            due_accounts = accounts_df[accounts_df["balance_due"] > 0]
            if not due_accounts.empty:
                sel_cust = st.selectbox(
                    "Send WhatsApp reminder to",
                    options=due_accounts["customer_name"].tolist(),
                    key="khata_wa_select",
                )
                rem_info = db_tools.khata_prepare_whatsapp_reminder(sel_cust)
                if rem_info.get("success") and not rem_info.get("nothing_due"):
                    st.link_button(
                        f"WhatsApp reminder ({sel_cust} — ₹{rem_info['balance_due']:,.2f})",
                        url=rem_info["whatsapp_url"],
                        icon=":material/chat:",
                        width="stretch",
                    )

            with st.container(horizontal=True):
                st.download_button(
                    "Export Balances CSV",
                    data=export_khata_balances_csv(),
                    file_name="khata-balances.csv",
                    mime="text/csv",
                    icon=":material/download:",
                    key="dl_khata_bal_csv",
                )
                st.download_button(
                    "Export History CSV",
                    data=export_khata_history_csv(),
                    file_name="khata-history.csv",
                    mime="text/csv",
                    icon=":material/history:",
                    key="dl_khata_hist_csv",
                )

with col_tx:
    with st.container(border=True):
        st.subheader("Recent Khata transactions")
        if tx_df.empty:
            st.caption("Credit and payment transactions appear here.")
        else:
            st.dataframe(
                tx_df,
                hide_index=True,
                column_config={
                    "total_amount": st.column_config.NumberColumn("Total", format="₹%.2f"),
                    "paid_amount": st.column_config.NumberColumn("Paid", format="₹%.2f"),
                    "due_delta": st.column_config.NumberColumn("Due +/-", format="₹%.2f"),
                    "balance_after": st.column_config.NumberColumn("Balance", format="₹%.2f"),
                },
                alt="Recent digital khata credit and payment transactions",
            )
