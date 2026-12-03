"""Generate synthetic field-extraction fixtures and ground truth."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FIXTURES = {
    "labeled_blocks": [
        ("藥品名稱：虛構甲",),
        ("每次劑量：半錠",),
        ("服用頻率：每日三次",),
        (),
        ("藥物名稱：虛構乙",),
        ("每次用量：2.5 mL",),
        ("服用次數：一天兩次",),
    ],
    "split_labels": [
        ("藥名", "虛構丙"),
        ("每次劑量", "1/2 錠"),
        ("服用頻率", "每日一次"),
    ],
    "three_column": [
        ("藥品名稱", "每次劑量", "服用頻率"),
        ("虛構丁", "1 錠", "每日兩次"),
        ("虛構戊", "", "每日一次"),
        ("虛構己", "3 mL", "飯後"),
    ],
    "uncertain": [
        ("藥名：虛構庚",),
        ("每次劑量：2",),
        ("服用頻率：每日兩次",),
        ("服用次數：每日三次",),
    ],
}

EXPECTED = {
    "labeled_blocks.png": [
        ["虛構甲", "半錠", "每日三次"],
        ["虛構乙", "2.5 mL", "一天兩次"],
    ],
    "split_labels.png": [["虛構丙", "1/2 錠", "每日一次"]],
    "three_column.png": [
        ["虛構丁", "1 錠", "每日兩次"],
        ["虛構戊", {"status": "missing"}, "每日一次"],
        ["虛構己", "3 mL", {"status": "unconfirmed"}],
    ],
    "uncertain.png": [["虛構庚", {"status": "unconfirmed"}, {"status": "ambiguous"}]],
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(str(args.font), 44)
    for name, rows in FIXTURES.items():
        image = Image.new("RGB", (1180, 175 + 70 * len(rows)), "#fcfaf4")
        draw = ImageDraw.Draw(image)
        draw.text((60, 22), "合成影像　不可用於服藥", font=font, fill="#46515a")
        for index, row in enumerate(rows):
            x_positions = (62, 290) if name == "split_labels" else (62, 435, 798)
            for x, text in zip(x_positions, row):
                if text:
                    draw.text((x, 100 + 70 * index), text, font=font, fill="#182735")
        image.save(args.output_dir / (name + ".png"))
    (args.output_dir / "expected_fields.json").write_text(
        json.dumps(EXPECTED, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
