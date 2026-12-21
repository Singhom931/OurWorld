import asyncio
import hashlib
import hmac
import json
import os
import random
import secrets
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl
from uuid import uuid4

import httpx
from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
WEBAPP_URL = os.getenv("TELEGRAM_WEBAPP_URL", "")
WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
STORAGE_CHAT_ID = os.getenv("TELEGRAM_STORAGE_CHAT_ID", "")
STATE_CHAT_ID = os.getenv("TELEGRAM_STATE_CHAT_ID", "")
PUBLIC_API_URL = os.getenv("PUBLIC_API_URL", "")
ALLOWED_USERS = {
    item.strip() for item in os.getenv("ALLOWED_TELEGRAM_USER_IDS", "").split(",") if item.strip()
}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_INDEX_ITEMS = 30
TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]

app = FastAPI(title="OurWorld API", version="0.2.0")
STATE_LOCK = asyncio.Lock()
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Telegram-Init-Data"],
)


async def telegram_call(method: str, *, data: dict[str, Any] | None = None,
                        files: dict[str, Any] | None = None, timeout: float = 45) -> dict[str, Any]:
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured yet.")
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(f"{TELEGRAM_API}/{method}", data=data, files=files)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise HTTPException(status_code=502, detail=f"Telegram API error in {method}.")
    return payload["result"]


@app.on_event("startup")
async def configure_telegram_webhook() -> None:
    """Register the Telegram webhook whenever this Render service starts."""
    if not BOT_TOKEN or not WEBHOOK_SECRET or not PUBLIC_API_URL.startswith("https://"):
        print("Telegram webhook not registered: token, secret, or HTTPS API URL is missing.")
        return

    webhook_url = f"{PUBLIC_API_URL.rstrip('/')}/api/v1/telegram/webhook"
    try:
        result = await telegram_call(
            "setWebhook",
            data={
                "url": webhook_url,
                "secret_token": WEBHOOK_SECRET,
                "allowed_updates": json.dumps(["message", "edited_message", "callback_query"]),
                "drop_pending_updates": "false",
            },
        )
        print(f"Telegram webhook registered: {bool(result)}")

        if WEBAPP_URL.startswith("https://"):
            await telegram_call(
                "setChatMenuButton",
                data={
                    "menu_button": json.dumps({
                        "type": "web_app",
                        "text": "Open OurWorld",
                        "web_app": {"url": WEBAPP_URL},
                    })
                },
            )
            print("Telegram Mini App menu button configured.")
    except Exception as exc:
        # Keep the API online; the reason is logged without exposing credentials.
        print(f"Telegram webhook setup failed: {type(exc).__name__}: {exc}")


def validate_init_data(init_data: str) -> dict[str, Any]:
    if not BOT_TOKEN or not init_data:
        raise HTTPException(status_code=401, detail="Telegram Mini App authentication is required.")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        raise HTTPException(status_code=401, detail="Invalid Telegram authentication data.")
    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=401, detail="Telegram authentication could not be verified.")
    try:
        auth_date = int(pairs.get("auth_date", "0"))
        user = json.loads(pairs["user"])
    except (ValueError, KeyError, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="Malformed Telegram authentication data.")
    if abs(datetime.now(timezone.utc).timestamp() - auth_date) > 86400:
        raise HTTPException(status_code=401, detail="Telegram authentication has expired.")
    user_id = str(user.get("id", ""))
    if not ALLOWED_USERS or user_id not in ALLOWED_USERS:
        raise HTTPException(status_code=403, detail="This account has not been invited to OurWorld.")
    return user


async def read_app_state() -> tuple[int, dict[str, Any]]:
    """Read the single pinned JSON state document shared by files and challenges."""
    if not STATE_CHAT_ID:
        raise HTTPException(status_code=503, detail="Telegram state channel is not configured.")
    chat = await telegram_call("getChat", data={"chat_id": STATE_CHAT_ID})
    pinned = chat.get("pinned_message") or {}
    raw = pinned.get("text", "")
    if not raw:
        state = {"schema": 2, "files": [], "challenges": [], "balances": {}, "ledger": [], "selected": {}, "drafts": {}, "media_notice": {}}
        sent = await telegram_call("sendMessage", data={
            "chat_id": STATE_CHAT_ID, "text": json.dumps(state, separators=(",", ":")),
            "disable_notification": True,
        })
        message_id = sent["message_id"]
        await telegram_call("pinChatMessage", data={
            "chat_id": STATE_CHAT_ID, "message_id": message_id, "disable_notification": True,
        })
        return message_id, state
    try:
        state = json.loads(raw)
        if not isinstance(state, dict):
            raise ValueError("state is not an object")
        state.setdefault("schema", 2)
        state.setdefault("files", [])
        state.setdefault("challenges", [])
        state.setdefault("balances", {})
        state.setdefault("ledger", [])
        state.setdefault("selected", {})
        state.setdefault("drafts", {})
        state.setdefault("media_notice", {})
        return int(pinned["message_id"]), state
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=500, detail="The pinned Telegram state record is invalid.")


