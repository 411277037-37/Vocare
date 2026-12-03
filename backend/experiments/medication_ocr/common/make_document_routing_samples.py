"""Build synthetic development, validation and independent routing fixtures."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from backend.experiments.medication_ocr.prescription.make_prescription_samples import write_json

FIELDS = ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")
TITLES = {"medication_bag": "藥袋", "medication_list": "用藥清單", "prescription": "處方箋"}
HEADERS = dict(zip(FIELDS, ("藥品名稱", "規格", "每次劑量", "服用頻率", "給藥途徑", "處方天數", "總量")))
GROUPS = {
    "development": ("山禾", "#fcfaf2", ("name", "strength", "dosage", "frequency", "quantity"), 0),
    "validation": ("玉泉", "#f4fbf6", ("quantity", "name", "frequency", "strength", "dosage"), -2),
    "test": ("海晴", "#fcf5f9", ("frequency", "strength", "name", "dosage", "quantity"), 0),
}


def medicine(name, dose, frequency, strength=None, route=None, days=None, quantity=None):
    return dict(zip(FIELDS, (name, strength, dose, frequency, route, days, quantity)))


def table(order, items, wrapped, split_unit):
    lines = [[(42+240*i, HEADERS[field]) for i, field in enumerate(order)]]
    for j, row in enumerate(items):
        positions = {field: 42+240*i for i, field in enumerate(order)}
        name = row["name"]
        if wrapped and j == 0:
            lines.append((19, [(positions["name"], name[:4])]))
        cells = []
        for field in order:
            if field == "name" and wrapped and j == 0:
                continue
            value = row[field]
            if value and field == "dosage" and split_unit and j == 0 and " " in value:
                initial, unit = value.split(" ", 1)
                cells.extend(((positions[field], initial), (positions[field]+35, unit)))
            elif value:
                cells.append((positions[field], value))
        lines.append((19, cells) if wrapped and j == 0 else cells)
        if wrapped and j == 0:
            lines.append((61, [(positions["name"], name[4:])]))
    return lines


def bag_rows(items):
    blocks = []
    for row in items:
        blocks.extend([[(42, f"藥名：{row['name']}")],
                       [(42, f"用法：{row['frequency']}使用，每次{row['dosage']}")]])
    return blocks


def generate(out: Path, font_path: Path, group: str):
    out.mkdir(parents=True, exist_ok=False)
    prefix, paper, order, tilt = GROUPS[group]
    font = ImageFont.truetype(str(font_path), 31)
    title_font = ImageFont.truetype(str(font_path), 43)
    bag_items = [medicine(f"{prefix}曦錠", "1 錠", "每天兩次"),
                 medicine(f"{prefix}露噴劑", "2 噴", "每晚睡前")]
    list_items = [medicine(f"{prefix}長效膜衣錠", "2 錠", "每日一次", "12 mg", quantity="8 錠"),
                  medicine(f"{prefix}青滴液", "3 滴", "每日兩次", "5 mg/mL", quantity="1 瓶")]
    rx_items = [medicine(f"{prefix}榆膠囊", "1 粒", "QD", "25 mg", "口服", "7 天", "7 粒"),
                medicine(f"{prefix}蘭噴劑", "3 噴", "HS", "5 mcg/噴", "吸入", "4 天", "1 盒")]
    rx_order = (*order, "route", "duration")
    list_table = table(order, list_items, True, True)
    rx_table = table(rx_order, rx_items, False, True)
    bag_table = bag_rows(bag_items)
    cases = [
        ("bag_two", ["藥袋"], bag_table, "medication_bag", bag_items, 0),
        ("bag_blank", ["藥袋"], [[(42, "藥名")], [(42, "用法：□每天兩次 每次＿＿粒")]], "medication_bag", [], 0),
        ("list_wrapped", ["用藥清單"], list_table, "medication_list", list_items, tilt),
        ("list_titled", ["藥物清單"], table(order[::-1], list_items[::-1], False, False),
         "medication_list", list_items[::-1], 0),
        ("rx_full", ["門診處方箋"], rx_table, "prescription", rx_items, 0),
        ("rx_institution", [f"{prefix}醫院 連續處方箋"], table(rx_order[::-1], rx_items, False, False),
         "prescription", rx_items, tilt),
        ("receipt_with_list_title", ["收據", "用藥清單"], list_table, "unknown", [], 0),
        ("receipt_bag_body", ["收據"], bag_table, "receipt_detail", [], 0),
        ("no_title_bag_body", ["用藥紀錄"], bag_table, "unknown", [], 0),
        ("cropped_rx_table", ["領藥期間"], rx_table, "unknown", [], 0),
        ("conflicting_bag_list", ["藥袋", "用藥清單"], list_table, "unknown", [], 0),
    ]
    if group == "test":
        cases.append(("low_resolution_partial_rx", ["慢性病處方"], rx_table, "unknown", [], 0))
    summary = {}
    for stem, titles, body, kind, expected, angle in cases:
        width = max(x for entry in body for x, _ in (entry[1] if isinstance(entry, tuple) else entry)) + 240
        image = Image.new("RGB", (max(width, 730), 222+len(body)*64), paper)
        draw = ImageDraw.Draw(image)
        for i, title in enumerate(titles):
            draw.text((40, 18+47*i), title, font=title_font, fill="#1c2c41")
        y = 138
        for entry in body:
            gap, cells = entry if isinstance(entry, tuple) else (59, entry)
            for x, text in cells:
                draw.text((x, y), text, font=font, fill="#152d3d")
            y += gap
        path = out / (stem + ".png")
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=paper)
        if stem == "low_resolution_partial_rx":
            image = image.resize((460, round(image.height * 460 / image.width)),
                                 Image.Resampling.BICUBIC)
        image.save(path)
        summary[path.name] = {"document_type": kind, "medications": expected}
    write_json(out / "expected.json", summary)
    write_json(out / "manifest.json", {"group": group,
               "files": {p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir())}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=tuple(GROUPS), required=True)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    generate(args.output_dir, args.font, args.group)
