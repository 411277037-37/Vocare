"""A stand-in for Simli's face API, for checking the trial page without using a real face slot.

    python scripts/liveavatar_trial/fake_simli.py <log file> [paid]
    SIMLI_API_BASE=http://127.0.0.1:5213 .venv-companion/bin/python scripts/liveavatar_trial/trial.py --port 5211

Without "paid" it behaves like the free plan as seen on 2026-10-21: no Trinity-1 slot (403), so the
page falls back to Trinity-2. With "paid" Trinity-1 is accepted. Preprocess answers with a small grey
PNG so the page can show it; every request is written to the log.
"""

import json
import struct
import sys
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = open(sys.argv[1], "w")
PAID = len(sys.argv) > 2 and sys.argv[2] == "paid"
polls = {"n": 0}


def grey_png(size: int = 96) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + bytes([150]) * size for _ in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _out(self, code, body, kind="application/json", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        print("POST", self.path, "key" if self.headers.get("x-simli-api-key") else "NOKEY",
              "target-ratio=" + str(self.headers.get("target-ratio")), self.headers.get("Content-Type", "")[:30],
              len(body), file=LOG, flush=True)
        trinity1 = "GSA_1.0" in self.path
        if trinity1 and not PAID:
            self._out(403, b"{\"detail\":\"no face slot\"}")
        elif self.path.startswith("/faces/trinity/preprocess"):
            self._out(200, grey_png(), "image/png", {"TARGET-RATIO": "1.85", "warnings": json.dumps(["lighting is a little dark"])})
        elif self.path.startswith("/faces/trinity"):
            self._out(200, json.dumps({"message": "queued, position 1", "face_id": "face-test-1234", "warnings": []}).encode())

    def do_GET(self):
        print("GET", self.path, file=LOG, flush=True)
        polls["n"] += 1
        state = "pending" if polls["n"] < 3 else "completed"
        self._out(200, json.dumps({"status": state, "queue_position": 1 if state == "pending" else -1, "face_id": "face-test-1234"}).encode())


ThreadingHTTPServer(("127.0.0.1", 5213), H).serve_forever()
