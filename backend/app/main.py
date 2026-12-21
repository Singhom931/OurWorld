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
        state = {"schema": 2, "files": [], "challenges": [], "balances": {}, "ledger": [], "selected": {}}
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
    {"title":"Private photo reveal","category":"private_media","level":"Private","reward":25,"prompt":"Create one intimate, private photo chosen by you and send it directly to the bot as your submission. Keep identifying details out of frame if you prefer."},
    {"title":"Voice-note temptation","category":"remote_tease","level":"Private","reward":20,"prompt":"Send a private voice note with a flirtatious message or a short fantasy you both have agreed is in-bounds."},
    {"title":"Mirror mood","category":"private_media","level":"Private","reward":25,"prompt":"Create a private mirror photo in an outfit or look you feel confident in. You decide how revealing it is."},
    {"title":"Two-minute video tease","category":"remote_tease","level":"Daring","reward":40,"prompt":"Record a short private, suggestive video for your partner. Keep it within your agreed media boundaries; no live or surprise recording."},
    {"title":"Fantasy scene","category":"roleplay","level":"Daring","reward":45,"prompt":"Write or voice-record a short consensual adult roleplay scene for your partner. Agree on the theme first; either person can change or stop it."},
    {"title":"Outfit roulette","category":"private_media","level":"Daring","reward":35,"prompt":"Let your partner choose between three outfits you have already approved. Send a private photo of the selected look."},
    {"title":"Secret signal","category":"remote_tease","level":"Daring","reward":35,"prompt":"Invent a discreet, non-explicit signal or code phrase and use it in a message to your partner during the day. Do not involve or deceive anyone else."},
    {"title":"Consent-first stranger interaction","category":"consensual_social","level":"Risky","reward":60,"prompt":"At a suitable adult social setting, have a brief, respectful flirtatious conversation only if the other adult clearly welcomes it. Do not misrepresent yourself, pressure anyone, record them, or turn a stranger into content."},
    {"title":"Opt-in audience confidence","category":"consensual_social","level":"Risky","reward":70,"prompt":"If you both independently want this, attend an explicitly adult, opt-in event or use a consent-based adult community. Participate only within the venue/platform rules; no public nudity, surprise exposure, or recording others."},
    {"title":"Private-location cinematic set","category":"private_media","level":"Risky","reward":65,"prompt":"Create a cinematic, daring photo set in a legal, private space where you have permission and complete privacy. Make it look adventurous without physical danger or exposing bystanders."},
    {"title":"Roleplay roulette","category":"roleplay","level":"Extreme","reward":90,"prompt":"Choose a mutually approved adult roleplay premise from your yes/maybe list, then exchange a short in-character video or voice-note sequence. Either person can pause or veto any element."},
    {"title":"Three-part private story","category":"remote_tease","level":"Extreme","reward":100,"prompt":"Build a three-part adult-themed story for your partner using text, voice and a private image you are comfortable sharing. Agree on the theme and media limits before starting."},
]


def member_ids() -> list[str]:
    return sorted(ALLOWED_USERS)


def challenge_keyboard(challenge_id: str, include_review: bool = False) -> dict[str, Any]:
    rows = [
        [{"text":"Accept","callback_data":f"ow:accept:{challenge_id}"},
         {"text":"Decline","callback_data":f"ow:decline:{challenge_id}"}],
        [{"text":"Submit photo/video","callback_data":f"ow:submit:{challenge_id}"}],
    ]
    if include_review:
        rows.append([{"text":"Approve submission","callback_data":f"ow:approve:{challenge_id}"}])
    return {"inline_keyboard": rows}


