"""最小 PNG 编解码（8 位 RGB/RGBA/灰度），只为夹具与标定快照服务。

不引入 Pillow：运行时依赖只允许 numpy（docs/requirements.md §5.3）。
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

_SIG = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


class PNGError(ValueError):
    pass


def read_png(path: str | Path) -> np.ndarray:
    """返回 HxWx3 uint8 RGB。"""
    data = Path(path).read_bytes()
    if not data.startswith(_SIG):
        raise PNGError(f"not a PNG file: {path}")
    pos = len(_SIG)
    width = height = depth = color_type = interlace = 0
    idat = bytearray()
    palette = b""
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
        elif kind == b"PLTE":
            palette = payload
        elif kind == b"IDAT":
            idat.extend(payload)
        elif kind == b"IEND":
            break
    if depth != 8:
        raise PNGError(f"only 8-bit PNG supported, got bit depth {depth}")
    if interlace:
        raise PNGError("interlaced PNG not supported")
    if color_type not in _CHANNELS:
        raise PNGError(f"unsupported color type {color_type}")
    channels = _CHANNELS[color_type]
    stride = width * channels
    raw = zlib.decompress(bytes(idat))
    out = bytearray(stride * height)
    prev = bytearray(stride)
    src = memoryview(raw)
    for y in range(height):
        start = y * (stride + 1)
        ftype = src[start]
        line = bytearray(src[start + 1 : start + 1 + stride])
        if ftype == 0:
            pass
        elif ftype == 1:  # Sub
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        else:
            raise PNGError(f"bad filter type {ftype}")
        out[y * stride : (y + 1) * stride] = line
        prev = line

    arr = np.frombuffer(bytes(out), dtype=np.uint8).reshape(height, width, channels)
    if color_type == 2:
        return arr.copy()
    if color_type == 6:
        return arr[:, :, :3].copy()
    if color_type == 0:
        return np.repeat(arr, 3, axis=2)
    if color_type == 4:
        return np.repeat(arr[:, :, :1], 3, axis=2)
    raise PNGError(f"unsupported color type {color_type} (palette not supported: {bool(palette)})")


def write_png(path: str | Path, image: np.ndarray) -> None:
    """写 HxWx3 uint8 RGB。"""
    arr = np.asarray(image)
    if arr.dtype != np.uint8 or arr.ndim != 3 or arr.shape[2] != 3:
        raise PNGError("expect HxWx3 uint8 image")
    height, width, _ = arr.shape
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(arr[y].tobytes())

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    blob = _SIG + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    Path(path).write_bytes(blob)
