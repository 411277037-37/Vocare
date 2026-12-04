"""Confirmed prescription and pickup transactions."""
from datetime import datetime, time
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.database import transaction
from app.medication_submission import ClockTime, InputDate, MedicationValues, ReviewKey, StrictInput, SubmitRequest, Text, fingerprint
from app.models import (
    MedicationReviewDraft, MedicationReviewSubmission, Prescription, PrescriptionPickupBatch as Batch,
    PrescriptionPickupChange as Change, PrescriptionPickupTransfer as Transfer, PrescriptionSourceRow as SourceRow,
    Reminder, Senior, model_dict,
)
from app.schemas import MedicationDocumentDraft, MedicationReviewReference
from app import medication_document_review as ocr_history, ocr_privacy, pickup_reminders

BatchStatus = Literal["not_collected", "partially_collected", "collected", "cancelled"]
OUTCOMES = {"partially_collected", "collected"}
TERMINAL = {"collected", "cancelled"}
RECEIVED_FIELDS = ("name", "strength", "quantity")
DISCREPANCIES = Literal["as_prescribed", "substituted", "quantity_changed",
                        "substituted_quantity_changed", "missing", "additional"]


class BatchValues(StrictInput):
    window_start: InputDate
    window_end: InputDate
    planned_date: InputDate | None
    actual_date: InputDate | None
    status: BatchStatus

    @model_validator(mode="after")
    def dates_match_outcome(self):
        if self.window_end < self.window_start:
            raise ValueError("批次可領迄日不可早於起日")
        if any(day is not None and not self.window_start <= day <= self.window_end
               for day in (self.planned_date, self.actual_date)):
            raise ValueError("領藥日期超出此批次的可領期間")
        if (self.status in OUTCOMES) != (self.actual_date is not None):
            raise ValueError("部分領取或已領取須確認實際領取日，其餘狀態須留空")
        return self


class InitialBatch(BatchValues):
    sequence: int = Field(strict=True, ge=1, le=1000)


class CreatePrescription(SubmitRequest):
    batches: list[InitialBatch] = Field(min_length=1, max_length=1000)


class PrescriptionCreated(StrictInput):
    prescription_id: UUID


class UpdateBatch(BatchValues):
    revision: int = Field(strict=True, ge=1)
    idempotency_key: ReviewKey
    keep_pickup_reminder: bool | None = Field(default=None, strict=True)


class SetPickupReminder(StrictInput):
    revision: int = Field(strict=True, ge=1)
    idempotency_key: ReviewKey
    reminder_date: InputDate | None
    reminder_time: ClockTime | None

    @model_validator(mode="after")
    def both_date_and_time(self):
        if (self.reminder_date is None) != (self.reminder_time is None):
            raise ValueError("請確認提醒日期及時間，或同時留空以取消提醒")
        return self


class Received(StrictInput):
    name: Text
    strength: Text | None
    quantity: Text

    @field_validator("name", "strength", "quantity")
    @classmethod
    def printable(cls, value):
        return MedicationValues.reject_controls(value)

    @field_validator("quantity")
    @classmethod
    def validate_quantity(cls, value):
        return MedicationValues.check_quantity(value)


class ReconciledItem(StrictInput):
    source_row_id: UUID | None
    disposition: DISCREPANCIES
    received: Received | None
    difference_note: str | None = Field(max_length=300)

    @model_validator(mode="after")
    def check_discrepancy(self):
        if (self.disposition == "additional") != (self.source_row_id is None):
            raise ValueError("僅額外領取項目可略過處方來源列")
        if (self.disposition == "missing") != (self.received is None):
            raise ValueError("缺領項目不得填入實際領取藥物，其餘項目須確認實際品項與總量")
        if self.disposition != "as_prescribed" and (not self.difference_note or not self.difference_note.isprintable()):
            raise ValueError("請另行確認替代、數量差異、額外領取或缺領原因")
        return self


