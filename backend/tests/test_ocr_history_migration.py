"""OCR history migrations: 0034 strips raw lines and round-trips states; 0035 minimizes stored OCR."""
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def test_raw_lines_are_stripped_and_states_downgrade_safely():
    url = os.getenv("OCR_HISTORY_MIGRATION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires an empty, isolated PostgreSQL database")
    assert (make_url(url).database or "").endswith("_test")
    root = Path(__file__).resolve().parent.parent
    env = {"PATH": os.defpath, "DATABASE_URL": url, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1",
           "JWT_SECRET": token_urlsafe(64)}

    def alembic(*args):
        result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    alembic("upgrade", "20261204_0033")
    engine = create_engine(url)
    try:
        with engine.begin() as db:
            senior = db.scalar(text("INSERT INTO seniors (name) VALUES ('虛構長者') RETURNING id"))
            db.execute(text("""INSERT INTO medication_ocr_history (id, senior_id, creator_role, recognized_at,
                expires_at, updated_at, document_type, medication_count, status, original)
                VALUES (gen_random_uuid(), :s, 'family', now(), now(), now(), 'medication_bag', 1, 'saved',
                CAST(:o AS jsonb))"""), {"s": senior, "o": '{"rows": [], "ocr_lines": [{"text": "姓名 王小明"}]}'})
        alembic("upgrade", "head")
        with engine.begin() as db:
            assert db.scalar(text("SELECT original::text FROM medication_ocr_history")) == '{"rows": []}'
            db.execute(text("""INSERT INTO medication_ocr_history (id, senior_id, creator_role, recognized_at,
                expires_at, updated_at, document_type, medication_count, status, failure_reason, original)
                VALUES (gen_random_uuid(), :s, 'family', now(), now(), now(), 'unknown', 0, 'failed', 'busy',
                '{}'::jsonb), (gen_random_uuid(), :s, 'senior', now(), now(), now(), 'unknown', 0, 'cancelled',
                NULL, '{}'::jsonb)"""), {"s": senior})
            with pytest.raises(Exception):
                with db.begin_nested():
                    db.execute(text("UPDATE medication_ocr_history SET raw_ocr = '[]'::jsonb WHERE status = 'saved'"))
        alembic("downgrade", "20261204_0033")
        with engine.connect() as db:
            assert sorted(db.scalars(text("SELECT status FROM medication_ocr_history"))) == ["recognized", "saved"]
        alembic("upgrade", "head")
    finally:
        engine.dispose()


