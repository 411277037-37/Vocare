"""Local, opt-in bridge from the existing scan request to the OCR experiment."""
from __future__ import annotations

import base64
from datetime import timedelta
from io import BytesIO
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from PIL import Image, ImageOps
from pydantic import ValidationError

from app.config import settings
from app.medication_ai import validate_image_data_url
from app.ocr_privacy import mask_identifiers, redact_draft
from app.schemas import MedicationDocumentDraft

_SLOT = BoundedSemaphore(1)
_ROOT = Path(__file__).resolve().parents[2]


class DraftUnavailable(RuntimeError):
    def __init__(self, message, reason="unavailable"):
        super().__init__(message)
        self.reason = reason


def _prepare_image(data_url: str, destination: Path) -> None:
    data = base64.b64decode(validate_image_data_url(data_url).split(",", 1)[1], validate=True)
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > 16_000_000 or getattr(source, "n_frames", 1) != 1:
                raise ValueError("請選擇單張照片並縮小尺寸")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((2400, 2400))
            image.save(destination, format="PNG")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("照片無法讀取，請重新拍攝") from exc


# ---------------------------------------------------------------------------
# Recognition history: a durable, photo-free summary of each upload recognition.
# Rows are written in the same transaction as the review draft operations, so a
# history entry never claims a state the draft store did not reach.
# ---------------------------------------------------------------------------

HISTORY_STATUSES = ("recognized", "confirmed", "saved", "superseded", "cancelled", "failed", "expired")
FAILURE_REASONS = ("invalid_image", "not_configured", "busy", "recognition_failed")
HISTORY_DOCUMENT_TYPES = ("medication_bag", "medication_list", "prescription", "receipt_detail", "unknown")
MEDICATION_FIELDS = ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")
PICKUP_FIELDS = ("issued_date", "prescription_type", "pickup_count", "picked_up_count", "pickup_window_start",
                 "pickup_window_end", "planned_pickup_date", "actual_pickup_date", "pickup_status")
_MAX_OCR_LINES = 400


def _history_text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text[:200] or None


# Raw OCR text can carry the patient's name, ID number, address, phone and the prescriber. Durable history keeps
# only the medication/pickup field candidates and the reviewer's corrections. Raw lines are optional, de-identified
# and expire (VOCARE_MEDICATION_OCR_RAW_RETENTION_DAYS, default 7, 0 = never stored).
_REDACTED_LINE = "〔個資已遮蔽〕"
_SENSITIVE_LABELS = re.compile(
    r"姓名|病患|病人|患者|身分證|身份證|證號|統一編號|出生|生日|年齡|性別|電話|手機|地址|住址|病歷|健保卡|卡號|"
    r"醫師|藥師|調劑|醫院代號|機構代號|就醫序號|會員|帳號|patient|birth|phone|tel[:：.]|address|mrn",
    re.IGNORECASE)


def deidentify_line(text: str) -> str:
    """Drop lines that label personal data, then mask identifiers left in the rest."""
    text = (text or "").strip()[:200]
    if not text:
        return ""
    if _SENSITIVE_LABELS.search(re.sub(r"〔[^〕]*〕", "", text)):  # not the 〔證號〕 mask itself
        return _REDACTED_LINE
    return mask_identifiers(text)


def raw_retention():
    days = max(0, min(int(settings.medication_ocr_raw_retention_days), 30))
    return timedelta(days=days) if days else None


