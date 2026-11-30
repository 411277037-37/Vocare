"""Concurrent image requests must leave files matching the saved metadata."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import io
from pathlib import Path
from threading import Event

from PIL import Image
import pytest

from app.reminiscence.contacts import ContactStore
from app.reminiscence.storage import PhotoStore
from tests.test_photo_presentation import landscape


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


@pytest.mark.parametrize("first_operation", ["rotate", "rebuild"])
def test_later_rotation_cannot_be_overwritten_by_an_earlier_image_writer(album, monkeypatch, first_operation):
    photo = album.add(landscape((80, 40)), {"title": "合成照片"})
    other = PhotoStore(album.data_dir / ".")  # independent request/store, same data
    if first_operation == "rebuild":
        (album.media_dir / f"{photo['id']}.display.jpg").unlink()
    paused, resume = Event(), Event()
    write = album._write_derivative

    def pause_first_display(image, photo_id, kind):
        if kind == "display" and not paused.is_set():
            paused.set()
            assert resume.wait(5), "image writer was never released"
        return write(image, photo_id, kind)

    monkeypatch.setattr(album, "_write_derivative", pause_first_display)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            earlier = pool.submit(
                lambda: album.update(photo["id"], {"title": "合成照片", "rotation": 90,
                                                   "expected_updated_at": photo["updated_at"]})
                if first_operation == "rotate" else album.display_path(photo["id"])
            )
            assert paused.wait(5)
            current = other.get(photo["id"])
            later = pool.submit(other.update, photo["id"], {
                "title": "合成照片", "rotation": 180, "expected_updated_at": current["updated_at"],
            })
            with pytest.raises(FutureTimeoutError):
                later.result(timeout=0.1)
        finally:
            resume.set()
        earlier.result(timeout=5)
        later.result(timeout=5)

    assert other.get(photo["id"])["rotation"] == 180
    for path in (other.display_path(photo["id"]), other.thumb_path(photo["id"])):
        with Image.open(path) as image:
            assert image.size == (80, 40)
            assert image.getpixel((70, 20))[1] < 120, "the red left band must now be on the right"


def test_deleting_a_photo_waits_for_a_lazy_copy_and_leaves_no_orphan_image(album, monkeypatch):
    photo = album.add(landscape(), {"title": "合成照片"})
    (album.media_dir / f"{photo['id']}.display.jpg").unlink()
    other = PhotoStore(album.data_dir)
    paused, resume = Event(), Event()
    write = album._write_derivative

    def pause_copy(image, photo_id, kind):
        paused.set()
        assert resume.wait(5)
        return write(image, photo_id, kind)

    monkeypatch.setattr(album, "_write_derivative", pause_copy)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            view = pool.submit(album.display_path, photo["id"])
            assert paused.wait(5)
            deletion = pool.submit(other.delete, photo["id"])
            with pytest.raises(FutureTimeoutError):
                deletion.result(timeout=0.1)
        finally:
            resume.set()
        view.result(timeout=5)
        deletion.result(timeout=5)

    assert not other.list()
    assert not list(album.media_dir.glob(f"{photo['id']}*"))


def test_replacing_a_contact_photo_waits_for_an_earlier_photo_removal(album, monkeypatch):
    contacts = ContactStore(album)
    fields = {"relation": "家人", "name": "合成測試"}
    contact = contacts.add(fields, landscape())
    target = contacts.photo_path(contact["id"])
    other = ContactStore(PhotoStore(album.data_dir))
    image = io.BytesIO()
    Image.new("RGB", (40, 40), (0, 200, 0)).save(image, format="PNG")
    paused, resume = Event(), Event()
    unlink = Path.unlink

    def pause_removal(path, *args, **kwargs):
        if path == target and not paused.is_set():
            paused.set()
            assert resume.wait(5)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", pause_removal)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            removal = pool.submit(contacts.update, contact["id"], fields, remove_photo=True)
            assert paused.wait(5)
            replacement = pool.submit(other.update, contact["id"], fields, image.getvalue())
            with pytest.raises(FutureTimeoutError):
                replacement.result(timeout=0.1)
        finally:
            resume.set()
        removal.result(timeout=5)
        replacement.result(timeout=5)

    assert other.get(contact["id"])["photo_url"]
    with Image.open(other.photo_path(contact["id"])) as saved:
        assert saved.getpixel((256, 256))[1] > 180

