# Kirana Uncle AI

Conversational neighbourhood kirana shopkeeper assistant built with an **MCP (`MCPServer`)** stdio server, **Groq** multi-model tool calling with automatic fallback, **SQLite** store & customer memory, **Telegram** bot integration, and a **Streamlit** live admin dashboard.

## Features
- **English by default + per-user adaptive language**: New users start in English and each user's preference adapts dynamically between English and Roman-script Hinglish (never Devanagari).
- **Mandatory customer onboarding**: Greets new users and requires **Full Name**, **10-digit Phone Number**, and **Exact Delivery Address** before any order can be confirmed (enforced in backend DB logic).
- **Instant admin notifications & management**: Admins automatically receive Telegram alerts + PDF tax invoices on every new order, can unlock Master Admin Mode via `/unlock <ADMIN_MASTER_KEY>`, ask anything about store sales/customers/invoices, look up invoices by customer name (with full-name disambiguation), export orders to Excel (`/export`), download PDF invoices (`/invoice <order_id or name>`), manage inventory/restocking, update order statuses (`confirmed → packed → out_for_delivery → delivered / cancelled` with stock rollback), and delete orders.

## Setup
1. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
2. Configure [.env](.env):
   - `GROQ_API_KEY` — your Groq API key
   - `GROQ_MODELS` — fallback order (default: `openai/gpt-oss-20b,openai/gpt-oss-safeguard-20b,qwen/qwen3.8-27b`)
   - `TELEGRAM_BOT_TOKEN` — token from `@BotFather`
   - `ADMIN_TELEGRAM_IDS` — comma-separated numeric Telegram user IDs allowed to run admin commands & receive order alerts
   - `ADMIN_MASTER_KEY` — secret master passcode to unlock full Master Admin Mode via `/unlock <key>`
   - `SUPPLIER_TELEGRAM_ID` — optional Telegram chat ID for low-stock supplier alerts

## Run Live
Run in two separate terminals (both share `kirana.db`):
- **Terminal 1 — Live Telegram Bot:**
  ```powershell
  python interfaces/telegram_bot.py
  ```
- **Terminal 2 — Live Store Dashboard:**
  ```powershell
  streamlit run interfaces/dashboard.py
  ```
- *(Optional offline simulator without Telegram)*: `python interfaces/cli_demo.py`

## Tests
```powershell
python -m unittest discover -s tests -v
```
