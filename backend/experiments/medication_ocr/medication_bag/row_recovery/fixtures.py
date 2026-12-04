"""Create new documents for row recovery, distinct from previous OCR experiments."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from random import Random

from PIL import ImageDraw, ImageFont
from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.generate import (
    FIELDS, paper_surface, write_json,
)

LAYOUTS = ("parallel", "matrix", "offset_cards", "stacked_pairs")
LABELS = dict(zip(FIELDS, ("藥名","藥品規格","單次劑量","頻率","途徑","療程天數","藥品總量")))


def generate(root):
    root.mkdir(parents=True)
    font_path = "/System/Library/Fonts/STHeiti Medium.ttc"
    title, font = (ImageFont.truetype(font_path,size) for size in (40,26))
    manifest=[]
    for split in ("development","validation"):
        for j,layout in enumerate(LAYOUTS):
            for n in range(2):
                ident=f"rows-{split}-{layout}-{n}"
                image=paper_surface(Random(ident),("#faf6eb","#f3f7fa","#f6eced","#eef5e9")[j])
                draw=ImageDraw.Draw(image)
                draw.text((58,48),"用藥藥袋",font=title,fill="#20383c")
                draw.text((64,116),f"虛構藥袋｜DEMO-{split[:3].upper()}-{j}{n}",font=font,fill="#20383c")
                rows=[]
                regions=[]
                def line(x,y,text,row,keys):
                    draw.text((x,y),text,font=font,fill="#20383c")
                    regions.append({"box":draw.textbbox((x,y),text,font=font),"text":text,"row":row,"keys":keys})
                for row in range(2):
                    name=("試樣松澤錠","試樣星弦粒","試樣岑谷錠","試樣棠川粒")[j]
                    dose=1+(n+row)%2
                    unit="粒" if j%2 else "錠"
                    days=5+n
                    fields=dict(zip(FIELDS,(name,f"{(row+1)*5+n} mg",f"{dose} {unit}","每日兩次","口服",f"{days} 天",f"{2*dose*days} {unit}")))
                    rows.append(fields)
                    columns=j in (0,2)
                    x=65+(425*row if columns else 32*row)
                    y=182+(56*row if j==2 else 0) if columns else 170+205*row
                    draw.rounded_rectangle((x-10,y-7,x+(410 if columns else 827),
                                           y+(349 if columns else 177)),radius=9,outline="#918f84",width=2)
                    if columns:
                        packs=(("name",),("strength",),("dosage",),("frequency",),("route",),("duration","quantity"))
                        for k,keys in enumerate(packs):
                            text=" ｜ ".join(f"{LABELS[key]}：{fields[key]}" for key in keys)
                            line(x,y+12+k*48,text,row,keys)
                    else:
                        packs=(("name","strength"),("dosage","frequency"),("route","duration","quantity"))
                        if j==3:
                            packs=(packs[0],packs[2],packs[1])
                        for k,keys in enumerate(packs):
                            text=" ｜ ".join(f"{LABELS[key]}：{fields[key]}" for key in keys)
                            line(x,y+12+k*48,text,row,keys)
                draw.text((65,613),"合成資料｜請勿用於服藥",font=font,fill="#743434")
                for effect in ("clean","blur","cropped"):
                    from PIL import ImageFilter
                    sample=f"{ident}-{effect}"
                    frame=image
                    labels=regions
                    if effect=="blur":
                        frame=image.filter(ImageFilter.GaussianBlur(1.25))
                    if effect=="cropped":
                        frame=image.crop((42,96,910,580))
                        labels=[{**a,"box":[a["box"][0]-42,a["box"][1]-96,a["box"][2]-42,a["box"][3]-96]}
                            for a in regions if a["box"][0]>=42 and a["box"][2]<=910 and a["box"][1]>=96 and a["box"][3]<=580]
                    path=root/(sample+".jpg")
                    frame.save(path,quality=91)
                    manifest.append({"id":sample,"document":ident,"split":split,"effect":effect,"layout":layout,
                      "fields":rows,"regions":labels,"sha256":sha256(path.read_bytes()).hexdigest()})
    write_json(root/"manifest.json",manifest)


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    generate(parser.parse_args().root)
