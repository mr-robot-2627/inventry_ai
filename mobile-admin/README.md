# Kirana Admin — Expo Mobile App

Mobile-first Store Admin app replacing or complementing the Streamlit dashboard. Connects to `api/server.py` over REST + WebSocket (`ADMIN_MASTER_KEY` authenticated).

## Prerequisites

1. **Install Node.js LTS** (not installed yet on this PC):
   ```powershell
   winget install --id OpenJS.NodeJS.LTS -e --source winget
   ```
2. **Set `ADMIN_MASTER_KEY`** in the root `.env` file (e.g. `ADMIN_MASTER_KEY=your_secret_passcode`).

## Install & Setup

```powershell
cd mobile-admin
npm install
npx skills add expo/skills
npx eas-cli@latest init --id 259608a6-4d91-4fe2-8b2a-b64dd3b5f029
npm run typecheck
```

*(Note: `eas-cli init` requires `npx eas-cli@latest login` or `EXPO_TOKEN`.)*

## Run Together

- **Terminal 1 — Mobile Admin Backend API (`0.0.0.0:8001`):**
  ```powershell
  python api/server.py
  ```
- **Terminal 2 — Telegram Bot (and optionally WhatsApp / Streamlit):**
  ```powershell
  python interfaces/telegram_bot.py
  ```
- **Terminal 3 — Expo Dev Server:**
  ```powershell
  cd mobile-admin
  npx expo start
  ```

On your phone in **Expo Go**, connect using your PC LAN IP (`http://<PC-IP>:8001`) and `ADMIN_MASTER_KEY`.
