"""Synthetic E2E smoke of a running LOCAL album; never uses real family media.

This calls the existing cloud Agent. Add --voice to exercise cached local
Kokoro/Whisper models. Test records remain in the server's selected data dir.
"""

import argparse
import base64
from http.cookiejar import CookieJar
import io
import json
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPCookieProcessor
import uuid

from PIL import Image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5186")
    parser.add_argument("--voice", action="store_true")
    parser.add_argument("--general", action="store_true", help="verify general chat without any photo")
    parser.add_argument("--source-question", help="synthetic general health-education query; require numbered retrieved sources")
    args = parser.parse_args()
    parsed = urlsplit(args.url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("Smoke only supports the local loopback server")
    base = args.url.rstrip("/")
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    token = None

    def request(path, body=None, *, raw=None, media_type="application/json"):
        headers = {"Origin": base}
        data = None
        if body is not None or raw is not None:
            from app.reminiscence.setup import CLOUD_CONSENT_VERSION
            # This explicit smoke command sends synthetic test content only.
            headers.update({"Content-Type": media_type, "X-Album-Token": token, "X-VoCare-Cloud-Consent":CLOUD_CONSENT_VERSION})
            data = raw if raw is not None else json.dumps(body).encode()
        with opener.open(Request(base + path, data=data, headers=headers), timeout=180) as response:
            content = response.read()
            return json.loads(content) if "json" in response.headers.get("Content-Type", "") else content

    boot = request("/api/bootstrap")
    token = boot["token"]
    if args.general:
        initial = request("/api/conversation")
        body = {"text":"這是工程驗證故事，不是真實個人資料：我以前喜歡在院子裡種花。", "request_id":uuid.uuid4().hex}
        exchange = request("/api/chat", body)["exchange"]
        assert exchange["status"] == "completed" and exchange["photo_id"] is None
        assert request("/api/chat", body)["exchange"] == exchange
        detail = request("/api/conversation")
        assert len(detail["exchanges"]) == len(initial["exchanges"]) + 1
        assert detail["exchanges"][-1] == exchange
        assert request("/api/photos")["photos"] == boot["photos"]
        print("PASS general chat without photo / real Agent / idempotent retry / reload / unchanged album")
        if args.source_question:
            body = {"text":args.source_question, "request_id":uuid.uuid4().hex}
            cited = request("/api/chat", body)["exchange"]
            assert cited["route"] == "health_education" and cited["sources"], (cited["route"], cited["status"])
            assert [item["index"] for item in cited["sources"]] == list(range(1, len(cited["sources"])+1))
            assert all(item["url"].startswith(("https://", "http://")) for item in cited["sources"])
            assert request("/api/chat", body)["exchange"] == cited
            assert request("/api/conversation")["exchanges"][-1]["sources"] == cited["sources"]
            print("PASS real health retrieval / numbered source metadata / retry / source reload")
        if args.voice:
            audio = request(request("/api/speech", {"exchange_id":exchange["id"]})["audio_url"])
            assert audio.startswith(b"RIFF")
            assert request("/api/transcribe", raw=audio, media_type="audio/wav")["text"].strip()
            print("PASS general reply Kokoro WAV / local Whisper (synthetic audio)")
        return
    image = io.BytesIO()
    Image.new("RGB", (320, 240), "#b7c4a6").save(image, format="JPEG")
    photo = request("/api/photos", {
        "title": "工程驗證用合成照片", "place": "虛構測試場景",
        "notes": "這是工程驗證資料，不是真實長輩或家屬的照片。",
        "image_base64": base64.b64encode(image.getvalue()).decode(),
    })["photo"]
    path = "/api/photos/" + photo["id"]
    body = {"text": "這是測試故事：我小時候在老家門口種了一棵芒果樹，夏天會跟家人一起摘芒果。", "request_id": uuid.uuid4().hex}
    exchange = request(path + "/chat", body)["exchange"]
    assert exchange["status"] == "completed", exchange["status"]
    assert exchange["assistant_text"]
    retried = request(path + "/chat", body)["exchange"]
    assert retried["id"] == exchange["id"]
    saved = request(path + "/stories", {"title": "測試用芒果樹故事", "turn_ids": [exchange["id"]]})["story"]
    detail = request(path)
    assert saved["content"] == body["text"] and len(detail["exchanges"]) == 1
    assert len(detail["stories"]) == 1
    assert request(photo["image_url"]).startswith(b"\xff\xd8")
    print("PASS upload / real Agent / idempotent retry / save exact user quote / reload / private image")
    print("Synthetic Agent reply:", exchange["assistant_text"])
    if args.voice:
        audio_url = request("/api/speech", {"exchange_id": exchange["id"]})["audio_url"]
        audio = request(audio_url)
        assert audio.startswith(b"RIFF")
        transcript = request("/api/transcribe", raw=audio, media_type="audio/wav")["text"]
        assert transcript.strip()
        print("PASS local Kokoro WAV / local Whisper transcription (synthetic audio):", transcript)


if __name__ == "__main__":
    main()
