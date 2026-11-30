"""FSRCNN mouth upscaling and the keep-the-photo mask used by the chat avatar's Wav2Lip worker.

Needs torch (and cv2 for the mask); run with the Wav2Lip environment to cover everything:
    Wav2Lip/.venv/bin/python -m pytest tests/test_fsrcnn.py
"""

from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")

MODEL = Path(__file__).resolve().parents[1] / "Wav2Lip" / "models" / "FSRCNN_x2.pb"
needs_model = pytest.mark.skipif(not MODEL.is_file(), reason="FSRCNN_x2.pb is not downloaded")


def _pattern(size: int) -> np.ndarray:
    y, x = np.mgrid[0:size, 0:size].astype(np.float32) / size
    return (0.5 + 0.25 * np.sin(40 * x * x + 30 * y) + 0.2 * ((x - 0.5) ** 2 + (y - 0.5) ** 2 < 0.08)).clip(0, 1).astype(np.float32)


@needs_model
def test_reads_the_weights_from_the_frozen_graph():
    from app.avatar.fsrcnn import FSRCNN, read_constants

    constants = read_constants(MODEL)
    assert constants["f1"].shape == (5, 5, 1, 56)
    assert constants["f8"].shape == (1, 1, 56, 4)
    assert constants["alpha7"].shape == (56,)
    assert FSRCNN(MODEL).scale == 2


@needs_model
def test_rebuilds_detail_better_than_bicubic():
    from torch.nn import functional as F
    from app.avatar.fsrcnn import FSRCNN

    model = FSRCNN(MODEL).eval()
    sharp = torch.from_numpy(_pattern(192))[None, None]
    small = F.avg_pool2d(sharp, 2)
    with torch.no_grad():
        rebuilt = model(small).clamp(0, 1)
    bicubic = F.interpolate(small, scale_factor=2, mode="bicubic", align_corners=False).clamp(0, 1)

    def error(image):
        return float(((image - sharp)[..., 8:-8, 8:-8] ** 2).mean())

    assert rebuilt.shape == sharp.shape
    assert error(rebuilt) < error(bicubic)


@needs_model
def test_upscale_keeps_the_colour():
    from app.avatar.fsrcnn import FSRCNN, upscale_bgr

    model = FSRCNN(MODEL).eval()
    luma = torch.from_numpy(_pattern(48))[None, None]
    skin = torch.cat([luma * 0.70, luma * 0.80, luma * 0.95], dim=1)  # B, G, R
    with torch.no_grad():
        result = upscale_bgr(model, skin)
    assert result.shape == (1, 3, 96, 96)
    inner = result[..., 6:-6, 6:-6]
    # Same luma change on all channels: the red-minus-blue difference follows the input, not the model.
    bicubic = torch.nn.functional.interpolate(skin, scale_factor=2, mode="bicubic", align_corners=False)[..., 6:-6, 6:-6]
    assert torch.allclose(inner[:, 2] - inner[:, 0], bicubic[:, 2] - bicubic[:, 0], atol=0.02)


def test_moved_mask_keeps_the_photo_where_the_mouth_did_not_change():
    pytest.importorskip("cv2")
    from app.avatar.wav2lip_worker import _blend_face, _moved_mask

    photo = np.full((200, 160, 3), 150, np.uint8)
    photo[::2] += 20  # fine texture that a generated face would blur away
    generated = np.full_like(photo, 160)
    generated[130:170, 50:110] = 60  # an open mouth
    moved = _moved_mask(photo, generated)
    assert moved.shape == (50, 40)
    assert moved[150 // 4, 80 // 4] > 0.9  # the mouth
    assert moved[100 // 4, 20 // 4] < 0.05  # a cheek
    blended = _blend_face(photo, generated, moved)
    assert np.array_equal(blended[95:105, 15:25], photo[95:105, 15:25])
    assert abs(int(blended[150, 80, 0]) - 60) < 15
    # The mask fades out over a few frames instead of switching off at once.
    assert _moved_mask(photo, photo, moved)[150 // 4, 80 // 4] > 0.6
