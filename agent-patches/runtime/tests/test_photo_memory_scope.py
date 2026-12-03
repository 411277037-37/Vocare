"""What is said about one photo stays with that photo (2026-11-17, web photo chat).

From the chat about one photo the memory 「使用者和使用者的先生以及兩個孫子在照片中」 was saved without a link to
it, and answered 「照片裡有誰？」 about a newly added photo.
"""

import asyncio

from app.agent.test_unified_planner import response_json
from app.memory.context import for_this_photo, mentions_photo
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore
from tests.test_life_story import NOW, _candidate
from tests.test_reminiscence import add_photo, album  # noqa: F401  (album is a fixture)
from tests.test_text_agent_cli import _session


def test_a_memory_said_relative_to_a_photo_is_linked_to_it_and_a_general_fact_is_not(album):
    photo = add_photo(album)
    turns = (MemorySourceTurn("使用者：是我和我先生，還有兩個孫子；我女兒叫美玲", NOW, photo_id=photo["id"]),)
    candidates = [
        _candidate(memory_type="relationship", content="使用者和先生以及兩個孫子在照片中", source_turn_index=1),
        _candidate(memory_type="relationship", content="使用者的女兒叫美玲", source_turn_index=1),
        _candidate(content="使用者那年過年和家人去日月潭坐船", source_turn_index=1),
    ]
    memory = MemoryStore(album.db_path)
    extract_pending_memories(["synthetic"], store=memory, source_turns=turns, now=NOW, extractor=lambda *a, **k: candidates)
    linked = {row["content"] for row in memory.all_memories() if row["id"] in memory.photo_memory_ids(photo["id"])}
    assert linked == {"使用者和先生以及兩個孫子在照片中", "使用者那年過年和家人去日月潭坐船"}
    # Only life stories are recalled as the photo's stories, as before.
    assert [row["content"] for row in memory.retrieve_photo_stories(photo["id"])] == ["使用者那年過年和家人去日月潭坐船"]


def test_a_chat_about_another_photo_does_not_see_it_but_general_facts_stay(album):
    first, second = add_photo(album), add_photo(album, "新的照片")
    session, llm, _, _, _ = _session(album.data_dir, response_json(memory=True), response_json(memory=True))
    memory = session.memory.store
    about_first = memory.save_memory(_candidate(memory_type="relationship", content="使用者和先生以及兩個孫子在照片中"), 6, "s", now=NOW)
    unlinked = memory.save_memory(_candidate(memory_type="relationship", content="使用者說相簿裡那張是在台南拍的"), 6, "s", now=NOW)
    memory.save_memory(_candidate(memory_type="relationship", content="使用者的女兒叫美玲"), 6, "s", now=NOW)
    with memory.transaction() as connection:
        connection.execute("INSERT INTO memory_photo_links VALUES (?, ?, ?)", (about_first, first["id"], NOW.isoformat()))

    async def scenario():
        await session.respond("照片裡有誰？", deliver=lambda _: None, photo_context=album.context(second["id"]))
        await session.respond("照片裡有誰？", deliver=lambda _: None, photo_context=album.context(first["id"]))
        await session.memory.shutdown()

    asyncio.run(scenario())
    other, own = (calls[0]["content"] for calls in llm.calls[:2])
    assert "兩個孫子" not in other and "台南" not in other and "美玲" in other
    assert "兩個孫子" in own and "美玲" in own
    assert unlinked  # an unlinked photo memory is shown with no photo


def test_photo_words_and_the_filter():
    assert mentions_photo("使用者和先生在照片中") and mentions_photo("相簿裡的那張") and not mentions_photo("使用者的女兒叫美玲")
    rows = [{"id": 1, "content": "在照片中"}, {"id": 2, "content": "女兒叫美玲"}, {"id": 3, "content": "相片是在台南拍的"}]
    assert [row["id"] for row in for_this_photo(rows, {3})] == [2, 3]
