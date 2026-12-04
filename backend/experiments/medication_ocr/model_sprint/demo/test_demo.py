"""Drive actual OCR and review routes against a disposable PostgreSQL database."""
import base64
from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unicodedata

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import main
from app.database import transaction
from app.models import Medication, MedicationRecord, Prescription, Reminder, Senior, UserAccount

HERE = Path(__file__).parent
API = "/api/v1/medications/document-draft"
SENIOR = 8020


def canonical(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).casefold().split()) if value is not None else ""


def count(model):
    with transaction() as db:
        return db.scalar(select(func.count()).select_from(model))


def post(client, path, data):
    result = client.post(path, json=data)
    assert result.status_code == 200, result.text
    return result.json()


def public_fields(draft, reference):
    evidence = {(source["view"], source["source_line_index"]): source
                for source in draft["ocr_lines"] + draft["corroborating_ocr_lines"]}
    assert evidence and all(evidence[(line["view"], line["source_line_index"])] == line
                            for line in draft["classification"]["sources"])
    assert draft["classification"]["sources"]
    assert len(draft["medications"]) == len(reference)
    report = []
    for row, expected in zip(draft["medications"], reference):
        assert set(row["fields"]) == set(expected)
        reviewed = {}
        for key, field in row["fields"].items():
            value = field["candidate_value"]
            assert field["confirmed_value"] is None and field["confirmation_status"] == "pending"
            if field["status"] in {"low_confidence", "conflict", "ambiguous", "row_unverified"}:
                assert value is None
            sources = [source for option in field["candidates"] for source in option["sources"]]
            assert all(evidence[(source["view"], source["source_line_index"])] == source
                       for source in sources)
            if value is not None:
                assert sources
            status = ("correct" if canonical(value) == canonical(expected[key]) else
                      "missing" if value is None else "needs_correction")
            reviewed[key] = dict(ocr=value, reviewed=expected[key], result=status,
                                 status=field["status"], sources=sources)
        report.append(reviewed)
    return report


def test_three_document_demo(monkeypatch):
    assert os.environ["APP_ENV"] == "test"
    assert os.environ["DATABASE_URL"].endswith("/vocare_ocr_demo_test")
    with transaction() as db:
        db.add(Senior(id=SENIOR, name="OCR Demo 虛構長者"))
        db.flush()
        db.add(UserAccount(id=SENIOR, email="ocr-demo@example.invalid", role="senior",
                           senior_id=SENIOR, password_hash="synthetic"))
        today = db.scalar(select(func.current_date()))
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: SimpleNamespace(account_id=SENIOR, role="senior", profile_id=SENIOR, session_id=None))
    client = TestClient(main.app)
    manifest = json.loads((HERE.parent / "validation-manifest.json").read_text())
    summaries = []
    for path in sorted((HERE / "images").glob("*.png")):
        item, = [row for row in manifest if row["file"] == path.name]
        photo = path.read_bytes()
        assert sha256(photo).hexdigest() == item["sha256"]
        is_rx = item["kind"] == "prescription"
        purpose = "pickup_management" if is_rx else "medication_management"
        before = [count(table) for table in (Medication, Prescription, Reminder, MedicationRecord)]
        draft = post(client, API, {"senior_id": SENIOR, "image_data_url":
                                   "data:image/png;base64," + base64.b64encode(photo).decode()})
        assert draft["document_type"] == item["kind"] and draft["suggested_purpose"] == purpose
        assert draft["confirmed_purpose"] is None
        reviewed = public_fields(draft, item["rows"])
        ref = draft["review"]
        key = dict(senior_id=SENIOR, draft_id=ref["draft_id"], schema_version=1, revision=ref["revision"])
        premature = client.post(f"{API}/submit", json={**key, "idempotency_key": "submit-before-confirm",
                                  "confirmation_id": ref["draft_id"], "plan_id": ref["draft_id"]})
        assert premature.status_code == 409, premature.text
        rows = []
        for row, expected in zip(draft["medications"], item["rows"]):
            values = {**expected, "course_start": None, "course_end": None, "reminder_times": []}
            if values["duration"] is not None:
                values["duration"] = int(values["duration"].removesuffix("天").strip())
            rows.append(dict(row_id=ref["row_ids"][str(row["row_id"])], kind="ocr",
                             origin_row_id=None, values=values))
        start = max(today + timedelta(days=1), date.fromisoformat("2026-12-03"))
        end = start + timedelta(days=7)
        dates = {k: v.isoformat() for k, v in {"start": start, "end": end}.items()}
        assert not is_rx or draft["prescription"]["pickup_window_start"]["candidate_value"] is None
        pickup = dict(issued_date="2026-12-03", prescription_type="general", pickup_count=1, picked_up_count=0,
                      pickup_window_start=dates["start"], pickup_window_end=dates["end"], planned_pickup_date=None,
                      actual_pickup_date=None, pickup_status="not_collected") if is_rx else None
        receipt = post(client, f"{API}/confirm", {**key, "idempotency_key": "demo-confirm",
                       "purpose": purpose, "medication_rows": rows, "pickup": pickup, "document_check":
                       {"actual_count": len(rows), "dosage_units": {row["row_id"]: "錠" for row in rows}}})
        preview = post(client, f"{API}/dry-run", {**key, **receipt, "idempotency_key": "demo-preview"})
        assert [count(table) for table in (Medication, Prescription, Reminder, MedicationRecord)] == before
        request = {**key, **receipt, "plan_id": preview["plan_id"], "idempotency_key": f"demo-submit-{item['kind']}"}
        if is_rx:
            assert not preview["can_submit"] and preview["can_submit_prescription"]
            denied = client.post(f"{API}/submit", json=request)
            assert denied.status_code in (409, 422), denied.text
            created = post(client, f"{API}/prescriptions", {**request, "batches": [
                dict(sequence=1, window_start=dates["start"], window_end=dates["end"],
                     planned_date=None, actual_date=None, status="not_collected")]})
            assert count(Reminder) == before[2]
            result = client.put(f"/api/v1/seniors/{SENIOR}/prescriptions/{created['prescription_id']}/batches/1/reminder",
                                json=dict(revision=1, idempotency_key="demo-manual-reminder",
                                          reminder_date=dates["start"], reminder_time="13:20"))
            assert result.status_code == 200, result.text
            assert [count(Medication), count(Prescription), count(Reminder)] == [before[0], before[1]+1, before[2]+1]
        else:
            assert preview["can_submit"]
            assert [row["values"] for row in preview["medication_rows"]] == [row["values"] for row in rows]
            post(client, f"{API}/submit", request)
            with transaction() as db:
                saved = list(db.scalars(select(Medication).where(Medication.senior_id == SENIOR).order_by(Medication.id)))[-2:]
                assert [(row.name, row.strength, row.dosage, row.reminder_times) for row in saved] == [
                    (r["name"], r["strength"], r["dosage"], []) for r in item["rows"]]
            assert [count(Medication), count(Prescription), count(Reminder)] == [before[0]+2, before[1], before[2]]
        assert count(MedicationRecord) == before[3]
        summaries.append(dict(image=path.name, kind=item["kind"], purpose=purpose,
                              classification=draft["classification"], rows=reviewed,
                              pickup_values_manually_entered=pickup, preview_had_no_writes=True))
    assert len(summaries) == 3
    Path(os.environ["VOCARE_OCR_DEMO_REPORT"]).write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2) + "\n")
