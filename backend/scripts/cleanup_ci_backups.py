"""Only remove known artifacts below the fixed CI temporary subdirectory."""
import os
from pathlib import Path
import re

parent = Path(os.environ["RUNNER_TEMP"])
if not parent.is_absolute() or "$" in str(parent) or "~" in str(parent): raise SystemExit(1)
if parent.resolve() in {Path("/"), Path.home().resolve(), Path(__file__).resolve().parents[2]}: raise SystemExit(1)
root = parent.resolve() / "vocare-ci-backups"
if root.is_symlink() or not root.is_dir(): raise SystemExit(0)
pattern = re.compile(r"^\.?vocare-\d{8}T\d{12}Z-[0-9a-f]{8}\.(dump|manifest\.json)(\.partial)?$")
for directory in root.glob("vocare-operations-*"):
    if directory.is_symlink() or not directory.is_dir(): continue
    for path in directory.iterdir():
        if path.is_file() and not path.is_symlink() and pattern.fullmatch(path.name): path.unlink()
    if not any(directory.iterdir()): directory.rmdir()
if not any(root.iterdir()): root.rmdir()
