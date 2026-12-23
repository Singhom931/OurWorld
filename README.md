# OurWorld

OurWorld is a private two-person virtual desktop delivered as a Telegram Mini App. The React frontend is hosted on Render, FastAPI handles application requests and Telegram private channels provide persistent file storage and a small structured state index.

> **Foundation status:** Telegram-native system and user-created challenges, media submissions, partner review, points and Telegram webhook setup are implemented on the feature branch. Scheduled delivery, AI-generated variations, vault encryption and multi-instance-safe persistence remain future milestones.

## Stack
- Frontend: React, TypeScript, Vite (Render Static Site)
- Backend: Python, FastAPI (Render Web Service)
- Bot: Telegram Bot API webhook handled by FastAPI
- Persistence: private Telegram channels only; no SQL database and no Render disk

## Telegram setup
1. Create or rotate the bot token with [@BotFather](https://t.me/BotFather).
2. Create two private channels: one for uploaded files and one for OurWorld state.
3. Add the bot as an administrator to both channels. It must be able to post messages and pin messages in the state channel.
4. Copy each channel's numeric chat ID (usually a negative number) into the matching Render environment variable.
5. Add the two Telegram numeric user IDs to ALLOWED_TELEGRAM_USER_IDS, comma-separated.

## Render services
The repository branch is `feature/telegram-miniapp-foundation`.
- API root directory: `backend`; build `pip install -r requirements.txt`; start `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Frontend root directory: `frontend`; build `npm install && npm run build`; publish `dist`.
- Frontend build variable: `VITE_API_BASE_URL=https://ourworld-api-rdqb.onrender.com`.

Configure these API environment variables in Render (never commit secrets):
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_BOT_USERNAME`
- `TELEGRAM_WEBAPP_URL` (the Render static-site HTTPS URL)
- `TELEGRAM_WEBHOOK_SECRET` (random secret string)
- `TELEGRAM_STORAGE_CHAT_ID`
- `TELEGRAM_STATE_CHAT_ID`
- `ALLOWED_TELEGRAM_USER_IDS` (two numeric Telegram IDs)
- `PUBLIC_API_URL=https://ourworld-api-rdqb.onrender.com`
- `CORS_ORIGINS` (localhost plus the frontend HTTPS origin)
- `APP_SECRET_KEY` (long random value)

The backend registers its webhook automatically on startup when the bot token, webhook secret and public API URL are configured. Telegram Mini App URL must be HTTPS. The backend also configures the bot menu button to open the frontend URL.

## Local development (Windows PowerShell)
```powershell
git clone https://github.com/Singhom931/OurWorld.git
cd OurWorld
git switch feature/telegram-miniapp-foundation
Copy-Item .env.example .env
```
Fill in the environment values, then run:
```powershell
docker compose up --build -d
```
Open `http://localhost:5173`; API health is at `http://localhost:8000/health`. Docker Compose does not start a database.

## Security and limitations
- Never commit `.env`. Rotate any token that has been pasted into chats or exposed in logs.
- The API validates Telegram Mini App initData and allow-lists user IDs.
- Challenge and file uploads support up to 50 MB per file and 80 MB combined per challenge submission. Large uploads are split into 15 MB Telegram documents and reassembled on authenticated download because the standard Bot API getFile download limit is 20 MB. Large still images are automatically optimized in the browser; animated GIFs and video files are not transcoded.
- File deletion is soft deletion; the original channel message remains.
- The pinned JSON index is a deliberately small persistence mechanism, not a relational database. It has a 30-entry cap and needs channel backups.
- Telegram channels are cloud chats, not end-to-end encrypted Secret Chats. Vault encryption and key management are not implemented yet.
- Challenge participation must always be voluntary.

See [docs/architecture.md](docs/architecture.md) for implementation details and [docs/telegram-challenges.md](docs/telegram-challenges.md) for the Telegram challenge commands, starter deck, generation model and limitations.
