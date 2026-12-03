import base64
from dataclasses import replace
from io import BytesIO
from unittest.mock import Mock
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app import main, medication_document_review as review
from app.schemas import MedicationDocumentDraft


@pytest.fixture
def endpoint(monkeypatch):
    viewer = SimpleNamespace(account_id=42, session_id=None)
    authorize = Mock()
    result = MedicationDocumentDraft(
        schema_version=1, image="document.png", document_type="unknown",
        classification={"reason": "synthetic", "sources": []},
        suggested_purpose=None, requires_confirmation=True, manual_entry_allowed=True,
        medications=[], prescription=None, warnings=[], ocr_lines=[],
        corroborating_ocr_lines=[], unassigned_source_line_indices=[],
    )
    analyze = Mock(return_value=result)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user, lambda: viewer)
    monkeypatch.setattr(main, "service", Mock(authorize_senior_access=authorize))
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_draft_enabled=True))
    monkeypatch.setattr(review, "analyze_document_draft", analyze)
    from uuid import uuid4
    from datetime import datetime, timezone
    monkeypatch.setattr(main, "review_store", Mock(issue=Mock(return_value={
        "draft_id": uuid4(), "expires_at": datetime.now(timezone.utc), "revision": 1, "row_ids": {},
    })))
    request = {"senior_id": 3, "image_data_url": "data:image/png;base64," + "A" * 128}
    client = TestClient(main.app)

    def post():
        return client.post("/api/v1/medications/document-draft", json=request)

    return post, authorize, analyze, viewer


def test_authorized_draft_does_not_write(endpoint):
    post, authorize, analyze, viewer = endpoint
    response = post()
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["confirmed_purpose"] is None
    assert response.json()["medications"] == []
    assert authorize.call_count == 2
    authorize.assert_called_with(viewer, 3, "health", "medications")
    analyze.assert_called_once()
    assert len(main.service.mock_calls) == 2


@pytest.mark.parametrize("revoke_during_inference", [False, True])
def test_denied_access_never_returns_draft(endpoint, revoke_during_inference):
    post, authorize, analyze, _ = endpoint
    denial = HTTPException(403)
    authorize.side_effect = [None, denial] if revoke_during_inference else denial
    assert post().status_code == 403
    assert analyze.call_count == int(revoke_during_inference)


def test_disabled_skips_inference(endpoint, monkeypatch):
    post, _, analyze, _ = endpoint
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_draft_enabled=False))
    assert post().status_code == 503
    analyze.assert_not_called()


@pytest.mark.parametrize(("error", "status"), [(ValueError("invalid"), 400), (review.DraftUnavailable("unavailable"), 503)])
def test_inference_error_is_recoverable(endpoint, error, status):
    post, _, analyze, _ = endpoint
    analyze.side_effect = error
    assert post().status_code == status


def test_full_decode_orientation_metadata_and_corrupt_image(tmp_path):
    output = tmp_path / "upload.png"
    image = Image.new("RGB", (40, 20), "white")
    exif = image.getexif()
    exif[274] = 6
    jpeg = BytesIO()
    image.save(jpeg, format="JPEG", exif=exif)
    review._prepare_image("data:image/jpeg;base64," + base64.b64encode(jpeg.getvalue()).decode(), output)
    with Image.open(output) as prepared:
        assert prepared.size == (20, 40)
        assert not prepared.getexif()
    with pytest.raises(ValueError):
        review._prepare_image("data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + b"invalid" * 20).decode(), output)


def test_unauthenticated_request_does_not_start_inference(monkeypatch):
    analyze = Mock()
    monkeypatch.setattr(review, "analyze_document_draft", analyze)
    response = TestClient(main.app).post("/api/v1/medications/document-draft", json={
        "senior_id": 3, "image_data_url": "data:image/png;base64," + "A" * 128,
    })
    assert response.status_code == 401
    analyze.assert_not_called()
