from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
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
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class FamilyRegister(FamilyMemberCreate):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(ApiModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AuthUser(ApiModel):
    account_id: int
    email: EmailStr
    role: Literal["senior", "family"]
    profile_id: int
    is_active: bool
    created_at: datetime
    session_id: str | None = Field(default=None, exclude=True)


class TokenResponse(ApiModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    refresh_expires_in: int
    user: AuthUser


class RefreshTokenRequest(ApiModel):
    refresh_token: str = Field(min_length=32, max_length=256)


class ChangePasswordRequest(ApiModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    @model_validator(mode="after")
    def require_new_password(self):
        if self.current_password == self.new_password:
            raise ValueError("新密碼不可與目前密碼相同")
        return self


class PasswordResetRequest(ApiModel):
    email: EmailStr


class PasswordResetRequested(ApiModel):
    message: str
    reset_token: str | None = None
    expires_in: int | None = None


class PasswordResetConfirm(ApiModel):
    reset_token: str = Field(min_length=32, max_length=256)
    new_password: str = Field(min_length=8, max_length=128)


class FamilyLinkCreate(ApiModel):
    senior_id: int = Field(gt=0)
    family_member_id: int = Field(gt=0)
    can_view_health: bool = True
    can_receive_alerts: bool = True


class FamilyLinkOut(FamilyLinkCreate):
    created_at: datetime


class FamilyLinkUpdate(ApiModel):
    can_view_health: bool | None = None
    can_receive_alerts: bool | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.can_view_health is None and self.can_receive_alerts is None:
            raise ValueError("至少要提供一個家屬授權欄位")
        return self


class FamilyInvitationCreate(ApiModel):
    can_view_health: bool = True
    can_receive_alerts: bool = True
    expires_in_hours: int = Field(default=24, ge=1, le=168)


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
    ]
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
    id: int
    active: bool
    created_at: datetime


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


class LifeStatusCreate(ApiModel):
    senior_id: int = Field(gt=0)
    category: Literal["hydration", "meal", "sleep", "discomfort"]
    amount_ml: int | None = Field(default=None, ge=1, le=5000)
    meal_status: Literal["finished", "partial", "skipped"] | None = None
    sleep_hours: float | None = Field(default=None, ge=0, le=24)
    discomfort_level: int | None = Field(default=None, ge=0, le=10)
    note: str | None = Field(default=None, max_length=300)
    recorded_at: datetime | None = None

    @model_validator(mode="after")
    def validate_category_value(self):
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
    id: int
    recorded_at: datetime
    created_at: datetime


class CheckInCreate(ApiModel):
    senior_id: int = Field(gt=0)
    status: Literal["safe", "need_help", "no_response"]
    note: str | None = Field(default=None, max_length=300)
    checked_at: datetime | None = None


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


class MessageCreate(ApiModel):
    senior_id: int = Field(gt=0)
    family_member_id: int = Field(gt=0)
    sender_role: Literal["senior", "family"]
    content: str = Field(min_length=1, max_length=1000)


class MessageOut(MessageCreate):
    id: int
    read_at: datetime | None
    created_at: datetime


class DailySummary(ApiModel):
    senior: SeniorOut
    date: date
    medication_total: int
    medication_taken: int
    medication_missed: int
    medication_pending: int
    medication_snoozed: int
    medication_skipped: int
    reminder_total: int
    reminder_completed: int
    reminder_missed: int
    reminder_pending: int
    reminder_snoozed: int
    hydration_total_ml: int
    meals_finished: int
    meals_partial: int
    meals_skipped: int
    sleep_hours: float | None
    discomfort_max_level: int | None
    latest_check_in: CheckInOut | None
    open_alerts: int
    critical_alerts: int
    unread_family_messages: int


class WeeklyTrendDay(ApiModel):
    date: date
    medication_total: int
    medication_taken: int
    medication_missed: int
    medication_skipped: int
    medication_adherence_rate: float | None
    reminder_total: int
    reminder_completed: int
    reminder_missed: int
    reminder_completion_rate: float | None
    hydration_total_ml: int
    meals_finished: int
    meals_partial: int
    meals_skipped: int
    sleep_hours: float | None
    discomfort_max_level: int | None
    latest_check_in_status: Literal["safe", "need_help", "no_response"] | None
    alerts_created: int
    critical_alerts_created: int


class WeeklyTrendSummary(ApiModel):
    senior: SeniorOut
    start_date: date
    end_date: date
    days: list[WeeklyTrendDay] = Field(min_length=7, max_length=7)
    medication_adherence_rate: float | None
    reminder_completion_rate: float | None
    average_daily_hydration_ml: float
    average_sleep_hours: float | None
    sleep_reported_days: int
    check_in_days: int
    alerts_created: int
    critical_alerts_created: int


class ErrorDetail(ApiModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None


class ErrorResponse(ApiModel):
    detail: str
    error: ErrorDetail
    request_id: str
