# OurWorld

OurWorld is a private two-person virtual computer with a Telegram bot and Telegram Mini App. The bot provides quick commands and notifications; the Mini App provides the graphical desktop. Both interfaces will use the same backend and shared data.

> **Current status:** this branch is a runnable foundation scaffold. The desktop launcher, API health/bootstrap endpoints, bot commands, Docker setup and CI checks exist. User authentication, invitation linking, file uploads, real messaging, encrypted vault, challenges and production security are not implemented yet.

## Stack

- Mini App: React, TypeScript, Vite
- API: Python, FastAPI
- Bot: python-telegram-bot
- Database: PostgreSQL
- Local development: Docker Compose
- Primary file storage (planned): private local storage on the host PC

## Requirements

Install:
1. Git
2. Docker Desktop for Windows, with the WSL 2 backend enabled
3. A Telegram account
4. A Telegram bot created with [@BotFather](https://t.me/BotFather)

Docker Desktop must be running before using Compose.

## Local setup (Windows PowerShell)

Clone the repository and enter the project directory:

```powershell
git clone https://github.com/Singhom931/OurWorld.git
cd OurWorld
git switch feature/telegram-miniapp-foundation
Copy-Item .env.example .env
```

Open `.env` in a text editor and set:

- `TELEGRAM_BOT_TOKEN`: token from BotFather
- `TELEGRAM_WEBAPP_URL`: an HTTPS URL that Telegram can open (see Mini App HTTPS below)
- `TELEGRAM_BOT_USERNAME`: bot username without the @
- `APP_SECRET_KEY`: replace the placeholder with a long random value
- `POSTGRES_PASSWORD` and `DATABASE_URL`: keep the password portion identical in both values

For local-only development, the example PostgreSQL password works, but replace it before any shared or deployed use. Do not commit `.env`.

Start all services:

```powershell
docker compose up --build -d
docker compose ps
```

Check the API:

```powershell
Invoke-RestMethod http://localhost:8000/health
```

Open the desktop preview in a browser at http://localhost:5173. The Telegram bot should respond to `/start`, `/help` and `/desktop`.

View logs:

```powershell
docker compose logs -f api bot frontend
```

Stop services (keeps database data):

```powershell
docker compose down
```

Stop and erase the local database volume (destructive):

```powershell
docker compose down -v
```

## Telegram Mini App HTTPS

Telegram requires an HTTPS Mini App URL. `http://localhost:5173` is suitable for browser preview but cannot be used as the Telegram Mini App URL.

For a private home-hosted setup, use a private HTTPS access method such as Tailscale Serve and configure the resulting HTTPS URL in `TELEGRAM_WEBAPP_URL`. Keep the API and PostgreSQL ports private; do not expose the database to the internet. Once the HTTPS URL is available, restart the bot:

```powershell
docker compose up -d --force-recreate bot
```

## GitHub Actions

The workflow at `.github/workflows/ci.yml` runs on pushes to `main` and `feature/**`, and on pull requests. It checks:

- Backend pytest suite and Python compilation
- Frontend TypeScript/Vite production build
- Bot dependency installation, Python compilation and import
- Docker Compose configuration validity

CI intentionally uses fake, non-working Telegram credentials and a test-only database URL. These checks must not depend on the live bot token or your personal database. This makes normal tests safe and repeatable.

### Optional GitHub repository secrets

Only add secrets when a future integration test genuinely needs a real external service. In GitHub, open **Settings → Secrets and variables → Actions → Secrets → New repository secret**.

Possible future names:
- `TELEGRAM_BOT_TOKEN`
- `TEST_DATABASE_URL`
- `APP_SECRET_KEY`

Use **Variables** for non-sensitive settings, not credentials. Never print secrets in workflow logs. Do not make CI depend on live credentials for ordinary unit/build tests.

## Security and product principles

- Only invited and linked accounts should enter the world.
- Validate Telegram Mini App `initData` server-side using the bot token; never trust a client-supplied Telegram user ID.
- Do not expose local files through public, guessable URLs.
- Encrypt vault content separately from ordinary shared files and design key management before implementing it.
- Telegram bot chats are not end-to-end encrypted Secret Chats. Telegram must not be the only copy of sensitive vault data.
- Challenge participation must be voluntary; declining or withdrawing must not incur a penalty.

## Architecture and roadmap

See [docs/architecture.md](docs/architecture.md). The next implementation milestones are secure Telegram identity validation and two-member invitation linking, persistent desktop state, file storage and upload/download permissions, gallery and messaging, encrypted vault, voluntary challenge mechanics, backups and end-to-end tests.
