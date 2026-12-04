from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app import main, medication_document_review as ocr, medication_submission as submit, ocr_privacy
from app.schemas import MedicationDocumentDraft
from app.database import create_database_engine, transaction
from app.models import (FamilyMember, Senior, SeniorFamilyLink, UserAccount, Medication,
                        MedicationRecord, MedicationReviewDraft, MedicationReviewConfirmation,
                        MedicationReviewRequest, MedicationReviewSubmission, ReminderNotification)
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import IntegrityError

PATH = "/api/v1/medications/document-draft"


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
        for senior in (3, 7):
            db.add(Senior(id=senior, name="虛構長者"))
        for profile in (80, 90):
            db.add(FamilyMember(id=profile, name="虛構家屬", relationship_label="家屬"))
        db.flush()
        for account, profile in ((8, 80), (99, 90)):
            db.add(UserAccount(id=account, email=f"review-{account}@example.com", password_hash="synthetic",
                               role="family", family_member_id=profile))
            for senior in (3, 7):
                db.add(SeniorFamilyLink(senior_id=senior, family_member_id=profile, can_view_health=True))
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def review(monkeypatch, database):
    actor = SimpleNamespace(account_id=8, session_id=None)
    access = Mock()
    store = submit.ReviewStore(database)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user, lambda: actor)
    monkeypatch.setattr(main, "service", Mock(authorize_senior_access=access))
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_draft_enabled=True))
    monkeypatch.setattr(main, "review_store", store)
    monkeypatch.setattr(ocr, "analyze_document_draft", lambda _: MedicationDocumentDraft(
        schema_version=1, image="synthetic.png", document_type="prescription",
        classification={"reason":"synthetic","sources":[]}, suggested_purpose="pickup_management",
        requires_confirmation=True, manual_entry_allowed=True,
        medications=[{"row_id":1,"fields":{}},{"row_id":2,"fields":{}}],
        prescription=None, warnings=[], ocr_lines=[], corroborating_ocr_lines=[],
        unassigned_source_line_indices=[],
    ))
    client = TestClient(main.app)
    response = client.post(PATH, json={"senior_id":3,"image_data_url":"data:image/png;base64,"+"A"*128})
    assert response.status_code == 200, response.text
    reference = response.json()["review"]
    request = {"draft_id":reference["draft_id"],"schema_version":1,"revision":reference["revision"],
               "senior_id":3,"idempotency_key":"confirm-0001"}
    rows = [{"row_id":reference["row_ids"][str(i)],"kind":"ocr","origin_row_id":None,
             "values":values(strength)} for i,strength in ((1,"5 mg"),(2,"10 mg"))]
    return client, request, rows, store, actor, access, database


def values(strength):
    return {"name":"虛構藥","strength":strength,"dosage":"1 錠","frequency":"每日兩次","route":"口服",
            "duration":7,"quantity":"14 錠","course_start":None,"course_end":None,"reminder_times":[]}


def confirm(client, request, rows, **updates):
    return client.post(f"{PATH}/confirm", json={**request,"purpose":"medication_management",
                                               "medication_rows":rows,"pickup":None,**updates})


def dry(client, request, receipt, **updates):
    return client.post(f"{PATH}/dry-run", json={**request,**receipt,"idempotency_key":"dry-run-0001",**updates})


def test_same_name_different_strength_dry_run_runs_no_writes(review):
    client, request, rows, _, _, access, _ = review
    confirmed = confirm(client, request, rows)
    assert confirmed.status_code == 200
    receipt = confirmed.json()
    plan = dry(client, request, receipt)
    assert plan.status_code == 200 and plan.headers["cache-control"] == "no-store"
    p = plan.json()
    assert p["dry_run"] and [r["values"]["strength"] for r in p["medication_rows"]] == ["5 mg","10 mg"]
    assert p["medication_rows"][0]["values"]["reminder_times"] == []
    assert p["medication_rows"][0]["values"]["course_start"] is None
    access.assert_called_with(review[4], 3, "health", "medications")
    assert all(call[0] == "authorize_senior_access" for call in main.service.mock_calls)


def test_actor_senior_permission_and_forged_draft_are_rejected(review):
    client, request, rows, _, actor, access, _ = review
    actor.account_id = 99
    assert confirm(client, request, rows).status_code == 404
    actor.account_id = 8
    assert confirm(client, request, rows, senior_id=7).status_code == 404
    assert confirm(client, request, rows, draft_id=str(uuid4())).status_code == 404
    access.side_effect = HTTPException(403)
    assert confirm(client, request, rows).status_code == 403


def test_version_expiry_forgery_and_revocation(review):
    client, request, rows, _, _, access, database = review
    assert confirm(client, request, rows, schema_version=2).status_code == 409
    assert confirm(client, request, rows, revision=9).status_code == 409
    receipt = confirm(client, request, rows).json()
    assert dry(client, request, receipt, confirmation_id=str(uuid4())).status_code == 409
    assert dry(client, request, receipt, medication_rows=rows).status_code == 422
    access.side_effect = HTTPException(403)
    assert dry(client, request, receipt).status_code == 403
    access.side_effect = None
    with transaction(database) as db:
        db.get(MedicationReviewDraft, UUID(request["draft_id"])).expires_at = (
            db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1))
    assert dry(client, request, receipt).status_code == 410


def test_fields_are_explicit_partial_invalid_cannot_publish(review):
    client, request, rows, store, _, _, _ = review
    valid = rows[1]["values"].copy()
    rows[1]["values"].pop("strength")
    assert confirm(client, request, rows).status_code == 422
    rows[1]["values"] = {**valid, "candidate_value":"10 mg"}
    assert confirm(client, request, rows).status_code == 422
    rows[1]["values"] = {**valid, "duration":"7"}
    assert confirm(client, request, rows).status_code == 422
    rows[1]["values"] = valid
    with transaction(store.session_factory) as db:
        state = db.get(MedicationReviewDraft, UUID(request["draft_id"]))
        assert state.revision == 1
        assert db.scalar(select(func.count()).select_from(MedicationReviewConfirmation)
                         .where(MedicationReviewConfirmation.draft_id == state.id)) == 0
    assert confirm(client, request, rows).status_code == 200


@pytest.mark.parametrize("changes",[
    {"reminder_times":["8:00"]},{"reminder_times":["25:00"]},{"reminder_times":["09:00","09:00"]},
    {"course_start":"2026-12-03","course_end":"2026-12-01"},{"course_start":0},{"quantity":"0 錠"},
])
def test_schedule_and_quantity_validation(review, changes):
    client, request, rows, *_ = review
    rows[0]["values"].update(changes)
    assert confirm(client, request, rows).status_code == 422


def test_split_requires_new_complete_confirmation_and_unique_ids(review):
    client, request, rows, *_ = review
    initial = confirm(client, request, rows).json()
    assert dry(client, request, initial).status_code == 200
    update = {**request,"revision":initial["revision"],"idempotency_key":"confirm-split"}
    split = {"row_id":str(uuid4()),"kind":"split","origin_row_id":rows[0]["row_id"],"values":values("2 mg")}
    assert confirm(client,update,rows+[rows[0]]).status_code == 422
    assert confirm(client,update,rows+[{**split,"origin_row_id":str(uuid4())}]).status_code == 422
    assert confirm(client,update,rows+[{**split,"values":{"name":"虛構藥"}}]).status_code == 422
    receipt = confirm(client,update,rows+[split]).json()
    assert dry(client,request,initial).status_code == 409
    assert dry(client,update,receipt).status_code == 409
    assert len(dry(client,update,receipt,idempotency_key="dry-split-01").json()["medication_rows"]) == 3


def test_simultaneous_retries_exactly_one_plan_and_payload_conflicts(review):
    client, request, rows, *_ = review
    with ThreadPoolExecutor(max_workers=4) as pool:
        confirmations = list(pool.map(lambda _: confirm(client,request,rows), range(8)))
    assert all(result.status_code == 200 for result in confirmations)
    assert len({result.json()["confirmation_id"] for result in confirmations}) == 1
    receipt = confirmations[0].json()
    rows[0]["values"]["strength"] = "15 mg"
    assert confirm(client,request,rows).status_code == 409
    with ThreadPoolExecutor(max_workers=4) as pool:
        plans = list(pool.map(lambda i: dry(client,request,receipt,idempotency_key=f"dry-key-{i}"), range(8)))
    assert all(result.status_code == 200 for result in plans)
    assert len({result.json()["plan_id"] for result in plans}) == 1
    assert plans[0].json()["medication_rows"][0]["values"]["strength"] == "5 mg"


