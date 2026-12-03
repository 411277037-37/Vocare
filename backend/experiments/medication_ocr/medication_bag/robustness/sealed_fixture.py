"""Generate eight independently composed original documents, never used for rule edits."""
import argparse
import json
from pathlib import Path
from random import Random

from PIL import ImageDraw, ImageFont

from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.generate import (
    FIELDS, paper_surface, photo_variant, polygon,
)

LAYOUTS = ("reverse_table", "staggered_cards", "narrow_receipt", "offset_blocks")
LABELS = dict(zip(FIELDS, ("藥名","藥品規格","單次劑量","頻率","途徑","療程天數","藥品總量")))


def generate(root):
    (root/"images").mkdir(parents=True)
    (root/"annotations").mkdir()
    font_path = "/System/Library/Fonts/STHeiti Medium.ttc"
    font = ImageFont.truetype(font_path,23)
    heading = ImageFont.truetype(font_path,35)
    listing = []
    for layout_id,layout in enumerate(LAYOUTS):
        for n in range(2):
            doc = f"{layout}-{n+1:02d}"
            rng = Random(doc)
            image = paper_surface(rng, ("#f3f3e7","#f5edf1","#e9f0eb","#eef0f7")[layout_id])
            draw = ImageDraw.Draw(image)
            labels = []
            names = ("試樣澤蕨帆","試樣銀畦杉","試樣雨蕎竹","試樣漱石絹","試樣汀棠瓷","試樣鐘葉序","試樣映嶺紙","試樣原芃頁")
            meds = []
            for row in range(2):
                dose = 1 + ((row+n)%2)
                days = 4 + n + layout_id
                meds.append(dict(zip(FIELDS, (names[layout_id*2+n],f"{(row+1)*4+n} mg",f"{dose} 錠",
                    "每日兩次","口服",f"{days} 天",f"{dose*2*days} 錠"))))
            def add(x,y,text,face=font):
                draw.text((x,y),text,font=face,fill="#203a42")
                labels.append((text,draw.textbbox((x,y),text,font=face)))
            add(78,54,"用藥藥袋",heading)
            add(79,109,f"合成樣本｜序號 DEMO-{layout_id+1}{n+1}")
            if layout == "reverse_table":
                order = ("name","duration","route","frequency","strength","dosage","quantity")
                cols = (64,253,368,459,590,715,830)
                draw.rectangle((48,182,926,240),fill="#d8dfce")
                for x,key in zip(cols,order):
                    add(x,200,LABELS[key])
                for i,med in enumerate(meds):
                    for x,key in zip(cols,order):
                        add(x,263+78*i,med[key])
            elif layout == "staggered_cards":
                for i,med in enumerate(meds):
                    x,y = 66+i*426,166+i*52
                    draw.rounded_rectangle((x-12,y-8,x+391,y+337),radius=13,outline="#70887c",width=3)
                    for j,key in enumerate(FIELDS):
                        add(x,y+44*j,LABELS[key])
                        add(x+156,y+44*j,med[key])
            elif layout == "narrow_receipt":
                for i,med in enumerate(meds):
                    y = 168+i*210
                    draw.line((165,y-9,665,y-9),fill="#60756b",width=2)
                    for j,key in enumerate(FIELDS):
                        add(193,y+27*j,f"{LABELS[key]}：{med[key]}")
            else:
                for i,med in enumerate(meds):
                    x,y=76+i*32,167+i*191
                    draw.rectangle((x-10,y-4,900,y+148),outline="#718596",width=2)
                    for j,key in enumerate(FIELDS):
                        add(x+(j%3)*253,y+(j//3)*45,f"{LABELS[key]}：{med[key]}")
            add(70,614,"虛構資料｜不可作為用藥依據")
            for effect in ("clean","blur","low_resolution"):
                ident=f"{doc}-{effect}"
                frame,ang=photo_variant(image,effect,Random(ident))
                out=root/"images"/f"{ident}.jpg"
                frame.save(out,quality=93)
                (root/"annotations"/f"{ident}.json").write_text(json.dumps({"layout":layout,"effect":effect,
                    "medications":[{"fields":m} for m in meds],"regions":[{"transcription":text,
                    "points":polygon(box,frame,effect,ang)} for text,box in labels]},ensure_ascii=False))
                listing.append(str(out.resolve()))
    (root/"images.txt").write_text("\n".join(listing)+"\n")


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    generate(p.parse_args().directory)
