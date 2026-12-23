import asyncio
import json

import pytest

from app import main


def test_ledger_tracks_spend_and_refund():
    # The creator debit and refund are separate, auditable ledger entries.
    state = {"balances": {"101": 200}, "ledger": []}
    main._ledger(state, "101", -150, "Created challenge")
    main._ledger(state, "101", 150, "Refund")
    assert state["balances"]["101"] == 200
    assert [item["delta"] for item in state["ledger"]] == [-150, 150]


def test_prune_challenges_never_discards_history():
    state = {"challenges": [
        {"id": "old", "status": "completed"},
        *({"id": str(i), "status": "active"} for i in range(20)),
    ]}
    main._prune_challenges(state)
    assert len(state["challenges"]) == 21
    assert state["challenges"][0]["id"] == "old"


@pytest.mark.parametrize(
    ("key", "expected"),
    [("photo", "photo"), ("video", "video"), ("voice", "voice"),
     ("audio", "audio"), ("video_note", "video_note"), ("document", "document")],
)
def test_media_type_detection(key, expected):
    value = [{"file_id": "x"}] if key == "photo" else {"file_id": "x"}
    media, kind = asyncio.run(main._media_from_message({key: value}))
    assert media["file_id"] == "x"
    assert kind == expected


def test_telegram_review_callback_directs_reviewer_to_miniapp(monkeypatch):
    state = {
        "schema": 2, "files": [], "balances": {}, "ledger": [], "selected": {}, "drafts": {},
        "challenges": [{
            "id": "challenge1", "kind": "system", "title": "Test", "reward": 40,
            "targets": ["101", "202"], "creator_id": "system",
            "reviewers": {"101": "202", "202": "101"},
            "submissions": [{"id": "submit01", "user_id": "101", "status": "awaiting_review"}],
            "status": "awaiting_review", "declined": [],
        }],
    }
    calls = []
    async def read_state():
        return 1, state
    async def write_state(message_id, new_state):
        return None
    async def telegram_call(method, *, data=None, **kwargs):
        calls.append((method, data))
        return {}
    monkeypatch.setattr(main, "read_app_state", read_state)
    monkeypatch.setattr(main, "write_app_state", write_state)
    monkeypatch.setattr(main, "telegram_call", telegram_call)

    asyncio.run(main._handle_callback({
        "id": "cb1", "from": {"id": 202},
        "data": "ow:approve:challenge1:submit01",
    }))

    assert state["challenges"][0]["submissions"][0]["status"] == "awaiting_review"
    assert any(method == "answerCallbackQuery" and "Mini App" in data["text"] for method, data in calls)


def test_custom_challenge_flow_charges_150_percent(monkeypatch):
    state = {
        "schema": 2, "files": [], "balances": {"101": 200, "202": 0},
        "ledger": [], "selected": {}, "drafts": {}, "challenges": [],
    }
    sent = []
    created = []
    monkeypatch.setattr(main, "ALLOWED_USERS", {"101", "202"})

    async def read_state():
        return 1, state

    async def write_state(message_id, new_state):
        return None

    async def telegram_call(method, *, data=None, **kwargs):
        sent.append((method, data))
        return {}

    async def send_challenge(challenge):
        created.append(challenge)

    monkeypatch.setattr(main, "read_app_state", read_state)
    monkeypatch.setattr(main, "write_app_state", write_state)
    monkeypatch.setattr(main, "telegram_call", telegram_call)
    monkeypatch.setattr(main, "_send_challenge", send_challenge)

    async def run():
        await main._handle_text_message({}, "101", 101, "/create")
        await main._handle_text_message({}, "101", 101, "A custom dare")
        await main._handle_text_message({}, "101", 101, "Send a private voice note within our agreed boundaries.")
        await main._handle_text_message({}, "101", 101, "100")
        await main._handle_text_message({}, "101", 101, "YES")

    asyncio.run(run())

    assert state["balances"]["101"] == 50
    assert state["ledger"][0]["delta"] == -150
    assert created[0]["targets"] == ["202"]
    assert created[0]["reward"] == 100
    assert created[0]["reviewer_id"] == "101"
    assert not state["drafts"]