def test_dry_run_plan_failure_is_atomic_and_retryable(review, monkeypatch):
    client, request, rows, store, *_ = review
    receipt = confirm(client,request,rows).json()
    original = submit.DryRun
    monkeypatch.setattr(submit,"DryRun",Mock(side_effect=HTTPException(503)))
    assert dry(client,request,receipt).status_code == 503
    with transaction(store.session_factory) as db:
        confirmation = db.get(MedicationReviewConfirmation, UUID(receipt["confirmation_id"]))
        assert confirmation.plan_id is None
        assert db.scalar(select(func.count()).select_from(MedicationReviewRequest)
                         .where(MedicationReviewRequest.draft_id == confirmation.draft_id)) == 1
    monkeypatch.setattr(submit,"DryRun",original)
    assert len(dry(client,request,receipt).json()["medication_rows"]) == 2


def test_pickup_is_checked_without_creating_records(review):
    client, request, rows, *_ = review
    pickup = {"issued_date":"2026-11-30","prescription_type":"chronic_refill","pickup_count":3,
              "picked_up_count":1,"pickup_window_start":"2026-12-01","pickup_window_end":"2027-01-01",
              "planned_pickup_date":None,"actual_pickup_date":None,"pickup_status":"partially_collected"}
    def send(values):
        return confirm(client,request,[],purpose="pickup_management",pickup=values)
    assert send({**pickup,"picked_up_count":4}).status_code == 422
    assert send({**pickup,"actual_pickup_date":"2027-01-02"}).status_code == 422
    assert send({**pickup,"pickup_status":"collected"}).status_code == 422
    assert confirm(client,request,rows,purpose="pickup_management",pickup=pickup).status_code == 422
    plan = dry(client,request,send(pickup).json())
    assert plan.status_code == 200
    assert plan.json()["pickup"] == pickup and plan.json()["medication_rows"] == []



def test_different_concurrent_confirmations_have_one_winner(review):
    client, request, rows, *_ = review
    other = [{**rows[0], "values":values("15 mg")}, rows[1]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(confirm,client,request,rows)
        second = pool.submit(confirm,client,request,other,idempotency_key="confirm-0002")
        results = [first.result(),second.result()]
    assert sorted(r.status_code for r in results) == [200,409]
    receipt = next(r.json() for r in results if r.status_code == 200)
    first_preview = dry(client,request,receipt)
    retried = dry(client,request,receipt)
    assert first_preview.status_code == retried.status_code == 200
    assert first_preview.json() == retried.json()


def test_cyclic_split_is_rejected(review):
    client, request, rows, *_ = review
    a, b = str(uuid4()), str(uuid4())
    cycle = [{"row_id":a,"origin_row_id":b,"kind":"split","values":values("5 mg")},
             {"row_id":b,"origin_row_id":a,"kind":"split","values":values("10 mg")}]
    assert confirm(client,request,rows+cycle).status_code == 422


def test_manual_draft_is_authorized_and_confirmed_without_ocr_or_writes(review, monkeypatch):
    client, _, _, _, _, access, _ = review
    inference = Mock()
    monkeypatch.setattr(ocr, "analyze_document_draft", inference)
    access.side_effect = HTTPException(403)
    assert client.post(f"{PATH}/manual", json={"senior_id": 3}).status_code == 403
    access.side_effect = None
    response = client.post(f"{PATH}/manual", json={"senior_id": 3})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    draft = response.json()
    assert draft["review"]["row_ids"] == {}
    request = {"senior_id": 3, "draft_id": draft["review"]["draft_id"], "schema_version": 1,
               "revision": 1, "idempotency_key": "confirm-manual"}
    row = {"row_id": str(uuid4()), "kind": "manual", "origin_row_id": None, "values": values("5 mg")}
    receipt = confirm(client, request, [row]).json()
    preview = dry(client, request, receipt)
    assert preview.status_code == 200
    assert preview.json()["medication_rows"] == [row]
    inference.assert_not_called()
    assert all(call[0] == "authorize_senior_access" for call in main.service.mock_calls)


WORKER = """
import json, os, sys
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker
from app.database import create_database_engine
from app.medication_submission import ConfirmRequest, DryRunRequest, SubmitRequest, ReviewStore
operation, actor = sys.argv[1], int(sys.argv[2])
raw = json.load(sys.stdin)
engine = create_database_engine(os.environ["VOCARE_MED_REVIEW_TEST_DATABASE_URL"])
store = ReviewStore(sessionmaker(bind=engine, expire_on_commit=False))
try:
    if operation == "confirm":
        response = store.confirm(actor, ConfirmRequest.model_validate(raw))
    elif operation == "submit":
        response = store.submit(actor, SubmitRequest.model_validate(raw))
    else:
        response = store.dry_run(actor, DryRunRequest.model_validate(raw))
    print(json.dumps({"pid": os.getpid(), "status": 200, "body": response.model_dump(mode="json")}))
except HTTPException as problem:
    print(json.dumps({"pid": os.getpid(), "status": problem.status_code}))
finally:
    engine.dispose()
"""


def multiprocess(tasks):
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        def call(task):
            operation, actor, body = task
            output = subprocess.check_output([sys.executable, "-B", "-c", WORKER, operation, str(actor)],
                                             input=json.dumps(body), text=True, timeout=25)
            return json.loads(output)
        return list(pool.map(call, tasks))


def test_distinct_processes_and_restart_replay_same_confirmation_and_plan(review):
    _, request, rows, _, _, _, db_factory = review
    body = {**request, "purpose": "medication_management", "medication_rows": rows, "pickup": None}
    committed = multiprocess([("confirm", 8, body)] * 4)
    assert len({result["pid"] for result in committed}) == 4
    assert all(result["status"] == 200 for result in committed)
    assert len({result["body"]["confirmation_id"] for result in committed}) == 1
    receipt = committed[0]["body"]
    dry_body = {**request, **receipt, "idempotency_key": "process-dry"}
    plans = multiprocess([("dry", 8, dry_body)] * 3)
    assert all(result["status"] == 200 for result in plans)
    assert len({result["body"]["plan_id"] for result in plans}) == 1
    restarted = multiprocess([("dry", 8, dry_body), ("dry", 99, dry_body) ])
    assert restarted[0]["body"] == plans[0]["body"]
    assert restarted[1]["status"] == 404
    changed = {**body, "medication_rows": [rows[1]]}
    stale = {**body, "idempotency_key": "other-process"}
    results = multiprocess([("confirm", 8, changed), ("confirm", 8, stale)])
    assert [result["status"] for result in results] == [409, 409]
    with transaction(db_factory) as db:
        assert db.scalar(select(func.count()).select_from(Medication)) == 0
        assert db.scalar(select(func.count()).select_from(MedicationRecord)) == 0


def test_database_error_rolls_back_revision_and_snapshot(review):
    client, request, rows, store, _, _, db_factory = review
    # Force a database rejection after the snapshot has already been flushed.
    with transaction(db_factory) as db:
        db.execute(text("ALTER TABLE medication_review_requests ADD CONSTRAINT test_forced_rollback "
                        "CHECK (key <> 'hold-and-rollback')"))
    input_data = submit.ConfirmRequest.model_validate({
        **request, "idempotency_key": "hold-and-rollback", "purpose": "medication_management",
        "medication_rows": rows, "pickup": None,
    })
    try:
        with pytest.raises(IntegrityError):
            store.confirm(8, input_data)
        with transaction(db_factory) as db:
            draft_id = UUID(request["draft_id"])
            assert db.get(MedicationReviewDraft, draft_id).revision == 1
            assert db.scalar(select(func.count()).select_from(MedicationReviewConfirmation)
                             .where(MedicationReviewConfirmation.draft_id == draft_id)) == 0
    finally:
        with transaction(db_factory) as db:
            db.execute(text("ALTER TABLE medication_review_requests DROP CONSTRAINT test_forced_rollback"))
    assert confirm(client, request, rows, idempotency_key="hold-and-rollback").status_code == 200


def test_transaction_checks_revocation_and_purges_children(review):
    client, request, rows, store, _, _, db_factory = review
    receipt = confirm(client, request, rows).json()
    assert dry(client, request, receipt).status_code == 200
    with transaction(db_factory) as db:
        db.get(SeniorFamilyLink, (3, 80)).can_view_health = False
    try:
        assert dry(client, request, receipt).status_code == 403
    finally:
        with transaction(db_factory) as db:
            db.get(SeniorFamilyLink, (3, 80)).can_view_health = True
    draft_id = UUID(request["draft_id"])
    with transaction(db_factory) as db:
        draft = db.get(MedicationReviewDraft, draft_id)
        assert draft.structure["image_source"] == "upload"
        assert "ocr_lines" not in draft.structure and "image" not in draft.structure
        draft.expires_at = db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    assert dry(client, request, receipt).status_code == 410
    assert store.purge_expired() >= 1
    with transaction(db_factory) as db:
        assert db.get(MedicationReviewDraft, draft_id) is None
        assert db.get(MedicationReviewConfirmation, UUID(receipt["confirmation_id"])) is None
        assert db.get(MedicationReviewRequest, (draft_id, "dry-run", "dry-run-0001")) is None
    assert dry(client, request, receipt).status_code == 404


def test_revoked_login_session_rejected_inside_transaction(review):
    from app.models import AuthSession

    client, request, rows, _, actor, _, factory = review
    with transaction(factory) as db:
        now = db.scalar(select(func.clock_timestamp()))
        login = AuthSession(id=str(uuid4()), account_id=actor.account_id, refresh_token_hash=uuid4().hex,
                            expires_at=now + timedelta(minutes=5))
        db.add(login)
    actor.session_id = login.id
    receipt = confirm(client, request, rows).json()
    assert dry(client, request, receipt).status_code == 200
    with transaction(factory) as db:
        db.get(AuthSession, login.id).revoked_at = db.scalar(select(func.clock_timestamp()))
    assert dry(client, request, receipt).status_code == 403


def test_legacy_analyze_route_does_not_use_review_store(review, monkeypatch):
    from unittest.mock import AsyncMock
    from app.schemas import MedicationScanResult

    client, _, _, _, _, _, factory = review
    provider = AsyncMock(return_value=MedicationScanResult(usable=False, warnings=["synthetic"]))
    monkeypatch.setattr(main, "analyze_medication_image", provider)
    with transaction(factory) as db:
        before = db.scalar(select(func.count()).select_from(MedicationReviewDraft))
    answer = client.post("/api/v1/medications/analyze-image",
                         json={"senior_id": 3, "image_data_url": "data:image/png;base64," + "A"*128})
    assert answer.status_code == 200 and answer.json()["warnings"] == ["synthetic"]
    provider.assert_awaited_once()
    with transaction(factory) as db:
        assert db.scalar(select(func.count()).select_from(MedicationReviewDraft)) == before


@pytest.mark.parametrize("alteration", ["missing_dosage", "valid_but_changed_dosage"])
def test_invalid_stored_confirmation_cannot_replay_cached_plan(review, alteration):
    client, request, rows, _, _, _, factory = review
    receipt = confirm(client, request, rows).json()
    assert dry(client, request, receipt).status_code == 200
    with transaction(factory) as db:
        confirmation = db.get(MedicationReviewConfirmation, UUID(receipt["confirmation_id"]))
        snapshot = confirmation.snapshot
        damaged = dict(snapshot["medication_rows"][0]["values"])
        if alteration == "missing_dosage":
            del damaged["dosage"]
        else:
            damaged["dosage"] = "2 錠"
        confirmation.snapshot = {**snapshot, "medication_rows": [
            {**snapshot["medication_rows"][0], "values": damaged}, *snapshot["medication_rows"][1:],
        ]}
    response = dry(client, request, receipt)
    assert response.status_code == 409
    assert response.headers["cache-control"] == "no-store"
    assert "medication_rows" not in response.json()
    assert "虛構藥" not in response.text
    assert confirm(client, request, rows).status_code == 409


def test_draft_validation_errors_are_not_cacheable(review):
    client, request, _, _, _, _, _ = review
    response = client.post(f"{PATH}/confirm", json=request)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"


def test_signed_sessions_scope_drafts_and_recheck_revocation(database, monkeypatch):
    from app import dependencies
    from app.models import AuthSession
    from app.security import create_access_token
    from app.services import VoCareService

    monkeypatch.setattr(dependencies, "transaction", lambda: transaction(database))
    monkeypatch.setattr(main, "service", VoCareService(database))
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_draft_enabled=True))
    monkeypatch.setattr(main, "review_store", submit.ReviewStore(database))
    headers = {}
    sessions = {}
    with transaction(database) as db:
        now = db.scalar(select(func.clock_timestamp()))
        for account, profile in ((8, 80), (99, 90)):
            login = str(uuid4())
            sessions[account] = login
            db.add(AuthSession(id=login, account_id=account, refresh_token_hash=uuid4().hex,
                               expires_at=now + timedelta(minutes=5)))
            token, _ = create_access_token(account_id=account, profile_id=profile, role="family", session_id=login)
            headers[account] = {"Authorization": f"Bearer {token}"}
    client = TestClient(main.app)
    assert client.post(f"{PATH}/manual", json={"senior_id": 3}).status_code == 401
    issued = client.post(f"{PATH}/manual", headers=headers[8], json={"senior_id": 3})
    assert issued.status_code == 200
    assert issued.headers["cache-control"] == "no-store"
    review = issued.json()["review"]
    body = {"senior_id": 3, "draft_id": review["draft_id"], "revision": review["revision"],
            "schema_version": 1, "idempotency_key": "signed-confirm-test",
            "purpose": "medication_management", "pickup": None,
            "medication_rows": [{"row_id": str(uuid4()), "origin_row_id": None, "kind": "manual",
                                 "values": values("5 mg")}]}
    assert client.post(f"{PATH}/confirm", headers=headers[99], json=body).status_code == 404
    response = client.post(f"{PATH}/confirm", headers=headers[8], json=body)
    assert response.status_code == 200
    reference = {key: body[key] for key in ("senior_id", "draft_id", "schema_version")}
    plan_body = {**reference, **response.json(), "idempotency_key": "signed-preview-test"}
    assert client.post(f"{PATH}/dry-run", headers=headers[8], json=plan_body).status_code == 200
    with transaction(database) as db:
        db.get(AuthSession, sessions[8]).revoked_at = now
    assert client.post(f"{PATH}/dry-run", headers=headers[8], json=plan_body).status_code == 401


