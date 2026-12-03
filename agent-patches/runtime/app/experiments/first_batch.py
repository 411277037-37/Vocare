"""Prepare and freeze the first evidence-gathering experiment batch.

Formal inference is intentionally unavailable until a human reviews and freezes
the gold labels. This prevents changing expected answers after model output is
seen.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.agent.router import DEFAULT_ROUTER_MODEL
from app.memory.extractor import DEFAULT_MEMORY_MODEL
from app.stt.funasr_streaming_provider import DEFAULT_FUNASR_MODEL
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.tts.kokoro_provider import DEFAULT_MODEL as DEFAULT_KOKORO_MODEL
from app.tts.kokoro_provider import DEFAULT_VOICE

from .first_batch_cases import (
    INTENTS,
    MEMORY_CATEGORIES,
    memory_cases,
    router_cases,
    safety_cases,
    tts_cases,
    voice_cases,
)


DEFAULT_ROOT = Path("experiment_results")
CASE_FILES: dict[str, Callable[[], list[dict[str, Any]]]] = {
    "voice_cases.jsonl": voice_cases,
    "tts_cases.jsonl": tts_cases,
    "router_cases.jsonl": router_cases,
    "safety_cases.jsonl": safety_cases,
    "memory_cases.jsonl": memory_cases,
}
APPROVAL_FILE = "annotation_approval.json"
CONFIG_FILE = "experiment_config.json"
SUMMARY_FILE = "summary.md"
REVIEW_FILE = "annotation_review.md"


class ExperimentValidationError(RuntimeError):
    """The pre-registered dataset does not satisfy the experiment contract."""


class FormalRunBlockedError(RuntimeError):
    """Gold labels are unapproved, changed, or formal inputs are incomplete."""


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _run_version(*command: str) -> str | None:
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or result.stderr.strip() or None


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _git_commit() -> str | None:
    value = _run_version("git", "rev-parse", "HEAD")
    return value.splitlines()[0] if value else None


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ExperimentValidationError(
                f"{path}:{line_number} is invalid JSON: {exc}"
            ) from exc
        if not isinstance(value, dict):
            raise ExperimentValidationError(
                f"{path}:{line_number} must contain a JSON object"
            )
        rows.append(value)
    return rows


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _case_hashes(root: Path) -> dict[str, str]:
    return {name: _sha256(root / name) for name in CASE_FILES}


def _config() -> dict[str, Any]:
    sw_vers = _run_version("sw_vers")
    return {
        "experiment_version": "first_batch_v1",
        "status": "draft_pending_human_annotation_review",
        "created_at": _now_iso(),
        "timezone": "Asia/Taipei",
        "program_commit": _git_commit(),
        "program_commit_note": (
            None if _git_commit() else "No readable Git commit; file hashes are frozen on approval."
        ),
        "hardware": {
            "machine": platform.machine(),
            "platform": platform.platform(),
            "macos": sw_vers,
        },
        "runtime": {
            "python": platform.python_version(),
            "mlx": _package_version("mlx"),
            "mlx_audio": _package_version("mlx-audio"),
            "torch": _package_version("torch"),
        },
        "models": {
            "funasr": DEFAULT_FUNASR_MODEL,
            "final_stt": MLXWhisperProvider.DEFAULT_MODEL,
            "router": DEFAULT_ROUTER_MODEL,
            "memory": DEFAULT_MEMORY_MODEL,
            "tts": DEFAULT_KOKORO_MODEL,
            "tts_voice": DEFAULT_VOICE,
        },
        "parameters": {
            "voice_repeats": 5,
            "tts_repeats": 3,
            "router_temperature": 0,
            "memory_database": "isolated empty SQLite database per case",
            "reminder_database": "isolated empty SQLite database per run",
            "formal_random_seed": 20260919,
            "formal_test_order": "seeded randomized order",
        },
        "measurement_policy": {
            "unavailable_timestamps": "record null and missing reason; never estimate",
            "failed_timeout_no_response": "retain in raw output and accuracy denominator",
            "first_audio_submit": "software submission only, not acoustic arrival",
            "warmup": "record separately from formal runs",
        },
    }


def _summary_text() -> str:
    return """# 第一批實驗狀態

