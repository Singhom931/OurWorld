import asyncio
import copy
import hashlib
import hmac
import json
import os
import random
import secrets
import subprocess
import time
from io import BytesIO
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl
from uuid import uuid4

import httpx
from fastapi import Body, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from PIL import Image, ImageDraw, ImageOps
import imageio_ffmpeg

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
WEBAPP_URL = os.getenv("TELEGRAM_WEBAPP_URL", "")
WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
STORAGE_CHAT_ID = os.getenv("TELEGRAM_STORAGE_CHAT_ID", "")
STATE_CHAT_ID = os.getenv("TELEGRAM_STATE_CHAT_ID", "")
PUBLIC_API_URL = os.getenv("PUBLIC_API_URL", "")
ALLOWED_USERS = {
    item.strip() for item in os.getenv("ALLOWED_TELEGRAM_USER_IDS", "").split(",") if item.strip()
}
SYSTEM_CHALLENGE_ADMIN_IDS = {
    item.strip() for item in os.getenv("SYSTEM_CHALLENGE_ADMIN_IDS", "").split(",") if item.strip()
}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UPLOAD_BYTES = 80 * 1024 * 1024
TELEGRAM_CHUNK_BYTES = 15 * 1024 * 1024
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
                        files: dict[str, Any] | None = None,
                        timeout: float | httpx.Timeout = 45) -> dict[str, Any]:
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured yet.")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(f"{TELEGRAM_API}/{method}", data=data, files=files)
    except httpx.TimeoutException as exc:
        # Uploads are not automatically retried: Telegram may have accepted a
        # request even when the response was lost, so retrying could duplicate media.
        print(f"Telegram request timed out: method={method}, exception={type(exc).__name__}")
        raise HTTPException(
            status_code=504,
            detail=f"Telegram timed out while processing {method}. The result may be uncertain; check the gallery before retrying.",
        ) from exc

    # Telegram returns HTTP 400 when editMessageText receives text identical
    # to the current message. For state persistence this is an idempotent
    # success, not a failed write.
    if method == "editMessageText" and response.status_code == 400:
        try:
            error_payload = response.json()
        except ValueError:
            error_payload = {}
        description = str(error_payload.get("description", "")).lower()
        if "message is not modified" in description:
            return {}

    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # Never log or return the request URL: it contains the bot token.
        try:
            error_payload = response.json()
        except ValueError:
            error_payload = {}
        description = str(error_payload.get("description", "Telegram request failed"))
        print(f"Telegram API request failed: method={method}, status={response.status_code}, description={description[:300]}")
        raise HTTPException(
            status_code=502,
            detail=f"Telegram API request failed in {method} (HTTP {response.status_code}).",
        ) from None

    payload = response.json()
    if not payload.get("ok"):
        description = str(payload.get("description", "unknown error"))
        print(f"Telegram API returned an error: method={method}, description={description[:300]}")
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


COLLECTION_NAMES = ("files", "challenges", "ledger")


async def _send_json_document(filename: str, content: bytes, caption: str) -> str:
    if not STORAGE_CHAT_ID:
        raise HTTPException(status_code=503, detail="Telegram storage channel is not configured.")
    result = await telegram_call(
        "sendDocument",
        data={"chat_id": STORAGE_CHAT_ID, "caption": caption[:900]},
        files={"document": (filename, content, "application/json")},
        timeout=120,
    )
    file_id = (result.get("document") or {}).get("file_id")
    if not file_id:
        raise HTTPException(status_code=502, detail="Telegram did not return a storage identifier.")
    return str(file_id)


