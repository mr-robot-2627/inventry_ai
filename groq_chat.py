"""Test a Groq API key, list all available models, and chat in the terminal."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = "https://api.groq.com/openai/v1"
USER_AGENT = "groq-chat-cli/1.0"
DEFAULT_ENV_PATH = Path(__file__).resolve().parent / ".env"


def load_env_file(env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load key=value pairs from a .env file into a dictionary and os.environ."""
    loaded: dict[str, str] = {}
    if not env_path.exists():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            loaded[key] = value
            os.environ[key] = value
    return loaded


def get_api_key(env_path: Path = DEFAULT_ENV_PATH) -> str:
    """Resolve GROQ_API_KEY from .env or environment variables."""
    load_env_file(env_path)
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            f"GROQ_API_KEY is empty or missing. Paste your key into {env_path} "
            "(for example: GROQ_API_KEY=gsk_...)."
        )
    return api_key


def _build_headers(api_key: str, *, json_body: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _extract_http_error(err: urllib.error.HTTPError) -> str:
    try:
        raw = err.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if isinstance(data, dict) and "error" in data:
            error_obj = data["error"]
            if isinstance(error_obj, dict):
                msg = error_obj.get("message") or raw
                code = error_obj.get("code")
                return f"HTTP {err.code} ({code}): {msg}" if code else f"HTTP {err.code}: {msg}"
        return f"HTTP {err.code}: {raw}"
    except Exception:
        return f"HTTP {err.code}: {err.reason}"


def fetch_models(api_key: str, timeout: int = 30) -> list[dict[str, Any]]:
    """Fetch all models available to the given Groq API key."""
    req = urllib.request.Request(
        f"{BASE_URL}/models",
        headers=_build_headers(api_key),
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raise RuntimeError(_extract_http_error(err)) from err
    except urllib.error.URLError as err:
        raise RuntimeError(f"Network error contacting Groq API: {err.reason}") from err

    models = payload.get("data", [])
    return sorted(models, key=lambda m: str(m.get("id", "")).lower())


def print_models(models: list[dict[str, Any]]) -> None:
    """Print available models in an indexed table."""
    if not models:
        print("No models returned by the API.")
        return

    print(f"\nFound {len(models)} models:\n")
    print(f"{'#':>3}  {'Model ID':<42} {'Owner':<18} {'Context':>9}  {'Active'}")
    print("-" * 84)
    for idx, model in enumerate(models, start=1):
        model_id = str(model.get("id", ""))
        owner = str(model.get("owned_by", ""))
        ctx = model.get("context_window")
        ctx_str = f"{ctx:,}" if isinstance(ctx, int) else "-"
        active = model.get("active")
        active_str = "yes" if active is True else ("no" if active is False else "-")
        print(f"{idx:>3}  {model_id:<42} {owner:<18} {ctx_str:>9}  {active_str}")
    print()


def _pick_default_model(models: list[dict[str, Any]]) -> str | None:
    """Pick a sensible default chat model if present."""
    ids = [str(m.get("id", "")) for m in models]
    preferred = (
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    )
    for candidate in preferred:
        if candidate in ids:
            return candidate
    for model_id in ids:
        lowered = model_id.lower()
        if "whisper" not in lowered and "tts" not in lowered and "guard" not in lowered:
            return model_id
    return ids[0] if ids else None


def choose_model(models: list[dict[str, Any]]) -> str:
    """Prompt the user to pick a model by number or ID."""
    ids = [str(m.get("id", "")) for m in models]
    default_id = _pick_default_model(models)

    while True:
        prompt = (
            f"Select a model by number (1-{len(models)}) or ID [default: {default_id}]: "
            if default_id
            else f"Select a model by number (1-{len(models)}) or ID: "
        )
        choice = input(prompt).strip()
        if not choice and default_id:
            return default_id
        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(models):
                return ids[index - 1]
            print(f"Please enter a number between 1 and {len(models)}.")
            continue
        if choice in ids:
            return choice
        matches = [m for m in ids if choice.lower() in m.lower()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            print(f"Ambiguous match ({', '.join(matches[:5])}). Please be more specific.")
        else:
            print(f"Unknown model '{choice}'. Enter a valid number or model ID.")


def stream_chat_completion(
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    timeout: int = 60,
) -> str:
    """Send a streaming chat completion request and print chunks as they arrive."""
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "stream": True,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=body,
        headers=_build_headers(api_key, json_body=True),
        method="POST",
    )

    chunks: list[str] = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[len("data:") :].strip()
                if data_str == "[DONE]":
                    break
                event = json.loads(data_str)
                choices = event.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                text = delta.get("content")
                if text:
                    print(text, end="", flush=True)
                    chunks.append(text)
    except urllib.error.HTTPError as err:
        raise RuntimeError(_extract_http_error(err)) from err
    except urllib.error.URLError as err:
        raise RuntimeError(f"Network error contacting Groq API: {err.reason}") from err

    print()
    return "".join(chunks)


def run_chat_loop(api_key: str, models: list[dict[str, Any]], initial_model: str) -> None:
    """Run an interactive terminal chat session with slash commands."""
    current_model = initial_model
    system_prompt: str | None = None
    history: list[dict[str, str]] = []

    print(f"\nChatting with: {current_model}")
    print("Commands: /models (switch), /clear (reset), /system <prompt>, /help, /exit\n")

    while True:
        try:
            user_input = input("You> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            return

        if not user_input:
            continue

        if user_input.startswith("/"):
            cmd, _, arg = user_input.partition(" ")
            cmd = cmd.lower()
            arg = arg.strip()

            if cmd in ("/exit", "/quit", "/q"):
                print("Goodbye!")
                return
            if cmd == "/help":
                print("Commands: /models, /clear, /system <prompt>, /exit")
                continue
            if cmd == "/clear":
                history.clear()
                print("Conversation history cleared.")
                continue
            if cmd == "/system":
                if not arg:
                    system_prompt = None
                    print("System prompt cleared.")
                else:
                    system_prompt = arg
                    print("System prompt updated.")
                continue
            if cmd == "/models":
                try:
                    models = fetch_models(api_key)
                except RuntimeError as err:
                    print(f"Failed to refresh models: {err}")
                    continue
                print_models(models)
                current_model = choose_model(models)
                print(f"Switched model to: {current_model}\n")
                continue

            print(f"Unknown command '{cmd}'. Type /help for available commands.")
            continue

        payload_messages: list[dict[str, str]] = []
        if system_prompt:
            payload_messages.append({"role": "system", "content": system_prompt})
        payload_messages.extend(history)
        payload_messages.append({"role": "user", "content": user_input})

        print(f"{current_model}> ", end="", flush=True)
        try:
            reply = stream_chat_completion(api_key, current_model, payload_messages)
        except RuntimeError as err:
            print(f"\nError: {err}\nTip: Use /models to switch to a chat-capable model.")
            continue

        history.append({"role": "user", "content": user_input})
        history.append({"role": "assistant", "content": reply})


def main() -> int:
    parser = argparse.ArgumentParser(description="Test Groq API key, list models, and chat.")
    parser.add_argument(
        "--env",
        type=Path,
        default=DEFAULT_ENV_PATH,
        help="Path to .env file (default: .env next to this script).",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Test the API key, print all available models, and exit.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Skip model prompt and start chatting with this model ID.",
    )
    args = parser.parse_args()

    try:
        api_key = get_api_key(args.env)
        print("Testing Groq API key...")
        models = fetch_models(api_key)
    except RuntimeError as err:
        print(f"API key check failed: {err}", file=sys.stderr)
        return 1

    print("API key is valid!")
    print_models(models)

    if args.list_only or not models:
        return 0

    selected_model = args.model or choose_model(models)
    run_chat_loop(api_key, models, selected_model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
