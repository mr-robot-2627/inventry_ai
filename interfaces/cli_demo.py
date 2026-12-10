"""Interactive terminal simulator for Kirana Uncle AI (uses real MCP server + Groq)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.orchestrator import KiranaAgent  # noqa: E402
from db.seed_data import seed_database  # noqa: E402
from mcp_server import tools as db_tools  # noqa: E402
from utils.voice import transcribe_voice_audio  # noqa: E402


async def run_cli() -> None:
    seed_database()
    agent = KiranaAgent()
    telegram_id = "local_user"
    admin_mode = False

    cfg = db_tools.get_model_settings()
    print("=" * 72)
    print("Kirana Uncle AI - Terminal CLI (Real MCP + Groq)")
    print(f"Active User   : {telegram_id}")
    print(f"Active Model  : {cfg['active_model']}")
    print(f"Fallback Chain: {', '.join(cfg['fallback_models'])}")
    print(f"Language Mode : {db_tools.get_language_mode()}")
    print("Commands: /user <id>, /profile, /voice <audio_path>, /unlock <key>, /lock, /admin, /model [name], /lang [mode], /clear, /exit")
    print("=" * 72)
    print('Type a message to chat (e.g. "Hi, I want to place an order")\n')

    while True:
        role_tag = "ADMIN" if admin_mode else "USER"
        try:
            text = input(f"[{telegram_id} | {role_tag}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye! Visit again.")
            return

        if not text:
            continue

        if text.startswith("/"):
            cmd, _, arg = text.partition(" ")
            cmd = cmd.lower()
            arg = arg.strip()

            if cmd in ("/exit", "/quit", "/q"):
                print("Goodbye! Visit again.")
                return
            if cmd == "/help":
                print("Commands: /user <id>, /profile, /voice <audio_path>, /unlock <key>, /lock, /admin, /model [name], /lang [mode], /clear, /exit")
                continue
            if cmd == "/unlock":
                res = db_tools.unlock_admin_with_master_key(telegram_id, arg)
                print("Master Admin unlocked." if res.get("success") else f"Failed: {res.get('error')}")
                continue
            if cmd == "/lock":
                db_tools.lock_admin_session(telegram_id)
                admin_mode = False
                print("Admin session locked.")
                continue
            if cmd == "/clear":
                agent.clear_history(telegram_id)
                print("Conversation cleared.")
                continue
            if cmd == "/user":
                if not arg:
                    print("Usage: /user <telegram_id>")
                else:
                    telegram_id = arg
                    print(f"Switched active user to: {telegram_id}")
                continue
            if cmd == "/profile":
                h = db_tools.get_customer_history(telegram_id, limit=1)
                c = h["customer"]
                print(
                    f"Name: {c.get('name') or 'Not set'} | Phone: {c.get('phone') or 'Not set'} | "
                    f"Address: {c.get('address') or 'Not set'} | Lang: {c.get('preferred_language')} | "
                    f"Complete: {h['profile_completed']}"
                )
                continue
            if cmd == "/admin":
                admin_mode = not admin_mode
                print(f"Admin mode {'ENABLED' if admin_mode else 'DISABLED'}.")
                continue
            if cmd in ("/model", "/setmodel"):
                if not arg:
                    cur = db_tools.get_model_settings()
                    print(f"Active model: {cur['active_model']}")
                    print(f"Fallback chain: {', '.join(cur['fallback_models'])}")
                elif not admin_mode:
                    print("Admin mode required to change model. Run /admin first.")
                else:
                    res = db_tools.set_active_model(arg)
                    print(f"Updated active model to: {res['active_model']}")
                continue
            if cmd == "/lang":
                if not arg:
                    print(f"Store language mode: {db_tools.get_language_mode()}")
                elif not admin_mode:
                    print("Admin mode required to change store language mode. Run /admin first.")
                else:
                    res = db_tools.set_language_mode(arg)
                    print(res)
                continue
            if cmd == "/voice":
                if not arg:
                    print("Usage: /voice <path_to_audio_file>")
                    continue
                audio_file = Path(arg).expanduser()
                if not audio_file.exists():
                    print(f"File not found: {audio_file}")
                    continue
                tr = transcribe_voice_audio(audio_file.read_bytes(), filename=audio_file.name, mode="store")
                if not tr.get("success"):
                    print(f"Voice error: {tr.get('error')}")
                    continue
                print(f"  [Heard ({tr['model_used']})]: {tr['text']}")
                text = str(tr.get("agent_text") or tr["text"])
            else:
                print(f"Unknown command '{cmd}'. Type /help.")
                continue

        try:
            result = await agent.handle_message(
                telegram_id=telegram_id,
                user_message=text,
                force_admin=admin_mode,
            )
        except Exception as err:
            print(f"[Error] {err}\n")
            continue

        if result.fallback_events:
            for ev in result.fallback_events:
                print(f"  [Model Fallback] {ev}")
        tools_str = ", ".join(tc["tool"] for tc in result.tool_calls_made) or "none"
        print(
            f"  [Lang: {result.effective_language} | Profile Complete: {result.profile_completed} | "
            f"Model: {result.model_used} | Tools: {tools_str}]"
        )
        print(f"Kirana Uncle> {result.reply}\n")


if __name__ == "__main__":
    asyncio.run(run_cli())