async def write_app_state(message_id: int, state: dict[str, Any]) -> None:
    document = json.dumps(state, separators=(",", ":"), ensure_ascii=False)
    if len(document) > 3900:
        raise HTTPException(status_code=507, detail="OurWorld state is full; archive older challenge history.")
    await telegram_call("editMessageText", data={
        "chat_id": STATE_CHAT_ID, "message_id": message_id, "text": document,
        "disable_web_page_preview": True,
    })


async def read_file_index() -> tuple[int, list[dict[str, Any]]]:
    message_id, state = await read_app_state()
    return message_id, state.get("files", [])


async def write_file_index(message_id: int, records: list[dict[str, Any]]) -> None:
    current_id, state = await read_app_state()
    state["files"] = records
    await write_app_state(current_id or message_id, state)


async def require_member(init_data: str) -> dict[str, Any]:
    return validate_init_data(init_data)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "ourworld-api"}


@app.get("/api/v1/world", tags=["world"])
async def world_info() -> dict[str, str]:
    return {
        "name": "OurWorld",
        "description": "A private digital world for two invited members",
        "status": "telegram-storage-foundation",
    }


CHALLENGE_DECK: list[dict[str, Any]] = [
    {"title":"Private photo reveal","category":"private_media","level":"Private","reward":25,"prompt":"Create a private photo in a look or pose you choose. Send only what you are comfortable sharing with your partner."},
    {"title":"Voice-note temptation","category":"remote_tease","level":"Private","reward":20,"prompt":"Send a private, flirtatious voice note or a short fantasy that fits your shared boundaries."},
    {"title":"Mirror mood","category":"private_media","level":"Private","reward":25,"prompt":"Create a private mirror photo in an outfit that makes you feel confident. You choose how revealing it is."},
    {"title":"Good morning, trouble","category":"remote_tease","level":"Private","reward":20,"prompt":"Send a playful good-morning message or voice note that gives your partner something to look forward to."},
    {"title":"Outfit roulette","category":"private_media","level":"Daring","reward":35,"prompt":"Choose from three looks you are comfortable showing. Let your partner pick one, then send a private photo of that look."},
    {"title":"Two-minute video tease","category":"remote_tease","level":"Daring","reward":40,"prompt":"Record a short, suggestive video for your partner. Keep it within your agreed media boundaries; no surprise or live recording."},
    {"title":"Fantasy scene","category":"roleplay","level":"Daring","reward":45,"prompt":"Write or voice-record a short adult roleplay scene using a theme you have both approved."},
    {"title":"The slow reveal","category":"private_media","level":"Daring","reward":45,"prompt":"Send a small sequence of private photos that gradually reveal a chosen outfit or look. Stop at the level you selected."},
    {"title":"Secret signal","category":"remote_tease","level":"Daring","reward":35,"prompt":"Invent a discreet code phrase with your partner and use it in a message when you both have privacy."},
    {"title":"Choose my look","category":"private_media","level":"Daring","reward":40,"prompt":"Offer your partner two or three pre-approved outfit or styling choices, then send a photo of the selected option."},
    {"title":"Audio-only flirt","category":"remote_tease","level":"Daring","reward":40,"prompt":"Send a private audio message describing a romantic or suggestive scenario you both enjoy. Keep it within your agreed limits."},
    {"title":"Private dance clip","category":"private_media","level":"Daring","reward":50,"prompt":"Record a short dance or playful movement clip in a private space. You control the outfit and framing."},
    {"title":"Fantasy roulette","category":"roleplay","level":"Risky","reward":60,"prompt":"Pick one premise from your mutually approved roleplay list and exchange a short in-character voice note."},
    {"title":"Consent-first flirt","category":"consensual_social","level":"Risky","reward":60,"prompt":"If you genuinely want to, have a brief, respectful flirtatious conversation with another adult only when they clearly welcome it. Be honest, accept no immediately, and do not record them."},
    {"title":"Opt-in audience confidence","category":"consensual_social","level":"Risky","reward":70,"prompt":"If independently comfortable, visit an explicitly adult, opt-in venue or community. Follow its rules; no surprise exposure, pressure, or recording of others."},
    {"title":"Private cinematic set","category":"private_media","level":"Risky","reward":65,"prompt":"Create a daring-looking photo set in a legal private location where you have permission and complete privacy. Avoid physical risk and bystanders."},
    {"title":"Roleplay roulette","category":"roleplay","level":"Extreme","reward":90,"prompt":"Choose a mutually approved adult roleplay premise, then exchange a short in-character video or voice-note sequence. Either person can pause or veto any element."},
    {"title":"Three-part private story","category":"remote_tease","level":"Extreme","reward":100,"prompt":"Build a three-part adult-themed story for your partner using text, voice and optional private images you are comfortable sharing."},
    {"title":"Surprise soundtrack","category":"remote_tease","level":"Private","reward":25,"prompt":"Make a short playlist or choose a song that captures the mood you want to share, then send a voice note explaining why."},
    {"title":"Private photo scavenger hunt","category":"private_media","level":"Daring","reward":45,"prompt":"Create three creative, non-identifying close-up photos in your private space and let your partner guess what they show."},
    {"title":"Mutual yes-list","category":"connection","level":"Private","reward":25,"prompt":"Each of you privately writes one yes, one maybe and one no for future remote play. Share only what you choose and compare boundaries."},
    {"title":"Compliment with a twist","category":"remote_tease","level":"Private","reward":20,"prompt":"Send your partner three specific compliments: one about appearance, one about personality and one about something only you notice."},
    {"title":"Voice-led date","category":"connection","level":"Daring","reward":40,"prompt":"Plan a short remote date where one person guides the atmosphere with voice notes, music and a shared drink or snack."},
    {"title":"Opt-in adult community","category":"consensual_social","level":"Risky","reward":70,"prompt":"If you both want to explore social interaction, use an explicitly adult, consent-based community. Be transparent about relationship status, respect platform rules, and never share anyone's content without permission."},
]


