"""A stand-in for Anam's REST API, for checking the trial page before there is a real ANAM_API_KEY.

    python scripts/liveavatar_trial/fake_anam.py <log file>
    ANAM_API_BASE=http://127.0.0.1:5214 ANAM_API_KEY=fake ANAM_AVATAR_FILE=<temp file> \\
        .venv-companion/bin/python scripts/liveavatar_trial/trial.py --port 5212

It answers POST /v1/avatars, GET /v1/avatars/{id} (still preparing on the first read, ready after) and
POST /v1/auth/session-token, and logs each request with the fields that matter. The live video itself
comes from Anam's real servers through their SDK, so it cannot be faked here: with the fake token the
page's "開始" fails, which checks the error path.
"""

import json
import re
import struct
import sys
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = open(sys.argv[1], "w")
reads: dict[str, int] = {}


def grey_png(size: int = 96) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + bytes([170]) * size for _ in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _out(self, code, body, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        auth = "bearer" if self.headers.get("Authorization", "").startswith("Bearer ") else "NOAUTH"
        if self.path == "/v1/avatars":
            fields = re.findall(rb'name="([^"]+)"', body)
            model = re.search(rb'name="avatarModel"\r\n\r\n([^\r]*)', body)
            print("POST /v1/avatars", auth, "fields=" + ",".join(f.decode() for f in fields),
                  "model=" + (model.group(1).decode() if model else "-"), len(body), file=LOG, flush=True)
            avatar_id = str(uuid.uuid4())
            self._out(200, json.dumps({"id": avatar_id, "displayName": "test"}).encode())
        elif self.path == "/v1/auth/session-token":
            config = json.loads(body)
            print("POST /v1/auth/session-token", auth, json.dumps(config, ensure_ascii=False), file=LOG, flush=True)
            self._out(200, json.dumps({"sessionToken": "fake-session-token"}).encode())
        else:
            self._out(404, b"{}")

    def do_GET(self):
        print("GET", self.path, file=LOG, flush=True)
        if self.path == "/image.png":
            self._out(200, grey_png(), "image/png")
            return
        avatar_id = self.path.rsplit("/", 1)[-1]
        reads[avatar_id] = reads.get(avatar_id, 0) + 1
        ready = reads[avatar_id] > 1
        self._out(200, json.dumps({"id": avatar_id, "displayName": "test", "imageUrl": "http://127.0.0.1:5214/image.png",
                                   "videoUrl": "http://127.0.0.1:5214/idle.mp4" if ready else None}).encode())


ThreadingHTTPServer(("127.0.0.1", 5214), H).serve_forever()
