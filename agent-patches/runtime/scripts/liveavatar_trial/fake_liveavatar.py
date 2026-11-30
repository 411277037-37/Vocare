"""Fake LiveAvatar API + event WebSocket for checking trial.py's requests and messages."""
import asyncio, json, threading, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import websockets
LOG = open(sys.argv[1], "w")
def log(*a): print(*a, file=LOG, flush=True)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        log("HTTP", self.path, "x-api-key" if self.headers.get("X-API-KEY") else "", "bearer" if self.headers.get("Authorization", "").startswith("Bearer ") else "", json.dumps(body))
        data = {"/v1/sessions/token": {"session_id": "s-1", "session_token": "tok"},
                "/v1/sessions/start": {"session_id": "s-1", "livekit_url": "wss://fake.livekit", "livekit_client_token": "client", "ws_url": "ws://127.0.0.1:5212/events", "max_session_duration": 60},
                "/v1/sessions/stop": {}}.get(self.path)
        out = json.dumps({"code": 100, "message": "Success", "data": data}).encode()
        self.send_response(200 if data is not None else 404); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
async def events(ws):
    await ws.send(json.dumps({"type": "session.state_updated", "event_id": "e0", "source_event_id": None, "state": "connected"}))
    async for raw in ws:
        m = json.loads(raw); size = len(m.get("audio", "")); m.pop("audio", None)
        log("WS", json.dumps(m), "audio_b64_chars=%d" % size)
        if m["type"] == "agent.speak" and "event_id" in m:
            await ws.send(json.dumps({"type": "agent.speak_started", "event_id": "e1", "source_event_id": m["event_id"]}))
async def main():
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 5211), H).serve_forever, daemon=True).start()
    async with websockets.serve(events, "127.0.0.1", 5212):
        await asyncio.Future()
asyncio.run(main())