UNSAFE_CHALLENGE_PHRASES = (
    "without consent", "non consensual", "non-consensual", "secretly record",
    "hidden camera", "force them", "blackmail", "coerce", "drug them",
    "underage", "minor", "schoolgirl", "schoolboy", "revenge porn",
    "public nudity", "expose strangers", "record without permission",
)


def _challenge_prompt_allowed(prompt: str) -> bool:
    normalized = " ".join(prompt.lower().replace("-", " ").split())
    return not any(" ".join(term.replace("-", " ").split()) in normalized for term in UNSAFE_CHALLENGE_PHRASES)


def _ledger(state: dict[str, Any], user_id: str, delta: int, reason: str) -> None:
    balances = state.setdefault("balances", {})
    balances[user_id] = int(balances.get(user_id, 0)) + delta
    state.setdefault("ledger", []).append({
        "user_id": user_id, "delta": delta, "reason": reason[:90],
        "at": datetime.now(timezone.utc).isoformat(),
    })
    state["ledger"] = state["ledger"][-10:]


def _prune_challenges(state: dict[str, Any]) -> None:
    challenges = state.setdefault("challenges", [])
    terminal = {"completed", "declined", "withdrawn"}
    while len(challenges) >= 5:
        old_index = next((i for i, item in enumerate(challenges) if item.get("status") in terminal), None)
        if old_index is None:
            raise HTTPException(status_code=409, detail="Challenge history is full. Finish or withdraw an active challenge first.")
        challenges.pop(old_index)


def _other_member(user_id: str) -> str | None:
    return next((member for member in sorted(ALLOWED_USERS) if member != user_id), None)


def member_ids() -> list[str]:
    """Return the invited Telegram member IDs in a stable order."""
    return sorted(ALLOWED_USERS)


def _challenge_buttons(challenge_id: str) -> dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": "Accept", "callback_data": f"ow:accept:{challenge_id}"},
         {"text": "Decline", "callback_data": f"ow:decline:{challenge_id}"}],
        [{"text": "Submit media", "callback_data": f"ow:submit:{challenge_id}"}],
        [{"text": "Withdraw", "callback_data": f"ow:withdraw:{challenge_id}"}],
    ]}


async def _send_challenge(challenge: dict[str, Any]) -> None:
    for target in challenge["targets"]:
        text = (
            f"OurWorld · {challenge['kind'].title()} challenge\n\n"
            f"{challenge['title']} [{challenge['level']}]\n"
            f"Challenge ID: {challenge['id']}\nReward: {challenge['reward']} points\n\n"
            f"{challenge['prompt']}\n\n"
            "Optional: accept or decline freely. Declining or withdrawing has no penalty.\n\n"
            "Media privacy: bot submissions are copied to private Telegram cloud chats/channels, which are not end-to-end encrypted. "
            "Do not submit anything you would not trust Telegram to store."
        )
        await telegram_call("sendMessage", data={
            "chat_id": target, "text": text,
            "reply_markup": json.dumps(_challenge_buttons(challenge["id"])),
        })


