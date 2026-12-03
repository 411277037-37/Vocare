"""Build de novo synthetic documents with exact, visually checkable crop references."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

KEYS=("name","strength","dosage","frequency","route","duration","quantity")
LABELS=dict(zip(KEYS,("藥品名稱","規格","每次劑量","服用頻率","給藥途徑","處方天數","總量")))
TYPES={"medication_bag":("藥袋",("name","dosage","frequency")),
       "medication_list":("用藥清單",("name","strength","dosage","frequency","quantity")),
       "prescription":("門診處方箋",KEYS)}
QUALITY=("clean","blur","low_resolution")
NAMES={"validation":("霧桂絹","青礫棠","松岫羽","雲磯穗","雪汀梨","竹灘禾"),
       "sealed":("柚嵐汀","桐硯荻","靈澗穗","青漪楝","弦汀箬","錦樺帆")}


def make(root,split):
    root.mkdir(parents=True)
    font_source=Path("/System/Library/Fonts/STHeiti Medium.ttc")
    serif=Path("/System/Library/Fonts/Supplemental/Songti.ttc")
    specs=[]
    for i,(kind,(title,keys)) in enumerate(TYPES.items()):
        for n in range(2):
            ordinal=i*2+n
            # The sealed composition independently changes column order, typeface,
            # spacing, canvas, heading position and document text.
            is_sealed=split=="sealed"
            width,height=(1250,610) if is_sealed else (1160,540)
            canvas=Image.new("RGB",(width,height),"#f9f4e8" if is_sealed else "#f2f7f7")
            draw=ImageDraw.Draw(canvas)
            font=ImageFont.truetype(str(serif if is_sealed else font_source),27,index=2 if is_sealed else 0)
            header=ImageFont.truetype(str(font_source),38,index=0)
            rows=[]; regions=[]
            def add(x,y,text,role="context",face=font):
                draw.text((x,y),text,font=face,fill="#183342")
                regions.append({"text":text,"role":role,"rect":draw.textbbox((x,y),text,font=face)})
            draw.rectangle((18,18,width-19,height-19),outline="#8b9ca0",width=2)
            add(72 if is_sealed else 48,40,title,face=header)
            add(700 if is_sealed else 647,52,"虛構測試｜僅供開發")
            add(72 if is_sealed else 48,111,f"虛構單號：{split.upper()}-{ordinal:02}")
            if kind=="prescription":
                add(660,111,"開立日期：2026/12/03")
            if is_sealed:
                order=tuple(keys[index] for index in [0,*reversed(range(1,len(keys)))])
                start=74
                y_header=193
            else:
                order=keys; start=52; y_header=162
            if len(order)==7:
                cols=[start+v for v in (0,219,346,484,638,775,943)]
            elif len(order)==5:
                cols=[start+v for v in (0,232,430,630,857)]
            else:
                cols=[start+v for v in (0,374,710)]
            draw.rectangle((start-10,y_header-8,width-65,y_header+41),fill="#e6e6da" if is_sealed else "#deeeee")
            for x,key in zip(cols,order):
                add(x,y_header,LABELS[key])
            for j in range(2):
                name="試樣"+NAMES[split][ordinal]
                unit="錠" if ordinal%2==0 else "粒"
                dose=1+j
                days=5+n+j
                full=dict(zip(KEYS,(name,f"{4+n+6*j} mg",f"{dose} {unit}",
                                     "每日兩次" if kind!="prescription" else "BID","口服",f"{days} 天",f"{days*dose*2} {unit}")))
                rows.append({k:full[k] if k in keys else None for k in KEYS})
                y=y_header+60+j*(75 if is_sealed else 66)
                for x,key in zip(cols,order):
                    add(x,y,full[key],key)
                draw.line((start-8,y+43,width-65,y+43),fill="#aeb8bc")
            add(72,height-65,"本照片為合成文件｜不可作為用藥依據")
            for effect in QUALITY:
                name=f"{split}-{kind}-{n+1}-{effect}.png"
                image=canvas
                if effect=="blur":
                    image=canvas.filter(ImageFilter.GaussianBlur(1.6 if n else 1.15))
                if effect=="low_resolution":
                    image=canvas.resize((round(width*.48),round(height*.48)),Image.Resampling.LANCZOS)
                image.save(root/name)
                scaled=[]
                for line in regions:
                    x1,y1,x2,y2=line["rect"]
                    scaled.append({**line,"rect":[round(x1*image.width/width),round(y1*image.height/height),
                                                 round(x2*image.width/width),round(y2*image.height/height)]})
                specs.append({"file":name,"kind":kind,"quality":effect,"rows":rows,"regions":scaled,
                              "sha256":sha256((root/name).read_bytes()).hexdigest()})
    (root/"manifest.json").write_text(json.dumps(specs,ensure_ascii=False,indent=2))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("split",choices=("validation","sealed"))
    p.add_argument("root",type=Path)
    a=p.parse_args()
    make(a.root,a.split)
