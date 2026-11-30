"""Constants and helpers shared by the PNG writer and reader.

References: W3C/ISO PNG specification (ISO/IEC 15948), sections 5 (datastream
structure), 9 (filtering) and 11.2 (critical chunks).
"""

from __future__ import annotations

import zlib
from typing import Any

__all__ = [
    "PNG_SIGNATURE",
    "BIT_DEPTH",
    "COLOR_TYPE_RGB",
    "BYTES_PER_PIXEL",
    "MAX_DIMENSION",
    "MAX_PIXELS",
    "MAX_CHUNK_LENGTH",
    "FILTER_NONE",
    "FILTER_SUB",
    "FILTER_UP",
    "FILTER_AVERAGE",
    "FILTER_PAETH",
    "FILTER_TYPES",
    "crc32",
    "is_chunk_type",
    "paeth_predictor",
]

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
BIT_DEPTH = 8
COLOR_TYPE_RGB = 2
BYTES_PER_PIXEL = 3

#: Hard caps applied by both the writer and the reader.
MAX_DIMENSION = 16384
MAX_PIXELS = 1 << 24
#: Largest chunk length the PNG specification allows (2**31 - 1).
MAX_CHUNK_LENGTH = (1 << 31) - 1

FILTER_NONE = 0
FILTER_SUB = 1
FILTER_UP = 2
FILTER_AVERAGE = 3
FILTER_PAETH = 4
FILTER_TYPES = (FILTER_NONE, FILTER_SUB, FILTER_UP, FILTER_AVERAGE, FILTER_PAETH)


def crc32(data: bytes) -> int:
    """CRC-32 (ISO 3309 / ITU-T V.42), as used by PNG chunk checksums."""
    return zlib.crc32(data) & 0xFFFFFFFF


def is_chunk_type(kind: Any) -> bool:
    """``True`` for a 4-byte chunk type made of ASCII letters only."""
    return (
        isinstance(kind, bytes)
        and len(kind) == 4
        and all(0x41 <= c <= 0x5A or 0x61 <= c <= 0x7A for c in kind)
    )


def paeth_predictor(a: int, b: int, c: int) -> int:
    """Paeth predictor of PNG filter type 4 (left ``a``, above ``b``, upper-left ``c``)."""
    estimate = a + b - c
    to_a = abs(estimate - a)
    to_b = abs(estimate - b)
    to_c = abs(estimate - c)
    if to_a <= to_b and to_a <= to_c:
        return a
    if to_b <= to_c:
        return b
    return c
