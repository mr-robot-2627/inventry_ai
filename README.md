# inventry_ai — Kirana Uncle AI

AI-powered neighbourhood kirana store assistant, order taker, digital *khata* (udhaar ledger), voice-to-text transcriber, and multi-channel operations console built with **MCP (`MCPServer`)**, **Groq LLMs + Whisper**, **SQLite (WAL)**, **Telegram**, **WhatsApp Cloud API**, **Streamlit**, and **Expo (React Native)**.

## Features
- **Multi-Channel Store Assistant (Telegram + WhatsApp Cloud API):**
  - **Customer Waiter Mode:** Parses English, Hindi, and casual Hinglish orders (text or voice), quotes prices/GST, suggests substitutes for unavailable items using past order history, enforces mandatory onboarding (Name, 10-digit Phone, Exact Address), and locks down all admin tools and internal stock counts.
  - **Voice-to-Text Everywhere:** Converts Telegram voice notes/audio/video notes, WhatsApp audio messages, Dashboard mic recordings, and CLI audio files using Groq Whisper (`whisper-large-v3-turbo` -> `whisper-large-v3` fallback) seeded with active catalog names.
  - **Digital Khata (Voice & Hinglish Udhaar Ledger):** Parses Hindi/Hinglish/spoken-number entries (`dhai sau`, `dedh hazaar`), tracks credit/payment balances, builds `https://wa.me/...` payment reminder links, and exports balances/history CSVs.
  - **Master Admin Mode:** Read-only SQL analytics, same-name customer/order disambiguation, PDF tax invoice generation (`fpdf2`), 3-sheet styled `.xlsx` exports (`openpyxl`), low-stock supplier reorder alerts, and automatic Groq model fallback (`openai/gpt-oss-20b`, `openai/gpt-oss-safeguard-20b`, `qwen/qwen3.8-27b`).
- **Dual Admin Consoles sharing `kirana.db`:**
  - **Streamlit Web Console (`interfaces/dashboard.py`):** 5-page dashboard (*Stocks & products*, *Orders & invoices*, *Digital Khata*, *Customers & alerts*, *AI monitor & settings*) with live 4-second DB pulse auto-refresh.
  - **Expo Mobile Admin App (`mobile-admin/` + `api/server.py`):** Thumb-friendly React Native / Expo Router app synced live over REST + WebSockets.

## Setup
1. Install Python dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
2. Configure [.env.example](.env.example) as `.env` with your `GROQ_API_KEY`, `TELEGRAM_BOT_TOKEN`, `ADMIN_TELEGRAM_IDS`, `ADMIN_MASTER_KEY`, and optional `WHATSAPP_*` / `SUPPLIER_TELEGRAM_ID` keys.
3. Optional Expo mobile app setup:
   ```powershell
   cd mobile-admin
   npm install
   npm run typecheck
   ```

## Run Live
Start all servers together in **one command** (Telegram bot, WhatsApp webhook `:8000`, Mobile Admin API `:8001`, Streamlit console `:8501`, and Expo Metro `:8081`):
```powershell
python run_all.py
```
*(Optional flags: `--no-telegram`, `--no-whatsapp`, `--no-api`, `--no-streamlit`, `--no-expo`.)*

Or run individually alongside the shared `kirana.db`:
- **Telegram Bot:** `python interfaces/telegram_bot.py`
- **WhatsApp Cloud API Webhook (port 8000):** `python interfaces/whatsapp_bot.py`
- **Streamlit Web Console (port 8501):** `streamlit run interfaces/dashboard.py`
- **Mobile Admin API (port 8001):** `python api/server.py`
- **Expo Mobile App:** `cd mobile-admin && npx expo start`

## Tests
```powershell
python -m unittest discover -s tests -v
```
