"""Live AI Monitor, Groq Model Governance, Store Invoice Details & Test Chat."""

from __future__ import annotations

import streamlit as st

from agent.orchestrator import KiranaAgent
from config import DEFAULT_GROQ_MODELS
from interfaces.dashboard_data import attach_live_watcher, load_audit_df, run_async
from mcp_server import tools as db_tools
from utils.voice import transcribe_voice_audio

attach_live_watcher(bool(st.session_state.get("live_watch", True)))

col_left, col_right = st.columns(2, gap="medium")

with col_left:
    with st.container(border=True):
        st.subheader("AI model & fallback configuration")
        model_cfg = db_tools.get_model_settings()
        known_models = list(dict.fromkeys([*DEFAULT_GROQ_MODELS, *model_cfg["fallback_models"]]))
        selected_model = st.selectbox(
            "Primary Groq model",
            options=known_models,
            index=known_models.index(model_cfg["active_model"]) if model_cfg["active_model"] in known_models else 0,
            key="admin_active_model_select",
        )
        custom_model = st.text_input(
            "Or enter custom Groq model ID",
            value="",
            placeholder="e.g. llama-3.3-70b-versatile",
            key="admin_custom_model_input",
        )
        fallback_order = st.multiselect(
            "Automatic fallback order on error",
            options=list(dict.fromkeys([*known_models, *([custom_model.strip()] if custom_model.strip() else [])])),
            default=model_cfg["fallback_models"],
            key="admin_fallback_models_select",
        )
        if st.button("Save model settings", type="primary", width="stretch", key="save_model_btn"):
            target_model = custom_model.strip() or selected_model
            res = db_tools.set_active_model(target_model, fallback_order or known_models)
            if res.get("success"):
                st.success(f"Active model set to `{res['active_model']}`", title="Model updated")
            else:
                st.error(str(res.get("error")), title="Update failed")

        st.divider()
        st.markdown("**Store language policy**")
        current_lang = db_tools.get_language_mode()
        lang_labels = {
            "auto_per_user": "Auto per user (English default)",
            "english_only": "English only",
            "hinglish_only": "Hinglish only",
        }
        lang_choice = st.segmented_control(
            "Language mode",
            options=list(lang_labels.keys()),
            format_func=lambda v: lang_labels[v],
            default=current_lang,
            key="admin_lang_mode_control",
        )
        if lang_choice and lang_choice != current_lang:
            db_tools.set_language_mode(lang_choice)
            st.success(f"Language policy updated to `{lang_choice}`", title="Saved")

with col_right:
    with st.container(border=True):
        st.subheader("Store & PDF invoice settings")
        store_info = db_tools.get_store_profile_settings()
        with st.form("store_invoice_profile_form"):
            s_name = st.text_input("Store name", value=store_info["store_name"])
            s_addr = st.text_input("Store address", value=store_info["store_address"])
            s_phone = st.text_input("Store phone", value=store_info["store_phone"])
            s_gstin = st.text_input("GSTIN (optional)", value=store_info["store_gstin"])
            if st.form_submit_button("Save store details", type="primary", width="stretch"):
                db_tools.update_store_profile_settings(
                    store_name=s_name,
                    store_address=s_addr,
                    store_phone=s_phone,
                    store_gstin=s_gstin,
                )
                st.success("Store details saved (used on all future PDF invoices).", title="Updated")
                st.rerun()

with st.container(border=True):
    st.subheader("Live MCP tool execution log")
    audit_df = load_audit_df()
    if audit_df.empty:
        st.caption("No MCP tool executions logged yet.")
    else:
        st.dataframe(
            audit_df,
            hide_index=True,
            column_config={"is_error": st.column_config.CheckboxColumn("Error")},
            alt="Audit log of real MCP tool calls executed by the AI agent",
        )

with st.container(border=True):
    st.subheader("Live test chat")
    if "chat_messages" not in st.session_state:
        st.session_state.chat_messages = []
    if "chat_agent" not in st.session_state:
        st.session_state.chat_agent = KiranaAgent()

    with st.container(horizontal=True, vertical_alignment="bottom"):
        sim_user = st.text_input("User ID", value="local_customer", key="chat_sim_user_input")
        sim_admin = st.toggle("Master Admin mode", value=False, key="chat_sim_admin")
        master_key_input = st.text_input(
            "Or unlock with Master Key",
            type="password",
            value="",
            placeholder="ADMIN_MASTER_KEY",
            key="chat_master_key_input",
        )
        if st.button("Unlock", icon=":material/key:", key="chat_unlock_btn"):
            res_u = db_tools.unlock_admin_with_master_key(sim_user.strip() or "local_customer", master_key_input)
            if res_u.get("success"):
                st.success("Unlocked Master Admin!", title="Admin unlocked")
            else:
                st.error(str(res_u.get("error")), title="Invalid key")
        if st.button("Reset chat", icon=":material/restart_alt:", key="chat_reset_btn"):
            st.session_state.chat_agent.clear_history(sim_user)
            st.session_state.chat_messages = []
            st.rerun()

    for msg in st.session_state.chat_messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("meta"):
                st.caption(msg["meta"])

    submission = st.chat_input(
        "Type or record a voice message in English or Hinglish...",
        accept_audio=True,
        key="ai_live_chat_input",
    )
    if submission is not None:
        raw_text = (
            submission.strip()
            if isinstance(submission, str)
            else (getattr(submission, "text", None) or "").strip()
        )
        audio_file = None if isinstance(submission, str) else getattr(submission, "audio", None)
        display_prompt = raw_text
        agent_prompt = raw_text

        if audio_file is not None:
            audio_bytes = audio_file.getvalue()
            audio_name = getattr(audio_file, "name", None) or "chat_voice.wav"
            with st.spinner("Converting voice message to text via Groq Whisper..."):
                tr = transcribe_voice_audio(audio_bytes, filename=audio_name, mode="store")
            if not tr.get("success"):
                st.error(str(tr.get("error")), title="Voice transcription failed")
                st.stop()
            transcript = str(tr["text"])
            agent_text = str(tr.get("agent_text") or transcript)
            display_prompt = f':material/mic: *"{transcript}"*' + (f"\n\n{raw_text}" if raw_text else "")
            agent_prompt = f"{agent_text}\nNote: {raw_text}" if raw_text else agent_text

        if agent_prompt:
            st.session_state.chat_messages.append({"role": "user", "content": display_prompt})
            with st.chat_message("user"):
                st.markdown(display_prompt)

            with st.chat_message("assistant"):
                with st.spinner("Processing via MCP tools..."):
                    try:
                        res = run_async(
                            st.session_state.chat_agent.handle_message(
                                telegram_id=sim_user.strip() or "local_customer",
                                user_message=agent_prompt,
                                force_admin=sim_admin,
                            )
                        )
                        tools_used = ", ".join(tc["tool"] for tc in res.tool_calls_made) or "none"
                        meta = (
                            f"Lang: {res.effective_language} | Profile complete: {res.profile_completed} | "
                            f"Model: {res.model_used} | MCP tools: {tools_used}"
                        )
                        if res.fallback_events:
                            meta += f" | Fallbacks: {len(res.fallback_events)}"
                        st.markdown(res.reply)
                        st.caption(meta)
                        st.session_state.chat_messages.append(
                            {"role": "assistant", "content": res.reply, "meta": meta}
                        )
                    except Exception as err:
                        st.error(str(err), title="Agent error")
