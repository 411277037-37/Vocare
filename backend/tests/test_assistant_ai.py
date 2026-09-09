from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import patch

from app.assistant_ai import AssistantAIError, respond_to_senior
from app.config import settings


class AssistantAIValidationTest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_message_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "請先說出"):
            await respond_to_senior("   ")

    async def test_missing_api_key_is_reported(self) -> None:
        no_key = replace(settings, openai_api_key="")
        with patch("app.assistant_ai.settings", no_key):
            with self.assertRaisesRegex(AssistantAIError, "OPENAI_API_KEY"):
                await respond_to_senior("今天想聊聊天")


if __name__ == "__main__":
    unittest.main()
