"""Idle motion for the chat persona's photo: job states, file naming and ranged video replies.

The renderer is replaced by a stub here; the real FasterLivePortrait-MLX run is checked by hand
(eval/results/chat_stage_20261020/README.md) because it needs the local MLX model.
"""

import threading
import time
from email.message import Message
from pathlib import Path

import pytest

from app.avatar.provider import FaceDetectionError
from app.reminiscence.portrait_motion import MotionBusyError, PortraitMotion
from app.reminiscence.server import AlbumHandler

CONTACT = "a" * 32
OTHER = "b" * 32


def wait_until(check, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def photo(tmp_path: Path, name="face.jpg", content=b"synthetic portrait") -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def writes_video(source: Path, destination: Path) -> dict:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"video:" + source.read_bytes())
    destination.with_suffix(".jpg").write_bytes(b"poster")
    return {"total_seconds": 1}


def test_ready_video_is_named_by_contact_and_photo(tmp_path):
    motion = PortraitMotion(tmp_path / "contacts", render=writes_video, environment=lambda: "")
    image = photo(tmp_path)
    assert motion.status(CONTACT, None) == {"state": "no_photo"}
    assert motion.status(CONTACT, image)["state"] == "none"
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    ready = motion.status(CONTACT, image)
    name = ready["url"].removeprefix("/portrait-motion/")
    assert name.startswith(CONTACT + "-") and motion.video_path(name).read_bytes() == b"video:synthetic portrait"
    assert ready["poster"] == ready["url"].replace(".mp4", ".jpg")
    assert motion.video_path(ready["poster"].removeprefix("/portrait-motion/")).read_bytes() == b"poster"
    # Starting again does not render twice.
    assert motion.start(CONTACT, image)["state"] == "ready"


def test_a_replaced_photo_never_shows_the_old_face_and_old_videos_are_removed(tmp_path):
    motion = PortraitMotion(tmp_path / "contacts", render=writes_video, environment=lambda: "")
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    old = motion.status(CONTACT, image)["url"]
    image.write_bytes(b"a different portrait")
    assert motion.status(CONTACT, image)["state"] == "none"
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    assert motion.status(CONTACT, image)["url"] != old
    assert len(list((tmp_path / "contacts" / "motion").glob(f"{CONTACT}-*.mp4"))) == 1
    assert len(list((tmp_path / "contacts" / "motion").glob(f"{CONTACT}-*.jpg"))) == 1


def test_only_one_photo_renders_at_a_time(tmp_path):
    release = threading.Event()

    def slow(source, destination):
        release.wait(5)
        return writes_video(source, destination)

    motion = PortraitMotion(tmp_path / "contacts", render=slow, environment=lambda: "")
    first, second = photo(tmp_path, "1.jpg", b"one"), photo(tmp_path, "2.jpg", b"two")
    assert motion.start(CONTACT, first)["state"] == "running"
    assert motion.start(CONTACT, first)["state"] == "running"
    with pytest.raises(MotionBusyError):
        motion.start(OTHER, second)
    release.set()
    wait_until(lambda: motion.status(CONTACT, first)["state"] == "ready")


def test_no_face_and_other_failures_are_explained_and_can_be_retried(tmp_path):
    def no_face(source, destination):
        raise FaceDetectionError("no face")

    motion = PortraitMotion(tmp_path / "contacts", render=no_face, environment=lambda: "")
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "failed")
    assert "找不到清楚的臉" in motion.status(CONTACT, image)["error"]
    motion.render = writes_video
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")


def test_deleting_the_contact_mid_render_leaves_no_video(tmp_path):
    release = threading.Event()

    def slow(source, destination):
        release.wait(5)
        return writes_video(source, destination)

    motion = PortraitMotion(tmp_path / "contacts", render=slow, environment=lambda: "")
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    motion.remove(CONTACT)
    release.set()
    wait_until(lambda: not any(thread.name == "portrait-motion" for thread in threading.enumerate()))
    assert not [made for made in (tmp_path / "contacts").rglob("*") if made.is_file()]


def test_missing_model_is_reported_instead_of_starting(tmp_path):
    motion = PortraitMotion(tmp_path / "contacts", render=writes_video, environment=lambda: "ffmpeg is missing")
    image = photo(tmp_path)
    assert motion.start(CONTACT, image)["state"] == "unavailable"


@pytest.mark.parametrize("name", ["../x.mp4", f"{CONTACT}.mp4", f"{CONTACT}-zz.mp4", f"{CONTACT}-{'0' * 16}.mp4/../a", f"{CONTACT}-{'0' * 16}.png"])
def test_only_generated_video_names_can_be_read(tmp_path, name):
    with pytest.raises(KeyError):
        PortraitMotion(tmp_path).video_path(name)


