"""Compare two fixed preprocessing paths without annotation input."""
from PIL import Image, ImageFilter, ImageOps


def variants(image):
    image = image.convert("RGB")
    scale = min(2., max(1., 1250/max(image.size)))
    up = image.resize(tuple(round(s*scale) for s in image.size), Image.Resampling.BICUBIC)
    return {
        "upscale": up,
        "contrast_sharp": ImageOps.autocontrast(ImageOps.grayscale(up), cutoff=1).convert("RGB")
            .filter(ImageFilter.UnsharpMask(radius=1.25, percent=110, threshold=3)),
    }
