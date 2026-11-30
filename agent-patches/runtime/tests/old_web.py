"""Tests of the page files in app/reminiscence/web are skipped while that directory is away.

The directory was removed on 2026-11-16 at the user's request (the web page is now the separate
VoCare-integration project); a checked copy is in outputs/removed_vocare_web_20261116_5za50y33 with the
command that puts it back. Its server-side code and the tests of that code are unchanged and still run.
"""

from pathlib import Path

import pytest

WEB_DIR = Path(__file__).resolve().parents[1] / "app/reminiscence/web"
REMOVED = "app/reminiscence/web 已於 2026-11-16 移除（備份：outputs/removed_vocare_web_20261116_5za50y33）"
needs_old_web = pytest.mark.skipif(not WEB_DIR.is_dir(), reason=REMOVED)
