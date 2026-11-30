"""Minimal, defensive PNG decoder.

The datastream structure is validated for every PNG colour type (signature,
chunk lengths and types, CRCs, IHDR fields, chunk ordering, PLTE and tRNS
rules, consecutive IDAT chunks, an empty IEND at the very end), but pixels are
only decoded for the format :mod:`.png_writer` produces: 8-bit truecolour
(colour type 2), non-interlaced.  Anything else is rejected with
:class:`~.errors.ParseError`, as are corrupt files and files over the hard
limits.  Decompression is bounded by the size the header implies, so a
"zlib bomb" cannot make the reader allocate more than that.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, List, Mapping, Optional, Tuple

from .bytereader import ByteReader
from .errors import ParseError
from .png_common import (
    BYTES_PER_PIXEL,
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
from .validation import as_bytes, as_int

__all__ = [
    "MAX_FILE_SIZE",
    "MAX_CHUNKS",
    "Chunk",
    "Header",
    "PngImage",
    "parse_chunks",
    "parse_header",
    "read_png",
]

#: Largest file the reader accepts (256 MiB).
MAX_FILE_SIZE = 1 << 28
#: Largest number of chunks the reader accepts.
MAX_CHUNKS = 1 << 16

# Allowed bit depths per colour type (PNG spec, table 11.1); read-only.
_ALLOWED_DEPTHS: Mapping[int, Tuple[int, ...]] = MappingProxyType({
    0: (1, 2, 4, 8, 16),
    2: (8, 16),
    3: (1, 2, 4, 8),
    4: (8, 16),
    6: (8, 16),
})


@dataclass(frozen=True)
class Chunk:
    """One chunk of a PNG datastream."""

    kind: str
    offset: int
    data: bytes

    @property
    def critical(self) -> bool:
        """Critical chunks have an upper-case first letter."""
        return "A" <= self.kind[0] <= "Z"


@dataclass(frozen=True)
class Header:
    """Decoded IHDR fields."""

    width: int
    height: int
    bit_depth: int
    color_type: int
    compression: int
    filter_method: int
    interlace: int


@dataclass(frozen=True)
class PngImage:
    """A decoded 8-bit RGB image; ``rgb`` holds the rows top to bottom."""

    width: int
    height: int
    rgb: bytes
    transparent: Optional[Tuple[int, int, int]]
    chunk_types: Tuple[str, ...]

    def pixel(self, x: int, y: int) -> Tuple[int, int, int]:
        """Return the ``(r, g, b)`` value at column ``x``, row ``y`` (row 0 is the top)."""
        cx = as_int(x, "x", 0, self.width - 1)
        cy = as_int(y, "y", 0, self.height - 1)
        index = (cy * self.width + cx) * BYTES_PER_PIXEL
        return (self.rgb[index], self.rgb[index + 1], self.rgb[index + 2])

    def rows(self) -> List[List[Tuple[int, int, int]]]:
        """Return the pixels in the layout ``png_writer.write_png`` accepts."""
        stride = self.width * BYTES_PER_PIXEL
        rgb = self.rgb
        return [
            [(rgb[i], rgb[i + 1], rgb[i + 2]) for i in range(y * stride, (y + 1) * stride, BYTES_PER_PIXEL)]
            for y in range(self.height)
        ]


def parse_chunks(data: Any, *, max_chunks: int = MAX_CHUNKS, max_size: int = MAX_FILE_SIZE) -> List[Chunk]:
    """Split a PNG datastream into chunks, verifying the signature, lengths, types and CRCs.

    Parsing stops at ``IEND``; any byte after it is an error, as is a missing
    ``IEND``.
    """
    buf = as_bytes(data)
    chunk_limit = as_int(max_chunks, "max_chunks", 1)
    size_limit = as_int(max_size, "max_size", 1)
    if len(buf) > size_limit:
        raise ParseError(f"file of {len(buf)} bytes exceeds the limit of {size_limit}")
    if buf[:len(PNG_SIGNATURE)] != PNG_SIGNATURE:
        raise ParseError("not a PNG file: bad signature")
    reader = ByteReader(buf, len(PNG_SIGNATURE))
    chunks: List[Chunk] = []
    while True:
        if reader.at_end():
            raise ParseError("truncated PNG: no IEND chunk")
        if len(chunks) >= chunk_limit:
            raise ParseError(f"more than {chunk_limit} chunks")
        offset = reader.offset
        length = reader.u32()
        if length > MAX_CHUNK_LENGTH:
            raise ParseError(f"chunk length {length} at offset {offset} exceeds 2**31 - 1")
        kind = reader.read(4)
        if not is_chunk_type(kind):
            raise ParseError(f"invalid chunk type {kind!r} at offset {offset}")
        payload = reader.read(length)
        stored = reader.u32()
        if crc32(kind + payload) != stored:
            raise ParseError(f"CRC mismatch in {kind.decode('ascii')} chunk at offset {offset}")
        chunks.append(Chunk(kind.decode("ascii"), offset, payload))
        if kind == b"IEND":
            break
    if not reader.at_end():
        raise ParseError(f"{reader.remaining} bytes of trailing data after IEND")
    return chunks


def parse_header(chunk: Chunk) -> Header:
    """Decode and validate an IHDR chunk against the PNG specification."""
    if chunk.kind != "IHDR":
        raise ParseError(f"first chunk must be IHDR, found {chunk.kind}")
    if len(chunk.data) != 13:
        raise ParseError(f"IHDR must hold 13 bytes, found {len(chunk.data)}")
    reader = ByteReader(chunk.data)
    header = Header(reader.u32(), reader.u32(), reader.u8(), reader.u8(), reader.u8(), reader.u8(), reader.u8())
    for name, value in (("width", header.width), ("height", header.height)):
        if not 1 <= value <= MAX_CHUNK_LENGTH:
            raise ParseError(f"invalid image {name} {value}")
    depths = _ALLOWED_DEPTHS.get(header.color_type)
    if depths is None:
        raise ParseError(f"invalid colour type {header.color_type}")
    if header.bit_depth not in depths:
        raise ParseError(f"invalid bit depth {header.bit_depth} for colour type {header.color_type}")
    if header.compression != 0:
        raise ParseError(f"invalid compression method {header.compression}")
    if header.filter_method != 0:
        raise ParseError(f"invalid filter method {header.filter_method}")
    if header.interlace not in (0, 1):
        raise ParseError(f"invalid interlace method {header.interlace}")
    return header


def _palette_entries(chunk: Chunk, header: Header) -> int:
    size = len(chunk.data)
    if not size or size % 3 or size // 3 > 256:
        raise ParseError(f"PLTE length {size} is not 3 * (1..256)")
    entries = size // 3
    if header.color_type == 3 and entries > (1 << header.bit_depth):
        raise ParseError(f"PLTE has {entries} entries, more than bit depth {header.bit_depth} allows")
    return entries


def _transparency(chunk: Chunk, header: Header, palette: int) -> Optional[Tuple[int, int, int]]:
    size = len(chunk.data)
    if header.color_type in (4, 6):
        raise ParseError("tRNS is not allowed for images with an alpha channel")
    if header.color_type == 3:
        if not palette:
            raise ParseError("tRNS must follow PLTE")
        if size > palette:
            raise ParseError("tRNS has more entries than PLTE")
        return None
    expected = 2 if header.color_type == 0 else 6
    if size != expected:
        raise ParseError(f"tRNS must hold {expected} bytes for colour type {header.color_type}, found {size}")
    samples = tuple(int.from_bytes(chunk.data[i:i + 2], "big") for i in range(0, size, 2))
    if max(samples) >= 1 << header.bit_depth:
        raise ParseError("tRNS sample exceeds the bit depth")
    if header.color_type == 2:
        return (samples[0], samples[1], samples[2])
    return None


def _check_layout(chunks: List[Chunk], header: Header) -> Tuple[List[bytes], Optional[Tuple[int, int, int]]]:
    """Check chunk ordering rules; return the IDAT payloads and the tRNS colour (RGB only)."""
    idat: List[bytes] = []
    transparent: Optional[Tuple[int, int, int]] = None
    palette = 0
    seen_transparency = False
    state = "before"  # before IDAT, inside the IDAT run, after it
    for chunk in chunks[1:]:
        kind = chunk.kind
        if kind == "IDAT":
            if state == "after":
                raise ParseError("IDAT chunks must be consecutive")
            state = "inside"
            idat.append(chunk.data)
            continue
        if state == "inside":
            state = "after"
        if kind == "IHDR":
            raise ParseError("duplicate IHDR chunk")
        if kind == "IEND":
            if chunk.data:
                raise ParseError("IEND chunk must be empty")
        elif kind == "PLTE":
            if state != "before":
                raise ParseError("PLTE must precede IDAT")
            if palette:
                raise ParseError("duplicate PLTE chunk")
            if seen_transparency:
                raise ParseError("PLTE must precede tRNS")
            if header.color_type in (0, 4):
                raise ParseError("PLTE is not allowed for greyscale images")
            palette = _palette_entries(chunk, header)
        elif kind == "tRNS":
            if state != "before":
                raise ParseError("tRNS must precede IDAT")
            if seen_transparency:
                raise ParseError("duplicate tRNS chunk")
            seen_transparency = True
            transparent = _transparency(chunk, header, palette)
        elif chunk.critical:
            raise ParseError(f"unknown critical chunk {kind}")
        # unknown ancillary chunks are skipped, as the specification requires
    if not idat:
        raise ParseError("no IDAT chunk")
    if header.color_type == 3 and not palette:
        raise ParseError("PLTE is required for indexed-colour images")
    return idat, transparent


def _inflate(parts: List[bytes], expected: int) -> bytes:
    """Decompress the IDAT stream, never producing more than ``expected`` bytes."""
    inflater = zlib.decompressobj()
    out = bytearray()
    try:
        for part in parts:
            if inflater.eof:
                if part:
                    raise ParseError("data after the end of the zlib stream")
                continue
            out += inflater.decompress(part, expected - len(out) + 1)
            if len(out) > expected or inflater.unconsumed_tail:
                raise ParseError(f"image data inflates to more than the {expected} bytes the header allows")
    except zlib.error as exc:
        raise ParseError(f"corrupt zlib stream: {exc}") from None
    if not inflater.eof:
        raise ParseError("truncated zlib stream")
    if inflater.unused_data:
        raise ParseError("data after the end of the zlib stream")
    if len(out) != expected:
        raise ParseError(f"image data holds {len(out)} bytes, expected {expected}")
    return bytes(out)


def _unfilter(kind: int, line: bytes, prior: bytes) -> bytes:
    if kind == FILTER_NONE:
        return line
    if kind == FILTER_UP:
        return bytes((a + up) & 0xFF for a, up in zip(line, prior))
    row = bytearray(line)
    step = BYTES_PER_PIXEL
    if kind == FILTER_SUB:
        for i in range(step, len(row)):
            row[i] = (row[i] + row[i - step]) & 0xFF
    elif kind == FILTER_AVERAGE:
        for i in range(len(row)):
            left = row[i - step] if i >= step else 0
            row[i] = (row[i] + ((left + prior[i]) >> 1)) & 0xFF
    else:
        for i in range(len(row)):
            if i >= step:
                row[i] = (row[i] + paeth_predictor(row[i - step], prior[i], prior[i - step])) & 0xFF
            else:
                row[i] = (row[i] + paeth_predictor(0, prior[i], 0)) & 0xFF
    return bytes(row)


def _unfilter_all(raw: bytes, width: int, height: int) -> bytes:
    stride = width * BYTES_PER_PIXEL
    out = bytearray()
    prior = bytes(stride)
    position = 0
    for y in range(height):
        kind = raw[position]
        if kind > FILTER_PAETH:
            raise ParseError(f"invalid filter type {kind} on row {y}")
        row = _unfilter(kind, raw[position + 1:position + 1 + stride], prior)
        out += row
        prior = row
        position += stride + 1
    return bytes(out)


def read_png(data: Any, *, max_pixels: int = MAX_PIXELS, max_dimension: int = MAX_DIMENSION) -> PngImage:
    """Decode an 8-bit RGB, non-interlaced PNG.

    Raises :class:`~.errors.ParseError` for corrupt data, unsupported formats
    and images larger than ``max_dimension`` per side or ``max_pixels`` in
    total.
    """
    pixel_limit = as_int(max_pixels, "max_pixels", 1)
    side_limit = as_int(max_dimension, "max_dimension", 1)
    chunks = parse_chunks(data)
    header = parse_header(chunks[0])
    idat, transparent = _check_layout(chunks, header)
    if header.color_type != 2 or header.bit_depth != 8:
        raise ParseError(
            f"unsupported format: colour type {header.color_type}, bit depth {header.bit_depth} "
            "(only 8-bit RGB is decoded)"
        )
    if header.interlace:
        raise ParseError("unsupported format: interlaced images are not decoded")
    if header.width > side_limit or header.height > side_limit:
        raise ParseError(f"{header.width} x {header.height} image exceeds {side_limit} pixels per side")
    if header.width * header.height > pixel_limit:
        raise ParseError(f"{header.width} x {header.height} image exceeds the limit of {pixel_limit} pixels")
    expected = header.height * (1 + header.width * BYTES_PER_PIXEL)
    raw = _inflate(idat, expected)
    rgb = _unfilter_all(raw, header.width, header.height)
    return PngImage(header.width, header.height, rgb, transparent, tuple(chunk.kind for chunk in chunks))
