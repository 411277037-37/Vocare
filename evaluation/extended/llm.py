"""Bounded JSON calls to Groq for building and judging second-stage data (PROTOCOL.md §0).

Keys are read from the voice project's .env (only GROQ_API_KEY / GEMINI_API_KEY), never printed or written.
Every call is appended to a JSONL log with model, status, tokens and duration; a hard call cap stops the run.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

ENV_FILE = Path(os.environ.get("VOCARE_ENV_FILE", Path(__file__).resolve().parents[3] / ".env"))  # the voice project


def load_keys() -> None:
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text().splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key in {"GROQ_API_KEY", "GEMINI_API_KEY"} and not os.environ.get(key):
            os.environ[key] = value.strip().strip('"').strip("'")


class CapReached(RuntimeError):
    pass


class JsonLLM:
    def __init__(self, model: str, system: str, *, log: Path, cap: int, temperature: float = 0.0,
                 max_tokens: int = 4000, effort: str = "medium", valid=lambda o: True):
        load_keys()
        from groq import Groq
        self.client, self.model, self.system = Groq(), model, system
        self.log, self.cap, self.temperature, self.max_tokens = log, cap, temperature, max_tokens
        self.effort, self.valid = effort, valid
        self.calls = 0
        self.tokens = {"prompt": 0, "completion": 0}
        self._lock = threading.Lock()
        log.parent.mkdir(parents=True, exist_ok=True)

    def _options(self) -> dict:
        if self.model.startswith("openai/"):
            return {"reasoning_effort": self.effort, "reasoning_format": "hidden"}
        if self.model.startswith("qwen/"):
            return {"reasoning_effort": "none"}
        return {}

    def __call__(self, user: str, *, tag: str = "") -> dict:
        for attempt in range(5):
            with self._lock:
                if self.calls >= self.cap:
                    raise CapReached(f"{self.model}: call cap {self.cap} reached")
                self.calls += 1
            started = time.perf_counter()
            record = {"model": self.model, "tag": tag, "attempt": attempt, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            try:
                r = self.client.chat.completions.create(
                    model=self.model, temperature=self.temperature, max_completion_tokens=self.max_tokens,
                    response_format={"type": "json_object"}, **self._options(),
                    messages=[{"role": "system", "content": self.system}, {"role": "user", "content": user}])
                usage = r.usage
                record.update(status="ok", prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens)
                with self._lock:
                    self.tokens["prompt"] += usage.prompt_tokens or 0
                    self.tokens["completion"] += usage.completion_tokens or 0
                out = json.loads(r.choices[0].message.content)
                ok = self.valid(out)
                record["valid"] = ok
                if ok:
                    return out
            except Exception as exc:  # noqa: BLE001 - recorded; bounded retries
                record.update(status="error", error=f"{type(exc).__name__}: {exc}"[:300],
                              http_status=getattr(exc, "status_code", None))
                if getattr(exc, "status_code", None) == 429:
                    time.sleep(10)
                else:
                    time.sleep(2)
            finally:
                record["ms"] = round((time.perf_counter() - started) * 1000, 1)
                with self._lock, self.log.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return {"error": "no valid JSON after 5 attempts"}
