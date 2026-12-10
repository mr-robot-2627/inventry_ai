"""Groq LLM orchestrator with real MCP tool calls, adaptive language, persistent memory, and fallback."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from agent.hinglish_guard import (
    contains_devanagari,
    detect_message_language,
    transliterate_devanagari_to_roman,
)
from agent.mcp_client import (
    ADMIN_TOOLS,
    extract_tool_result_text,
    mcp_tools_to_groq_tools,
    open_kirana_mcp_session,
)
from agent.prompts import build_system_prompt
from config import get_groq_api_key
from mcp_server import tools as db_tools

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_RETRY_IN_RE = re.compile(r"try again in\s+(\d+(?:\.\d+)?)s", re.IGNORECASE)


_CUSTOMER_SCOPED_TOOLS = frozenset(
    {
        "get_customer_history",
        "save_customer_profile",
        "get_substitutes",
        "generate_bill",
        "send_telegram_notification",
    }
)


def _enforce_customer_tool_args(
    tool_name: str,
    parsed_args: dict[str, Any],
    caller_tid: str,
) -> tuple[bool, str | None]:
    """Ensure non-admin calls can never spoof another customer's telegram_id or apply custom discounts."""
    if tool_name in _CUSTOMER_SCOPED_TOOLS:
        supplied_tid = parsed_args.get("telegram_id")
        if supplied_tid is not None and str(supplied_tid).strip() and str(supplied_tid).strip() != caller_tid:
            return False, "Unauthorized: you can only access your own account."
        parsed_args["telegram_id"] = caller_tid
    if tool_name == "generate_bill":
        parsed_args.pop("discount_pct", None)
    return True, None


def _sanitize_tool_result_text(result_text: str) -> str:
    try:
        parsed = json.loads(result_text)
        sanitized = db_tools.sanitize_customer_payload(parsed)
        return json.dumps(sanitized, ensure_ascii=False)
    except Exception:
        return result_text


def _extract_retry_delay(resp: httpx.Response) -> float | None:
    headers = getattr(resp, "headers", None) or {}
    retry_after = headers.get("retry-after")
    if retry_after:
        try:
            return float(retry_after)
        except ValueError:
            pass
    m = _RETRY_IN_RE.search(resp.text or "")
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return None


def _clean_reply_text(text: str, effective_language: str = "english") -> str:
    cleaned = _THINK_RE.sub("", text or "").strip()
    if cleaned:
        return cleaned
    if effective_language == "hinglish":
        return "Ji Bhaiya, ek baar apna order phir se bata dijiye please."
    return "Please share your message once more so I can assist you."


@dataclass
class AgentTurnResult:
    reply: str
    model_used: str
    effective_language: str = "english"
    profile_completed: bool = False
    fallback_events: list[str] = field(default_factory=list)
    tool_calls_made: list[dict[str, Any]] = field(default_factory=list)


