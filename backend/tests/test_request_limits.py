"""Overload shedding and CORS headers on responses made by the middleware."""

import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as main_module
from app.http_controls import RequestControlsMiddleware


def _blocking_app(max_inflight: int):
    app = FastAPI()
    app.add_middleware(RequestControlsMiddleware, max_inflight=max_inflight)
    entered, release = threading.Event(), threading.Event()

    @app.get("/api/v1/slow")
    def slow():
        entered.set()
        release.wait(5)
        return {"ok": True}

    @app.get("/api/v1/fast")
    def fast():
        return {"ok": True}

    @app.get("/health/ready")
    def ready():
        return {"status": "ready"}

    return app, entered, release


def test_worker_answers_503_at_the_inflight_limit_and_recovers():
    app, entered, release = _blocking_app(max_inflight=1)
    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.get, "/api/v1/slow")
        assert entered.wait(5)
        rejected = client.get("/api/v1/fast")
        assert rejected.status_code == 503
        assert rejected.headers["Retry-After"] == "1"
        assert rejected.headers["X-Request-ID"]
        assert rejected.json()["error"]["code"] == "overloaded"
        # Health checks still answer while the API sheds load.
        assert client.get("/health/ready").status_code == 200
        release.set()
        assert first.result(5).status_code == 200
        # The slot is free again once the slow request has finished.
        assert client.get("/api/v1/fast").status_code == 200


def test_zero_turns_the_inflight_limit_off():
    app, entered, release = _blocking_app(max_inflight=0)
    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.get, "/api/v1/slow")
        assert entered.wait(5)
        assert client.get("/api/v1/fast").status_code == 200
        release.set()
        assert first.result(5).status_code == 200


def test_middleware_error_responses_carry_cors_headers():
    origin = main_module.settings.allowed_origins[0]
    with TestClient(main_module.app) as client:
        response = client.post(
            "/api/v1/auth/login",
            content=b"x" * (main_module.settings.max_request_body_bytes + 1),
            headers={"Origin": origin, "Content-Type": "application/json", "X-VoCare-CSRF": "1"},
        )
    assert response.status_code == 413
    # Without this header the browser hides the 413 message from the frontend.
    assert response.headers["access-control-allow-origin"] == origin
