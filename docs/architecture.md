# Architecture notes

## Interfaces
1. Telegram bot: commands, notifications and attachment intake.
2. Telegram Mini App: responsive desktop-like interface embedded in Telegram.
3. Both interfaces call the same FastAPI backend and operate on the same world.

## Identity
Telegram Mini App initData must be validated server-side using the bot token before accepting identity claims. The frontend must not submit a trusted user ID as proof of identity. A later milestone will add invitation codes, member linking, sessions and role-based authorization.

## Storage
- PostgreSQL stores metadata, membership, permissions and activity records.
- Local PC storage is the primary source of truth for original files.
- Telegram file_id values may be stored as optional references for convenient delivery.
- Vault content must be encrypted before persistence, with key management designed separately.

## Network
Telegram Mini Apps require an HTTPS origin. For a home-hosted setup, expose the frontend through a carefully configured HTTPS reverse proxy or Tailscale Serve. Do not expose the database or API directly to the public internet.

## Foundation scope
This branch does not yet include production authentication, invitations, file upload endpoints, vault encryption or full challenge mechanics.
