"""Turning a sideways photo and naming file-named photos, without touching originals."""

import hashlib
import io
import sqlite3

from PIL import Image
import pytest

from app.reminiscence.storage import SCHEMA, PhotoStore, display_title, looks_like_filename


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


def landscape(size=(400, 200)):
    output = io.BytesIO()
    image = Image.new("RGB", size, "white")
    image.paste((200, 30, 30), (0, 0, size[0] // 4, size[1]))   # a red band marks the left edge
    image.save(output, format="JPEG")
    return output.getvalue()


@pytest.mark.parametrize("title", ["178914257731207_P30769521", "IMG_1234", "IMG_1234.JPG", "DSC01234",
                                   "PXL_20230915_123456789", "Screenshot 2023-09-15 at 10.00.00", "LINE_ALBUM_230915_1", "   "])
def test_file_names_are_never_shown_as_titles(title):
    assert display_title({"title": title}) == "珍貴的回憶"


@pytest.mark.parametrize("title", ["出去玩", "老家門口", "Taipei 101", "Family 2020", "2019", "老家 2019", "photo booth"])
def test_real_titles_are_kept(title):
    assert display_title({"title": title, "taken_on": "2023-09-15"}) == title and not looks_like_filename(title)


@pytest.mark.parametrize("row,shown", [
    ({"title": "IMG_1234", "taken_on": "2023-09-15", "period": "大約 1975 年"}, "2023 年 9 月的回憶"),
    ({"title": "", "period": "大約 1975 年"}, "大約 1975 年的回憶"),
    ({"title": "DSC01234", "period": "大約 1980 年，不確定也沒關係"}, "珍貴的回憶"),
    ({"title": "178914257731207_P30769521"}, "珍貴的回憶"),
])
def test_untitled_photos_are_named_from_dates_never_guessed(row, shown):
    assert display_title(row) == shown


def test_listing_names_file_named_photos_but_keeps_the_stored_title(album):
    photo = album.add(landscape(), {"title": "178914257731207_P30769521"})
    assert photo["display_title"] == "珍貴的回憶" and photo["title"] == "178914257731207_P30769521"
    assert album.list()[0]["display_title"] == "珍貴的回憶"
    assert album.context(photo["id"]).title == "", "The model is not given a camera file name"
    named = album.update(photo["id"], {"title": "大學校園"})
    assert named["display_title"] == "大學校園" and album.context(photo["id"]).title == "大學校園"


def test_turning_a_photo_changes_only_the_copies_the_page_shows(album):
    photo = album.add(landscape(), {"title": "側躺的照片"})
    original = album.image_path(photo["id"]).read_bytes()
    turned = album.update(photo["id"], {"title": "側躺的照片", "rotation": 90})
    assert turned["rotation"] == 90
    assert turned["display_url"].startswith(f"/display/{photo['id']}.jpg?v=90-") and turned["thumb_url"].startswith(f"/thumbs/{photo['id']}.jpg?v=90-")
    with Image.open(album.display_path(photo["id"])) as shown:
        assert shown.size == (200, 400)
        assert shown.getpixel((100, 20))[1] < 120, "Turned clockwise: the red left edge is now at the top"
    with Image.open(album.thumb_path(photo["id"])) as thumb:
        assert thumb.size == (200, 400)
    assert hashlib.sha256(album.image_path(photo["id"]).read_bytes()).digest() == hashlib.sha256(original).digest(), "The original is untouched"
    kept = album.update(photo["id"], {"title": "改名字", "people": "我"})
    assert kept["rotation"] == 90, "An older page that sends no rotation keeps the turn"
    back = album.update(photo["id"], {"title": "改名字", "rotation": 0})
    assert back["display_url"] == f"/display/{photo['id']}.jpg"
    with Image.open(album.display_path(photo["id"])) as shown:
        assert shown.size == (400, 200)


def test_a_missing_copy_is_remade_in_the_stored_orientation(album):
    photo = album.add(landscape(), {"title": "舊照片"})
    album.update(photo["id"], {"title": "舊照片", "rotation": 270})
    (album.media_dir / f"{photo['id']}.display.jpg").unlink()
    with Image.open(album.display_path(photo["id"])) as shown:
        assert shown.size == (200, 400)


@pytest.mark.parametrize("rotation", [45, -90, 360, "90", True, 90.0])
def test_only_quarter_turns_are_accepted(album, rotation):
    photo = album.add(landscape(), {"title": "照片"})
    with pytest.raises(ValueError, match="90 度"):
        album.update(photo["id"], {"title": "照片", "rotation": rotation})
    assert album.get(photo["id"])["rotation"] == 0


def test_rotation_is_an_additive_column_for_existing_albums(tmp_path):
    store = PhotoStore(tmp_path)
    with sqlite3.connect(store.db_path) as connection:
        connection.executescript(SCHEMA)   # an album from before rotation existed
        connection.execute("INSERT INTO album_photos VALUES (?,?,?,?,?,?,?,?)", ("b" * 32, "舊照片", "", "", "", "", "2026-10-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"))
    store.initialize()
    store.initialize()
    assert store.get("b" * 32)["rotation"] == 0 and store.get("b" * 32)["display_url"] == f"/display/{'b' * 32}.jpg"


def with_camera_date(value="2023:09:15 10:20:30"):
    output = io.BytesIO()
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = value
    exif[0x8825] = {1: "N"}   # a GPS block that must not survive
    Image.new("RGB", (300, 200), "white").save(output, format="JPEG", exif=exif)
    return output.getvalue()


def test_camera_date_names_the_photo_but_no_exif_is_stored(album):
    photo = album.add(with_camera_date(), {"title": "IMG_4567"})
    assert photo["taken_on"] == "2023-09-15"
    assert photo["display_title"] == "2023 年 9 月的回憶" and photo["date_label"] == "2023 年 9 月 15 日"
    with Image.open(album.image_path(photo["id"])) as stored:
        assert not stored.getexif(), "The stored photo keeps no EXIF (no GPS)"


@pytest.mark.parametrize("value", ["0000:00:00 00:00:00", "garbage", "1700:01:01 00:00:00"])
def test_unreadable_camera_dates_are_ignored(album, value):
    photo = album.add(with_camera_date(value), {"title": "照片"})
    assert photo["taken_on"] is None and photo["date_label"] == ""


def test_family_period_is_the_date_line_without_a_camera_date(album):
    photo = album.add(landscape(), {"title": "老家", "period": "大約 1975 年"})
    assert photo["date_label"] == "大約 1975 年"


def test_shown_size_follows_the_turn(album):
    photo = album.add(landscape((400, 200)), {"title": "照片"})
    assert (photo["width"], photo["height"]) == (400, 200)
    turned = album.update(photo["id"], {"title": "照片", "rotation": 90})
    assert (turned["width"], turned["height"]) == (200, 400)
    assert (album.list()[0]["width"], album.list()[0]["height"]) == (200, 400)