async def send_system_challenge(requester_id: str, mode: str, chat_id: int) -> None:
    targets = [requester_id] if mode == "me" else member_ids()
    if mode != "me" and len(targets) != 2:
        await telegram_call("sendMessage", data={
            "chat_id": chat_id,
            "text": "Shared challenges need both numeric Telegram IDs in ALLOWED_TELEGRAM_USER_IDS in Render.",
        })
        return
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        _prune_challenges(state)
        active_titles = {item.get("title") for item in state["challenges"] if item.get("status") not in {"completed", "declined", "withdrawn"}}
        choices = [item for item in CHALLENGE_DECK if item["title"] not in active_titles] or CHALLENGE_DECK
        template = random.choice(choices)
        reviewer = _other_member(requester_id) if mode == "me" else _other_member(targets[0])
        challenge = {
            "id": uuid4().hex[:10], "kind": "system", "title": template["title"],
            "category": template["category"], "level": template["level"],
            "reward": template["reward"], "prompt": template["prompt"],
            "creator_id": "system", "reviewer_id": reviewer or requester_id,
            "reviewers": {target: (target if mode == "me" else _other_member(target)) for target in targets},
            "targets": targets, "accepted": [], "declined": [],
            "submissions": [], "status": "pending", "refunded": False,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        state["challenges"].append(challenge)
        await write_app_state(state_message_id, state)
    await _send_challenge(challenge)


async def _refund_creator(state: dict[str, Any], challenge: dict[str, Any]) -> None:
    cost = int(challenge.get("cost", 0))
    creator = challenge.get("creator_id")
    if challenge.get("kind") == "user" and creator and cost and not challenge.get("refunded"):
        _ledger(state, creator, cost, f"Refund: {challenge.get('title', 'challenge')}")
        challenge["refunded"] = True


async def _handle_callback(callback: dict[str, Any]) -> None:
    actor = str((callback.get("from") or {}).get("id", ""))
    callback_id = callback.get("id")
    parts = str(callback.get("data", "")).split(":")
    if len(parts) not in (3, 4) or parts[0] != "ow":
        await telegram_call("answerCallbackQuery", data={"callback_query_id": callback_id, "text": "Unknown action."})
        return
    action, challenge_id = parts[1], parts[2]
    submission_id = parts[3] if len(parts) == 4 else None
    notification: tuple[str, str] | None = None
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state["challenges"] if item.get("id") == challenge_id), None)
        if not challenge or actor not in challenge.get("targets", []) and actor != challenge.get("creator_id"):
            answer = "Challenge not found or not assigned to you."
        elif action == "accept":
            if actor not in challenge["targets"] or actor in challenge.get("declined", []):
                answer = "This challenge is no longer available to you."
            elif actor not in challenge["accepted"]:
                challenge["accepted"].append(actor)
                challenge["status"] = "active"
                answer = "Accepted. Submit when you're ready."
            else:
                answer = "You already accepted this challenge."
        elif action == "decline":
            if actor not in challenge["targets"]:
                answer = "Only the recipient can decline."
            elif any(s.get("user_id") == actor for s in challenge.get("submissions", [])):
                answer = "A submitted challenge cannot be declined; use Withdraw if you need to stop."
            else:
                if actor not in challenge["declined"]:
                    challenge["declined"].append(actor)
                await _refund_creator(state, challenge)
                if len(challenge["declined"]) == len(challenge["targets"]):
                    challenge["status"] = "declined"
                elif challenge.get("kind") == "system":
                    approved_users = {s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved"}
                    if all(t in set(challenge["declined"]) | approved_users for t in challenge["targets"]):
                        challenge["status"] = "completed"
                answer = "Declined. No points were taken from you."
        elif action == "submit":
            if actor not in challenge.get("accepted", []) or actor in challenge.get("declined", []):
                answer = "Accept the challenge first."
            elif challenge.get("status") in {"completed", "declined", "withdrawn"}:
                answer = "This challenge is already closed."
            else:
                state.setdefault("selected", {})[actor] = challenge_id
                answer = "Now send a photo, video, voice note or audio file here."
        elif action == "withdraw":
            if actor not in challenge.get("targets", []):
                answer = "Only a recipient can withdraw."
            elif any(s.get("user_id") == actor and s.get("status") == "approved" for s in challenge.get("submissions", [])):
                answer = "This challenge is already completed."
            else:
                challenge["declined"] = list(set(challenge.get("declined", []) + [actor]))
                for item in challenge.get("submissions", []):
                    if item.get("user_id") == actor and item.get("status") in {"awaiting_review", "needs_revision"}:
                        item["status"] = "withdrawn"
                state.setdefault("selected", {}).pop(actor, None)
                await _refund_creator(state, challenge)
                if challenge.get("kind") == "user" or all(x in set(challenge["declined"]) | {s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved"} for x in challenge["targets"]):
                    challenge["status"] = "withdrawn" if challenge.get("kind") == "user" else "completed"
                else:
                    challenge["status"] = "active"
                answer = "Withdrawn. No penalty; any challenge cost was refunded."
        elif action in {"approve", "revise"}:
            submission = next((s for s in challenge.get("submissions", []) if s.get("id") == submission_id), None)
            expected_reviewer = str(challenge.get("reviewers", {}).get(submission.get("user_id")) if submission else challenge.get("reviewer_id", ""))
            if actor != expected_reviewer:
                answer = "Only the designated reviewer can review this submission."
            elif not submission or submission.get("status") != "awaiting_review":
                answer = "That submission is no longer awaiting review."
            elif action == "approve":
                submission["status"] = "approved"
                submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
                _ledger(state, submission["user_id"], int(challenge["reward"]), f"Completed {challenge['title']}")
                if challenge.get("kind") == "system" and len(challenge.get("targets", [])) == 2:
                    accounted = set(challenge.get("declined", []))
                    accounted.update(s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved")
                    challenge["status"] = "completed" if all(t in accounted for t in challenge["targets"]) else "active"
                else:
                    challenge["status"] = "completed"
                notification = (submission["user_id"], f"Your submission for “{challenge['title']}” was approved. +{challenge['reward']} points.")
                answer = f"Approved. {challenge['reward']} points awarded."
            else:
                submission["status"] = "needs_revision"
                notification = (submission["user_id"], f"A revision was requested for “{challenge['title']}”. You can tap Submit media again or withdraw without penalty.")
                answer = "Revision requested. The participant can submit again or withdraw."
        else:
            answer = "Unknown action."
        await write_app_state(state_message_id, state)
    await telegram_call("answerCallbackQuery", data={"callback_query_id": callback_id, "text": answer})
    if notification:
        await telegram_call("sendMessage", data={"chat_id": notification[0], "text": notification[1]})


async def _media_from_message(message: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if message.get("photo"):
        return message["photo"][-1], "photo"
    for key, label in (("video", "video"), ("voice", "voice"), ("audio", "audio"),
                       ("video_note", "video_note"), ("document", "document")):
        if message.get(key):
            return message[key], label
    return None, ""


async def _handle_incoming_media(message: dict[str, Any], user_id: str, chat_id: int) -> None:
    media, media_type = await _media_from_message(message)
    if not media:
        return
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge_id = state.get("selected", {}).get(user_id)
        challenge = next((item for item in state["challenges"] if item.get("id") == challenge_id), None)
        if not challenge or user_id not in challenge.get("accepted", []) or user_id in challenge.get("declined", []):
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Accept a challenge and tap Submit media before sending evidence."})
            return
        if not STORAGE_CHAT_ID:
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "OurWorld Files is not configured."})
            return
        copied = await telegram_call("copyMessage", data={
            "chat_id": STORAGE_CHAT_ID, "from_chat_id": chat_id,
            "message_id": message["message_id"],
        })
        submission = {
            "id": uuid4().hex[:8], "user_id": user_id,
            "storage_message_id": copied["message_id"], "file_id": media.get("file_id"),
            "media_type": media_type, "status": "awaiting_review",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
        }
        challenge.setdefault("submissions", []).append(submission)
        challenge["submissions"] = challenge["submissions"][-3:]
        challenge["status"] = "awaiting_review"
        state.setdefault("selected", {}).pop(user_id, None)
        reviewer_for_user = str(challenge.get("reviewers", {}).get(user_id, challenge.get("reviewer_id", "")))
        if reviewer_for_user == user_id:
            submission["status"] = "approved"
            submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            _ledger(state, user_id, int(challenge["reward"]), f"Completed {challenge['title']}")
            if challenge.get("kind") == "system" and len(challenge.get("targets", [])) == 2:
                accounted = set(challenge.get("declined", []))
                accounted.update(s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved")
                challenge["status"] = "completed" if all(t in accounted for t in challenge["targets"]) else "active"
            else:
                challenge["status"] = "completed"
            self_review = True
            reviewer = None
        else:
            self_review = False
            reviewer = reviewer_for_user
        await write_app_state(state_message_id, state)
    await telegram_call("sendMessage", data={
        "chat_id": chat_id,
        "text": "Submission saved to OurWorld Files. " + ("Your personal challenge is complete and points were awarded." if self_review else "It is waiting for your partner's review."),
    })
    if reviewer and reviewer != user_id:
        review_markup = json.dumps({"inline_keyboard": [[
            {"text": "Approve", "callback_data": f"ow:approve:{challenge_id}:{submission['id']}"},
            {"text": "Request revision", "callback_data": f"ow:revise:{challenge_id}:{submission['id']}"},
        ]]})
        try:
            await telegram_call("copyMessage", data={
                "chat_id": reviewer, "from_chat_id": chat_id,
                "message_id": message["message_id"], "reply_markup": review_markup,
            })
        except Exception:
            await telegram_call("sendMessage", data={
                "chat_id": reviewer,
                "text": f"Submission received for “{challenge['title']}”. Review ID {submission['id']}.",
                "reply_markup": review_markup,
            })


async def _handle_text_message(message: dict[str, Any], user_id: str, chat_id: int, text_value: str) -> None:
    menu_commands = {
        "🎲 System challenge": "/systemchallenge",
        "✨ Create challenge": "/create",
        "📋 My challenges": "/challenges",
        "📩 My submissions": "/submissions",
        "🏆 Points": "/points",
        "🖥 Open desktop": "/desktop",
    }
    text_value = menu_commands.get(text_value, text_value)
    command_text = text_value.split()[0].split("@")[0].lower() if text_value.startswith("/") else ""
    args = text_value.split()[1:] if command_text else []
    if command_text in {"/start", "/help"}:
        await telegram_call("sendMessage", data={
            "chat_id": chat_id,
            "text": "Welcome to OurWorld. Choose an action below or use /help for commands.\n\nAll challenges are optional. No penalties for declining or withdrawing.",
            "reply_markup": json.dumps({
                "keyboard": [
                    [{"text": "🎲 System challenge"}, {"text": "✨ Create challenge"}],
                    [{"text": "📋 My challenges"}, {"text": "📩 My submissions"}],
                    [{"text": "🏆 Points"}, {"text": "🖥 Open desktop"}],
                ],
                "resize_keyboard": True, "is_persistent": True,
            }),
        })
        return
    if command_text == "/desktop":
        if WEBAPP_URL.startswith("https://"):
            keyboard = {"inline_keyboard": [[{"text": "Open OurWorld", "web_app": {"url": WEBAPP_URL}}]]}
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Open your private workspace:", "reply_markup": json.dumps(keyboard)})
        else:
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "The Mini App URL is not configured."})
        return
    if command_text == "/systemchallenge":
        mode = "me" if args and args[0].lower() == "me" else "both"
        await send_system_challenge(user_id, mode, chat_id)
        return
    if command_text == "/create":
        async with STATE_LOCK:
            state_message_id, state = await read_app_state()
            state.setdefault("drafts", {})[user_id] = {"step": "title"}
            await write_app_state(state_message_id, state)
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Let's create a challenge for your partner. First, send a short title (max 60 characters). Send /cancel at any time to stop."})
        return
    if command_text == "/cancel":
        async with STATE_LOCK:
            state_message_id, state = await read_app_state()
            state.setdefault("drafts", {}).pop(user_id, None)
            await write_app_state(state_message_id, state)
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Creation draft cancelled. No points were spent."})
        return
    if command_text == "/cancelchallenge" and args:
        challenge_id = args[0]
        async with STATE_LOCK:
            state_message_id, state = await read_app_state()
            challenge = next((item for item in state["challenges"] if item.get("id") == challenge_id), None)
            if not challenge or str(challenge.get("creator_id")) != user_id or challenge.get("kind") != "user":
                response = "Only the creator can cancel their custom challenge."
            elif challenge.get("submissions"):
                response = "This challenge already has a submission and cannot be cancelled by the creator."
            else:
                challenge["status"] = "withdrawn"
                await _refund_creator(state, challenge)
                await write_app_state(state_message_id, state)
                response = "Challenge cancelled and your point cost was refunded."
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": response})
        return
    if command_text == "/withdraw" and args:
        challenge_id = args[0]
        async with STATE_LOCK:
            state_message_id, state = await read_app_state()
            challenge = next((item for item in state["challenges"] if item.get("id") == challenge_id), None)
            if not challenge or user_id not in challenge.get("targets", []) or challenge.get("status") == "completed":
                response = "Challenge not found or cannot be withdrawn."
            else:
                challenge["declined"] = list(set(challenge.get("declined", []) + [user_id]))
                for item in challenge.get("submissions", []):
                    if item.get("user_id") == user_id and item.get("status") in {"awaiting_review", "needs_revision"}:
                        item["status"] = "withdrawn"
                state.setdefault("selected", {}).pop(user_id, None)
                await _refund_creator(state, challenge)
                approved = {s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved"}
                accounted = set(challenge["declined"]) | approved
                challenge["status"] = "withdrawn" if challenge.get("kind") == "user" else ("completed" if all(x in accounted for x in challenge["targets"]) else "active")
                response = "Withdrawn. No penalty; the creator's challenge cost was refunded."
                await write_app_state(state_message_id, state)
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": response})
        return
    if command_text == "/challenges":
        async with STATE_LOCK:
            _, state = await read_app_state()
            items = [item for item in state["challenges"] if (user_id in item.get("targets", []) or user_id == item.get("creator_id")) and item.get("status") not in {"completed", "declined", "withdrawn"}]
        if not items:
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "No active challenges. Try /systemchallenge or /create."})
        else:
            lines = [f"{x['id']} · {x['title']} · {x['status']} · {x['reward']} pts" for x in items]
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Active challenges:\n" + "\n".join(lines) + "\nUse /withdraw ID if you need to stop."})
        return
    if command_text == "/submissions":
        async with STATE_LOCK:
            _, state = await read_app_state()
            rows = []
            for challenge in state.get("challenges", []):
                for submission in challenge.get("submissions", []):
                    if submission.get("user_id") == user_id:
                        rows.append(f"{challenge.get('title', 'Challenge')} · {submission.get('media_type', 'media')} · {submission.get('status', 'unknown')}")
        message_text = "Your recent submissions:\n" + ("\n".join(rows[-10:]) if rows else "No submissions yet.")
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": message_text})
        return
    if command_text == "/points":
        async with STATE_LOCK:
            _, state = await read_app_state()
            balance = int(state.get("balances", {}).get(user_id, 0))
            recent = [item for item in state.get("ledger", []) if item.get("user_id") == user_id][-5:]
        history = "\n".join(f"{'+' if x['delta'] > 0 else ''}{x['delta']} · {x['reason']}" for x in recent) or "No transactions yet."
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": f"Your balance: {balance} points\n\nRecent activity:\n{history}"})
        return
    if command_text:
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Unknown command. Send /help to see what I can do."})
        return

    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        draft = state.setdefault("drafts", {}).get(user_id)
        if not draft:
            return
        step = draft.get("step")
        if step == "title":
            if len(text_value) > 60 or len(text_value.strip()) < 3:
                response = "Please send a title between 3 and 60 characters."
            else:
                draft.update({"title": text_value.strip(), "step": "description"})
                response = "Now describe the challenge (3–400 characters). Keep it consensual and within your partner's agreed boundaries."
        elif step == "description":
            if len(text_value) < 3 or len(text_value) > 400:
                response = "Please send a description between 3 and 400 characters."
            elif not _challenge_prompt_allowed(text_value):
                response = "I cannot create that challenge. Remove coercion, secret recording, minors, non-consensual or dangerous elements and rewrite it."
            else:
                draft.update({"prompt": text_value.strip(), "step": "reward"})
                response = "Set the reward as a whole number from 10 to 500 points. Creating it costs 150% of that reward."
        elif step == "reward":
            try:
                reward = int(text_value.strip())
            except ValueError:
                reward = 0
            cost = (reward * 3 + 1) // 2
            balance = int(state.get("balances", {}).get(user_id, 0))
            if reward < 10 or reward > 500:
                response = "Reward must be a whole number between 10 and 500."
            elif balance < cost:
                response = f"This challenge costs {cost} points (150% of {reward}). Your balance is {balance}; earn more with /systemchallenge first."
            else:
                draft.update({"reward": reward, "step": "confirm"})
                response = "Final check: confirm everyone involved is an adult, freely consenting, and aware of any recording or sharing. No coercion, secret recording, public exposure or dangerous/illegal activity. Reply YES to create it, or /cancel."
        elif step == "confirm":
            if text_value.strip().lower() not in {"yes", "yes, i confirm", "i confirm"}:
                response = "Please reply YES to confirm the consent and safety conditions, or /cancel to stop."
            else:
                recipient = _other_member(user_id)
                reward = int(draft["reward"])
                cost = (reward * 3 + 1) // 2
                balance = int(state.get("balances", {}).get(user_id, 0))
                if not recipient:
                    response = "The second participant is not configured yet. Add both IDs to ALLOWED_TELEGRAM_USER_IDS."
                elif balance < cost:
                    response = f"Your balance changed; this challenge costs {cost} points but your balance is {balance}. Earn more first."
                else:
                    _prune_challenges(state)
                    _ledger(state, user_id, -cost, "Created custom challenge")
                    challenge = {
                        "id": uuid4().hex[:10], "kind": "user", "title": draft["title"],
                        "category": "user_created", "level": "Custom", "reward": reward,
                        "cost": cost, "prompt": draft["prompt"], "creator_id": user_id,
                        "reviewer_id": user_id, "reviewers": {recipient: user_id}, "targets": [recipient], "accepted": [],
                        "declined": [], "submissions": [], "status": "pending",
                        "refunded": False, "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                    state["challenges"].append(challenge)
                    state["drafts"].pop(user_id, None)
                    response = "Challenge " + challenge["id"] + f" created. {cost} points were spent (150% of the {reward}-point reward)."
                    await write_app_state(state_message_id, state)
                    created = challenge
        else:
            state["drafts"].pop(user_id, None)
            response = "Draft reset. Use /create to start again."
        if step != "reward" or "created" not in locals():
            await write_app_state(state_message_id, state)
    await telegram_call("sendMessage", data={"chat_id": chat_id, "text": response})
    if "created" in locals():
        await _send_challenge(created)


@app.post("/api/v1/telegram/webhook", tags=["telegram"])
async def telegram_webhook(
    request: Request,
    secret: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
) -> dict[str, bool]:
    if not WEBHOOK_SECRET or not secret or not secrets.compare_digest(secret, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Invalid webhook secret.")
    update = await request.json()
    callback = update.get("callback_query")
    if callback:
        actor = str((callback.get("from") or {}).get("id", ""))
        if actor in ALLOWED_USERS:
            await _handle_callback(callback)
        else:
            await telegram_call("answerCallbackQuery", data={"callback_query_id": callback.get("id"), "text": "This account is not invited."})
        return {"ok": True}
    message = update.get("message") or update.get("edited_message")
    if not message:
        return {"ok": True}
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    user_id = str(sender.get("id", ""))
    if chat.get("type") != "private" or not ALLOWED_USERS or user_id not in ALLOWED_USERS:
        if chat_id:
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "OurWorld is invitation-only and works only in private chats."})
        return {"ok": True}
    media, _ = await _media_from_message(message)
    if media:
        await _handle_incoming_media(message, user_id, chat_id)
        return {"ok": True}
    text_value = (message.get("text") or "").strip()
    if text_value:
        await _handle_text_message(message, user_id, chat_id, text_value)
    return {"ok": True}


@app.post("/api/v1/files", tags=["files"])
async def upload_file(
    file: UploadFile = File(...),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    if not STORAGE_CHAT_ID or not STATE_CHAT_ID:
        raise HTTPException(status_code=503, detail="Telegram storage channels are not configured.")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Files must be between 1 byte and 20 MB.")
    filename = (file.filename or "upload.bin").replace("\\", "_").replace("/", "_")[:180]
    result = await telegram_call(
        "sendDocument",
        data={"chat_id": STORAGE_CHAT_ID, "caption": f"OurWorld file · {filename}"},
        files={"document": (filename, content, file.content_type or "application/octet-stream")},
    )
    document = result.get("document") or {}
    async with STATE_LOCK:
        message_id, records = await read_file_index()
        if len(records) >= MAX_INDEX_ITEMS:
            raise HTTPException(status_code=507, detail="File index is full; archive entries before adding more.")
        record = {
            "id": str(uuid4()), "name": filename, "size": len(content),
            "mime_type": file.content_type or "application/octet-stream",
            "file_id": document.get("file_id"), "storage_message_id": result["message_id"],
            "uploaded_by": str(user["id"]), "created_at": datetime.now(timezone.utc).isoformat(),
            "deleted": False,
        }
        records.append(record)
        await write_file_index(message_id, records)
    return {key: value for key, value in record.items() if key != "file_id"}


@app.get("/api/v1/files", tags=["files"])
async def list_files(init_data: str = Header(default="", alias="X-Telegram-Init-Data")) -> dict[str, Any]:
    await require_member(init_data)
    async with STATE_LOCK:
        _, records = await read_file_index()
        visible_records = [item for item in records if not item.get("deleted")]
    return {"files": [{key: value for key, value in item.items() if key != "file_id"}
                      for item in visible_records]}


@app.delete("/api/v1/files/{file_id}", tags=["files"])
async def soft_delete_file(
    file_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, bool]:
    await require_member(init_data)
    async with STATE_LOCK:
        message_id, records = await read_file_index()
        found = False
        for item in records:
            if item.get("id") == file_id:
                item["deleted"] = True
                found = True
                break
        if not found:
            raise HTTPException(status_code=404, detail="File not found.")
        await write_file_index(message_id, records)
    return {"deleted": True}


@app.get("/api/v1/files/{file_id}/download", tags=["files"])
async def download_file(
    file_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> Response:
    await require_member(init_data)
    async with STATE_LOCK:
        _, records = await read_file_index()
        record = next((item for item in records if item.get("id") == file_id and not item.get("deleted")), None)
    if not record or not record.get("file_id"):
        raise HTTPException(status_code=404, detail="File not found.")
    file_info = await telegram_call("getFile", data={"file_id": record["file_id"]})
    file_path = file_info.get("file_path")
    if not file_path:
        raise HTTPException(status_code=502, detail="Telegram did not return a file path.")
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}")
    response.raise_for_status()
    return Response(
        content=response.content,
        media_type=record.get("mime_type") or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{record["name"]}"'},
    )
