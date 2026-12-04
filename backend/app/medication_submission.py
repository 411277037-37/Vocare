"""PostgreSQL-backed medication review receipts and atomic dry runs."""
from datetime import date, timedelta
from hashlib import sha256
import json
import re
from typing import Annotated, Literal
from unicodedata import normalize
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.database import transaction
from app.models import (AuthSession, Medication, MedicationReviewConfirmation, MedicationReviewDraft,
                        MedicationReviewRequest, MedicationReviewSubmission, Prescription, PrescriptionPickupBatch,
                        PrescriptionPickupTransfer, SeniorFamilyLink, UserAccount)
from app.schemas import MedicationCreate, MedicationDocumentDraft
from app import medication_document_review as ocr_history, ocr_privacy

Purpose = Literal["medication_management", "pickup_management"]
Text = Annotated[str, Field(min_length=1, max_length=100)]
DayCount = Annotated[int, Field(strict=True, gt=0, le=3660)]
Count = Annotated[int, Field(strict=True, ge=0, le=1000)]
def iso_date(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return value
    raise ValueError("日期須使用 YYYY-MM-DD 格式")


InputDate = Annotated[date, BeforeValidator(iso_date)]
ReviewKey = Annotated[str, Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")]
ClockTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MedicationValues(StrictInput):
    name: Text
    strength: Text | None
    dosage: Text
    frequency: Text | None
    route: Text | None
    duration: DayCount | None
    quantity: Text | None
    course_start: InputDate | None
    course_end: InputDate | None
    reminder_times: list[ClockTime] = Field(max_length=8)

    @field_validator("name", "strength", "dosage", "frequency", "route", "quantity")
    @classmethod
    def reject_controls(cls, value):
        if value is not None and not value.isprintable():
            raise ValueError("用藥欄位不得包含控制字元")
        return value

    @field_validator("quantity")
    @classmethod
    def check_quantity(cls, value):
        if value is not None and not re.fullmatch(r"(?:[1-9][0-9]*(?:\.[0-9]+)?|0\.[0-9]*[1-9][0-9]*)\s*[A-Za-z一-龥%／/]*", value):
            raise ValueError("總量須為正數，可附單位")
        return value

    @model_validator(mode="after")
    def check_schedule(self):
        if self.course_start and self.course_end and self.course_end < self.course_start:
            raise ValueError("療程迄日不得早於起日")
        if len(self.reminder_times) != len(set(self.reminder_times)):
            raise ValueError("提醒時間不得重複")
        if self.reminder_times:
            MedicationCreate.validate_reminder_times(self.reminder_times)
        self.reminder_times.sort()
        return self


class PickupValues(StrictInput):
    issued_date: InputDate
    prescription_type: Literal["general", "chronic_refill"]
    pickup_count: Count | None
    picked_up_count: Count | None
    pickup_window_start: InputDate | None
    pickup_window_end: InputDate | None
    planned_pickup_date: InputDate | None
    actual_pickup_date: InputDate | None
    pickup_status: Literal["not_collected", "partially_collected", "collected"] | None

    @model_validator(mode="after")
    def check_pickup(self):
        if self.pickup_count == 0:
            raise ValueError("可領次數須大於零")
        if self.pickup_count is not None and self.picked_up_count is not None:
            if self.picked_up_count > self.pickup_count:
                raise ValueError("已領次數不得超過可領次數")
            expected = ("not_collected" if self.picked_up_count == 0 else
                        "collected" if self.picked_up_count == self.pickup_count else "partially_collected")
            if self.pickup_status is not None and self.pickup_status != expected:
                raise ValueError("領藥狀態與次數不一致")
        if (self.picked_up_count == 0 and self.pickup_status in {"collected", "partially_collected"}
                or self.pickup_status == "not_collected"
                and (self.actual_pickup_date or (self.picked_up_count or 0) > 0)):
            raise ValueError("領藥狀態與領藥資料不一致")
        start, end = self.pickup_window_start, self.pickup_window_end
        if start and end and start > end:
            raise ValueError("領藥期間起訖不一致")
        if any(value and value < self.issued_date for value in
               (start, end, self.planned_pickup_date, self.actual_pickup_date)):
            raise ValueError("領藥日期不得早於開立日期")
        for value in (self.planned_pickup_date, self.actual_pickup_date):
            if value and ((start and value < start) or (end and value > end)):
                raise ValueError("領藥日期超出已確認的可領藥期間")
        return self


class ConfirmedRow(StrictInput):
    row_id: UUID
    origin_row_id: UUID | None
    kind: Literal["ocr", "manual", "split"]
    values: MedicationValues


class ManualDraftRequest(StrictInput):
    senior_id: int = Field(gt=0, strict=True)


class ReviewRequest(StrictInput):
    senior_id: int = Field(gt=0, strict=True)
    draft_id: UUID
    schema_version: int = Field(ge=1, strict=True)
    revision: int = Field(ge=1, strict=True)
    idempotency_key: ReviewKey


class DocumentCheck(StrictInput):
    actual_count: Annotated[int, Field(strict=True, ge=0, le=30)]
    dosage_units: dict[UUID, Annotated[str, Field(min_length=1, max_length=24)]] = Field(max_length=30)


class ConfirmRequest(ReviewRequest):
    purpose: Purpose
    medication_rows: list[ConfirmedRow] = Field(max_length=30)
    pickup: PickupValues | None
    document_check: DocumentCheck | None = None

    @model_validator(mode="after")
    def check_purpose(self):
        if self.purpose == "medication_management":
            if not self.medication_rows or self.pickup is not None:
                raise ValueError("用藥用途須提供用藥列")
        elif self.pickup is None or (self.medication_rows and self.document_check is None):
            raise ValueError("領藥用途須提供領藥欄位")
        return self


class CancelRequest(StrictInput):
    senior_id: int = Field(gt=0, strict=True)
    draft_id: UUID


class DryRunRequest(ReviewRequest):
    confirmation_id: UUID


class SubmitRequest(DryRunRequest):
    plan_id: UUID


class Confirmation(StrictInput):
    confirmation_id: UUID
    revision: int


class DryRun(StrictInput):
    plan_id: UUID
    senior_id: int
    draft_id: UUID
    revision: int
    purpose: Purpose
    medication_rows: list[ConfirmedRow]
    pickup: PickupValues | None
    dry_run: Literal[True] = True
    can_submit: bool = False
    submission_blocked_reason: str | None = None
    can_submit_prescription: bool = False


class Submission(StrictInput):
    submission_id: UUID
    draft_id: UUID
    plan_id: UUID
    senior_id: int
    revision: int
    medication_ids: list[int]


def fingerprint(payload, *, ignore=()):
    data = payload.model_dump(mode="json", exclude={"idempotency_key", *ignore})
    if data.get("document_check") is None:
        data.pop("document_check", None)  # Preserve digests for older manual and pickup-transfer receipts.
    encoded = json.dumps(data,
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return sha256(encoded).hexdigest()


class ReviewStore:
    def __init__(self, session_factory=None, *, ttl=timedelta(minutes=30)):
        self.session_factory = session_factory
        self.ttl = ttl

    @staticmethod
    def _authorize(session, actor, senior_id, auth_session_id):
        account = session.get(UserAccount, actor, with_for_update={"read": True})
        if account is None or not account.is_active:
            raise HTTPException(403, "帳號無法核對草稿")
        if auth_session_id is not None:
            active = session.get(AuthSession, auth_session_id, with_for_update={"read": True})
            if (active is None or active.account_id != actor or active.revoked_at is not None
                    or active.expires_at <= session.scalar(select(func.clock_timestamp()))):
                raise HTTPException(403, "登入已失效")
        if account.role == "senior" and account.senior_id == senior_id:
            return
        if account.role == "family":
            link = session.get(SeniorFamilyLink, (senior_id, account.family_member_id),
                               with_for_update={"read": True})
            if link is not None and link.can_view_health:
                return
        raise HTTPException(403, "目前無權核對這位長者的用藥文件")

    def issue(self, actor, senior_id, draft: MedicationDocumentDraft, *, auth_session_id=None, replaces_draft_id=None):
        if draft.image:  # Already masked by the OCR bridge; repeated here so no caller can store unmasked text.
            draft = ocr_privacy.redact_draft(draft)[0]
        with transaction(self.session_factory) as session:
            self._authorize(session, actor, senior_id, auth_session_id)
            previous = None
            if replaces_draft_id is not None:
                previous = session.scalar(select(MedicationReviewDraft).where(
                    MedicationReviewDraft.id == replaces_draft_id,
                    MedicationReviewDraft.creator_account_id == actor,
                    MedicationReviewDraft.senior_id == senior_id,
                ).with_for_update())
                if previous is None:
                    raise HTTPException(404, "找不到可重新辨識的草稿")
                if (previous.structure.get("image_source") != "upload" or
                        previous.structure.get("superseded_by") or previous.structure.get("cancelled") or
                        session.scalar(select(MedicationReviewSubmission.id).where(
                            MedicationReviewSubmission.draft_id == previous.id)) is not None or
                        session.scalar(select(Prescription.id).where(Prescription.source_draft_id == previous.id)) is not None):
                    raise HTTPException(409, "草稿已被取代、已儲存或不適用重新辨識，請開啟新的文件核對")
            reference = self._issue_in_session(session, actor, senior_id, draft)
            now = session.scalar(select(func.clock_timestamp()))
            if draft.image:
                ocr_history.record_recognition(session, draft=draft, reference=reference, senior_id=senior_id,
                                               actor=actor, role=session.get(UserAccount, actor).role, now=now)
            if previous is not None:
                previous.structure = {**previous.structure, "superseded_by": str(reference["draft_id"])}
                ocr_history.mark_superseded(session, previous.id, reference["draft_id"], now)
            return reference

    def _issue_in_session(self, session, actor, senior_id, draft, *, transfer_id=None):
        if len({row.row_id for row in draft.medications}) != len(draft.medications):
            raise HTTPException(503, "辨識草稿列識別重複")
        identifiers = {row.row_id: uuid4() for row in draft.medications}
        def fields(values, *, keep_evidence=False):
            keys = {"status", "candidate_value"}
            if keep_evidence:
                keys.add("candidates")
            # Field candidates keep value, confidence and source line indices; OCR text and polygons are dropped.
            return {key: ocr_privacy.minimal_field(value.model_dump(mode="json", include=keys))
                    for key, value in values.items()}
        structure = {
            "document_type": draft.document_type, "suggested_purpose": draft.suggested_purpose,
            "image_source": "upload" if draft.image else "manual",
            "rows": [{"ocr_index": row.row_id, "row_id": str(identifiers[row.row_id]), "fields": fields(
                         row.fields, keep_evidence=bool(draft.image) and draft.document_type == "prescription")}
                     for row in draft.medications],
            "prescription": fields(draft.prescription) if draft.prescription is not None else None,
        }
        if draft.image and draft.document_type == "prescription":
            structure["ocr_audit"] = ocr_privacy.audit_summary(draft)
        if transfer_id is not None:
            structure.update(image_source="prescription_pickup", transfer_id=str(transfer_id))
        draft_id = uuid4()
        now = session.scalar(select(func.clock_timestamp()))
        expires = now + self.ttl
        session.add(MedicationReviewDraft(id=draft_id, senior_id=senior_id, creator_account_id=actor,
                                          schema_version=draft.schema_version, revision=1, created_at=now,
                                          expires_at=expires, structure=structure))
        return {"draft_id": draft_id, "revision": 1, "expires_at": expires, "row_ids": identifiers}

    def record_failure(self, actor, senior_id, reason, *, auth_session_id=None):
        """Log a failed recognition for an authorized viewer; nothing from the image is kept."""
        with transaction(self.session_factory) as session:
            self._authorize(session, actor, senior_id, auth_session_id)
            ocr_history.record_failure(session, senior_id=senior_id, actor=actor,
                                       role=session.get(UserAccount, actor).role, reason=reason,
                                       now=session.scalar(select(func.clock_timestamp())))

    def cancel(self, actor, payload: CancelRequest, *, auth_session_id=None):
        """End a draft the reviewer abandoned: it can no longer be confirmed, previewed or submitted."""
        with transaction(self.session_factory) as session:
            self._authorize(session, actor, payload.senior_id, auth_session_id)
            state = self._lock_draft(session, actor, payload)
            if state is None:
                raise HTTPException(404, "找不到可取消的草稿")
            if session.scalar(select(MedicationReviewSubmission.id).where(
                    MedicationReviewSubmission.draft_id == state.id)) is not None or session.scalar(
                        select(Prescription.id).where(Prescription.source_draft_id == state.id)) is not None:
                raise HTTPException(409, "此草稿已正式儲存，無法取消")
            if state.structure.get("superseded_by"):
                raise HTTPException(409, "草稿已被重新辨識的版本取代")
            now = session.scalar(select(func.clock_timestamp()))
            if not state.structure.get("cancelled"):
                state.structure = {**state.structure, "cancelled": True}
                state.expires_at = min(state.expires_at, now)
                ocr_history.mark_cancelled(session, state.id, now)
            return {"draft_id": state.id, "status": "cancelled"}

    def purge_expired(self, *, limit=250):
        if not 1 <= limit <= 1000:
            raise ValueError("invalid purge batch size")
        with transaction(self.session_factory) as session:
            expired = (select(MedicationReviewDraft.id)
                       .where(MedicationReviewDraft.expires_at <= func.clock_timestamp())
                       .order_by(MedicationReviewDraft.expires_at, MedicationReviewDraft.id)
                       .limit(limit).with_for_update(skip_locked=True))
            return session.execute(delete(MedicationReviewDraft)
                                   .where(MedicationReviewDraft.id.in_(expired))
                                   .execution_options(synchronize_session=False)).rowcount

    def _lookup(self, session, actor, payload, auth_session_id):
        self._authorize(session, actor, payload.senior_id, auth_session_id)
        state = self._lock_draft(session, actor, payload)
        return self._validate_draft(session, state, payload)

    @staticmethod
    def _lock_draft(session, actor, payload):
        return session.scalar(select(MedicationReviewDraft).where(
            MedicationReviewDraft.id == payload.draft_id, MedicationReviewDraft.creator_account_id == actor,
            MedicationReviewDraft.senior_id == payload.senior_id,
        ).with_for_update())

    @staticmethod
    def _validate_draft(session, state, payload):
        if state is None:
            raise HTTPException(404, "找不到可核對的草稿")
        if state.expires_at <= session.scalar(select(func.clock_timestamp())):
            raise HTTPException(410, "草稿已逾期，請重新辨識")
        if state.structure.get("superseded_by"):
            raise HTTPException(409, "草稿已被重新辨識的版本取代，請使用最新草稿")
        if state.schema_version != payload.schema_version:
            raise HTTPException(409, "草稿格式版本已變更")
        return state

    @staticmethod
    def _retry(session, state, operation, payload):
        previous = session.get(MedicationReviewRequest, (state.id, operation, payload.idempotency_key))
        digest = fingerprint(payload)
        if previous is not None and previous.digest != digest:
            raise HTTPException(409, "重試識別碼已用於不同內容")
        if previous is None:
            count = session.scalar(select(func.count()).select_from(MedicationReviewRequest)
                                   .where(MedicationReviewRequest.draft_id == state.id))
            if count >= 64:
                raise HTTPException(429, "草稿操作次數已達上限")
        return digest, previous

    def confirm(self, actor, payload: ConfirmRequest, *, auth_session_id=None):
        with transaction(self.session_factory) as session:
            state = self._lookup(session, actor, payload, auth_session_id)
            digest, previous = self._retry(session, state, "confirm", payload)
            if previous is not None:
                if previous.revision != state.revision:
                    raise HTTPException(409, "草稿已更新，請重新核對")
                confirmation = session.scalar(select(MedicationReviewConfirmation).where(
                    MedicationReviewConfirmation.draft_id == state.id,
                    MedicationReviewConfirmation.revision == state.revision))
                self._confirmed_snapshot(session, state, confirmation)
                return Confirmation(confirmation_id=confirmation.id, revision=confirmation.revision)
            if payload.revision != state.revision:
                raise HTTPException(409, "草稿已更新，請重新核對")
            if session.scalar(select(MedicationReviewSubmission.id).where(
                    MedicationReviewSubmission.draft_id == state.id)) is not None or session.scalar(
                        select(Prescription.id).where(Prescription.source_draft_id == state.id)) is not None:
                raise HTTPException(409, "此草稿已正式儲存")
            self._check_lineage(state, payload)
            receipt = Confirmation(confirmation_id=uuid4(), revision=state.revision + 1)
            state.revision = receipt.revision
            confirmed_at = session.scalar(select(func.clock_timestamp()))
            snapshot = payload.model_dump(mode="json", include={"purpose", "medication_rows", "pickup", "document_check"})
            session.add(MedicationReviewConfirmation(
                id=receipt.confirmation_id, draft_id=state.id, revision=state.revision,
                confirmed_at=confirmed_at, snapshot=snapshot,
            ))
            ocr_history.mark_confirmed(session, state.id, snapshot, confirmed_at)
            session.flush()
            session.add(MedicationReviewRequest(draft_id=state.id, operation="confirm", key=payload.idempotency_key,
                                                digest=digest, revision=state.revision))
            return receipt

    @staticmethod
    def _check_lineage(state, payload):
        try:
            original_rows = state.structure["rows"]
            originals = {UUID(row["row_id"]) for row in original_rows}
            if not isinstance(original_rows, list) or len(originals) != len(original_rows):
                raise ValueError("invalid original rows")
        except (AttributeError, KeyError, TypeError, ValueError):
            raise HTTPException(409, "草稿列資料已失效，請重新辨識") from None
        rows = {row.row_id: row for row in payload.medication_rows}
        if len(rows) != len(payload.medication_rows):
            raise HTTPException(422, "用藥列識別不得重複")
        if payload.document_check is not None:
            if not ReviewStore.requires_document_check(state):
                raise HTTPException(422, "此草稿不適用文件筆數核對")
            check = payload.document_check
            if check.actual_count != len(rows):
                raise HTTPException(422, "請確認文件實際藥物筆數，並讓筆數與核對列一致")
            if check.dosage_units.keys() != rows.keys():
                raise HTTPException(422, "請逐列確認藥名、每次劑量與劑量單位")
            for row_id, row in rows.items():
                dose = normalize("NFKC", row.values.dosage)
                unit = normalize("NFKC", check.dosage_units[row_id])
                amount = dose[:-len(unit)].rstrip()
                if (not dose.endswith(unit) or not re.search(r"[0-9半一二三四五六七八九十]$", amount)
                        or not unit[0].isalpha() or not all(c.isalpha() or c in "/% " for c in unit)):
                    raise HTTPException(422, "已確認的劑量單位必須與每次劑量末尾的完整單位一致")
        if state.structure.get("image_source") == "prescription_pickup":
            if payload.purpose != "medication_management" or rows.keys() != originals:
                raise HTTPException(422, "請核對全部實際領取的藥物，缺領列不得轉入")
            for source in original_rows:
                row = rows[UUID(source["row_id"])]
                if row.kind != "ocr" or any(getattr(row.values, key) != source["fields"][key]["candidate_value"]
                                            for key in ("name", "strength", "quantity")):
                    raise HTTPException(422, "用藥清單須與已核對的實際領取項目一致")
        for row in rows.values():
            if row.kind == "ocr":
                valid = row.row_id in originals and row.origin_row_id is None
            elif row.kind == "manual":
                valid = row.row_id not in originals and row.origin_row_id is None
            else:
                parent = rows.get(row.origin_row_id)
                valid = (row.row_id not in originals and row.origin_row_id != row.row_id
                         and (parent is not None or row.origin_row_id in originals))
            if not valid:
                raise HTTPException(422, "用藥列來源或拆分關聯不正確")
        for row in rows.values():
            visited = {row.row_id}
            while row.origin_row_id is not None:
                if row.origin_row_id in visited:
                    raise HTTPException(422, "拆分關聯不得形成循環")
                visited.add(row.origin_row_id)
                if row.origin_row_id not in rows:
                    break
                row = rows[row.origin_row_id]

    def _confirmed_snapshot(self, session, state, confirmation):
        if confirmation is not None:
            original = session.scalars(select(MedicationReviewRequest).where(
                MedicationReviewRequest.draft_id == state.id,
                MedicationReviewRequest.revision == confirmation.revision,
                MedicationReviewRequest.operation == "confirm",
            ).limit(2)).all()
            if len(original) == 1:
                try:
                    snapshot = ConfirmRequest.model_validate({
                        **confirmation.snapshot,
                        "senior_id": state.senior_id, "draft_id": state.id,
                        "schema_version": state.schema_version, "revision": confirmation.revision - 1,
                        "idempotency_key": original[0].key,
                    })
                    self._check_lineage(state, snapshot)
                    if fingerprint(snapshot) == original[0].digest:
                        return snapshot
                except (ValidationError, HTTPException, TypeError):
                    pass
        raise HTTPException(409, "已確認的草稿資料失效，請重新核對")

    @staticmethod
    def _confirmation(session, state, payload):
        confirmation = session.scalar(select(MedicationReviewConfirmation).where(
            MedicationReviewConfirmation.id == payload.confirmation_id,
            MedicationReviewConfirmation.draft_id == state.id,
            MedicationReviewConfirmation.revision == state.revision,
        ))
        if state.revision != payload.revision or confirmation is None:
            raise HTTPException(409, "草稿確認已失效，請重新核對")
        return confirmation

    @staticmethod
    def requires_document_check(state):
        return state.structure.get("image_source") == "upload" and state.structure.get("document_type") in {
            "medication_bag", "medication_list", "prescription",
        }

    @staticmethod
    def _submission_blocker(state, snapshot, *, pickup_enabled=False):
        if snapshot.purpose != "medication_management":
            return "領藥預覽尚不支援正式提交"
        allowed_sources = {"manual", "prescription_pickup"} if pickup_enabled else {"manual"}
        if (state.structure.get("document_type") not in {"medication_bag", "medication_list"}
                and state.structure.get("image_source") not in allowed_sources):
            return "此文件僅供核對預覽。可開啟空白草稿手動核對用藥"
        if ReviewStore.requires_document_check(state) and snapshot.document_check is None:
            return "請重新核對文件藥物筆數、藥名、每次劑量與單位"
        if any(row.values.reminder_times and not (row.values.course_start and row.values.course_end)
               for row in snapshot.medication_rows):
            return "有提醒時刻的用藥須確認療程起日與迄日，或清除提醒時刻"
        return None

    def dry_run(self, actor, payload: DryRunRequest, *, auth_session_id=None, submit_enabled=False, pickup_enabled=False):
        with transaction(self.session_factory) as session:
            state = self._lookup(session, actor, payload, auth_session_id)
            confirmation = self._confirmation(session, state, payload)
            digest, previous = self._retry(session, state, "dry-run", payload)
            snapshot = self._confirmed_snapshot(session, state, confirmation)
            blocker = self._submission_blocker(state, snapshot, pickup_enabled=pickup_enabled) if submit_enabled else None
            if submit_enabled and blocker is None and session.scalar(select(MedicationReviewSubmission.id).where(
                    MedicationReviewSubmission.draft_id == state.id)) is not None:
                blocker = "此預覽已正式儲存"
            plan = DryRun(plan_id=confirmation.plan_id or uuid4(), senior_id=state.senior_id, draft_id=state.id,
                          revision=state.revision, purpose=snapshot.purpose,
                          medication_rows=snapshot.medication_rows if snapshot.purpose == "medication_management" else [],
                          pickup=snapshot.pickup,
                          can_submit=submit_enabled and blocker is None, submission_blocked_reason=blocker,
                          can_submit_prescription=(pickup_enabled and state.structure.get("document_type")=="prescription"
                            and snapshot.pickup is not None and snapshot.pickup.pickup_count is not None
                            and (not self.requires_document_check(state) or snapshot.document_check is not None)
                            and session.scalar(select(Prescription.id).where(Prescription.source_draft_id==state.id)) is None))
            confirmation.plan_id = plan.plan_id
            if previous is None:
                session.add(MedicationReviewRequest(draft_id=state.id, operation="dry-run", key=payload.idempotency_key,
                                                    digest=digest, revision=state.revision))
            return plan

    @staticmethod
    def _submission_result(row):
        return Submission(submission_id=row.id, draft_id=row.draft_id, plan_id=row.plan_id,
                          senior_id=row.senior_id, revision=row.revision, medication_ids=row.medication_ids)

    def submit(self, actor, payload: SubmitRequest, *, auth_session_id=None, pickup_enabled=False):
        with transaction(self.session_factory) as session:
            self._authorize(session, actor, payload.senior_id, auth_session_id)
            state = self._lock_draft(session, actor, payload)
            previous = session.scalar(select(MedicationReviewSubmission).where(
                MedicationReviewSubmission.draft_id == payload.draft_id,
                MedicationReviewSubmission.senior_id == payload.senior_id,
                MedicationReviewSubmission.creator_account_id == actor,
            ))
            digest = fingerprint(payload)
            if previous is not None:
                if previous.digest != digest or previous.idempotency_key != payload.idempotency_key:
                    raise HTTPException(409, "此草稿已有不同的正式提交結果")
                # Read-only receipt lookup also works after draft retention ends.
                return self._submission_result(previous)
            state = self._validate_draft(session, state, payload)
            confirmation, snapshot = self._validated_plan(session, state, payload)
            if blocker := self._submission_blocker(state, snapshot, pickup_enabled=pickup_enabled):
                raise HTTPException(422, blocker)
            source = state.structure["document_type"]
            if state.structure.get("image_source") == "prescription_pickup":
                source = "prescription_pickup"
                transfer = session.scalar(select(PrescriptionPickupTransfer.id)
                    .join(PrescriptionPickupBatch, PrescriptionPickupTransfer.batch_id == PrescriptionPickupBatch.id)
                    .join(Prescription, PrescriptionPickupBatch.prescription_id == Prescription.id)
                    .where(PrescriptionPickupTransfer.draft_id == state.id, Prescription.senior_id == state.senior_id,
                           PrescriptionPickupTransfer.confirmed_by == actor, PrescriptionPickupBatch.status == "collected"))
                if transfer is None or str(transfer) != state.structure.get("transfer_id"):
                    raise HTTPException(409, "實際領藥來源已變更，請重新核對")
            result = session.scalar(insert(MedicationReviewSubmission).values(
                id=uuid4(), senior_id=state.senior_id, creator_account_id=actor, draft_id=state.id,
                confirmation_id=confirmation.id, revision=state.revision, plan_id=confirmation.plan_id,
                idempotency_key=payload.idempotency_key, digest=digest, medication_ids=[],
                document_type=source,
            ).on_conflict_do_nothing().returning(MedicationReviewSubmission))
            if result is None:
                raise HTTPException(409, "重試識別碼或預覽已用於另一筆提交")
            medications = [Medication(
                senior_id=state.senior_id, review_submission_id=result.id, review_row_id=row.row_id,
                **row.values.model_dump(),
            ) for row in snapshot.medication_rows]
            session.add_all(medications)
            session.flush()
            result.medication_ids = [medication.id for medication in medications]
            ocr_history.mark_saved(session, state.id, {"kind": "medications", "submission_id": str(result.id),
                                                       "medication_count": len(medications)},
                                   session.scalar(select(func.clock_timestamp())))
            return self._submission_result(result)

    def _validated_plan(self, session, state, payload):
        confirmation = self._confirmation(session, state, payload)
        preview = session.scalar(select(MedicationReviewRequest.key).where(
            MedicationReviewRequest.draft_id == state.id,
            MedicationReviewRequest.operation == "dry-run",
            MedicationReviewRequest.revision == confirmation.revision,
        ).limit(1))
        if confirmation.plan_id != payload.plan_id or preview is None:
            raise HTTPException(409, "提交須使用最新確認版本的伺服器預覽")
        return confirmation, self._confirmed_snapshot(session, state, confirmation)


review_store = ReviewStore()


if __name__ == "__main__":
    # Run with the application's DB role from a periodic maintenance job.
    print(f"Purged {review_store.purge_expired()} expired medication review drafts")
    print(f"Cleared raw OCR text from {ocr_history.purge_expired_raw_ocr()} recognition history entries")
    print(f"Minimized {ocr_privacy.scrub_stored_ocr()} stored rows that still carried OCR text or coordinates")
