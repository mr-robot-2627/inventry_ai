"""Single-command launcher to start all Kirana Uncle AI servers cleanly together."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import config  # noqa: E402
from db.seed_data import seed_database  # noqa: E402


def _get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def _find_node_bin_dir() -> Path | None:
    """Locate Node.js (system PATH or fnm user-space install) so Expo works without extra shell setup."""
    existing = shutil.which("node")
    if existing:
        return Path(existing).parent

    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    appdata = Path(os.environ.get("APPDATA", ""))
    candidates = [
        appdata / "fnm" / "node-versions",
        local_app / "fnm" / "node-versions",
    ]
    for base in candidates:
        if base.exists():
            versions = sorted(base.iterdir(), reverse=True)
            for ver_dir in versions:
                inst = ver_dir / "installation"
                if (inst / "node.exe").exists():
                    return inst
                if (inst / "bin" / "node").exists():
                    return inst / "bin"
    return None


def _stream_output(prefix: str, proc: subprocess.Popen[str]) -> None:
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            sys.stdout.write(f"[{prefix}] {line}")
            sys.stdout.flush()
    except Exception:
        pass


def _stop_process_tree(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        else:
            proc.terminate()
            proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Run all Kirana Uncle AI servers with one command.")
    parser.add_argument("--no-telegram", action="store_true", help="Skip Telegram bot")
    parser.add_argument("--no-whatsapp", action="store_true", help="Skip WhatsApp webhook server")
    parser.add_argument("--no-api", action="store_true", help="Skip Mobile Admin API server")
    parser.add_argument("--no-streamlit", action="store_true", help="Skip Streamlit web dashboard")
    parser.add_argument("--no-expo", action="store_true", help="Skip Expo mobile dev server")
    args = parser.parse_args()

    config.load_env()
    seed_database()

    lan_ip = _get_lan_ip()
    wa_port = config.get_whatsapp_webhook_port()
    api_port = config.get_admin_api_port()

    services: list[tuple[str, list[str], Path, dict[str, str]]] = []
    base_env = os.environ.copy()
    base_env["PYTHONUNBUFFERED"] = "1"

    if not args.no_telegram:
        if config.get_telegram_bot_token():
            services.append(("TELEGRAM", [sys.executable, "-u", "interfaces/telegram_bot.py"], ROOT_DIR, base_env))
        else:
            print("[LAUNCHER] Skipping TELEGRAM: TELEGRAM_BOT_TOKEN is empty in .env.")

    if not args.no_whatsapp:
        services.append(("WHATSAPP", [sys.executable, "-u", "interfaces/whatsapp_bot.py"], ROOT_DIR, base_env))

    if not args.no_api:
        services.append(("MOBILE-API", [sys.executable, "-u", "api/server.py"], ROOT_DIR, base_env))

    if not args.no_streamlit:
        services.append(
            (
                "STREAMLIT",
                [sys.executable, "-m", "streamlit", "run", "interfaces/dashboard.py", "--server.headless=true"],
                ROOT_DIR,
                base_env,
            )
        )

    mobile_dir = ROOT_DIR / "mobile-admin"
    if not args.no_expo and (mobile_dir / "package.json").exists():
        node_dir = _find_node_bin_dir()
        if node_dir:
            expo_env = dict(base_env)
            expo_env["PATH"] = str(node_dir) + os.pathsep + expo_env.get("PATH", "")
            npx_bin = str(node_dir / ("npx.cmd" if os.name == "nt" else "npx"))
            services.append(("EXPO", [npx_bin, "expo", "start", "--port", "8081"], mobile_dir, expo_env))
        else:
            print("[LAUNCHER] Skipping EXPO: Node.js not found.")

    if not services:
        print("[LAUNCHER] Nothing to start.")
        return

    print("=" * 72)
    print("Kirana Uncle AI - Unified Launcher (Press Ctrl+C to stop all servers)")
    print(f"  WhatsApp Webhook : http://127.0.0.1:{wa_port}/webhook")
    print(f"  Mobile Admin API : http://127.0.0.1:{api_port}  (Phone LAN: http://{lan_ip}:{api_port})")
    print("  Streamlit Admin  : http://localhost:8501")
    print(f"  Expo Go (Phone)  : exp://{lan_ip}:8081  (Web: http://localhost:8081)")
    print("=" * 72)

    procs: list[tuple[str, subprocess.Popen[str]]] = []
    threads: list[threading.Thread] = []

    try:
        for name, cmd, cwd, env in services:
            proc = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            procs.append((name, proc))
            t = threading.Thread(target=_stream_output, args=(name, proc), daemon=True)
            t.start()
            threads.append(t)

        while True:
            time.sleep(1.5)
            for name, proc in procs:
                rc = proc.poll()
                if rc is not None:
                    print(f"[LAUNCHER] {name} exited with code {rc}.")
                    procs = [(n, p) for n, p in procs if p is not proc]
            if not procs:
                break
    except KeyboardInterrupt:
        print("\n[LAUNCHER] Stopping all servers...")
    finally:
        for _, proc in procs:
            _stop_process_tree(proc)
        print("[LAUNCHER] All servers stopped.")


if __name__ == "__main__":
    main()