def test_challenge_index_cache_avoids_repeated_telegram_reads(monkeypatch):
    main._CHALLENGE_CACHE = None
    monkeypatch.setattr(main, "STATE_CHAT_ID", "-100123")
    calls = []

    async def telegram_call(method, *, data=None, **kwargs):
        calls.append(method)
        return {"pinned_message": {"text": json.dumps({
            "_collections": {"challenges": {"file_id": "challenge-manifest"}},
        })}}

    async def load_collection(name, pointer):
        assert name == "challenges"
        assert pointer["file_id"] == "challenge-manifest"
        return [{"id": "challenge1", "title": "Cached challenge"}]

    monkeypatch.setattr(main, "telegram_call", telegram_call)
    monkeypatch.setattr(main, "_load_collection_snapshot", load_collection)

    async def run():
        first = await main.read_challenge_index()
        first[0]["title"] = "mutated response"
        second = await main.read_challenge_index()
        return second

    result = asyncio.run(run())
    assert result[0]["title"] == "Cached challenge"
    assert calls == ["getChat"]
    main._CHALLENGE_CACHE = None


def test_gallery_index_returns_metadata_without_loading_archives(monkeypatch):
    state = {"challenges": [
        {"id": "challenge1", "title": "Test", "targets": ["101"], "submission_count": 3,
         "submission_manifest_file_id": "archive-not-read"},
    ]}

    async def read_state():
        return 1, state

    async def fail_if_archive_is_read(_challenge):
        raise AssertionError("Gallery index must not load submission archives.")

    async def run():
        return await main.get_gallery("signed-init-data")

    monkeypatch.setattr(main, "require_member", lambda _data: asyncio.sleep(0, result={"id": 101}))
    monkeypatch.setattr(main, "read_challenge_index", lambda: asyncio.sleep(0, result=state["challenges"]))
    monkeypatch.setattr(main, "_load_submissions", fail_if_archive_is_read)

    payload = asyncio.run(run())
    assert payload["gallery"][0]["submission_count"] == 3
    assert payload["gallery"][0]["submissions"] == []


def test_gallery_challenge_loads_only_requested_archive(monkeypatch):
    state = {"challenges": [
        {"id": "wanted", "title": "Wanted", "targets": ["101"], "submission_count": 1},
        {"id": "not-wanted", "title": "Other", "targets": ["101"], "submission_manifest_file_id": "untouched"},
    ]}
    requested = []

    async def read_state():
        return 1, state

    async def load_submissions(challenge):
        requested.append(challenge["id"])
        return [{
            "id": "submission1", "user_id": "101", "status": "approved",
            "media": [{"file_id": "media1", "media_type": "photo", "thumbnail_file_id": "thumb1"}],
        }]

    async def run():
        return await main.get_gallery_challenge("wanted", "signed-init-data")

    monkeypatch.setattr(main, "require_member", lambda _data: asyncio.sleep(0, result={"id": 101}))
    monkeypatch.setattr(main, "read_challenge_index", lambda: asyncio.sleep(0, result=state["challenges"]))
    monkeypatch.setattr(main, "_load_submissions", load_submissions)

    payload = asyncio.run(run())
    assert requested == ["wanted"]
    assert payload["submissions"][0]["media"][0]["has_thumbnail"] is True


def test_challenge_list_does_not_load_submission_archives(monkeypatch):
    state = {"challenges": [
        {
            "id": "challenge1", "kind": "system", "title": "Test", "prompt": "Do it",
            "reward": 20, "status": "active", "targets": ["101", "202"],
            "submission_count": 4, "pending_user_ids": ["202"],
            "submission_manifest_file_id": "archive-must-not-be-read",
        },
        {"id": "private", "title": "Other", "targets": ["202"], "submissions": []},
    ]}

    async def read_state():
        return 1, state

    async def fail_if_archive_is_read(_challenge):
        raise AssertionError("Challenge list must not read submission archives.")

    async def run():
        return await main.list_challenges("signed-init-data")

    monkeypatch.setattr(main, "require_member", lambda _data: asyncio.sleep(0, result={"id": 101}))
    monkeypatch.setattr(main, "read_challenge_index", lambda: asyncio.sleep(0, result=state["challenges"]))
    monkeypatch.setattr(main, "_load_submissions", fail_if_archive_is_read)

    payload = asyncio.run(run())
    assert len(payload["challenges"]) == 1
    assert payload["challenges"][0]["submission_count"] == 4
    assert payload["challenges"][0]["own_pending"] is False


