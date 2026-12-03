"""Generate grouped synthetic Traditional Chinese OCR fixtures for stage three."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Each named template belongs to exactly one split. Different splits exercise
# several of the same broad layout structures without sharing a template.
TEMPLATES = {
    "train": {
        "amber_cards": ("inline", 1, "#fff3d0", 31, 48),
        "mint_labels": ("split", 2, "#e9f7ed", 29, 56),
        "blue_table": ("table", 3, "#e8f1fa", 28, 62),
        "rose_cards": ("inline", 3, "#f8e9e8", 26, 65),
    },
    "validation": {
        "linen_table": ("table", 2, "#f5ece1", 32, 43),
        "slate_cards": ("inline", 2, "#eaedf0", 30, 72),
    },
    "test": {
        "violet_labels": ("split", 2, "#f3edfa", 32, 42),
        "ivory_table": ("table", 3, "#faf7e7", 31, 75),
        "orange_reordered": ("reordered", 3, "#faeee0", 28, 52),
    },
}
EFFECTS = ("clean", "blur", "glare", "tilt", "combined")
WIDTH, HEIGHT = 980, 675
DOSAGES = ("1 錠", "半錠", "1/2 錠", "2.5 mL", "2 粒", "0.25 錠", "3 mL")
FREQUENCIES = ("每日一次", "每日兩次", "一天三次", "每日 4 次")
FIELDS = ("藥品名稱", "每次劑量", "服用頻率")


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def render(template, template_index, document, font_path, rng):
    layout, row_count, paper, size, left = template
    image = Image.new("RGB", (WIDTH, HEIGHT), "#ece9e3")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((23, 22, WIDTH - 24, HEIGHT - 24), radius=15,
                           fill=paper, outline="#c6c4be", width=2)
    font = ImageFont.truetype(str(font_path), size + rng.randint(-2, 2))
    title = ImageFont.truetype(str(font_path), size + 5)
    labels = []
    medications = [[f"虛構試樣 {template_index:02d}{document:02d}{row:02d}",
                    rng.choice(DOSAGES), rng.choice(FREQUENCIES)]
                   for row in range(1, row_count + 1)]

    def add(x, y, value, typeface=font):
        draw.text((x, y), value, font=typeface, fill="#233342")
        x0, y0, x1, y1 = draw.textbbox((x, y), value, font=typeface)
        labels.append((value, (x0 - 4, y0 - 4, x1 + 4, y1 + 4)))

    add(left, 42, "合成藥袋｜僅供辨識測試", title)
    draw.line((left, 106, WIDTH - left, 106), fill="#a8b0b5", width=2)
    y = 122 + rng.randrange(12)
    if layout == "table":
        columns = (left, left + 340, left + 630)
        for offset, row in enumerate([FIELDS, *medications]):
            for x, value in zip(columns, row):
                add(x, y, value)
            y += 75 if offset == 0 else 64
    else:
        for row in medications:
            order = (0, 2, 1) if layout == "reordered" else (0, 1, 2)
            for index in order:
                if layout == "split":
                    add(left, y, FIELDS[index])
                    add(left + 260, y, row[index])
                else:
                    add(left, y, f"{FIELDS[index]}：{row[index]}")
                y += 43
            y += 19
    add(left, 607, "虛構內容　不可用於服藥")
    return image, labels, medications


def augment(image, effect, rng):
    angle = 0
    if effect in ("glare", "combined"):
        center = rng.randint(120, 680)
        width = rng.randint(65, 130)
        glare = Image.new("L", (WIDTH, HEIGHT))
        draw = ImageDraw.Draw(glare)
        draw.polygon([(center - width, 0), (center + width, 0),
                      (center + width + 260, HEIGHT), (center - width + 260, HEIGHT)],
                     fill=rng.randint(155, 228))
        image = Image.composite(Image.new("RGB", image.size, "#fffefa"), image,
                                glare.filter(ImageFilter.GaussianBlur(37)))
    if effect in ("tilt", "combined"):
        angle = rng.choice((-1, 1)) * rng.uniform(4, 10)
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC,
                             expand=True, fillcolor="#ece9e3")
    if effect in ("blur", "combined"):
        image = image.filter(ImageFilter.GaussianBlur(rng.uniform(1.4, 2.7)))
    return image, angle


def transform_box(box, size, angle):
    x0, y0, x1, y1 = box
    cos = math.cos(math.radians(angle))
    sin = math.sin(math.radians(angle))
    points = []
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        x, y = x - WIDTH / 2, y - HEIGHT / 2
        points.append([round(x * cos + y * sin + size[0] / 2),
                       round(-x * sin + y * cos + size[1] / 2)])
    return points


def generate(root, font, documents, seed):
    # A fresh directory prevents stale files from leaking into a rerun.
    root.mkdir(parents=True, exist_ok=False)
    manifest = {"seed": seed, "font_sha256": sha256(font.read_bytes()).hexdigest(),
                "documents_per_template": documents, "splits": {}}
    template_index = 0
    seen_images = set()
    for split, templates in TEMPLATES.items():
        directory = root / split
        (directory / "images").mkdir(parents=True)
        (directory / "crops").mkdir()
        entries, expected, detection, recognition = [], {}, [], []
        for family, template in templates.items():
            template_index += 1
            for number in range(1, documents + 1):
                document = f"{family}-{number:03d}"
                original, labels, medications = render(
                    template, template_index, number, font, random.Random(f"{seed}:{document}"))
                for effect in EFFECTS:
                    name = f"{document}-{effect}.png"
                    image, angle = augment(original, effect, random.Random(f"{seed}:{name}"))
                    path = directory / "images" / name
                    image.save(path)
                    digest = sha256(path.read_bytes()).hexdigest()
                    if digest in seen_images:
                        raise ValueError(f"Duplicate image: {name}")
                    seen_images.add(digest)
                    boxes = []
                    for index, (label, bounds) in enumerate(labels):
                        points = transform_box(bounds, image.size, angle)
                        if not all(0 <= x < image.width and 0 <= y < image.height for x, y in points):
                            raise ValueError(f"Annotation out of bounds: {name}")
                        boxes.append({"transcription": label, "points": points})
                        crop = f"crops/{path.stem}-{index:02d}.png"
                        x0, y0, x1, y1 = bounds
                        order = (0, 3, 2, 1)  # Pillow QUAD expects TL, BL, BR, TR.
                        quad = tuple(value for corner in order for value in points[corner])
                        image.transform((x1 - x0, y1 - y0), Image.Transform.QUAD, quad,
                                        resample=Image.Resampling.BICUBIC).save(directory / crop)
                        recognition.append(f"{crop}\t{label}")
                    detection.append(f"images/{name}\t{json.dumps(boxes, ensure_ascii=False)}")
                    expected[name] = medications
                    entries.append({"image": name, "template": family, "document": document,
                                    "effect": effect, "angle": round(angle, 4), "sha256": digest})
        (directory / "det_labels.txt").write_text("\n".join(detection) + "\n", encoding="utf-8")
        (directory / "rec_labels.txt").write_text("\n".join(recognition) + "\n", encoding="utf-8")
        write_json(directory / "expected_fields.json", expected)
        annotations = ("det_labels.txt", "rec_labels.txt", "expected_fields.json")
        manifest["splits"][split] = {
            "images": entries, "crops": len(recognition),
            "annotation_sha256": {
                name: sha256((directory / name).read_bytes()).hexdigest() for name in annotations
            },
        }
    write_json(root / "manifest.json", manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--documents-per-template", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20261129)
    args = parser.parse_args()
    if args.documents_per_template < 1:
        parser.error("--documents-per-template must be positive")
    generate(args.output_dir, args.font, args.documents_per_template, args.seed)
