# Architecture notes

## Interfaces
1. Telegram bot: commands and notifications through a FastAPI webhook.
2. Telegram Mini App: responsive desktop-like interface embedded in Telegram.
3. Both interfaces use the same FastAPI backend.

## Identity
The backend validates Telegram Mini App initData using the bot token and rejects stale or tampered data. Access is restricted by ALLOWED_TELEGRAM_USER_IDS. Do not trust a client-supplied Telegram user ID.

## Persistence and files
- No SQL database or persistent Render disk is used.
- Telegram private channels are the persistent data layer.
- TELEGRAM_STORAGE_CHAT_ID stores original uploaded files.
- TELEGRAM_STATE_CHAT_ID stores a pinned JSON index of file metadata and Telegram message references.
- File deletion is a soft delete in the index; the original storage-channel message is retained.
- The initial file index is deliberately capped to keep the pinned JSON record below Telegram message limits. This is a foundation implementation, not a general-purpose database.
- Bot API file uploads and downloads have size limits; this implementation caps uploads at 20 MB.
- Back up the private channels. Deleting the pinned state message or storage messages can break recovery.

## Network
Telegram Mini Apps require an HTTPS frontend URL. The backend webhook URL is PUBLIC_API_URL + /api/v1/telegram/webhook. The webhook uses TELEGRAM_WEBHOOK_SECRET.
The bot must be an administrator in both private channels; it needs permission to post messages and pin the state index in the state channel.

## Security and product principles
- Only the two explicitly allow-listed Telegram accounts should access private APIs.
- Telegram Bot API chats and private channels are cloud chats, not end-to-end encrypted Secret Chats. Challenge media is copied to the private storage channel and to the reviewer; users are warned before submitting and should avoid media they would not trust Telegram to store.
- Vault encryption remains a separate future milestone. Do not store plaintext secrets in Telegram.
- Telegram cloud channels are not end-to-end encrypted Secret Chats.
- Challenge participation must remain voluntary; declining or withdrawing must not incur a penalty.
- Custom challenges are created by a participant for the other participant; the creator spends 150% of the reward, and the cost is refunded if the challenge is declined, withdrawn or cancelled before submission.
- Challenge state is serialized by an in-process async lock. This does not provide cross-instance transactions; keep the API to one instance until persistence is redesigned.

## Foundation scope
The feature branch includes API health, automatic webhook registration, Telegram-native system and custom challenges, accept/decline/withdraw, media submission and review, points, Telegram channel file uploads, a pinned state index, file listing and soft deletion. Scheduled delivery, vault encryption, multi-instance-safe persistence and production-grade backup automation remain future work.