class KiranaAgent:
    """Conversational orchestrator connecting Groq models with Kirana MCP tools."""

    def __init__(
        self,
        *,
        db_path: Path | None = None,
        max_history_messages: int = 10,
        max_tool_rounds: int = 8,
    ) -> None:
        self.db_path = db_path
        self.max_history_messages = max_history_messages
        self.max_tool_rounds = max_tool_rounds
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, telegram_id: str) -> asyncio.Lock:
        if telegram_id not in self._locks:
            self._locks[telegram_id] = asyncio.Lock()
        return self._locks[telegram_id]

    def clear_history(self, telegram_id: str) -> None:
        db_tools.clear_conversation_messages(str(telegram_id), db_path=self.db_path)

    def is_admin(self, telegram_id: str, *, force_admin: bool = False) -> bool:
        if force_admin:
            return True
        return db_tools.is_admin_user(str(telegram_id).strip(), db_path=self.db_path)

    def _resolve_user_language(self, telegram_id: str, user_message: str) -> str:
        store_mode = db_tools.get_language_mode(self.db_path)
        if store_mode == "english_only":
            return "english"
        if store_mode == "hinglish_only":
            return "hinglish"

        current_pref = db_tools.get_customer_language(telegram_id, db_path=self.db_path)
        detected = detect_message_language(user_message, current_preference=current_pref)
        if detected != current_pref:
            db_tools.set_customer_language(telegram_id, detected, db_path=self.db_path)
        return detected

    async def _call_groq_with_fallback(
        self,
        *,
        api_key: str,
        messages: list[dict[str, Any]],
        groq_tools: list[dict[str, Any]],
        model_candidates: list[str],
    ) -> tuple[dict[str, Any], str, list[str]]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "kirana-uncle-ai/1.0",
        }
        fallback_events: list[str] = []
        model_delays: dict[str, float] = {}

        async with httpx.AsyncClient(timeout=45.0) as client:
            for pass_num in range(2):
                if pass_num == 1:
                    if not model_delays:
                        break
                    min_delay = min(model_delays.values())
                    if min_delay > 20.0:
                        break
                    await asyncio.sleep(min(min_delay + 0.5, 18.0))
                    # Try models ordered by shortest wait time first
                    ordered_models = sorted(
                        model_candidates,
                        key=lambda m: model_delays.get(m, 999.0),
                    )
                else:
                    ordered_models = list(model_candidates)

                for idx, model in enumerate(ordered_models):
                    payload: dict[str, Any] = {
                        "model": model,
                        "messages": messages,
                        "temperature": 0.2,
                    }
                    if groq_tools:
                        payload["tools"] = groq_tools
                        payload["tool_choice"] = "auto"

                    for attempt in range(2):
                        try:
                            resp = await client.post(GROQ_CHAT_URL, headers=headers, json=payload)
                            if resp.status_code == 400 and "tool_use_failed" in (resp.text or "") and attempt == 0:
                                payload["temperature"] = 0.0
                                continue
                            if resp.status_code != 200:
                                err_text = resp.text[:300]
                                if resp.status_code == 429:
                                    delay = _extract_retry_delay(resp)
                                    if delay is not None:
                                        model_delays[model] = delay
                                fallback_events.append(
                                    f"Model '{model}' failed (HTTP {resp.status_code}): {err_text}"
                                )
                                break
                            data = resp.json()
                            choices = data.get("choices") or []
                            msg_obj = choices[0].get("message") if choices else None
                            if not choices or not isinstance(msg_obj, dict) or (
                                not (msg_obj.get("content") or "").strip() and not msg_obj.get("tool_calls")
                            ):
                                fallback_events.append(f"Model '{model}' returned empty response.")
                                break
                            if idx > 0 or pass_num > 0:
                                db_tools.set_active_model(model, model_candidates, db_path=self.db_path)
                            return data, model, fallback_events
                        except Exception as err:
                            fallback_events.append(f"Model '{model}' error: {err}")
                            break

        raise RuntimeError(
            "All configured Groq models failed: " + " | ".join(fallback_events)
        )

    async def handle_message(
        self,
        *,
        telegram_id: str,
        user_message: str,
        force_admin: bool = False,
    ) -> AgentTurnResult:
        """Serialize per-user turns and run Groq + real MCP tool calls."""
        tid = str(telegram_id).strip()
        async with self._get_lock(tid):
            return await self._handle_message_locked(
                tid=tid,
                user_message=user_message,
                force_admin=force_admin,
            )

    async def _handle_message_locked(
        self,
        *,
        tid: str,
        user_message: str,
        force_admin: bool,
    ) -> AgentTurnResult:
        api_key = get_groq_api_key()
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is missing in .env.")

        admin_mode = self.is_admin(tid, force_admin=force_admin)
        effective_language = self._resolve_user_language(tid, user_message)
        cust_snapshot = db_tools.get_customer_history(tid, limit=3, db_path=self.db_path)

        model_cfg = db_tools.get_model_settings(self.db_path)
        model_candidates = [model_cfg["active_model"]] + [
            m for m in model_cfg["fallback_models"] if m != model_cfg["active_model"]
        ]

        persisted_history = db_tools.get_conversation_messages(
            tid,
            limit=self.max_history_messages,
            db_path=self.db_path,
        )
        working_messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": build_system_prompt(
                    telegram_id=tid,
                    is_admin=admin_mode,
                    effective_language=effective_language,
                    customer_profile=cust_snapshot.get("customer"),
                    missing_fields=cust_snapshot.get("missing_profile_fields"),
                ),
            },
            *persisted_history,
            {"role": "user", "content": user_message},
        ]

        all_fallback_events: list[str] = []
        tool_calls_made: list[dict[str, Any]] = []
        last_model_used = model_candidates[0]

        async with open_kirana_mcp_session(self.db_path) as session:
            tools_resp = await session.list_tools()
            groq_tools = mcp_tools_to_groq_tools(tools_resp.tools, is_admin=admin_mode)

            for _round in range(self.max_tool_rounds):
                data, model_used, fallbacks = await self._call_groq_with_fallback(
                    api_key=api_key,
                    messages=working_messages,
                    groq_tools=groq_tools,
                    model_candidates=model_candidates,
                )
                last_model_used = model_used
                all_fallback_events.extend(fallbacks)
                if model_used in model_candidates:
                    model_candidates = [model_used] + [m for m in model_candidates if m != model_used]

                assistant_msg = data["choices"][0]["message"]
                tool_calls = assistant_msg.get("tool_calls") or []

                assistant_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": assistant_msg.get("content") or "",
                }
                if tool_calls:
                    assistant_entry["tool_calls"] = tool_calls
                working_messages.append(assistant_entry)

                if not tool_calls:
                    final_text = _clean_reply_text(
                        assistant_msg.get("content") or "",
                        effective_language=effective_language,
                    )
                    if contains_devanagari(final_text):
                        final_text, rw_model, rw_fallbacks = await self._rewrite_script(
                            api_key=api_key,
                            text=final_text,
                            target_language=effective_language,
                            model_candidates=model_candidates,
                        )
                        last_model_used = rw_model
                        all_fallback_events.extend(rw_fallbacks)

                    db_tools.append_conversation_turn(
                        tid,
                        user_message,
                        final_text,
                        keep_last=self.max_history_messages,
                        db_path=self.db_path,
                    )
                    updated_snapshot = db_tools.get_customer_history(tid, limit=1, db_path=self.db_path)
                    return AgentTurnResult(
                        reply=final_text,
                        model_used=last_model_used,
                        effective_language=effective_language,
                        profile_completed=bool(updated_snapshot.get("profile_completed")),
                        fallback_events=all_fallback_events,
                        tool_calls_made=tool_calls_made,
                    )

                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    tool_name = fn.get("name", "")
                    raw_args = fn.get("arguments") or "{}"
                    parse_error = False
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except json.JSONDecodeError as err:
                        parse_error = True
                        parsed_args = {}
                        result_text = json.dumps(
                            {"success": False, "error": f"Malformed JSON tool arguments: {err}"}
                        )
                        is_err = True

                    if not parse_error:
                        is_err = False
                        if not admin_mode and tool_name in ADMIN_TOOLS:
                            result_text = json.dumps(
                                {"success": False, "error": "Unauthorized: admin access required."}
                            )
                            is_err = True
                        else:
                            allowed = True
                            if not admin_mode:
                                allowed, deny_msg = _enforce_customer_tool_args(tool_name, parsed_args, tid)
                                if not allowed:
                                    result_text = json.dumps({"success": False, "error": deny_msg})
                                    is_err = True

                            if allowed:
                                if tool_name == "send_telegram_notification" and contains_devanagari(
                                    parsed_args.get("message")
                                ):
                                    rewritten_msg, rw_model, rw_fallbacks = await self._rewrite_script(
                                        api_key=api_key,
                                        text=str(parsed_args["message"]),
                                        target_language=effective_language,
                                        model_candidates=model_candidates,
                                    )
                                    parsed_args["message"] = rewritten_msg
                                    last_model_used = rw_model
                                    all_fallback_events.extend(rw_fallbacks)

                                try:
                                    mcp_result = await session.call_tool(tool_name, parsed_args)
                                    is_err = bool(
                                        getattr(mcp_result, "is_error", False)
                                        or getattr(mcp_result, "isError", False)
                                    )
                                    result_text = extract_tool_result_text(mcp_result)
                                    if not admin_mode:
                                        result_text = _sanitize_tool_result_text(result_text)
                                except Exception as err:
                                    is_err = True
                                    result_text = json.dumps({"success": False, "error": str(err)})

                    db_tools.log_tool_audit(
                        telegram_id=tid,
                        model_used=last_model_used,
                        tool_name=tool_name,
                        arguments=parsed_args,
                        result=result_text,
                        is_error=is_err,
                        db_path=self.db_path,
                    )
                    tool_calls_made.append(
                        {
                            "tool": tool_name,
                            "args": parsed_args,
                            "is_error": is_err,
                            "result_preview": result_text[:200],
                        }
                    )
                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": result_text,
                        }
                    )

        fallback_reply = (
            "Ji Bhaiya, thoda zyada time lag raha hai — ek baar phir short mein bata dijiye please."
            if effective_language == "hinglish"
            else "Sorry, that took too many steps. Could you repeat your request briefly?"
        )
        return AgentTurnResult(
            reply=fallback_reply,
            model_used=last_model_used,
            effective_language=effective_language,
            profile_completed=bool(cust_snapshot.get("profile_completed")),
            fallback_events=all_fallback_events,
            tool_calls_made=tool_calls_made,
        )

    async def _rewrite_script(
        self,
        *,
        api_key: str,
        text: str,
        target_language: str,
        model_candidates: list[str],
    ) -> tuple[str, str, list[str]]:
        """Layer 2 + Layer 3 guard: remove any Devanagari script into clean English or Roman Hinglish."""
        target_desc = (
            "warm, natural Roman-script Hinglish (ONLY English/Latin letters A-Z, numbers, and ₹)"
            if target_language == "hinglish"
            else "friendly, clear English"
        )
        rewrite_messages = [
            {
                "role": "system",
                "content": (
                    f"Rewrite the given kirana shopkeeper message into {target_desc}. "
                    "NEVER output any Devanagari/Hindi characters. Keep all item names, quantities, order IDs, and ₹ prices identical."
                ),
            },
            {"role": "user", "content": text},
        ]
        try:
            data, model_used, fallbacks = await self._call_groq_with_fallback(
                api_key=api_key,
                messages=rewrite_messages,
                groq_tools=[],
                model_candidates=model_candidates,
            )
            rewritten = _clean_reply_text(
                data["choices"][0]["message"].get("content") or "",
                effective_language=target_language,
            )
            if contains_devanagari(rewritten):
                rewritten = transliterate_devanagari_to_roman(rewritten)
            return rewritten, model_used, fallbacks
        except Exception:
            return transliterate_devanagari_to_roman(text), model_candidates[0], []
