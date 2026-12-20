# Momemtum Hunt

Code for the Momemtum Hunt algo-trading service (https://momemtumhunt.com).

| Folder | What it is |
|---|---|
| `Telegram Bot/` | Signal bot, strategy engine, multi-client execution and the client dashboard (`dashboard.py`). Runs on the VPS as the `alertbot` service. Settings come from `.env` (see `.env.example`); client accounts from `clients.json` (see `clients.example.json`). |
| `Website/Momentum Hunt/web/` | Public website (React + Vite). Build with `npx vite build`. |
| `Website/Momentum Hunt/android/source/` | Android app (WebView wrapper for the dashboard). |
| `Website/Video/` | Explainer video script and the scripts that render it (Playwright + ffmpeg + ElevenLabs). |

Secrets (`.env`, tokens, client data, the app signing key) are kept out of this repository on purpose.