def test_submission_history_command_opens_private_miniapp_gallery(monkeypatch):
    sent = []
    async def telegram_call(method, *, data=None, **kwargs):
        sent.append(data)
        return {}
    monkeypatch.setattr(main, "WEBAPP_URL", "https://ourworld-web.onrender.com")
    monkeypatch.setattr(main, "telegram_call", telegram_call)

    asyncio.run(main._handle_text_message({}, "101", 101, "/submissions"))

    assert "OurWorld Mini App" in sent[0]["text"]
    assert "web_app" in sent[0]["reply_markup"]


def test_member_ids_returns_stable_invited_members(monkeypatch):
    monkeypatch.setattr(main, "ALLOWED_USERS", {"202", "101"})
    assert main.member_ids() == ["101", "202"]
    assert main._other_member("101") == "202"


def test_retired_random_system_challenge_command_explains_retirement(monkeypatch):
    sent = []
    async def telegram_call(method, *, data=None, **kwargs):
        sent.append(data)
        return {}
    monkeypatch.setattr(main, "telegram_call", telegram_call)

    asyncio.run(main._handle_text_message({}, "101", 101, "/systemchallenge"))

    assert "retired" in sent[0]["text"].lower()


def test_personal_random_system_challenge_command_is_retired(monkeypatch):
    sent = []
    async def telegram_call(method, *, data=None, **kwargs):
        sent.append(data)
        return {}
    monkeypatch.setattr(main, "telegram_call", telegram_call)

    asyncio.run(main._handle_text_message({}, "101", 101, "/systemchallenge me"))

    assert "retired" in sent[0]["text"].lower()


def test_system_challenge_deck_is_actionable_and_home_accessible():
    assert len(main.CHALLENGE_DECK) == 24
    for challenge in main.CHALLENGE_DECK:
        prompt = challenge["prompt"]
        assert "Completion:" in prompt
        assert any(place in prompt for place in ("AT HOME", "NEAR HOME", "HOME + NEAR HOME"))
        assert "venue" not in prompt.lower()


def test_private_media_challenges_specify_concrete_photo_or_video_tasks():
    media = [item for item in main.CHALLENGE_DECK if item["category"] == "private_media"]
    assert len(media) >= 15
    assert any("3 photos" in item["prompt"].lower() for item in media)
    assert any("video" in item["prompt"].lower() and "second" in item["prompt"].lower() for item in media)
    assert all("AT HOME" in item["prompt"] and "Completion:" in item["prompt"] for item in media)


def test_large_uploads_split_into_downloadable_telegram_parts(monkeypatch):
    monkeypatch.setattr(main, "TELEGRAM_CHUNK_BYTES", 4)
    assert [len(part) for part in main._split_upload_content(b"abcdefghij")] == [4, 4, 2]


def test_stored_chunked_media_downloads_and_reassembles_in_order(monkeypatch):
    async def fake_download(file_id):
        return {"first": b"hello", "second": b" ", "third": b"world"}[file_id]

    monkeypatch.setattr(main, "_download_telegram_file", fake_download)
    result = asyncio.run(main._download_stored_record({
        "chunks": [
            {"file_id": "first"},
            {"file_id": "second"},
            {"file_id": "third"},
        ],
    }))
    assert result == b"hello world"


def test_photo_upload_retains_small_telegram_thumbnail(monkeypatch):
    async def fake_telegram_call(method, *, data=None, files=None, **kwargs):
        assert method == "sendPhoto"
        return {
            "message_id": 9,
            "photo": [
                {"file_id": "small-preview", "width": 160, "height": 120},
                {"file_id": "full-photo", "width": 1280, "height": 960},
            ],
        }

    monkeypatch.setattr(main, "telegram_call", fake_telegram_call)
    record = asyncio.run(main._store_upload_record(
        "photo.jpg", "image/jpeg", b"image-bytes", "photo", "test upload",
    ))
    assert record["file_id"] == "full-photo"
    assert record["thumbnail_file_id"] == "small-preview"