def test_waiting_confirmation_checks_expiration_after_postgresql_lock(review):
    from time import monotonic, sleep

    client, request, rows, _, _, _, factory = review
    draft_id = UUID(request["draft_id"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction(factory) as holder:
            draft = holder.get(MedicationReviewDraft, draft_id, with_for_update=True)
            blocked = pool.submit(confirm, client, request, rows)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                with transaction(factory) as observer:
                    waiting = observer.scalar(text("""
                        SELECT EXISTS (
                            SELECT 1 FROM pg_stat_activity
                            WHERE datname = current_database() AND wait_event_type = 'Lock'
                              AND query LIKE 'SELECT medication_review_drafts.%FOR UPDATE%'
                        )
                    """))
                if waiting:
                    break
                sleep(.01)
            else:
                pytest.fail("confirmation did not wait for the PostgreSQL row lock")
            draft.expires_at = holder.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
        assert blocked.result(timeout=5).status_code == 410
    with transaction(factory) as db:
        assert db.get(MedicationReviewDraft, draft_id).revision == 1


def document_check(rows, *, count=None, unit="錠"):
    return {"actual_count": len(rows) if count is None else count,
            "dosage_units": {row["row_id"]: unit for row in rows}}


@pytest.mark.parametrize("kind", ["medication_bag", "medication_list"])
def test_ocr_count_and_unit_are_enforced_by_formal_submission(review, monkeypatch, kind):
    client, request, rows, _, _, _, factory = review
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_submit_enabled=True))
    with transaction(factory) as db:
        draft = db.get(MedicationReviewDraft, UUID(request["draft_id"]))
        draft.structure = {**draft.structure, "document_type": kind}
    incomplete = confirm(client, request, rows).json()
    blocked, plan = submit_plan(client, request, {**request, **incomplete})
    assert not plan["can_submit"]
    assert client.post(f"{PATH}/submit", json=blocked).status_code == 422
    fresh = {**request, "revision": incomplete["revision"], "idempotency_key": "document-check"}
    assert confirm(client, fresh, rows[:1], document_check=document_check(rows[:1], count=2)).status_code == 422
    assert confirm(client, fresh, rows, document_check=document_check(rows, unit="mg")).status_code == 422
    assert confirm(client, fresh, rows, document_check={"actual_count": 2, "dosage_units": {}}).status_code == 422
    amended = [{**rows[0], "values": {**rows[0]["values"], "name": "人工核對虛構藥", "dosage": "2 錠"}}, rows[1]]
    confirmed = confirm(client, fresh, amended, document_check=document_check(amended))
    assert confirmed.status_code == 200, confirmed.text
    response = dry(client, fresh, confirmed.json(), idempotency_key="verified-count-preview")
    assert response.status_code == 200
    assert response.json()["can_submit"]
    assert response.json()["medication_rows"][0]["values"]["dosage"] == "2 錠"


def submission_fixture(review, monkeypatch, *, document_type="medication_bag", configure=None):
    client, request, rows, _, _, _, factory = review
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_submit_enabled=True))
    with transaction(factory) as db:
        draft = db.get(MedicationReviewDraft, UUID(request["draft_id"]))
        draft.structure = {**draft.structure, "document_type": document_type}
    if configure:
        configure(rows)
    receipt = confirm(client, request, rows, document_check=document_check(rows))
    assert receipt.status_code == 200
    key = {**request, **receipt.json(), "idempotency_key": "submit-first-test"}
    return key, rows


