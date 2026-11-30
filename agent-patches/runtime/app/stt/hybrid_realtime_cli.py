"""Silero VAD + FunASR streaming partials + MLX Whisper final transcription."""

from __future__ import annotations

import asyncio

from .funasr_realtime_cli import (
    _validate_args,
    build_parser as build_funasr_parser,
    run,
)


def build_parser():
    parser = build_funasr_parser()
    parser.description = __doc__
    parser.set_defaults(final_whisper=True, confirmation_mode="background")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    _validate_args(parser, args)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
