"""Minimal PNG encoder: 8-bit truecolour (RGB), non-interlaced.

The output is the PNG signature followed by ``IHDR``, an optional ``tRNS``
(only when a transparent colour is requested), one or more ``IDAT`` chunks
holding the zlib-compressed scanlines, and ``IEND``.  Every chunk carries the
CRC-32 of its type and data.  One filter type (default 0, "None") is used for
all scanlines.
"""

from __future__ import annotations

import zlib
from collections.abc import Sequence
from typing import Any, Optional, Tuple

from .errors import InputError
from .png_common import (
    BIT_DEPTH,
    BYTES_PER_PIXEL,
    COLOR_TYPE_RGB,
    FILTER_AVERAGE,
    FILTER_NONE,
    FILTER_PAETH,
    FILTER_SUB,
    FILTER_UP,
    MAX_CHUNK_LENGTH,
    MAX_DIMENSION,
    MAX_PIXELS,
    PNG_SIGNATURE,
    crc32,
    is_chunk_type,
    paeth_predictor,
)
from .validation import as_bytes, as_int, as_rgb

__all__ = [
    "DEFAULT_LEVEL",
    "DEFAULT_IDAT_SIZE",
    "check_dimensions",
    "make_chunk",
    "ihdr_payload",
    "pack_pixels",
    "filter_scanlines",
    "write_png_rgb",
    "write_png",
]

DEFAULT_LEVEL = 6
#: Largest IDAT payload written before the stream is split into another chunk.
DEFAULT_IDAT_SIZE = 1 << 20

_NOT_ROWS = (str, bytes, bytearray, memoryview)


def check_dimensions(width: Any, height: Any) -> Tuple[int, int]:
    """Validate image dimensions against the hard caps."""
    w = as_int(width, "width", 1, MAX_DIMENSION)
    h = as_int(height, "height", 1, MAX_DIMENSION)
    if w * h > MAX_PIXELS:
        raise InputError(f"{w} x {h} pixels exceed the limit of {MAX_PIXELS}")
    return w, h


def make_chunk(kind: bytes, payload: Any) -> bytes:
    """Serialise one chunk: length, type, data and CRC-32 of type + data."""
    if not is_chunk_type(kind):
        raise InputError(f"invalid chunk type {kind!r}")
    data = as_bytes(payload, "payload")
    if len(data) > MAX_CHUNK_LENGTH:
        raise InputError("chunk payload is too large")
    return len(data).to_bytes(4, "big") + kind + data + crc32(kind + data).to_bytes(4, "big")


def ihdr_payload(width: Any, height: Any) -> bytes:
    """The 13-byte IHDR body for an 8-bit RGB, non-interlaced image."""
    w, h = check_dimensions(width, height)
    return w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes((BIT_DEPTH, COLOR_TYPE_RGB, 0, 0, 0))


def pack_pixels(pixels: Any, width: Any, height: Any) -> bytes:
    """Flatten ``pixels`` (``height`` rows of ``width`` ``(r, g, b)`` triples) to RGB bytes."""
    w, h = check_dimensions(width, height)
    if isinstance(pixels, _NOT_ROWS) or not isinstance(pixels, Sequence):
        raise InputError("pixels must be a sequence of rows")
    if len(pixels) != h:
        raise InputError(f"pixels has {len(pixels)} rows, expected {h}")
    out = bytearray()
    for y, row in enumerate(pixels):
        if isinstance(row, _NOT_ROWS) or not isinstance(row, Sequence):
            raise InputError(f"row {y} must be a sequence of (r, g, b) pixels")
        if len(row) != w:
            raise InputError(f"row {y} has {len(row)} pixels, expected {w}")
        for x, pixel in enumerate(row):
            if isinstance(pixel, str) or not isinstance(pixel, Sequence) or len(pixel) != 3:
                raise InputError(f"pixel ({x}, {y}) must be an (r, g, b) triple")
            for component in pixel:
                if isinstance(component, bool) or not isinstance(component, int) or not 0 <= component <= 255:
                    raise InputError(f"pixel ({x}, {y}) has an invalid component {component!r}")
            out += bytes(pixel)
    return bytes(out)


