# OurWorld

OurWorld is a private two-person virtual computer with a Telegram bot and Telegram Mini App. The bot provides quick commands and notifications; the Mini App provides the graphical desktop. Both use the same backend and shared data.

## Stack
- Mini App: React, TypeScript, Vite
- API: Python, FastAPI
- Bot: python-telegram-bot
- Database: PostgreSQL
- Local development: Docker Compose
- Primary file storage: private local storage on the host PC

## Quick start
1. Copy `.env.example` to `.env` and set a Telegram bot token from BotFather.
2. Set TELEGRAM_WEBAPP_URL to an HTTPS URL Telegram can open.
3. Run `docker compose up --build`.
4. Open your bot and use `/start`, then `/desktop`.

The Mini App URL must be HTTPS. Never commit `.env`, bot tokens, database passwords or encryption keys.

## Security principles
- Only invited and linked accounts may enter the world.
- Validate Telegram Mini App init data server-side; never trust a client-supplied Telegram user ID.
- Do not expose local files through public, guessable URLs.
- Encrypt vault content separately from ordinary shared files.
- Telegram bot chats are not end-to-end encrypted Secret Chats. Telegram must not be the only copy of sensitive vault data.
- Challenge participation is voluntary; declining or withdrawing must not incur a penalty.

This branch is a foundation build, not a production-ready secure vault or finished two-user application.
