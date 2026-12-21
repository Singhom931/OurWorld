import hashlib
import hmac
import json
import os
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
                "allowed_updates": json.dumps(["message", "edited_message"]),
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


async def read_file_index() -> tuple[int, list[dict[str, Any]]]:
    if not STATE_CHAT_ID:
        raise HTTPException(status_code=503, detail="Telegram state channel is not configured.")
    chat = await telegram_call("getChat", data={"chat_id": STATE_CHAT_ID})
    pinned = chat.get("pinned_message") or {}
    text = pinned.get("text", "")
    if not text:
        initial = {"schema": 1, "files": []}
        sent = await telegram_call("sendMessage", data={
            "chat_id": STATE_CHAT_ID,
            "text": json.dumps(initial, separators=(",", ":")),
            "disable_notification": True,
        })
        message_id = sent["message_id"]
        await telegram_call("pinChatMessage", data={
            "chat_id": STATE_CHAT_ID, "message_id": message_id, "disable_notification": True,
        })
        return message_id, []
    try:
        state = json.loads(text)
        return int(pinned["message_id"]), state.get("files", [])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=500, detail="The pinned Telegram state record is invalid.")


async def write_file_index(message_id: int, records: list[dict[str, Any]]) -> None:
    document = json.dumps({"schema": 1, "files": records}, separators=(",", ":"))
    if len(document) > 4000:
        raise HTTPException(status_code=507, detail="Telegram state index is full; archive old entries first.")
    await telegram_call("editMessageText", data={
        "chat_id": STATE_CHAT_ID, "message_id": message_id, "text": document,
        "disable_web_page_preview": True,
    })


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


@app.post("/api/v1/telegram/webhook", tags=["telegram"])
async def telegram_webhook(
    request: Request,
    secret: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
) -> dict[str, bool]:
    if not WEBHOOK_SECRET or not secret or not secrets.compare_digest(secret, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Invalid webhook secret.")
    update = await request.json()
    message = update.get("message") or update.get("edited_message")
    if not message or not message.get("text"):
        return {"ok": True}
    sender = message.get("from") or {}
    chat_id = message.get("chat", {}).get("id")
    user_id = str(sender.get("id", ""))
    command = message["text"].split()[0].split("@")[0].lower()
    if not ALLOWED_USERS or user_id not in ALLOWED_USERS:
        await telegram_call("sendMessage", data={
            "chat_id": chat_id, "text": "OurWorld is invitation-only. Your account is not linked yet.",
        })
        return {"ok": True}
    if command in ("/start", "/help"):
        await telegram_call("sendMessage", data={
            "chat_id": chat_id,
            "text": "Welcome to OurWorld. Use /desktop to open your private workspace.",
        })
    elif command == "/desktop":
        if not WEBAPP_URL.startswith("https://"):
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "The Mini App URL is not configured yet."})
        else:
            keyboard = {"inline_keyboard": [[{
                "text": "Open OurWorld", "web_app": {"url": WEBAPP_URL},
            }]]}
            await telegram_call("sendMessage", data={
                "chat_id": chat_id, "text": "Open your private desktop:", "reply_markup": json.dumps(keyboard),
            })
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