def filter_scanlines(raw: Any, width: Any, height: Any, filter_type: int = FILTER_NONE) -> bytes:
    """Prefix every scanline with ``filter_type`` and apply that filter (PNG spec section 9)."""
    w, h = check_dimensions(width, height)
    data = as_bytes(raw, "raw")
    stride = w * BYTES_PER_PIXEL
    if len(data) != stride * h:
        raise InputError(f"raw has {len(data)} bytes, expected {stride * h}")
    kind = as_int(filter_type, "filter_type", FILTER_NONE, FILTER_PAETH)
    pad = bytes(BYTES_PER_PIXEL)
    prior = bytes(stride)
    out = bytearray()
    for y in range(h):
        row = data[y * stride:(y + 1) * stride]
        out.append(kind)
        if kind == FILTER_NONE:
            out += row
        elif kind == FILTER_SUB:
            out += bytes((a - left) & 0xFF for a, left in zip(row, pad + row[:-BYTES_PER_PIXEL]))
        elif kind == FILTER_UP:
            out += bytes((a - up) & 0xFF for a, up in zip(row, prior))
        elif kind == FILTER_AVERAGE:
            lefts = pad + row[:-BYTES_PER_PIXEL]
            out += bytes((a - ((left + up) >> 1)) & 0xFF for a, left, up in zip(row, lefts, prior))
        else:
            lefts = pad + row[:-BYTES_PER_PIXEL]
            corners = pad + prior[:-BYTES_PER_PIXEL]
            out += bytes(
                (a - paeth_predictor(left, up, corner)) & 0xFF
                for a, left, up, corner in zip(row, lefts, prior, corners)
            )
        prior = row
    return bytes(out)


def write_png_rgb(
    raw: Any,
    width: Any,
    height: Any,
    *,
    filter_type: int = FILTER_NONE,
    level: int = DEFAULT_LEVEL,
    transparent: Optional[Any] = None,
    idat_size: int = DEFAULT_IDAT_SIZE,
) -> bytes:
    """Encode packed RGB bytes (rows top to bottom, ``width * height * 3`` bytes) as PNG.

    ``transparent`` optionally names one colour that viewers should treat as
    fully transparent (a ``tRNS`` chunk).  ``idat_size`` bounds each IDAT
    chunk's payload.
    """
    w, h = check_dimensions(width, height)
    data = as_bytes(raw, "raw")
    if len(data) != w * h * BYTES_PER_PIXEL:
        raise InputError(f"raw has {len(data)} bytes, expected {w * h * BYTES_PER_PIXEL}")
    kind = as_int(filter_type, "filter_type", FILTER_NONE, FILTER_PAETH)
    compression = as_int(level, "level", 0, 9)
    chunk_size = as_int(idat_size, "idat_size", 1, MAX_CHUNK_LENGTH)
    parts = [PNG_SIGNATURE, make_chunk(b"IHDR", ihdr_payload(w, h))]
    if transparent is not None:
        key = as_rgb(transparent, "transparent")
        parts.append(make_chunk(b"tRNS", b"".join(value.to_bytes(2, "big") for value in key)))
    stream = zlib.compress(filter_scanlines(data, w, h, kind), compression)
    for start in range(0, len(stream), chunk_size):
        parts.append(make_chunk(b"IDAT", stream[start:start + chunk_size]))
    parts.append(make_chunk(b"IEND", b""))
    return b"".join(parts)


def write_png(
    pixels: Any,
    width: Any,
    height: Any,
    *,
    filter_type: int = FILTER_NONE,
    level: int = DEFAULT_LEVEL,
    transparent: Optional[Any] = None,
    idat_size: int = DEFAULT_IDAT_SIZE,
) -> bytes:
    """Encode ``pixels`` (``height`` rows of ``width`` ``(r, g, b)`` tuples) as an RGB PNG.

    With the default arguments the file holds exactly the chunks IHDR, IDAT
    and IEND (more IDAT chunks only when the compressed data exceeds
    ``idat_size``).
    """
    raw = pack_pixels(pixels, width, height)
    return write_png_rgb(
        raw, width, height, filter_type=filter_type, level=level, transparent=transparent, idat_size=idat_size
    )