def submit_plan(client, request, key):
    response = dry(client, request, {"confirmation_id": key["confirmation_id"], "revision": key["revision"]})
    assert response.status_code == 200
    return {**key, "plan_id": response.json()["plan_id"]}, response.json()


def test_formal_submission_gate_rejects_forged_stale_missing_and_expired(review, monkeypatch):
    client, request, rows, _, actor, _, factory = review
    key, _ = submission_fixture(review, monkeypatch)
    forged = {**key, "plan_id": str(uuid4())}
    assert client.post(f"{PATH}/submit", json=forged).status_code == 409
    key, plan = submit_plan(client, request, key)
    assert plan["can_submit"] is True
    assert client.post(f"{PATH}/submit", json={**key, "medication_rows": rows}).status_code == 422
    assert client.post(f"{PATH}/submit", json={**key, "schema_version": 2}).status_code == 409
    actor.account_id = 99
    assert client.post(f"{PATH}/submit", json=key).status_code == 404
    actor.account_id = 8
    with transaction(factory) as db:
        db.get(SeniorFamilyLink, (3, 80)).can_view_health = False
    try:
        assert client.post(f"{PATH}/submit", json=key).status_code == 403
    finally:
        with transaction(factory) as db:
            db.get(SeniorFamilyLink, (3, 80)).can_view_health = True
    assert confirm(client, request, rows, revision=key["revision"], idempotency_key="reconfirm-new-version").status_code == 200
    assert client.post(f"{PATH}/submit", json=key).status_code == 409
    with transaction(factory) as db:
        db.get(MedicationReviewDraft, UUID(key["draft_id"])).expires_at = (
            db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1))
    assert client.post(f"{PATH}/submit", json=key).status_code == 410
    with transaction(factory) as db:
        assert db.scalar(select(func.count()).select_from(MedicationReviewSubmission)) == 0


@pytest.mark.parametrize("document_type,with_times", [("prescription", False), ("medication_bag", True)])
def test_formal_submission_blocks_prescription_or_times_without_course(review, monkeypatch, document_type, with_times):
    client, request, _, _, _, _, _ = review
    def configure(rows):
        if with_times:
            rows[0]["values"]["reminder_times"] = ["09:35"]
    key, _ = submission_fixture(review, monkeypatch, document_type=document_type, configure=configure)
    key, plan = submit_plan(client, request, key)
    assert plan["can_submit"] is False and plan["submission_blocked_reason"]
    assert client.post(f"{PATH}/submit", json=key).status_code == 422


def test_formal_two_process_submission_returns_same_result_after_purge(review, monkeypatch):
    client, request, rows, store, _, _, factory = review
    key, _ = submission_fixture(review, monkeypatch, document_type="medication_list")
    key, _ = submit_plan(client, request, key)
    results = multiprocess([("submit", 8, key)] * 3)
    assert len({result["pid"] for result in results}) == 3
    assert all(result["status"] == 200 and result["body"] == results[0]["body"] for result in results)
    receipt = results[0]["body"]
    assert dry(client, request, {"confirmation_id":key["confirmation_id"],"revision":key["revision"]}).json()["can_submit"] is False
    with transaction(factory) as db:
        medication = [db.get(Medication, id) for id in receipt["medication_ids"]]
        assert len(medication) == 2
        for item, row in zip(medication, rows):
            assert str(item.review_row_id) == row["row_id"]
            assert str(item.review_submission_id) == receipt["submission_id"]
            assert all(getattr(item, name) == value for name, value in row["values"].items())
        assert db.scalar(select(func.count()).select_from(MedicationRecord)) == 0
        db.get(MedicationReviewDraft, UUID(key["draft_id"])).expires_at = (
            db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1))
    assert store.purge_expired() >= 1
    with transaction(factory) as db:
        assert db.get(MedicationReviewDraft, UUID(key["draft_id"])) is None
        assert db.get(MedicationReviewSubmission, UUID(receipt["submission_id"])) is not None
    replay = multiprocess([("submit", 8, key), ("submit", 8, {**key, "idempotency_key": "new-retry-key"}),
                           ("submit", 99, key), ("submit", 8, {**key, "plan_id": str(uuid4())})])
    assert [result["status"] for result in replay] == [200, 409, 404, 409]
    assert replay[0]["body"] == receipt


def test_formal_database_rejection_rolls_back_every_row_and_receipt(review, monkeypatch):
    client, request, _, _, _, _, factory = review
    def configure(rows):
        rows[1]["values"]["name"] = "拒絕哨兵"
    key, _ = submission_fixture(review, monkeypatch, configure=configure)
    key, _ = submit_plan(client, request, {**key, "idempotency_key": "failed-batch-retry"})
    row_ids = [UUID(row["row_id"]) for row in review[2]]
    with transaction(factory) as db:
        db.execute(text("ALTER TABLE medications ADD CONSTRAINT forced_batch_failure CHECK (name <> '拒絕哨兵')"))
    try:
        assert client.post(f"{PATH}/submit", json=key).status_code == 500
        with transaction(factory) as db:
            assert db.scalar(select(MedicationReviewSubmission.id).where(
                MedicationReviewSubmission.draft_id == UUID(key["draft_id"]))) is None
            assert db.scalar(select(func.count()).select_from(Medication).where(
                Medication.review_row_id.in_(row_ids))) == 0
    finally:
        with transaction(factory) as db:
            db.execute(text("ALTER TABLE medications DROP CONSTRAINT forced_batch_failure"))
    assert client.post(f"{PATH}/submit", json=key).status_code == 200


def test_formal_same_actor_key_cannot_submit_two_drafts_concurrently(review, monkeypatch):
    client, request, _, _, _, _, factory = review
    first, _ = submission_fixture(review, monkeypatch)
    first, _ = submit_plan(client, request, {**first, "idempotency_key": "shared-actor-test-key"})
    manual_response = client.post(f"{PATH}/manual", json={"senior_id": 3})
    assert manual_response.status_code == 200
    second_request = {**request, "draft_id": manual_response.json()["review"]["draft_id"]}
    manual_row = {"row_id":str(uuid4()), "kind":"manual", "origin_row_id":None, "values":values("20 mg")}
    confirmation = confirm(client, second_request, [manual_row])
    assert confirmation.status_code == 200
    second, _ = submit_plan(client, second_request, {**second_request, **confirmation.json(),
                                                    "idempotency_key":first["idempotency_key"]})
    results = multiprocess([("submit", 8, first), ("submit", 8, second)])
    assert sorted(result["status"] for result in results) == [200, 409]
    with transaction(factory) as db:
        assert db.scalar(select(func.count()).select_from(MedicationReviewSubmission).where(
            MedicationReviewSubmission.idempotency_key == first["idempotency_key"])) == 1


def test_formal_schedule_respects_taipei_course_and_confirmed_times(review, monkeypatch):
    from app.services import ConflictError, VoCareService
    client, request, _, _, _, _, factory = review
    def configure(rows):
        for row in rows:
            row["values"].update(course_start="2026-12-02", course_end="2026-12-03")
        rows[0]["values"]["reminder_times"] = ["09:35"]
    key, _ = submission_fixture(review, monkeypatch, configure=configure)
    key, plan = submit_plan(client, request, {**key, "idempotency_key": "submit-course-test"})
    assert plan["can_submit"] is True
    result = client.post(f"{PATH}/submit", json=key)
    assert result.status_code == 200
    first, no_times = result.json()["medication_ids"]
    service = VoCareService(factory)
    for day, expected in [(1, 0), (2, 1), (3, 1), (4, 0)]:
        records = service.materialize_medication_schedule(3, date(2026, 12, day))
        applicable = [row for row in records if row["medication_id"] in {first, no_times}]
        assert len(applicable) == expected
        if applicable:
            assert applicable[0]["medication_id"] == first
            assert applicable[0]["scheduled_at"].strftime("%H:%M") == "01:35"
    for day in (2, 2, 4):
        service.process_due_reminders(datetime(2026, 12, day, 1, 35, tzinfo=timezone.utc))
    with transaction(factory) as db:
        delivered = list(db.scalars(select(ReminderNotification).join(MedicationRecord,
            MedicationRecord.id == ReminderNotification.medication_record_id).where(
                MedicationRecord.medication_id.in_((first, no_times)))))
        assert len(delivered) == 1 and delivered[0].action == "notified"
    outside = datetime(2026, 12, 3, 16, tzinfo=timezone.utc)  # Dec 4 in Taipei.
    with pytest.raises(ConflictError):
        service.record_medication({"medication_id":first,"scheduled_at":outside,"status":"taken"})


def test_submission_default_off_even_with_valid_preview(review):
    client, request, rows, _, _, _, _ = review
    receipt = confirm(client, request, rows).json()
    preview = dry(client, request, receipt).json()
    assert preview["can_submit"] is False
    assert client.post(f"{PATH}/submit", json={**request, **receipt, "plan_id": preview["plan_id"]}).status_code == 503


