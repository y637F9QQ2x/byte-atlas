"""Reference implementations and PNG building blocks shared by the tests.

Everything here is written independently of the code under test (no imports
from ``byte_atlas``), so it can serve as an oracle.
"""

from __future__ import annotations

import math
import os
import random
import zlib
from collections import Counter
from typing import Iterable, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
PNGSUITE = os.path.join(HERE, "data", "pngsuite")
SIGNATURE = b"\x89PNG\r\n\x1a\n"


def seeded(seed: int = 42) -> random.Random:
    return random.Random(seed)


def random_bytes(rng: random.Random, size: int) -> bytes:
    return rng.getrandbits(8 * size).to_bytes(size, "little") if size else b""


def naive_entropy(data: bytes) -> float:
    """Shannon entropy in bits per byte, straight from the definition."""
    if not data:
        return 0.0
    total = len(data)
    return -sum((count / total) * math.log2(count / total) for count in Counter(data).values()) + 0.0


def naive_pairs(data: bytes) -> List[List[int]]:
    matrix = [[0] * 256 for _ in range(256)]
    for first, second in zip(data, data[1:]):
        matrix[first][second] += 1
    return matrix


def crc32_bitwise(data: bytes) -> int:
    """CRC-32 computed bit by bit (reflected polynomial 0xEDB88320), as in PNG spec annex D."""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xEDB88320 if crc & 1 else crc >> 1
    return crc ^ 0xFFFFFFFF


def chunk(kind: bytes, data: bytes = b"", crc: Optional[int] = None, length: Optional[int] = None) -> bytes:
    """One PNG chunk; ``crc``/``length`` override the correct values to build corrupt files."""
    value = zlib.crc32(kind + data) & 0xFFFFFFFF if crc is None else crc
    size = len(data) if length is None else length
    return size.to_bytes(4, "big") + kind + data + value.to_bytes(4, "big")


def ihdr(width: int, height: int, depth: int = 8, color: int = 2, compression: int = 0,
         filter_method: int = 0, interlace: int = 0) -> bytes:
    return chunk(
        b"IHDR",
        width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes((depth, color, compression, filter_method, interlace)),
    )


def scanlines(rows: Sequence[bytes], filter_type: int = 0) -> bytes:
    """Prefix each (already filtered) row with a filter type byte."""
    return b"".join(bytes((filter_type,)) + row for row in rows)


def png_file(*chunks: bytes, signature: bytes = SIGNATURE) -> bytes:
    return signature + b"".join(chunks)


def simple_png(width: int, height: int, rgb: Optional[bytes] = None, *, extra_before_idat: Iterable[bytes] = (),
               extra_after_idat: Iterable[bytes] = (), idat_payload: Optional[bytes] = None) -> bytes:
    """A valid 8-bit RGB PNG (filter type 0) built without the code under test."""
    if rgb is None:
        rgb = bytes((x * 7 + y * 13) & 0xFF for y in range(height) for x in range(width * 3))
    stride = width * 3
    rows = [rgb[y * stride:(y + 1) * stride] for y in range(height)]
    payload = zlib.compress(scanlines(rows)) if idat_payload is None else idat_payload
    return png_file(ihdr(width, height), *extra_before_idat, chunk(b"IDAT", payload), *extra_after_idat, chunk(b"IEND"))


def pngsuite(name: str) -> bytes:
    with open(os.path.join(PNGSUITE, name), "rb") as handle:
        return handle.read()


def all_rgb_pixels(rgb: bytes) -> List[Tuple[int, int, int]]:
    return [(rgb[i], rgb[i + 1], rgb[i + 2]) for i in range(0, len(rgb), 3)]
