"""Inspect a deterministic Health Trend Summary without invoking the Agent LLM."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from .provider import HealthTrendProvider
from .storage import DEFAULT_HEALTH_DB, HealthObservationStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", help="health-state question to analyze")
    parser.add_argument("--db", type=Path, default=DEFAULT_HEALTH_DB)
    parser.add_argument(
        "--now",
        type=datetime.fromisoformat,
        help="timezone-aware ISO datetime used for reproducible testing",
    )
    return parser


async def _run(args: argparse.Namespace) -> int:
    if args.now is not None and args.now.utcoffset() is None:
        raise ValueError("--now must include a timezone offset")
    now_provider = (lambda: args.now) if args.now is not None else None
    provider = HealthTrendProvider(
        HealthObservationStore(args.db),
        now_provider=now_provider,
    )
    report = await provider.analyze(args.question)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    return asyncio.run(_run(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
