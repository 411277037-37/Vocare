"""OCR recognition history: durable, photo-free, creator-scoped, and never a path to resubmit a stale draft."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app import main, medication_document_review as ocr, medication_submission as submit
from app.database import create_database_engine, transaction
from app.medication_document_review import history_differences
from app.models import (FamilyMember, MedicationOcrHistory, MedicationReviewDraft, Senior, SeniorFamilyLink,
                        UserAccount)
from app.schemas import MedicationDocumentDraft

PATH = "/api/v1/medications/document-draft"
SENIOR, OTHER_SENIOR = 51, 52
FAMILY, OTHER_FAMILY, NO_HEALTH, SENIOR_ACCOUNT = 520, 521, 522, 523
HISTORY = f"/api/v1/seniors/{SENIOR}/medication-ocr-history"
PHOTO = "data:image/png;base64," + "A" * 128


@pytest.fixture(scope="module")
def database():
    url = os.getenv("VOCARE_MED_REVIEW_TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires isolated, migrated PostgreSQL")
    parsed = make_url(url)
    assert parsed.get_backend_name() == "postgresql" and parsed.database.endswith("_test")
    engine = create_database_engine(url)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    with transaction(factory) as db:
        for senior in (SENIOR, OTHER_SENIOR):
            db.add(Senior(id=senior, name="虛構長者"))
        for profile in (510, 511, 512):
            db.add(FamilyMember(id=profile, name="虛構家屬", relationship_label="家屬"))
        db.flush()
        for account, profile, health in ((FAMILY, 510, True), (OTHER_FAMILY, 511, True), (NO_HEALTH, 512, False)):
            db.add(UserAccount(id=account, email=f"ocr-history-{account}@example.com", password_hash="synthetic",
                               role="family", family_member_id=profile))
            db.add(SeniorFamilyLink(senior_id=SENIOR, family_member_id=profile, can_view_health=health))
        db.add(UserAccount(id=SENIOR_ACCOUNT, email="ocr-history-senior@example.com", password_hash="synthetic",
                           role="senior", senior_id=SENIOR))
    try:
        yield factory
    finally:
        cleanup(factory)
        with transaction(factory) as db:
            db.execute(text("DELETE FROM user_accounts WHERE id IN (520, 521, 522, 523)"))
            db.execute(text("DELETE FROM senior_family_links WHERE senior_id IN (51, 52)"))
            db.execute(text("DELETE FROM family_members WHERE id IN (510, 511, 512)"))
            db.execute(text("DELETE FROM seniors WHERE id IN (51, 52)"))
        engine.dispose()


def field(value, *, raw=None):
    evidence = [{"view": "original", "source_line_index": 0, "raw_text": raw or str(value),
                 "polygon": [[0, 0], [9, 0], [9, 9], [0, 9]], "confidence": 0.71}]
    return {"candidate_value": value, "confirmation_status": "pending", "status": "extracted",
            "candidates": [{"value": value, "confidence": 0.71, "sources": evidence}]}


RAW_LINES = ["姓名：王小明", "身分證 A123456789", "虛構藥甲 5mg 每日兩次", "A123456789 0912-345-678 虛構藥乙",
             "卡號 1234567890123"]


def synthetic_draft(document_type="medication_bag"):
    lines = [{"view": "original", "source_line_index": i, "raw_text": text,
              "polygon": [[0, 0], [9, 0], [9, 9], [0, 9]], "confidence": 0.88} for i, text in enumerate(RAW_LINES)]
    return MedicationDocumentDraft(
        schema_version=1, image="data:image/png;base64,SECRETPHOTO", document_type=document_type,
        classification={"reason": "synthetic", "sources": []}, suggested_purpose="medication_management",
        requires_confirmation=True, manual_entry_allowed=True,
        medications=[{"row_id": 1, "fields": {"name": field("虛構藥甲"), "strength": field("5 mg"),
                                              "dosage": field("1 錠"), "duration": field(7)}},
                     {"row_id": 2, "fields": {"name": field("虛構藥乙"), "dosage": field("2 錠")}}],
        prescription=None, warnings=["unconfirmed_table_row"], ocr_lines=lines, corroborating_ocr_lines=[],
        unassigned_source_line_indices=[],
    )


@pytest.fixture
def client(monkeypatch, database):
    actor = SimpleNamespace(account_id=FAMILY, session_id=None)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user, lambda: actor)
    monkeypatch.setattr(main, "service", Mock(authorize_senior_access=Mock()))
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_draft_enabled=True,
                                                  medication_submit_enabled=True))
    monkeypatch.setattr(main, "review_store", submit.ReviewStore(database))
    kind = {"value": "medication_bag"}
    monkeypatch.setattr(ocr, "analyze_document_draft", lambda _: synthetic_draft(kind["value"]))
    yield SimpleNamespace(http=TestClient(main.app), actor=actor, factory=database, kind=kind)
    cleanup(database)


def cleanup(factory):
    # Other suites share this database and assert global medication counts, so leave nothing behind.
    with transaction(factory) as db:
        for statement in (
            "DELETE FROM medication_records WHERE medication_id IN (SELECT id FROM medications WHERE senior_id IN (51, 52))",
            "DELETE FROM medications WHERE senior_id IN (51, 52)",
            "DELETE FROM medication_review_submissions WHERE senior_id IN (51, 52)",
            "DELETE FROM medication_review_drafts WHERE senior_id IN (51, 52)",
            "DELETE FROM medication_ocr_history WHERE senior_id IN (51, 52)",
        ):
            db.execute(text(statement))


def recognize(env, **extra):
    response = env.http.post(PATH, json={"senior_id": SENIOR, "image_data_url": PHOTO, **extra})
    assert response.status_code == 200, response.text
    return response.json()["review"]


def reviewed_rows(reference):
    ids = reference["row_ids"]
    base = {"strength": None, "frequency": None, "route": None, "duration": None, "quantity": None,
            "course_start": None, "course_end": None, "reminder_times": []}
    return [
        {"row_id": ids["1"], "kind": "ocr", "origin_row_id": None,
         "values": {**base, "name": "虛構藥甲", "strength": "10 mg", "dosage": "1 錠", "duration": 7}},
        {"row_id": str(uuid4()), "kind": "manual", "origin_row_id": None,
         "values": {**base, "name": "人工新增藥", "dosage": "1 錠"}},
    ]


def confirm(env, reference, rows, key="history-confirm-1"):
    request = {"senior_id": SENIOR, "draft_id": reference["draft_id"], "schema_version": 1,
               "revision": reference["revision"], "idempotency_key": key}
    response = env.http.post(f"{PATH}/confirm", json={
        **request, "purpose": "medication_management", "medication_rows": rows, "pickup": None,
        "document_check": {"actual_count": len(rows), "dosage_units": {row["row_id"]: "錠" for row in rows}}})
    assert response.status_code == 200, response.text
    return request, response.json()


def expire(env, draft_id):
    with transaction(env.factory) as db:
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.execute(update(MedicationReviewDraft).where(MedicationReviewDraft.id == UUID(draft_id)).values(expires_at=past))
        db.execute(update(MedicationOcrHistory).where(MedicationOcrHistory.id == UUID(draft_id)).values(expires_at=past))


def test_recognition_is_recorded_without_photo_or_coordinates(client):
    reference = recognize(client)
    listing = client.http.get(HISTORY)
    assert listing.status_code == 200 and listing.headers["cache-control"] == "no-store"
    [item] = listing.json()["items"]
    assert item["id"] == reference["draft_id"] and item["status"] == "recognized"
    assert item["document_type"] == "medication_bag" and item["medication_count"] == 2
    assert item["creator_role"] == "family" and item["result"] is None
    detail = client.http.get(f"{HISTORY}/{reference['draft_id']}").json()
    assert [row["fields"]["name"] for row in detail["original"]["rows"]] == ["虛構藥甲", "虛構藥乙"]
    assert detail["original"]["rows"][0]["fields"]["duration"] == "7"
    assert "ocr_lines" not in detail["original"] and detail["original"]["ocr_line_count"] == 5
    assert [line["text"] for line in detail["raw_ocr"]] == [
        "〔個資已遮蔽〕", "〔個資已遮蔽〕", "虛構藥甲 5mg 每日兩次", "〔證號〕 〔電話〕 虛構藥乙", "〔個資已遮蔽〕"]
    expires = datetime.fromisoformat(detail["raw_ocr_expires_at"]) - datetime.fromisoformat(detail["recognized_at"])
    assert timedelta(days=7) - timedelta(seconds=5) < expires <= timedelta(days=7)
    with transaction(client.factory) as db:
        stored = db.scalar(text("SELECT row_to_json(h)::text FROM medication_ocr_history h WHERE id = :id"),
                           {"id": reference["draft_id"]})
    for secret in ("SECRETPHOTO", "data:image", "polygon", "王小明", "A123456789", "0912", "1234567890123"):
        assert secret not in stored, secret


def test_corrections_are_diffed_and_saved_result_survives_draft_cleanup(client):
    reference = recognize(client)
    rows = reviewed_rows(reference)
    request, receipt = confirm(client, reference, rows)
    detail = client.http.get(f"{HISTORY}/{reference['draft_id']}").json()
    assert detail["status"] == "confirmed" and detail["confirmed_count"] == 2
    changes = {item["change"]: item for item in detail["differences"]}
    assert changes["modified"]["fields"] == [{"field": "strength", "ocr": "5 mg", "confirmed": "10 mg"}]
    assert changes["added"]["fields"][0] == {"field": "name", "ocr": None, "confirmed": "人工新增藥"}
    assert {"field": "name", "ocr": "虛構藥乙", "confirmed": None} in changes["removed"]["fields"]
    assert detail["changed_count"] == 3

    plan = client.http.post(f"{PATH}/dry-run", json={**request, **receipt, "idempotency_key": "history-dry-1"})
    assert plan.status_code == 200 and plan.json()["can_submit"], plan.text
    payload = {**request, **receipt, "plan_id": plan.json()["plan_id"], "idempotency_key": "history-submit-1"}
    assert client.http.post(f"{PATH}/submit", json=payload).status_code == 200

    expire(client, reference["draft_id"])
    assert submit.ReviewStore(client.factory).purge_expired() >= 1
    with transaction(client.factory) as db:
        assert db.get(MedicationReviewDraft, UUID(reference["draft_id"])) is None
    # A new login of the same account still sees the summary after the draft is gone.
    client.actor.session_id = None
    [item] = client.http.get(HISTORY).json()["items"]
    assert item["status"] == "saved" and item["result"] == {
        "kind": "medications", "medication_count": 2, "prescription_saved": False}
    detail = client.http.get(f"{HISTORY}/{reference['draft_id']}").json()
    assert detail["differences"] and detail["original"]["rows"]


def test_expired_draft_is_marked_and_cannot_be_confirmed_or_submitted(client):
    reference = recognize(client)
    request, receipt = confirm(client, reference, reviewed_rows(reference))
    plan = client.http.post(f"{PATH}/dry-run", json={**request, **receipt, "idempotency_key": "history-dry-2"})
    stale = {**request, **receipt, "plan_id": plan.json()["plan_id"], "idempotency_key": "history-submit-2"}
    expire(client, reference["draft_id"])
    assert client.http.get(HISTORY, params={"status": "expired"}).json()["total"] == 1
    assert client.http.post(f"{PATH}/submit", json=stale).status_code == 410
    assert client.http.post(f"{PATH}/confirm", json={
        **request, "revision": receipt["revision"], "idempotency_key": "history-confirm-again",
        "purpose": "medication_management", "medication_rows": reviewed_rows(reference), "pickup": None,
    }).status_code == 410
    submit.ReviewStore(client.factory).purge_expired()
    assert client.http.post(f"{PATH}/submit", json=stale).status_code == 404
    [item] = client.http.get(HISTORY).json()["items"]
    assert item["status"] == "expired" and item["result"] is None


def test_reocr_marks_previous_entry_superseded(client):
    first = recognize(client)
    second = recognize(client, replaces_draft_id=first["draft_id"])
    items = {item["id"]: item for item in client.http.get(HISTORY).json()["items"]}
    assert items[first["draft_id"]]["status"] == "superseded"
    assert items[first["draft_id"]]["superseded_by"] == second["draft_id"]
    assert items[second["draft_id"]]["status"] == "recognized"
    assert client.http.get(HISTORY, params={"status": "superseded"}).json()["total"] == 1


def test_manual_drafts_and_other_accounts_are_not_listed(client):
    assert client.http.post(f"{PATH}/manual", json={"senior_id": SENIOR}).status_code == 200
    reference = recognize(client)
    assert client.http.get(HISTORY).json()["total"] == 1
    client.actor.account_id = OTHER_FAMILY
    assert client.http.get(HISTORY).json() == {"items": [], "total": 0, "limit": 50, "offset": 0}
    assert client.http.get(f"{HISTORY}/{reference['draft_id']}").status_code == 404
    client.actor.account_id = NO_HEALTH
    assert client.http.get(HISTORY).status_code == 403
    client.actor.account_id = FAMILY
    with transaction(client.factory) as db:
        db.get(SeniorFamilyLink, (SENIOR, 510)).can_view_health = False
    try:
        assert client.http.get(HISTORY).status_code == 403
        assert client.http.get(f"{HISTORY}/{reference['draft_id']}").status_code == 403
    finally:
        with transaction(client.factory) as db:
            db.get(SeniorFamilyLink, (SENIOR, 510)).can_view_health = True
    assert client.http.get(f"/api/v1/seniors/{OTHER_SENIOR}/medication-ocr-history").status_code == 403


def test_senior_account_history_and_filters(client):
    client.actor.account_id = SENIOR_ACCOUNT
    bag = recognize(client)
    client.kind["value"] = "prescription"
    rx = recognize(client)
    with transaction(client.factory) as db:
        db.execute(update(MedicationOcrHistory).where(MedicationOcrHistory.id == UUID(bag["draft_id"]))
                   .values(recognized_at=datetime(2026, 11, 1, 1, 0, tzinfo=timezone.utc)))
    everything = client.http.get(HISTORY).json()
    assert everything["total"] == 2 and {item["creator_role"] for item in everything["items"]} == {"senior"}
    assert everything["items"][0]["id"] == rx["draft_id"]  # newest first
    assert [i["id"] for i in client.http.get(HISTORY, params={"document_type": "prescription"}).json()["items"]] \
        == [rx["draft_id"]]
    # 2026-11-01 01:00 UTC is 09:00 in Taipei: inside a single-day Taipei filter.
    day = client.http.get(HISTORY, params={"date_from": "2026-11-01", "date_to": "2026-11-01"}).json()
    assert [item["id"] for item in day["items"]] == [bag["draft_id"]]
    assert client.http.get(HISTORY, params={"date_from": "2026-11-02", "date_to": "2026-11-01"}).status_code == 422
    assert client.http.get(HISTORY, params={"status": "deleted"}).status_code == 422
    assert client.http.get(HISTORY, params={"limit": 1}).json()["items"].__len__() == 1


def test_history_differences_handle_pickup_and_unconfirmed():
    original = {"rows": [], "prescription": {"issued_date": "2026-11-01", "pickup_count": "3"}}
    assert history_differences(original, None) == []
    changes = history_differences(original, {"rows": [], "pickup": {"issued_date": "2026-11-01", "pickup_count": "2"}})
    assert changes == [{"position": None, "row_id": None, "change": "modified", "section": "pickup",
                        "fields": [{"field": "pickup_count", "ocr": "3", "confirmed": "2"}]}]
    assert json.dumps(changes, ensure_ascii=False)


def test_raw_ocr_expires_and_purge_keeps_summary_and_corrections(client):
    reference = recognize(client)
    confirm(client, reference, reviewed_rows(reference))
    with transaction(client.factory) as db:
        db.execute(update(MedicationOcrHistory).where(MedicationOcrHistory.id == UUID(reference["draft_id"]))
                   .values(raw_ocr_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    detail = client.http.get(f"{HISTORY}/{reference['draft_id']}").json()
    assert detail["raw_ocr"] is None and detail["raw_ocr_expires_at"] is None  # hidden even before the purge job
    assert ocr.purge_expired_raw_ocr(client.factory) >= 1
    with transaction(client.factory) as db:
        entry = db.get(MedicationOcrHistory, UUID(reference["draft_id"]))
        assert entry.raw_ocr is None and entry.raw_ocr_expires_at is None
    detail = client.http.get(f"{HISTORY}/{reference['draft_id']}").json()
    assert detail["status"] == "confirmed" and detail["changed_count"] == 3
    assert detail["original"]["rows"][0]["fields"]["name"] == "虛構藥甲"


def test_zero_retention_never_stores_raw_text(client, monkeypatch):
    monkeypatch.setattr(ocr, "settings", replace(ocr.settings, medication_ocr_raw_retention_days=0))
    reference = recognize(client)
    with transaction(client.factory) as db:
        entry = db.get(MedicationOcrHistory, UUID(reference["draft_id"]))
        assert entry.raw_ocr is None and entry.raw_ocr_expires_at is None
        assert entry.original["rows"][0]["fields"]["strength"] == "5 mg"


def test_deidentify_line_masks_identifiers_without_hiding_medication_text():
    assert ocr.deidentify_line("Amlodipine 5mg 1# QD") == "Amlodipine 5mg 1# QD"
    assert ocr.deidentify_line("Patient: CHEN") == "〔個資已遮蔽〕"
    assert ocr.deidentify_line("聯絡 (02)2345-6789 / a.b@example.com") == "聯絡 〔電話〕 / 〔電子郵件〕"
    assert ocr.deidentify_line("2026/11/30 7天份") == "2026/11/30 7天份"
    assert ocr.deidentify_line("") == ""


def test_cancel_records_history_drops_raw_text_and_blocks_the_draft(client):
    reference = recognize(client)
    request, receipt = confirm(client, reference, reviewed_rows(reference))
    plan = client.http.post(f"{PATH}/dry-run", json={**request, **receipt, "idempotency_key": "cancel-dry-1"}).json()
    stale = {**request, **receipt, "plan_id": plan["plan_id"], "idempotency_key": "cancel-submit-1"}
    body = {"senior_id": SENIOR, "draft_id": reference["draft_id"]}
    client.actor.account_id = OTHER_FAMILY
    assert client.http.post(f"{PATH}/cancel", json=body).status_code == 404
    client.actor.account_id = NO_HEALTH
    assert client.http.post(f"{PATH}/cancel", json=body).status_code == 403
    client.actor.account_id = FAMILY
    cancelled = client.http.post(f"{PATH}/cancel", json=body)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert client.http.post(f"{PATH}/cancel", json=body).status_code == 200  # idempotent
    assert client.http.post(f"{PATH}/submit", json=stale).status_code == 410
    assert client.http.post(f"{PATH}/dry-run", json={**request, **receipt, "idempotency_key": "cancel-dry-2"}).status_code == 410
    detail = client.http.get(f"{HISTORY}/{reference['draft_id']}").json()
    assert detail["status"] == "cancelled" and detail["raw_ocr"] is None and detail["result"] is None
    assert detail["differences"]  # what the reviewer had corrected stays readable
    assert client.http.get(HISTORY, params={"status": "cancelled"}).json()["total"] == 1
    assert client.http.post(PATH, json={"senior_id": SENIOR, "image_data_url": PHOTO,
                                        "replaces_draft_id": reference["draft_id"]}).status_code == 409


def test_cancel_cannot_undo_a_saved_or_superseded_draft(client):
    reference = recognize(client)
    request, receipt = confirm(client, reference, reviewed_rows(reference))
    plan = client.http.post(f"{PATH}/dry-run", json={**request, **receipt, "idempotency_key": "saved-dry-1"}).json()
    assert client.http.post(f"{PATH}/submit", json={**request, **receipt, "plan_id": plan["plan_id"],
                                                    "idempotency_key": "saved-submit-1"}).status_code == 200
    assert client.http.post(f"{PATH}/cancel", json={"senior_id": SENIOR, "draft_id": reference["draft_id"]}).status_code == 409
    assert client.http.get(f"{HISTORY}/{reference['draft_id']}").json()["status"] == "saved"
    first = recognize(client)
    recognize(client, replaces_draft_id=first["draft_id"])
    assert client.http.post(f"{PATH}/cancel", json={"senior_id": SENIOR, "draft_id": first["draft_id"]}).status_code == 409
    assert client.http.get(f"{HISTORY}/{first['draft_id']}").json()["status"] == "superseded"


def test_failed_recognition_is_recorded_without_content(client, monkeypatch):
    def unavailable(_):
        raise ocr.DraftUnavailable("文件辨識暫時無法完成", "recognition_failed")
    monkeypatch.setattr(ocr, "analyze_document_draft", unavailable)
    assert client.http.post(PATH, json={"senior_id": SENIOR, "image_data_url": PHOTO}).status_code == 503

    def unreadable(_):
        raise ValueError("照片無法讀取，請重新拍攝")
    monkeypatch.setattr(ocr, "analyze_document_draft", unreadable)
    assert client.http.post(PATH, json={"senior_id": SENIOR, "image_data_url": PHOTO}).status_code == 400
    failed = client.http.get(HISTORY, params={"status": "failed"}).json()
    assert failed["total"] == 2
    assert {item["failure_reason"] for item in failed["items"]} == {"recognition_failed", "invalid_image"}
    assert all(item["medication_count"] == 0 and item["document_type"] == "unknown" for item in failed["items"])
    detail = client.http.get(f"{HISTORY}/{failed['items'][0]['id']}").json()
    assert detail["original"]["rows"] == [] and detail["raw_ocr"] is None and detail["confirmed"] is None
    # A viewer who loses access while the OCR runs still gets the OCR error, and nothing is logged for them.
    client.actor.account_id = NO_HEALTH
    assert client.http.post(PATH, json={"senior_id": SENIOR, "image_data_url": PHOTO}).status_code == 400
    with transaction(client.factory) as db:
        assert db.scalar(text("SELECT count(*) FROM medication_ocr_history WHERE creator_account_id = 522")) == 0


def test_personal_data_is_masked_before_the_draft_history_and_response_are_written(client, monkeypatch):
    from tests.test_ocr_privacy import SECRETS, draft as pii_draft
    # The bridge already masks; issue() masks again so no caller can store unmasked OCR text.
    monkeypatch.setattr(ocr, "analyze_document_draft", lambda _: pii_draft(corroborating=True))
    response = client.http.post(PATH, json={"senior_id": SENIOR, "image_data_url": PHOTO})
    assert response.status_code == 200, response.text
    body = response.json()
    draft_id = body["review"]["draft_id"]
    with transaction(client.factory) as db:
        structure = db.scalar(text("SELECT structure::text FROM medication_review_drafts WHERE id = :id"), {"id": draft_id})
        history = db.scalar(text("SELECT row_to_json(h)::text FROM medication_ocr_history h WHERE id = :id"),
                            {"id": draft_id})
    for stored in (structure, history, json.dumps(body, ensure_ascii=False)):
        for secret in SECRETS:
            assert secret not in stored, secret
    # The draft row keeps field candidates and a content-free audit, not OCR text or coordinates.
    assert '"raw_text"' not in structure and '"polygon"' not in structure and "ocr_evidence" not in structure
    audit = json.loads(structure)["ocr_audit"]
    assert audit["ocr_line_count"] == audit["corroborating_line_count"] == 27
    assert audit["redaction"]["blanked_lines"] >= 28
    names = [row["fields"]["name"]["candidate_value"] for row in json.loads(structure)["rows"]]
    assert names == ["利普妥", "普拿疼"]
    detail = client.http.get(f"{HISTORY}/{draft_id}").json()
    assert [row["fields"]["frequency"] for row in detail["original"]["rows"]] == ["每日一次", "飯後服用"]
    assert detail["original"]["prescription"]["issued_date"] == "2026-12-04"
    raw = [line["text"] for line in detail["raw_ocr"]]
    assert "利普妥 10mg 1錠 每日一次 28" in raw and "健保代碼 AC58197100" in raw
    # The browser still gets coordinates for the lines it highlights, with masked text.
    assert body["ocr_lines"][20]["raw_text"] == "利普妥 10mg 1錠 每日一次 28" and body["ocr_lines"][20]["polygon"]
