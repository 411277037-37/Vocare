from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    AwareDatetime,
    ConfigDict,
    EmailStr,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SeniorCreate(ApiModel):
    name: str = Field(min_length=1, max_length=80)
    birth_date: date | None = None
    phone: str | None = Field(default=None, max_length=30)
    preferred_language: str = Field(default="zh-TW", min_length=2, max_length=20)


class SeniorOut(SeniorCreate):
    id: int
    created_at: datetime


class SeniorUpdate(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    birth_date: date | None = None
    phone: str | None = Field(default=None, max_length=30)
    preferred_language: str | None = Field(default=None, min_length=2, max_length=20)

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set:
            raise ValueError("至少要提供一個長者個人資料欄位")
        for field in ("name", "preferred_language"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} 不可設為空值")
        return self


class FamilyMemberCreate(ApiModel):
    name: str = Field(min_length=1, max_length=80)
    relationship_label: str = Field(min_length=1, max_length=30)
    phone: str | None = Field(default=None, max_length=30)
    email: str | None = Field(default=None, max_length=120)


class FamilyMemberOut(FamilyMemberCreate):
    id: int
    created_at: datetime


class FamilyMemberUpdate(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    relationship_label: str | None = Field(default=None, min_length=1, max_length=30)
    phone: str | None = Field(default=None, max_length=30)

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set:
            raise ValueError("至少要提供一個家屬個人資料欄位")
        for field in ("name", "relationship_label"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} 不可設為空值")
        return self


class SeniorRegister(SeniorCreate):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


    @field_validator("email")
    @classmethod
    def reserved_demo_email(cls, value):
        if str(value).lower().endswith("@vocare.demo"):
            raise ValueError("展示帳號由受控 setup 建立")
        return value

class FamilyRegister(FamilyMemberCreate):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


    @field_validator("email")
    @classmethod
    def reserved_demo_email(cls, value):
        if str(value).lower().endswith("@vocare.demo"):
            raise ValueError("展示帳號由受控 setup 建立")
        return value

class LoginRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AuthUser(ApiModel):
    is_demo: bool = False
    email_verified: bool = False
    account_id: int
    email: EmailStr
    name: str = Field(min_length=1, max_length=80)
    role: Literal["senior", "family"]
    profile_id: int
    is_active: bool
    created_at: datetime
    session_id: str | None = Field(default=None, exclude=True)


class RegisterRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    name: str = Field(min_length=1, max_length=80)
    role: Literal["senior", "family"]
    relationship_label: str = Field(default="家屬", min_length=1, max_length=30)


    @field_validator("email")
    @classmethod
    def reserved_demo_email(cls, value):
        if str(value).lower().endswith("@vocare.demo"):
            raise ValueError("展示帳號由受控 setup 建立")
        return value

class DemoLoginRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["senior", "family"]


class TokenResponse(ApiModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    refresh_expires_in: int
    user: AuthUser


class RefreshTokenRequest(ApiModel):
    refresh_token: str = Field(min_length=32, max_length=256)


class ChangePasswordRequest(ApiModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)

    @model_validator(mode="after")
    def require_new_password(self):
        if self.current_password == self.new_password:
            raise ValueError("新密碼不可與目前密碼相同")
        return self


class PasswordResetRequest(ApiModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr


class PasswordResetRequested(ApiModel):
    message: str


class EmailVerificationConfirm(ApiModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=256)


class PasswordResetConfirm(ApiModel):
    model_config = ConfigDict(extra="forbid")
    reset_token: str = Field(min_length=32, max_length=256)
    new_password: str = Field(min_length=10, max_length=128)


class FamilyLinkCreate(ApiModel):
    senior_id: int = Field(gt=0)
    family_member_id: int = Field(gt=0)
    can_view_health: bool = True
    can_receive_alerts: bool = True
    can_view_schedule: bool = True
    can_view_life_status: bool = True
    can_view_safety_status: bool = True
    can_view_daily_summary: bool = True
    can_use_messages: bool = True
    can_view_device: bool = True
    can_view_location: bool = False
    can_view_device_health: bool = False


class FamilyLinkOut(FamilyLinkCreate):
    emergency_priority: int | None = None
    created_at: datetime
    updated_at: datetime
    updated_by_account_id: int | None


class FamilyLinkUpdate(ApiModel):
    emergency_priority: int | None = Field(default=None, strict=True, ge=1, le=2)
    can_view_health: bool | None = None
    can_receive_alerts: bool | None = None
    can_view_schedule: bool | None = None
    can_view_life_status: bool | None = None
    can_view_safety_status: bool | None = None
    can_view_daily_summary: bool | None = None
    can_use_messages: bool | None = None
    can_view_device: bool | None = None
    can_view_location: bool | None = None
    can_view_device_health: bool | None = None

    @model_validator(mode="after")
    def require_change(self):
        permission_fields = (
            "can_view_health",
            "can_receive_alerts",
            "can_view_schedule",
            "can_view_life_status",
            "can_view_safety_status",
            "can_view_daily_summary",
            "can_use_messages",
            "can_view_device",
            "can_view_location",
            "can_view_device_health",
        )
        if any(field in self.model_fields_set and getattr(self, field) is None for field in permission_fields):
            raise ValueError("分享設定不可為空值")
        if "emergency_priority" not in self.model_fields_set and not any(getattr(self, field) is not None for field in permission_fields):
            raise ValueError("至少要提供一個家屬授權欄位")
        return self


class MemoryMomentCreate(ApiModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    memory_date: date

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class MemoryMomentUpdate(ApiModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    # What the photo shows: an AI draft the person reviewed, or their own words. Empty removes it.
    visual_description: str | None = Field(default=None, max_length=1000)
    memory_date: date | None = None

    @field_validator("title", "description", "visual_description", mode="before")
    @classmethod
    def trim_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set:
            raise ValueError("至少要提供一個回憶欄位")
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("回憶欄位不可為空值")
        return self


class MemoryMomentRead(ApiModel):
    id: int
    senior_id: int
    title: str
    description: str
    visual_description: str
    memory_date: date
    created_by_account_id: int | None
    created_by_role: Literal["senior", "family"]
    created_by_name: str
    image_status: Literal["pending", "ready"]
    image_mime_type: str | None
    image_size_bytes: int | None
    image_width: int | None
    image_height: int | None
    created_at: datetime
    updated_at: datetime
    image_url: str


class MemoryVisualDescriptionRequest(ApiModel):
    # Ticked each time: this request sends the stored photo to a cloud vision model.
    consent: Literal[True]


class MemoryVisualDescriptionDraft(ApiModel):
    description: str


class FamilyInvitationCreate(ApiModel):
    can_view_health: bool = False
    can_receive_alerts: bool = False
    expires_in_hours: int = Field(default=1, ge=1, le=24)


class FamilyInvitationOut(ApiModel):
    id: int
    senior_id: int
    can_view_health: bool
    can_receive_alerts: bool
    expires_at: datetime
    use_count: int
    revoked_at: datetime | None
    created_at: datetime


class FamilyInvitationCreated(FamilyInvitationOut):
    invitation_code: str


class FamilyInvitationRedeem(ApiModel):
    invitation_code: str = Field(min_length=8, max_length=128)


class SeniorSettingsUpdate(ApiModel):
    water_cup_ml: int = Field(default=200, strict=True)

    @field_validator("water_cup_ml")
    @classmethod
    def validate_water_cup(cls, value):
        if value not in (150, 200, 240, 250, 300):
            raise ValueError("請選擇支援的水杯容量")
        return value

    height_cm: float | None = Field(default=None, ge=50, le=250, allow_inf_nan=False)
    weight_kg: float | None = Field(default=None, ge=10, le=400, allow_inf_nan=False)

    @field_validator("height_cm", "weight_kg", mode="before")
    @classmethod
    def validate_measurement(cls, value):
        # Omission preserves old values; explicit null/string/bool is not a measurement.
        if type(value) not in (int, float):
            raise ValueError("請提供有效的數值")
        return value

    interface_language: str | None = Field(default=None, min_length=2, max_length=20)
    timezone: str | None = Field(default=None, min_length=1, max_length=50)
    font_scale: float | None = Field(default=None, ge=0.8, le=2.0)
    voice_playback_enabled: bool | None = None
    microphone_enabled: bool | None = None
    camera_enabled: bool | None = None
    do_not_disturb_start: time | None = None
    do_not_disturb_end: time | None = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone 必須是有效的 IANA 時區") from exc
        return value

    @model_validator(mode="after")
    def validate_update(self):
        if not self.model_fields_set:
            raise ValueError("至少要提供一個設定欄位")
        has_start = "do_not_disturb_start" in self.model_fields_set
        has_end = "do_not_disturb_end" in self.model_fields_set
        if has_start != has_end:
            raise ValueError("勿擾開始與結束時間必須一起提供")
        if has_start and ((self.do_not_disturb_start is None) != (self.do_not_disturb_end is None)):
            raise ValueError("勿擾開始與結束時間必須同時為空或同時有值")
        return self


class SeniorSettingsOut(ApiModel):
    water_cup_ml: int
    height_cm: float | None
    weight_kg: float | None
    senior_id: int
    interface_language: str
    timezone: str
    font_scale: float
    voice_playback_enabled: bool
    microphone_enabled: bool
    camera_enabled: bool
    do_not_disturb_start: time | None
    do_not_disturb_end: time | None
    updated_at: datetime


class DataAccessLogOut(ApiModel):
    id: int
    senior_id: int
    actor_account_id: int
    actor_role: Literal["senior", "family"]
    actor_name: str
    resource_type: Literal[
        "daily_summary",
        "medications",
        "medication_records",
        "life_statuses",
        "check_ins",
        "weekly_trend",
        "reminders",
        "reminder_notifications",
        "alerts",
        "messages",
        "device",
        "location",
        "permissions",
        "conversation_health",
        "device_health",
    ]
    action: Literal["view", "update", "export"]
    result: Literal["allowed", "denied"]
    resource_identifier: str | None
    before_value: dict[str, Any] | None
    after_value: dict[str, Any] | None
    accessed_at: datetime


class MedicationCreate(ApiModel):
    senior_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=100)
    dosage: str = Field(min_length=1, max_length=100)
    instruction: str | None = Field(default=None, max_length=300)
    reminder_times: list[str] = Field(min_length=1, max_length=8)

    @field_validator("reminder_times")
    @classmethod
    def validate_reminder_times(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            try:
                parsed = datetime.strptime(value, "%H:%M")
            except ValueError as exc:
                raise ValueError("提醒時間必須使用 HH:MM 格式") from exc
            normalized.append(parsed.strftime("%H:%M"))
        return sorted(set(normalized))


class MedicationOut(MedicationCreate):
    reminder_times: list[str] = Field(max_length=8)
    strength: str | None = None
    frequency: str | None = None
    route: str | None = None
    duration: int | None = None
    quantity: str | None = None
    course_start: date | None = None
    course_end: date | None = None
    id: int
    active: bool
    created_at: datetime


class MedicationScanRequest(ApiModel):
    senior_id: int = Field(gt=0)
    image_data_url: str = Field(min_length=100, max_length=8_000_000)


class MedicationDocumentScanRequest(MedicationScanRequest):
    replaces_draft_id: UUID | None = None


class MedicationScanItem(ApiModel):
    name: str = Field(max_length=100)
    dosage: str = Field(max_length=100)
    instruction: str | None = Field(default=None, max_length=300)
    schedule_text: str | None = Field(default=None, max_length=200)
    reminder_times: list[str] = Field(default_factory=list, max_length=8)
    confidence: float = Field(ge=0, le=1)

    @field_validator("reminder_times")
    @classmethod
    def validate_scan_times(cls, values: list[str]) -> list[str]:
        if not values:
            return []
        return MedicationCreate.validate_reminder_times(values)


class MedicationScanResult(ApiModel):
    usable: bool
    patient_name: str | None = Field(default=None, max_length=100)
    medications: list[MedicationScanItem] = Field(default_factory=list, max_length=20)
    warnings: list[str] = Field(default_factory=list, max_length=20)
    requires_confirmation: Literal[True] = True


class MedicationDraftEvidence(ApiModel):
    view: Literal["original", "corroborating"]
    source_line_index: int = Field(ge=0)
    raw_text: str
    polygon: list[tuple[float, float]] = Field(min_length=4, max_length=4)
    confidence: float = Field(ge=0, le=1)


class MedicationDraftCandidate(ApiModel):
    value: str | int | None
    ocr_value: str | None = None
    confidence: float = Field(ge=0, le=1)
    sources: list[MedicationDraftEvidence]


class MedicationDraftField(ApiModel):
    candidate_value: str | int | None
    confirmed_value: Literal[None] = None
    confirmation_status: Literal["pending"]
    status: str
    candidates: list[MedicationDraftCandidate]


class MedicationDraftRow(ApiModel):
    row_id: int
    fields: dict[str, MedicationDraftField]


class MedicationDraftClassification(ApiModel):
    reason: str
    sources: list[MedicationDraftEvidence]


class MedicationReviewReference(ApiModel):
    draft_id: UUID
    revision: int
    expires_at: datetime
    row_ids: dict[int, UUID]


class MedicationDocumentDraft(ApiModel):
    schema_version: Literal[1]
    image: str
    document_type: Literal["medication_bag", "medication_list", "prescription", "unknown", "receipt_detail"]
    classification: MedicationDraftClassification
    suggested_purpose: Literal["medication_management", "pickup_management"] | None
    confirmed_purpose: Literal[None] = None
    requires_confirmation: Literal[True]
    manual_entry_allowed: Literal[True]
    medications: list[MedicationDraftRow]
    prescription: dict[str, MedicationDraftField] | None
    warnings: list[str]
    ocr_lines: list[MedicationDraftEvidence]
    corroborating_ocr_lines: list[MedicationDraftEvidence]
    unassigned_source_line_indices: list[int]
    review: MedicationReviewReference | None = None


class AssistantRequest(ApiModel):
    senior_id: int = Field(gt=0)
    message: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(default_factory=lambda: str(__import__("uuid").uuid4()), pattern=r"^[a-fA-F0-9-]{32,36}$")
    # A 回憶時光 photo the senior is looking at: the Agent answers as a chat about that photo.
    photo_id: int | None = Field(default=None, gt=0)
    # Said aloud and sent without being read first (the call-style voice chat): the Agent only asks before
    # setting or moving a reminder; the page sends the same sentence again, without this, after a yes.
    confirm_reminders: StrictBool = False


class AssistantSource(ApiModel):
    number: int
    title: str
    url: str
    source_id: str


class AssistantResponse(ApiModel):
    reply: str = Field(min_length=1, max_length=12000)
    request_id: str | None = None
    spoken_text: str | None = None
    status: str | None = None
    route: str | None = None
    sources: list[AssistantSource] = Field(default_factory=list)


class CompanionSessionRequest(ApiModel):
    avatar: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


# The voices the senior can pick in 設定 for VoCare's replies (the Agent's app.tts.registry.REPLY_VOICES).
ReplyVoice = Literal["zf_xiaoxiao", "zf_xiaobei", "zf_xiaoyi", "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang"]


class CompanionSpeechRequest(ApiModel):
    senior_id: int = Field(gt=0)
    request_id: str = Field(pattern=r"^[a-fA-F0-9-]{32,36}$")
    part: int = Field(default=0, ge=0, le=60)
    voice: ReplyVoice | None = None


class AssistantSpeechRequest(ApiModel):
    senior_id: int = Field(gt=0)
    request_id: str = Field(pattern=r"^[a-fA-F0-9-]{32,36}$")
    voice: ReplyVoice | None = None


class MedicationUpdate(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    dosage: str | None = Field(default=None, min_length=1, max_length=100)
    instruction: str | None = Field(default=None, max_length=300)
    reminder_times: list[str] | None = Field(default=None, min_length=1, max_length=8)
    active: bool | None = None

    @field_validator("reminder_times")
    @classmethod
    def validate_reminder_times(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return MedicationCreate.validate_reminder_times(values)

    @model_validator(mode="after")
    def require_change(self):
        if not self.model_fields_set:
            raise ValueError("至少要提供一個用藥計畫欄位")
        return self


class MedicationRecordCreate(ApiModel):
    medication_id: int = Field(gt=0)
    scheduled_at: datetime
    status: Literal["taken", "missed", "skipped"]
    taken_at: datetime | None = None
    note: str | None = Field(default=None, max_length=300)


class MedicationRecordOut(MedicationRecordCreate):
    id: int
    senior_id: int
    status: Literal["pending", "snoozed", "taken", "missed", "skipped"]
    snoozed_until: datetime | None
    missed_alert_id: int | None
    created_at: datetime
    updated_at: datetime


class MedicationRecordAction(ApiModel):
    status: Literal["snoozed", "taken", "skipped"]
    snooze_minutes: int | None = Field(default=None, ge=5, le=120)
    note: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def validate_action(self):
        if self.status == "snoozed" and self.snooze_minutes is None:
            raise ValueError("稍後提醒必須提供 snooze_minutes")
        if self.status != "snoozed" and self.snooze_minutes is not None:
            raise ValueError("只有稍後提醒可以提供 snooze_minutes")
        return self


class ReminderCreate(ApiModel):
    senior_id: int = Field(gt=0)
    reminder_type: Literal["appointment", "hydration", "meal", "rest", "other"]
    title: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    location: str | None = Field(default=None, max_length=200)
    scheduled_at: datetime
    missed_after_minutes: int = Field(default=30, ge=1, le=1440)


class ReminderOut(ReminderCreate):
    id: int
    status: Literal["pending", "snoozed", "completed", "missed", "cancelled"]
    snoozed_until: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ReminderAction(ApiModel):
    status: Literal["snoozed", "completed", "cancelled"]
    snooze_minutes: int | None = Field(default=None, ge=5, le=1440)

    @model_validator(mode="after")
    def validate_action(self):
        if self.status == "snoozed" and self.snooze_minutes is None:
            raise ValueError("稍後提醒必須提供 snooze_minutes")
        if self.status != "snoozed" and self.snooze_minutes is not None:
            raise ValueError("只有稍後提醒可以提供 snooze_minutes")
        return self


class ReminderNotificationAction(ApiModel):
    status: Literal["snoozed", "taken", "skipped", "completed"]


class ReminderNotificationOut(ApiModel):
    id: int
    senior_id: int
    source_type: Literal["medication", "reminder", "pickup"]
    source_id: int
    medication_record_id: int | None
    reminder_id: int | None
    pickup_batch_id: UUID | None = None
    scheduled_at: datetime
    due_at: datetime
    notified_at: datetime | None
    action: Literal[
        "notified", "snoozed", "taken", "skipped", "completed", "missed"
    ]
    action_at: datetime | None
    snoozed_until: datetime | None
    title: str
    description: str | None
    location: str | None
    medication_name: str | None
    dosage: str | None
    instruction: str | None
    note: str | None


class DailySelfReportUpdate(ApiModel):
    sleep_status: Literal["good", "normal", "poor"] | None = None
    physical_status: Literal["good", "normal", "poor"] | None = None
    has_eaten: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def require_changes(self):
        if not self.model_fields_set:
            raise ValueError("請提供要更新的回報欄位")
        return self


class DailySelfReportOut(ApiModel):
    senior_id: int
    report_date: date
    day_ends_at: datetime
    sleep_status: Literal["good", "normal", "poor"] | None
    physical_status: Literal["good", "normal", "poor"] | None
    has_eaten: bool | None


class LifeStatusCreate(ApiModel):
    quick_event_id: UUID | None = None
    senior_id: int = Field(gt=0)
    category: Literal["hydration", "meal", "sleep", "discomfort"]
    amount_ml: int | None = Field(default=None, strict=True, ge=1, le=2000)
    meal_status: Literal["finished", "partial", "skipped"] | None = None
    sleep_hours: float | None = Field(default=None, ge=0, le=24)
    discomfort_level: int | None = Field(default=None, ge=0, le=10)
    note: str | None = Field(default=None, max_length=300)
    recorded_at: datetime | None = None

    @model_validator(mode="after")
    def validate_category_value(self):
        if self.quick_event_id is not None and self.category != "hydration":
            raise ValueError("快速紀錄僅適用飲水")
        supplied = {
            "hydration": self.amount_ml,
            "meal": self.meal_status,
            "sleep": self.sleep_hours,
            "discomfort": self.discomfort_level,
        }
        if supplied[self.category] is None:
            raise ValueError("生活回報必須提供與 category 對應的數值")
        if any(value is not None for key, value in supplied.items() if key != self.category):
            raise ValueError("生活回報只能提供與 category 對應的數值")
        return self


class LifeStatusOut(LifeStatusCreate):
    # Historical records may predate the stricter creation limit.
    amount_ml: int | None = Field(default=None, ge=1, le=5000)
    id: int
    recorded_at: datetime
    created_at: datetime


class CheckInCreate(ApiModel):
    senior_id: int = Field(gt=0)
    status: Literal["safe", "need_help", "no_response"]
    help_type: Literal["discomfort", "family_assistance", "emergency"] | None = None
    note: str | None = Field(default=None, max_length=300)
    checked_at: datetime | None = None

    @model_validator(mode="after")
    def validate_help_type(self):
        if self.help_type is not None and self.status != "need_help":
            raise ValueError("help_type 只能用於 need_help 求助紀錄")
        return self


class CheckInOut(CheckInCreate):
    id: int
    checked_at: datetime
    created_at: datetime


class AlertCreate(ApiModel):
    senior_id: int = Field(gt=0)
    alert_type: Literal["medication", "check_in", "health", "fall", "device"]
    severity: Literal["info", "warning", "critical"]
    title: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=500)


class AlertUpdate(ApiModel):
    status: Literal["acknowledged", "resolved"]
    family_member_id: int = Field(gt=0)


class AlertOut(AlertCreate):
    id: int
    status: Literal["open", "acknowledged", "resolved"]
    handled_by_family_member_id: int | None
    handled_at: datetime | None
    created_at: datetime


class MessageFields(ApiModel):
    senior_id: int = Field(gt=0)
    family_member_id: int = Field(gt=0)
    sender_role: Literal["senior", "family"]
    content: str = Field(min_length=1, max_length=1000)
    reply_to_message_id: int | None = Field(default=None, gt=0)
    input_started_at: AwareDatetime | None = None
    input_duration_ms: int | None = Field(default=None, ge=0, le=3600000, strict=True)
    input_method: Literal["keyboard", "paste", "voice", "mixed", "unknown"] = "unknown"


class MessageCreate(MessageFields):
    template_key: Literal["family_help"] | None = None


class MessageOut(MessageFields):
    source: Literal["unknown", "human", "template", "ai_assisted", "ai_generated"] = "unknown"
    input_started_at: datetime | None = None
    id: int
    read_at: datetime | None
    created_at: datetime


class MessageConsentPatch(ApiModel):
    history_retrieval: StrictBool | None = None
    personalization_analysis: StrictBool | None = None
    input_timing: StrictBool | None = None
    unknown_supplement: StrictBool | None = None
    reply_preview: StrictBool | None = None

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("請指定欲變更的同意選項")
        return self


class MessageConsentFlags(ApiModel):
    history_retrieval: bool
    personalization_analysis: bool
    input_timing: bool
    unknown_supplement: bool = False
    reply_preview: bool = False


class MessageConsentOut(ApiModel):
    own: MessageConsentFlags
    effective: MessageConsentFlags


ReplyIntent = Literal["casual", "emotional", "life_update", "human_confirmation",
                      "high_risk", "emergency", "closing"]


class ReplyPreviewRequest(ApiModel):
    senior_id: int = Field(gt=0)
    family_member_id: int = Field(gt=0)
    message_id: int = Field(gt=0)


class ReplyPreviewOut(ApiModel):
    source: Literal["template", "ai_generated"]
    intent: ReplyIntent
    suggested_messages: list[str]
    confidence: float = Field(ge=0, le=1)
    requires_human_confirmation: Literal[True] = True
    should_end_conversation: bool
    risk_level: Literal["low", "elevated", "high", "emergency"]
    profile_version: int | None


class ConversationProfileOut(ApiModel):
    senior_id: int
    family_member_id: int
    language_profile: dict[str, Any]
    behavior_profile: dict[str, Any]
    sample_count: int
    confidence_level: Literal["insufficient_data", "low", "medium"]
    profile_version: int
    analyzed_at: datetime


class SummaryCategoryAvailability(ApiModel):
    available: bool
    has_data: bool | None
    reason: str | None = None


class DailySummary(ApiModel):
    senior: SeniorOut
    date: date
    start_date: date
    end_date: date
    timezone: str
    generated_at: datetime
    availability: dict[str, SummaryCategoryAvailability]
    medication_total: int | None
    medication_taken: int | None
    medication_missed: int | None
    medication_pending: int | None
    medication_snoozed: int | None
    medication_skipped: int | None
    medication_adherence_rate: float | None
    reminder_total: int | None
    reminder_completed: int | None
    reminder_missed: int | None
    reminder_pending: int | None
    reminder_snoozed: int | None
    hydration_total_ml: int | None
    meals_finished: int | None
    meals_partial: int | None
    meals_skipped: int | None
    sleep_hours: float | None
    discomfort_max_level: int | None
    latest_check_in: CheckInOut | None
    check_in_count: int | None
    need_help_count: int | None
    open_alerts: int | None
    critical_alerts: int | None
    unread_family_messages: int | None
    latest_activity_at: datetime | None


class WeeklyTrendDay(ApiModel):
    date: date
    availability: dict[str, SummaryCategoryAvailability]
    medication_total: int | None
    medication_taken: int | None
    medication_pending: int | None
    medication_snoozed: int | None
    medication_missed: int | None
    medication_skipped: int | None
    medication_adherence_rate: float | None
    reminder_total: int | None
    reminder_completed: int | None
    reminder_pending: int | None
    reminder_snoozed: int | None
    reminder_missed: int | None
    reminder_completion_rate: float | None
    hydration_total_ml: int | None
    meals_finished: int | None
    meals_partial: int | None
    meals_skipped: int | None
    sleep_hours: float | None
    discomfort_max_level: int | None
    latest_check_in_status: Literal["safe", "need_help", "no_response"] | None
    check_in_count: int | None
    need_help_count: int | None
    alerts_created: int | None
    critical_alerts_created: int | None
    latest_activity_at: datetime | None


class WeeklyTrendSummary(ApiModel):
    senior: SeniorOut
    start_date: date
    end_date: date
    timezone: str
    generated_at: datetime
    availability: dict[str, SummaryCategoryAvailability]
    days: list[WeeklyTrendDay] = Field(min_length=7, max_length=7)
    medication_adherence_rate: float | None
    reminder_completion_rate: float | None
    average_daily_hydration_ml: float | None
    average_sleep_hours: float | None
    sleep_reported_days: int | None
    check_in_days: int | None
    alerts_created: int | None
    critical_alerts_created: int | None


class ErrorDetail(ApiModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None


class ErrorResponse(ApiModel):
    detail: str
    error: ErrorDetail
    request_id: str


class TelemetryCreate(ApiModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    captured_at: AwareDatetime
    client_event_id: UUID

    @field_validator("captured_at", mode="before")
    @classmethod
    def explicit_timestamp(cls, value):
        if not isinstance(value, (str, datetime)):
            raise ValueError("captured_at 必須是含時區的時間")
        return value

    @field_validator("captured_at")
    @classmethod
    def not_future(cls, value):
        if value > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("captured_at 不可超過目前時間五分鐘")
        return value


class LocationCreate(TelemetryCreate):
    latitude: float = Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(strict=True, ge=-180, le=180, allow_inf_nan=False)
    accuracy_m: float = Field(strict=True, gt=0, le=10000, allow_inf_nan=False)
    source: Literal["gps", "network", "manual", "unknown"]


class LocationOut(LocationCreate):
    id: int
    senior_id: int
    received_at: AwareDatetime


class DeviceStatusCreate(TelemetryCreate):
    battery_percent: int = Field(strict=True, ge=0, le=100)
    is_charging: bool = Field(strict=True)
    network_type: Literal["wifi", "cellular", "offline", "unknown"]
    app_version: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_-]*$")


class DeviceStatusOut(DeviceStatusCreate):
    id: int
    senior_id: int
    received_at: AwareDatetime