def ranged(range_header):
    request = AlbumHandler.__new__(AlbumHandler)
    request.headers = Message()
    if range_header:
        request.headers["Range"] = range_header
    request.sent = []
    request._send = lambda status, content, media_type, **kwargs: request.sent.append((status, content, kwargs.get("headers", {})))
    request._send_ranged(b"0123456789", "video/mp4")
    return request.sent[0]


@pytest.mark.parametrize("header,status,body,content_range", [
    ("", 200, b"0123456789", None),
    ("bytes=0-", 206, b"0123456789", "bytes 0-9/10"),
    ("bytes=2-4", 206, b"234", "bytes 2-4/10"),
    ("bytes=-3", 206, b"789", "bytes 7-9/10"),
    ("bytes=8-99", 206, b"89", "bytes 8-9/10"),
    ("bytes=12-", 416, b"", "bytes */10"),
])
def test_video_answers_byte_ranges_for_safari(header, status, body, content_range):
    sent_status, sent_body, headers = ranged(header)
    assert (sent_status, sent_body) == (status, body)
    assert headers.get("Content-Range") == content_range and headers["Accept-Ranges"] == "bytes"


def test_an_older_render_format_is_not_reused(tmp_path, monkeypatch):
    import app.reminiscence.portrait_motion as module
    motion = PortraitMotion(tmp_path / "contacts", render=writes_video, environment=lambda: "")
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    monkeypatch.setattr(module, "RENDER_FORMAT", b"a newer format")
    assert motion.status(CONTACT, image)["state"] == "none"


def test_the_photo_gets_a_blurred_margin_so_the_face_crop_never_leaves_it(tmp_path):
    from PIL import Image
    from app.avatar.idle_portrait import EDGE_ROOM, pad_portrait
    source, target = tmp_path / "in.jpg", tmp_path / "out.jpg"
    Image.new("RGB", (200, 100), (200, 40, 40)).save(source)
    pad_portrait(source, target)
    with Image.open(target) as padded:
        room = int(200 * EDGE_ROOM)
        assert padded.size == (200 + 2 * room, 100 + 2 * room)
        red, green, blue = padded.getpixel((room + 100, room + 50))
        assert red > 180 and green < 70 and blue < 70


def synthetic_clip(path: Path, block: tuple[int, int, int, int], size=(400, 300), frames=40):
    import subprocess
    import numpy as np
    width, height = size
    x0, y0, x1, y1 = block
    video = np.full((frames, height, width), 90, dtype=np.uint8)
    for index in range(frames):
        video[index, y0:y1, x0:x1] = 90 + (index * 4) % 160  # only this block changes
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{width}x{height}",
                    "-r", "10", "-i", "-", "-pix_fmt", "yuv420p", str(path)], input=video.tobytes(), check=True)


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_the_loop_is_framed_on_the_moving_face_or_keeps_a_close_up_whole(tmp_path):
    from app.avatar.idle_portrait import HEAD_ROOM, moving_square
    small = tmp_path / "small.mp4"
    synthetic_clip(small, (180, 100, 220, 140))
    x, y, side = moving_square(small, (0, 0, 400, 300))
    assert abs(side - 40 * HEAD_ROOM) <= 12 and x <= 180 and x + side >= 220 and y <= 100 and y + side >= 140
    close = tmp_path / "close.mp4"
    synthetic_clip(close, (60, 20, 340, 290))
    x, y, side = moving_square(close, (0, 0, 400, 300))
    assert side == 300 and y == 0 and abs(x - 50) <= 3


def writes_framed_video(source: Path, destination: Path) -> dict:
    writes_video(source, destination)
    return {"total_seconds": 1, "frame": [10, 20, 300]}


def talking_stub(calls):
    def talk(base: Path, audio: Path, destination: Path, *, cache_root: Path, start_frame: int = 0):
        calls.append({"audio": audio.read_bytes(), "base": base.name, "cache": cache_root.name, "start": start_frame})
        cache_root.mkdir(parents=True, exist_ok=True)
        (cache_root / "faces.npy").write_bytes(b"face boxes")  # what Wav2Lip keeps between lines
        destination.write_bytes(b"talking:" + base.read_bytes())
        return {"total_seconds": 1, "frames": 30}
    return talk


def test_the_greeting_lip_syncs_the_idle_loop_after_it_is_made(tmp_path):
    calls, said = [], []
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "",
                            speak=lambda text: said.append(text) or b"RIFF-wav", talk=talking_stub(calls))
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image).get("greeting_state") == "ready")
    ready = motion.status(CONTACT, image)
    assert said == ["今天過得好嗎？有什麼想和我聊的嗎？"]
    assert calls == [{"audio": b"RIFF-wav", "base": ready["url"].removeprefix("/portrait-motion/"), "cache": f"{CONTACT}-lipsync", "start": 0}]
    name = ready["greeting"].removeprefix("/portrait-motion/")
    assert name.endswith("-greeting.mp4") and motion.video_path(name).read_bytes() == b"talking:video:synthetic portrait"


