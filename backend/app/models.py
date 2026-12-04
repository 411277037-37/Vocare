from __future__ import annotations

from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Float,
    Uuid,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Senior(Base):
    __tablename__ = "seniors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    birth_date: Mapped[date | None] = mapped_column(Date)
    phone: Mapped[str | None] = mapped_column(String(30))
    preferred_language: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="zh-TW"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FamilyMember(Base):
    __tablename__ = "family_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    relationship_label: Mapped[str] = mapped_column(String(30), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UserAccount(Base):
    __tablename__ = "user_accounts"
    __table_args__ = (
        CheckConstraint("role IN ('senior', 'family')", name="ck_user_accounts_role"),
        CheckConstraint(
            "(role = 'senior' AND senior_id IS NOT NULL AND family_member_id IS NULL) "
            "OR (role = 'family' AND family_member_id IS NOT NULL AND senior_id IS NULL)",
            name="ck_user_accounts_profile_for_role",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    senior_id: Mapped[int | None] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), unique=True
    )
    family_member_id: Mapped[int | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), unique=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    email_verification_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    login_failure_window_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProfileAvatar(Base):
    """Each account manages one private photograph; bytes remain outside PostgreSQL."""
    __tablename__ = "profile_avatars"
    __table_args__ = (
        UniqueConstraint("storage_key", name="uq_profile_avatars_storage_key"),
        CheckConstraint("size_bytes > 0", name="ck_profile_avatar_size"),
        CheckConstraint("width > 0 AND height > 0", name="ck_profile_avatar_dimensions"),
    )

    account_id: Mapped[int] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(30), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


