"""New synthetic originals for capture-quality development and validation."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from PIL import ImageFilter
from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.generate import (
    LAYOUTS, render, photo_variant, write_json,
)


def generate(root):
    root.mkdir(parents=True)
    fonts=((Path("/System/Library/Fonts/STHeiti Medium.ttc"),0),
           (Path("/System/Library/Fonts/Supplemental/Songti.ttc"),2))
    manifest=[]
    for split,offset in (("development", 50), ("validation", 90)):
        for i,(layout,*_) in enumerate(LAYOUTS):
            doc=f"quality-{split}-{layout}"
            image,_,rows=render(i, offset+i, fonts, Random(doc))
            for effect in ("clean","blur","low_resolution","cropped"):
                ident=f"{doc}-{effect}"
                if effect=="cropped":
                    frame=image.crop((146,88,890,575))
                elif effect=="blur":
                    frame=image.filter(ImageFilter.GaussianBlur(1.35 if i%2==0 else 2.4))
                else:
                    frame,_=photo_variant(image,effect,Random(ident))
                path=root/f"{ident}.jpg"
                frame.save(path,quality=90)
                manifest.append({"id":ident,"document":doc,"split":split,"effect":effect,"layout":layout,
                                 "sha256":sha256(path.read_bytes()).hexdigest(),"fields":rows})
    write_json(root/"manifest.json",manifest)


if __name__=="__main__":
    parser=ArgumentParser()
    parser.add_argument("root",type=Path)
    generate(parser.parse_args().root)
