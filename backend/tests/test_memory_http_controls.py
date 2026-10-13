from dataclasses import replace
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from unittest.mock import patch

from app.config import settings
from app.http_controls import RequestControlsMiddleware


def test_only_exact_memory_upload_bypasses_generic_buffering_and_keeps_hard_length_limit():
    app = FastAPI()
    app.add_middleware(RequestControlsMiddleware)
    @app.put("/api/v1/memory-moments/{memory_id}/image")
    async def memory_upload(memory_id: int, request: Request):
        received = 0
        async for chunk in request.stream(): received += len(chunk)
        return {"received": received}
    @app.put("/api/v1/memory-moments/not-an-id/image-extra")
    async def unrelated(request: Request):
        return {"size": len(await request.body())}
    candidate = replace(settings, max_request_body_bytes=4, memory_image_max_bytes=8)
    with patch("app.http_controls.settings", candidate), TestClient(app) as client:
        assert client.put("/api/v1/memory-moments/12/image", content=b"12345678").json() == {"received": 8}
        assert client.put("/api/v1/memory-moments/12/image", content=b"123456789").status_code == 413
        assert client.put("/api/v1/memory-moments/not-an-id/image-extra", content=b"12345").status_code == 413
