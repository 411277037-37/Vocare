"""Generate a new synthetic evaluation set for the prescription refinement."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from backend.experiments.medication_ocr.prescription.make_prescription_samples import row, write_json

LABELS = ("藥品名稱", "規格", "每次劑量", "服用頻率", "給藥途徑", "處方天數", "總量")
SIMPLE = [
    ["汐杉錠", "17 mg", "2 錠", "每天三次", "口服", "4 天", "24 錠"],
    ["雪崖滴液", "6 mg/mL", "1 滴", "每日一次", "外用", "3 天", "1 瓶"],
]
SPLIT = [
    ["晨野活性液", "青芒液", "2", "TAB", "QD", "6", "12 TAB"],
    ["晨野活性液", "青芒液", "1", "TAB", "HS", "6", "6 TAB"],
]
MERGED = [
    ["1", "山泉錠 21 mg", "0.5 QD *6", "3", ""],
    ["2", "石霧膠囊", "1 BID *6", "12", ""],
]
CASES = {
    "01_institution": ("廣原醫院 連續處方箋", "", ("學名", "商品名", "次量", "單位", "用法", "天數", "總量單位"),
                       SPLIT, "prescription", [
                           row("青芒液", None, "2 TAB", "QD", None, "6", "12 TAB"),
                           row("青芒液", None, "1 TAB", "HS", None, "6", "6 TAB"),
                       ]),
    "02_nhi_combined": ("全民健康保險門診交付調劑處方箋", "給藥日份：6天",
                         ("項", "藥品名稱及規格", "用量及用法", "總數量", "備註"),
                         MERGED, "prescription", [
                             row("山泉錠", "21 mg", "0.5", "QD", None, "6", "3"),
                             row("石霧膠囊", None, "1", "BID", None, "6", "12"),
                         ]),
    "03_reordered": ("門診處方箋", "", ("用法", "藥品名稱", "規格", "每次劑量", "總量", "日數", "給藥途徑"),
                     [[x[3], x[0], x[1], x[2], x[6], x[5], x[4]] for x in SIMPLE],
                     "prescription", [row(*x) for x in SIMPLE]),
    "04_receipt": ("收據", "處方箋", LABELS, SIMPLE, "unknown", []),
    "05_list": ("用藥清單", "", LABELS, SIMPLE, "medication_list", []),
    "06_bag": ("藥袋", "", LABELS, SIMPLE, "medication_bag", []),
    "07_cropped": ("領藥期間", "", LABELS, SIMPLE, "unknown", []),
    "08_template_without_evidence": ("全民健康保險門診交付調劑處方箋", "",
                                     ("項", "藥品名稱及規格", "用量及用法", "總數量", "備註"),
                                     MERGED, "unknown", []),
}


def generate(out: Path, font_file: Path) -> None:
    out.mkdir(parents=True, exist_ok=False)
    font = ImageFont.truetype(str(font_file), 33)
    title_font = ImageFont.truetype(str(font_file), 44)
    truth = {}
    for stem, (title, meta, labels, records, kind, expected) in CASES.items():
        step, left = 315, 42
        width = left * 2 + step * len(labels)
        image = Image.new("RGB", (width, 265 + len(records) * 70), "#fdfcf4")
        draw = ImageDraw.Draw(image)
        draw.text((left, 25), title, font=title_font, fill="#182d3e")
        if meta:
            draw.text((left, 85), meta, font=font, fill="#182d3e")
        for i, label in enumerate(labels):
            x = left + step*i
            draw.rectangle((x, 151, x + step, 208), fill="#e0eaf0", outline="#99a9b1", width=2)
            draw.text((x+12, 158), label, font=font, fill="#132737")
        for j, values in enumerate(records):
            y = 208 + 70*j
            for i, value in enumerate(values):
                x = left + step*i
                draw.rectangle((x, y, x+step, y+70), outline="#99a9b1", width=2)
                draw.text((x+15, y+15), value, font=font, fill="#132737")
        filename = stem + ".png"
        image.save(out / filename)
        truth[filename] = {"document_type": kind, "medications": expected}
    write_json(out / "expected.json", truth)
    write_json(out / "manifest.json", {
        "files": {p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir())},
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    generate(args.output_dir, args.font)