async def send_system_challenge(requester_id: str, mode: str, chat_id: int) -> None:
    targets = member_ids() if mode == "both" else [requester_id]
    if len(targets) == 0 or (mode == "both" and len(targets) != 2):
        await telegram_call("sendMessage", data={
            "chat_id": chat_id,
            "text": "I need exactly two ALLOWED_TELEGRAM_USER_IDS to create a shared challenge. Configure both Telegram numeric IDs in Render first.",
        })
        return
    message_id, state = await read_app_state()
    active = [x for x in state["challenges"] if x.get("status") in ("pending", "active", "awaiting_review")]
    if len(active) >= 8:
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text":"There are already 8 active challenges. Finish or decline one first."})
        return
    candidates = CHALLENGE_DECK
    if active:
        recent_titles = {x.get("title") for x in active[-5:]}
        fresh = [x for x in CHALLENGE_DECK if x["title"] not in recent_titles]
        if fresh:
            candidates = fresh
    template = random.choice(candidates)
    challenge = {
        "id": uuid4().hex[:10], "title": template["title"], "category": template["category"],
        "level": template["level"], "reward": template["reward"], "prompt": template["prompt"],
        "targets": targets, "accepted": [], "declined": [], "submissions": [],
        "status": "pending", "created_by": requester_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    state["challenges"] = (state["challenges"] + [challenge])[-5:]
    await write_app_state(message_id, state)
    for target in targets:
        await telegram_call("sendMessage", data={
            "chat_id": target,
            "text": (f"✨ <b>OurWorld System Challenge</b>\n\n<b>{challenge['title']}</b> · {challenge['level']}\n"
                     f"Category: {challenge['category'].replace('_',' ')}\nReward: {challenge['reward']} points\n\n"
                     f"{challenge['prompt']}\n\nParticipation is optional. Declining has no penalty."),
            "parse_mode": "HTML",
            "reply_markup": json.dumps(challenge_keyboard(challenge["id"])),
        })


async def handle_challenge_callback(callback: dict[str, Any]) -> None:
    data = callback.get("data", "")
    actor = str((callback.get("from") or {}).get("id", ""))
    callback_id = callback.get("id")
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "ow":
        return
    action, challenge_id = parts[1], parts[2]
    message_id, state = await read_app_state()
    challenge = next((x for x in state["challenges"] if x.get("id") == challenge_id), None)
    if not challenge or actor not in challenge.get("targets", []):
        await telegram_call("answerCallbackQuery", data={"callback_query_id": callback_id, "text":"Challenge not found or not assigned to you."})
        return
    if action == "accept":
        if actor not in challenge["accepted"]:
            challenge["accepted"].append(actor)
        if challenge["status"] == "pending":
            challenge["status"] = "active"
        answer = "Accepted. You can submit a photo or video when ready."
    elif action == "decline":
        if actor not in challenge["declined"]:
            challenge["declined"].append(actor)
        answer = "Declined. No points are deducted."
    elif action == "submit":
        state.setdefault("selected", {})[actor] = challenge_id
        answer = "Now send your photo or video directly to this bot."
    elif action == "approve":
        pending = next((s for s in challenge["submissions"] if s.get("status") == "awaiting_review" and s.get("user_id") != actor), None)
        if not pending:
            answer = "No submission from the other participant is awaiting your review."
        else:
            pending["status"] = "approved"
            pending["reviewed_by"] = actor
            pending["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            challenge["status"] = "completed"
            balances = state.setdefault("balances", {})
            balances[pending["user_id"]] = int(balances.get(pending["user_id"], 0)) + int(challenge["reward"])
            state.setdefault("ledger", []).append({
                "user_id": pending["user_id"], "delta": int(challenge["reward"]),
                "reason": f"Completed {challenge['title']}", "at": datetime.now(timezone.utc).isoformat(),
            })
            state["ledger"] = state["ledger"][-10:]
            answer = f"Approved. {challenge['reward']} points awarded."
    else:
        answer = "Unknown action."
    await write_app_state(message_id, state)
    await telegram_call("answerCallbackQuery", data={"callback_query_id": callback_id, "text":answer})
    if action == "approve" and pending:
        await telegram_call("sendMessage", data={"chat_id": pending["user_id"], "text":f"✅ Your submission was approved. You earned {challenge['reward']} points."})


async def handle_incoming_media(message: dict[str, Any], user_id: str, chat_id: int) -> None:
    media = message.get("photo", [])[-1] if message.get("photo") else message.get("video")
    if not media:
        return
    message_id, state = await read_app_state()
    challenge_id = state.get("selected", {}).get(user_id)
    challenge = next((x for x in state["challenges"] if x.get("id") == challenge_id), None)
    if not challenge or user_id not in challenge.get("accepted", []):
        await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"Choose an accepted challenge and tap Submit photo/video before sending evidence."})
        return
    if not STORAGE_CHAT_ID:
        await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"The OurWorld Files channel is not configured."})
        return
    forwarded = await telegram_call("forwardMessage", data={
        "chat_id": STORAGE_CHAT_ID, "from_chat_id": chat_id, "message_id": message["message_id"],
    })
    submission = {
        "user_id": user_id, "storage_message_id": forwarded["message_id"],
        "file_id": media.get("file_id"), "media_type": "photo" if message.get("photo") else "video",
        "status": "awaiting_review", "submitted_at": datetime.now(timezone.utc).isoformat(),
    }
    challenge.setdefault("submissions", []).append(submission)\n    challenge["submissions"] = challenge["submissions"][-4:]
    challenge["status"] = "awaiting_review"
    state["selected"].pop(user_id, None)
    await write_app_state(message_id, state)
    await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"📥 Submission safely forwarded to OurWorld Files and recorded. It is awaiting the other participant's review."})
    for reviewer in challenge["targets"]:
        if reviewer != user_id:
            await telegram_call("sendMessage", data={
                "chat_id": reviewer,
                "text": f"📩 A submission is ready for review: {challenge['title']}. Approve it to award {challenge['reward']} points.",
                "reply_markup": json.dumps({"inline_keyboard":[[{"text":"Approve submission","callback_data":f"ow:approve:{challenge_id}"}]]}),
            })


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
            await handle_challenge_callback(callback)
        else:
            await telegram_call("answerCallbackQuery", data={"callback_query_id":callback.get("id"),"text":"This account is not invited."})
        return {"ok": True}
    message = update.get("message") or update.get("edited_message")
    if not message:
        return {"ok": True}
    sender = message.get("from") or {}
    chat_id = message.get("chat", {}).get("id")
    user_id = str(sender.get("id", ""))
    if not ALLOWED_USERS or user_id not in ALLOWED_USERS:
        await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"OurWorld is invitation-only. Your account is not linked yet."})
        return {"ok": True}
    if message.get("photo") or message.get("video"):
        await handle_incoming_media(message, user_id, chat_id)
        return {"ok": True}
    text_value = (message.get("text") or "").strip()
    if not text_value.startswith("/"):
        return {"ok": True}
    command = text_value.split()[0].split("@")[0].lower()
    args = text_value.split()[1:]
    if command in ("/start", "/help"):
        await telegram_call("sendMessage", data={
            "chat_id":chat_id,
            "text":("Welcome to OurWorld.\n\n/systemchallenge — create a shared system challenge\n"
                    "/systemchallenge me — create one for yourself\n/systemchallenge both — shared challenge\n"
                    "/challenges — list active challenges\n/points — view your points\n/desktop — open your workspace"),
        })
    elif command == "/systemchallenge":
        mode = "me" if args and args[0].lower() == "me" else "both"
        await send_system_challenge(user_id, mode, chat_id)
    elif command == "/challenges":
        _, state = await read_app_state()
        active = [x for x in state["challenges"] if user_id in x.get("targets", []) and x.get("status") != "completed"]
        lines = [f"• {x['title']} — {x['level']} — {x['status']} — {x['reward']} pts" for x in active]
        await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"Your active challenges:\n" + ("\n".join(lines) if lines else "None right now.")})
    elif command == "/points":
        _, state = await read_app_state()
        score = int(state.get("balances", {}).get(user_id, 0))
        await telegram_call("sendMessage", data={"chat_id":chat_id,"text":f"Your OurWorld balance: {score} points."})
    elif command == "/desktop":
        if not WEBAPP_URL.startswith("https://"):
            await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"The Mini App URL is not configured yet."})
        else:
            keyboard = {"inline_keyboard":[[{"text":"Open OurWorld","web_app":{"url":WEBAPP_URL}}]]}
            await telegram_call("sendMessage", data={"chat_id":chat_id,"text":"Open your private desktop:","reply_markup":json.dumps(keyboard)})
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
    _, records = await read_file_index()
    return {"files": [{key: value for key, value in item.items() if key != "file_id"}
                      for item in records if not item.get("deleted")]}


@app.delete("/api/v1/files/{file_id}", tags=["files"])
async def soft_delete_file(
    file_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, bool]:
    await require_member(init_data)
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