RX_CREATE = f"{PATH}/prescriptions"
RX_LIST = "/api/v1/seniors/3/prescriptions"


def rx_batch(sequence=1, **changes):
    return {"sequence": sequence, "window_start": "2025-02-01", "window_end": "2025-04-30",
            "planned_date": None, "actual_date": None, "status": "not_collected", **changes}


def rx_preview(review, monkeypatch, *, count=3, kind="chronic_refill", enabled=True, pickup_updates=None):
    client, request, _, _, _, _, _ = review
    monkeypatch.setattr(main, "settings", replace(main.settings, prescription_pickup_enabled=enabled))
    pickup = {"issued_date": "2025-02-01", "prescription_type": kind, "pickup_count": count,
              "picked_up_count": 0, "pickup_window_start": "2025-02-01", "pickup_window_end": "2025-04-30",
              "planned_pickup_date": None, "actual_pickup_date": None, "pickup_status": "not_collected"}
    pickup.update(pickup_updates or {})
    rows = review[2]
    confirmed = confirm(client, request, rows, purpose="pickup_management", pickup=pickup,
                        document_check=document_check(rows))
    assert confirmed.status_code == 200
    preview = dry(client, request, confirmed.json())
    assert preview.status_code == 200
    assert preview.json()["can_submit_prescription"] is (enabled and count is not None)
    return {**request, **confirmed.json(), "plan_id": preview.json()["plan_id"],
            "idempotency_key": "rx-" + str(uuid4())}


def rx_make(review, monkeypatch, *, count=3, kind="chronic_refill"):
    client = review[0]
    key = rx_preview(review, monkeypatch, count=count, kind=kind)
    request = {**key, "batches": [rx_batch(i) for i in range(1, count+1)]}
    response = client.post(RX_CREATE, json=request)
    assert response.status_code == 200, response.text
    return RX_LIST + "/" + response.json()["prescription_id"], request


def rx_change(client, url, sequence=1, revision=1, key="change-batch-1", **changes):
    data = rx_batch(**changes)
    data.pop("sequence")
    return client.put(f"{url}/batches/{sequence}", json={**data, "revision": revision, "idempotency_key": key})


def test_prescription_cannot_submit_a_legacy_preview_without_document_check(review, monkeypatch):
    client, request, _, _, _, _, _ = review
    monkeypatch.setattr(main, "settings", replace(main.settings, prescription_pickup_enabled=True))
    pickup = {
        "issued_date": "2025-02-01", "prescription_type": "general", "pickup_count": 1,
        "picked_up_count": 0, "pickup_window_start": "2025-02-01", "pickup_window_end": "2025-04-30",
        "planned_pickup_date": None, "actual_pickup_date": None, "pickup_status": "not_collected",
    }
    receipt = confirm(client, request, [], purpose="pickup_management", pickup=pickup).json()
    plan = dry(client, request, receipt).json()
    assert plan["can_submit_prescription"] is False
    denied = client.post(RX_CREATE, json={**request, **receipt, "plan_id": plan["plan_id"],
                                         "batches": [rx_batch()]})
    assert denied.status_code == 422
    assert "藥物筆數" in denied.json()["detail"]


def test_reocr_supersedes_only_the_replaced_upload(review, monkeypatch):
    client, request, rows, _, actor, _, _ = review
    key, _ = submission_fixture(review, monkeypatch)
    stale, _ = submit_plan(client, request, key)
    scan = {"senior_id": 3, "image_data_url": "data:image/png;base64," + "A" * 128}
    independent = client.post(PATH, json=scan).json()["review"]
    actor.account_id = 99
    assert client.post(PATH, json={**scan, "replaces_draft_id": request["draft_id"]}).status_code == 404
    actor.account_id = 8
    latest = client.post(PATH, json={**scan, "replaces_draft_id": request["draft_id"]})
    assert latest.status_code == 200, latest.text
    assert latest.json()["review"]["draft_id"] != request["draft_id"]
    assert client.post(f"{PATH}/submit", json=stale).status_code == 409
    assert client.post(f"{PATH}/dry-run", json={
        k: v for k, v in stale.items() if k != "plan_id"
    }).status_code == 409
    assert confirm(client, {**request, "revision": stale["revision"]}, rows).status_code == 409
    assert client.post(PATH, json={**scan, "replaces_draft_id": request["draft_id"]}).status_code == 409
    independent_rows = [{**row, "row_id": row_id} for row, row_id in zip(rows, independent["row_ids"].values())]
    assert confirm(client, {**request, "draft_id": independent["draft_id"]}, independent_rows).status_code == 200


