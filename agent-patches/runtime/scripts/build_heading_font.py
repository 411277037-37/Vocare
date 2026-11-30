"""Subset 思源黑體 / 思源宋體 TW (Adobe Source Han, SIL OFL 1.1) for the page titles.

The full font is 6-8 MB per weight. The web page only needs the characters its
own HTML and script contain, so this keeps those plus printable ASCII and
writes small WOFF files next to the page.

The OFL reserves the name "Source" for Adobe: a modified version (a subset is
one) may not use it. The subset is therefore renamed "VoCare Title"; Adobe's
copyright notice and the licence text are kept.

1. Download from the GitHub releases and extract SubsetOTF/TW/*-Bold.otf,
   *-Regular.otf and LICENSE.txt:
     sans   20_SourceHanSansTW.zip  (https://github.com/adobe-fonts/source-han-sans, 2.005R)
     serif  15_SourceHanSerifTW.zip (https://github.com/adobe-fonts/source-han-serif, 2.003R)
2. .venv-companion/bin/python scripts/build_heading_font.py <folder> --family sans
3. When switching between sans and serif, also change the --heading fallbacks
   in app/reminiscence/web/style.css.

Re-run after adding title text with characters the subset does not have; a
missing character silently falls back to another font.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from fontTools import subset


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "app/reminiscence/web"
SOURCES = {"sans": "SourceHanSansTW", "serif": "SourceHanSerifTW"}
FAMILY = "VoCare Title"
WEIGHTS = {"Bold": "bold", "Regular": "regular"}
# Family, unique ID, full name, PostScript name and typographic family/style.
RENAMED_IDS = (1, 3, 4, 6, 16, 17)


def ui_text() -> str:
    text = "".join((WEB_DIR / name).read_text(encoding="utf-8") for name in ("index.html", "app.js"))
    ascii_printable = "".join(chr(code) for code in range(0x20, 0x7F))
    return ascii_printable + "".join(sorted({char for char in text if ord(char) >= 0x80}))


def rename(font, style: str) -> None:
    postscript = f"{FAMILY.replace(' ', '')}-{style}"
    names = font["name"]
    version = names.getDebugName(5) or ""
    # Drop every language's record first, including 「思源黑體 TW」.
    names.names = [record for record in names.names if record.nameID not in RENAMED_IDS]
    for name_id, value in {1: FAMILY, 2: style, 3: f"{version};{postscript}", 4: f"{FAMILY} {style}", 6: postscript}.items():
        names.setName(value, name_id, 3, 1, 0x409)
    cff = font["CFF "].cff
    old = cff.fontNames[0]
    cff.fontNames = [postscript]
    top = cff.topDictIndex[0]
    for key in ("FullName", "FamilyName"):
        if hasattr(top, key):
            setattr(top, key, FAMILY if key == "FamilyName" else f"{FAMILY} {style}")
    for sub in getattr(top, "FDArray", None) or ():
        if hasattr(sub, "FontName"):
            sub.FontName = sub.FontName.replace(old, postscript)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="folder with the Bold and Regular OTF files and LICENSE.txt")
    parser.add_argument("--family", choices=SOURCES, required=True)
    args = parser.parse_args()
    text = ui_text()
    for style, label in WEIGHTS.items():
        options = subset.Options()
        options.flavor = "woff"
        options.hinting = False
        options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 7, 13, 14]   # keep copyright, trademark and licence records
        font = subset.load_font(str(args.source / f"{SOURCES[args.family]}-{style}.otf"), options)
        subsetter = subset.Subsetter(options)
        subsetter.populate(text=text)
        subsetter.subset(font)
        rename(font, style)
        destination = WEB_DIR / "assets" / f"vocare-title-{label}.woff"
        subset.save_font(font, str(destination), options)
        print(f"{destination.relative_to(PROJECT_ROOT)}: {destination.stat().st_size // 1024} KB")
    # The OFL requires the licence to travel with the font files.
    shutil.copyfile(args.source / "LICENSE.txt", WEB_DIR / "assets" / f"{SOURCES[args.family].removesuffix('TW')}-LICENSE.txt")


if __name__ == "__main__":
    main()