def record_recognition(session, *, draft: MedicationDocumentDraft, reference, senior_id, actor, role, now):
    """Store the field candidates of an upload draft. Image, polygons and identifiable raw text are never kept."""
    from app.models import MedicationOcrHistory

    rows = [{"row_id": str(reference["row_ids"][row.row_id]), "ocr_index": row.row_id,
             "fields": {key: _history_text(row.fields[key].candidate_value) if key in row.fields else None
                        for key in MEDICATION_FIELDS}}
            for row in draft.medications]
    prescription = ({key: _history_text(field.candidate_value) for key, field in draft.prescription.items()
                     if key in PICKUP_FIELDS} if draft.prescription else None)
    retention = raw_retention()
    raw = None
    if retention is not None:
        raw = [{"view": line.view, "index": line.source_line_index, "text": deidentify_line(line.raw_text),
                "confidence": round(float(line.confidence), 3)}
               for line in [*draft.ocr_lines, *draft.corroborating_ocr_lines][:_MAX_OCR_LINES]]
    session.add(MedicationOcrHistory(
        id=reference["draft_id"], senior_id=senior_id, creator_account_id=actor,
        creator_role="senior" if role == "senior" else "family",
        recognized_at=now, expires_at=reference["expires_at"], updated_at=now,
        document_type=draft.document_type, medication_count=len(draft.medications), status="recognized",
        original={"rows": rows, "prescription": prescription, "suggested_purpose": draft.suggested_purpose,
                  "warnings": [w[:64] for w in draft.warnings[:20]],
                  "ocr_line_count": len(draft.ocr_lines) + len(draft.corroborating_ocr_lines)},
        raw_ocr=raw, raw_ocr_expires_at=now + retention if retention is not None else None,
    ))


def record_failure(session, *, senior_id, actor, role, reason, now):
    """A failed recognition keeps only when and why: no image, OCR text or candidates exist to store."""
    from uuid import uuid4
    from app.models import MedicationOcrHistory

    session.add(MedicationOcrHistory(
        id=uuid4(), senior_id=senior_id, creator_account_id=actor,
        creator_role="senior" if role == "senior" else "family",
        recognized_at=now, expires_at=now, updated_at=now, document_type="unknown", medication_count=0,
        status="failed", failure_reason=reason if reason in FAILURE_REASONS else "recognition_failed",
        original={"rows": [], "prescription": None, "suggested_purpose": None, "warnings": [], "ocr_line_count": 0},
    ))


def mark_cancelled(session, draft_id, now):
    """The reviewer abandoned the draft: keep the summary and field candidates, drop raw OCR text at once."""
    from app.models import MedicationOcrHistory

    entry = session.get(MedicationOcrHistory, draft_id, with_for_update=True)
    if entry is not None and entry.status in {"recognized", "confirmed"}:
        entry.status, entry.updated_at, entry.expires_at = "cancelled", now, now
        entry.raw_ocr, entry.raw_ocr_expires_at = None, None


def purge_expired_raw_ocr(session_factory=None, *, limit=500):
    """Remove de-identified raw OCR text past its retention; summaries and corrections stay."""
    from sqlalchemy import func, select, update
    from app.database import transaction
    from app.models import MedicationOcrHistory as H

    with transaction(session_factory) as session:
        due = (select(H.id).where(H.raw_ocr.is_not(None), H.raw_ocr_expires_at <= func.clock_timestamp())
               .order_by(H.raw_ocr_expires_at).limit(limit).with_for_update(skip_locked=True))
        return session.execute(update(H).where(H.id.in_(due)).values(raw_ocr=None, raw_ocr_expires_at=None)
                               .execution_options(synchronize_session=False)).rowcount


def mark_superseded(session, draft_id, replacement_id, now):
    from app.models import MedicationOcrHistory

    entry = session.get(MedicationOcrHistory, draft_id, with_for_update=True)
    if entry is not None and entry.status != "saved":
        entry.status, entry.superseded_by, entry.updated_at = "superseded", replacement_id, now


