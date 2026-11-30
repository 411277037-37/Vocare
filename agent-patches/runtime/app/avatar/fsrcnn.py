"""FSRCNN x2 super-resolution for Wav2Lip's 96 px mouth, run with torch in the Wav2Lip environment.

The model file is Saafke/FSRCNN_Tensorflow's models/FSRCNN_x2.pb (Apache-2.0, about 40 KB). OpenCV's
own loader for it (dnn_superres) is not in the installed opencv build, and OpenCV 5.0's TensorFlow
importer rejects its DepthToSpace layer, so the weights are read straight from the file here: they are
the graph's Const tensors f1..f8, b1..b8 and alpha1..alpha7.
"""

from pathlib import Path
import struct

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F


def _varint(data: bytes, index: int) -> tuple[int, int]:
    shift = value = 0
    while True:
        byte = data[index]
        index += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, index


def _fields(data: bytes):
    """Protocol-buffer fields of one message: (number, value), with nested messages left as bytes."""
    index = 0
    while index < len(data):
        key, index = _varint(data, index)
        wire = key & 7
        if wire == 0:
            value, index = _varint(data, index)
        elif wire == 1:
            value, index = data[index : index + 8], index + 8
        elif wire == 5:
            value, index = data[index : index + 4], index + 4
        elif wire == 2:
            size, index = _varint(data, index)
            value, index = data[index : index + size], index + size
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        yield key >> 3, value


def _float_tensor(data: bytes) -> np.ndarray:
    """A TensorProto of floats: shape (field 2, dims field 2, size field 1), then raw bytes (4) or floats (5)."""
    shape, values = [], None
    for number, value in _fields(data):
        if number == 2:
            shape = [size for dim_number, dim in _fields(value) if dim_number == 2
                     for size_number, size in _fields(dim) if size_number == 1]
        elif number == 4:
            values = np.frombuffer(value, "<f4").copy()
        elif number == 5 and values is None:
            values = np.array(struct.unpack(f"<{len(value) // 4}f", value), np.float32)
    values = np.asarray(values if values is not None else [], np.float32)
    if shape and values.size == 1:
        values = np.full(shape, values.item(), np.float32)
    return values.reshape(shape) if shape else values


def read_constants(path: Path) -> dict[str, np.ndarray]:
    """name -> value of every float Const node in a frozen TensorFlow GraphDef."""
    constants = {}
    for number, node in _fields(Path(path).read_bytes()):
        if number != 1:
            continue
        name = op = tensor = None
        for field, value in _fields(node):
            if field == 1:
                name = value.decode()
            elif field == 2:
                op = value.decode()
            elif field == 5:  # attr entry: key 1, AttrValue 2 whose field 8 is a tensor
                entry = dict(_fields(value))
                if entry.get(1) == b"value":
                    tensor = dict(_fields(entry[2])).get(8)
        if op == "Const" and tensor is not None:
            constants[name] = _float_tensor(tensor)
    return constants


class FSRCNN(nn.Module):
    """Eight convolutions with PReLU on the luma channel (0..1), then DepthToSpace x2 and a bias."""

    def __init__(self, path: Path):
        super().__init__()
        constants = read_constants(path)

        def tensor(name: str) -> torch.Tensor:
            return torch.from_numpy(np.ascontiguousarray(constants[name], np.float32))

        def weights(values) -> nn.ParameterList:
            return nn.ParameterList(nn.Parameter(value, requires_grad=False) for value in values)

        # TensorFlow filters are (height, width, in, out); torch wants (out, in, height, width).
        self.filters = weights(tensor(f"f{i}").permute(3, 2, 0, 1).contiguous() for i in range(1, 9))
        self.biases = weights(tensor(f"b{i}") for i in range(1, 9))
        self.alphas = weights(tensor(f"alpha{i}").view(1, -1, 1, 1) for i in range(1, 8))
        self.scale = int(round(self.filters[-1].shape[0] ** 0.5))

    def forward(self, luma: torch.Tensor) -> torch.Tensor:
        x = luma
        for weight, bias, alpha in zip(list(self.filters)[:-1], list(self.biases)[:-1], self.alphas):
            x = F.conv2d(x, weight, bias, padding=weight.shape[-1] // 2)
            x = F.relu(x) + alpha * (x - x.abs()) * 0.5  # PReLU, written out as in the graph
        x = F.pixel_shuffle(F.conv2d(x, self.filters[-1]), self.scale)  # same order as TF DepthToSpace
        return x + self.biases[-1].view(1, -1, 1, 1)


def upscale_bgr(model: FSRCNN, images: torch.Tensor) -> torch.Tensor:
    """(N, 3, H, W) BGR in 0..1 -> (N, 3, 2H, 2W). FSRCNN rebuilds the luma; colour comes from a bicubic
    upscale. Adding the same luma change to B, G and R leaves the colour-difference channels as they were."""
    blue, green, red = images[:, 0:1], images[:, 1:2], images[:, 2:3]
    luma = 0.299 * red + 0.587 * green + 0.114 * blue
    bicubic = F.interpolate(images, scale_factor=model.scale, mode="bicubic", align_corners=False)
    bicubic_luma = 0.299 * bicubic[:, 2:3] + 0.587 * bicubic[:, 1:2] + 0.114 * bicubic[:, 0:1]
    return (bicubic + (model(luma) - bicubic_luma)).clamp(0.0, 1.0)