async def _store_collection_snapshot(name: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Store a collection in bounded Telegram documents and verify it before publishing its pointer."""
    payload = json.dumps(records, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    parts: list[str] = []
    for index, offset in enumerate(range(0, max(1, len(payload)), TELEGRAM_CHUNK_BYTES), start=1):
        chunk = payload[offset:offset + TELEGRAM_CHUNK_BYTES]
        parts.append(await _send_json_document(
            f"ourworld-{name}-{index:06d}.json",
            chunk,
            f"OurWorld collection {name} · part {index}",
        ))
    manifest = json.dumps({
        "schema": 1, "collection": name, "sha256": digest,
        "count": len(records), "parts": parts,
    }, separators=(",", ":")).encode("utf-8")
    manifest_id = await _send_json_document(
        f"ourworld-{name}-manifest.json", manifest, f"OurWorld {name} collection manifest",
    )
    pointer = {"schema": 1, "file_id": manifest_id, "sha256": digest, "count": len(records)}
    verified = await _load_collection_snapshot(name, pointer)
    if verified != records:
        raise HTTPException(status_code=502, detail=f"Telegram verification failed for the {name} collection.")
    return pointer


async def _load_collection_snapshot(name: str, pointer: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        manifest = json.loads((await _download_telegram_file(str(pointer["file_id"]))).decode("utf-8"))
        if manifest.get("schema") != 1 or manifest.get("collection") != name:
            raise ValueError("collection manifest identity mismatch")
        parts = manifest.get("parts")
        if not isinstance(parts, list) or not parts:
            raise ValueError("collection manifest has no data parts")
        payload = b"".join([await _download_telegram_file(str(file_id)) for file_id in parts])
        digest = hashlib.sha256(payload).hexdigest()
        if digest != manifest.get("sha256") or digest != pointer.get("sha256"):
            raise ValueError("collection checksum mismatch")
        records = json.loads(payload.decode("utf-8"))
        if not isinstance(records, list) or len(records) != int(manifest.get("count", -1)):
            raise ValueError("collection record count mismatch")
        return records
    except HTTPException:
        raise
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"Collection read failed for {name}: {type(exc).__name__}")
        raise HTTPException(
            status_code=502,
            detail=f"The {name} collection could not be verified; existing data was left unchanged.",
        ) from None


async def read_app_state() -> tuple[int, dict[str, Any]]:
    """Read the single pinned JSON state document shared by files and challenges."""
    if not STATE_CHAT_ID:
        raise HTTPException(status_code=503, detail="Telegram state channel is not configured.")
    chat = await telegram_call("getChat", data={"chat_id": STATE_CHAT_ID})
    pinned = chat.get("pinned_message") or {}
    raw = pinned.get("text", "")
    if not raw:
        state = {"schema": 2, "files": [], "challenges": [], "balances": {}, "ledger": [], "selected": {}, "drafts": {}, "media_notice": {}, "profiles": {}, "profile_setup": {}}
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
        state.setdefault("schema", 3)
        state.setdefault("balances", {})
        state.setdefault("selected", {})
        state.setdefault("drafts", {})
        state.setdefault("media_notice", {})
        state.setdefault("profiles", {})
        state.setdefault("profile_setup", {})
        manifests = state.get("_collections", {})
        if not isinstance(manifests, dict):
            raise ValueError("collection index is invalid")
        for collection_name in COLLECTION_NAMES:
            pointer = manifests.get(collection_name)
            if pointer:
                state[collection_name] = await _load_collection_snapshot(collection_name, pointer)
            else:
                state.setdefault(collection_name, [])
        message_id = int(pinned["message_id"])
        # Losslessly migrate every legacy inline submission list before any
        # later write can hit Telegram's single-message state-size ceiling.
        legacy = [
            challenge for challenge in state.get("challenges", [])
            if challenge.get("submissions") and not challenge.get("submission_manifest_file_id")
        ]
        needs_collection_migration = any(
            collection_name not in manifests and bool(state.get(collection_name))
            for collection_name in COLLECTION_NAMES
        )
        if legacy or needs_collection_migration:
            for challenge in legacy:
                await _persist_submissions(challenge, list(challenge.get("submissions", [])))
            # One-time, automatic migration of the old inline arrays. The
            # original pinned record remains intact until every new collection
            # snapshot has been verified and its compact index is committed.
            await write_app_state(message_id, state)
        return message_id, state
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=500, detail="The pinned Telegram state record is invalid.")


CHALLENGE_CACHE_TTL_SECONDS = 5.0
_CHALLENGE_CACHE: tuple[float, list[dict[str, Any]]] | None = None


async def read_challenge_index() -> list[dict[str, Any]]:
    """Read only the challenge collection, with a short process-local cache."""
    global _CHALLENGE_CACHE
    now = time.monotonic()
    if _CHALLENGE_CACHE and now - _CHALLENGE_CACHE[0] < CHALLENGE_CACHE_TTL_SECONDS:
        return copy.deepcopy(_CHALLENGE_CACHE[1])

    if not STATE_CHAT_ID:
        raise HTTPException(status_code=503, detail="Telegram state channel is not configured.")
    chat = await telegram_call("getChat", data={"chat_id": STATE_CHAT_ID})
    pinned = chat.get("pinned_message") or {}
    raw = pinned.get("text", "")
    if not raw:
        challenges: list[dict[str, Any]] = []
    else:
        try:
            state = json.loads(raw)
            if not isinstance(state, dict):
                raise ValueError("state is not an object")
            manifests = state.get("_collections", {})
            if not isinstance(manifests, dict):
                raise ValueError("collection index is invalid")
            pointer = manifests.get("challenges")
            if pointer:
                challenges = await _load_collection_snapshot("challenges", pointer)
            else:
                challenges = state.get("challenges", [])
            if not isinstance(challenges, list):
                raise ValueError("challenge collection is invalid")
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            raise HTTPException(status_code=500, detail="The pinned Telegram challenge index is invalid.")
    _CHALLENGE_CACHE = (time.monotonic(), copy.deepcopy(challenges))
    return copy.deepcopy(challenges)


async def write_app_state(message_id: int, state: dict[str, Any]) -> None:
    """Persist growing collections separately; the pinned message stores only their pointers."""
    manifests = dict(state.get("_collections", {}))
    for collection_name in COLLECTION_NAMES:
        records = state.get(collection_name, [])
        if not isinstance(records, list):
            raise HTTPException(status_code=500, detail=f"Invalid {collection_name} collection.")
        payload = json.dumps(records, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        existing = manifests.get(collection_name) or {}
        if existing.get("sha256") != digest:
            # The old pointer remains authoritative until a complete snapshot has
            # been uploaded, read back, and checksum-verified.
            manifests[collection_name] = await _store_collection_snapshot(collection_name, records)

    compact_state = {
        key: value for key, value in state.items()
        if key not in COLLECTION_NAMES and key != "_collections"
    }
    compact_state["schema"] = 3
    compact_state["_collections"] = manifests
    document = json.dumps(compact_state, separators=(",", ":"), ensure_ascii=False)
    if len(document) > 3900:
        raise HTTPException(
            status_code=507,
            detail="OurWorld's compact state index is unexpectedly large; collection data was not discarded.",
        )
    await telegram_call("editMessageText", data={
        "chat_id": STATE_CHAT_ID, "message_id": message_id, "text": document,
        "disable_web_page_preview": True,
    })
    global _CHALLENGE_CACHE
    _CHALLENGE_CACHE = None
    state["_collections"] = manifests
    state["schema"] = 3


async def read_file_index() -> tuple[int, list[dict[str, Any]]]:
    message_id, state = await read_app_state()
    return message_id, state.get("files", [])


async def write_file_index(message_id: int, records: list[dict[str, Any]]) -> None:
    current_id, state = await read_app_state()
    state["files"] = records
    await write_app_state(current_id or message_id, state)


async def require_member(init_data: str) -> dict[str, Any]:
    return validate_init_data(init_data)


def require_admin(user: dict[str, Any]) -> str:
    user_id = str(user.get("id", ""))
    if user_id not in SYSTEM_CHALLENGE_ADMIN_IDS:
        raise HTTPException(status_code=403, detail="Admin access is required.")
    return user_id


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
    {
        "title": "At-home look reveal", "category": "private_media", "level": "Private", "reward": 25,
        "prompt": "AT HOME · PHOTO. Pick an outfit you feel attractive in. Take 2 private photos: one full outfit and one close-up detail (face, hands, neckline, or another area you choose). Send both to your partner. Completion: both photos are submitted. No nudity is required; choose your own limit."
    },
    {
        "title": "Window-light portrait", "category": "private_media", "level": "Private", "reward": 25,
        "prompt": "AT HOME · PHOTO. Stand inside your room beside a window and use the natural light for a portrait. Take 3 shots: looking at the camera, looking away, and a pose you choose. Keep the window covering closed enough that nobody outside can see you. Send the 3 photos privately. Completion: all 3 shots are submitted."
    },
    {
        "title": "Mirror outfit video", "category": "private_media", "level": "Playful", "reward": 35,
        "prompt": "AT HOME · VIDEO. Record a 10–20 second mirror video showing an outfit you chose. Turn once, pause for 2 seconds, then give the camera your best look. Keep the framing and outfit within your comfort level. Send the clip privately. Completion: one 10–20 second clip is submitted."
    },
    {
        "title": "Three-frame tease", "category": "private_media", "level": "Playful", "reward": 35,
        "prompt": "AT HOME · 3 PHOTOS. Make a sequence with the same outfit: photo 1 standing normally, photo 2 a different pose, photo 3 a close-up detail or accessory. You decide how much of yourself appears. Send the three photos in order. Completion: the complete 3-photo sequence is submitted."
    },
    {
        "title": "Choose my next look", "category": "private_media", "level": "Private", "reward": 30,
        "prompt": "AT HOME · PHOTO. Choose 2 outfits you are genuinely happy to wear. Send one photo of each outfit, labelled A and B. Your partner picks one; change into the chosen look and send a final photo. Completion: 3 photos total, including the final chosen look. You may veto either option."
    },
    {
        "title": "Private 15-second dance", "category": "private_media", "level": "Playful", "reward": 40,
        "prompt": "AT HOME · VIDEO. Choose a song and record a 15–30 second dance in a private room. Include 3 moves: a start pose, one move you like, and a finish pose. Any outfit and movement are fine. Send the clip privately. Completion: one 15–30 second video is submitted."
    },
    {
        "title": "Close-up mystery", "category": "private_media", "level": "Private", "reward": 30,
        "prompt": "AT HOME · PHOTO. Take 3 close-up photos of ordinary details around you or details of your outfit/accessories. Keep identifying documents, addresses and other people out of frame. Your partner guesses what each photo shows. Completion: send all 3 photos and reveal the answers."
    },
    {
        "title": "Voice plus visual", "category": "private_media", "level": "Playful", "reward": 40,
        "prompt": "AT HOME · PHOTO + AUDIO. Send one photo in a look you chose, then record a 10–20 second voice note saying what you like about that look and what mood you wanted to create. Completion: one photo and one voice note are submitted."
    },
    {
        "title": "The slow outfit reveal", "category": "private_media", "level": "Bold", "reward": 50,
        "prompt": "AT HOME · 3 PHOTOS. Start in a comfortable everyday outfit. Take photo 1 as-is, photo 2 after adding or changing one styling detail, and photo 3 in your final chosen look. This is a styling reveal, not a requirement to undress. Send the photos in order. Completion: all 3 photos are submitted."
    },
    {
        "title": "Camera-confidence clip", "category": "private_media", "level": "Playful", "reward": 40,
        "prompt": "AT HOME · VIDEO. Record a 15–25 second clip looking into the camera. Say one confident sentence, pause, then smile or strike a pose you like. You choose the outfit and framing. Send the clip privately. Completion: one 15–25 second clip is submitted."
    },
    {
        "title": "Balcony or doorway portrait", "category": "private_media", "level": "Private", "reward": 30,
        "prompt": "AT HOME · PHOTO. If you have a private balcony or doorway, take 2 portraits there; otherwise use a wall inside your home. Keep clothing on and make sure neighbours and passers-by cannot see into a private moment. Send 2 photos. Completion: both portraits are submitted. Skip the balcony if it is not private or safe."
    },
    {
        "title": "Pick the frame", "category": "private_media", "level": "Playful", "reward": 35,
        "prompt": "AT HOME · PHOTO. Take 3 versions of the same portrait: close-up, waist-up, and full outfit. Choose the one you like best and tell your partner why. Completion: submit all 3 photos and name your favourite."
    },
    {
        "title": "Window-side silhouette", "category": "private_media", "level": "Bold", "reward": 45,
        "prompt": "AT HOME · PHOTO OR VIDEO. From inside a fully private room, use window light to create a clothed silhouette or shadow portrait. Take 2 photos or record a 10-second clip. Close curtains/blinds as needed so nobody outside can see you. Completion: submit the 2 photos or one 10-second clip."
    },
    {
        "title": "Outfit detail reel", "category": "private_media", "level": "Playful", "reward": 40,
        "prompt": "AT HOME · VIDEO. Record a 15-second clip with 3 close-up shots of outfit details or accessories, then finish with a full look. Keep the camera on items and areas you choose. Completion: submit one 15-second video containing all 4 shots."
    },
    {
        "title": "Near-home colour hunt", "category": "near_home", "level": "Private", "reward": 30,
        "prompt": "NEAR HOME · 3 PHOTOS. Take a short walk in a familiar, safe area near home and photograph 3 things in the same colour. Do not photograph strangers, house numbers, vehicle plates or private property. Send the 3 photos and name the colour. Completion: 3 safe, non-identifying photos."
    },
    {
        "title": "Five-minute walk clip", "category": "near_home", "level": "Playful", "reward": 35,
        "prompt": "NEAR HOME · VIDEO. During a normal, safe walk near home, record a 10–15 second clip of your shoes walking or a tree/sky view. Do not film other people or traffic. Send the clip and one sentence about where the walk took you in general terms (no address). Completion: one clip and one sentence."
    },
    {
        "title": "Outside-the-door portrait", "category": "near_home", "level": "Private", "reward": 30,
        "prompt": "NEAR HOME · PHOTO. If it is permitted and safe, take 2 fully clothed portraits in a quiet shared outdoor area near your home. Do not block anyone, trespass, or include neighbours. If not suitable, take them just inside your doorway instead. Completion: submit 2 portraits."
    },
    {
        "title": "Sky check-in", "category": "near_home", "level": "Private", "reward": 20,
        "prompt": "NEAR HOME · PHOTO + TEXT. Step outside only if convenient and safe. Photograph the sky from a nearby open area or your window, then send a 2-sentence check-in describing your mood and one thing you wish your partner could see. Completion: one sky photo and 2 sentences."
    },
    {
        "title": "Private-room point of view", "category": "private_media", "level": "Bold", "reward": 50,
        "prompt": "AT HOME · VIDEO. Record a 20-second first-person clip showing a small sequence in your room: the door/room entrance, an outfit or accessory you chose, and a final pose. Keep personal documents, screens, addresses and other people out of frame. Completion: one 20-second clip with all 3 parts."
    },
    {
        "title": "Partner's photo brief", "category": "private_media", "level": "Playful", "reward": 40,
        "prompt": "AT HOME · PHOTO. Ask your partner to choose one of 3 safe prompts: 'soft and sweet', 'confident portrait', or 'mysterious lighting'. Create 2 photos matching the chosen prompt. You retain final say over outfit, pose and framing. Completion: submit 2 photos."
    },
    {
        "title": "Ten-second goodnight video", "category": "private_media", "level": "Private", "reward": 25,
        "prompt": "AT HOME · VIDEO. Before bed, record a 10–15 second goodnight clip: say your partner's name, share one thing you appreciated today, and end with a gesture you choose. Completion: submit one 10–15 second video."
    },
    {
        "title": "A little more daring", "category": "private_media", "level": "Bold", "reward": 55,
        "prompt": "AT HOME · PHOTO. Choose a private photo style that feels a little bolder than your usual one: dramatic lighting, a confident pose, a favourite outfit, or a close crop. Take 2 versions and send only the one(s) you freely choose. Completion: submit at least one photo. No nudity or specific body exposure is required."
    },
    {
        "title": "Two-location mini story", "category": "near_home", "level": "Playful", "reward": 40,
        "prompt": "HOME + NEAR HOME · 2 PHOTOS. Take one photo in a comfortable spot at home and a second from a safe nearby outdoor spot or window view. Make them look like two scenes in a tiny story and add a one-line caption for each. Avoid addresses and identifiable strangers. Completion: 2 photos and 2 captions."
    },
    {
        "title": "Make a private teaser", "category": "private_media", "level": "Bold", "reward": 60,
        "prompt": "AT HOME · PHOTO + VIDEO. Create a private teaser for your partner: one chosen-look photo plus a 10–15 second video with a greeting, a pose or movement you choose, and a playful sign-off. Keep it within your agreed boundaries. Completion: one photo and one video are submitted."
    },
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



def _prune_challenges(state: dict[str, Any]) -> None:
    """Compatibility shim: challenge history is retained in the external collection."""
    state.setdefault("challenges", [])


def _other_member(user_id: str) -> str | None:
    return next((member for member in sorted(ALLOWED_USERS) if member != user_id), None)


def member_ids() -> list[str]:
    """Return the invited Telegram member IDs in a stable order."""
    return sorted(ALLOWED_USERS)


def _challenge_buttons(challenge_id: str) -> dict[str, Any]:
    if WEBAPP_URL.startswith("https://"):
        url = f"{WEBAPP_URL.rstrip('/')}/?challenge_id={challenge_id}"
        button = {"text": "Submit media", "web_app": {"url": url}}
    else:
        button = {"text": "Submit media", "callback_data": f"ow:submit:{challenge_id}"}
    return {"inline_keyboard": [[button]]}

async def _send_challenge(challenge: dict[str, Any]) -> None:
    for target in challenge["targets"]:
        text = (
            f"OurWorld · {challenge['kind'].title()} challenge\n\n"
            f"{challenge['title']} [{challenge['level']}]\n"
            f"Challenge ID: {challenge['id']}\nReward: {challenge['reward']} points\n\n"
            f"{challenge['prompt']}\n\n"
            "When you're ready, tap Submit media to choose from your gallery or camera."
        )
        await telegram_call("sendMessage", data={
            "chat_id": target, "text": text,
            "reply_markup": json.dumps(_challenge_buttons(challenge["id"])),
        })

def _submission_media(submission: dict[str, Any]) -> list[dict[str, Any]]:
    media = submission.get("media")
    if isinstance(media, list) and media:
        return media
    if submission.get("file_id"):
        return [{
            "file_id": submission["file_id"],
            "media_type": submission.get("media_type", "photo"),
            "filename": submission.get("filename", "submission"),
        }]
    return []


def _split_upload_content(content: bytes) -> list[bytes]:
    return [content[offset:offset + TELEGRAM_CHUNK_BYTES]
            for offset in range(0, len(content), TELEGRAM_CHUNK_BYTES)]


def _encode_gallery_webp(image: Image.Image) -> bytes | None:
    """Encode a bounded 128px WebP preview suitable for the shared gallery."""
    image = ImageOps.exif_transpose(image).convert("RGB")
    for edge in (128, 112, 96):
        resized = image.copy()
        resized.thumbnail((edge, edge))
        for quality in (38, 30, 22):
            output = BytesIO()
            resized.save(output, format="WEBP", quality=quality, method=4)
            content = output.getvalue()
            if 0 < len(content) <= 32 * 1024:
                return content
    return None


def _fallback_gallery_thumbnail(media_type: str, mime_type: str, filename: str = "") -> bytes:
    """Create a tiny tile when Telegram media cannot be decoded."""
    label = (media_type or mime_type or "file").replace("/", " ").replace("_", " ").upper()
    if filename and "." in filename:
        label = filename.rsplit(".", 1)[-1][:8].upper()
    image = Image.new("RGB", (128, 128), (37, 42, 52))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((13, 13, 115, 115), radius=14, fill=(54, 62, 76))
    draw.text((64, 54), "MEDIA", fill=(245, 247, 250), anchor="mm")
    draw.text((64, 77), label[:14], fill=(190, 200, 215), anchor="mm")
    output = BytesIO()
    image.save(output, format="WEBP", quality=42, method=4)
    return output.getvalue()


def _create_gallery_thumbnail(content: bytes, media_type: str, mime_type: str) -> bytes | None:
    """Create a tiny WebP from the first decodable frame of a stored video."""
    try:
        # Still images (including animated formats) use their first frame.
        try:
            with Image.open(BytesIO(content)) as source:
                source.seek(0)
                return _encode_gallery_webp(source)
        except Exception:
            pass

        # Detect MP4/MOV, Matroska/WebM and Telegram video records.
        looks_like_video = (
            media_type in {"video", "video_note"}
            or mime_type.startswith("video/")
            or b"ftyp" in content[:64]
            or content.startswith(bytes.fromhex("1a45dfa3"))
        )
        if not looks_like_video:
            return None

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        # stdin is a non-seekable pipe. Seeking before -i fails for pipe input.
        # Seek after -i, and retry without seeking for unusual codecs.
        commands = [
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-ss", "0", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
        ]
        for command in commands:
            result = subprocess.run(command, input=content, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=45, check=False)
            if result.returncode == 0 and result.stdout:
                with Image.open(BytesIO(result.stdout)) as frame:
                    preview = _encode_gallery_webp(frame)
                if preview:
                    return preview
            error = result.stderr.decode("utf-8", errors="replace")[-500:]
            print(f"Video preview extraction attempt failed: {error}")
    except Exception as exc:
        print(f"Gallery preview generation failed: {type(exc).__name__}")
    return None


async def _store_thumbnail(content: bytes, caption: str) -> str:
    """Store a tiny JPEG gallery preview as a Telegram photo."""
    try:
        with Image.open(BytesIO(content)) as source:
            output = BytesIO()
            source.convert("RGB").save(output, format="JPEG", quality=58, optimize=True)
            jpeg_content = output.getvalue()
    except Exception as exc:
        print(f"Gallery thumbnail conversion failed: {type(exc).__name__}")
        raise HTTPException(status_code=422, detail="Gallery thumbnail could not be encoded.") from None

    result = await telegram_call(
        "sendPhoto",
        data={"chat_id": STORAGE_CHAT_ID, "caption": caption[:900]},
        files={"photo": ("ourworld-preview.jpg", jpeg_content, "image/jpeg")},
        timeout=60,
    )
    photo_sizes = result.get("photo")
    if not isinstance(photo_sizes, list) or not photo_sizes:
        print(f"Telegram preview upload returned unexpected fields: {','.join(sorted(result.keys()))}")
        raise HTTPException(status_code=502, detail="Telegram did not return a photo identifier for the gallery thumbnail.")
    file_id = next((item.get("file_id") for item in photo_sizes if isinstance(item, dict) and item.get("file_id")), None)
    if not file_id:
        print("Telegram preview upload returned photo sizes without file identifiers.")
        raise HTTPException(status_code=502, detail="Telegram did not return a photo identifier for the gallery thumbnail.")
    return str(file_id)


async def _store_upload_record(filename: str, mime_type: str, content: bytes,
                               media_type: str, caption: str) -> dict[str, Any]:
    """Store large files as Telegram documents small enough for Bot API downloads."""
    if len(content) > TELEGRAM_CHUNK_BYTES:
        chunks = []
        parts = _split_upload_content(content)
        for index, part in enumerate(parts, start=1):
            part_name = filename + ".part" + str(index).zfill(3)
            result = await telegram_call(
                "sendDocument",
                data={"chat_id": STORAGE_CHAT_ID, "caption": caption + " · part " + str(index) + "/" + str(len(parts))},
                files={"document": (part_name, part, "application/octet-stream")},
                timeout=httpx.Timeout(connect=30, read=180, write=600, pool=30),
            )
            document = result.get("document") or {}
            if not document.get("file_id"):
                raise HTTPException(status_code=502, detail="Telegram did not return a file identifier for an upload part.")
            chunks.append({"file_id": document["file_id"], "message_id": result["message_id"]})
        return {"chunks": chunks, "media_type": media_type, "filename": filename,
                "mime_type": mime_type, "size": len(content)}

    if media_type == "photo" and len(content) <= 10 * 1024 * 1024 and mime_type in {"image/jpeg", "image/png"}:
        method, field = "sendPhoto", "photo"
    elif media_type == "video" and mime_type in {"video/mp4", "video/x-m4v"}:
        method, field = "sendVideo", "video"
    elif media_type == "audio" and mime_type in {"audio/mpeg", "audio/mp4", "audio/x-m4a"}:
        method, field = "sendAudio", "audio"
    else:
        method, field = "sendDocument", "document"
    result = await telegram_call(
        method, data={"chat_id": STORAGE_CHAT_ID, "caption": caption},
        files={field: (filename, content, mime_type)},
        timeout=httpx.Timeout(connect=30, read=180, write=600, pool=30),
    )
    telegram_media = result.get(field)
    thumbnail_file_id = None
    if field == "photo" and isinstance(telegram_media, list) and telegram_media:
        file_id = telegram_media[-1].get("file_id")
        thumbnail_file_id = telegram_media[0].get("file_id")
    elif isinstance(telegram_media, dict):
        file_id = telegram_media.get("file_id")
        thumbnail = telegram_media.get("thumbnail") or telegram_media.get("thumb") or {}
        thumbnail_file_id = thumbnail.get("file_id") if isinstance(thumbnail, dict) else None
    else:
        file_id = None
    if not file_id:
        raise HTTPException(status_code=502, detail="Telegram did not return a media file identifier.")
    record = {"message_id": result["message_id"], "file_id": file_id,
              "media_type": media_type, "filename": filename, "mime_type": mime_type,
              "size": len(content)}
    if thumbnail_file_id:
        record["thumbnail_file_id"] = thumbnail_file_id
        record["thumbnail_mime_type"] = "image/jpeg"
    return record


async def _download_telegram_file(file_id: str) -> bytes:
    file_info = await telegram_call("getFile", data={"file_id": file_id})
    file_path = file_info.get("file_path")
    if not file_path:
        raise HTTPException(status_code=502, detail="Telegram did not return a file path.")
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.get("https://api.telegram.org/file/bot" + BOT_TOKEN + "/" + file_path)
    response.raise_for_status()
    return response.content


async def _store_submission_manifest(challenge_id: str, submissions: list[dict[str, Any]]) -> str:
    """Store a complete, immutable submission-history snapshot in Telegram Files."""
    payload = json.dumps({"schema": 1, "challenge_id": challenge_id, "submissions": submissions},
                         separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    result = await telegram_call(
        "sendDocument",
        data={"chat_id": STORAGE_CHAT_ID, "caption": f"OurWorld submissions · {challenge_id}"},
        files={"document": (f"submissions-{challenge_id}.json", payload, "application/json")},
        timeout=120,
    )
    file_id = (result.get("document") or {}).get("file_id")
    if not file_id:
        raise HTTPException(status_code=502, detail="Telegram did not return the submission archive identifier.")
    return file_id


async def _load_submissions(challenge: dict[str, Any]) -> list[dict[str, Any]]:
    """Load the archive, or preserve/read legacy inline submissions during migration."""
    file_id = challenge.get("submission_manifest_file_id")
    if not file_id:
        return list(challenge.get("submissions", []))
    try:
        payload = json.loads((await _download_telegram_file(str(file_id))).decode("utf-8"))
        records = payload.get("submissions")
        if not isinstance(records, list):
            raise ValueError("invalid submission manifest")
        return records
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, ValueError) as exc:
        print(f"Submission archive read failed for {challenge.get('id')}: {type(exc).__name__}")
        raise HTTPException(status_code=502, detail="Submission history could not be read; no records were changed.")


async def _persist_submissions(challenge: dict[str, Any], submissions: list[dict[str, Any]]) -> None:
    # Write the new snapshot first. The previous inline data or manifest remains
    # authoritative unless the small state-pointer update succeeds.
    file_id = await _store_submission_manifest(str(challenge["id"]), submissions)
    challenge["submission_manifest_file_id"] = file_id
    challenge["submission_count"] = len(submissions)
    challenge["pending_user_ids"] = [
        str(item.get("user_id")) for item in submissions
        if item.get("status") == "awaiting_review"
    ]
    challenge["submissions"] = []


async def _download_stored_record(record: dict[str, Any]) -> bytes:
    chunks = record.get("chunks")
    if isinstance(chunks, list) and chunks:
        content = []
        for part in chunks:
            content.append(await _download_telegram_file(part["file_id"]))
        return b"".join(content)
    if record.get("file_id"):
        return await _download_telegram_file(record["file_id"])
    raise HTTPException(status_code=404, detail="Stored media is unavailable.")


def _webapp_button(text: str, url: str) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": text, "web_app": {"url": url}}]]}


async def _notify_reviewer(challenge: dict[str, Any], submission: dict[str, Any], reviewer: str) -> None:
    if not WEBAPP_URL.startswith("https://"):
        return
    url = f"{WEBAPP_URL.rstrip('/')}/?challenge_id={challenge['id']}&submission_id={submission['id']}&view=review"
    await telegram_call("sendMessage", data={
        "chat_id": reviewer,
        "text": f"Approval needed · “{challenge['title']}”\nOpen the OurWorld gallery to review this submission.",
        "reply_markup": json.dumps(_webapp_button("Review submission", url)),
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
        elif action in {"accept", "decline", "withdraw"}:
            answer = "Accept, decline, and withdraw have been removed. Use Submit media when you're ready."
        elif action == "submit":
            if actor not in challenge.get("targets", []):
                answer = "Only the assigned participant can submit media."
            elif challenge.get("status") in {"completed", "declined", "withdrawn"}:
                answer = "This challenge is already closed."
            elif any(s.get("user_id") == actor and s.get("status") == "awaiting_review" for s in await _load_submissions(challenge)):
                answer = "Your submission is already waiting for review."
            else:
                state.setdefault("selected", {})[actor] = challenge_id
                challenge["status"] = "active"
                answer = "Ready for your media. Send a photo, video, voice note, audio file, or document in this chat."
        elif action in {"approve", "revise"}:
            answer = "Open the OurWorld Mini App to view the media and review this submission."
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
        if not challenge or user_id not in challenge.get("targets", []) or challenge.get("status") in {"completed", "declined", "withdrawn"}:
            state.setdefault("selected", {}).pop(user_id, None)
            try:
                await telegram_call("deleteMessage", data={"chat_id": chat_id, "message_id": message["message_id"]})
            except Exception:
                pass
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Open the challenge in OurWorld and use Submit media to upload it privately."})
            return
        existing_submissions = await _load_submissions(challenge)
        if any(s.get("user_id") == user_id and s.get("status") == "awaiting_review" for s in existing_submissions):
            state.setdefault("selected", {}).pop(user_id, None)
            try:
                await telegram_call("deleteMessage", data={"chat_id": chat_id, "message_id": message["message_id"]})
            except Exception:
                pass
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Your previous submission is still waiting for review."})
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
            "media_type": media_type, "media": [{
                "file_id": media.get("file_id"), "media_type": media_type,
                "filename": media.get("file_name") or message.get("caption") or media_type,
                "mime_type": media.get("mime_type") or "application/octet-stream",
            }],
            "status": "awaiting_review",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
        }
        existing_submissions.append(submission)
        await _persist_submissions(challenge, existing_submissions)
        challenge["status"] = "awaiting_review"
        state.setdefault("selected", {}).pop(user_id, None)
        reviewer = str(challenge.get("reviewers", {}).get(user_id, challenge.get("reviewer_id", "")))
        self_review = reviewer == user_id
        if self_review:
            submission["status"] = "approved"
            submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            _ledger(state, user_id, int(challenge["reward"]), f"Completed {challenge['title']}")
            challenge["status"] = "completed"
        await write_app_state(state_message_id, state)
    # Remove the user's original upload from the bot chat; the stored channel copy
    # remains private and is served only through authenticated Mini App endpoints.
    try:
        await telegram_call("deleteMessage", data={"chat_id": chat_id, "message_id": message["message_id"]})
    except Exception as exc:
        print(f"Challenge chat cleanup failed: {type(exc).__name__}")
    confirmation = {
        "chat_id": chat_id,
        "text": "Your media is saved in the OurWorld gallery. " + ("Your challenge is complete and points were awarded." if self_review else "Your partner has been notified to review it."),
    }
    if WEBAPP_URL.startswith("https://"):
        confirmation["reply_markup"] = json.dumps(_webapp_button("Open gallery", WEBAPP_URL))
    await telegram_call("sendMessage", data=confirmation)
    if reviewer and reviewer != user_id and not self_review:
        try:
            await _notify_reviewer(challenge, submission, reviewer)
        except Exception as exc:
            print(f"Challenge reviewer notification failed: {type(exc).__name__}")

async def _handle_text_message(message: dict[str, Any], user_id: str, chat_id: int, text_value: str) -> None:
    menu_commands = {
        "✨ Create challenge": "/create",
        "📋 Challenges": "/challenges",
        "🖼 Gallery": "/gallery",
        "🏆 Points": "/points",
    }
    text_value = menu_commands.get(text_value, text_value)
    command_text = text_value.split()[0].split("@")[0].lower() if text_value.startswith("/") else ""
    args = text_value.split()[1:] if command_text else []
    if command_text in {"/start", "/help"}:
        welcome = (
            "Welcome to OurWorld. Open the shared Mini App to see challenges and the gallery. "
            "Use the buttons below or /create, /challenges, /gallery and /points."
        )
        if user_id in SYSTEM_CHALLENGE_ADMIN_IDS:
            welcome += "\\n\\nAdmin: /owforge creates the two private system challenges."
        keyboard = {
            "keyboard": [
                [{"text": "✨ Create challenge"}, {"text": "📋 Challenges"}],
                [{"text": "🖼 Gallery"}, {"text": "🏆 Points"}],
            ],
            "resize_keyboard": True, "is_persistent": True,
        }
        await telegram_call("sendMessage", data={
            "chat_id": chat_id,
            "text": welcome,
            "reply_markup": json.dumps(keyboard),
        })
        if WEBAPP_URL.startswith("https://"):
            await telegram_call("sendMessage", data={
                "chat_id": chat_id,
                "text": "Open the shared challenges and submissions gallery:",
                "reply_markup": json.dumps(_webapp_button("Open shared gallery", WEBAPP_URL.rstrip("/") + "/?view=gallery")),
            })
            if user_id in SYSTEM_CHALLENGE_ADMIN_IDS:
                await telegram_call("sendMessage", data={
                    "chat_id": chat_id,
                    "text": "Admin controls: manage challenges, gallery submissions and both point balances.",
                    "reply_markup": json.dumps(_webapp_button("Open admin dashboard", f"{WEBAPP_URL.rstrip('/')}/?admin=1")),
                })
        return
    if command_text == "/systemchallenge":
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Random system challenges have been retired."})
        return
    if command_text == "/owforge":
        if user_id not in SYSTEM_CHALLENGE_ADMIN_IDS:
            return
        async with STATE_LOCK:
            state_message_id, state = await read_app_state()
            state.setdefault("system_drafts", {})[user_id] = {"step": "title"}
            await write_app_state(state_message_id, state)
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "Create two separate system challenges. First you will create the one assigned only to you, then a different one assigned only to the other participant. Each has its own title, instructions and reward. Use /cancel to stop."})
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
            state.setdefault("system_drafts", {}).pop(user_id, None)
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
    if command_text in {"/challenges", "/submissions", "/gallery"}:
        if WEBAPP_URL.startswith("https://"):
            keyboard = {"inline_keyboard": [[{"text": "Open shared gallery", "web_app": {"url": WEBAPP_URL.rstrip("/") + "/?view=gallery"}}]]}
            await telegram_call("sendMessage", data={
                "chat_id": chat_id,
                "text": "Your shared challenges and submissions are in the OurWorld Mini App.",
                "reply_markup": json.dumps(keyboard),
            })
        else:
            await telegram_call("sendMessage", data={"chat_id": chat_id, "text": "The OurWorld Mini App URL is not configured."})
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

    system_draft_handled = False
    system_created = []
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        system_drafts = state.setdefault("system_drafts", {})
        system_draft = system_drafts.get(user_id)
        if system_draft:
            system_draft_handled = True
            step = system_draft.get("step")
            targets = member_ids()
            if len(targets) != 2 or user_id not in targets:
                response = "System challenge authoring needs exactly two configured members, including your own Telegram account. Check ALLOWED_TELEGRAM_USER_IDS."
                system_drafts.pop(user_id, None)
            else:
                target_order = [user_id, _other_member(user_id)]
                target_index = int(system_draft.get("target_index", 0))
                target_label = "your challenge" if target_index == 0 else "the other participant's challenge"
                if step == "title":
                    if len(text_value.strip()) < 3 or len(text_value.strip()) > 60:
                        response = "Send a title between 3 and 60 characters."
                    else:
                        system_draft.update({"title": text_value.strip(), "step": "prompt"})
                        response = f"Now send the instructions for {target_label} (3–400 characters)."
                elif step == "prompt":
                    if len(text_value.strip()) < 3 or len(text_value.strip()) > 400:
                        response = "Instructions must be between 3 and 400 characters."
                    elif not _challenge_prompt_allowed(text_value):
                        response = "Please remove coercion, secret recording, minors, non-consensual or dangerous elements."
                    else:
                        system_draft.update({"prompt": text_value.strip(), "step": "reward"})
                        response = f"Set the reward for {target_label} as a whole number from 10 to 500 points."
                elif step == "reward":
                    try:
                        reward = int(text_value.strip())
                    except ValueError:
                        reward = 0
                    if reward < 10 or reward > 500:
                        response = "Reward must be a whole number between 10 and 500."
                    else:
                        system_draft.setdefault("challenges", []).append({
                            "target_id": target_order[target_index],
                            "title": system_draft["title"],
                            "prompt": system_draft["prompt"],
                            "reward": reward,
                        })
                        if target_index == 0:
                            system_draft.update({"target_index": 1, "step": "title"})
                            system_draft.pop("title", None)
                            system_draft.pop("prompt", None)
                            response = "Your challenge is saved. Now create the separate challenge for the other participant. Send its title (3–60 characters)."
                        else:
                            system_draft["step"] = "confirm"
                            first, second = system_draft["challenges"]
                            response = (
                                "Both separate challenges are ready:\n"
                                f"• You: {first['title']} · {first['reward']} points\n"
                                f"• Other participant: {second['title']} · {second['reward']} points\n\n"
                                "Final check: both participants are adults, participation is voluntary, and all media is consensual and shared only with the agreed recipient. No secret recording, coercion, public exposure of unsuspecting people, or dangerous/illegal activity. Reply YES to publish both, or /cancel."
                            )
                elif step == "confirm":
                    if text_value.strip().lower() not in {"yes", "yes, i confirm", "i confirm"}:
                        response = "Reply YES to publish both separate challenges after confirming the safety conditions, or /cancel."
                    else:
                        _prune_challenges(state)
                        for draft_item in system_draft.get("challenges", []):
                            if len(state["challenges"]) >= 5:
                                _prune_challenges(state)
                            target = draft_item["target_id"]
                            reviewer = _other_member(target)
                            challenge = {
                                "id": uuid4().hex[:10], "kind": "system",
                                "title": draft_item["title"], "category": "admin_authored",
                                "level": "Custom", "reward": int(draft_item["reward"]),
                                "prompt": draft_item["prompt"], "creator_id": user_id,
                                "reviewer_id": reviewer or target,
                                "reviewers": {target: reviewer or target},
                                "targets": [target], "accepted": [], "declined": [],
                                "submissions": [], "status": "pending", "refunded": False,
                                "created_at": datetime.now(timezone.utc).isoformat(),
                            }
                            state["challenges"].append(challenge)
                            system_created.append(challenge)
                        system_drafts.pop(user_id, None)
                        response = (
                            f"Published two independent system challenges. Your challenge: {system_created[0]['id']}. "
                            f"Other participant's challenge: {system_created[1]['id']}. Each was sent only to its assigned recipient."
                        )
                else:
                    system_drafts.pop(user_id, None)
                    response = "System challenge draft reset. Use /owforge to start again."
            await write_app_state(state_message_id, state)
    if system_draft_handled:
        await telegram_call("sendMessage", data={"chat_id": chat_id, "text": response})
        for challenge in system_created:
            await _send_challenge(challenge)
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


@app.get("/api/v1/challenges", tags=["challenges"])
async def list_challenges(
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    """Return challenge cards without reading any submission archives or media."""
    user = await require_member(init_data)
    user_id = str(user["id"])
    async with STATE_LOCK:
        challenge_records = await read_challenge_index()
        challenges = []
        for challenge in challenge_records:
            targets = challenge.get("targets", [])
            if user_id not in targets:
                continue
            legacy_submissions = challenge.get("submissions", [])
            pending_users = challenge.get("pending_user_ids")
            if not isinstance(pending_users, list):
                pending_users = [
                    item.get("user_id") for item in legacy_submissions
                    if item.get("status") == "awaiting_review"
                ]
            challenges.append({
                "id": challenge.get("id"),
                "kind": challenge.get("kind"),
                "title": challenge.get("title"),
                "prompt": challenge.get("prompt"),
                "reward": challenge.get("reward"),
                "level": challenge.get("level"),
                "status": challenge.get("status"),
                "targets": targets,
                "submission_count": int(challenge.get("submission_count", len(legacy_submissions))),
                "own_pending": user_id in pending_users,
            })
    return {"challenges": challenges}


@app.get("/api/v1/gallery", tags=["gallery"])
async def get_gallery(
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    """Return only challenge metadata; submission archives are fetched on demand."""
    user = await require_member(init_data)
    user_id = str(user.get("id", ""))
    async with STATE_LOCK:
        challenge_records = await read_challenge_index()
        challenges = [{
            "id": challenge.get("id"),
            "kind": challenge.get("kind"),
            "title": challenge.get("title"),
            "prompt": challenge.get("prompt"),
            "reward": challenge.get("reward"),
            "level": challenge.get("level"),
            "status": challenge.get("status"),
            "targets": challenge.get("targets", []),
            "reviewers": challenge.get("reviewers", {}),
            "reviewer_id": challenge.get("reviewer_id"),
            "creator_id": challenge.get("creator_id"),
            "created_at": challenge.get("created_at"),
            "submission_count": int(challenge.get("submission_count", len(challenge.get("submissions", [])))),
            "gallery_previews": [{
                "id": p.get("id"), "user_id": p.get("user_id"),
                "submission_id": p.get("submission_id"), "media_index": p.get("media_index"),
            } for p in challenge.get("gallery_previews", [])
                if p.get("id") and p.get("thumbnail_file_id")],
            "submissions": [],
        } for challenge in challenge_records]
    personal_challenges = [item for item in challenges if user_id in item.get("targets", [])]
    return {"challenges": personal_challenges, "gallery": challenges}


@app.get("/api/v1/gallery/{challenge_id}/preview/{preview_id}", tags=["gallery"])
async def get_gallery_preview(challenge_id: str, preview_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data")) -> Response:
    await require_member(init_data)
    async with STATE_LOCK:
        challenges = await read_challenge_index()
        challenge = next((item for item in challenges if item.get("id") == challenge_id), None)
        preview = next((item for item in (challenge or {}).get("gallery_previews", []) if item.get("id") == preview_id), None)
        file_id = str((preview or {}).get("thumbnail_file_id", ""))
        mime_type = str((preview or {}).get("thumbnail_mime_type", "image/webp"))
    if not file_id:
        raise HTTPException(status_code=404, detail="Gallery preview not found.")
    content = await _download_telegram_file(file_id)
    return Response(content=content, media_type=mime_type, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/v1/gallery/{challenge_id}", tags=["gallery"])
async def get_gallery_challenge(
    challenge_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    """Load one challenge's submission archive only when that gallery section is opened."""
    await require_member(init_data)
    async with STATE_LOCK:
        challenge_records = await read_challenge_index()
        challenge = next((item for item in challenge_records if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        archived_submissions = await _load_submissions(challenge)
        submissions = []
        for submission in archived_submissions:
            media = _submission_media(submission)
            submissions.append({
                "id": submission.get("id"),
                "user_id": submission.get("user_id"),
                "status": submission.get("status"),
                "submitted_at": submission.get("submitted_at"),
                "reviewed_at": submission.get("reviewed_at"),
                "media": [{
                    "index": index,
                    "media_type": item.get("media_type", "document"),
                    "filename": item.get("filename", "submission"),
                    "has_thumbnail": bool(item.get("thumbnail_file_id")),
                } for index, item in enumerate(media) if item.get("file_id") or item.get("chunks")],
            })
        result = {
            "id": challenge.get("id"),
            "kind": challenge.get("kind"),
            "title": challenge.get("title"),
            "prompt": challenge.get("prompt"),
            "reward": challenge.get("reward"),
            "level": challenge.get("level"),
            "status": challenge.get("status"),
            "targets": challenge.get("targets", []),
            "reviewers": challenge.get("reviewers", {}),
            "reviewer_id": challenge.get("reviewer_id"),
            "creator_id": challenge.get("creator_id"),
            "created_at": challenge.get("created_at"),
            "submission_count": len(submissions),
            "submissions": submissions,
        }
    return result


@app.post("/api/v1/admin/gallery/previews/reset", tags=["admin"])
async def reset_gallery_previews(
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    """Remove all preview references so a fresh backfill can regenerate them."""
    user = await require_member(init_data)
    require_admin(user)
    reset_count = 0
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        for challenge in state.get("challenges", []):
            submissions = await _load_submissions(challenge)
            challenge_changed = False
            for submission in submissions:
                for media in _submission_media(submission):
                    if media.pop("thumbnail_file_id", None):
                        reset_count += 1
                        challenge_changed = True
                    media.pop("thumbnail_mime_type", None)
                    media.pop("thumbnail_size", None)
                    media.pop("thumbnail_fallback", None)
            challenge["gallery_previews"] = []
            if challenge_changed:
                await _persist_submissions(challenge, submissions)
        await write_app_state(state_message_id, state)
    return {"reset": True, "removed": reset_count}


@app.post("/api/v1/admin/gallery/previews/backfill", tags=["admin"])
async def backfill_gallery_previews(
    payload: dict[str, Any] = Body(default={}),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    """Generate missing previews for historical submissions in small resumable batches."""
    user = await require_member(init_data)
    require_admin(user)
    try:
        offset = max(0, int(payload.get("offset", 0)))
        limit = min(10, max(1, int(payload.get("limit", 5))))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Offset and limit must be integers.")

    processed = generated = reused = skipped = 0
    cursor = 0
    next_offset = offset
    has_more = False
    changed_state = False
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        for challenge in state.get("challenges", []):
            submissions = await _load_submissions(challenge)
            challenge_changed = False
            previews = challenge.setdefault("gallery_previews", [])
            for submission in submissions:
                submission_id = str(submission.get("id", ""))
                for media_index, media in enumerate(_submission_media(submission)):
                    if not media.get("file_id") and not media.get("chunks"):
                        continue
                    if cursor < offset:
                        cursor += 1
                        continue
                    if processed >= limit:
                        has_more = True
                        next_offset = cursor
                        break
                    processed += 1
                    cursor += 1
                    next_offset = cursor
                    media_changed = False
                    thumbnail_id = str(media.get("thumbnail_file_id", ""))
                    # Retry historical records that only have a generic fallback tile.
                    if thumbnail_id and not media.get("thumbnail_fallback"):
                        reused += 1
                    else:
                        if thumbnail_id and media.get("thumbnail_fallback"):
                            media.pop("thumbnail_file_id", None)
                            media.pop("thumbnail_mime_type", None)
                            media.pop("thumbnail_size", None)
                            thumbnail_id = ""
                        try:
                            original = await _download_stored_record(media)
                            preview_bytes = await asyncio.to_thread(
                                _create_gallery_thumbnail, original,
                                str(media.get("media_type", "document")),
                                str(media.get("mime_type", "application/octet-stream")),
                            )
                        except Exception as exc:
                            print(f"Historical preview source unavailable: {type(exc).__name__}")
                            preview_bytes = None
                        if not preview_bytes:
                            # Preserve a gallery tile for animated stickers, unsupported
                            # formats, and Telegram files that are no longer downloadable.
                            preview_bytes = await asyncio.to_thread(
                                _fallback_gallery_thumbnail,
                                str(media.get("media_type", "document")),
                                str(media.get("mime_type", "application/octet-stream")),
                                str(media.get("filename", "")),
                            )
                            media["thumbnail_fallback"] = True
                        else:
                            media["thumbnail_fallback"] = False
                        thumbnail_id = await _store_thumbnail(
                            preview_bytes,
                            f"OurWorld historical preview · {challenge.get('title', '')} · {submission.get('user_id', '')}",
                        )
                        media["thumbnail_file_id"] = thumbnail_id
                        media["thumbnail_mime_type"] = "image/jpeg"
                        media["thumbnail_size"] = len(preview_bytes)
                        generated += 1
                        media_changed = True
                    if thumbnail_id:
                        exists = any(
                            (item.get("submission_id") == submission_id
                             and int(item.get("media_index", -1)) == media_index)
                            or item.get("thumbnail_file_id") == thumbnail_id
                            for item in previews
                        )
                        preview_mime = media.get(
                            "thumbnail_mime_type",
                            "image/webp" if media.get("thumbnail_size") else "image/jpeg",
                        )
                        if exists:
                            for existing_preview in previews:
                                if ((existing_preview.get("submission_id") == submission_id
                                     and int(existing_preview.get("media_index", -1)) == media_index)
                                    or existing_preview.get("thumbnail_file_id") == thumbnail_id):
                                    # The frontend caches preview object URLs by preview ID.
                                    # Rotate the ID when the underlying Telegram file changes so
                                    # clients fetch the regenerated thumbnail instead of reusing
                                    # a stale placeholder URL.
                                    if existing_preview.get("thumbnail_file_id") != thumbnail_id:
                                        existing_preview["id"] = uuid4().hex[:12]
                                    existing_preview["thumbnail_file_id"] = thumbnail_id
                                    existing_preview["thumbnail_mime_type"] = preview_mime
                                    break
                        else:
                            previews.append({
                                "id": uuid4().hex[:12],
                                "user_id": str(submission.get("user_id", "")),
                                "submission_id": submission_id,
                                "media_index": media_index,
                                "thumbnail_file_id": thumbnail_id,
                                "thumbnail_mime_type": preview_mime,
                            })
                        media_changed = True
                    challenge_changed = challenge_changed or media_changed
                if has_more:
                    break
            if challenge_changed:
                await _persist_submissions(challenge, submissions)
                changed_state = True
            if has_more:
                break
        if changed_state:
            await write_app_state(state_message_id, state)
    return {
        "processed": processed,
        "generated": generated,
        "reused": reused,
        "skipped": skipped,
        "next_offset": next_offset,
        "has_more": has_more,
    }

@app.get("/api/v1/admin/dashboard", tags=["admin"])
async def admin_dashboard(
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    async with STATE_LOCK:
        _, state = await read_app_state()
        return {
            "members": [
                {"user_id": member, "balance": int(state.get("balances", {}).get(member, 0))}
                for member in member_ids()
            ],
            "challenges": [
                {**challenge, "submissions": await _load_submissions(challenge)}
                for challenge in state.get("challenges", [])
            ],
            "ledger": state.get("ledger", [])[-30:],
        }


@app.delete("/api/v1/admin/challenges/{challenge_id}", tags=["admin"])
async def admin_delete_challenge(
    challenge_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        media_message_ids = [
            message_id
            for submission in await _load_submissions(challenge)
            for message_id in submission.get("storage_message_ids", [])
        ]
        state["challenges"] = [item for item in state.get("challenges", []) if item.get("id") != challenge_id]
        await write_app_state(state_message_id, state)
    deleted_media = 0
    for message_id in media_message_ids:
        try:
            await telegram_call("deleteMessage", data={"chat_id": STORAGE_CHAT_ID, "message_id": message_id})
            deleted_media += 1
        except Exception as exc:
            print(f"Admin media cleanup failed: {type(exc).__name__}")
    return {"deleted": True, "media_deleted": deleted_media}


@app.delete("/api/v1/admin/challenges/{challenge_id}/submissions/{submission_id}", tags=["admin"])
async def admin_delete_submission(
    challenge_id: str,
    submission_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        submissions = await _load_submissions(challenge)
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not submission:
            raise HTTPException(status_code=404, detail="Submission not found.")
        media_message_ids = list(submission.get("storage_message_ids", []))
        remaining = [item for item in submissions if item.get("id") != submission_id]
        await _persist_submissions(challenge, remaining)
        if not remaining and challenge.get("status") in {"awaiting_review", "completed"}:
            challenge["status"] = "active"
        await write_app_state(state_message_id, state)
    deleted_media = 0
    for message_id in media_message_ids:
        try:
            await telegram_call("deleteMessage", data={"chat_id": STORAGE_CHAT_ID, "message_id": message_id})
            deleted_media += 1
        except Exception as exc:
            print(f"Admin media cleanup failed: {type(exc).__name__}")
    return {"deleted": True, "media_deleted": deleted_media}


@app.post("/api/v1/admin/points", tags=["admin"])
async def admin_adjust_points(
    payload: dict[str, Any] = Body(...),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    target = str(payload.get("user_id", ""))
    if target not in ALLOWED_USERS:
        raise HTTPException(status_code=400, detail="Choose one of the two invited accounts.")
    reason = str(payload.get("reason", "Admin adjustment")).strip() or "Admin adjustment"
    if len(reason) > 90:
        raise HTTPException(status_code=400, detail="Reason must be 90 characters or fewer.")
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        balances = state.setdefault("balances", {})
        if "balance" in payload:
            desired = int(payload["balance"])
            if desired < 0:
                raise HTTPException(status_code=400, detail="Balance cannot be negative.")
            delta = desired - int(balances.get(target, 0))
        else:
            delta = int(payload.get("delta", 0))
        if delta == 0:
            raise HTTPException(status_code=400, detail="Enter a non-zero adjustment or a different target balance.")
        if int(balances.get(target, 0)) + delta < 0:
            raise HTTPException(status_code=400, detail="Adjustment would make the balance negative.")
        _ledger(state, target, delta, f"Admin: {reason}")
        await write_app_state(state_message_id, state)
        balance = int(state.get("balances", {}).get(target, 0))
    return {"user_id": target, "balance": balance, "delta": delta}


@app.get("/api/v1/gallery/{challenge_id}/submissions/{submission_id}/media/{media_index}/thumbnail", tags=["gallery"])
async def get_gallery_media_thumbnail(
    challenge_id: str,
    submission_id: str,
    media_index: int,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> Response:
    await require_member(init_data)
    async with STATE_LOCK:
        _, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        submissions = await _load_submissions(challenge)
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not submission:
            raise HTTPException(status_code=404, detail="Submission not found.")
        media = _submission_media(submission)
        if media_index < 0 or media_index >= len(media):
            raise HTTPException(status_code=404, detail="Media not found.")
        item = media[media_index]
        thumbnail_file_id = item.get("thumbnail_file_id")
        thumbnail_mime_type = item.get(
            "thumbnail_mime_type",
            "image/webp" if item.get("thumbnail_size") else "image/jpeg",
        )
        if not thumbnail_file_id:
            raise HTTPException(status_code=404, detail="Thumbnail not available.")
    content = await _download_telegram_file(str(thumbnail_file_id))
    return Response(content=content, media_type=thumbnail_mime_type, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/v1/gallery/{challenge_id}/submissions/{submission_id}/media/{media_index}", tags=["gallery"])
async def get_gallery_media(
    challenge_id: str,
    submission_id: str,
    media_index: int,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> Response:
    await require_member(init_data)
    async with STATE_LOCK:
        _, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        submissions = await _load_submissions(challenge) if challenge else []
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not submission:
            raise HTTPException(status_code=404, detail="Submission not found.")
        media = _submission_media(submission)
        if media_index < 0 or media_index >= len(media):
            raise HTTPException(status_code=404, detail="Media not found.")
        item = media[media_index]
        if not item.get("file_id") and not item.get("chunks"):
            raise HTTPException(status_code=404, detail="Media not found.")
        media_type = item.get("media_type", "application/octet-stream")
    content = await _download_stored_record(item)
    content_type = item.get("mime_type") or {
        "photo": "image/jpeg", "video": "video/mp4", "voice": "audio/ogg",
        "audio": "audio/mpeg", "video_note": "video/mp4",
    }.get(media_type, "application/octet-stream")
    return Response(content=content, media_type=content_type, headers={"Cache-Control": "private, no-store"})


@app.post("/api/v1/gallery/{challenge_id}/submissions/{submission_id}/review", tags=["gallery"])
async def review_gallery_submission(
    challenge_id: str,
    submission_id: str,
    payload: dict[str, Any] = Body(...),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    actor = str(user["id"])
    action = str(payload.get("action", "")).lower()
    if action not in {"approve", "revise"}:
        raise HTTPException(status_code=400, detail="Choose approve or revise.")
    notification: tuple[str, str] | None = None
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        submissions = await _load_submissions(challenge) if challenge else []
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not challenge or not submission:
            raise HTTPException(status_code=404, detail="Challenge submission not found.")
        expected = str(challenge.get("reviewers", {}).get(submission.get("user_id"), challenge.get("reviewer_id", "")))
        if actor != expected:
            raise HTTPException(status_code=403, detail="Only the assigned reviewer can review this submission.")
        if submission.get("status") != "awaiting_review":
            raise HTTPException(status_code=409, detail="This submission is no longer awaiting review.")
        if action == "approve":
            submission["status"] = "approved"
            submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            _ledger(state, str(submission["user_id"]), int(challenge["reward"]), f"Completed {challenge['title']}")
            if challenge.get("kind") == "system" and len(challenge.get("targets", [])) == 2:
                approved = {s.get("user_id") for s in submissions if s.get("status") == "approved"}
                challenge["status"] = "completed" if all(t in approved for t in challenge["targets"]) else "active"
            else:
                challenge["status"] = "completed"
            message = f"Your submission for “{challenge['title']}” was approved. +{challenge['reward']} points."
        else:
            submission["status"] = "needs_revision"
            challenge["status"] = "active"
            message = f"A revision was requested for “{challenge['title']}”. Open OurWorld to submit an updated version."
        notification = (str(submission["user_id"]), message)
        await _persist_submissions(challenge, submissions)
        await write_app_state(state_message_id, state)
    if notification:
        await telegram_call("sendMessage", data={
            "chat_id": notification[0], "text": notification[1],
            "reply_markup": json.dumps(_webapp_button("Open gallery", WEBAPP_URL)) if WEBAPP_URL.startswith("https://") else None,
        })
    return {"ok": True, "status": action + "d" if action == "approve" else "needs_revision"}


@app.get("/api/v1/challenges/{challenge_id}", tags=["challenges"])
async def get_challenge_for_submission(
    challenge_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    user_id = str(user["id"])
    async with STATE_LOCK:
        _, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge or user_id not in challenge.get("targets", []):
            raise HTTPException(status_code=404, detail="Challenge not found for this account.")
        if challenge.get("status") in {"completed", "declined", "withdrawn"}:
            raise HTTPException(status_code=409, detail="This challenge is already closed.")
        submissions = await _load_submissions(challenge)
        if any(s.get("user_id") == user_id and s.get("status") == "awaiting_review" for s in submissions):
            raise HTTPException(status_code=409, detail="Your submission is already waiting for review.")
        return {key: challenge.get(key) for key in ("id", "title", "prompt", "reward", "level", "status")}


@app.post("/api/v1/challenges/{challenge_id}/submit", tags=["challenges"])
async def submit_challenge_media(
    challenge_id: str,
    files: list[UploadFile] = File(...),
    thumbnail_files: list[UploadFile] = File(default=[]),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    user_id = str(user["id"])
    if not STORAGE_CHAT_ID:
        raise HTTPException(status_code=503, detail="OurWorld Files is not configured.")
    if not files or len(files) > 10:
        raise HTTPException(status_code=400, detail="Select between 1 and 10 media files.")
    uploads: list[tuple[str, str, str, bytes]] = []
    total_size = 0
    for upload in files:
        content = await upload.read(MAX_UPLOAD_BYTES + 1)
        if not content or len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Each file must be between 1 byte and 50 MB.")
        total_size += len(content)
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="The combined upload must be 80 MB or less.")
        mime_type = upload.content_type or "application/octet-stream"
        if mime_type.startswith("image/"):
            media_type = "photo"
        elif mime_type.startswith("video/"):
            media_type = "video"
        elif mime_type.startswith("audio/"):
            media_type = "audio"
        else:
            media_type = "document"
        filename = (upload.filename or "challenge-upload").replace("/", "_")[:180]
        uploads.append((media_type, filename, mime_type, content))
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge or user_id not in challenge.get("targets", []):
            raise HTTPException(status_code=404, detail="Challenge not found for this account.")
        if challenge.get("status") in {"completed", "declined", "withdrawn"}:
            raise HTTPException(status_code=409, detail="This challenge is already closed.")
        existing_submissions = await _load_submissions(challenge)
        if any(s.get("user_id") == user_id and s.get("status") == "awaiting_review" for s in existing_submissions):
            raise HTTPException(status_code=409, detail="Your submission is already waiting for review.")
        stored_messages = []
        thumbnail_by_index: dict[int, bytes] = {}
        for thumbnail_upload in thumbnail_files:
            try:
                thumbnail_index = int((thumbnail_upload.filename or "").removeprefix("preview-").removesuffix(".webp"))
            except ValueError:
                continue
            if 0 <= thumbnail_index < len(uploads):
                preview_bytes = await thumbnail_upload.read(32 * 1024 + 1)
                if preview_bytes and len(preview_bytes) <= 32 * 1024:
                    thumbnail_by_index[thumbnail_index] = preview_bytes
        for index, (media_type, filename, mime_type, content) in enumerate(uploads):
            stored = await _store_upload_record(filename, mime_type, content, media_type,
                f"OurWorld challenge · {challenge['title']} · {user_id}")
            preview_bytes = thumbnail_by_index.get(index)
            if preview_bytes:
                try:
                    stored["thumbnail_file_id"] = await _store_thumbnail(preview_bytes,
                        f"OurWorld preview · {challenge['title']} · {user_id}")
                    stored["thumbnail_mime_type"] = "image/webp"
                    stored["thumbnail_size"] = len(preview_bytes)
                except Exception as exc:
                    # A preview failure must never turn a successful media upload into a failed submission.
                    print(f"Gallery thumbnail storage failed: {type(exc).__name__}")
            stored_messages.append(stored)
        submission_id = uuid4().hex[:8]
        submission = {
            "id": submission_id, "user_id": user_id,
            "storage_message_ids": [message_id for item in stored_messages for message_id in ([item["message_id"]] if item.get("message_id") else [part["message_id"] for part in item.get("chunks", [])])],
            "media": stored_messages,
            "status": "awaiting_review",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
        }
        existing_submissions.append(submission)
        new_previews = [{"id": uuid4().hex[:12], "user_id": user_id,
                         "submission_id": submission_id, "media_index": index,
                         "thumbnail_file_id": item["thumbnail_file_id"],
                         "thumbnail_mime_type": item.get("thumbnail_mime_type", "image/webp")}
            for index, item in enumerate(stored_messages) if item.get("thumbnail_file_id")]
        if new_previews:
            # Keep the complete preview index; the gallery displays every submission.
            challenge["gallery_previews"] = challenge.get("gallery_previews", []) + new_previews
        reviewer = str(challenge.get("reviewers", {}).get(user_id, challenge.get("reviewer_id", "")))
        if reviewer == user_id:
            submission["status"] = "approved"
            submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            _ledger(state, user_id, int(challenge["reward"]), f"Completed {challenge['title']}")
            if challenge.get("kind") == "system" and len(challenge.get("targets", [])) == 2:
                accounted = set(challenge.get("declined", []))
                accounted.update(s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved")
                challenge["status"] = "completed" if all(t in accounted for t in challenge["targets"]) else "active"
            else:
                challenge["status"] = "completed"
        else:
            challenge["status"] = "awaiting_review"
        await _persist_submissions(challenge, existing_submissions)
        await write_app_state(state_message_id, state)
    if reviewer and reviewer != user_id:
        try:
            await _notify_reviewer(challenge, submission, reviewer)
        except Exception as exc:
            print(f"Challenge reviewer notification failed: {type(exc).__name__}")
    return {
        "submitted": True,
        "status": submission["status"],
        "message": (
            f"Submission saved ({len(stored_messages)} files). Points awarded."
            if submission["status"] == "approved"
            else f"Submission sent to your partner for review ({len(stored_messages)} files)."
        ),
    }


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
        raise HTTPException(status_code=413, detail="Files must be between 1 byte and 50 MB.")
    filename = (file.filename or "upload.bin").replace("/", "_")[:180]
    mime_type = file.content_type or "application/octet-stream"
    stored = await _store_upload_record(filename, mime_type, content, "document", f"OurWorld file · {filename}")
    async with STATE_LOCK:
        message_id, state = await read_app_state()
        records = state.get("files", [])
        record = {
            "id": str(uuid4()), "name": filename, "size": len(content),
            "mime_type": mime_type, "file_id": stored.get("file_id"),
            "chunks": stored.get("chunks"), "storage_message_id": stored.get("message_id"),
            "uploaded_by": str(user["id"]), "created_at": datetime.now(timezone.utc).isoformat(),
            "deleted": False,
        }
        records.append(record)
        state["files"] = records
        await write_app_state(message_id, state)
    return {key: value for key, value in record.items() if key not in {"file_id", "chunks"}}


@app.get("/api/v1/files", tags=["files"])
async def list_files(init_data: str = Header(default="", alias="X-Telegram-Init-Data")) -> dict[str, Any]:
    await require_member(init_data)
    async with STATE_LOCK:
        _, records = await read_file_index()
        visible_records = [item for item in records if not item.get("deleted")]
    return {"files": [{key: value for key, value in item.items() if key not in {"file_id", "chunks"}}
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
    if not record or (not record.get("file_id") and not record.get("chunks")):
        raise HTTPException(status_code=404, detail="File not found.")
    content = await _download_stored_record(record)
    return Response(
        content=content,
        media_type=record.get("mime_type") or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{record["name"]}"'},
    )
async def backfill_gallery_previews(
    payload: dict[str, Any] = Body(default={}),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    """Generate missing previews for historical submissions in small resumable batches."""
    user = await require_member(init_data)
    require_admin(user)
    try:
        offset = max(0, int(payload.get("offset", 0)))
        limit = min(10, max(1, int(payload.get("limit", 5))))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Offset and limit must be integers.")

    processed = generated = reused = skipped = 0
    cursor = 0
    next_offset = offset
    has_more = False
    changed_state = False
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        for challenge in state.get("challenges", []):
            submissions = await _load_submissions(challenge)
            challenge_changed = False
            previews = challenge.setdefault("gallery_previews", [])
            for submission in submissions:
                submission_id = str(submission.get("id", ""))
                for media_index, media in enumerate(_submission_media(submission)):
                    if not media.get("file_id") and not media.get("chunks"):
                        continue
                    if cursor < offset:
                        cursor += 1
                        continue
                    if processed >= limit:
                        has_more = True
                        next_offset = cursor
                        break
                    processed += 1
                    cursor += 1
                    next_offset = cursor
                    media_changed = False
                    thumbnail_id = str(media.get("thumbnail_file_id", ""))
                    # Retry historical records that only have a generic fallback tile.
                    if thumbnail_id and not media.get("thumbnail_fallback"):
                        reused += 1
                    else:
                        if thumbnail_id and media.get("thumbnail_fallback"):
                            media.pop("thumbnail_file_id", None)
                            media.pop("thumbnail_mime_type", None)
                            media.pop("thumbnail_size", None)
                            thumbnail_id = ""
                        try:
                            original = await _download_stored_record(media)
                            preview_bytes = await asyncio.to_thread(
                                _create_gallery_thumbnail, original,
                                str(media.get("media_type", "document")),
                                str(media.get("mime_type", "application/octet-stream")),
                            )
                        except Exception as exc:
                            print(f"Historical preview source unavailable: {type(exc).__name__}")
                            preview_bytes = None
                        if not preview_bytes:
                            # Preserve a gallery tile for animated stickers, unsupported
                            # formats, and Telegram files that are no longer downloadable.
                            preview_bytes = await asyncio.to_thread(
                                _fallback_gallery_thumbnail,
                                str(media.get("media_type", "document")),
                                str(media.get("mime_type", "application/octet-stream")),
                                str(media.get("filename", "")),
                            )
                            media["thumbnail_fallback"] = True
                        else:
                            media["thumbnail_fallback"] = False
                        thumbnail_id = await _store_thumbnail(
                            preview_bytes,
                            f"OurWorld historical preview · {challenge.get('title', '')} · {submission.get('user_id', '')}",
                        )
                        media["thumbnail_file_id"] = thumbnail_id
                        media["thumbnail_mime_type"] = "image/jpeg"
                        media["thumbnail_size"] = len(preview_bytes)
                        generated += 1
                        media_changed = True
                    if thumbnail_id:
                        exists = any(
                            (item.get("submission_id") == submission_id
                             and int(item.get("media_index", -1)) == media_index)
                            or item.get("thumbnail_file_id") == thumbnail_id
                            for item in previews
                        )
                        preview_mime = media.get(
                            "thumbnail_mime_type",
                            "image/webp" if media.get("thumbnail_size") else "image/jpeg",
                        )
                        if exists:
                            for existing_preview in previews:
                                if ((existing_preview.get("submission_id") == submission_id
                                     and int(existing_preview.get("media_index", -1)) == media_index)
                                    or existing_preview.get("thumbnail_file_id") == thumbnail_id):
                                    # The frontend caches preview object URLs by preview ID.
                                    # Rotate the ID when the underlying Telegram file changes so
                                    # clients fetch the regenerated thumbnail instead of reusing
                                    # a stale placeholder URL.
                                    if existing_preview.get("thumbnail_file_id") != thumbnail_id:
                                        existing_preview["id"] = uuid4().hex[:12]
                                    existing_preview["thumbnail_file_id"] = thumbnail_id
                                    existing_preview["thumbnail_mime_type"] = preview_mime
                                    break
                        else:
                            previews.append({
                                "id": uuid4().hex[:12],
                                "user_id": str(submission.get("user_id", "")),
                                "submission_id": submission_id,
                                "media_index": media_index,
                                "thumbnail_file_id": thumbnail_id,
                                "thumbnail_mime_type": preview_mime,
                            })
                        media_changed = True
                    challenge_changed = challenge_changed or media_changed
                if has_more:
                    break
            if challenge_changed:
                await _persist_submissions(challenge, submissions)
                changed_state = True
            if has_more:
                break
        if changed_state:
            await write_app_state(state_message_id, state)
    return {
        "processed": processed,
        "generated": generated,
        "reused": reused,
        "skipped": skipped,
        "next_offset": next_offset,
        "has_more": has_more,
    }

@app.get("/api/v1/admin/dashboard", tags=["admin"])
async def admin_dashboard(
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    async with STATE_LOCK:
        _, state = await read_app_state()
        return {
            "members": [
                {"user_id": member, "balance": int(state.get("balances", {}).get(member, 0))}
                for member in member_ids()
            ],
            "challenges": [
                {**challenge, "submissions": await _load_submissions(challenge)}
                for challenge in state.get("challenges", [])
            ],
            "ledger": state.get("ledger", [])[-30:],
        }


@app.delete("/api/v1/admin/challenges/{challenge_id}", tags=["admin"])
async def admin_delete_challenge(
    challenge_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        media_message_ids = [
            message_id
            for submission in await _load_submissions(challenge)
            for message_id in submission.get("storage_message_ids", [])
        ]
        state["challenges"] = [item for item in state.get("challenges", []) if item.get("id") != challenge_id]
        await write_app_state(state_message_id, state)
    deleted_media = 0
    for message_id in media_message_ids:
        try:
            await telegram_call("deleteMessage", data={"chat_id": STORAGE_CHAT_ID, "message_id": message_id})
            deleted_media += 1
        except Exception as exc:
            print(f"Admin media cleanup failed: {type(exc).__name__}")
    return {"deleted": True, "media_deleted": deleted_media}


@app.delete("/api/v1/admin/challenges/{challenge_id}/submissions/{submission_id}", tags=["admin"])
async def admin_delete_submission(
    challenge_id: str,
    submission_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        submissions = await _load_submissions(challenge)
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not submission:
            raise HTTPException(status_code=404, detail="Submission not found.")
        media_message_ids = list(submission.get("storage_message_ids", []))
        remaining = [item for item in submissions if item.get("id") != submission_id]
        await _persist_submissions(challenge, remaining)
        if not remaining and challenge.get("status") in {"awaiting_review", "completed"}:
            challenge["status"] = "active"
        await write_app_state(state_message_id, state)
    deleted_media = 0
    for message_id in media_message_ids:
        try:
            await telegram_call("deleteMessage", data={"chat_id": STORAGE_CHAT_ID, "message_id": message_id})
            deleted_media += 1
        except Exception as exc:
            print(f"Admin media cleanup failed: {type(exc).__name__}")
    return {"deleted": True, "media_deleted": deleted_media}


@app.post("/api/v1/admin/points", tags=["admin"])
async def admin_adjust_points(
    payload: dict[str, Any] = Body(...),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    require_admin(user)
    target = str(payload.get("user_id", ""))
    if target not in ALLOWED_USERS:
        raise HTTPException(status_code=400, detail="Choose one of the two invited accounts.")
    reason = str(payload.get("reason", "Admin adjustment")).strip() or "Admin adjustment"
    if len(reason) > 90:
        raise HTTPException(status_code=400, detail="Reason must be 90 characters or fewer.")
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        balances = state.setdefault("balances", {})
        if "balance" in payload:
            desired = int(payload["balance"])
            if desired < 0:
                raise HTTPException(status_code=400, detail="Balance cannot be negative.")
            delta = desired - int(balances.get(target, 0))
        else:
            delta = int(payload.get("delta", 0))
        if delta == 0:
            raise HTTPException(status_code=400, detail="Enter a non-zero adjustment or a different target balance.")
        if int(balances.get(target, 0)) + delta < 0:
            raise HTTPException(status_code=400, detail="Adjustment would make the balance negative.")
        _ledger(state, target, delta, f"Admin: {reason}")
        await write_app_state(state_message_id, state)
        balance = int(state.get("balances", {}).get(target, 0))
    return {"user_id": target, "balance": balance, "delta": delta}


@app.get("/api/v1/gallery/{challenge_id}/submissions/{submission_id}/media/{media_index}/thumbnail", tags=["gallery"])
async def get_gallery_media_thumbnail(
    challenge_id: str,
    submission_id: str,
    media_index: int,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> Response:
    await require_member(init_data)
    async with STATE_LOCK:
        _, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        submissions = await _load_submissions(challenge)
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not submission:
            raise HTTPException(status_code=404, detail="Submission not found.")
        media = _submission_media(submission)
        if media_index < 0 or media_index >= len(media):
            raise HTTPException(status_code=404, detail="Media not found.")
        item = media[media_index]
        thumbnail_file_id = item.get("thumbnail_file_id")
        thumbnail_mime_type = item.get(
            "thumbnail_mime_type",
            "image/webp" if item.get("thumbnail_size") else "image/jpeg",
        )
        if not thumbnail_file_id:
            raise HTTPException(status_code=404, detail="Thumbnail not available.")
    content = await _download_telegram_file(str(thumbnail_file_id))
    return Response(content=content, media_type=thumbnail_mime_type, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/v1/gallery/{challenge_id}/submissions/{submission_id}/media/{media_index}", tags=["gallery"])
async def get_gallery_media(
    challenge_id: str,
    submission_id: str,
    media_index: int,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> Response:
    await require_member(init_data)
    async with STATE_LOCK:
        _, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge:
            raise HTTPException(status_code=404, detail="Challenge not found.")
        submissions = await _load_submissions(challenge) if challenge else []
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not submission:
            raise HTTPException(status_code=404, detail="Submission not found.")
        media = _submission_media(submission)
        if media_index < 0 or media_index >= len(media):
            raise HTTPException(status_code=404, detail="Media not found.")
        item = media[media_index]
        if not item.get("file_id") and not item.get("chunks"):
            raise HTTPException(status_code=404, detail="Media not found.")
        media_type = item.get("media_type", "application/octet-stream")
    content = await _download_stored_record(item)
    content_type = item.get("mime_type") or {
        "photo": "image/jpeg", "video": "video/mp4", "voice": "audio/ogg",
        "audio": "audio/mpeg", "video_note": "video/mp4",
    }.get(media_type, "application/octet-stream")
    return Response(content=content, media_type=content_type, headers={"Cache-Control": "private, no-store"})


@app.post("/api/v1/gallery/{challenge_id}/submissions/{submission_id}/review", tags=["gallery"])
async def review_gallery_submission(
    challenge_id: str,
    submission_id: str,
    payload: dict[str, Any] = Body(...),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    actor = str(user["id"])
    action = str(payload.get("action", "")).lower()
    if action not in {"approve", "revise"}:
        raise HTTPException(status_code=400, detail="Choose approve or revise.")
    notification: tuple[str, str] | None = None
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        submissions = await _load_submissions(challenge) if challenge else []
        submission = next((item for item in submissions if item.get("id") == submission_id), None)
        if not challenge or not submission:
            raise HTTPException(status_code=404, detail="Challenge submission not found.")
        expected = str(challenge.get("reviewers", {}).get(submission.get("user_id"), challenge.get("reviewer_id", "")))
        if actor != expected:
            raise HTTPException(status_code=403, detail="Only the assigned reviewer can review this submission.")
        if submission.get("status") != "awaiting_review":
            raise HTTPException(status_code=409, detail="This submission is no longer awaiting review.")
        if action == "approve":
            submission["status"] = "approved"
            submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            _ledger(state, str(submission["user_id"]), int(challenge["reward"]), f"Completed {challenge['title']}")
            if challenge.get("kind") == "system" and len(challenge.get("targets", [])) == 2:
                approved = {s.get("user_id") for s in submissions if s.get("status") == "approved"}
                challenge["status"] = "completed" if all(t in approved for t in challenge["targets"]) else "active"
            else:
                challenge["status"] = "completed"
            message = f"Your submission for “{challenge['title']}” was approved. +{challenge['reward']} points."
        else:
            submission["status"] = "needs_revision"
            challenge["status"] = "active"
            message = f"A revision was requested for “{challenge['title']}”. Open OurWorld to submit an updated version."
        notification = (str(submission["user_id"]), message)
        await _persist_submissions(challenge, submissions)
        await write_app_state(state_message_id, state)
    if notification:
        await telegram_call("sendMessage", data={
            "chat_id": notification[0], "text": notification[1],
            "reply_markup": json.dumps(_webapp_button("Open gallery", WEBAPP_URL)) if WEBAPP_URL.startswith("https://") else None,
        })
    return {"ok": True, "status": action + "d" if action == "approve" else "needs_revision"}


@app.get("/api/v1/challenges/{challenge_id}", tags=["challenges"])
async def get_challenge_for_submission(
    challenge_id: str,
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    user_id = str(user["id"])
    async with STATE_LOCK:
        _, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge or user_id not in challenge.get("targets", []):
            raise HTTPException(status_code=404, detail="Challenge not found for this account.")
        if challenge.get("status") in {"completed", "declined", "withdrawn"}:
            raise HTTPException(status_code=409, detail="This challenge is already closed.")
        submissions = await _load_submissions(challenge)
        if any(s.get("user_id") == user_id and s.get("status") == "awaiting_review" for s in submissions):
            raise HTTPException(status_code=409, detail="Your submission is already waiting for review.")
        return {key: challenge.get(key) for key in ("id", "title", "prompt", "reward", "level", "status")}


@app.post("/api/v1/challenges/{challenge_id}/submit", tags=["challenges"])
async def submit_challenge_media(
    challenge_id: str,
    files: list[UploadFile] = File(...),
    thumbnail_files: list[UploadFile] = File(default=[]),
    init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
) -> dict[str, Any]:
    user = await require_member(init_data)
    user_id = str(user["id"])
    if not STORAGE_CHAT_ID:
        raise HTTPException(status_code=503, detail="OurWorld Files is not configured.")
    if not files or len(files) > 10:
        raise HTTPException(status_code=400, detail="Select between 1 and 10 media files.")
    uploads: list[tuple[str, str, str, bytes]] = []
    total_size = 0
    for upload in files:
        content = await upload.read(MAX_UPLOAD_BYTES + 1)
        if not content or len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Each file must be between 1 byte and 50 MB.")
        total_size += len(content)
        if total_size > MAX_TOTAL_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="The combined upload must be 80 MB or less.")
        mime_type = upload.content_type or "application/octet-stream"
        if mime_type.startswith("image/"):
            media_type = "photo"
        elif mime_type.startswith("video/"):
            media_type = "video"
        elif mime_type.startswith("audio/"):
            media_type = "audio"
        else:
            media_type = "document"
        filename = (upload.filename or "challenge-upload").replace("/", "_")[:180]
        uploads.append((media_type, filename, mime_type, content))
    async with STATE_LOCK:
        state_message_id, state = await read_app_state()
        challenge = next((item for item in state.get("challenges", []) if item.get("id") == challenge_id), None)
        if not challenge or user_id not in challenge.get("targets", []):
            raise HTTPException(status_code=404, detail="Challenge not found for this account.")
        if challenge.get("status") in {"completed", "declined", "withdrawn"}:
            raise HTTPException(status_code=409, detail="This challenge is already closed.")
        existing_submissions = await _load_submissions(challenge)
        if any(s.get("user_id") == user_id and s.get("status") == "awaiting_review" for s in existing_submissions):
            raise HTTPException(status_code=409, detail="Your submission is already waiting for review.")
        stored_messages = []
        thumbnail_by_index: dict[int, bytes] = {}
        for thumbnail_upload in thumbnail_files:
            try:
                thumbnail_index = int((thumbnail_upload.filename or "").removeprefix("preview-").removesuffix(".webp"))
            except ValueError:
                continue
            if 0 <= thumbnail_index < len(uploads):
                preview_bytes = await thumbnail_upload.read(32 * 1024 + 1)
                if preview_bytes and len(preview_bytes) <= 32 * 1024:
                    thumbnail_by_index[thumbnail_index] = preview_bytes
        for index, (media_type, filename, mime_type, content) in enumerate(uploads):
            stored = await _store_upload_record(filename, mime_type, content, media_type,
                f"OurWorld challenge · {challenge['title']} · {user_id}")
            preview_bytes = thumbnail_by_index.get(index)
            if preview_bytes:
                try:
                    stored["thumbnail_file_id"] = await _store_thumbnail(preview_bytes,
                        f"OurWorld preview · {challenge['title']} · {user_id}")
                    stored["thumbnail_mime_type"] = "image/webp"
                    stored["thumbnail_size"] = len(preview_bytes)
                except Exception as exc:
                    # A preview failure must never turn a successful media upload into a failed submission.
                    print(f"Gallery thumbnail storage failed: {type(exc).__name__}")
            stored_messages.append(stored)
        submission_id = uuid4().hex[:8]
        submission = {
            "id": submission_id, "user_id": user_id,
            "storage_message_ids": [message_id for item in stored_messages for message_id in ([item["message_id"]] if item.get("message_id") else [part["message_id"] for part in item.get("chunks", [])])],
            "media": stored_messages,
            "status": "awaiting_review",
            "submitted_at": datetime.now(timezone.utc).isoformat(),
        }
        existing_submissions.append(submission)
        new_previews = [{"id": uuid4().hex[:12], "user_id": user_id,
                         "submission_id": submission_id, "media_index": index,
                         "thumbnail_file_id": item["thumbnail_file_id"],
                         "thumbnail_mime_type": item.get("thumbnail_mime_type", "image/webp")}
            for index, item in enumerate(stored_messages) if item.get("thumbnail_file_id")]
        if new_previews:
            # Keep the complete preview index; the gallery displays every submission.
            challenge["gallery_previews"] = challenge.get("gallery_previews", []) + new_previews
        reviewer = str(challenge.get("reviewers", {}).get(user_id, challenge.get("reviewer_id", "")))
        if reviewer == user_id:
            submission["status"] = "approved"
            submission["reviewed_at"] = datetime.now(timezone.utc).isoformat()
            _ledger(state, user_id, int(challenge["reward"]), f"Completed {challenge['title']}")
            if challenge.get("kind") == "system" and len(challenge.get("targets", [])) == 2:
                accounted = set(challenge.get("declined", []))
                accounted.update(s.get("user_id") for s in challenge.get("submissions", []) if s.get("status") == "approved")
                challenge["status"] = "completed" if all(t in accounted for t in challenge["targets"]) else "active"
            else:
                challenge["status"] = "completed"
        else:
            challenge["status"] = "awaiting_review"
        await _persist_submissions(challenge, existing_submissions)
        await write_app_state(state_message_id, state)
    if reviewer and reviewer != user_id:
        try:
            await _notify_reviewer(challenge, submission, reviewer)
        except Exception as exc:
            print(f"Challenge reviewer notification failed: {type(exc).__name__}")
    return {
        "submitted": True,
        "status": submission["status"],
        "message": (
            f"Submission saved ({len(stored_messages)} files). Points awarded."
            if submission["status"] == "approved"
            else f"Submission sent to your partner for review ({len(stored_messages)} files)."
        ),
    }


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
        raise HTTPException(status_code=413, detail="Files must be between 1 byte and 50 MB.")
    filename = (file.filename or "upload.bin").replace("/", "_")[:180]
    mime_type = file.content_type or "application/octet-stream"
    stored = await _store_upload_record(filename, mime_type, content, "document", f"OurWorld file · {filename}")
    async with STATE_LOCK:
        message_id, state = await read_app_state()
        records = state.get("files", [])
        record = {
            "id": str(uuid4()), "name": filename, "size": len(content),
            "mime_type": mime_type, "file_id": stored.get("file_id"),
            "chunks": stored.get("chunks"), "storage_message_id": stored.get("message_id"),
            "uploaded_by": str(user["id"]), "created_at": datetime.now(timezone.utc).isoformat(),
            "deleted": False,
        }
        records.append(record)
        state["files"] = records
        await write_app_state(message_id, state)
    return {key: value for key, value in record.items() if key not in {"file_id", "chunks"}}


@app.get("/api/v1/files", tags=["files"])
async def list_files(init_data: str = Header(default="", alias="X-Telegram-Init-Data")) -> dict[str, Any]:
    await require_member(init_data)
    async with STATE_LOCK:
        _, records = await read_file_index()
        visible_records = [item for item in records if not item.get("deleted")]
    return {"files": [{key: value for key, value in item.items() if key not in {"file_id", "chunks"}}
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
    if not record or (not record.get("file_id") and not record.get("chunks")):
        raise HTTPException(status_code=404, detail="File not found.")
    content = await _download_stored_record(record)
    return Response(
        content=content,
        media_type=record.get("mime_type") or "application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{record["name"]}"'},
    )