def test_large_upload_is_saved_as_telegram_document_chunks(monkeypatch):
    monkeypatch.setattr(main, "TELEGRAM_CHUNK_BYTES", 4)
    calls = []

    async def fake_telegram_call(method, *, data=None, files=None, **kwargs):
        calls.append((method, data, files))
        index = len(calls)
        return {"message_id": index, "document": {"file_id": "part-" + str(index)}}

    monkeypatch.setattr(main, "telegram_call", fake_telegram_call)
    result = asyncio.run(main._store_upload_record(
        "clip.mp4", "video/mp4", b"abcdefghij", "video", "test upload",
    ))

    assert [call[0] for call in calls] == ["sendDocument", "sendDocument", "sendDocument"]
    assert [part["file_id"] for part in result["chunks"]] == ["part-1", "part-2", "part-3"]
    assert result["size"] == 10



def test_legacy_submissions_are_read_without_truncation(monkeypatch):
    legacy = [
        {"id": f"old{i}", "user_id": "101", "status": "approved", "media": [{"file_id": f"media{i}"}]}
        for i in range(7)
    ]
    challenge = {"id": "challenge1", "submissions": legacy}

    async def run():
        return await main._load_submissions(challenge)

    assert asyncio.run(run()) == legacy
    assert challenge["submissions"] == legacy


def test_submission_manifest_round_trip_preserves_all_history(monkeypatch):
    records = [
        {"id": f"submission{i}", "user_id": "101", "status": "approved", "media": [{"file_id": f"file{i}"}]}
        for i in range(12)
    ]
    sent = []

    async def fake_telegram_call(method, *, data=None, files=None, **kwargs):
        sent.append((method, data, files))
        return {"document": {"file_id": "manifest-new"}}

    async def fake_download(file_id):
        assert file_id == "manifest-new"
        return sent[0][2]["document"][1]

    monkeypatch.setattr(main, "telegram_call", fake_telegram_call)
    monkeypatch.setattr(main, "_download_telegram_file", fake_download)

    async def run():
        challenge = {"id": "challenge1", "submissions": records[:4]}
        await main._persist_submissions(challenge, records)
        assert challenge["submissions"] == []
        assert challenge["submission_count"] == 12
        return await main._load_submissions(challenge)

    assert asyncio.run(run()) == records
    assert sent[0][0] == "sendDocument"



def test_collection_snapshot_round_trip_and_checksum(monkeypatch):
    monkeypatch.setattr(main, "STORAGE_CHAT_ID", "-100123")
    monkeypatch.setattr(main, "TELEGRAM_CHUNK_BYTES", 32)
    stored = {}
    calls = []

    async def fake_telegram_call(method, *, data=None, files=None, **kwargs):
        calls.append(method)
        if method == "sendDocument":
            file_id = f"file-{len(stored) + 1}"
            stored[file_id] = files["document"][1]
            return {"document": {"file_id": file_id}}
        return {}

    async def fake_download(file_id):
        return stored[file_id]

    monkeypatch.setattr(main, "telegram_call", fake_telegram_call)
    monkeypatch.setattr(main, "_download_telegram_file", fake_download)
    records = [{"id": str(i), "name": "file-" + ("x" * 30), "deleted": False} for i in range(8)]

    async def run():
        pointer = await main._store_collection_snapshot("files", records)
        return pointer, await main._load_collection_snapshot("files", pointer)

    pointer, loaded = asyncio.run(run())
    assert loaded == records
    assert pointer["count"] == 8
    assert len(stored) > 2  # data chunks plus a manifest
    assert calls.count("sendDocument") == len(stored)


