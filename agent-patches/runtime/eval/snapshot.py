"""Record what code and data this verification ran against (no git repo exists).

Run from the project root:
    .venv-companion/bin/python -m eval.snapshot
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from datetime import datetime
from pathlib import Path

ROOTS = ("app", "evaluation", "eval", "tests", "native/macos_aec")
DATA = (
    "evaluation/data/router_cases.csv",
    "evaluation/data/rag_cases.json",
    "evaluation/data/memory_cases.json",
    "evaluation/data/memory_expiration_cases.json",
    "eval/data/safety_cases.json",
    "data/rag/index/health_education.sqlite3",
    "data/audio/eval/manifest.json",
)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sysctl(name: str) -> str:
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def main() -> int:
    files = sorted(
        p for root in ROOTS for p in Path(root).rglob("*")
        if p.is_file() and p.suffix in {".py", ".swift", ".json", ".csv"}
        and "__pycache__" not in p.parts and "results" not in p.parts
    )
    hashes = {str(p): sha(p) for p in files}
    tree = hashlib.sha256("".join(f"{k}:{v}\n" for k, v in hashes.items()).encode()).hexdigest()
    out = {
        "recorded_at": datetime.now().astimezone().isoformat(),
        "git": "not a git repository; source identified by SHA-256 below",
        "source_tree_sha256": tree,
        "file_count": len(hashes),
        "data_sha256": {d: sha(Path(d)) for d in DATA if Path(d).exists()},
        "machine": {
            "hw_model": sysctl("hw.model"),
            "chip": sysctl("machdep.cpu.brand_string"),
            "memory_bytes": sysctl("hw.memsize"),
            "macos": platform.mac_ver()[0],
            "python": platform.python_version(),
        },
        "files": hashes,
    }
    Path("eval/results").mkdir(parents=True, exist_ok=True)
    Path("eval/results/snapshot.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("source_tree_sha256", "file_count", "data_sha256", "machine")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
