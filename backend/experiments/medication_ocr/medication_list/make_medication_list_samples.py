"""Render synthetic development, evaluation and reserved medication documents."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HEADERS = {"name": "藥品名稱", "strength": "藥品規格", "dosage": "每次劑量",
           "frequency": "服用頻率", "quantity": "總量"}
FIELDS = tuple(HEADERS)


def medication(name, strength, dosage, frequency, quantity=None):
    return dict(zip(FIELDS, (name, strength, dosage, frequency, quantity)))


# Expected output is authored separately from the literal rendering data for
# every exception (missing value, merged cells, and wrapped name).
DEVELOPMENT = [
    ("plain", FIELDS, [
        ["靜河錠", "10 mg", "1 錠", "每日兩次", "14 錠"],
        ["玄砂噴劑", "5 mcg/噴", "2 噴", "每晚睡前", "1 盒"],
    ], [medication("靜河錠", "10 mg", "1 錠", "每日兩次", "14 錠"),
        medication("玄砂噴劑", "5 mcg/噴", "2 噴", "每晚睡前", "1 盒")], 0),
    ("wrap_dev", ("frequency", "name", "quantity", "strength", "dosage"), [
        ["每日一次", ["玄石長效", "膜衣錠"], "7 錠", "20 mg", "1 錠"],
        ["", "星洲口服液", "30 mL", "4 mg/mL", ""],
    ], [medication("玄石長效膜衣錠", "20 mg", "1 錠", "每日一次", "7 錠"),
        medication("星洲口服液", "4 mg/mL", None, None, "30 mL")], 0),
    ("unmarked_merge", FIELDS, [
        ["墨葉錠", ("5 mg 2錠", 2), "", "每天兩次", ""],
    ], [medication("墨葉錠", None, None, "每天兩次")], 0),
]

EVALUATION = [
    ("blue_reordered", ("quantity", "frequency", "name", "dosage", "strength"), [
        ["1 盒", "每晚睡前", "晨灣噴劑", "2 噴", "10 mcg/噴"],
        ["21 錠", "每天三次", "暮岬錠", "1 錠", "40 mg"],
        ["1 瓶", "每日一次", "白榆滴液", "3 滴", "2 mg/mL"],
    ], [medication("晨灣噴劑", "10 mcg/噴", "2 噴", "每晚睡前", "1 盒"),
        medication("暮岬錠", "40 mg", "1 錠", "每天三次", "21 錠"),
        medication("白榆滴液", "2 mg/mL", "3 滴", "每日一次", "1 瓶")], 0),
    ("ivory_wrapped", ("name", "dosage", "strength", "frequency", "quantity"), [
        [["竹雪緩釋", "膜衣錠"], "半錠", "15 mg", "每日兩次", "7 錠"],
        ["青堤膠囊", "1 粒", "25 mg", "", "14 粒"],
    ], [medication("竹雪緩釋膜衣錠", "15 mg", "半錠", "每日兩次", "7 錠"),
        medication("青堤膠囊", "25 mg", "1 粒", None, "14 粒")], 0),
    ("rose_explicit_merge", FIELDS, [
        ["泉山錠", ("規格：12 mg　劑量：2 錠", 2), "", "每天兩次", "28 錠"],
        ["白崖吸入劑", "7 mcg/噴", "1 噴", "每晚", "1 盒"],
    ], [medication("泉山錠", "12 mg", "2 錠", "每天兩次", "28 錠"),
        medication("白崖吸入劑", "7 mcg/噴", "1 噴", "每晚", "1 盒")], 0),
    ("slate_ambiguous_merge", ("frequency", "quantity", "name", "strength", "dosage"), [
        ["每日一次", "14 錠", "珊丘錠", ("9 mg 1 錠", 2), ""],
        ["每日三次", "21 粒", "夕霧膠囊", "35 mg", "1 粒"],
    ], [medication("珊丘錠", None, None, "每日一次", "14 錠"),
        medication("夕霧膠囊", "35 mg", "1 粒", "每日三次", "21 粒")], 0),
    ("mint_tilted", ("name", "frequency", "strength", "quantity", "dosage"), [
        ["秋港錠", "每天兩次", "18 mg", "14 錠", "半錠"],
        ["雨棠噴劑", "每晚睡前", "6 mcg/噴", "1 盒", "2 噴"],
    ], [medication("秋港錠", "18 mg", "半錠", "每天兩次", "14 錠"),
        medication("雨棠噴劑", "6 mcg/噴", "2 噴", "每晚睡前", "1 盒")], -4),
    ("paper_empty", FIELDS, [
        ["＿＿", "＿＿", "＿＿", "□每日一次", "＿＿"],
    ], [], 0),
]

RESERVED_LIST = [
    ("held_pearl", ("dosage", "quantity", "name", "frequency", "strength"), [
        ["3 滴", "1 瓶", ["晴沙緩釋", "滴液"], "每日兩次", "8 mg/mL"],
        ["1 錠", "21 錠", "煙霞錠", "每天三次", "16 mg"],
    ], [medication("晴沙緩釋滴液", "8 mg/mL", "3 滴", "每日兩次", "1 瓶"),
        medication("煙霞錠", "16 mg", "1 錠", "每天三次", "21 錠")], 5),
    ("held_sand", ("name", "frequency", "dosage", "strength", "quantity"), [
        ["山珀噴劑", "每晚睡前", "4 噴", "6 mcg/噴", "1 盒"],
        ["竹虹錠", "", "", "17 mg", "6 錠"],
    ], [medication("山珀噴劑", "6 mcg/噴", "4 噴", "每晚睡前", "1 盒"),
        medication("竹虹錠", "17 mg", None, None, "6 錠")], -3),
    ("held_empty", ("quantity", "frequency", "strength", "dosage", "name"), [
        ["＿＿", "□每天兩次", "＿＿", "＿＿", "＿＿"],
    ], [], 0),
]

COLORS = {
    "development": ("#e8f1f8", "#fbfcfd"),
    "evaluation": ("#dcece4", "#fffcf4"),
    "reserved": ("#e9e3f2", "#fdf9fc"),
}


def render_table(case, group, font):
    _, columns, records, _, angle = case
    header, paper = COLORS[group]
    left, width, step = 35, 1610, 310
    top = 115
    height = top + 65 + len(records) * 88 + 55
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)
    draw.text((left, 25), "用藥清單", font=font, fill="#172d3d")
    draw.text((950, 26), "合成文件｜僅供辨識測試", font=font, fill="#375163")
    draw.rectangle((left, top, left + step * len(columns), top + 59),
                   outline="#70828b", fill=header, width=2)
    for index, field in enumerate(columns):
        draw.text((left + 14 + step * index, top + 9), HEADERS[field], font=font, fill="#182935")
    for row_index, row in enumerate(records):
        y = top + 59 + row_index * 88
        col = 0
        while col < len(columns):
            value = row[col]
            span = 1
            if isinstance(value, tuple):
                value, span = value
            x = left + step * col
            draw.rectangle((x, y, x + step * span, y + 88), outline="#70828b", width=2)
            lines = value if isinstance(value, list) else [value]
            for line_index, text in enumerate(lines):
                offset = 3 + 36 * line_index if len(lines) > 1 else 24
                draw.text((x + 14, y + offset), text, font=font, fill="#172d3d")
            col += span
    return image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=paper)


def render_reserved_bags(font):
    entries = [
        ("held_bag_jade", ["藥名：翡翠晴錠 23 mg", "用法：每日三次，每次 2 錠", "總量：18 錠"],
         [medication("翡翠晴錠", None, "2 錠", "每日三次")], 3),
        ("held_bag_pine", ["藥品名稱：松橋噴劑", "用法每晚睡前使用，每次 3 噴", "總量：1 盒"],
         [medication("松橋噴劑", None, "3 噴", "每晚睡前")], -5),
        ("held_bag_blank", ["藥名：＿＿＿＿", "用法：□每天兩次，每次＿＿粒"],
         [], 0),
    ]
    for stem, rows, truth, angle in entries:
        image = Image.new("RGB", (1050, 390), "#f0f7ed")
        draw = ImageDraw.Draw(image)
        draw.text((40, 22), "合成藥袋｜僅供辨識測試", font=font, fill="#274336")
        for index, text in enumerate(rows):
            draw.text((65, 98 + 62 * index), text, font=font, fill="#182935")
        yield stem, image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True,
                                 fillcolor="#f0f7ed"), truth


def generate(root, group, font_path):
    root.mkdir(parents=True, exist_ok=False)
    font = ImageFont.truetype(str(font_path), 34)
    cases = {"development": DEVELOPMENT, "evaluation": EVALUATION, "reserved": RESERVED_LIST}
    items = [(case[0], render_table(case, group, font), case[3]) for case in cases[group]]
    if group == "reserved":
        items.extend(render_reserved_bags(font))
    expected = {}
    for stem, image, answer in items:
        name = f"{stem}.png"
        image.save(root / name)
        expected[name] = answer
    (root / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
              for path in sorted(root.iterdir())}
    (root / "manifest.json").write_text(
        json.dumps({"group": group, "files": hashes}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--group", choices=("development", "evaluation", "reserved"), required=True)
    args = parser.parse_args()
    generate(args.output_dir, args.group, args.font)
