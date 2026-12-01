"""Page titles use a subset of Adobe Source Han TW; a missing character would silently fall back."""

import hashlib
from pathlib import Path
import re

import pytest

TTFont = pytest.importorskip("fontTools.ttLib", reason="fontTools is a development-only package").TTFont

from tests.old_web import needs_old_web


WEB = Path(__file__).resolve().parents[1] / "app/reminiscence/web"
pytestmark = needs_old_web


def title_text() -> str:
    h1 = re.search(r"<h1>(.*?)</h1>", (WEB / "index.html").read_text(encoding="utf-8"), re.S).group(1)
    # updateClock() writes the greeting (早安／午安／晚安…) into the title at run time.
    greeting = next(line for line in (WEB / "app.js").read_text(encoding="utf-8").splitlines() if '$("greeting").textContent' in line)
    return re.sub(r"<[^>]+>", "", h1) + "".join(char for char in greeting if ord(char) >= 0x80)


def test_subset_fonts_cover_every_title_character():
    characters = {char for char in title_text() if not char.isspace()}
    assert {"家", "機", "憶", "早", "晚"} <= characters
    for weight in ("bold", "regular"):
        font = TTFont(WEB / "assets" / f"vocare-title-{weight}.woff")
        cmap = font.getBestCmap()
        missing = sorted(char for char in characters if ord(char) not in cmap)
        assert not missing, f"Re-run scripts/build_heading_font.py; missing {missing}"
        # The OFL reserves "Source" (思源) for Adobe; a subset must not carry it in its names.
        names = [record.toUnicode() for record in font["name"].names if record.nameID in (1, 3, 4, 6, 16, 17)]
        assert names and not any("Source" in name or "思源" in name for name in names)
        assert "Adobe" in font["name"].getDebugName(0)


def test_font_licences_travel_with_the_fonts():
    # Titles: 思源宋體 subset. Everything else: 思源黑體 variable font, unmodified.
    for name in ("SourceHanSerif-LICENSE.txt", "SourceHanSans-LICENSE.txt"):
        licence = (WEB / "assets" / name).read_text(encoding="utf-8")
        assert "SIL OPEN FONT LICENSE Version 1.1" in licence and "Reserved Font\nName 'Source'" in licence


def test_body_text_uses_the_unmodified_variable_font():
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert re.search(r'body \{[^}]*font-family:var\(--sans\)', css)
    assert '--sans:"Source Han Sans TW",' in css and "var(--serif)" not in css
    data = (WEB / "assets" / "SourceHanSansTW-VF.otf.woff2").read_bytes()
    # Git blob SHA of Variable/WOFF2/OTF/Subset/SourceHanSansTW-VF.otf.woff2 in
    # adobe-fonts/source-han-sans (release branch, 2.005R): the file is Adobe's, unmodified.
    assert hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == "cbef8e18ec72c1eb6e1dfa338827c1d005ed5ba8"