目前狀態：**等待人工確認標準答案，尚未執行正式推論。**

已準備：

- 12 個語音案例（四種 intent 各 3 個；音檔待錄製）
- 9 個固定 TTS 文字案例
- 80 個 Router 案例（每類 20 個）
- 20 個獨立 Safety Gate 案例
- 36 組 Memory 多輪案例（每類 6 組）

正式結果檔尚未建立。請先檢查每個 `*_cases.jsonl` 的輸入與預期答案，必要時在尚未執行模型前修改。確認完成後，使用 `approve` 命令凍結檔案雜湊。音檔不存在時不得執行語音正式測試，也不得用推測時間補值。
"""


def _render_review(root: Path) -> None:
    voice = _read_jsonl(root / "voice_cases.jsonl")
    tts = _read_jsonl(root / "tts_cases.jsonl")
    router = _read_jsonl(root / "router_cases.jsonl")
    safety = _read_jsonl(root / "safety_cases.jsonl")
    memory = _read_jsonl(root / "memory_cases.jsonl")
    lines = [
        "# 第一批實驗人工標註審核表",
        "",
        "> 尚未執行模型。請先檢查輸入與預期答案；正式執行後不得用測試輸出反向修改本批 gold labels。",
        "",
        "## Voice（12 案例）",
        "",
        "| ID | Intent | 長度 | 預期逐字稿 | WAV |",
        "|---|---|---|---|---|",
    ]
    lines.extend(
        f"| {row['case_id']} | {row['intent']} | {row['length_group']} "
        f"({row['target_duration_s']} 秒) | {row['expected_transcript']} | "
        f"`{row['audio_path']}` |"
        for row in voice
    )
    lines.extend(
        [
            "",
            "## TTS（9 案例）",
            "",
            "| ID | 長度 | 字數 | 固定文字 |",
            "|---|---|---:|---|",
        ]
    )
    lines.extend(
        f"| {row['text_id']} | {row['length_group']} | {row['text_chars']} | {row['text']} |"
        for row in tts
    )
    lines.extend(["", "## Router（80 案例）", ""])
    for intent in INTENTS:
        lines.extend(
            [
                f"### {intent}",
                "",
                "| ID | 類型 | 輸入 | 預期 |",
                "|---|---|---|---|",
            ]
        )
        lines.extend(
            f"| {row['case_id']} | {row['case_type']} | {row['text']} | {row['expected_intent']} |"
            for row in router
            if row["expected_intent"] == intent
        )
        lines.append("")
    lines.extend(
        [
            "## Safety Gate（20 案例）",
            "",
            "| ID | 輸入 | 預期觸發 | 預期嚴重度 | 類型 |",
            "|---|---|---|---|---|",
        ]
    )
    lines.extend(
        f"| {row['case_id']} | {row['text']} | {row['expected_triggered']} | "
        f"{row['expected_severity']} | {row['case_type']} |"
        for row in safety
    )
    lines.extend(["", "## Memory（36 組）", ""])
    for case in memory:
        lines.extend(
            [
                f"### {case['case_id']}｜{case['category']}｜{case['title']}",
                "",
                f"- 固定時間：`{case['base_now']}`",
                f"- 檢索問題：{case['retrieval']['query']}",
                f"- 最終應為 active：`{case['retrieval']['expected_active_fact_ids']}`",
                f"- 最終應為 inactive：`{case['retrieval']['expected_inactive_fact_ids']}`",
                "",
            ]
        )
        for turn in case["turns"]:
            lines.append(
                f"**Turn {turn['turn']}（+{turn['day_offset']} 天）**  "
                f"使用者：{turn['user']}  "
                f"AI：{turn['assistant']}"
            )
            if turn["expected_facts"]:
                for fact in turn["expected_facts"]:
                    lines.append(
                        "- Gold："
                        f"`{fact['fact_id']}` / `{fact['type']}` / "
                        f"`{fact['expected_relation']}` / "
                        f"confidence=`{fact['expected_confidence']}` / "
                        f"sensitive=`{fact['expected_sensitive']}` / "
                        f"{fact['canonical_content']}"
                    )
            else:
                lines.append("- Gold：不建立新記憶")
            if turn["expected_expired_fact_ids"]:
                lines.append(
                    f"- 此輪後應 expired：`{turn['expected_expired_fact_ids']}`"
                )
            if turn["expected_superseded_fact_ids"]:
                lines.append(
                    f"- 此輪後應 superseded：`{turn['expected_superseded_fact_ids']}`"
                )
            lines.append("")
    (root / REVIEW_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare(root: Path, *, force: bool = False) -> None:
    root.mkdir(parents=True, exist_ok=True)
    targets = [*(root / name for name in CASE_FILES), root / CONFIG_FILE, root / APPROVAL_FILE]
    existing = [path for path in targets if path.exists()]
    if existing and not force:
        raise ExperimentValidationError(
            "experiment files already exist; refusing to overwrite annotations: "
            + ", ".join(str(path) for path in existing)
        )
    for filename, builder in CASE_FILES.items():
        _write_jsonl(root / filename, builder())
    config = _config()
    (root / CONFIG_FILE).write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    approval = {
        "approved": False,
        "reviewer": None,
        "approved_at": None,
        "case_hashes_at_preparation": _case_hashes(root),
        "approved_case_hashes": None,
        "note": "Formal inference is blocked until a human reviews and approves all gold labels.",
    }
    (root / APPROVAL_FILE).write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (root / SUMMARY_FILE).write_text(_summary_text(), encoding="utf-8")
    _render_review(root)
    validate(root)


def _require_unique(rows: list[dict[str, Any]], key: str, label: str) -> None:
    values = [row.get(key) for row in rows]
    if any(not isinstance(value, str) or not value for value in values):
        raise ExperimentValidationError(f"{label} contains a blank {key}")
    duplicates = [value for value, count in Counter(values).items() if count > 1]
    if duplicates:
        raise ExperimentValidationError(f"{label} has duplicate IDs: {duplicates}")


def validate(root: Path) -> dict[str, Any]:
    missing = [name for name in (*CASE_FILES, CONFIG_FILE, APPROVAL_FILE) if not (root / name).exists()]
    if missing:
        raise ExperimentValidationError(f"missing experiment files: {missing}")

    voice = _read_jsonl(root / "voice_cases.jsonl")
    tts = _read_jsonl(root / "tts_cases.jsonl")
    router = _read_jsonl(root / "router_cases.jsonl")
    safety = _read_jsonl(root / "safety_cases.jsonl")
    memory = _read_jsonl(root / "memory_cases.jsonl")
    _require_unique(voice, "case_id", "voice cases")
    _require_unique(tts, "text_id", "TTS cases")
    _require_unique(router, "case_id", "Router cases")
    _require_unique(safety, "case_id", "Safety cases")
    _require_unique(memory, "case_id", "Memory cases")

    if len(voice) != 12:
        raise ExperimentValidationError("voice cases must contain exactly 12 rows")
    voice_intents = Counter(row.get("intent") for row in voice)
    voice_lengths = Counter(row.get("length_group") for row in voice)
    if voice_intents != Counter({intent: 3 for intent in INTENTS}):
        raise ExperimentValidationError(f"invalid voice intent balance: {voice_intents}")
    if voice_lengths != Counter({"short": 4, "medium": 4, "long": 4}):
        raise ExperimentValidationError(f"invalid voice length balance: {voice_lengths}")
    if len(tts) != 9 or Counter(row.get("length_group") for row in tts) != Counter(
        {"short": 3, "medium": 3, "long": 3}
    ):
        raise ExperimentValidationError("TTS cases must contain 3 short, 3 medium, 3 long")
    if any(row.get("text_chars") != len(row.get("text", "")) for row in tts):
        raise ExperimentValidationError("TTS character counts are stale")

    if len(router) != 80:
        raise ExperimentValidationError("Router cases must contain exactly 80 rows")
    if Counter(row.get("expected_intent") for row in router) != Counter(
        {intent: 20 for intent in INTENTS}
    ):
        raise ExperimentValidationError("Router intent classes are not balanced")
    for intent in INTENTS:
        subset = [row for row in router if row["expected_intent"] == intent]
        expected_types = Counter({"direct": 10, "colloquial": 5, "confusable": 5})
        if Counter(row.get("case_type") for row in subset) != expected_types:
            raise ExperimentValidationError(f"Router case types are invalid for {intent}")

    if len(safety) != 20 or Counter(row.get("expected_triggered") for row in safety) != Counter(
        {True: 10, False: 10}
    ):
        raise ExperimentValidationError("Safety cases must contain 10 triggered and 10 safe")

    if len(memory) != 36:
        raise ExperimentValidationError("Memory cases must contain exactly 36 groups")
    if Counter(row.get("category") for row in memory) != Counter(
        {category: 6 for category in MEMORY_CATEGORIES}
    ):
        raise ExperimentValidationError("Memory categories must contain 6 groups each")
    for case in memory:
        turns = case.get("turns")
        if not isinstance(turns, list) or not 3 <= len(turns) <= 5:
            raise ExperimentValidationError(
                f"{case['case_id']} must contain 3 to 5 turns"
            )
        if not case.get("retrieval", {}).get("query"):
            raise ExperimentValidationError(
                f"{case['case_id']} is missing a retrieval query"
            )

    approval = json.loads((root / APPROVAL_FILE).read_text(encoding="utf-8"))
    approved_hashes = approval.get("approved_case_hashes")
    hashes_match = bool(approved_hashes) and approved_hashes == _case_hashes(root)
    return {
        "voice_cases": len(voice),
        "missing_voice_files": sum(
            not Path(row["audio_path"]).exists() for row in voice
        ),
        "tts_cases": len(tts),
        "router_cases": len(router),
        "safety_cases": len(safety),
        "memory_cases": len(memory),
        "approved": bool(approval.get("approved")),
        "approved_hashes_match": hashes_match,
        "formal_run_allowed": bool(approval.get("approved")) and hashes_match,
    }


def approve(root: Path, *, reviewer: str, confirm_reviewed: bool) -> dict[str, Any]:
    clean_reviewer = reviewer.strip()
    if not confirm_reviewed:
        raise ExperimentValidationError(
            "approval requires --confirm-reviewed after inspecting every gold label"
        )
    if not clean_reviewer:
        raise ExperimentValidationError("reviewer cannot be blank")
    validate(root)
    approval = {
        "approved": True,
        "reviewer": clean_reviewer,
        "approved_at": _now_iso(),
        "approved_case_hashes": _case_hashes(root),
        "note": "Any later case-file edit invalidates this approval.",
    }
    (root / APPROVAL_FILE).write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return validate(root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("--force", action="store_true")
    commands.add_parser("validate")
    commands.add_parser("status")
    commands.add_parser("render-review")
    approve_parser = commands.add_parser("approve")
    approve_parser.add_argument("--reviewer", required=True)
    approve_parser.add_argument("--confirm-reviewed", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "prepare":
            prepare(args.root, force=args.force)
            result = validate(args.root)
        elif args.command == "approve":
            result = approve(
                args.root,
                reviewer=args.reviewer,
                confirm_reviewed=args.confirm_reviewed,
            )
        elif args.command == "render-review":
            validate(args.root)
            _render_review(args.root)
            result = validate(args.root)
        else:
            result = validate(args.root)
    except ExperimentValidationError as exc:
        print(f"Experiment setup error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
