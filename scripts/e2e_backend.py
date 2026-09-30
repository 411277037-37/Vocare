"""Isolated E2E launcher: mock only the external medication AI response transport."""
import argparse
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

if os.environ.get("APP_ENV") != "test" or not re.fullmatch(r"vocare_e2e_[a-f0-9]+_test", os.environ.get("VOCARE_E2E_DATABASE", "")):
    raise SystemExit("Only the isolated E2E runner may use this launcher")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import httpx
import uvicorn
from app import medication_ai

# All values are synthetic; this process cannot reach external services.
medication_ai.settings = replace(medication_ai.settings, openai_api_key="e2e-placeholder")
original_post = httpx.AsyncClient.post


async def synthetic_provider(self, url, **kwargs):
    if url == f"{medication_ai.settings.openai_base_url}/responses":
        result = {
            "usable": True, "patient_name": None, "requires_confirmation": True,
            "warnings": ["合成測試：請確認時間"],
            "medications": [{"name": "Synthetic scan", "dosage": "Synthetic dose", "instruction": None,
                             "schedule_text": None, "reminder_times": [], "confidence": 0.5}],
        }
        return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(result)}]}]})
    return await original_post(self, url, **kwargs)


httpx.AsyncClient.post = synthetic_provider
parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
args = parser.parse_args()
uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, access_log=False)