def mark_confirmed(session, draft_id, snapshot: dict, now):
    from app.models import MedicationOcrHistory

    entry = session.get(MedicationOcrHistory, draft_id, with_for_update=True)
    if entry is None or entry.status in {"saved", "superseded"}:
        return
    entry.status, entry.updated_at = "confirmed", now
    entry.confirmed = {
        "purpose": snapshot.get("purpose"), "confirmed_at": now.isoformat(),
        "rows": [{"row_id": row["row_id"], "kind": row["kind"], "origin_row_id": row.get("origin_row_id"),
                  "values": {key: _history_text(row["values"].get(key)) for key in MEDICATION_FIELDS}}
                 for row in snapshot.get("medication_rows") or []],
        "pickup": ({key: _history_text(value) for key, value in snapshot["pickup"].items() if key in PICKUP_FIELDS}
                   if snapshot.get("pickup") else None),
    }


def mark_saved(session, draft_id, result: dict, now):
    from app.models import MedicationOcrHistory

    entry = session.get(MedicationOcrHistory, draft_id, with_for_update=True)
    if entry is not None:
        entry.status, entry.result, entry.updated_at = "saved", result, now


def history_differences(original: dict, confirmed: dict | None) -> list[dict]:
    """Compare OCR candidates with the reviewer's confirmed values, row by row."""
    if not confirmed:
        return []
    originals = {row["row_id"]: row for row in original.get("rows", [])}
    seen = set()
    changes = []
    for position, row in enumerate(confirmed.get("rows", []), start=1):
        source = originals.get(row["row_id"]) if row["kind"] == "ocr" else None
        if source is not None:
            seen.add(row["row_id"])
        fields = []
        for key in MEDICATION_FIELDS:
            before = source["fields"].get(key) if source else None
            after = row["values"].get(key)
            if before != after:
                fields.append({"field": key, "ocr": before, "confirmed": after})
        change = ("split" if row["kind"] == "split" else "added" if row["kind"] == "manual"
                  else "modified" if fields else "unchanged")
        changes.append({"position": position, "row_id": row["row_id"], "change": change, "fields": fields})
    for row_id, source in originals.items():
        if row_id not in seen:
            changes.append({"position": None, "row_id": row_id, "change": "removed",
                            "fields": [{"field": key, "ocr": value, "confirmed": None}
                                       for key, value in source["fields"].items() if value is not None]})
    before, after = original.get("prescription"), confirmed.get("pickup")
    if before is not None and after is not None:
        fields = [{"field": key, "ocr": before.get(key), "confirmed": after.get(key)} for key in PICKUP_FIELDS
                  if before.get(key) != after.get(key)]
        changes.append({"position": None, "row_id": None, "change": "modified" if fields else "unchanged",
                        "section": "pickup", "fields": fields})
    return changes


