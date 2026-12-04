"""Generate fictional Traditional Chinese medication labels and OCR annotations."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SAMPLES = {
    "clean": (
        "合成藥袋｜辨識測試",
        "藥品名稱：虛構測試品甲 A-01",
        "每次劑量：半錠（0.5 錠）",
        "服用頻率：每日三次",
        "使用方式：飯後",
        "本影像僅供測試，不可用於服藥",
    ),
    "soft": (
        "合成藥袋｜辨識測試",
        "藥品名稱：虛構測試品乙 B-02",
        "每次劑量：2.5 mL",
        "服用頻率：每日兩次",
        "標示用語：睡前",
        "本影像僅供測試，不可用於服藥",
    ),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True, help="Local Traditional Chinese font")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    crops = args.output_dir / "crops"
    crops.mkdir(exist_ok=True)
    font = ImageFont.truetype(str(args.font), 46)
    det_labels = []
    rec_labels = []
    for sample, lines in SAMPLES.items():
        image = Image.new("RGB", (1050, 540), "#fcfaf4")
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((18, 18, 1032, 522), radius=22, outline="#adbac2", width=3)
        boxes = []
        for index, line in enumerate(lines):
            origin = (64, 53 + 72 * index)
            left, top, right, bottom = draw.textbbox(origin, line, font=font)
            draw.text(origin, line, font=font, fill="#57616b" if sample == "soft" else "#182735")
            boxes.append({
                "transcription": line,
                "points": [[left, top], [right, top], [right, bottom], [left, bottom]],
            })
        if sample == "soft":
            image = image.filter(ImageFilter.GaussianBlur(1.9))
        name = sample + ".png"
        image.save(args.output_dir / name)
        det_labels.append(f"{name}\t{json.dumps(boxes, ensure_ascii=False)}")
        for index, box in enumerate(boxes):
            (left, top), _, (right, bottom), _ = box["points"]
            crop_path = Path("crops") / f"{sample}_{index}.png"
            image.crop((left - 4, top - 4, right + 4, bottom + 4)).save(args.output_dir / crop_path)
            rec_labels.append(f"{crop_path.as_posix()}\t{box['transcription']}")

    for name, labels in (("det_labels.txt", det_labels), ("rec_labels.txt", rec_labels)):
        (args.output_dir / name).write_text("\n".join(labels) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
