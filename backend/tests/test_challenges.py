import asyncio

import pytest

from app import main


def test_ledger_tracks_spend_and_refund():
    # The creator debit and refund are separate, auditable ledger entries.
    state = {"balances": {"101": 200}, "ledger": []}
    main._ledger(state, "101", -150, "Created challenge")
    main._ledger(state, "101", 150, "Refund")
    assert state["balances"]["101"] == 200
    assert [item["delta"] for item in state["ledger"]] == [-150, 150]


def test_prune_removes_terminal_history_before_rejecting():
    state = {"challenges": [
        {"id": "old", "status": "completed"},
        *({"id": str(i), "status": "active"} for i in range(4)),
    ]}
    main._prune_challenges(state)
    assert len(state["challenges"]) == 4
    assert all(item["id"] != "old" for item in state["challenges"])

    full = {"challenges": [{"status": "active"} for _ in range(5)]}
    with pytest.raises(main.HTTPException) as exc:
        main._prune_challenges(full)
    assert exc.value.status_code == 409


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


def test_review_is_routed_to_submission_specific_reviewer(monkeypatch):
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
    monkeypatch.setattr(main, "ALLOWED_USERS", {"101", "202"})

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

    assert state["balances"]["101"] == 40
    assert state["challenges"][0]["submissions"][0]["status"] == "approved"
    assert any(method == "sendMessage" and data["chat_id"] == "101" for method, data in calls)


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


def test_submission_history_command_lists_own_items(monkeypatch):
    state = {
        "challenges": [{
            "title": "Voice dare",
            "submissions": [{"user_id": "101", "media_type": "voice", "status": "awaiting_review"}],
        }],
    }
    sent = []

    async def read_state():
        return 1, state

    async def telegram_call(method, *, data=None, **kwargs):
        sent.append(data)
        return {}

    monkeypatch.setattr(main, "read_app_state", read_state)
    monkeypatch.setattr(main, "telegram_call", telegram_call)

    asyncio.run(main._handle_text_message({}, "101", 101, "📩 My submissions"))

    assert "Voice dare" in sent[0]["text"]
    assert "awaiting_review" in sent[0]["text"]


def test_member_ids_returns_stable_invited_members(monkeypatch):
    monkeypatch.setattr(main, "ALLOWED_USERS", {"202", "101"})
    assert main.member_ids() == ["101", "202"]
    assert main._other_member("101") == "202"


def test_system_challenge_reply_button_creates_shared_challenge(monkeypatch):
    state = {
        "schema": 2, "files": [], "challenges": [], "balances": {},
        "ledger": [], "selected": {}, "drafts": {},
    }
    sent = []
    delivered = []
    monkeypatch.setattr(main, "ALLOWED_USERS", {"101", "202"})

    async def read_state():
        return 1, state

    async def write_state(message_id, new_state):
        return None

    async def telegram_call(method, *, data=None, **kwargs):
        sent.append((method, data))
        return {}

    async def send_challenge(challenge):
        delivered.append(challenge)

    monkeypatch.setattr(main, "read_app_state", read_state)
    monkeypatch.setattr(main, "write_app_state", write_state)
    monkeypatch.setattr(main, "telegram_call", telegram_call)
    monkeypatch.setattr(main, "_send_challenge", send_challenge)

    asyncio.run(main._handle_text_message({}, "101", 101, "🎲 System challenge"))

    assert len(state["challenges"]) == 1
    assert state["challenges"][0]["targets"] == ["101", "202"]
    assert delivered[0]["id"] == state["challenges"][0]["id"]
    assert any(method == "sendMessage" for method, _ in sent)


def test_personal_system_challenge_command_works(monkeypatch):
    state = {
        "schema": 2, "files": [], "challenges": [], "balances": {},
        "ledger": [], "selected": {}, "drafts": {},
    }
    delivered = []
    monkeypatch.setattr(main, "ALLOWED_USERS", {"101", "202"})

    async def read_state():
        return 1, state

    async def write_state(message_id, new_state):
        return None

    async def send_challenge(challenge):
        delivered.append(challenge)

    monkeypatch.setattr(main, "read_app_state", read_state)
    monkeypatch.setattr(main, "write_app_state", write_state)
    monkeypatch.setattr(main, "_send_challenge", send_challenge)

    asyncio.run(main._handle_text_message({}, "101", 101, "/systemchallenge me"))

    assert len(delivered) == 1
    assert delivered[0]["targets"] == ["101"]
    assert delivered[0]["reviewers"]["101"] == "101"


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
