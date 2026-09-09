from __future__ import annotations

import base64
import binascii
import json
import re

import httpx

from app.config import settings
from app.schemas import MedicationScanResult


IMAGE_DATA_URL = re.compile(
    r"^data:image/(?P<kind>jpeg|jpg|png|webp);base64,(?P<data>[A-Za-z0-9+/=\r\n]+)$",
    re.IGNORECASE,
)


class MedicationAIError(RuntimeError):
    pass


def validate_image_data_url(image_data_url: str) -> str:
    match = IMAGE_DATA_URL.fullmatch(image_data_url.strip())
    if not match:
        raise ValueError("只支援 JPEG、PNG 或 WebP 藥袋照片")
    try:
        raw = base64.b64decode(match.group("data"), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("照片資料格式不正確") from exc
    if not raw:
        raise ValueError("照片內容是空的")
    if len(raw) > settings.medication_scan_max_image_bytes:
        raise ValueError("照片太大，請重新拍攝或縮小後再試")
    kind = match.group("kind").lower()
    signatures_match = (
        (kind in {"jpeg", "jpg"} and raw.startswith(b"\xff\xd8\xff"))
        or (kind == "png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
        or (kind == "webp" and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
    )
    if not signatures_match:
        raise ValueError("照片內容與檔案格式不符")
    return image_data_url.strip()


def _response_schema() -> dict:
    nullable_string = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "usable": {"type": "boolean"},
            "patient_name": nullable_string,
            "medications": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "name": {"type": "string"},
                        "dosage": {"type": "string"},
                        "instruction": nullable_string,
                        "schedule_text": nullable_string,
                        "reminder_times": {
                            "type": "array",
                            "items": {"type": "string", "pattern": "^[0-2][0-9]:[0-5][0-9]$"},
                        },
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    },
                    "required": [
                        "name",
                        "dosage",
                        "instruction",
                        "schedule_text",
                        "reminder_times",
                        "confidence",
                    ],
                },
            },
            "warnings": {"type": "array", "items": {"type": "string"}},
            "requires_confirmation": {"type": "boolean", "const": True},
        },
        "required": [
            "usable",
            "patient_name",
            "medications",
            "warnings",
            "requires_confirmation",
        ],
    }


def _extract_output_text(payload: dict) -> str:
    for item in payload.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") == "output_text" and content.get("text"):
                return content["text"]
    raise MedicationAIError("AI 沒有回傳可讀取的辨識結果")


async def analyze_medication_image(image_data_url: str) -> MedicationScanResult:
    if not settings.openai_api_key:
        raise MedicationAIError("尚未設定 OPENAI_API_KEY，無法使用藥袋辨識")

    image_data_url = validate_image_data_url(image_data_url)
    request_body = {
        "model": settings.openai_vision_model,
        "store": False,
        "instructions": (
            "你是台灣長者照護系統的藥袋資料擷取器。只能擷取照片中清楚可見的文字，"
            "不可推測疾病、補服方式或自行調整劑量。若不是清楚的藥袋、處方標籤或藥品包裝，"
            "usable 必須為 false。看不清楚的欄位要留空並在 warnings 說明。"
            "reminder_times 只有在照片明確提供可換算的時間時才填 HH:MM；"
            "若只寫飯前、飯後或一天數次但沒有固定時間，保持空陣列並保留 schedule_text。"
        ),
        "input": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": "辨識這張藥袋照片，整理所有可確認的用藥資訊。",
                    },
                    {"type": "input_image", "image_url": image_data_url, "detail": "high"},
                ],
            }
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "vocare_medication_scan",
                "strict": True,
                "schema": _response_schema(),
            }
        },
        "max_output_tokens": 1800,
    }

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                f"{settings.openai_base_url}/responses",
                headers={
                    "Authorization": f"Bearer {settings.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json=request_body,
            )
    except httpx.HTTPError as exc:
        raise MedicationAIError("目前無法連接 AI 辨識服務，請稍後再試") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.json().get("error", {}).get("message", "")
        except (ValueError, AttributeError):
            pass
        if response.status_code == 401:
            raise MedicationAIError("OPENAI_API_KEY 無效，請檢查後再啟動")
        raise MedicationAIError(detail or "AI 辨識服務暫時無法使用")

    try:
        parsed = json.loads(_extract_output_text(response.json()))
        return MedicationScanResult.model_validate(parsed)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise MedicationAIError("AI 回傳格式不完整，請重新拍攝後再試") from exc
