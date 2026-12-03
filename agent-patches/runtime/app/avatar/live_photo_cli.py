"""Launch the local single-photo realtime avatar UI.

The launcher deliberately reuses the isolated FasterLivePortrait-MLX runtime;
it does not import or modify the STT and TTS environments.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_ROOT = PROJECT_ROOT / "external" / "fasterliveportrait-mlx"
RUNTIME_PYTHON = RUNTIME_ROOT / ".venv" / "bin" / "python"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Start the local photo upload + realtime webcam avatar UI."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9870)
    parser.add_argument(
        "--profile",
        choices=("reference", "quality", "speed", "turbo", "ultra"),
        default="turbo",
        help="MLX runtime profile; use reference if a faster profile is unstable.",
    )
    parser.add_argument(
        "--online",
        action="store_true",
        help="Allow Hugging Face network access. Cached weights are used offline by default.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    webui = RUNTIME_ROOT / "webui.py"
    if not webui.is_file():
        raise SystemExit(f"FasterLivePortrait-MLX web UI not found: {webui}")
    if not RUNTIME_PYTHON.is_file():
        raise SystemExit(f"FasterLivePortrait-MLX environment not found: {RUNTIME_PYTHON}")

    environment = os.environ.copy()
    if not args.online:
        environment["HF_HUB_OFFLINE"] = "1"

    command = [
        str(RUNTIME_PYTHON),
        str(webui),
        "--mlx-profile",
        args.profile,
        "--host_ip",
        args.host,
        "--port",
        str(args.port),
    ]
    print(f"Photo avatar UI: http://{args.host}:{args.port}", flush=True)
    print(f"MLX profile: {args.profile}", flush=True)
    print("Upload a source photo, then select Driving Input → Webcam.", flush=True)
    os.chdir(RUNTIME_ROOT)
    os.execve(str(RUNTIME_PYTHON), command, environment)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
