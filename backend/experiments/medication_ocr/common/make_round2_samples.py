"""Generate controlled fictional OCR stress cases, grouped by template family."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FIELDS = ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")
LABELS = dict(zip(FIELDS, ("藥品名稱", "規格", "每次劑量", "服用頻率", "給藥途徑", "處方天數", "藥品總量")))
KINDS = ("medication_bag", "medication_list", "prescription", "negative")
CONDITIONS = ("clean", "angle", "glare", "blur", "low_resolution", "mixed")
LAYOUTS = {
    "development": ("典藏", "燕", (0, 1, 2, 3, 4, 5, 6), 35, "#1d5164", 0),
    "validation": ("方格", "雀", (0, 3, 6, 2, 1, 5, 4), 54, "#59254c", 1),
    "sealed": ("橫帶", "鷺", (1, 0, 2, 4, 3, 6, 5), 24, "#254531", 2),
    "sealed_replacement": ("斜格", "鶴", (3, 0, 4, 2, 5, 1, 6), 66, "#334969", 2),
}


def generate(output, split, font_path, font_index=0):
    family, stem, order, margin, color, style = LAYOUTS[split]
    font, heading, small = (ImageFont.truetype(font_path, size, index=font_index)
                            for size in (26, 45, 20))
    alphabet = (
        stem + "".join(LABELS.values())
        + "藥袋藥名用藥清單藥物清單晴岸診所門診電子處方箋領用登記表門診費用明細"
        + "虛構文件辨識測試甲乙丙錠璃霧星月潮每日次口服天"
    )
    for face in (font, heading, small):
        missing_glyph = bytes(face.getmask("\u0378"))
        missing = sorted({char for char in alphabet
                          if not face.getmask(char).getbbox() or bytes(face.getmask(char)) == missing_glyph})
        if missing:
            raise ValueError(f"{face.getname()} is missing required glyphs: {''.join(missing)}")
    output.mkdir(parents=True, exist_ok=False)
    expected, manifest = {}, []
    for kind_index, kind in enumerate(KINDS):
        for variant, condition in enumerate(CONDITIONS):
            image = Image.new("RGB", (1380, 540), "#fcfbf5")
            draw = ImageDraw.Draw(image)
            doc_type = kind
            rows = []
            title = {
                "medication_bag": "藥袋", "medication_list": "用藥清單" if style != 2 else "藥物清單",
                "prescription": ("處方箋", "晴岸診所門診處方箋", "電子處方箋")[style],
                "negative": ("門診費用明細" if variant % 2 == 0 else "領用登記表"),
            }[kind]
            draw.text((margin, 24 + style * 9), title, font=heading, fill=color)
            draw.text((1030, 47), "虛構文件｜辨識測試", font=small, fill=color)
            if style != 1:
                draw.line((margin, 98, 1320, 98), fill=color, width=2)
            if kind == "medication_bag":
                count = 1 if variant < 3 else 2
                for index in range(count):
                    row = dict.fromkeys(FIELDS)
                    row.update(name=f"{stem}璃{variant + 1}{'甲乙'[index]}",
                               dosage=f"{index + 1} 錠", frequency=f"每日 {index + 1} 次")
                    rows.append(row)
                    x = margin + index * 620
                    for line, (label, key) in enumerate((("藥名", "name"), ("每次劑量", "dosage"), ("服用頻率", "frequency"))):
                        y = 143 + line * 61
                        draw.text((x, y), f"{label}：{row[key]}", font=font, fill="#191919")
            else:
                active = set(FIELDS if kind in {"prescription", "negative"} else FIELDS[:4] + ("quantity",))
                columns = [FIELDS[index] for index in order if FIELDS[index] in active]
                origins = {key: margin + index * (180 if len(columns) == 7 else 245)
                           for index, key in enumerate(columns)}
                for key in columns:
                    x = origins[key]
                    if style == 2:
                        draw.rectangle((x - 4, 144, x + 157, 192), fill="#dfe8dd")
                    draw.text((x, 151), LABELS[key], font=font, fill=color)
                count = (2, 3, 2, 2, 3, 0)[variant]
                for index in range(count):
                    y = 227 + index * (70 if style == 1 else 78)
                    drug_name = f"{stem}霧{'星月潮'[kind_index % 3]}{variant + 1}{'甲乙丙'[index]}"
                    if variant == 1 and index == 1 and kind != "negative":
                        drug_name = rows[0]["name"]
                    row = dict(zip(FIELDS, (drug_name, f"{5 + index * 5} mg", f"{index + 1} 錠",
                                           f"每日 {index + 1} 次", "口服", "7 天", f"{7 * (index + 1) ** 2} 錠")))
                    if kind != "negative":
                        rows.append({key: row[key] if key in active else None for key in FIELDS})
                    for key in columns:
                        x = origins[key]
                        if key == "dosage" and variant in {0, 1, 2}:
                            number, unit = row[key].split()
                            draw.text((x, y), number, font=font, fill="#191919")
                            draw.text((x + 32, y + style), unit, font=font, fill="#191919")
                        else:
                            draw.text((x, y), row[key], font=font, fill="#191919")
                    if style != 0:
                        draw.line((margin, y + 43, 1320, y + 43), fill="#c6cbc6", width=1)
            if kind == "negative":
                doc_type = "receipt_detail" if variant % 2 == 0 else "unknown"
            if condition in {"glare", "mixed"}:
                mask = Image.new("L", image.size)
                ImageDraw.Draw(mask).ellipse((335, 90, 935, 460), fill=132)
                image = Image.composite(Image.new("RGB", image.size, "white"), image, mask.filter(ImageFilter.GaussianBlur(54)))
            if condition in {"angle", "mixed"}:
                image = image.rotate((-5, 6, -7)[style], resample=Image.Resampling.BICUBIC, expand=True, fillcolor="#e5e4df")
            if condition in {"blur", "mixed"}:
                image = image.filter(ImageFilter.GaussianBlur(1.65))
            if condition == "low_resolution":
                image = image.resize((600, 235), Image.Resampling.LANCZOS)
            name = f"{split}_{kind}_{condition}.png"
            path = output / name
            image.save(path)
            expected[name] = {"document_type": doc_type, "medications": rows}
            manifest.append({"image": name, "split": split, "source": "fictional_pillow",
                             "template_family": family, "condition": condition,
                             "font": list(font.getname()), "font_index": font_index,
                             "original_id": path.stem, "sha256": sha256(path.read_bytes()).hexdigest()})
    for name, data in (("expected.json", expected), ("manifest.json", manifest)):
        (output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", choices=LAYOUTS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", required=True, type=Path)
    parser.add_argument("--font-index", type=int, default=0)
    args = parser.parse_args()
    generate(args.output, args.split, args.font, args.font_index)
