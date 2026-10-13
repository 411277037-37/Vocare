from __future__ import annotations

import hashlib
import os
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MIME_BY_FORMAT = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
EXT_BY_FORMAT = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


class InvalidMemoryImage(ValueError):
    pass


class MemoryImageTooLarge(InvalidMemoryImage):
    pass


@dataclass(frozen=True)
class NormalizedMemoryImage:
    path: Path
    mime_type: str
    extension: str
    size_bytes: int
    width: int
    height: int
    sha256: str


def normalize_memory_image(source: Path, declared_mime: str, *, max_pixels: int, max_dimension: int) -> NormalizedMemoryImage:
    output_path: Path | None = None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source) as probe:
                actual_format = (probe.format or "").upper()
                if actual_format not in MIME_BY_FORMAT or MIME_BY_FORMAT[actual_format] != declared_mime:
                    raise InvalidMemoryImage("圖片格式與 Content-Type 不符")
                if probe.width * probe.height > max_pixels:
                    raise InvalidMemoryImage("圖片像素超過允許上限")
                probe.verify()
            with Image.open(source) as decoded:
                image = ImageOps.exif_transpose(decoded)
                image.load()
                if image.width * image.height > max_pixels:
                    raise InvalidMemoryImage("圖片像素超過允許上限")
                image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
                actual_format = (decoded.format or "").upper()
                if actual_format == "JPEG":
                    image = image.convert("RGB")
                descriptor, filename = tempfile.mkstemp(prefix="vocare-memory-normalized-", suffix="." + EXT_BY_FORMAT[actual_format])
                os.close(descriptor)
                output_path = Path(filename)
                save_args = {"format": actual_format}
                if actual_format == "JPEG": save_args.update(quality=89, optimize=True)
                elif actual_format == "PNG": save_args.update(optimize=True)
                else: save_args.update(quality=89, method=4)
                image.save(output_path, **save_args)
        digest = hashlib.sha256()
        size = 0
        with output_path.open("rb") as stored:
            for chunk in iter(lambda: stored.read(1024 * 1024), b""):
                size += len(chunk); digest.update(chunk)
        return NormalizedMemoryImage(output_path, MIME_BY_FORMAT[actual_format], EXT_BY_FORMAT[actual_format], size, image.width, image.height, digest.hexdigest())
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        if output_path:
            output_path.unlink(missing_ok=True)
        raise InvalidMemoryImage("無法解析圖片") from exc
    except Exception:
        if output_path:
            output_path.unlink(missing_ok=True)
        raise
