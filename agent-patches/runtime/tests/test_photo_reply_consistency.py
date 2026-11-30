"""Photo edits and delayed delivery cannot commit an obsolete or unseen reply."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.test_unified_planner import response_json
from app.llm.provider import LLMReply
from app.memory.storage import MemoryStore
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import FIELDS, PhotoStore
from app.reminiscence.vision import PhotoDescriptionConflict
from tests.test_personalization import FakePersonalization
from tests.test_reminiscence import handler, image_bytes, result as stored_result
from app.reminiscence.setup import CLOUD_CONSENT_VERSION
from tests.test_text_agent_cli import _session


OLD = "校門旁有一棵樹。"
NEW = "校門旁有一座石碑。"


def add_photo(store):
    return store.add(image_bytes(), {"title": "校門", "visual_description": OLD, "visual_description_reviewed": True})


def revise(store, photo):
    return store.update(photo["id"], {**{key: photo[key] for key in FIELDS},
        "visual_description": NEW, "visual_description_reviewed": True, "expected_updated_at": photo["updated_at"]})


class GatedReply:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        self.started.set()
        await self.release.wait()
        return LLMReply("照片描述提到校門，想聊聊這張照片嗎？", "synthetic", 1)


def test_photo_updated_while_the_stack_starts_is_read_after_startup(tmp_path):
    session, llm, _, _, _ = _session(tmp_path, response_json())
    store = PhotoStore(tmp_path)
    store.initialize()
    photo = add_photo(store)

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def stack():
            started.set()
            await release.wait()
            return SimpleNamespace(session=session)

        runtime = AlbumRuntime(store, stack_factory=stack, voice_enabled=False)
        task = asyncio.create_task(runtime.chat(photo["id"], "想聊聊這張照片。", "photo-startup-version"))
        try:
            await asyncio.wait_for(started.wait(), 1)
            revise(store, photo)
            release.set()
            result = await task
            assert result["status"] == "completed"
            assert NEW in llm.calls[0][0]["content"] and OLD not in llm.calls[0][0]["content"]
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await session.memory.shutdown()

    asyncio.run(scenario())


def test_photo_edit_during_generation_rejects_the_stale_reply_then_allows_a_fresh_retry(tmp_path):
    llm = GatedReply()
    personalization = FakePersonalization()
    session, _, _, _, traces = _session(tmp_path, response_json(), response_json(), llm=llm, personalization=personalization)
    store = PhotoStore(tmp_path)
    store.initialize()
    photo = add_photo(store)
    request_id = "photo-edited-in-flight"

    async def stack():
        return SimpleNamespace(session=session)

    async def scenario():
        runtime = AlbumRuntime(store, stack_factory=stack, voice_enabled=False)
        task = asyncio.create_task(runtime.chat(photo["id"], "想聊聊這張照片。", request_id))
        try:
            await asyncio.wait_for(llm.started.wait(), 1)
            revise(store, photo)
            llm.release.set()
            with pytest.raises(PhotoDescriptionConflict):
                await task
            assert store.cached(request_id) is None and not store.history(photo["id"])
            assert not session.history.turns and not session.memory.pending_count
            assert not session.memory.store.pending_turns()
            assert personalization.abandoned == [7] and not personalization.delivered
            [failed] = traces.list_by_conversation(session.conversation_id)
            assert not failed.assistant_turn_delivered

            fresh = await runtime.chat(photo["id"], "想聊聊這張照片。", request_id)
            assert fresh["status"] == "completed"
            assert NEW in llm.calls[-1][0]["content"] and OLD not in llm.calls[-1][0]["content"]
            assert session.memory.pending_count == 1 and personalization.delivered == [7]
            repeated = await runtime.chat(photo["id"], "想聊聊這張照片。", request_id)
            assert repeated["id"] == fresh["id"] and len(llm.calls) == 2
        finally:
            llm.release.set()
            await asyncio.gather(task, return_exceptions=True)
            await session.memory.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_text_session_waits_for_delivery_before_history_memory_or_strategy_credit(tmp_path, outcome):
    personalization = FakePersonalization()
    session, _, _, _, traces = _session(tmp_path, response_json(), personalization=personalization)

    async def scenario():
        ready = asyncio.Event()
        delivery = asyncio.get_running_loop().create_future()

        def deliver(reply):
            ready.set()
            return delivery

        task = asyncio.create_task(session.respond("想跟你聊聊天。", deliver=deliver))
        try:
            await asyncio.wait_for(ready.wait(), 1)
            assert not task.done()
            assert not session.history.turns and not session.memory.pending_count
            assert not personalization.delivered
            if outcome == "success":
                delivery.set_result(None)
                result = await task
                assert result.status == "completed" and session.memory.pending_count == 1
                assert personalization.delivered == [7] and not personalization.abandoned
            elif outcome == "failure":
                delivery.set_exception(BrokenPipeError("synthetic display failure"))
                with pytest.raises(BrokenPipeError):
                    await task
            else:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            if outcome != "success":
                assert not session.history.turns and not session.memory.pending_count
                assert not personalization.delivered and personalization.abandoned == [7]
                [trace] = traces.list_by_conversation(session.conversation_id)
                assert not trace.assistant_turn_delivered
        finally:
            if not delivery.done():
                delivery.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.memory.shutdown()

    asyncio.run(scenario())


def test_revision_guard_and_memory_enqueue_are_one_commit(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    photo = add_photo(store)
    revise(store, photo)
    with pytest.raises(PhotoDescriptionConflict):
        store.record(photo["id"], "合成訊息", "stale-version-not-committed", stored_result(),
                     enqueue_memory=True, expected_photo_updated_at=photo["updated_at"])
    assert not store.history(photo["id"]) and store.cached("stale-version-not-committed") is None
    assert not MemoryStore(store.db_path).pending_turns()


def test_an_already_delivered_receipt_remains_idempotent_after_the_photo_changes(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    photo = add_photo(store)
    kwargs = {"enqueue_memory": True, "expected_photo_updated_at": photo["updated_at"]}
    delivered = store.record(photo["id"], "合成訊息", "delivered-before-photo-edit", stored_result(), **kwargs)
    revise(store, photo)
    repeated = store.record(photo["id"], "合成訊息", "delivered-before-photo-edit", stored_result(), **kwargs)
    assert repeated["id"] == delivered["id"]
    assert len(store.history(photo["id"])) == 2 and len(MemoryStore(store.db_path).pending_turns()) == 1


def test_editing_a_photo_does_not_hide_a_reminder_the_tool_already_committed(tmp_path):
    session, _, _, reminders, _ = _session(tmp_path, response_json(route="action", tool="set_reminder"))
    store = PhotoStore(tmp_path)
    store.initialize()
    photo = add_photo(store)
    original = session.executor.tools["set_reminder"]

    async def create_and_edit(text):
        result = await original(text)
        assert result.success
        revise(store, photo)
        return result

    session.executor.tools["set_reminder"] = create_and_edit

    async def stack():
        return SimpleNamespace(session=session)

    async def scenario():
        runtime = AlbumRuntime(store, stack_factory=stack, voice_enabled=False)
        try:
            first = await runtime.chat(photo["id"], "明天早上八點提醒我澆花", "committed-reminder-photo-edit")
            assert first["status"] == "completed" and len(reminders.list()) == 1
            assert store.get(photo["id"])["visual_description"] == NEW
            repeated = await runtime.chat(photo["id"], "明天早上八點提醒我澆花", "committed-reminder-photo-edit")
            assert repeated["id"] == first["id"] and len(reminders.list()) == 1
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())


def test_the_chat_endpoint_returns_a_retryable_conflict_for_a_photo_edited_mid_reply(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    photo = add_photo(store)

    class ReplyWhileEditing:
        async def generate(self, messages):
            revise(store, photo)
            return LLMReply("照片描述提到校門旁有一棵樹。", "synthetic", 1)

    session, _, _, _, _ = _session(tmp_path, response_json(), llm=ReplyWhileEditing())

    async def stack():
        return SimpleNamespace(session=session)

    runtime = AlbumRuntime(store, stack_factory=stack, voice_enabled=False)
    request = handler({"Host": "127.0.0.1:5186", "Origin": "http://127.0.0.1:5186",
        "Cookie": "AlbumSession=test-token", "X-Album-Token": "test-token", "Content-Type": "application/json",
        "X-VoCare-Cloud-Consent": CLOUD_CONSENT_VERSION}, runtime)
    request.path = f"/api/photos/{photo['id']}/chat"
    request._body = lambda: json.dumps({"text": "想聊聊這張照片。", "request_id": "http-photo-version-conflict"}).encode()
    request.server.execute = asyncio.run
    try:
        request.do_POST()
        [(status, payload)] = request.errors
        assert status == 409 and payload["code"] == "photo_description_conflict"
        assert store.cached("http-photo-version-conflict") is None and not session.memory.pending_count
    finally:
        asyncio.run(session.memory.shutdown())