class PrepareTransfer(StrictInput):
    revision: int = Field(strict=True, ge=1)
    idempotency_key: ReviewKey
    items: list[ReconciledItem] = Field(min_length=1, max_length=30)


class ResumeTransfer(StrictInput):
    resume: Literal[True]
    revision: int = Field(strict=True, ge=1)


class TransferDraft(StrictInput):
    transfer_id: UUID
    draft: MedicationDocumentDraft


def _db_now(session):
    return session.scalar(select(func.clock_timestamp()))


def _validate_batch(prescription, values, now: datetime):
    if (values.window_start < prescription.issued_date
            or prescription.window_start and values.window_start < prescription.window_start
            or prescription.window_end and values.window_end > prescription.window_end):
        raise HTTPException(422, "批次可領期間超出已確認的處方期間")
    if values.actual_date and values.actual_date > now.astimezone(ZoneInfo(settings.app_timezone)).date():
        raise HTTPException(422, "實際領取日不得為未來日期")


def _validate_initial_summary(pickup, batches):
    statuses = [batch.status for batch in batches]
    collected = statuses.count("collected")
    aggregate = ("collected" if collected == len(batches) else
                 "partially_collected" if collected or "partially_collected" in statuses else "not_collected")
    if (pickup.picked_up_count is not None and pickup.picked_up_count != collected
            or pickup.pickup_status is not None and pickup.pickup_status != aggregate
            or pickup.planned_pickup_date and not any(batch.planned_date == pickup.planned_pickup_date for batch in batches)
            or pickup.actual_pickup_date and not any(batch.actual_date == pickup.actual_pickup_date for batch in batches)):
        raise HTTPException(422, "逐批確認結果與原處方核對摘要不一致")