def test_0035_removes_stored_ocr_text_and_keeps_confirmed_pickup_data():
    """20261204_0035: prescription source rows, live drafts and history lose OCR text and coordinates."""
    import json

    url = os.getenv("OCR_HISTORY_MIGRATION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires an isolated PostgreSQL database")
    assert (make_url(url).database or "").endswith("_test")
    root = Path(__file__).resolve().parent.parent
    env = {"PATH": os.defpath, "DATABASE_URL": url, "APP_ENV": "test", "VOCARE_SKIP_DOTENV": "1",
           "JWT_SECRET": token_urlsafe(64)}

    def alembic(*args):
        result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    engine = create_engine(url)
    with engine.connect() as db:
        current = db.scalar(text("SELECT version_num FROM alembic_version")) if db.scalar(
            text("SELECT to_regclass('alembic_version')")) else None
    alembic("downgrade" if current == "20261204_0035" else "upgrade", "20261204_0034")
    source = {"sources": [{"view": "original", "source_line_index": 3, "raw_text": "王小明 普拿疼",
                           "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "confidence": .9}]}
    reviewed = {"format": "reviewed-v1", "confirmed": {"name": "普拿疼", "dosage": "1 錠"}, "dosage_unit": "錠",
                "origin_row_id": None, "ocr": {"row_id": "r1", "ocr_index": 1, "fields": {"name": {
                    "status": "extracted", "candidate_value": "普拿疼",
                    "candidates": [{"value": "普拿疼", "confidence": .9, **source}]}}}}
    evidence = {"format": "ocr-evidence-v1", "evidence": {
        "classification": {"reason": "prescription_heading", "sources": source["sources"]},
        "ocr_lines": [{**source["sources"][0], "raw_text": "身分證 A123456789"}] * 4,
        "corroborating_ocr_lines": [], "unassigned_source_line_indices": [0, 1]}}
    try:
        with engine.begin() as db:
            senior = db.scalar(text("INSERT INTO seniors (name) VALUES ('虛構長者') RETURNING id"))
            prescription = db.scalar(text("""INSERT INTO prescriptions (id, senior_id, source_draft_id,
                source_confirmation_id, source_plan_id, request_key, request_digest, issued_date, prescription_type,
                approved_pickup_count) VALUES (gen_random_uuid(), :s, gen_random_uuid(), gen_random_uuid(),
                gen_random_uuid(), 'k', 'd', '2026-12-04', 'chronic_refill', 3) RETURNING id"""), {"s": senior})
            for index, payload in ((0, evidence), (1, reviewed)):
                db.execute(text("""INSERT INTO prescription_source_rows (id, prescription_id, ocr_index, candidates)
                    VALUES (gen_random_uuid(), :p, :i, CAST(:c AS jsonb))"""),
                           {"p": prescription, "i": index, "c": json.dumps(payload, ensure_ascii=False)})
            account = db.scalar(text("""INSERT INTO user_accounts (email, password_hash, role, senior_id)
                VALUES ('ocr-0035@example.com', 'synthetic', 'senior', :s) RETURNING id"""), {"s": senior})
            db.execute(text("""INSERT INTO medication_review_drafts (id, senior_id, creator_account_id, schema_version,
                revision, created_at, expires_at, structure) VALUES (gen_random_uuid(), :s, :a, 1, 1, now(),
                now() + interval '30 minutes', CAST(:c AS jsonb))"""), {"s": senior, "a": account, "c": json.dumps(
                {"document_type": "prescription", "rows": [reviewed["ocr"]], "prescription": None,
                 "ocr_evidence": evidence["evidence"]}, ensure_ascii=False)})
            db.execute(text("""INSERT INTO medication_ocr_history (id, senior_id, creator_role, recognized_at,
                expires_at, updated_at, document_type, medication_count, status, original, raw_ocr, raw_ocr_expires_at)
                VALUES (gen_random_uuid(), :s, 'family', now(), now(), now(), 'prescription', 1, 'saved',
                '{"rows": []}'::jsonb, '[{"text": "王小明"}]'::jsonb, now() + interval '7 days')"""), {"s": senior})
        alembic("upgrade", "head")
        with engine.connect() as db:
            rows = dict(db.execute(text("SELECT ocr_index, candidates FROM prescription_source_rows "
                                        "WHERE prescription_id = :p"), {"p": prescription}).all())
            structure = db.scalar(text("SELECT structure FROM medication_review_drafts WHERE senior_id = :s"),
                                  {"s": senior})
            raw = db.scalar(text("SELECT raw_ocr FROM medication_ocr_history WHERE senior_id = :s"), {"s": senior})
        dumped = json.dumps([rows, structure], ensure_ascii=False)
        for secret in ("raw_text", "polygon", "王小明", "A123456789", "ocr_evidence"):
            assert secret not in dumped, secret
        assert raw is None
        assert rows[0]["format"] == "ocr-audit-v1" and rows[0]["ocr_line_count"] == 4
        assert rows[0]["classification_reason"] == "prescription_heading"
        assert rows[1]["confirmed"] == {"name": "普拿疼", "dosage": "1 錠"} and rows[1]["dosage_unit"] == "錠"
        assert rows[1]["ocr"]["fields"]["name"]["candidates"][0]["sources"] == [{"view": "original", "index": 3,
                                                                              "confidence": .9}]
        assert structure["ocr_audit"]["unassigned_line_count"] == 2
        alembic("downgrade", "20261204_0034")  # the audit row is removed; confirmed rows stay readable
        with engine.connect() as db:
            assert db.scalar(text("SELECT count(*) FROM prescription_source_rows WHERE prescription_id = :p"),
                             {"p": prescription}) == 1
        alembic("upgrade", "head")
    finally:
        with engine.begin() as db:
            db.execute(text("DELETE FROM user_accounts WHERE email = 'ocr-0035@example.com'"))
            db.execute(text("DELETE FROM seniors WHERE name = '虛構長者'"))
        engine.dispose()
