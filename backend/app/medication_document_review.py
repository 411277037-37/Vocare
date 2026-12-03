"""Local, opt-in bridge from the existing scan request to the OCR experiment."""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from PIL import Image, ImageOps
from pydantic import ValidationError

from app.config import settings
from app.medication_ai import validate_image_data_url
from app.schemas import MedicationDocumentDraft

_SLOT = BoundedSemaphore(1)
_ROOT = Path(__file__).resolve().parents[2]


class DraftUnavailable(RuntimeError):
    pass


def _prepare_image(data_url: str, destination: Path) -> None:
    data = base64.b64decode(validate_image_data_url(data_url).split(",", 1)[1], validate=True)
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width * source.height > 16_000_000 or getattr(source, "n_frames", 1) != 1:
                raise ValueError("請選擇單張照片並縮小尺寸")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((2400, 2400))
            image.save(destination, format="PNG")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("照片無法讀取，請重新拍攝") from exc


def analyze_document_draft(data_url: str) -> MedicationDocumentDraft:
    python, det, rec = (settings.medication_draft_python, settings.medication_draft_det_model,
                        settings.medication_draft_rec_model)
    paths = [Path(value) for value in (python, det, rec)]
    if (not all(path.is_absolute() for path in paths) or not paths[0].is_file()
            or not all(path.is_dir() for path in paths[1:])):
        raise DraftUnavailable("本機文件辨識模型尚未配置，可改用手動核對")
    if not _SLOT.acquire(blocking=False):
        raise DraftUnavailable("本機文件辨識忙碌，請稍後再試")
    try:
        with TemporaryDirectory(prefix="vocare-document-draft-") as directory:
            image = Path(directory, "document.png")
            output = Path(directory, "draft.json")
            _prepare_image(data_url, image)
            try:
                subprocess.run(
                    [python, "-B", "-m", "backend.app.medication_document_worker",
                     str(image), str(output), det, rec],
                    cwd=_ROOT, check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return MedicationDocumentDraft.model_validate_json(output.read_bytes())
            except (OSError, subprocess.SubprocessError, ValidationError) as exc:
                raise DraftUnavailable("文件辨識暫時無法完成，請重拍或改用手動核對") from exc
    finally:
        _SLOT.release()
