"""Opt-in AI descriptions of 回憶時光 photos: consent, permission, and nothing saved until PATCH."""
from dataclasses import replace
from datetime import datetime, timezone

from fastapi.testclient import TestClient
import httpx
import pytest
from pydantic import ValidationError

import app.agent_client as agent
import app.main as main
from app.dependencies import get_current_user
from app.schemas import AuthUser, MemoryMomentRead, MemoryMomentUpdate
from app.services import AuthorizationError

PHOTO = b"\xff\xd8synthetic-jpeg"


@pytest.fixture
def gateway(monkeypatch):
    user = AuthUser(account_id=1, email="synthetic@example.com", name="測試長者", role="senior", profile_id=3,
                    is_active=True, email_verified=True, created_at=datetime.now(timezone.utc))
    state = {"image_status": "ready", "forbidden": False, "agent": (200, {"description": "  白色建築前有寬廣的廣場。 "}),
             "managed": [], "updates": []}

    class Service:
        def get_memory(self, current, memory_id, *, manage=False):
            state["managed"].append(manage)
            if state["forbidden"]:
                raise AuthorizationError("家人只能管理自己建立的回憶")
            ready = state["image_status"] == "ready"
            return {"id": memory_id, "senior_id": 3, "image_status": state["image_status"],
                    "storage_key": "memory-moments/3/photo.jpg" if ready else None, "image_mime_type": "image/jpeg" if ready else None}

        def update_memory(self, *args):
            state["updates"].append(args)

    class Storage:
        available = True

        def read_bytes(self, key):
            assert key == "memory-moments/3/photo.jpg"
            return PHOTO

    monkeypatch.setattr(main, "service", Service())
    monkeypatch.setattr(main, "memory_storage", Storage())
    settings = replace(main.settings, assistant_provider="agent", agent_url="https://agent.test",
                       agent_token="synthetic-test-secret-0123456789012345")
    monkeypatch.setattr(main, "settings", settings); monkeypatch.setattr(agent, "settings", settings)
    calls = []

    async def handle(request):
        calls.append(request)
        assert request.url.path == "/photo-description"
        assert request.headers["Authorization"] == "Bearer " + settings.agent_token
        status, body = state["agent"]
        return httpx.Response(status, json=body)

    original = httpx.AsyncClient
    monkeypatch.setattr(agent.httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    main.app.dependency_overrides[get_current_user] = lambda: user
    yield TestClient(main.app, headers={"X-VoCare-CSRF": "1"}), calls, state
    main.app.dependency_overrides.clear()


def describe(client, body=None):
    return client.post("/api/v1/memory-moments/5/visual-description", json={"consent": True} if body is None else body)


def test_the_stored_photo_goes_to_the_agent_only_with_consent_and_the_draft_is_not_saved(gateway):
    client, calls, state = gateway
    response = describe(client)
    assert response.status_code == 200, response.text
    assert response.json() == {"description": "白色建築前有寬廣的廣場。"}
    [sent] = calls
    assert sent.content == PHOTO and sent.headers["content-type"] == "image/jpeg"
    assert state["managed"] == [True] and state["updates"] == []


@pytest.mark.parametrize("body", [{}, {"consent": False}, {"consent": "true"}])
def test_without_ticking_consent_nothing_is_sent(gateway, body):
    client, calls, state = gateway
    assert describe(client, body).status_code == 422
    assert calls == [] and state["managed"] == []


def test_only_someone_who_may_edit_the_photo_can_ask(gateway):
    client, calls, state = gateway
    state["forbidden"] = True
    assert describe(client).status_code == 403
    assert calls == []


def test_a_photo_still_uploading_is_not_sent(gateway):
    client, calls, state = gateway
    state["image_status"] = "pending"
    assert describe(client).status_code == 409
    assert calls == []


@pytest.mark.parametrize(("agent_status", "status", "words"), [
    (422, 422, "無法可靠描述"), (503, 503, "暫時無法完成"), (413, 503, "暫時無法完成"),
])
def test_a_failed_description_says_so_and_leaves_the_photo_alone(gateway, agent_status, status, words):
    client, calls, state = gateway
    state["agent"] = (agent_status, {"detail": "agent detail stays private"})
    response = describe(client)
    assert response.status_code == status and words in response.json()["detail"]
    assert "agent detail" not in response.text and state["updates"] == []


def test_an_empty_draft_is_not_offered_as_a_description(gateway):
    client, calls, state = gateway
    state["agent"] = (200, {"description": "   "})
    assert describe(client).status_code == 422


def test_the_reviewed_text_is_saved_through_the_normal_edit():
    update = MemoryMomentUpdate.model_validate({"visual_description": "  白色建築前有寬廣的廣場。  "})
    assert update.model_dump(exclude_unset=True) == {"visual_description": "白色建築前有寬廣的廣場。"}
    assert MemoryMomentUpdate.model_validate({"visual_description": ""}).visual_description == ""
    with pytest.raises(ValidationError):
        MemoryMomentUpdate.model_validate({"visual_description": "字" * 1001})
    with pytest.raises(ValidationError):
        MemoryMomentUpdate.model_validate({"visual_description": None})
    assert "visual_description" in MemoryMomentRead.model_fields
