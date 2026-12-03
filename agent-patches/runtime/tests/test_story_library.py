"""留下的故事: bounded story pages across photos; no cloud/models."""

from types import SimpleNamespace

import pytest

from app.reminiscence.storage import PhotoStore
from tests.test_family_contacts import get, session
from tests.test_reminiscence import add_photo, handler, result


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


def keep(album, photo, text, request_id, title=""):
    told = album.record(photo["id"], text, request_id, result())
    return album.save_story(photo["id"], [told["id"]], title)


def test_stories_are_grouped_under_their_photo_most_recently_kept_first(album):
    home, wedding, _ = add_photo(album, "老家"), add_photo(album, "結婚那天"), add_photo(album, "還沒聊的照片")
    keep(album, home, "門口有一棵龍眼樹", "library-1", "龍眼樹")
    keep(album, wedding, "那天下大雨", "library-2")
    keep(album, home, "夏天大家坐在樹下", "library-3", "樹下乘涼")

    library = album.story_library()
    assert library["story_count"] == 3
    groups = library["groups"]
    assert [group["photo"]["id"] for group in groups] == [home["id"], wedding["id"]], "A photo with no story is not listed"
    assert groups[0]["photo"] == {"id": home["id"], "display_title": "老家", "date_label": "大約 1980 年",
                                  "thumb_url": f"/thumbs/{home['id']}.jpg"}
    assert [story["title"] for story in groups[0]["stories"]] == ["樹下乘涼", "龍眼樹"]
    assert [story["content"] for story in groups[1]["stories"]] == ["那天下大雨"]
    assert groups[1]["stories"][0]["title"] == "結婚那天的故事"
    # Only what the page shows: no turn ids, chat replies, family notes or AI descriptions.
    assert all(set(story) == {"id", "title", "content", "created_at"} for group in groups for story in group["stories"])


def test_deleted_stories_and_photos_leave_the_library(album):
    home, wedding = add_photo(album, "老家"), add_photo(album, "結婚那天")
    tree = keep(album, home, "門口有一棵龍眼樹", "library-4")
    keep(album, wedding, "那天下大雨", "library-5")
    album.delete_story(home["id"], tree["id"])
    album.delete(wedding["id"])
    assert album.story_library() == {"groups": [], "story_count": 0, "photo_count": 0, "next_cursor": None, "limit": 20}


def test_the_story_route_reads_the_store_and_needs_the_page_session(album):
    keep(album, add_photo(album, "老家"), "門口有一棵龍眼樹", "library-6")
    status, data = get(session(album), "/api/stories")
    assert status == 200 and data == album.story_library() and data["story_count"] == 1
    stranger = handler({"Host": "127.0.0.1:5186"}, SimpleNamespace(store=album))
    stranger.path = "/api/stories"
    stranger.do_GET()
    assert stranger.errors[0][0] == 403
