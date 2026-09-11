from __future__ import annotations

import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator, model_validator
from app.schemas import ApiModel


def normalize_phone(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 30 or not re.fullmatch(r"[+0-9() -]+", value):
        raise ValueError("請輸入有效的電話號碼")
    number = re.sub(r"[() -]", "", value)
    if number.startswith("+8860"):
        number = "+886" + number[5:]
    if number.startswith("+886"):
        number = "0" + number[4:]
    if re.fullmatch(r"09[0-9]{8}|0[2-8][0-9]{7,8}", number):
        return "+886" + number[1:]
    if not number.startswith("0") and not number.startswith("+886") and re.fullmatch(r"\+[1-9][0-9]{7,14}", number) and len(set(number[1:])) > 1:
        return number
    raise ValueError("請輸入有效的台灣市話、手機或含國碼電話；119 請使用系統緊急選項")


class ContactCreate(ApiModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, from_attributes=True)
    family_account_id: int | None = Field(default=None, gt=0)
    name: str = Field(min_length=1, max_length=80)
    relationship: str = Field(min_length=1, max_length=30)
    phone: str = Field(min_length=1, max_length=30)
    initials: str = Field(default="", max_length=4)
    is_favorite: bool = False
    display_order: int = Field(default=0, strict=True, ge=0, le=10000)
    is_emergency_contact: bool = False

    @field_validator("phone")
    @classmethod
    def phone_valid(cls, value):
        return normalize_phone(value)

    @field_validator("name", "relationship")
    @classmethod
    def protected_name(cls, value):
        if "119" in value or value == "緊急服務":
            raise ValueError("119 為受保護的系統緊急選項")
        return value


class ContactUpdate(ContactCreate):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    relationship: str | None = Field(default=None, min_length=1, max_length=30)
    phone: str | None = Field(default=None, min_length=1, max_length=30)
    is_active: bool = True

    @model_validator(mode="before")
    @classmethod
    def nonempty(cls, value):
        if not value or any(v is None for k, v in value.items() if k != "family_account_id"):
            raise ValueError("請提供有效的修改欄位，不可使用空值")
        return value


class ContactOut(ContactCreate):
    id: int
    senior_id: int
    is_active: bool
    created_by_account_id: int
    created_at: datetime
    updated_at: datetime


class CallCreate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    contact_id: int | None = Field(default=None, gt=0)
    system_target: Literal["119"] | None = None
    source: Literal["button", "voice", "emergency"]
    idempotency_key: UUID
    emergency_confirmed: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def target(self):
        if (self.contact_id is None) == (self.system_target is None):
            raise ValueError("請指定一個通話對象")
        if self.system_target and (self.source != "emergency" or not self.emergency_confirmed):
            raise ValueError("119 Demo 必須再次確認緊急選項")
        return self


class CallUpdate(ApiModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["ringing", "connected", "ended", "cancelled", "failed"]
    failure_code: Literal["demo_failure", "interrupted"] | None = None

    @model_validator(mode="after")
    def failure(self):
        if (self.status == "failed") != (self.failure_code is not None):
            raise ValueError("失敗狀態必須提供失敗代碼，其他狀態不得提供")
        return self


class CallOut(ApiModel):
    id: int
    senior_id: int
    contact_id: int | None
    system_target: Literal["119"] | None
    initiated_by_account_id: int
    source: Literal["button", "voice", "emergency"]
    status: Literal["initiated", "ringing", "connected", "ended", "cancelled", "failed"]
    name_snapshot: str
    relationship_snapshot: str
    created_at: datetime
    ringing_at: datetime | None
    connected_at: datetime | None
    ended_at: datetime | None
    duration_seconds: int
    is_demo: bool
    failure_code: str | None
    provider_reference: str | None