def test_write_state_keeps_large_collections_out_of_pinned_json(monkeypatch):
    monkeypatch.setattr(main, "STORAGE_CHAT_ID", "-100123")
    monkeypatch.setattr(main, "STATE_CHAT_ID", "-100456")
    monkeypatch.setattr(main, "TELEGRAM_CHUNK_BYTES", 128)
    stored = {}
    pinned = {}
    sequence = 0

    async def fake_telegram_call(method, *, data=None, files=None, **kwargs):
        nonlocal sequence
        if method == "sendDocument":
            sequence += 1
            file_id = f"file-{sequence}"
            stored[file_id] = files["document"][1]
            return {"document": {"file_id": file_id}}
        if method == "editMessageText":
            pinned["text"] = data["text"]
            return {}
        if method == "getChat":
            return {"pinned_message": {"message_id": 7, "text": pinned["text"]}}
        raise AssertionError(method)

    async def fake_download(file_id):
        return stored[file_id]

    monkeypatch.setattr(main, "telegram_call", fake_telegram_call)
    monkeypatch.setattr(main, "_download_telegram_file", fake_download)
    state = {
        "schema": 2,
        "files": [{"id": str(i), "name": "large-file-record-" + str(i)} for i in range(80)],
        "challenges": [{"id": "challenge-" + str(i), "status": "completed"} for i in range(12)],
        "ledger": [{"user_id": "101", "delta": 1, "reason": "test"} for _ in range(40)],
        "balances": {"101": 40}, "selected": {}, "drafts": {},
    }

    async def run():
        await main.write_app_state(7, state)
        compact = json.loads(pinned["text"])
        assert "files" not in compact and "challenges" not in compact and "ledger" not in compact
        assert set(compact["_collections"]) == {"files", "challenges", "ledger"}
        message_id, loaded = await main.read_app_state()
        return message_id, loaded

    message_id, loaded = asyncio.run(run())
    assert message_id == 7
    assert loaded["files"] == state["files"]
    assert loaded["challenges"] == state["challenges"]
    assert loaded["ledger"] == state["ledger"]
    assert len(pinned["text"]) < 3900

def test_backfill_gallery_previews_reuses_existing_telegram_thumbnails(monkeypatch):
    state = {"challenges": [{
        "id": "challenge1", "title": "Old challenge", "submissions": [{
            "id": "submission1", "user_id": "101", "status": "approved",
            "media": [
                {"file_id": "media1", "media_type": "photo", "thumbnail_file_id": "thumb1"},
                {"file_id": "media2", "media_type": "photo", "thumbnail_file_id": "thumb2"},
            ],
        }],
    }]}
    persisted = []
    monkeypatch.setattr(main, "require_member", lambda _data: asyncio.sleep(0, result={"id": 101}))
    monkeypatch.setattr(main, "require_admin", lambda _user: "101")

    async def read_state():
        return 7, state

    async def load_submissions(challenge):
        return challenge.get("submissions", [])

    async def persist_submissions(challenge, submissions):
        persisted.extend(submissions)
        challenge["submissions"] = submissions

    async def write_state(_message_id, _state):
        return None

    async def unexpected_download(_record):
        raise AssertionError("Existing Telegram thumbnails should be reused without downloading originals.")

    monkeypatch.setattr(main, "read_app_state", read_state)
    monkeypatch.setattr(main, "_load_submissions", load_submissions)
    monkeypatch.setattr(main, "_persist_submissions", persist_submissions)
    monkeypatch.setattr(main, "write_app_state", write_state)
    monkeypatch.setattr(main, "_download_stored_record", unexpected_download)

    payload = asyncio.run(main.backfill_gallery_previews({"offset": 0, "limit": 1}, "signed-init-data"))

    assert payload == {
        "processed": 1, "generated": 0, "reused": 1, "skipped": 0,
        "next_offset": 1, "has_more": True,
    }
    previews = state["challenges"][0]["gallery_previews"]
    assert len(previews) == 1
    assert previews[0]["submission_id"] == "submission1"
    assert previews[0]["media_index"] == 0
    assert previews[0]["thumbnail_file_id"] == "thumb1"
    assert persisted[0]["media"][0]["thumbnail_file_id"] == "thumb1"


def test_create_gallery_thumbnail_returns_small_webp_for_old_photo():
    from io import BytesIO
    from PIL import Image

    source = Image.new("RGB", (640, 480), (120, 80, 40))
    buffer = BytesIO()
    source.save(buffer, format="JPEG")

    preview = main._create_gallery_thumbnail(buffer.getvalue(), "photo", "image/jpeg")

    assert preview is not None
    assert len(preview) <= 32 * 1024
    with Image.open(BytesIO(preview)) as image:
        assert image.format == "WEBP"
        assert max(image.size) <= 128

