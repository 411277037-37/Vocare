"""Load the one local LLM secret without adding a dotenv dependency."""

from __future__ import annotations

import os
from pathlib import Path

from .groq_provider import API_KEY_ENV

PROJECT_ENV = Path(__file__).resolve().parents[2] / ".env"


def load_groq_env(path: Path = PROJECT_ENV) -> bool:
    """Load GROQ_API_KEY from an ignored .env without overwriting the shell."""
    if os.environ.get(API_KEY_ENV, "").strip():
        return True
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return False

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != API_KEY_ENV:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if value:
            os.environ[API_KEY_ENV] = value
            return True
    return False