class OcrHistoryStore:
    """Read side. Entries are scoped to the account that ran the recognition, like drafts and prescriptions."""

    def __init__(self, review):
        self.review = review

    @staticmethod
    def _status(now):
        from sqlalchemy import case
        from app.models import MedicationOcrHistory as H

        return case((H.status.in_(("recognized", "confirmed")) & (H.expires_at <= now), "expired"), else_=H.status)

    @staticmethod
    def _summary(entry, status):
        confirmed = entry.confirmed or {}
        result = entry.result or {}
        return {
            "id": str(entry.id), "recognized_at": entry.recognized_at, "updated_at": entry.updated_at,
            "expires_at": entry.expires_at, "document_type": entry.document_type,
            "medication_count": entry.medication_count, "status": status, "creator_role": entry.creator_role,
            "purpose": confirmed.get("purpose"),
            "confirmed_count": len(confirmed["rows"]) if confirmed.get("rows") is not None else None,
            "changed_count": sum(1 for item in history_differences(entry.original, entry.confirmed)
                                 if item["change"] != "unchanged"),
            "result": ({"kind": result.get("kind"), "medication_count": result.get("medication_count"),
                        "prescription_saved": result.get("kind") == "prescription"} if result else None),
            "superseded_by": str(entry.superseded_by) if entry.superseded_by else None,
            "failure_reason": entry.failure_reason,
        }

    def list(self, actor, senior_id, *, auth_session_id=None, date_from=None, date_to=None,
             document_type=None, status=None, limit=50, offset=0):
        from datetime import datetime, time, timedelta
        from zoneinfo import ZoneInfo
        from sqlalchemy import func, select
        from app.database import transaction
        from app.models import MedicationOcrHistory as H

        zone = ZoneInfo(settings.app_timezone)
        with transaction(self.review.session_factory) as session:
            self.review._authorize(session, actor, senior_id, auth_session_id)
            now = session.scalar(select(func.clock_timestamp()))
            effective = self._status(now)
            query = select(H, effective).where(H.creator_account_id == actor, H.senior_id == senior_id)
            if date_from is not None:
                query = query.where(H.recognized_at >= datetime.combine(date_from, time.min, zone))
            if date_to is not None:
                query = query.where(H.recognized_at < datetime.combine(date_to + timedelta(days=1), time.min, zone))
            if document_type is not None:
                query = query.where(H.document_type == document_type)
            if status is not None:
                query = query.where(effective == status)
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            rows = session.execute(query.order_by(H.recognized_at.desc(), H.id).limit(limit).offset(offset)).all()
            return {"items": [self._summary(entry, state) for entry, state in rows], "total": total,
                    "limit": limit, "offset": offset}

    def get(self, actor, senior_id, entry_id, *, auth_session_id=None):
        from fastapi import HTTPException
        from sqlalchemy import func, select
        from app.database import transaction
        from app.models import MedicationOcrHistory as H

        with transaction(self.review.session_factory) as session:
            self.review._authorize(session, actor, senior_id, auth_session_id)
            now = session.scalar(select(func.clock_timestamp()))
            found = session.execute(select(H, self._status(now)).where(
                H.id == entry_id, H.creator_account_id == actor, H.senior_id == senior_id)).first()
            if found is None:
                raise HTTPException(404, "找不到這筆辨識紀錄")
            entry, status = found
            raw_live = entry.raw_ocr is not None and entry.raw_ocr_expires_at and entry.raw_ocr_expires_at > now
            original = {key: value for key, value in entry.original.items() if key != "ocr_lines"}
            return {**self._summary(entry, status), "original": original, "confirmed": entry.confirmed,
                    "differences": history_differences(entry.original, entry.confirmed),
                    "raw_ocr": entry.raw_ocr if raw_live else None,
                    "raw_ocr_expires_at": entry.raw_ocr_expires_at if raw_live else None}


def analyze_document_draft(data_url: str) -> MedicationDocumentDraft:
    python, det, rec = (settings.medication_draft_python, settings.medication_draft_det_model,
                        settings.medication_draft_rec_model)
    paths = [Path(value) for value in (python, det, rec)]
    if (not all(path.is_absolute() for path in paths) or not paths[0].is_file()
            or not all(path.is_dir() for path in paths[1:])):
        raise DraftUnavailable("本機文件辨識模型尚未配置，可改用手動核對", "not_configured")
    if not _SLOT.acquire(blocking=False):
        raise DraftUnavailable("本機文件辨識忙碌，請稍後再試", "busy")
    try:
        with TemporaryDirectory(prefix="vocare-document-draft-") as directory:
            image = Path(directory, "document.png")
            output = Path(directory, "draft.json")
            _prepare_image(data_url, image)
            try:
                subprocess.run(
                    [python, "-B", "-m", "backend.app.medication_document_worker",
                     str(image), str(output), det, rec],
                    cwd=_ROOT, check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                draft = MedicationDocumentDraft.model_validate_json(output.read_bytes())
            except (OSError, subprocess.SubprocessError, ValidationError) as exc:
                raise DraftUnavailable("文件辨識暫時無法完成，請重拍或改用手動核對", "recognition_failed") from exc
        # Personal data is masked here, before the draft reaches the database, the history or the browser.
        return redact_draft(draft)[0]
    finally:
        _SLOT.release()