class PrescriptionStore:
    def __init__(self, review):
        self.review = review

    def create(self, actor, payload: CreatePrescription, *, auth_session_id=None):
        with transaction(self.review.session_factory) as session:
            self.review._authorize(session, actor, payload.senior_id, auth_session_id)
            draft = self.review._lock_draft(session, actor, payload)
            previous = session.scalar(select(Prescription).where(
                Prescription.source_draft_id == payload.draft_id, Prescription.senior_id == payload.senior_id,
                Prescription.created_by == actor,
            ))
            digest = fingerprint(payload)
            if previous is not None:
                if (previous.request_key, previous.request_digest) != (payload.idempotency_key, digest):
                    raise HTTPException(409, "此處方草稿已有不同的提交結果")
                return PrescriptionCreated(prescription_id=previous.id)
            draft = self.review._validate_draft(session, draft, payload)
            confirmation, snapshot = self.review._validated_plan(session, draft, payload)
            pickup = snapshot.pickup
            if snapshot.document_check is None:
                raise HTTPException(422, "請重新核對處方藥物筆數、藥名、每次劑量與單位")
            if draft.structure.get("document_type") != "prescription" or pickup is None or pickup.pickup_count is None:
                raise HTTPException(422, "須先核對處方用途及核准領藥次數")
            if sorted(batch.sequence for batch in payload.batches) != list(range(1, pickup.pickup_count + 1)):
                raise HTTPException(422, "須逐批確認核准次數內的各個序號與可領期間")
            _validate_initial_summary(pickup, payload.batches)
            now = _db_now(session)
            master = Prescription(
                id=uuid4(), senior_id=draft.senior_id, created_by=actor, source_draft_id=draft.id,
                source_confirmation_id=confirmation.id, source_plan_id=payload.plan_id,
                request_key=payload.idempotency_key, request_digest=digest, issued_date=pickup.issued_date,
                prescription_type=pickup.prescription_type, approved_pickup_count=pickup.pickup_count,
                window_start=pickup.pickup_window_start, window_end=pickup.pickup_window_end,
            )
            for batch in payload.batches:
                _validate_batch(master, batch, now)
            inserted = session.scalar(insert(Prescription).values({
                key: value for key, value in model_dict(master).items() if key != "created_at"
            }).on_conflict_do_nothing().returning(Prescription.id))
            if inserted is None:
                raise HTTPException(409, "此預覽或重試識別碼已使用")
            # Audit evidence only: counts and line indices of what OCR saw, never its text or coordinates.
            structure = ocr_privacy.minimal_draft_structure(draft.structure)
            if "ocr_audit" in structure:
                session.add(SourceRow(id=uuid4(), prescription_id=master.id, ocr_index=0,
                                      candidates=structure["ocr_audit"]))
            originals = {UUID(row["row_id"]): row for row in structure["rows"]}
            for position, reviewed in enumerate(snapshot.medication_rows, start=1):
                original = originals.pop(reviewed.row_id, None)
                session.add(SourceRow(
                    id=reviewed.row_id if original else uuid4(), prescription_id=master.id, ocr_index=position,
                    candidates={
                        "format": "reviewed-v1", "ocr": original, "confirmed": reviewed.values.model_dump(
                            mode="json", include={"name", "strength", "dosage", "frequency", "route", "duration", "quantity"}),
                        "dosage_unit": snapshot.document_check.dosage_units[reviewed.row_id],
                        "origin_row_id": str(reviewed.origin_row_id) if reviewed.origin_row_id else None,
                    },
                ))
            # Keep evidence for rejected OCR rows without asking the pharmacy user to reconcile them.
            for position, (row_id, original) in enumerate(originals.items(), start=len(snapshot.medication_rows) + 1):
                session.add(SourceRow(id=row_id, prescription_id=master.id, ocr_index=position,
                                      candidates={"format": "reviewed-v1", "ocr": original, "confirmed": None}))
            session.add_all(Batch(id=uuid4(), prescription_id=master.id, revision=1, confirmed_by=actor,
                                  confirmed_at=now, **batch.model_dump()) for batch in payload.batches)
            ocr_history.mark_saved(session, draft.id, {"kind": "prescription", "prescription_id": str(master.id),
                                                       "medication_count": len(snapshot.medication_rows)}, now)
            return PrescriptionCreated(prescription_id=master.id)

    def _load(self, session, actor, senior_id, prescription_id, auth_session_id):
        self.review._authorize(session, actor, senior_id, auth_session_id)
        row = session.scalar(select(Prescription).where(Prescription.id == prescription_id,
            Prescription.senior_id == senior_id, Prescription.created_by == actor))
        if row is None:
            raise HTTPException(404, "找不到可管理的處方")
        return row

    @staticmethod
    def _batch(session, prescription, sequence):
        row = session.scalar(select(Batch).where(Batch.prescription_id == prescription.id,
                                               Batch.sequence == sequence).with_for_update())
        if row is None:
            raise HTTPException(404, "找不到領藥批次")
        return row

    def get(self, actor, senior_id, prescription_id, *, auth_session_id=None):
        with transaction(self.review.session_factory) as session:
            master = self._load(session, actor, senior_id, prescription_id, auth_session_id)
            results = session.execute(select(Batch, Transfer, MedicationReviewSubmission.id)
                .outerjoin(Transfer, Transfer.batch_id == Batch.id)
                .outerjoin(MedicationReviewSubmission, MedicationReviewSubmission.draft_id == Transfer.draft_id)
                .where(Batch.prescription_id == master.id).order_by(Batch.sequence)).all()
            latest = session.scalars(select(Reminder).join(Batch, Batch.id == Reminder.pickup_batch_id)
                .where(Batch.prescription_id == master.id).distinct(Reminder.pickup_batch_id)
                .order_by(Reminder.pickup_batch_id, Reminder.id.desc())).all()
            zone = ZoneInfo(settings.app_timezone)
            reminders = {row.pickup_batch_id: pickup_reminders.reminder_summary(row, zone) for row in latest}
            batches = [{**model_dict(batch), "transfer_id": transfer.id if transfer else None,
                        "pickup_reminder": reminders.get(batch.id),
                        "reconciled_items": transfer.items if transfer else [],
                        "medication_submission_id": submission}
                       for batch, transfer, submission in results]
            sources = session.scalars(select(SourceRow).where(SourceRow.prescription_id == master.id)
                                      .order_by(SourceRow.ocr_index)).all()
            collected = sum(batch["status"] == "collected" for batch in batches)
            cancelled = sum(batch["status"] == "cancelled" for batch in batches)
            partial = sum(batch["status"] == "partially_collected" for batch in batches)
            active, excluded, audit = [], [], None
            for row in sources:
                # Rows written before 20261204_0035 are minimized on read as well.
                saved = ocr_privacy.minimal_source_candidates(row.candidates)
                if saved.get("format") == "ocr-audit-v1":
                    audit = saved
                    continue
                data = {**model_dict(row), "candidates": saved}
                if saved.get("format") != "reviewed-v1":
                    active.append(data)
                    continue
                view = {**data, "candidates": (saved["ocr"] or {}).get("fields", {}),
                        "ocr_index_original": (saved["ocr"] or {}).get("ocr_index"),
                        "confirmed": saved["confirmed"], "dosage_unit": saved.get("dosage_unit"),
                        "origin_row_id": saved.get("origin_row_id")}
                (active if saved["confirmed"] is not None else excluded).append(view)
            return {**self._summary(master, collected, cancelled, partial), "batches": batches,
                    "source_rows": active, "ocr_excluded_rows": excluded, "ocr_audit": audit, "ocr_evidence": None}

    @staticmethod
    def _summary(master, collected, cancelled, partial):
        return {**{key: value for key, value in model_dict(master).items()
                   if key not in {"request_digest", "request_key"}},
                "collected_count": collected, "cancelled_count": cancelled,
                "partially_collected_count": partial,
                "remaining_count": master.approved_pickup_count - collected - cancelled}

    def list(self, actor, senior_id, *, auth_session_id=None):
        with transaction(self.review.session_factory) as session:
            self.review._authorize(session, actor, senior_id, auth_session_id)
            rows = session.execute(select(Prescription,
                func.count(Batch.id).filter(Batch.status == "collected"),
                func.count(Batch.id).filter(Batch.status == "cancelled"),
                func.count(Batch.id).filter(Batch.status == "partially_collected"))
                .join(Batch, Batch.prescription_id == Prescription.id)
                .where(Prescription.senior_id == senior_id, Prescription.created_by == actor)
                .group_by(Prescription.id).order_by(Prescription.issued_date.desc(), Prescription.id)).all()
            return [self._summary(*row) for row in rows]

    def change(self, actor, senior_id, prescription_id, sequence, payload: UpdateBatch, *, auth_session_id=None):
        with transaction(self.review.session_factory) as session:
            master = self._load(session, actor, senior_id, prescription_id, auth_session_id)
            batch = self._batch(session, master, sequence)
            # Preserve the digest of clients that used the previous request shape.
            digest = fingerprint(payload, ignore=("keep_pickup_reminder",) if payload.keep_pickup_reminder is None else ())
            prior = session.get(Change, (batch.id, payload.idempotency_key))
            if prior:
                if prior.digest != digest:
                    raise HTTPException(409, "重試識別碼已用於不同批次內容")
                return prior.snapshot
            if batch.revision != payload.revision or batch.status in TERMINAL:
                raise HTTPException(409, "領藥批次版本已更新或已結案")
            if batch.status == "partially_collected" and (
                    payload.status not in OUTCOMES or payload.actual_date < batch.actual_date
                    or not payload.window_start <= batch.actual_date <= payload.window_end):
                raise HTTPException(422, "已有領取紀錄，須保留既有領取進度與日期")
            now = _db_now(session)
            _validate_batch(master, payload, now)
            reminder = pickup_reminders.active_reminder(session, batch.id)
            rescheduled = any(getattr(batch, field) != getattr(payload, field)
                              for field in ("window_start", "window_end", "planned_date"))
            partial_changed = payload.status == "partially_collected" and (
                batch.status != payload.status or batch.actual_date != payload.actual_date)
            zone = ZoneInfo(settings.app_timezone)
            if reminder is not None:
                due = reminder.snoozed_until or reminder.scheduled_at
                if (payload.status in TERMINAL or rescheduled
                        or partial_changed and (not payload.keep_pickup_reminder or due <= now)
                        or not pickup_reminders.in_window(payload, due, zone)):
                    pickup_reminders.cancel(session, reminder, now)
            for key, value in payload.model_dump(exclude={"idempotency_key", "revision", "keep_pickup_reminder"}).items():
                setattr(batch, key, value)
            batch.revision += 1
            batch.confirmed_by, batch.confirmed_at = actor, now
            result = jsonable_encoder(model_dict(batch))
            session.add(Change(batch_id=batch.id, request_key=payload.idempotency_key,
                               revision=batch.revision, digest=digest, snapshot=result))
            return result

    def set_reminder(self, actor, senior_id, prescription_id, sequence, payload: SetPickupReminder, *, auth_session_id=None):
        with transaction(self.review.session_factory) as session:
            # Match the permission-change transaction's Senior → family link order.
            session.scalar(select(Senior.id).where(Senior.id == senior_id).with_for_update(read=True, key_share=True))
            master = self._load(session, actor, senior_id, prescription_id, auth_session_id)
            batch = self._batch(session, master, sequence)
            digest = fingerprint(payload)
            prior = session.get(Change, (batch.id, payload.idempotency_key))
            if prior:
                if prior.digest != digest:
                    raise HTTPException(409, "重試識別碼已用於不同批次內容")
                return prior.snapshot
            if batch.revision != payload.revision or batch.status in TERMINAL or batch.confirmed_by is None:
                raise HTTPException(409, "批次已更新、結案或尚未確認")
            now = _db_now(session)
            zone = ZoneInfo(settings.app_timezone)
            scheduled_at = None
            if payload.reminder_date is not None:
                scheduled_at = datetime.combine(payload.reminder_date, time.fromisoformat(payload.reminder_time), tzinfo=zone)
                if scheduled_at <= now or not pickup_reminders.in_window(batch, scheduled_at, zone):
                    raise HTTPException(422, "提醒時間須在未來且位於已確認的可領期間內")
            current = pickup_reminders.active_reminder(session, batch.id)
            if current is not None:
                pickup_reminders.cancel(session, current, now)
                session.flush()  # Release the partial unique index before inserting a replacement.
            replacement = None
            if scheduled_at is not None:
                replacement = Reminder(senior_id=senior_id, pickup_batch_id=batch.id, reminder_type="appointment",
                    title=f"第 {batch.sequence} 批領藥提醒", scheduled_at=scheduled_at, status="pending")
                session.add(replacement)
                session.flush()
            batch.revision += 1
            result = jsonable_encoder({"revision": batch.revision, "batch_id": batch.id,
                                      "pickup_reminder": pickup_reminders.reminder_summary(replacement, zone)})
            session.add(Change(batch_id=batch.id, request_key=payload.idempotency_key,
                               revision=batch.revision, digest=digest, snapshot=result))
            return result

    @staticmethod
    def _reconcile(session, master, items):
        sources = {}
        for row in session.scalars(select(SourceRow).where(SourceRow.prescription_id == master.id)):
            if row.candidates.get("format") in ("ocr-evidence-v1", "ocr-audit-v1"):
                continue
            if row.candidates.get("format") == "reviewed-v1":
                if row.candidates["confirmed"] is not None:
                    sources[row.id] = row.candidates["confirmed"]
            else:
                sources[row.id] = {key: row.candidates.get(key, {}).get("candidate_value") for key in RECEIVED_FIELDS}
        ids = [item.source_row_id for item in items if item.source_row_id is not None]
        if len(set(ids)) != len(ids) or set(ids) != sources.keys():
            raise HTTPException(422, "每個處方來源列須核對一次，缺領列亦須明確標記")
        if not any(item.received for item in items):
            raise HTTPException(422, "至少須有一項已實際領取的藥物")
        for item in items:
            if item.received is None or item.source_row_id is None:
                continue
            original = sources[item.source_row_id]
            changed = {key for key in RECEIVED_FIELDS if (candidate := original.get(key))
                       is not None and str(candidate) != getattr(item.received, key)}
            if (changed.intersection({"name", "strength"}) and item.disposition not in
                    {"substituted", "substituted_quantity_changed"}
                    or "quantity" in changed and item.disposition not in {"quantity_changed", "substituted_quantity_changed"}):
                raise HTTPException(422, "替代品與總量差異須個別標記並確認")

    @staticmethod
    def _draft(items):
        return MedicationDocumentDraft(
            schema_version=1, image="", document_type="unknown",
            classification={"reason":"人工核對的實際領藥項目", "sources":[]},
            suggested_purpose="medication_management", requires_confirmation=True, manual_entry_allowed=True,
            medications=[{"row_id":index, "fields":{
                key:{"candidate_value":value, "confirmation_status":"pending", "status":"pickup_reviewed", "candidates":[]}
                for key,value in item["received"].items()}}
                for index,item in enumerate(items,1) if item["received"] is not None],
            prescription=None, warnings=[], ocr_lines=[], corroborating_ocr_lines=[], unassigned_source_line_indices=[],
        )

    def transfer(self, actor, senior_id, prescription_id, sequence,
                 payload: PrepareTransfer | ResumeTransfer, *, auth_session_id=None):
        with transaction(self.review.session_factory) as session:
            master = self._load(session, actor, senior_id, prescription_id, auth_session_id)
            batch = self._batch(session, master, sequence)
            if batch.revision != payload.revision or batch.status != "collected":
                raise HTTPException(409, "須先完成該版本的領藥確認")
            prior = session.scalar(select(Transfer).where(Transfer.batch_id == batch.id))
            if isinstance(payload, ResumeTransfer):
                if prior is None:
                    raise HTTPException(409, "此批尚未確認實際領取的藥物")
            else:
                digest = fingerprint(payload)
                if prior is not None and (prior.request_key, prior.digest) != (payload.idempotency_key, digest):
                    raise HTTPException(409, "此批領藥已有核對轉入紀錄")
            if prior is not None:
                old_draft = session.get(MedicationReviewDraft, prior.draft_id, with_for_update=True)
                if session.scalar(select(MedicationReviewSubmission.id).where(
                        MedicationReviewSubmission.draft_id == prior.draft_id)) is not None:
                    raise HTTPException(409, "此批已轉入正式用藥")
                items = prior.items
                draft = self._draft(items)
                if old_draft is not None and old_draft.expires_at > _db_now(session):
                    reference = MedicationReviewReference(draft_id=old_draft.id, revision=old_draft.revision,
                        expires_at=old_draft.expires_at,
                        row_ids={row["ocr_index"]:row["row_id"] for row in old_draft.structure["rows"]})
                    return TransferDraft(transfer_id=prior.id, draft=draft.model_copy(update={"review":reference}))
            else:
                assert isinstance(payload, PrepareTransfer)
                self._reconcile(session, master, payload.items)
                items = [item.model_dump(mode="json") for item in payload.items]
                draft = self._draft(items)
            transfer_id = prior.id if prior else uuid4()
            issued = self.review._issue_in_session(session, actor, senior_id, draft, transfer_id=transfer_id)
            items = [{**item, "review_row_id":str(issued["row_ids"][index]) if index in issued["row_ids"] else None}
                     for index,item in enumerate(items,1)]
            if prior:
                prior.draft_id, prior.items = issued["draft_id"], items
            else:
                session.add(Transfer(id=transfer_id, batch_id=batch.id, draft_id=issued["draft_id"],
                    request_key=payload.idempotency_key, digest=fingerprint(payload), items=items, confirmed_by=actor,
                    confirmed_at=_db_now(session)))
            reference = MedicationReviewReference.model_validate(issued)
            return TransferDraft(transfer_id=transfer_id, draft=draft.model_copy(update={"review":reference}))
