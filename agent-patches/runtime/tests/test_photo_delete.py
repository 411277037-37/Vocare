"""Deleting a photo or a saved story: what goes, what stays; no cloud/models."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.memory.storage import MemoryStore
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_reminiscence import add_photo, handler, result


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


def files_of(album, photo_id):
    return sorted(path.name for path in album.media_dir.glob(f"{photo_id}*"))


def test_deleting_a_photo_removes_its_chat_stories_and_files_but_keeps_memories(album):
    photo, other = add_photo(album, "老家"), add_photo(album, "另一張")
    told = album.record(photo["id"], "老家門口有一棵龍眼樹", "delete-chat-one", result(), enqueue_memory=True)
    album.save_story(photo["id"], [told["id"]], "龍眼樹")
    album.record(other["id"], "另一張的事", "delete-chat-two", result())
    connection = sqlite3.connect(album.db_path)
    with connection:
        now = "2026-10-16T00:00:00+00:00"
        memory_id = connection.execute(
            "INSERT INTO memories (type,content,source_text,first_source_text,personalization,future_relevance,persistence,"
            "total_score,confidence,sensitive,created_at,updated_at) VALUES ('life_story','使用者老家門口有龍眼樹','x','x',2,1,2,5,'high','none',?,?)",
            (now, now)).lastrowid
        connection.execute("INSERT INTO memory_photo_links VALUES (?,?,?)", (memory_id, photo["id"], now))
    connection.close()
    assert files_of(album, photo["id"]) == [f"{photo['id']}.display.jpg", f"{photo['id']}.jpg", f"{photo['id']}.thumb.jpg"]

    assert album.delete(photo["id"]) == {"deleted": photo["id"], "exchanges": 1, "stories": 1}
    assert [row["id"] for row in album.list()] == [other["id"]]
    with pytest.raises(KeyError):
        album.detail(photo["id"])
    assert files_of(album, photo["id"]) == [] and len(files_of(album, other["id"])) == 3
    assert [row["user_text"] for row in album.detail(other["id"])["exchanges"]] == ["另一張的事"]
    memories = MemoryStore(album.db_path)
    assert [row["content"] for row in memories.retrieve_active()] == ["使用者老家門口有龍眼樹"], "What the person said stays"
    assert memories.retrieve_photo_stories(photo["id"]) == []
    pending = memories.pending_turns()
    assert [row["turn_id"] for row in pending] == ["delete-chat-one"] and pending[0]["photo_id"] is None, \
        "A turn still waiting for extraction forgets the photo"
    for unknown in (photo["id"], "../memory", ""):
        with pytest.raises(KeyError):
            album.delete(unknown)


def test_deleting_one_story_keeps_the_photo_and_its_conversation(album):
    photo = add_photo(album)
    first = album.record(photo["id"], "第一段", "story-chat-one", result())
    second = album.record(photo["id"], "第二段", "story-chat-two", result())
    kept = album.save_story(photo["id"], [first["id"]], "留著")
    gone = album.save_story(photo["id"], [second["id"]], "刪掉")
    assert album.delete_story(photo["id"], gone["id"]) == {"deleted": gone["id"]}
    detail = album.detail(photo["id"])
    assert [story["id"] for story in detail["stories"]] == [kept["id"]]
    assert [row["saved"] for row in detail["exchanges"]] == [True, False], "Its words can be kept again"
    with pytest.raises(KeyError):
        album.delete_story(photo["id"], gone["id"])
    with pytest.raises(KeyError):
        album.delete_story(add_photo(album, "別張")["id"], kept["id"])
    assert album.list()[-1]["story_count"] == 1


def test_delete_routes_need_confirmation_and_the_page_session(album):
    photo = add_photo(album)
    story = album.save_story(photo["id"], [album.record(photo["id"], "原話", "route-chat", result())["id"]], "故事")
    headers = {"Host": "127.0.0.1:5186", "Cookie": "AlbumSession=test-token", "X-Album-Token": "test-token", "Content-Type": "application/json"}
    runtime = AlbumRuntime(album, voice_enabled=False)

    def post(path, body, extra=None):
        request = handler({**headers, **(extra or {})}, runtime)
        request.server.execute = asyncio.run
        request.path = path
        request._body = lambda: json.dumps(body).encode()
        request.do_POST()
        return request.errors[-1]

    assert post(f"/api/photos/{photo['id']}/stories/{story['id']}/delete", {})[0] == 400
    assert post(f"/api/photos/{photo['id']}/stories/{story['id']}/delete", {"confirm": True})[0] == 200
    assert post(f"/api/photos/{photo['id']}/delete", {"confirm": True}, {"X-Album-Token": "forged"})[0] == 403
    assert post(f"/api/photos/{photo['id']}/delete", {"confirm": "yes"})[0] == 400
    assert album.list(), "Nothing is deleted without a real confirmation"
    status, body = post(f"/api/photos/{photo['id']}/delete", {"confirm": True})
    assert status == 200 and body["deleted"] == photo["id"] and album.list() == []
    assert post(f"/api/photos/{photo['id']}/delete", {"confirm": True})[0] == 404


def test_photo_delete_waits_for_a_reply_being_written(album):
    photo = add_photo(album)
    runtime = AlbumRuntime(album, voice_enabled=False)

    async def scenario():
        await runtime.lock.acquire()   # as while a photo chat reply is being generated
        deleting = asyncio.create_task(runtime.delete_photo(photo["id"]))
        await asyncio.sleep(0.05)
        assert not deleting.done() and album.list(), "The reply can still be saved under its photo"
        runtime.lock.release()
        assert (await deleting)["deleted"] == photo["id"]
        assert album.list() == []

    asyncio.run(scenario())
