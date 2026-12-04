"""Render fictional Traditional Chinese medication bags and geometric labels."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from PIL import Image, ImageDraw, ImageFilter, ImageFont, __version__ as pillow_version

from backend.experiments.medication_ocr.medication_bag.make_stage3_dataset import (
    HEIGHT, WIDTH, augment, transform_box, write_json,
)

ROOT = Path(__file__).resolve().parent
SEED = 20261202
FIELDS = ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")
LABELS = ("藥品名稱", "規格", "每次劑量", "服用頻率", "給藥途徑", "天數", "總量")
EFFECTS = ("clean", "blur", "glare", "tilt", "low_resolution")
LAYOUTS = (
    ("hospital_grid", "霧岬試樣醫院", "table", "#f4f8fa", "#254c65", 3, 5),
    ("clinic_single", "晴岫試樣診所", "single", "#fff8e8", "#68432b", 1, 5),
    ("pharmacy_columns", "橙帆試樣藥局", "columns", "#f2f6e8", "#27513b", 2, 5),
    ("hospital_stacked", "嶼庭試樣醫院", "stacked", "#f6f3ee", "#365666", 3, 5),
    ("clinic_panel", "雲硯試樣診所", "single", "#f8eef1", "#692f46", 1, 4),
    ("pharmacy_icons", "青穗試樣藥局", "icons", "#f4f8f4", "#296157", 2, 4),
    ("dispensary_stripe", "松港試樣調劑部", "matrix", "#f7f4eb", "#675337", 2, 4),
    ("community_cards", "白丘試樣照護站", "cards", "#f2f1f8", "#514664", 2, 4),
)
NAMES = ("霧橙序", "嶼森譜", "青棱紋", "星岫錄", "岬禾曲", "雨檐格", "琥雲式", "素帆集")
PERSONS = ("演示甲", "演示乙", "演示丙", "演示丁")
FORMULATIONS = (
    ("錠", "口服", ("5 mg", "10 mg", "20 mg"), (1, 2)),
    ("粒", "口服", ("15 mg", "30 mg", "45 mg"), (1, 2)),
    ("mL", "外用", ("1%", "2%", "5%"), (1, 2, 3)),
    ("mL", "口服", ("2 mg/mL", "5 mg/mL"), (2, 3, 5)),
)
FREQUENCIES = ("每日一次", "每日兩次", "每日三次", "每日四次")


def make_rows(layout_index, document_index, count, rng):
    rows = []
    for index in range(count):
        unit, route, strengths, doses = FORMULATIONS[(layout_index + document_index + index) % len(FORMULATIONS)]
        dose, frequency, days = rng.choice(doses), rng.randint(1, 4), rng.choice((3, 5, 7, 10, 14, 28))
        name = NAMES[(layout_index + index + document_index) % len(NAMES)]
        row = (f"試樣{name}", rng.choice(strengths), f"{dose} {unit}", FREQUENCIES[frequency - 1],
               route, f"{days} 天", f"{dose * frequency * days} {unit}")
        rows.append(dict(zip(FIELDS, row)))
    return rows


def paper_surface(rng, paper):
    grain = Image.frombytes("L", (196, 135), bytes(rng.randrange(256) for _ in range(196 * 135)))
    grain = grain.resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC)
    table = Image.blend(Image.new("RGB", grain.size, rng.choice(("#9e9991", "#b2aeaa", "#a6aaa0", "#b3a799"))),
                        grain.convert("RGB"), .18)
    shadow = Image.new("L", table.size)
    ImageDraw.Draw(shadow).rounded_rectangle((31, 33, 960, 661), radius=16, fill=125)
    table = Image.composite(Image.new("RGB", table.size, "#4d4a46"), table, shadow.filter(ImageFilter.GaussianBlur(9)))
    mask = Image.new("L", table.size)
    ImageDraw.Draw(mask).rounded_rectangle((25, 23, 950, 651), radius=13, fill=255)
    body = Image.blend(Image.new("RGB", table.size, paper), grain.convert("RGB"), .035)
    return Image.composite(body, table, mask)


def render(layout_index, document_index, fonts, rng):
    _, institution, style, paper, ink, count, _ = LAYOUTS[layout_index]
    image = paper_surface(rng, paper)
    draw = ImageDraw.Draw(image)
    font_path, face = fonts[(layout_index + document_index) % len(fonts)]
    font = ImageFont.truetype(str(font_path), rng.choice((23, 24, 25)), index=face)
    small = ImageFont.truetype(str(font_path), 19, index=face)
    title = ImageFont.truetype(str(font_path), 35, index=face)
    labels = []
    rows = make_rows(layout_index, document_index, count, rng)

    def add(x, y, text, typeface=font, *, row=None, field=None, component="context", fill=ink):
        box = draw.textbbox((x, y), text, font=typeface)
        draw.text((x, y), text, font=typeface, fill=fill)
        labels.append({"transcription": text, "bounds": box, "row_id": row, "field": field, "component": component})

    def entry(x, y, row, key, label, *, value_offset=118, typeface=font):
        add(x, y, label, small, row=row, field=key, component="label")
        add(x + value_offset, y, rows[row - 1][key], typeface, row=row, field=key, component="value")

    # Sealed sides and fold lines, with print contained inside the paper.
    draw.line((44, 29, 44, 644), fill="#c6c1b8", width=2)
    draw.line((932, 29, 932, 644), fill="#c6c1b8", width=2)
    draw.line((40, 166, 935, 166), fill="#d0c9bf", width=2)
    draw.line((40, 595, 935, 595), fill="#d7cfc6", width=2)
    header_y = 43 + rng.randrange(8)
    add(65, header_y, institution, title)
    add(729, header_y + 8, "藥袋｜調劑標籤", small)
    add(66, 112, f"姓名：{PERSONS[document_index % len(PERSONS)]}", small)
    add(330, 112, f"合成單號：SIM-{layout_index + 1:02d}-{document_index:03d}", small)
    add(675, 112, "日期：２０２６／１２／０２", small)

    if style == "table":
        columns = (68, 258, 368, 482, 611, 721, 820)
        draw.rectangle((61, 192, 909, 243), fill="#dce8eb")
        for x, key, label in zip(columns, FIELDS, LABELS):
            add(x, 200, label, small, field=key, component="label")
        for row, medication in enumerate(rows, 1):
            y = 252 + 83 * (row - 1)
            for x, key in zip(columns, FIELDS):
                add(x, y, medication[key], row=row, field=key, component="value")
            draw.line((63, y + 54, 914, y + 54), fill="#b7bec0", width=1)
    elif style == "single":
        for i, (key, label) in enumerate(zip(FIELDS, LABELS)):
            y = 186 + 54 * i
            if layout_index == 4:
                draw.rounded_rectangle((63, y - 4, 546, y + 39), radius=5, fill="#f2e0e8")
            entry(76, y, 1, key, label, value_offset=232)
            draw.line((67, y + 40, 626, y + 40), fill="#c7beb5", width=1)
        draw.rounded_rectangle((665, 221, 902, 393), radius=9, outline=ink, width=2)
        add(696, 242, "用藥核對區", small)
        add(696, 306, "調劑存根  □", small)
    elif style in {"columns", "icons", "cards"}:
        for row in range(1, count + 1):
            x = 62 + (row - 1) * 431
            if style in {"icons", "cards"}:
                draw.rounded_rectangle((x, 182, x + 411, 559), radius=10, outline=ink, width=2)
            add(x + 17, 189, f"處方品項 {row:02d}", small)
            if style == "icons":
                draw.ellipse((x + 337, 189, x + 364, 216), outline=ink, width=2)
                draw.line((x + 350, 194, x + 350, 202, x + 358, 202), fill=ink, width=2)
                draw.rounded_rectangle((x + 373, 193, x + 395, 211), radius=8, outline=ink, width=2)
            for index, (key, label) in enumerate(zip(FIELDS, LABELS)):
                y = 233 + 43 * index
                if style == "cards" and index % 2 == 0:
                    draw.rounded_rectangle((x + 13, y - 2, x + 398, y + 32), radius=4, fill="#e9e7f2")
                entry(x + 21, y, row, key, label, value_offset=158)
        if style == "columns":
            draw.line((483, 189, 483, 554), fill=ink, width=2)
    else:
        for row in range(1, count + 1):
            y = 180 + (row - 1) * (128 if style == "stacked" else 188)
            if style == "matrix":
                draw.rounded_rectangle((62, y, 915, y + 160), radius=4, fill="#eee7d6")
            draw.line((63, y, 913, y), fill=ink, width=2)
            for index, (key, label) in enumerate(zip(FIELDS, LABELS)):
                # Use four cells for short fields, and three for the first line.
                coords = ((66, 12), (404, 12), (659, 12), (66, 61),
                          (318, 61), (552, 61), (711, 61))
                x, offset = coords[index]
                entry(x, y + offset, row, key, label, value_offset=104 if key != "duration" else 55, typeface=small)
    add(65, 614, "合成測試影像｜請勿用於服藥", small, fill="#8b3535")
    add(703, 614, "調劑批號：DEMO", small)
    return image, labels, rows


def photo_variant(image, effect, rng):
    if effect == "low_resolution":
        factor = rng.uniform(.40, .55)
        return image.resize((round(WIDTH * factor), round(HEIGHT * factor)), Image.Resampling.LANCZOS), 0
    if effect == "glare":
        start = rng.randrange(130, 690)
        sheen = Image.new("L", image.size)
        ImageDraw.Draw(sheen).polygon(((start, 0), (start + 98, 0), (start + 300, HEIGHT),
                                      (start + 174, HEIGHT)), fill=rng.randrange(72, 110))
        return Image.composite(Image.new("RGB", image.size, "#fffdf4"), image,
                               sheen.filter(ImageFilter.GaussianBlur(32))), 0
    return augment(image, effect, rng)


def polygon(bounds, image, effect, angle):
    if effect == "low_resolution":
        return [[round(x * image.width / WIDTH), round(y * image.height / HEIGHT)]
                for x, y in transform_box(bounds, (WIDTH, HEIGHT), 0)]
    return transform_box(bounds, image.size, angle)


def generate(output, fonts, seed):
    output.mkdir(parents=True, exist_ok=True)
    for directory in ("images", "annotations", "manifests", "splits"):
        (output / directory).mkdir()
    entries, detection = [], []
    distributions = {key: Counter() for key in FIELDS}
    documents = []
    seen = set()
    for layout_index, (layout, _, _, _, _, _, count) in enumerate(LAYOUTS):
        for i in range(count):
            split = "train" if i < count - 2 else "val" if i == count - 2 else "test"
            doc = f"{layout}-{i + 1:02d}"
            original, labels, rows = render(layout_index, i, fonts, Random(f"{seed}:{doc}"))
            for row in rows:
                for key in FIELDS:
                    distributions[key][row[key]] += 1
            documents.append({"id": doc, "split": split, "layout": layout, "row_count": len(rows)})
            for effect in EFFECTS:
                image_id = f"{doc}-{effect}"
                image_path = f"images/{image_id}.jpg"
                annotation_path = f"annotations/{image_id}.json"
                image, angle = photo_variant(original, effect, Random(f"{seed}:{image_id}"))
                image.save(output / image_path, quality=89 if effect == "low_resolution" else 94, subsampling=0)
                digest = sha256((output / image_path).read_bytes()).hexdigest()
                if digest in seen:
                    raise ValueError(f"Duplicate image: {image_id}")
                seen.add(digest)
                regions = []
                for label in labels:
                    points = polygon(label["bounds"], image, effect, angle)
                    if not all(0 <= x < image.width and 0 <= y < image.height for x, y in points):
                        raise ValueError(f"Invalid polygon for {image_id}: {points}")
                    regions.append({**{key: value for key, value in label.items() if key != "bounds"}, "points": points})
                entries.append({"image": image_path, "annotation": annotation_path, "sha256": digest,
                                "document_id": doc, "layout": layout, "split": split, "effect": effect,
                                "size": list(image.size), "angle": round(angle, 4)})
                write_json(output / annotation_path, {
                    "image": image_path, "document_id": doc, "width": image.width, "height": image.height,
                    "full_text": "\n".join(region["transcription"] for region in regions),
                    "regions": regions, "medications": [{"row_id": index, "fields": row}
                                                         for index, row in enumerate(rows, 1)],
                })
                detection.append(f"{image_path}\t" + json.dumps(
                    [{key: r[key] for key in ("transcription", "points")} for r in regions], ensure_ascii=False))
    (output / "annotations/det_labels.txt").write_text("\n".join(detection) + "\n", encoding="utf-8")
    for split in ("train", "val", "test"):
        (output / f"splits/{split}.txt").write_text("\n".join(
            sample["image"] for sample in entries if sample["split"] == split) + "\n", encoding="utf-8")
    write_json(output / "manifests/dataset.json", {
        "dataset": "synthetic_realistic", "synthetic": True, "formal_acceptance": False, "seed": seed,
        "pillow": pillow_version, "fonts": [{"face": face, "sha256": sha256(path.read_bytes()).hexdigest()}
                                            for path, face in fonts],
        "documents": documents, "images": entries,
    })
    write_json(output / "manifests/distribution.json", {
        "documents_by_split": dict(Counter(doc["split"] for doc in documents)),
        "images_by_split": dict(Counter(sample["split"] for sample in entries)),
        "documents_by_layout": dict(Counter(doc["layout"] for doc in documents)),
        "documents_by_row_count": dict(Counter(doc["row_count"] for doc in documents)),
        "fields_by_original_row": {key: dict(sorted(counts.items())) for key, counts in distributions.items()},
    })


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT)
    parser.add_argument("--sans", type=Path, required=True)
    parser.add_argument("--serif", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    generate(args.output, ((args.sans, 0), (args.serif, 2)), args.seed)
