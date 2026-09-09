from __future__ import annotations

import base64
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from app.config import settings
from app.medication_ai import (
    MedicationAIError,
    _extract_output_text,
    _response_schema,
    validate_image_data_url,
)


class MedicationAIValidationTest(unittest.TestCase):
    def test_accepts_supported_image_signature(self) -> None:
        raw = b"\x89PNG\r\n\x1a\n" + b"image-bytes"
        value = "data:image/png;base64," + base64.b64encode(raw).decode()
        self.assertEqual(validate_image_data_url(value), value)

    def test_rejects_mime_content_mismatch(self) -> None:
        raw = b"not-a-real-png"
        value = "data:image/png;base64," + base64.b64encode(raw).decode()
        with self.assertRaisesRegex(ValueError, "檔案格式不符"):
            validate_image_data_url(value)

    def test_rejects_oversized_image(self) -> None:
        raw = b"\xff\xd8\xff" + b"x" * 20
        value = "data:image/jpeg;base64," + base64.b64encode(raw).decode()
        limited_settings = replace(settings, medication_scan_max_image_bytes=8)
        with patch("app.medication_ai.settings", limited_settings):
            with self.assertRaisesRegex(ValueError, "照片太大"):
                validate_image_data_url(value)

    def test_structured_schema_requires_confirmation(self) -> None:
        schema = _response_schema()
        self.assertEqual(schema["properties"]["requires_confirmation"], {"type": "boolean", "const": True})

    def test_extracts_responses_api_output_text(self) -> None:
        expected = {"usable": False}
        payload = {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(expected)}],
                }
            ]
        }
        self.assertEqual(json.loads(_extract_output_text(payload)), expected)

    def test_missing_output_text_is_an_error(self) -> None:
        with self.assertRaises(MedicationAIError):
            _extract_output_text({"output": []})


if __name__ == "__main__":
    unittest.main()
