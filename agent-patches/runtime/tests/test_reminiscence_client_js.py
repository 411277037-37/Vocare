"""Include real frontend state regressions in the normal local pytest suite."""

from pathlib import Path
import shutil
import subprocess

import pytest

from tests.old_web import needs_old_web


@needs_old_web
@pytest.mark.parametrize("script", ["reminiscence_client.mjs", "reminiscence_client_recovery.mjs"])
def test_reminiscence_client_state(script):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for frontend state checks")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([node, str(root / "tests" / script)], cwd=root, capture_output=True,
                            text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
