"""Film-style captions: a reply cut into lines that are said and shown one at a time."""

import asyncio
import io
from types import SimpleNamespace
import wave

import numpy as np

from app.reminiscence.captions import CAPTION_MAX, reply_parts
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_reminiscence import result


def test_sentences_are_lines_and_the_words_never_change():
    text = "好的。巷口的雜貨店一定有很多回憶。那時候你最常去買什麼？想多說一點嗎？"
    parts = reply_parts(text)
    assert "".join(parts) == text
    assert parts[0] == "好的。巷口的雜貨店一定有很多回憶。"  # a too-short opener joins the next line
    assert parts[1:] == ["那時候你最常去買什麼？", "想多說一點嗎？"]


def test_a_long_sentence_is_cut_after_its_commas():
    text = ("先休息一下，或許喝點溫水、放鬆一下頭部也會有幫助，如果疼痛一直持續或越來越厲害，"
            "建議儘快諮詢醫療專業人員，讓醫師幫你檢查清楚。祝你快點好起來。")
    parts = reply_parts(text)
    assert "".join(parts) == text
    assert all(len(part) <= CAPTION_MAX for part in parts)
    assert all(part.endswith(("，", "、", "。")) for part in parts)
    assert len(parts) >= 4


def test_a_long_sentence_without_commas_stays_whole():
    text = "這是一句沒有任何逗號而且非常非常非常非常非常非常非常非常非常非常長的句子。"
    assert len(text) > CAPTION_MAX
    assert reply_parts(text) == [text]


def test_line_breaks_and_spaces_between_sentences():
    assert reply_parts("第一句話說得長一點。\n\n第二句很長很長很長很長很長。") == ["第一句話說得長一點。", "第二句很長很長很長很長很長。"]
    assert reply_parts("今天天氣很好。 我們出去走走吧。") == ["今天天氣很好。", "我們出去走走吧。"]
    assert reply_parts("沒有標點的一句話") == ["沒有標點的一句話"]


def test_the_reply_audio_says_the_lines_in_order_and_says_where_each_one_is(tmp_path):
    store = PhotoStore(tmp_path / "data"); store.initialize()
    runtime = AlbumRuntime(store, voice_enabled=True)
    said = []

    async def render(text):
        said.append(text)
        return SimpleNamespace(samples=np.full(2400 * len(text), 0.1, dtype=np.float32), sample_rate=24000)
    runtime.tts = SimpleNamespace(render_audio=render, close=lambda: None)
    exchange = store.record(None, "合成的問題", "caption-request", result(text="好的。巷口的雜貨店一定有很多回憶。那時候你最常去買什麼？"))
    url, segments = asyncio.run(runtime.speech_with_captions(exchange["id"]))
    assert said == [segment["text"] for segment in segments] == reply_parts(exchange["spoken_text"])
    for line, segment in zip(said, segments):
        assert abs((segment["end"] - segment["start"]) - 0.1 * len(line)) < 1e-6
    assert segments[0]["start"] == 0
    assert all(abs(after["start"] - before["end"] - 0.12) < 1e-6 for before, after in zip(segments, segments[1:]))
    with wave.open(io.BytesIO(runtime.audio[url.split("/")[-1].removesuffix(".wav")])) as wav:
        assert abs(wav.getnframes() / wav.getframerate() - segments[-1]["end"]) < 1e-3
        rate = wav.getframerate()
        frames = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    for before, after in zip(segments, segments[1:]):
        start = round(before["end"] * rate)
        end = round(after["start"] * rate)
        assert frames[start - 1] and frames[end]
        assert np.all(frames[start:end] == 0)
    assert asyncio.run(runtime.speech(exchange["id"])).startswith("/audio/")


def test_list_markers_are_layout_not_words():
    text = "血壓偏高時，先從生活方式調整做起：  \n- 盡量減輕體重。  \n- 限制每日鹽攝取量。\n1. 每週規律運動三次。"
    parts = reply_parts(text)
    assert parts == ["血壓偏高時，先從生活方式調整做起：", "盡量減輕體重。", "限制每日鹽攝取量。", "每週規律運動三次。"]
    assert reply_parts("氣溫 -5 度要保暖。") == ["氣溫 -5 度要保暖。"]  # not at a line start: kept


def test_list_items_joined_into_one_spoken_line_still_break_apart():
    # build_spoken_text joins the reply's lines with spaces, so the markers no longer start a line.
    spoken = "血壓偏高時，先從生活方式調整做起： - 盡量減輕體重，若超重或肥胖，每減 10 公斤可降低收縮壓。 - 限制每日鹽攝取量。"
    parts = reply_parts(spoken)
    assert parts[0] == "血壓偏高時，先從生活方式調整做起："
    assert parts[1].startswith("盡量減輕體重，") and parts[-1] == "限制每日鹽攝取量。"
    assert not any(" - " in part or part.startswith("-") for part in parts)



def test_reply_audio_answers_byte_ranges_for_safari(tmp_path, monkeypatch):
    import http.client
    from threading import Thread
    from app.reminiscence import anam, setup
    from app.reminiscence.server import AlbumServer
    monkeypatch.setattr(setup, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("ANAM_API_KEY", raising=False)
    monkeypatch.setattr(anam, "PROJECT_ENV", tmp_path / ".env")
    store = PhotoStore(tmp_path / "data"); store.initialize()
    runtime = AlbumRuntime(store, voice_enabled=False)
    runtime.audio["a" * 32] = b"RIFF" + bytes(range(96))
    loop = asyncio.new_event_loop(); server = AlbumServer(0, runtime, loop)
    worker = Thread(target=loop.run_forever); web = Thread(target=server.serve_forever)
    worker.start(); web.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        connection.request("GET", "/api/bootstrap"); response = connection.getresponse(); response.read()
        cookie = response.getheader("Set-Cookie").split(";", 1)[0]
        connection.request("GET", f"/audio/{'a' * 32}.wav", headers={"Cookie": cookie})
        whole = connection.getresponse(); body = whole.read()
        assert whole.status == 200 and len(body) == 100 and whole.getheader("Accept-Ranges") == "bytes"
        connection.request("GET", f"/audio/{'a' * 32}.wav", headers={"Cookie": cookie, "Range": "bytes=4-9"})
        part = connection.getresponse(); body = part.read()
        assert part.status == 206 and body == bytes(range(6)) and part.getheader("Content-Range") == "bytes 4-9/100"
        connection.close()
    finally:
        server.shutdown(); web.join(3); server.server_close(); server.execute(runtime.close())
        loop.call_soon_threadsafe(loop.stop); worker.join(3); loop.close()