Index("uq_user_email_normalized", func.lower(func.btrim(UserAccount.email)), unique=True)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("idx_auth_sessions_account", "account_id"),
        Index("idx_auth_sessions_refresh_hash", "refresh_token_hash", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    refresh_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"
    __table_args__ = (
        Index("idx_password_reset_tokens_account", "account_id", "created_at"),
        CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="ck_account_token_purpose"),
        Index("idx_password_reset_tokens_hash", "token_hash", unique=True),
    )

    purpose: Mapped[str] = mapped_column(String(20), nullable=False, server_default="reset_password")
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SeniorSettings(Base):
    __tablename__ = "senior_settings"
    water_cup_ml: Mapped[int] = mapped_column(Integer, nullable=False, server_default="200")
    height_cm: Mapped[float | None] = mapped_column(Float)
    weight_kg: Mapped[float | None] = mapped_column(Float)
    __table_args__ = (
        CheckConstraint("water_cup_ml IN (150, 200, 240, 250, 300)", name="ck_senior_settings_water_cup"),
        CheckConstraint("height_cm BETWEEN 50 AND 250", name="ck_senior_settings_height"),
        CheckConstraint("weight_kg BETWEEN 10 AND 400", name="ck_senior_settings_weight"),
        CheckConstraint(
            "font_scale BETWEEN 0.8 AND 2.0", name="ck_senior_settings_font_scale"
        ),
        CheckConstraint(
            "(do_not_disturb_start IS NULL AND do_not_disturb_end IS NULL) OR "
            "(do_not_disturb_start IS NOT NULL AND do_not_disturb_end IS NOT NULL)",
            name="ck_senior_settings_dnd_pair",
        ),
    )

    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), primary_key=True
    )
    interface_language: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="zh-TW"
    )
    timezone: Mapped[str] = mapped_column(
        String(50), nullable=False, server_default="Asia/Taipei"
    )
    font_scale: Mapped[float] = mapped_column(
        Numeric(3, 2), nullable=False, server_default="1.00"
    )
    voice_playback_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    microphone_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    camera_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    do_not_disturb_start: Mapped[time | None] = mapped_column(Time)
    do_not_disturb_end: Mapped[time | None] = mapped_column(Time)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FamilyInvitation(Base):
    __tablename__ = "family_invitations"
    __table_args__ = (
        CheckConstraint("use_count >= 0", name="ck_family_invitations_use_count"),
        Index("idx_family_invitations_senior", "senior_id", "created_at"),
        Index("idx_family_invitations_code_hash", "code_hash", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    can_view_health: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_receive_alerts: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    use_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DataAccessLog(Base):
    __tablename__ = "data_access_logs"
    __table_args__ = (
        CheckConstraint("actor_role IN ('senior', 'family')", name="ck_access_logs_role"),
        CheckConstraint(
            "resource_type IN ('daily_summary', 'medications', 'medication_records', "
            "'life_statuses', 'check_ins', 'weekly_trend', 'reminders', "
            "'reminder_notifications', 'alerts', 'messages', 'device', 'location', "
            "'permissions', 'conversation_health', 'device_health')",
            name="ck_access_logs_resource_type",
        ),
        CheckConstraint(
            "action IN ('view', 'update', 'export')",
            name="ck_access_logs_action",
        ),
        CheckConstraint(
            "result IN ('allowed', 'denied')",
            name="ck_access_logs_result",
        ),
        Index("idx_access_logs_senior_time", "senior_id", "accessed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    actor_account_id: Mapped[int] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False
    )
    actor_role: Mapped[str] = mapped_column(String(20), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="view"
    )
    result: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="allowed"
    )
    resource_identifier: Mapped[str | None] = mapped_column(String(200))
    before_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after_value: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    accessed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SeniorFamilyLink(Base):
    __tablename__ = "senior_family_links"
    __table_args__ = (
        UniqueConstraint("senior_id", "emergency_priority", name="uq_family_emergency_priority"),
        CheckConstraint("emergency_priority IN (1, 2)", name="ck_family_emergency_priority"),
    )
    emergency_priority: Mapped[int | None] = mapped_column(Integer, nullable=True)

    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), primary_key=True
    )
    family_member_id: Mapped[int] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), primary_key=True
    )
    can_view_health: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_receive_alerts: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_view_schedule: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_view_life_status: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_view_safety_status: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_view_daily_summary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_use_messages: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_view_device: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    can_view_location: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # Apple 健康 and other device health data: a separate grant, off until the senior shares it.
    can_view_device_health: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    updated_by_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_accounts.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Medication(Base):
    __tablename__ = "medications"
    __table_args__ = (
        Index("idx_medications_senior", "senior_id"),
        UniqueConstraint("review_submission_id", "review_row_id", name="uq_med_review_submission_row"),
        CheckConstraint("course_start <= course_end", name="ck_med_course_dates"),
        CheckConstraint("review_submission_id IS NULL OR jsonb_array_length(reminder_times) = 0 "
                        "OR (course_start IS NOT NULL AND course_end IS NOT NULL)",
                        name="ck_med_review_course"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    dosage: Mapped[str] = mapped_column(String(100), nullable=False)
    strength: Mapped[str | None] = mapped_column(String(100))
    frequency: Mapped[str | None] = mapped_column(String(100))
    route: Mapped[str | None] = mapped_column(String(100))
    duration: Mapped[int | None] = mapped_column(Integer)
    quantity: Mapped[str | None] = mapped_column(String(100))
    course_start: Mapped[date | None] = mapped_column(Date)
    course_end: Mapped[date | None] = mapped_column(Date)
    review_submission_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("medication_review_submissions.id", name="fk_med_review_submission", ondelete="SET NULL"))
    review_row_id: Mapped[UUID | None] = mapped_column(Uuid)
    instruction: Mapped[str | None] = mapped_column(String(300))
    reminder_times: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MedicationRecord(Base):
    __tablename__ = "medication_records"
    __table_args__ = (
        UniqueConstraint(
            "medication_id", "scheduled_at", name="uq_medication_record_schedule"
        ),
        CheckConstraint(
            "status IN ('pending', 'snoozed', 'taken', 'missed', 'skipped')",
            name="ck_medication_records_status",
        ),
        Index("idx_records_senior_time", "senior_id", "scheduled_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    medication_id: Mapped[int] = mapped_column(
        ForeignKey("medications.id", ondelete="CASCADE"), nullable=False
    )
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    missed_alert_id: Mapped[int | None] = mapped_column(
        ForeignKey("alerts.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ReminderSeries(Base):
    __tablename__ = "reminder_series"
    __table_args__ = (CheckConstraint("recurrence IN ('daily','weekly')", name="ck_reminder_series_recurrence"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    recurrence: Mapped[str] = mapped_column(String(10), nullable=False)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        CheckConstraint(
            "reminder_type IN ('appointment', 'hydration', 'meal', 'rest', 'other')",
            name="ck_reminders_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'snoozed', 'completed', 'missed', 'cancelled')",
            name="ck_reminders_status",
        ),
        CheckConstraint(
            "missed_after_minutes BETWEEN 1 AND 1440",
            name="ck_reminders_missed_after_minutes",
        ),
        Index("idx_reminders_senior_time", "senior_id", "scheduled_at"),
        UniqueConstraint("series_id", "scheduled_at", name="uq_reminders_series_occurrence"),
        CheckConstraint("pickup_batch_id IS NULL OR series_id IS NULL", name="ck_reminders_pickup_no_series"),
        Index("idx_reminders_pickup_batch", "pickup_batch_id", "id",
              postgresql_where=text("pickup_batch_id IS NOT NULL")),
        Index("uq_reminders_active_pickup_batch", "pickup_batch_id", unique=True,
              postgresql_where=text("pickup_batch_id IS NOT NULL AND status IN ('pending', 'snoozed')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    series_id: Mapped[int | None] = mapped_column(ForeignKey("reminder_series.id", ondelete="SET NULL"))
    pickup_batch_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("prescription_pickup_batches.id", ondelete="CASCADE", name="fk_reminders_pickup_batch"))
    reminder_type: Mapped[str] = mapped_column(String(30), nullable=False)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    location: Mapped[str | None] = mapped_column(String(200))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="pending"
    )
    missed_after_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="30"
    )
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class ReminderNotification(Base):
    __tablename__ = "reminder_notifications"
    __table_args__ = (
        CheckConstraint(
            "(medication_record_id IS NOT NULL AND reminder_id IS NULL) OR "
            "(medication_record_id IS NULL AND reminder_id IS NOT NULL)",
            name="ck_reminder_notifications_source",
        ),
        CheckConstraint(
            "action IN ('notified', 'snoozed', 'taken', 'skipped', "
            "'completed', 'missed')",
            name="ck_reminder_notifications_action",
        ),
        UniqueConstraint(
            "medication_record_id",
            "due_at",
            name="uq_reminder_notifications_medication_due",
        ),
        UniqueConstraint(
            "reminder_id",
            "due_at",
            name="uq_reminder_notifications_reminder_due",
        ),
        Index(
            "idx_reminder_notifications_senior_time",
            "senior_id",
            "notified_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    medication_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("medication_records.id", ondelete="CASCADE")
    )
    reminder_id: Mapped[int | None] = mapped_column(
        ForeignKey("reminders.id", ondelete="CASCADE")
    )
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    action: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="notified"
    )
    action_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DailySelfReport(Base):
    __tablename__ = "daily_self_reports"
    __table_args__ = (
        CheckConstraint("sleep_status IN ('good', 'normal', 'poor')", name="ck_daily_report_sleep"),
        CheckConstraint("physical_status IN ('good', 'normal', 'poor')", name="ck_daily_report_physical"),
    )
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), primary_key=True)
    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    sleep_status: Mapped[str | None] = mapped_column(String(10))
    physical_status: Mapped[str | None] = mapped_column(String(10))
    has_eaten: Mapped[bool | None] = mapped_column(Boolean)


class LifeStatus(Base):
    quick_event_id: Mapped[str | None] = mapped_column(String(36))
    __tablename__ = "life_statuses"
    __table_args__ = (
        CheckConstraint(
            "category IN ('hydration', 'meal', 'sleep', 'discomfort')",
            name="ck_life_statuses_category",
        ),
        CheckConstraint(
            "meal_status IS NULL OR meal_status IN ('finished', 'partial', 'skipped')",
            name="ck_life_statuses_meal_status",
        ),
        CheckConstraint(
            "amount_ml IS NULL OR amount_ml BETWEEN 1 AND 5000",
            name="ck_life_statuses_amount_ml",
        ),
        CheckConstraint(
            "sleep_hours IS NULL OR sleep_hours BETWEEN 0 AND 24",
            name="ck_life_statuses_sleep_hours",
        ),
        CheckConstraint(
            "discomfort_level IS NULL OR discomfort_level BETWEEN 0 AND 10",
            name="ck_life_statuses_discomfort_level",
        ),
        CheckConstraint(
            "(category = 'hydration' AND amount_ml IS NOT NULL AND meal_status IS NULL "
            "AND sleep_hours IS NULL AND discomfort_level IS NULL) OR "
            "(category = 'meal' AND amount_ml IS NULL AND meal_status IS NOT NULL "
            "AND sleep_hours IS NULL AND discomfort_level IS NULL) OR "
            "(category = 'sleep' AND amount_ml IS NULL AND meal_status IS NULL "
            "AND sleep_hours IS NOT NULL AND discomfort_level IS NULL) OR "
            "(category = 'discomfort' AND amount_ml IS NULL AND meal_status IS NULL "
            "AND sleep_hours IS NULL AND discomfort_level IS NOT NULL)",
            name="ck_life_statuses_value_for_category",
        ),
        UniqueConstraint("senior_id", "quick_event_id", name="uq_life_quick_event"),
        Index("idx_life_statuses_senior_time", "senior_id", "recorded_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    amount_ml: Mapped[int | None] = mapped_column(Integer)
    meal_status: Mapped[str | None] = mapped_column(String(20))
    sleep_hours: Mapped[float | None] = mapped_column(Numeric(4, 2))
    discomfort_level: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(300))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CheckIn(Base):
    __tablename__ = "check_ins"
    __table_args__ = (
        CheckConstraint(
            "status IN ('safe', 'need_help', 'no_response')",
            name="ck_check_ins_status",
        ),
        CheckConstraint(
            "help_type IS NULL OR help_type IN "
            "('discomfort', 'family_assistance', 'emergency')",
            name="ck_check_ins_help_type",
        ),
        Index("idx_check_ins_senior_time", "senior_id", "checked_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    help_type: Mapped[str | None] = mapped_column(String(30))
    note: Mapped[str | None] = mapped_column(String(300))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint(
            "alert_type IN ('medication', 'check_in', 'health', 'fall', 'device')",
            name="ck_alerts_type",
        ),
        CheckConstraint(
            "severity IN ('info', 'warning', 'critical')",
            name="ck_alerts_severity",
        ),
        CheckConstraint(
            "status IN ('open', 'acknowledged', 'resolved')",
            name="ck_alerts_status",
        ),
        Index("idx_alerts_senior_status", "senior_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    alert_type: Mapped[str] = mapped_column(String(30), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="open"
    )
    handled_by_family_member_id: Mapped[int | None] = mapped_column(
        ForeignKey("family_members.id", ondelete="SET NULL")
    )
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "sender_role IN ('senior', 'family')", name="ck_messages_sender_role"
        ),
        UniqueConstraint("id", "senior_id", "family_member_id", name="uq_messages_id_pair"),
        ForeignKeyConstraint(
            ["reply_to_message_id", "senior_id", "family_member_id"],
            ["messages.id", "messages.senior_id", "messages.family_member_id"],
            name="fk_messages_reply_pair",
        ),
        CheckConstraint("source IN ('unknown','human','template','ai_assisted','ai_generated')",
                        name="ck_messages_source"),
        CheckConstraint("input_method IN ('keyboard','paste','voice','mixed','unknown')",
                        name="ck_messages_input_method"),
        CheckConstraint("input_duration_ms BETWEEN 0 AND 3600000", name="ck_messages_input_duration"),
        Index("idx_messages_pair", "senior_id", "family_member_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(
        ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False
    )
    family_member_id: Mapped[int] = mapped_column(
        ForeignKey("family_members.id", ondelete="CASCADE"), nullable=False
    )
    sender_role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(String(1000), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False, server_default="unknown")
    reply_to_message_id: Mapped[int | None] = mapped_column(Integer)
    input_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    input_duration_ms: Mapped[int | None] = mapped_column(Integer)
    input_method: Mapped[str] = mapped_column(String(20), nullable=False, server_default="unknown")
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MessageDataConsent(Base):
    __tablename__ = "message_data_consents"
    __table_args__ = (
        ForeignKeyConstraint(["senior_id", "family_member_id"],
                             ["senior_family_links.senior_id", "senior_family_links.family_member_id"],
                             ondelete="CASCADE", name="fk_message_data_consents_pair"),
        CheckConstraint("participant_role IN ('senior','family')", name="ck_message_data_consents_role"),
    )
    senior_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_member_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    participant_role: Mapped[str] = mapped_column(String(20), primary_key=True)
    history_retrieval: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    personalization_analysis: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    input_timing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    reply_preview: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    unknown_supplement: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    timing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ConversationProfile(Base):
    __tablename__ = "conversation_profiles"
    __table_args__ = (
        ForeignKeyConstraint(["senior_id", "family_member_id"],
                             ["senior_family_links.senior_id", "senior_family_links.family_member_id"],
                             ondelete="CASCADE", name="fk_conversation_profiles_pair"),
        CheckConstraint("confidence_level IN ('insufficient_data','low','medium')",
                        name="ck_conversation_profiles_confidence"),
    )
    senior_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_member_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    language_profile: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    behavior_profile: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence_level: Mapped[str] = mapped_column(String(20), nullable=False)
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MemoryMoment(Base):
    __tablename__ = "memory_moments"
    __table_args__ = (
        CheckConstraint("created_by_role IN ('senior', 'family')", name="ck_memory_moments_creator_role"),
        CheckConstraint("image_status IN ('pending', 'ready')", name="ck_memory_moments_image_status"),
        CheckConstraint("image_size_bytes IS NULL OR image_size_bytes >= 0", name="ck_memory_moments_image_size"),
        CheckConstraint("image_width IS NULL OR image_width > 0", name="ck_memory_moments_image_width"),
        CheckConstraint("image_height IS NULL OR image_height > 0", name="ck_memory_moments_image_height"),
        CheckConstraint("(image_status = 'pending' AND storage_key IS NULL) OR (image_status = 'ready' AND storage_key IS NOT NULL)", name="ck_memory_moments_image_state"),
        UniqueConstraint("storage_key", name="uq_memory_moments_storage_key"),
        Index("idx_memory_moments_senior_date", "senior_id", "memory_date"),
        Index("idx_memory_moments_creator", "created_by_account_id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # An AI draft of what the photo shows that a person saved; may still be wrong (see alembic 0023).
    visual_description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    memory_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_by_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    created_by_role: Mapped[str] = mapped_column(String(20), nullable=False)
    created_by_name: Mapped[str] = mapped_column(String(80), nullable=False)
    image_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    storage_key: Mapped[str | None] = mapped_column(String(500))
    image_mime_type: Mapped[str | None] = mapped_column(String(30))
    image_size_bytes: Mapped[int | None] = mapped_column(Integer)
    image_width: Mapped[int | None] = mapped_column(Integer)
    image_height: Mapped[int | None] = mapped_column(Integer)
    image_sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


def model_dict(instance: Base) -> dict[str, Any]:
    return {
        column.name: getattr(instance, column.name)
        for column in instance.__table__.columns
    }


class SeniorContact(Base):
    __tablename__ = "senior_contacts"
    __table_args__ = (
        Index("uq_active_senior_contact", "senior_id", "name", "relationship", "phone", unique=True, postgresql_where=text("is_active")),
        CheckConstraint("display_order >= 0", name="ck_contacts_order"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    family_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    relationship: Mapped[str] = mapped_column(String(30), nullable=False)
    phone: Mapped[str] = mapped_column(String(16), nullable=False)
    initials: Mapped[str] = mapped_column(String(4), nullable=False)
    is_favorite: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    is_emergency_contact: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_by_account_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class CallRecord(Base):
    __tablename__ = "call_records"
    __table_args__ = (
        UniqueConstraint("initiated_by_account_id", "idempotency_key", name="uq_call_idempotency"),
        Index("idx_calls_senior_time", "senior_id", "created_at", "id"),
        CheckConstraint("(contact_id IS NOT NULL AND system_target IS NULL) OR (contact_id IS NULL AND system_target = '119')", name="ck_calls_target"),
        CheckConstraint("source IN ('button', 'voice', 'emergency')", name="ck_calls_source"),
        CheckConstraint("status IN ('initiated', 'ringing', 'connected', 'ended', 'cancelled', 'failed')", name="ck_calls_status"),
        CheckConstraint("duration_seconds >= 0", name="ck_calls_duration"),
        CheckConstraint("is_demo = true", name="ck_calls_demo_only"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("senior_contacts.id", ondelete="RESTRICT"))
    system_target: Mapped[str | None] = mapped_column(String(10))
    initiated_by_account_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="RESTRICT"), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="initiated")
    name_snapshot: Mapped[str] = mapped_column(String(80), nullable=False)
    relationship_snapshot: Mapped[str] = mapped_column(String(30), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    ringing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    failure_code: Mapped[str | None] = mapped_column(String(40))
    provider_reference: Mapped[str | None] = mapped_column(String(120))


class UsedRefreshToken(Base):
    __tablename__ = "used_refresh_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuthAttemptBucket(Base):
    __tablename__ = "auth_attempt_buckets"
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LocationRecord(Base):
    __tablename__ = "location_records"
    __table_args__ = (
        UniqueConstraint("senior_id", "client_event_id", name="uq_location_senior_event"),
        Index("idx_location_senior_captured", "senior_id", "captured_at", "id"),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_location_latitude"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_location_longitude"),
        CheckConstraint("accuracy_m > 0 AND accuracy_m <= 10000", name="ck_location_accuracy"),
        CheckConstraint("source IN ('gps', 'network', 'manual', 'unknown')", name="ck_location_source"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    accuracy_m: Mapped[float] = mapped_column(Float, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    client_event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)


class DeviceStatusRecord(Base):
    __tablename__ = "device_status_records"
    __table_args__ = (
        UniqueConstraint("senior_id", "client_event_id", name="uq_device_senior_event"),
        Index("idx_device_senior_captured", "senior_id", "captured_at", "id"),
        CheckConstraint("battery_percent BETWEEN 0 AND 100", name="ck_device_battery"),
        CheckConstraint("network_type IN ('wifi', 'cellular', 'offline', 'unknown')", name="ck_device_network"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    battery_percent: Mapped[int] = mapped_column(Integer, nullable=False)
    is_charging: Mapped[bool] = mapped_column(Boolean, nullable=False)
    network_type: Mapped[str] = mapped_column(String(20), nullable=False)
    app_version: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    client_event_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)


class MedicationReviewDraft(Base):
    __tablename__ = "medication_review_drafts"
    __table_args__ = (
        CheckConstraint("schema_version > 0 AND revision > 0", name="ck_med_review_draft_version"),
        Index("ix_med_review_draft_expiry", "expires_at"),
        Index("ix_med_review_draft_senior", "senior_id"),
        Index("ix_med_review_draft_creator", "creator_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"))
    creator_account_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"))
    schema_version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    structure: Mapped[dict[str, Any]] = mapped_column(JSONB)


class MedicationReviewConfirmation(Base):
    __tablename__ = "medication_review_confirmations"
    __table_args__ = (UniqueConstraint("draft_id", "revision", name="uq_med_review_confirm_revision"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    draft_id: Mapped[UUID] = mapped_column(ForeignKey("medication_review_drafts.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    plan_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)


class MedicationReviewRequest(Base):
    __tablename__ = "medication_review_requests"
    __table_args__ = (
        ForeignKeyConstraint(["draft_id", "revision"], ["medication_review_confirmations.draft_id",
                             "medication_review_confirmations.revision"], ondelete="CASCADE"),
        CheckConstraint("operation IN ('confirm', 'dry-run')", name="ck_med_review_operation"),
        Index("ix_med_review_request_revision", "draft_id", "revision"),
    )

    draft_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    operation: Mapped[str] = mapped_column(String(8), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(Integer)


class MedicationReviewSubmission(Base):
    __tablename__ = "medication_review_submissions"
    __table_args__ = (UniqueConstraint("creator_account_id", "idempotency_key", name="uq_med_submit_actor_key"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"))
    creator_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    draft_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    confirmation_id: Mapped[UUID] = mapped_column(Uuid)
    revision: Mapped[int] = mapped_column(Integer)
    plan_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))
    document_type: Mapped[str] = mapped_column(String(24))
    medication_ids: Mapped[list[int]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MedicationOcrHistory(Base):
    """Photo-free summary of one document recognition; outlives the expiring review draft."""
    __tablename__ = "medication_ocr_history"
    __table_args__ = (
        CheckConstraint("status IN ('recognized', 'confirmed', 'saved', 'superseded', 'cancelled', 'failed')",
                        name="ck_med_ocr_history_status"),
        CheckConstraint("medication_count >= 0", name="ck_med_ocr_history_count"),
        CheckConstraint("creator_role IN ('senior', 'family')", name="ck_med_ocr_history_role"),
        CheckConstraint("raw_ocr IS NULL OR raw_ocr_expires_at IS NOT NULL", name="ck_med_ocr_history_raw_expiry"),
        CheckConstraint("(status = 'failed') = (failure_reason IS NOT NULL)", name="ck_med_ocr_history_failure"),
        Index("ix_med_ocr_history_owner", "creator_account_id", "senior_id", "recognized_at"),
        Index("ix_med_ocr_history_senior", "senior_id"),
        Index("ix_med_ocr_history_raw_expiry", "raw_ocr_expires_at", postgresql_where=text("raw_ocr IS NOT NULL")),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"))
    creator_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    creator_role: Mapped[str] = mapped_column(String(16))
    recognized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    document_type: Mapped[str] = mapped_column(String(24))
    medication_count: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    original: Mapped[dict[str, Any]] = mapped_column(JSONB)
    confirmed: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    superseded_by: Mapped[UUID | None] = mapped_column(Uuid)
    failure_reason: Mapped[str | None] = mapped_column(String(24))
    raw_ocr: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))  # None must be SQL NULL
    raw_ocr_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Prescription(Base):
    __tablename__ = "prescriptions"
    __table_args__ = (
        UniqueConstraint("created_by", "request_key", name="uq_prescription_actor_key"),
        CheckConstraint("prescription_type IN ('general','chronic_refill')", name="ck_prescription_type"),
        CheckConstraint("approved_pickup_count BETWEEN 1 AND 1000", name="ck_prescription_pickup_count"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    source_draft_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    source_confirmation_id: Mapped[UUID] = mapped_column(Uuid)
    source_plan_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    request_key: Mapped[str] = mapped_column(String(100))
    request_digest: Mapped[str] = mapped_column(String(64))
    issued_date: Mapped[date] = mapped_column(Date)
    prescription_type: Mapped[str] = mapped_column(String(24))
    approved_pickup_count: Mapped[int] = mapped_column(Integer)
    window_start: Mapped[date | None] = mapped_column(Date)
    window_end: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PrescriptionSourceRow(Base):
    __tablename__ = "prescription_source_rows"
    __table_args__ = (UniqueConstraint("prescription_id", "ocr_index", name="uq_prescription_ocr_index"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    prescription_id: Mapped[UUID] = mapped_column(ForeignKey("prescriptions.id", ondelete="CASCADE"))
    ocr_index: Mapped[int] = mapped_column(Integer)
    candidates: Mapped[dict[str, Any]] = mapped_column(JSONB)


class PrescriptionPickupBatch(Base):
    __tablename__ = "prescription_pickup_batches"
    __table_args__ = (
        UniqueConstraint("prescription_id", "sequence", name="uq_prescription_batch_sequence"),
        CheckConstraint("sequence > 0 AND revision > 0", name="ck_pickup_batch_version"),
        CheckConstraint("window_start <= window_end", name="ck_pickup_batch_window"),
        CheckConstraint("planned_date IS NULL OR planned_date BETWEEN window_start AND window_end",
                        name="ck_pickup_batch_planned"),
        CheckConstraint("actual_date IS NULL OR actual_date BETWEEN window_start AND window_end",
                        name="ck_pickup_batch_actual"),
        CheckConstraint("(status IN ('not_collected','cancelled') AND actual_date IS NULL) OR "
                        "(status IN ('partially_collected','collected') AND actual_date IS NOT NULL)",
                        name="ck_pickup_batch_outcome"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    prescription_id: Mapped[UUID] = mapped_column(ForeignKey("prescriptions.id", ondelete="CASCADE"))
    sequence: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    window_start: Mapped[date] = mapped_column(Date)
    window_end: Mapped[date] = mapped_column(Date)
    planned_date: Mapped[date | None] = mapped_column(Date)
    actual_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24))
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PrescriptionPickupChange(Base):
    __tablename__ = "prescription_pickup_changes"
    __table_args__ = (UniqueConstraint("batch_id", "revision", name="uq_pickup_change_revision"),)

    batch_id: Mapped[UUID] = mapped_column(ForeignKey("prescription_pickup_batches.id", ondelete="CASCADE"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class PrescriptionPickupTransfer(Base):
    __tablename__ = "prescription_pickup_transfers"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    batch_id: Mapped[UUID] = mapped_column(ForeignKey("prescription_pickup_batches.id", ondelete="CASCADE"), unique=True)
    draft_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PersonaAgentState(Base):
    __tablename__ = "persona_agent_states"
    __table_args__ = (ForeignKeyConstraint(["senior_id", "family_member_id"],
        ["senior_family_links.senior_id", "senior_family_links.family_member_id"], ondelete="CASCADE"),)

    senior_id: Mapped[int] = mapped_column(primary_key=True)
    family_member_id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(24))
    interaction: Mapped[dict[str, Any]] = mapped_column(JSONB)
    interaction_version: Mapped[int] = mapped_column()
    profile_version: Mapped[int] = mapped_column()
    profile_analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PersonaAgentDecision(Base):
    __tablename__ = "persona_agent_decisions"
    __table_args__ = (
        ForeignKeyConstraint(["senior_id", "family_member_id"],
                             ["persona_agent_states.senior_id", "persona_agent_states.family_member_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["message_id", "senior_id", "family_member_id"],
                             ["messages.id", "messages.senior_id", "messages.family_member_id"], ondelete="CASCADE"),
        UniqueConstraint("senior_id", "family_member_id", "message_id", name="uq_persona_agent_trigger"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    senior_id: Mapped[int] = mapped_column()
    family_member_id: Mapped[int] = mapped_column()
    message_id: Mapped[int] = mapped_column()
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24))
    revision: Mapped[int] = mapped_column()
    metadata_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    messages: Mapped[list[str] | None] = mapped_column(JSONB)
    digest: Mapped[str | None] = mapped_column(String(64))
    approved_digest: Mapped[str | None] = mapped_column(String(64))
    approved_revision: Mapped[int | None] = mapped_column()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approver_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))


class PersonaAgentSegment(Base):
    __tablename__ = "persona_agent_segments"
    __table_args__ = (UniqueConstraint("decision_id","position",name="uq_persona_agent_segment"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    decision_id: Mapped[UUID] = mapped_column(ForeignKey("persona_agent_decisions.id",ondelete="CASCADE"))
    position: Mapped[int] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_id: Mapped[UUID | None] = mapped_column(Uuid)
    provider_receipt: Mapped[str | None] = mapped_column(String(128), unique=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PersonaAgentFeedback(Base):
    __tablename__ = "persona_agent_feedback"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    decision_id: Mapped[UUID] = mapped_column(ForeignKey("persona_agent_decisions.id",ondelete="CASCADE"),unique=True)
    actor_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id",ondelete="SET NULL"))
    outcome: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

# ---------------------------------------------------------------------------------------------------------------
# Device health data (Apple 健康 via an iPhone Shortcut today; a native HealthKit app or Android Health Connect later).
# The spec's "user_id" is senior_id here, as everywhere else in VoCare. Pairing tokens and sync credentials are
# stored only as SHA-256 hashes; measurements are deduplicated by a per-senior key.
# ---------------------------------------------------------------------------------------------------------------
HEALTH_PROVIDERS = ("apple_health",)
HEALTH_METRIC_TYPES = (
    "steps", "heart_rate", "sleep_analysis", "systolic_blood_pressure", "diastolic_blood_pressure",
    # Reserved for later phases; accepted by the schema, not yet read by the Shortcut guide.
    "body_mass", "oxygen_saturation", "resting_heart_rate", "walking_running_distance", "active_energy",
)


class HealthConnection(Base):
    __tablename__ = "health_connections"
    __table_args__ = (
        CheckConstraint("provider IN ('apple_health')", name="ck_health_connections_provider"),
        CheckConstraint("connection_status IN ('active', 'revoked')", name="ck_health_connections_status"),
        Index("idx_health_connections_senior", "senior_id", "provider"),
        Index(
            "uq_health_connections_active", "senior_id", "provider", unique=True,
            postgresql_where=text("connection_status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    device_name: Mapped[str] = mapped_column(String(80), nullable=False)
    connection_status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    # What the senior agreed to on the iPhone: metric types, and whether VoCare's companion may use a summary.
    scopes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # Types the Shortcut reported it could not read on the last sync (no permission or unsupported).
    unavailable_metrics: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    confirmed_by_account_id: Mapped[int | None] = mapped_column(ForeignKey("user_accounts.id", ondelete="SET NULL"))
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HealthDeviceCredential(Base):
    __tablename__ = "health_device_credentials"
    __table_args__ = (Index("uq_health_device_credentials_hash", "token_hash", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(ForeignKey("health_connections.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HealthPairingToken(Base):
    __tablename__ = "health_pairing_tokens"
    __table_args__ = (
        CheckConstraint("provider IN ('apple_health')", name="ck_health_pairing_provider"),
        Index("uq_health_pairing_tokens_hash", "token_hash", unique=True),
        Index("idx_health_pairing_tokens_senior", "senior_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_account_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connection_id: Mapped[int | None] = mapped_column(ForeignKey("health_connections.id", ondelete="SET NULL"))
    # The short code a person types or the QR hands to the VoCare Health Sync Shortcut (hash only).
    code_hash: Mapped[str | None] = mapped_column(String(64))
    # What the pairing shares, decided where the code was made (all five types unless narrowed).
    scopes: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


Index("uq_health_pairing_tokens_code", HealthPairingToken.code_hash, unique=True, postgresql_where=text("code_hash IS NOT NULL"))


class HealthMeasurement(Base):
    __tablename__ = "health_measurements"
    __table_args__ = (
        CheckConstraint(
            "metric_type IN (" + ", ".join(f"'{name}'" for name in HEALTH_METRIC_TYPES) + ")",
            name="ck_health_measurements_metric",
        ),
        CheckConstraint("measured_end_at IS NULL OR measured_end_at >= measured_at", name="ck_health_measurements_interval"),
        UniqueConstraint("senior_id", "dedupe_key", name="uq_health_measurements_dedupe"),
        Index("idx_health_measurements_senior_metric_time", "senior_id", "metric_type", "measured_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    senior_id: Mapped[int] = mapped_column(ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False)
    connection_id: Mapped[int | None] = mapped_column(ForeignKey("health_connections.id", ondelete="SET NULL"))
    metric_type: Mapped[str] = mapped_column(String(40), nullable=False)
    value: Mapped[float] = mapped_column(Numeric(12, 3), nullable=False)
    unit: Mapped[str] = mapped_column(String(20), nullable=False)
    # Sleep stage for sleep_analysis samples (asleep, core, deep, rem, awake, in_bed); otherwise null.
    category: Mapped[str | None] = mapped_column(String(20))
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    measured_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    device: Mapped[str | None] = mapped_column(String(120))
    external_sample_id: Mapped[str | None] = mapped_column(String(128))
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class HealthSyncLog(Base):
    __tablename__ = "health_sync_logs"
    __table_args__ = (
        CheckConstraint("sync_status IN ('success', 'partial', 'failed')", name="ck_health_sync_logs_status"),
        Index("idx_health_sync_logs_connection", "connection_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connection_id: Mapped[int] = mapped_column(ForeignKey("health_connections.id", ondelete="CASCADE"), nullable=False)
    sync_status: Mapped[str] = mapped_column(String(20), nullable=False)
    received_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    imported_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Reasons only (field and rule); never sample values.
    error_message: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
