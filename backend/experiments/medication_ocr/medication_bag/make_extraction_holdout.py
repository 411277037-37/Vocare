"""Render a fixed synthetic medication-bag holdout without using extraction rules."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Independent of the stage-three training templates and the five development photos.
# Each tuple contains the printed layout, rotation angle, and hand-authored reference.
CASES = {
    "01_margin_card": ([
        [(28, "藥名"), (170, "晴河舒 20mg/mL"), (650, "總量 1 瓶")],
        [(28, "使用方法"), (170, "每天三次，每次 3 mL，共 5 天")],
    ], 0, [["晴河舒", "3 mL", "每天三次"]]),
    "02_two_sections": ([
        [(40, "藥品名稱：銀雲錠"), (670, "總量 12 錠")],
        [(40, "用法：每次 1 錠，每早一次")],
        [(40, "藥品名稱：青鷺噴劑"), (670, "總量 1 盒")],
        [(40, "用法：每晚使用，每次 3 噴")],
    ], 0, [["銀雲錠", "1 錠", "每早一次"], ["青鷺噴劑", "3 噴", "每晚"]]),
    "03_wide_table": ([
        [(40, "藥名"), (360, "每次用量"), (665, "服用次數")],
        [(40, "望野軟膠囊"), (360, "2 粒"), (665, "每日三次")],
        [(40, "白楠錠"), (665, "每日一次")],
    ], -6, [["望野軟膠囊", "2 粒", "每日三次"], ["白楠錠", None, "每日一次"]]),
    "04_blank_options": ([
        [(40, "藥名：＿＿＿＿")],
        [(40, "用法：□早晚各一次 □每日兩次"), (690, "每次＿＿粒")],
        [(40, "總量：＿＿包")],
    ], 2, []),
    "05_non_drug": ([
        [(40, "藥名：海岸潔膚露")],
        [(40, "用法：每次適量，立即使用")],
        [(40, "非藥物品項")],
    ], 0, []),
    "06_details_only": ([
        [(28, "藥名"), (170, "輕帆噴劑 10mcg/puff")],
        [(28, "用法"), (170, "需要時使用")],
        [(28, "總量"), (170, "1 盒")],
    ], 0, [["輕帆噴劑", None, None]]),
    "07_two_names_no_pairing": ([
        [(28, "藥名"), (170, "暮石錠")],
        [(170, "晨岬錠")],
        [(28, "用法"), (170, "每天一次，每次 2 錠")],
    ], 0, []),
    "08_inline_bag": ([
        [(40, "藥名：雨港滴劑")],
        [(40, "用法：每晚睡前使用，每次 4 滴")],
        [(40, "總量：15 mL")],
    ], 4, [["雨港滴劑", "4 滴", "每晚睡前"]]),
    "09_hospital_type": ([
        [(34, "藥品名稱"), (215, "藍山平膜衣錠 30 mg")],
        [(34, "服用方法"), (215, "每日兩次，每次 1 粒")],
        [(34, "用途"), (215, "合成示例")],
    ], 0, [["藍山平膜衣錠", "1 粒", "每日兩次"]]),
}


FINAL_CASES = {
    "01_narrow_print": ([
        [(43, "藥名：星礁噴劑 20mcg/puff")],
        [(43, "使用方法每晚睡前使用；每次 2 噴")],
        [(43, "總量：1 盒")],
    ], 0, [["星礁噴劑", "2 噴", "每晚睡前"]]),
    "02_side_label": ([
        [(58, "藥名"), (207, "雪岬錠 25mg")],
        [(58, "服用方法　每天三次，每次 2 錠")],
    ], 3, [["雪岬錠", "2 錠", "每天三次"]]),
    "03_stacked_dual": ([
        [(40, "藥品名稱：微舟膠囊")],
        [(40, "用法每日兩次，每次 1 粒")],
        [(40, "藥品名稱：南汐滴劑")],
        [(40, "用法：每次 2 滴，每晚使用")],
    ], 0, [["微舟膠囊", "1 粒", "每日兩次"], ["南汐滴劑", "2 滴", "每晚"]]),
    "04_ambiguous_amount": ([
        [(32, "藥名：晨堤錠")],
        [(32, "用法：每天兩次，每次 1 至 2 錠")],
    ], 0, [["晨堤錠", None, "每天兩次"]]),
    "05_blank_card": ([
        [(53, "藥名：＿＿＿＿")],
        [(53, "用法每日＿＿次，每次＿＿粒")],
    ], 0, []),
    "06_non_drug_sachet": ([
        [(70, "藥名：暖沙潔膚露")],
        [(70, "使用方法每次適量")],
        [(70, "非藥物品項")],
    ], 0, []),
    "07_printed_slots": ([
        [(43, "藥名")],
        [(43, "用法　□每日一次、□每天兩次")],
        [(43, "規格：＿＿mg")],
    ], 0, []),
    "08_tilted_table": ([
        [(33, "藥名"), (375, "每次劑量"), (663, "服用頻率")],
        [(33, "晴橋粒"), (375, "3 粒"), (663, "每天兩次")],
        [(33, "霧岩錠"), (663, "每日一次")],
    ], -5, [["晴橋粒", "3 粒", "每天兩次"], ["霧岩錠", None, "每日一次"]]),
    "09_scope_boundary": ([
        [(25, "藥名：錦澤錠"), (535, "總量 12 錠")],
        [(25, "用法：每早一次，每次 2 錠")],
        [(25, "警語：每次 3 錠可能引起不適")],
    ], 0, [["錦澤錠", "2 錠", "每早一次"]]),
    "10_strength_and_duration": ([
        [(54, "藥名：青棠口服液 5mg/mL")],
        [(54, "用法：需要時使用")],
        [(54, "總量：30 mL，療程 3 天")],
    ], 0, [["青棠口服液", None, None]]),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--suite", choices=("previous", "final"), default="previous")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=False)
    font = ImageFont.truetype(str(args.font), 33)
    expected = {}
    cases = FINAL_CASES if args.suite == "final" else CASES
    for stem, (rows, angle, truth) in cases.items():
        image = Image.new("RGB", (1010, 160 + 65 * len(rows)), "#faf7ef")
        draw = ImageDraw.Draw(image)
        draw.text((30, 18), "合成藥袋｜僅供辨識測試", font=font, fill="#334455")
        for row_index, row in enumerate(rows):
            for x, text in row:
                draw.text((x, 82 + 65 * row_index), text, font=font, fill="#172331")
        name = f"{stem}.png"
        image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True,
                     fillcolor="#faf7ef").save(args.output_dir / name)
        expected[name] = truth
    (args.output_dir / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
