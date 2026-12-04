from __future__ import annotations

import httpx

from app.chat_safety import EMERGENCY_SIGNALS
from app.config import settings
from app.medication_ai import MedicationAIError, _extract_output_text
from app.schemas import AssistantResponse


class AssistantAIError(RuntimeError):
    pass


async def respond_to_senior(message: str) -> AssistantResponse:
    message = message.strip()
    if not message:
        raise ValueError("請先說出或輸入想說的話")
    if not settings.openai_api_key:
        raise AssistantAIError("尚未設定 OPENAI_API_KEY，無法使用 AI 對話")

    request_body = {
        "model": settings.openai_chat_model,
        "store": False,
        "instructions": (
            "你是 VoCare，一位與台灣長者對話的溫暖陪伴助理。"
            "請用繁體中文、自然且尊重的口語回應，原則上不超過 120 個中文字。"
            "不診斷疾病、不調整藥物或劑量、不假裝已完成電話或求助操作。"
            f"若內容包含{EMERGENCY_SIGNALS}等緊急訊號，"
            "要直接請對方撥打 119 或請身邊的人立即幫忙。"
        ),
        "input": [
            {
                "role": "user",
                "content": [{"type": "input_text", "text": message}],
            }
        ],
        "max_output_tokens": 300,
    }

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                f"{settings.openai_base_url}/responses",
                headers={
                    "Authorization": f"Bearer {settings.openai_api_key}",
                    "Content-Type": "application/json",
                },
                json=request_body,
            )
    except httpx.HTTPError as exc:
        raise AssistantAIError("目前無法連接 AI 對話服務，請稍後再試") from exc

    if response.status_code >= 400:
        if response.status_code == 401:
            raise AssistantAIError("OPENAI_API_KEY 無效，請檢查後再啟動")
        raise AssistantAIError("AI 對話服務暫時無法使用")

    try:
        reply = _extract_output_text(response.json()).strip()
    except (MedicationAIError, ValueError, TypeError) as exc:
        raise AssistantAIError("AI 沒有回傳可讀取的回應") from exc
    if not reply:
        raise AssistantAIError("AI 沒有回傳可讀取的回應")
    return AssistantResponse(reply=reply[:800])
