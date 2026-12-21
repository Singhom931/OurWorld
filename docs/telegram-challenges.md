# OurWorld Telegram Challenges

## Telegram commands

- `/systemchallenge` or `/systemchallenge both`: generate one shared challenge and DM both allowlisted users.
- `/systemchallenge me`: generate a challenge for the requesting user only.
- `/challenges`: list the requesting user's active challenges.
- `/points`: show the requesting user's point balance.
- `/start` or `/help`: show the command guide.
- `/desktop`: open the optional Mini App.

Both users must be present in `ALLOWED_TELEGRAM_USER_IDS` for shared challenges. If only one ID is configured, personal challenges can work but shared generation will explain the missing configuration.

## Generation model

The current first version selects from a curated, code-defined deck and avoids repeating titles among the most recent active challenges. It does not call an AI model or scrape websites at runtime. This makes output predictable and avoids sending unreviewed third-party content. Future AI-generated variations should be constrained by the same consent and safety rules and require an explicitly configured model provider.

## Initial challenge deck

The built-in deck includes these themes:

1. Private photo reveal — self-selected intimate private image.
2. Voice-note temptation — private flirtatious voice note.
3. Mirror mood — confidence-focused private mirror image.
4. Two-minute video tease — suggestive private video within agreed media boundaries.
5. Fantasy scene — mutually approved adult roleplay through text or voice.
6. Outfit roulette — choose from pre-approved looks and share a private image.
7. Secret signal — a discreet code phrase shared with the partner.
8. Consent-first stranger interaction — respectful, non-recorded conversation only when another adult clearly welcomes it.
9. Opt-in audience confidence — explicitly adult, opt-in venue/community, following its rules; no surprise exposure.
10. Private-location cinematic set — daring-looking photography only in a legal, private space with permission.
11. Roleplay roulette — a mutually approved adult roleplay exchange.
12. Three-part private story — text, voice and optional private image.

These are starter templates, not a complete library. Challenges involving public sexual activity, unsuspecting bystanders, hidden recording, trespassing, unsafe heights, traffic, or other physical danger are excluded. Interactions with other adults must be transparent, voluntary and non-recorded unless they separately consent to recording.

## Long-distance workflow

Challenges are delivered as Telegram DMs. Participants independently accept or decline. After accepting, a participant taps **Submit photo/video** and sends media directly to the bot. The bot forwards the media to the configured private OurWorld Files channel, records the submission in the OurWorld Data state document, and notifies the other participant for review. The original chat message is not automatically deleted.

## Points and limitations

System challenge rewards are credited after the other participant approves a submission. Declining does not deduct points. The current point balance is a simple state record, not a robust ledger service.

The app stores the challenge state alongside the existing file index in one pinned JSON message in the private Data channel. This is a small foundation with Telegram message-size and concurrency limitations; keep a backup of the Data channel. Telegram cloud channels are not end-to-end encrypted. Do not treat them as a secure vault for highly sensitive media until client-side encryption and key management are implemented.

Automatic scheduled delivery is not enabled in this version. Render's free web service may sleep; reliable timed delivery needs a dependable scheduler. The command-triggered flow works independently of the desktop Mini App.