def test_reviewed_prescription_rows_survive_draft_cleanup_and_drive_pickup(review, monkeypatch):
    client, request, rows, store, _, _, factory = review
    monkeypatch.setattr(main, "settings", replace(main.settings, prescription_pickup_enabled=True))
    with transaction(factory) as db:
        draft = db.get(MedicationReviewDraft, UUID(request["draft_id"]))
        structure = deepcopy(draft.structure)
        structure["rows"][0]["fields"] = {
            "name": {"status": "candidate", "candidate_value": "誤辨識", "candidates": [
                {"sources": [{"raw_text": "誤辨識", "confidence": .97, "polygon": [[0,0],[1,0],[1,1],[0,1]]}]}
            ]}, "dosage": {"status": "candidate", "candidate_value": "1 錠"}
        }
        structure["rows"][1]["fields"] = {"name": {"candidate_value": "已排除的 OCR 列"}}
        draft.structure = structure
    corrected = {**rows[0], "values": {**rows[0]["values"], "name": "已核對藥名", "dosage": "2 錠"}}
    manual = {"row_id": str(uuid4()), "origin_row_id": None, "kind": "manual",
              "values": {**rows[1]["values"], "name": "人工補列"}}
    pickup = {"issued_date": "2025-02-01", "prescription_type": "general", "pickup_count": 1,
              "picked_up_count": 0, "pickup_window_start": "2025-02-01", "pickup_window_end": "2025-04-30",
              "planned_pickup_date": None, "actual_pickup_date": None, "pickup_status": "not_collected"}
    receipt = confirm(client, request, [corrected, manual], purpose="pickup_management", pickup=pickup,
                      document_check=document_check([corrected, manual])).json()
    preview = dry(client, request, receipt).json()
    submission = {**request, **receipt, "plan_id": preview["plan_id"], "batches": [rx_batch()]}
    saved = client.post(RX_CREATE, json=submission)
    assert saved.status_code == 200, saved.text
    scan = {"senior_id": 3, "image_data_url": "data:image/png;base64," + "A" * 128}
    assert client.post(PATH, json={**scan, "replaces_draft_id": request["draft_id"]}).status_code == 409
    with transaction(factory) as db:
        draft = db.get(MedicationReviewDraft, UUID(request["draft_id"]))
        draft.expires_at = db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    assert store.purge_expired() >= 1
    with transaction(factory) as db:
        assert db.get(MedicationReviewConfirmation, UUID(receipt["confirmation_id"])) is None
    path = RX_LIST + "/" + saved.json()["prescription_id"]
    detail = client.get(path).json()
    first, added = detail["source_rows"]
    assert first["confirmed"]["name"] == "已核對藥名" and first["confirmed"]["dosage"] == "2 錠"
    # The OCR proposal stays as audit evidence (value, confidence, line index) without text or coordinates.
    assert first["candidates"]["name"]["candidate_value"] == "誤辨識"
    assert first["candidates"]["name"]["candidates"][0]["sources"] == [{"view": None, "index": None, "confidence": .97}]
    assert "raw_text" not in json.dumps(detail) and "polygon" not in json.dumps(detail)
    assert added["confirmed"]["name"] == "人工補列" and added["candidates"] == {}
    assert detail["ocr_excluded_rows"][0]["candidates"]["name"]["candidate_value"] == "已排除的 OCR 列"
    assert detail["ocr_evidence"] is None
    assert detail["ocr_audit"]["format"] == "ocr-audit-v1" and detail["ocr_audit"]["classification_reason"] == "synthetic"
    assert set(detail["ocr_audit"]["redaction"]) == {"blanked_lines", "masked_lines"}
    with transaction(factory) as db:
        stored = db.scalars(text("SELECT candidates::text FROM prescription_source_rows WHERE prescription_id = :id"),
                            {"id": saved.json()["prescription_id"]}).all()
        assert stored and not any('"raw_text"' in row or '"polygon"' in row for row in stored)
        # A row from before 20261204_0035 (e.g. restored from an older backup) is minimized on read and by the job.
        db.execute(text("""INSERT INTO prescription_source_rows (id, prescription_id, ocr_index, candidates)
            VALUES (gen_random_uuid(), :id, 99, CAST(:c AS jsonb))"""), {"id": saved.json()["prescription_id"], "c": json.dumps(
            {"format": "ocr-evidence-v1", "evidence": {"classification": {"reason": "legacy", "sources": []},
             "ocr_lines": [{"view": "original", "source_line_index": 0, "raw_text": "姓名 王小明",
                            "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "confidence": .9}],
             "corroborating_ocr_lines": [], "unassigned_source_line_indices": [0]}}, ensure_ascii=False)})
    legacy = client.get(path).json()
    assert "王小明" not in json.dumps(legacy, ensure_ascii=False) and legacy["ocr_audit"]["ocr_line_count"] == 1
    assert ocr_privacy.scrub_stored_ocr(factory) >= 1
    with transaction(factory) as db:
        assert db.scalar(text("SELECT count(*) FROM prescription_source_rows WHERE candidates::text LIKE '%raw_text%'")) == 0
        db.execute(text("DELETE FROM prescription_source_rows WHERE ocr_index = 99"))
    assert rx_change(client, path, status="collected", actual_date="2025-02-06").status_code == 200
    items = [{"source_row_id": row["id"], "disposition": "as_prescribed", "difference_note": None,
              "received": {key: row["confirmed"][key] for key in ("name", "strength", "quantity")}}
             for row in (first, added)]
    route = f"{path}/batches/1/transfer"
    body = {"revision": 2, "idempotency_key": "reviewed-transfer", "items": items}
    wrong = {**items[0], "received": {**items[0]["received"], "name": "誤辨識"}}
    assert client.post(route, json={**body, "items": [wrong, items[1]]}).status_code == 422
    result = client.post(route, json=body)
    assert result.status_code == 200, result.text


def test_prescription_default_off_and_missing_required_values(review, monkeypatch):
    client, _, _, _, _, _, factory = review
    key = rx_preview(review, monkeypatch, count=None, enabled=False)
    body = {**key, "batches": [rx_batch()]}
    assert "prescription_pickup_enabled" not in client.get("/api/v1/auth/config").json()
    assert client.post(RX_CREATE, json=body).status_code == 503
    monkeypatch.setattr(main, "settings", replace(main.settings, prescription_pickup_enabled=True))
    assert client.get("/api/v1/auth/config").json()["prescription_pickup_enabled"] is True
    assert client.post(RX_CREATE, json=body).status_code == 422
    from app.models import Prescription
    with transaction(factory) as db:
        assert db.scalar(select(Prescription.id).where(Prescription.source_draft_id == UUID(key["draft_id"]))) is None


def test_prescription_batches_partial_completed_cancelled_and_retry(review, monkeypatch):
    client, _, _, _, _, _, _ = review
    path, body = rx_make(review, monkeypatch)
    again = client.post(RX_CREATE, json=body)
    assert again.status_code == 200 and path.endswith(again.json()["prescription_id"])
    wrong = {**body, "batches": [rx_batch(1, planned_date="2025-03-02"), rx_batch(2), rx_batch(3)]}
    assert client.post(RX_CREATE, json=wrong).status_code == 409
    assert rx_change(client, path, window_start=None).status_code == 422
    assert rx_change(client, path, status="partially_collected").status_code == 422
    partial = rx_change(client, path, status="partially_collected", actual_date="2025-02-05")
    assert partial.status_code == 200 and partial.json()["revision"] == 2
    assert rx_change(client, path, status="partially_collected", actual_date="2025-02-05").json() == partial.json()
    assert rx_change(client, path, status="partially_collected", actual_date="2025-02-06").status_code == 409
    summary = client.get(path).json()
    assert (summary["approved_pickup_count"],summary["collected_count"],summary["remaining_count"],
            summary["partially_collected_count"]) == (3,0,3,1)
    assert rx_change(client,path,revision=2,key="terminal-partial",status="cancelled").status_code == 422
    done = rx_change(client, path, revision=2, key="completed-pickup", status="collected", actual_date="2025-02-08")
    assert done.status_code == 200
    assert rx_change(client,path,sequence=2,status="cancelled").status_code == 200
    summary = client.get(path)
    assert summary.status_code == 200 and summary.headers["cache-control"] == "no-store"
    assert (summary.json()["collected_count"],summary.json()["cancelled_count"],summary.json()["remaining_count"]) == (1,1,1)
    assert summary.json()["batches"][0]["confirmed_by"] == 8
    assert any(row["id"] == summary.json()["id"] for row in client.get(RX_LIST).json())


def test_prescription_authorization_date_conflicts_and_concurrent_versions(review, monkeypatch):
    client, _, _, _, actor, _, factory = review
    key = rx_preview(review, monkeypatch, count=2)
    assert client.post(RX_CREATE, json={**key,"batches":[rx_batch(1),rx_batch(1)]}).status_code == 422
    assert client.post(RX_CREATE, json={**key,"batches":[rx_batch(1),rx_batch(2,window_start="2025-01-01")]}).status_code == 422
    assert client.post(RX_CREATE, json={**key,"plan_id":str(uuid4()),"batches":[rx_batch(1),rx_batch(2)]}).status_code == 409
    created = client.post(RX_CREATE, json={**key,"batches":[rx_batch(1),rx_batch(2)]})
    assert created.status_code == 200
    path = f"{RX_LIST}/{created.json()['prescription_id']}"
    actor.account_id = 99
    assert client.get(path).status_code == 404
    assert rx_change(client,path).status_code == 404
    actor.account_id = 8
    with transaction(factory) as db:
        db.get(SeniorFamilyLink, (3, 80)).can_view_health = False
    try:
        assert rx_change(client,path).status_code == 403
    finally:
        with transaction(factory) as db:
            db.get(SeniorFamilyLink, (3, 80)).can_view_health = True
    assert rx_change(client,path,planned_date="2025-06-01").status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(rx_change,client,path,key=f"race-{i}-batch",planned_date=f"2025-02-0{i}")
                for i in (3,4)]
        assert sorted(job.result().status_code for job in jobs) == [200,409]
    assert client.get(path).json()["batches"][0]["revision"] == 2


def test_prescription_creation_rolls_back_batch_and_parent(review, monkeypatch):
    from app.models import Prescription
    client, _, _, _, _, _, factory = review
    key = rx_preview(review, monkeypatch, count=2)
    request = {**key, "batches": [rx_batch(1),rx_batch(2,status="cancelled")]}
    with transaction(factory) as db:
        db.execute(text("ALTER TABLE prescription_pickup_batches ADD CONSTRAINT rx_fail_sentinel CHECK (status <> 'cancelled') NOT VALID"))
    try:
        assert client.post(RX_CREATE, json=request).status_code == 500
        with transaction(factory) as db:
            assert db.scalar(select(Prescription.id).where(Prescription.source_draft_id == UUID(key["draft_id"]))) is None
    finally:
        with transaction(factory) as db:
            db.execute(text("ALTER TABLE prescription_pickup_batches DROP CONSTRAINT rx_fail_sentinel"))
    assert client.post(RX_CREATE, json=request).status_code == 200


def test_collected_transfer_reconciles_substitution_and_missing_then_uses_seven_fields(review, monkeypatch):
    from app.models import PrescriptionPickupTransfer
    client, orig, rows, store, _, _, factory = review
    with transaction(factory) as db:
        draft = db.get(MedicationReviewDraft, UUID(orig["draft_id"]))
        structure = deepcopy(draft.structure)
        structure["rows"][0]["fields"] = {key: {"candidate_value": value, "status": "candidate"}
            for key,value in {"name":"原品項","strength":"5 mg","quantity":"14 錠"}.items()}
        draft.structure = {**structure}
    path, _ = rx_make(review, monkeypatch, count=1, kind="general")
    first, second = [row["row_id"] for row in rows]
    items = [
        {"source_row_id": first, "disposition":"substituted_quantity_changed","difference_note":"領取替代品，數量另核對",
         "received":{"name":"替代品","strength":"10 mg","quantity":"7 錠"}},
        {"source_row_id": second, "disposition":"missing","difference_note":"未領第二列","received":None},
    ]
    route = f"{path}/batches/1/transfer"
    payload = {"revision":1,"idempotency_key":"transfer-confirmed","items":items}
    assert client.post(route,json=payload).status_code == 409
    assert rx_change(client,path,status="partially_collected",actual_date="2025-02-10").status_code == 200
    payload["revision"]=2
    assert client.post(route,json=payload).status_code == 409
    assert rx_change(client,path,revision=2,key="finish-batch-1",status="collected",actual_date="2025-02-12").status_code == 200
    payload["revision"]=3
    assert client.post(route,json={"resume":True,"revision":3}).status_code == 409
    assert client.post(route,json={**payload,"items":items[:1]}).status_code == 422
    assert client.post(route,json={**payload,"items":[{**items[0],"disposition":"as_prescribed"},items[1]]}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        submissions = list(pool.map(lambda _:client.post(route,json=payload),range(2)))
    transferred, concurrent = submissions
    assert transferred.status_code == 200, transferred.text
    original = transferred.json()
    assert concurrent.status_code == 200 and concurrent.json() == original
    assert client.post(route,json=payload).json() == original
    assert client.post(route,json={"resume":True,"revision":2}).status_code == 409
    assert client.post(route,json={"resume":True,"revision":3}).json() == original
    assert client.post(route,json={**payload,"idempotency_key":"new-transfer-duplicate"}).status_code == 409
    assert len(original["draft"]["medications"]) == 1
    assert original["draft"]["medications"][0]["fields"]["name"]["confirmed_value"] is None
    assert original["draft"]["medications"][0]["fields"]["name"]["candidate_value"] == "替代品"
    with transaction(factory) as db:
        assert db.scalar(select(MedicationReviewSubmission.id).where(
            MedicationReviewSubmission.draft_id == UUID(original["draft"]["review"]["draft_id"]))) is None
        old = db.get(MedicationReviewDraft, UUID(original["draft"]["review"]["draft_id"]))
        old.expires_at = db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    refreshed = client.post(route,json={"resume":True,"revision":3}).json()
    assert refreshed["transfer_id"] == original["transfer_id"]
    draft = refreshed["draft"]["review"]
    assert draft["draft_id"] != original["draft"]["review"]["draft_id"]
    reference = {"draft_id":draft["draft_id"],"senior_id":3,"schema_version":1,"revision":draft["revision"],
                 "idempotency_key":"confirm-transfer-use"}
    medication = {"row_id":draft["row_ids"]["1"],"kind":"ocr","origin_row_id":None,
                  "values":{**values("10 mg"),"name":"替代品","quantity":"7 錠"}}
    assert confirm(client,reference,[{**medication,"values":{**medication["values"],"quantity":"8 錠"}}]).status_code == 422
    receipt = confirm(client,reference,[medication])
    assert receipt.status_code == 200
    monkeypatch.setattr(main, "settings", replace(main.settings, medication_submit_enabled=True))
    preview = dry(client,reference,receipt.json())
    assert preview.status_code == 200 and preview.json()["can_submit"]
    saved = client.post(f"{PATH}/submit",json={**reference,**receipt.json(),
        "plan_id":preview.json()["plan_id"],"idempotency_key":"store-transfer-use"})
    assert saved.status_code == 200, saved.text
    assert client.post(route,json=payload).status_code == 409
    assert client.post(route,json={"resume":True,"revision":3}).status_code == 409
    assert client.get(path).json()["batches"][0]["medication_submission_id"] == saved.json()["submission_id"]
    with transaction(factory) as db:
        med = db.get(Medication,saved.json()["medication_ids"][0])
        assert med.name == "替代品" and med.reminder_times == []
        assert not db.scalar(select(MedicationRecord.id).where(MedicationRecord.medication_id == med.id))
        audit = db.get(PrescriptionPickupTransfer, UUID(refreshed["transfer_id"]))
        assert audit.items[0]["source_row_id"] == first and audit.items[0]["review_row_id"] == str(med.review_row_id)
        assert audit.items[1]["source_row_id"] == second and audit.items[1]["review_row_id"] is None
        old = db.get(MedicationReviewDraft, UUID(orig["draft_id"]))
        old.expires_at = db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    assert store.purge_expired() >= 1
    detail = client.get(path).json()
    assert detail["source_rows"][0]["id"] == first
    assert detail["batches"][0]["reconciled_items"][1]["disposition"] == "missing"


def test_prescription_bearer_session_and_revocation(review, monkeypatch):
    from app import dependencies
    from app.models import AuthSession
    from app.security import create_access_token
    from app.services import VoCareService

    client, _, _, _, _, _, factory = review
    path, _ = rx_make(review, monkeypatch, count=1, kind="general")
    monkeypatch.delitem(main.app.dependency_overrides, main.get_current_user)
    monkeypatch.setattr(dependencies, "transaction", lambda: transaction(factory))
    monkeypatch.setattr(main, "service", VoCareService(factory))
    login = str(uuid4())
    with transaction(factory) as db:
        expires = db.scalar(select(func.clock_timestamp())) + timedelta(minutes=5)
        db.add(AuthSession(id=login, account_id=8, refresh_token_hash=uuid4().hex, expires_at=expires))
    token, _ = create_access_token(account_id=8, profile_id=80, role="family", session_id=login)
    headers = {"Authorization":f"Bearer {token}"}
    assert client.get(path).status_code == 401
    assert client.get(path, headers=headers).status_code == 200
    with transaction(factory) as db:
        db.get(AuthSession, login).revoked_at = db.scalar(select(func.clock_timestamp()))
    assert client.get(path, headers=headers).status_code == 401


def scheduled_pickup(review, monkeypatch, *, count=1, last_day_offset=4):
    from zoneinfo import ZoneInfo
    from app import services

    client = review[0]
    zone = ZoneInfo("Asia/Taipei")
    today = datetime.now(zone).date()
    start, end = today.isoformat(), (today + timedelta(days=last_day_offset)).isoformat()
    kind = "general" if count == 1 else "chronic_refill"
    payload = rx_preview(review, monkeypatch, count=count, kind=kind,
                         pickup_updates={"issued_date":start, "pickup_window_start":start, "pickup_window_end":end})
    batches = [rx_batch(i, window_start=start, window_end=end) for i in range(1, count + 1)]
    created = client.post(RX_CREATE, json={**payload, "batches":batches})
    assert created.status_code == 200, created.text
    monkeypatch.setattr(services, "settings", replace(services.settings, prescription_pickup_enabled=True))
    return f"{RX_LIST}/{created.json()['prescription_id']}", batches, today, zone


def set_pickup_notice(client, path, day, at, *, sequence=1, revision=1, key=None):
    return client.put(f"{path}/batches/{sequence}/reminder", json={
        "idempotency_key":key or f"schedule-{uuid4()}", "revision":revision,
        "reminder_date":day.isoformat() if day else None, "reminder_time":at,
    })


def test_pickup_reminder_requires_explicit_date_time_window_and_unique_version(review, monkeypatch):
    from app.models import Reminder
    client, _, _, _, actor, _, factory = review
    path, _, today, _ = scheduled_pickup(review, monkeypatch)
    tomorrow = today + timedelta(days=1)
    assert set_pickup_notice(client, path, tomorrow, None).status_code == 422
    assert set_pickup_notice(client, path, today - timedelta(days=1), "09:42").status_code == 422
    assert set_pickup_notice(client, path, today + timedelta(days=5), "09:42").status_code == 422
    actor.account_id = 99
    assert set_pickup_notice(client, path, tomorrow, "09:42").status_code == 404
    actor.account_id = 8
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = [pool.submit(set_pickup_notice, client, path, tomorrow, "09:42", key=key)
                    for key in ("parallel-notice-a", "parallel-notice-b")]
        responses = [future.result() for future in outcomes]
    assert sorted(response.status_code for response in responses) == [200,409]
    selected = next(i for i, response in enumerate(responses) if response.status_code == 200)
    key = ("parallel-notice-a", "parallel-notice-b")[selected]
    receipt = responses[selected].json()
    assert receipt["revision"] == 2 and receipt["pickup_reminder"]["reminder_time"] == "09:42"
    assert set_pickup_notice(client, path, tomorrow, "09:42", key=key).json() == receipt
    assert set_pickup_notice(client, path, tomorrow, "09:43", key=key).status_code == 409
    batch = client.get(path).json()["batches"][0]
    assert batch["planned_date"] is None and batch["actual_date"] is None
    with transaction(factory) as db:
        assert db.scalar(select(func.count(Reminder.id)).where(Reminder.pickup_batch_id==UUID(batch["id"]))) == 1
    cancelled = set_pickup_notice(client, path, None, None, revision=2)
    assert cancelled.status_code == 200 and cancelled.json()["pickup_reminder"] is None
    assert client.get(path).json()["batches"][0]["pickup_reminder"]["status"] == "cancelled"
    monkeypatch.setattr(main, "settings", replace(main.settings, prescription_pickup_enabled=False))
    assert set_pickup_notice(client, path, tomorrow, "09:42", revision=3).status_code == 503


def test_chronic_pickup_changes_revoke_or_explicitly_keep_by_batch(review, monkeypatch):
    client = review[0]
    path, batches, today, _ = scheduled_pickup(review, monkeypatch, count=3)
    tomorrow = today + timedelta(days=1)
    for sequence in (1, 2, 3):
        assert set_pickup_notice(client, path, tomorrow, "12:15", sequence=sequence).status_code == 200

    def change(sequence, revision, **values):
        body = {**batches[sequence - 1], **values}
        body.pop("sequence")
        return client.put(f"{path}/batches/{sequence}", json={
            **body, "revision":revision, "idempotency_key":f"pickup-change-{uuid4()}",
        })

    assert change(1, 2, status="partially_collected", actual_date=today.isoformat(),
                  keep_pickup_reminder=True).status_code == 200
    assert change(2, 2, status="partially_collected", actual_date=today.isoformat()).status_code == 200
    results = client.get(path).json()["batches"]
    assert [batch["pickup_reminder"]["status"] for batch in results] == ["pending", "cancelled", "pending"]
    assert change(1, 3, status="partially_collected", actual_date=today.isoformat(),
                  planned_date=tomorrow.isoformat(), keep_pickup_reminder=True).status_code == 200
    assert set_pickup_notice(client, path, tomorrow, "13:45", revision=4).status_code == 200
    assert change(1, 5, status="collected", actual_date=today.isoformat(), planned_date=tomorrow.isoformat()).status_code == 200
    assert change(3, 2, status="cancelled").status_code == 200
    results = client.get(path).json()["batches"]
    assert [batch["pickup_reminder"]["status"] for batch in results] == ["cancelled"] * 3
    assert set_pickup_notice(client, path, tomorrow, "14:00", revision=6).status_code == 409
    assert set_pickup_notice(client, path, tomorrow, "14:00", sequence=3, revision=3).status_code == 409


def test_pickup_dispatch_restarts_snoozes_and_acknowledges_without_collecting(review, monkeypatch):
    from app import services
    from app.models import PrescriptionPickupBatch, Reminder

    client, _, _, _, _, _, factory = review
    path, _, today, zone = scheduled_pickup(review, monkeypatch)
    tomorrow = today + timedelta(days=1)
    saved = set_pickup_notice(client, path, tomorrow, "14:30")
    assert saved.status_code == 200, saved.text
    notice = saved.json()["pickup_reminder"]
    batch_id = UUID(saved.json()["batch_id"])
    due = datetime.combine(tomorrow, datetime.strptime("14:30", "%H:%M").time(), tzinfo=zone)
    env = {**os.environ, "VOCARE_PRESCRIPTION_PICKUP_ENABLED":"1",
           "DATABASE_URL":os.environ["VOCARE_MED_REVIEW_TEST_DATABASE_URL"]}
    code = ("from datetime import datetime; from app.services import VoCareService; "
            "import sys; VoCareService().process_due_reminders(datetime.fromisoformat(sys.argv[1]))")
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(subprocess.run, [sys.executable, "-B", "-c", code, due.isoformat()],
                               env=env, capture_output=True, text=True, timeout=20) for _ in range(2)]
        for worker in workers:
            completed = worker.result()
            assert completed.returncode == 0, completed.stderr

    def notifications():
        with transaction(factory) as db:
            return list(db.scalars(select(ReminderNotification).where(
                ReminderNotification.reminder_id == notice["id"]).order_by(ReminderNotification.id)))

    assert [row.action for row in notifications()] == ["notified"]
    active = services.VoCareService(factory)
    monkeypatch.setattr(services, "utc_now", lambda: due)
    snoozed = active.update_reminder_notification(notifications()[0].id, "snoozed")
    assert snoozed["source_type"] == "pickup" and snoozed["pickup_batch_id"] == batch_id
    active.process_due_reminders(due + timedelta(minutes=5))
    assert [row.action for row in notifications()] == ["snoozed"]
    restarted = services.VoCareService(factory)
    redue = due + timedelta(minutes=services.settings.reminder_snooze_minutes)
    restarted.process_due_reminders(redue)
    restarted.process_due_reminders(redue)
    assert [row.action for row in notifications()] == ["snoozed", "notified"]
    monkeypatch.setattr(services, "utc_now", lambda: redue)
    notified = notifications()[-1].id
    assert restarted.update_reminder_notification(notified, "completed")["action"] == "completed"
    assert restarted.update_reminder_notification(notified, "completed")["action"] == "completed"
    with transaction(factory) as db:
        assert db.get(PrescriptionPickupBatch, batch_id).status == "not_collected"
        assert db.get(Reminder, notice["id"]).status == "completed"


def test_pickup_dispatch_withdraws_existing_notification_on_revocation_or_reschedule(review, monkeypatch):
    from app import services
    from app.models import Reminder
    from app.schemas import AuthUser

    client, _, _, _, _, _, factory = review
    path, batches, today, zone = scheduled_pickup(review, monkeypatch, count=2)
    tomorrow = today + timedelta(days=1)
    reminders = [set_pickup_notice(client, path, tomorrow, "14:30", sequence=i).json()["pickup_reminder"]
                 for i in (1,2)]
    due = datetime.combine(tomorrow, datetime.strptime("14:30", "%H:%M").time(), tzinfo=zone)
    service = services.VoCareService(factory)
    service.process_due_reminders(due)
    def viewer(account, profile, role):
        return AuthUser(account_id=account, profile_id=profile, role=role, email="test@example.com",
                        name="虛構帳號", is_active=True, created_at=due)

    ids = {item["id"] for item in reminders}
    def pending(user):
        return {row["source_id"] for row in service.list_reminder_notifications(3, pending_only=True, viewer=user)
                if row["source_type"] == "pickup"} & ids

    assert pending(viewer(8,80,"family")) == ids
    assert pending(viewer(99,90,"family")) == set()
    assert pending(viewer(7,3,"senior")) == ids
    body = {**batches[0], "planned_date":tomorrow.isoformat(), "revision":2, "idempotency_key":"reschedule-notice"}
    body.pop("sequence")
    assert client.put(f"{path}/batches/1", json=body).status_code == 200
    assert pending(viewer(7,3,"senior")) == {reminders[1]["id"]}
    with transaction(factory) as db:
        db.get(SeniorFamilyLink, (3,80)).can_view_health = False
    try:
        assert set_pickup_notice(client, path, tomorrow, "15:00", sequence=2, revision=2).status_code == 403
        assert pending(viewer(7,3,"senior")) == set()
        with transaction(factory) as db:
            assert all(db.get(Reminder, rid).status == "cancelled" for rid in ids)
            actions = set(db.scalars(select(ReminderNotification.action).where(ReminderNotification.reminder_id.in_(ids))))
            assert actions == {"skipped"}
    finally:
        with transaction(factory) as db:
            db.get(SeniorFamilyLink, (3,80)).can_view_health = True
    assert pending(viewer(7,3,"senior")) == set()


def test_pickup_concurrent_replacement_and_cancellation_leave_no_stale_delivery(review, monkeypatch):
    from app import services
    from app.models import Reminder

    client, _, _, _, _, _, factory = review
    path, batches, today, zone = scheduled_pickup(review, monkeypatch)
    tomorrow = today + timedelta(days=1)
    original = set_pickup_notice(client, path, tomorrow, "14:30").json()
    def cancel_batch(revision):
        body = {**batches[0], "status":"cancelled", "revision":revision,
                "idempotency_key":f"cancel-race-{uuid4()}"}
        body.pop("sequence")
        return client.put(f"{path}/batches/1", json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        replacement = pool.submit(set_pickup_notice, client, path, tomorrow, "14:45", revision=2)
        cancellation = pool.submit(cancel_batch, 2)
        statuses = replacement.result().status_code, cancellation.result().status_code
    assert sorted(statuses) == [200,409]
    if statuses[1] == 409:
        assert cancel_batch(3).status_code == 200
    scheduler = services.VoCareService(factory)
    for minute in (30,45):
        trigger = datetime.combine(tomorrow, datetime.strptime(f"14:{minute}", "%H:%M").time(), tzinfo=zone)
        scheduler.process_due_reminders(trigger)
    with transaction(factory) as db:
        query = select(Reminder.id).where(Reminder.pickup_batch_id == UUID(original["batch_id"]))
        assert not db.scalar(select(ReminderNotification.id).where(ReminderNotification.reminder_id.in_(query)))
        assert not db.scalar(query.where(Reminder.status.in_(("pending","snoozed"))))


def test_pickup_snooze_rejects_time_past_batch_window(review, monkeypatch):
    from app import services
    client, _, _, _, _, _, factory = review
    path, _, today, zone = scheduled_pickup(review, monkeypatch, last_day_offset=1)
    tomorrow = today + timedelta(days=1)
    saved = set_pickup_notice(client, path, tomorrow, "23:56")
    assert saved.status_code == 200
    due = datetime.combine(tomorrow, datetime.strptime("23:56", "%H:%M").time(), tzinfo=zone)
    scheduler = services.VoCareService(factory)
    scheduler.process_due_reminders(due)
    with transaction(factory) as db:
        nid = db.scalar(select(ReminderNotification.id).where(
            ReminderNotification.reminder_id == saved.json()["pickup_reminder"]["id"]))
    monkeypatch.setattr(services, "utc_now", lambda: due)
    with pytest.raises(services.ConflictError, match="超出"):
        scheduler.update_reminder_notification(nid, "snoozed")
    scheduler.process_due_reminders(due + timedelta(minutes=10))
    with transaction(factory) as db:
        assert db.get(ReminderNotification, nid).action == "skipped"
