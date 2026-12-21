# OurWorld Telegram Challenges

## Telegram commands

- `/systemchallenge` or `/systemchallenge both`: generate one shared challenge and DM both allowlisted users.
- `/systemchallenge me`: generate a challenge for the requesting user only.
- `/challenges`: list the requesting user's active challenges.
- `/submissions`: show the requesting user's recent submission statuses.
- `/points`: show the requesting user's point balance and recent transactions.
- `/create`: create a custom challenge for the other participant.
- `/cancel`: cancel an unfinished creation draft.
- `/cancelchallenge ID`: cancel a custom challenge before any submission.
- `/start` or `/help`: show the command guide.
- `/desktop`: open the optional Mini App.

Both users must be present in `ALLOWED_TELEGRAM_USER_IDS` for shared challenges. If only one ID is configured, personal challenges can work but shared generation will explain the missing configuration.

## Generation model

The current first version selects from a curated, code-defined deck and avoids repeating titles among the most recent active challenges. It does not call an AI model or scrape websites at runtime. This makes output predictable and avoids sending unreviewed third-party content. Future AI-generated variations should be constrained by the same consent and safety rules and require an explicitly configured model provider.

## Custom challenges

A participant can create a challenge for the other participant through a Telegram conversation: title, description, reward and a final YES confirmation of adult consent and safety conditions. The reward must be 10–500 points. The creator pays 150% of the reward when the challenge is created; the recipient can accept, decline or withdraw. The creator reviews submissions and approves or requests a revision. Declining, withdrawing or creator cancellation before submission refunds the creator's cost. The current implementation requires the creator to have enough earned points first.

## Initial challenge deck

The built-in 24-template deck includes private photos, voice notes, outfit choices, short video, roleplay, remote dates, confidence prompts and consent-first interactions with other adults. Examples include:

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
13. Surprise soundtrack and audio-led flirt.
14. Private photo scavenger hunt.
15. Mutual yes-list and boundary check-in.
16. Compliment challenge and voice-led remote date.
17. Opt-in adult community exploration.

These are starter templates, not a complete library. Challenges involving public sexual activity, unsuspecting bystanders, hidden recording, trespassing, unsafe heights, traffic, or other physical danger are excluded. Interactions with other adults must be transparent, voluntary and non-recorded unless they separately consent to recording.

## Long-distance workflow

Challenges are delivered as Telegram DMs. Participants independently accept or decline. After accepting, a participant taps **Submit media** and sends a photo, video, voice note, audio file or document directly to the bot. The bot copies the submission to the configured private OurWorld Files channel and sends a review copy to the designated reviewer with approval/revision controls. The original chat message is not automatically deleted.

## Points and limitations

System challenge rewards are credited after the other participant approves a submission. Declining does not deduct points. The current point balance is a simple state record, not a robust ledger service.

The app stores challenge state, balances, drafts and the file index in one pinned JSON message in the private Data channel. State updates are serialized within the single API process, but this is not a transactional database and is not safe for multi-instance scaling. Keep a backup of the Data channel. Telegram bot chats and private channels are cloud chats, not end-to-end encrypted Secret Chats. The bot warns users before challenge media is submitted; do not send content you would not trust Telegram to store.

Automatic scheduled delivery is not enabled. Render Cron Jobs have a minimum $1/month charge per cron service, so a scheduled service should not be created without explicit budget approval. The command-triggered flow works independently of the desktop Mini App.
