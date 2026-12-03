"""Generate fictional prescription fixtures and de-identify local negative references."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

LABELS = dict(name="藥品名稱", strength="規格", dosage="每次劑量", frequency="服用頻率",
              route="給藥途徑", duration="處方天數", quantity="總量")
FIELDS = tuple(LABELS)


def row(*values):
    return dict(zip(FIELDS, values))


def fixture(name, headers, printed, expected, *, title="處方箋", angle=0):
    return name, title, headers, printed, expected, angle


DEV = [
    fixture("dev_plain", FIELDS, [
        row("晴帆錠", "10 mg", "1 錠", "每日一次", "口服", "7 天", "7 錠"),
        row("沙松噴劑", "5 mcg/噴", "2 噴", "每晚睡前", "吸入", "3 天", "1 盒"),
    ], [
        row("晴帆錠", "10 mg", "1 錠", "每日一次", "口服", "7 天", "7 錠"),
        row("沙松噴劑", "5 mcg/噴", "2 噴", "每晚睡前", "吸入", "3 天", "1 盒"),
    ]),
    fixture("dev_wrap", ("frequency", "name", "quantity", "route", "duration", "strength", "dosage"), [
        row(["星夜緩釋", "膜衣錠"], "30 mg", "半錠", "每天兩次", "內服", "5 天", "5 錠"),
        row("山湖液", "3 mg/mL", "", "", "口服", "3", "30 mL"),
    ], [
        row("星夜緩釋膜衣錠", "30 mg", "半錠", "每天兩次", "內服", "5 天", "5 錠"),
        row("山湖液", "3 mg/mL", None, None, "口服", None, "30 mL"),
    ]),
]
EVALUATION = [
    fixture("eval_reordered", ("route", "dosage", "name", "duration", "quantity", "frequency", "strength"), [
        row("白澤錠", "15 mg", "1 錠", "每日三次", "口服", "5 天", "15 錠"),
        row("薄舟滴液", "7 mg/mL", "2 滴", "每日一次", "外用", "3 日", "1 瓶"),
        row("櫻原吸入劑", "4 mcg/噴", "1 噴", "每晚睡前", "吸入", "30 天", "1 盒"),
    ], [
        row("白澤錠", "15 mg", "1 錠", "每日三次", "口服", "5 天", "15 錠"),
        row("薄舟滴液", "7 mg/mL", "2 滴", "每日一次", "外用", "3 日", "1 瓶"),
        row("櫻原吸入劑", "4 mcg/噴", "1 噴", "每晚睡前", "吸入", "30 天", "1 盒"),
    ], title="電子處方箋"),
    fixture("eval_wrap", FIELDS, [
        row(["玉溪長效", "膜衣錠"], "24 mg", "半錠", "每日兩次", "口服", "4 天", "4 錠"),
        row("金蘆膠囊", "16 mg", "", "每日一次", "口服", "7", "7 粒"),
    ], [
        row("玉溪長效膜衣錠", "24 mg", "半錠", "每日兩次", "口服", "4 天", "4 錠"),
        row("金蘆膠囊", "16 mg", None, "每日一次", "口服", None, "7 粒"),
    ], title="門診處方箋", angle=-3),
    fixture("eval_merged", FIELDS, [
        row("晨山錠", ("規格：9 mg　每次劑量：2 錠", 2), "", "每天兩次", "PO", "3 天", "12 錠"),
        row("雲杉液", ("4 mg/mL 3 mL", 2), "", "每日一次", "口服", "2 天", "1 瓶"),
    ], [
        row("晨山錠", "9 mg", "2 錠", "每天兩次", "PO", "3 天", "12 錠"),
        row("雲杉液", None, None, "每日一次", "口服", "2 天", "1 瓶"),
    ]),
    fixture("eval_partial", ("name", "frequency", "dosage", "route"), [
        row("晚虹滴劑", "", "3 滴", "每八小時一次", "外用", "", ""),
    ], [row("晚虹滴劑", None, "3 滴", "每八小時一次", "外用", None, None)]),
    *[fixture(f"eval_negative_{i}", FIELDS, [], [], title=title)
      for i, title in enumerate(("用藥清單", "門診費用明細　收據", "藥袋", "用藥列印資料"), 1)],
]
RESERVED = [
    fixture("held_lilac", ("duration", "strength", "name", "frequency", "route", "dosage", "quantity"), [
        row("朝霧緩釋錠", "13 mg", "1 錠", "每天兩次", "口服", "6 天", "12 錠"),
        row("楓岩滴劑", "5 mg/mL", "3 滴", "每日一次", "外用", "5 天", "1 瓶"),
    ], [
        row("朝霧緩釋錠", "13 mg", "1 錠", "每天兩次", "口服", "6 天", "12 錠"),
        row("楓岩滴劑", "5 mg/mL", "3 滴", "每日一次", "外用", "5 天", "1 瓶"),
    ], title="慢性病連續處方箋", angle=4),
    fixture("held_amber", FIELDS, [
        row(["晚棠", "膜衣錠"], "9 mg", "半錠", "每日一次", "", "4 天", "2 錠"),
    ], [row("晚棠膜衣錠", "9 mg", "半錠", "每日一次", None, "4 天", "2 錠")]),
    fixture("held_blank", FIELDS, [
        row("＿＿", "＿＿", "＿＿", "□每天兩次", "＿＿", "＿＿", "＿＿"),
    ], [], title="電子處方箋"),
    fixture("held_receipt", FIELDS, [], [], title="收據"),
]

NEGATIVE = {"藥袋": "medication_bag", "用藥清單": "medication_list",
            "門診費用明細　收據": "receipt_detail", "收據": "receipt_detail", "用藥列印資料": "unknown"}


def render(case, font, group):
    _, title, order, printed, _, angle = case
    step, left, y0 = 246, 42, 110
    width = step * len(order) + 2 * left
    image = Image.new("RGB", (width, y0 + 70 + 87 * len(printed) + 74),
                      {"development": "#fcfcf9", "evaluation": "#f9fcfc", "reserved": "#fcf8fc"}[group])
    draw = ImageDraw.Draw(image)
    draw.text((left, 25), title, font=font, fill="#1c2833")
    draw.rectangle((left, y0, width-left, y0+65), outline="#73919b", fill="#e4eff0", width=2)
    for i, field in enumerate(order):
        draw.text((left+13+i*step, y0+12), LABELS[field], font=font, fill="#172936")
    for index, values in enumerate(printed):
        y = y0 + 65 + 87 * index
        col = 0
        while col < len(order):
            value, span = values[order[col]], 1
            if isinstance(value, tuple):
                value, span = value
            x = left+col*step
            draw.rectangle((x, y, x+step*span, y+87), outline="#73919b", width=2)
            lines = value if isinstance(value, list) else [value]
            for j, text in enumerate(lines):
                draw.text((x+13, y+(1+36*j if len(lines)>1 else 22)), text, font=font, fill="#172936")
            col += span
    return image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=image.getpixel((0, 0)))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def generate(target, font_path, group):
    target.mkdir(parents=True, exist_ok=False)
    font = ImageFont.truetype(str(font_path), 32)
    truth = {}
    for case in {"development": DEV, "evaluation": EVALUATION, "reserved": RESERVED}[group]:
        name, title, _, _, values, _ = case
        filename = name + ".png"
        render(case, font, group).save(target / filename)
        truth[filename] = {"document_type": NEGATIVE.get(title, "prescription"), "medications": values}
    write_json(target / "expected.json", truth)
    write_json(target / "manifest.json", {
        "group": group, "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in sorted(target.iterdir())},
    })


# Masks refer to the exact local references, whose dimensions are checked.
REFERENCES = {
    "1524968-XXL.jpg": ((510, 388), [(455, 0, 510, 25)], "receipt_detail"),
    "Unknown-3.png": ((472, 409), [(0, 21, 472, 94)], "receipt_detail"),
    "images (1).jpeg": ((516, 387), [(0, 0, 516, 30)], "unknown"),
    "images (2).jpeg": ((631, 486), [(0, 0, 390, 144), (390, 51, 631, 144)], "receipt_detail"),
    "images.jpeg": ((544, 564), [(360, 0, 544, 17)], "unknown"),
}


def redact(source, target):
    target.mkdir(parents=True, exist_ok=False)
    truth = {}
    for i, (filename, (size, masks, kind)) in enumerate(REFERENCES.items(), 1):
        with Image.open(source / filename) as original:
            if original.size != size:
                raise ValueError(f"Unexpected dimensions for {filename}; review redaction masks")
            image = Image.new("RGB", size)
            image.paste(original.convert("RGB"))
        draw = ImageDraw.Draw(image)
        for mask in masks:
            draw.rectangle(mask, fill="white")
        name = f"negative_{i:02}.png"
        image.save(target / name)
        truth[name] = {"document_type": kind, "medications": []}
    write_json(target / "expected.json", truth)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--group", choices=("development", "evaluation", "reserved"))
    mode.add_argument("--reference-dir", type=Path)
    parser.add_argument("--font", type=Path)
    args = parser.parse_args()
    if args.reference_dir:
        redact(args.reference_dir, args.output_dir)
    elif args.font is None:
        parser.error("--font is required with --group")
    else:
        generate(args.output_dir, args.font, args.group)