def test_a_loop_made_before_greetings_can_get_one_later(tmp_path):
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "")
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    assert motion.status(CONTACT, image)["greeting_state"] == "unavailable"  # no voice: nothing to say it with
    calls = []
    motion.speak, motion.talk = (lambda text: b"wav"), talking_stub(calls)
    assert motion.status(CONTACT, image)["greeting_state"] == "none"
    motion.start_greeting(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["greeting_state"] == "ready")
    assert calls[0]["base"].endswith(".mp4") and calls[0]["cache"] == f"{CONTACT}-lipsync"


def test_a_failed_greeting_leaves_the_idle_loop_and_deleting_removes_both(tmp_path):
    def broken(base, audio, destination, *, cache_root, start_frame=0):
        raise RuntimeError("model crashed")
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "",
                            speak=lambda text: b"wav", talk=broken)
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image).get("greeting_state") == "failed")
    status = motion.status(CONTACT, image)
    assert status["state"] == "ready" and "待機的動態照片不受影響" in status["greeting_error"]
    motion.talk = talking_stub([])
    motion.start_greeting(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["greeting_state"] == "ready")
    motion.remove(CONTACT)
    assert not [made for made in (tmp_path / "contacts").rglob("*") if made.is_file()]


def test_deleting_the_contact_while_the_greeting_renders_leaves_nothing(tmp_path):
    release = threading.Event()

    def slow_talk(base, audio, destination, *, cache_root, start_frame=0):
        release.wait(5)
        destination.write_bytes(b"talking")
        return {}
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "",
                            speak=lambda text: b"wav", talk=slow_talk)
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    motion.remove(CONTACT)
    release.set()
    wait_until(lambda: not any(thread.name.startswith("portrait") for thread in threading.enumerate()))
    assert not [made for made in (tmp_path / "contacts").rglob("*") if made.is_file()]


def test_a_new_photo_drops_the_old_lip_sync_cache(tmp_path):
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "",
                            speak=lambda text: b"wav", talk=talking_stub([]))
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image).get("greeting_state") == "ready")
    assert (tmp_path / "contacts" / "motion" / f"{CONTACT}-lipsync").is_dir()
    image.write_bytes(b"another portrait")
    motion.talk = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("stop before a new cache"))
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image).get("greeting_state") == "failed")
    assert not (tmp_path / "contacts" / "motion" / f"{CONTACT}-lipsync").exists()


def test_a_reply_is_mouthed_by_the_ready_loop_and_not_kept(tmp_path):
    calls = []
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "",
                            speak=lambda text: b"wav", talk=talking_stub(calls), lipsync=lambda: "")
    image = photo(tmp_path)
    with pytest.raises(KeyError):
        motion.say(CONTACT, image, b"reply wav")  # no loop yet
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image).get("greeting_state") == "ready")
    assert motion.status(CONTACT, image)["talking"] is True
    before = {made.name for made in (tmp_path / "contacts" / "motion").iterdir()}
    clip, frames = motion.say(CONTACT, image, b"reply wav", start_frame=60)
    assert clip == b"talking:video:synthetic portrait" and frames == 30
    assert calls[-1]["audio"] == b"reply wav" and calls[-1]["start"] == 60
    assert {made.name for made in (tmp_path / "contacts" / "motion").iterdir()} == before  # nothing saved


def test_replies_are_not_offered_without_a_voice_or_wav2lip(tmp_path):
    motion = PortraitMotion(tmp_path / "contacts", render=writes_framed_video, environment=lambda: "", lipsync=lambda: "")
    image = photo(tmp_path)
    motion.start(CONTACT, image)
    wait_until(lambda: motion.status(CONTACT, image)["state"] == "ready")
    assert motion.status(CONTACT, image)["talking"] is False  # no voice
    motion.speak = lambda text: b"wav"
    motion.lipsync = lambda: "Wav2Lip environment is missing"
    assert motion.status(CONTACT, image)["talking"] is False


def test_a_reply_is_cut_into_sentences_with_a_short_first_part():
    from app.reminiscence.server import reply_parts
    text = "好的。巷口的雜貨店一定有很多回憶。那時候你最常去買什麼？想多說一點嗎？我很想聽。"
    parts = reply_parts(text)
    assert "".join(parts) == text
    assert parts[0] == "好的。巷口的雜貨店一定有很多回憶。"  # a too-short opener joins the next sentence
    assert all(len(part) >= 6 for part in parts)
    assert reply_parts("沒有標點的一句話") == ["沒有標點的一句話"]
    assert reply_parts("第一句話說得長一點。\n\n第二句很長很長很長很長很長。") == ["第一句話說得長一點。", "第二句很長很長很長很長很長。"]
