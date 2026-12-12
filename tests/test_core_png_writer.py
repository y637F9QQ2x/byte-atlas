from __future__ import annotations

import io
import random
import zlib

import pytest
from _support import crc32_bitwise, random_bytes, seeded

from byte_atlas.core import png_common, png_reader, png_writer
from byte_atlas.core.errors import InputError


def _spec_chunk(kind, data):
    """A chunk assembled by hand as the PNG specification lays it out: length, type, data, CRC-32 of type + data."""
    return len(data).to_bytes(4, "big") + kind + data + crc32_bitwise(kind + data).to_bytes(4, "big")


# Every PNG ends with an IEND chunk, which holds no data.
IEND = _spec_chunk(b"IEND", b"")
# IHDR of a 1 x 1 image: width 1, height 1, bit depth 8, colour type 2 (RGB), compression, filter and interlace 0.
IHDR_1X1_RGB8 = _spec_chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + bytes((8, 2, 0, 0, 0)))


def _chunks(png):
    """Split a PNG without the code under test: [(type, data, crc)]."""
    assert png[:8] == png_common.PNG_SIGNATURE
    out, pos = [], 8
    while pos < len(png):
        length = int.from_bytes(png[pos:pos + 4], "big")
        kind = png[pos + 4:pos + 8]
        data = png[pos + 8:pos + 8 + length]
        crc = int.from_bytes(png[pos + 8 + length:pos + 12 + length], "big")
        out.append((kind, data, crc))
        pos += 12 + length
    assert pos == len(png)
    return out


def _random_image(rng, max_side=12):
    width, height = rng.randint(1, max_side), rng.randint(1, max_side)
    pixels = [[(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(width)] for _ in range(height)]
    return pixels, width, height


def _reference_filter(raw, width, height, kind):
    """PNG spec section 9.2, written out directly."""
    stride = width * 3
    out = bytearray()
    prior = [0] * stride
    for y in range(height):
        row = list(raw[y * stride:(y + 1) * stride])
        out.append(kind)
        for i, value in enumerate(row):
            a = row[i - 3] if i >= 3 else 0
            b = prior[i]
            c = prior[i - 3] if i >= 3 else 0
            if kind == 0:
                predictor = 0
            elif kind == 1:
                predictor = a
            elif kind == 2:
                predictor = b
            elif kind == 3:
                predictor = (a + b) // 2
            else:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                predictor = a if pa <= pb and pa <= pc else b if pb <= pc else c
            out.append((value - predictor) % 256)
        prior = row
    return bytes(out)


def test_crc32_check_value():
    # The CRC-32 of the ASCII digits 1 to 9, from the bit-by-bit definition and from zlib (two independent
    # implementations), is the usual check value 0xCBF43926.
    assert png_common.crc32(b"123456789") == crc32_bitwise(b"123456789") == zlib.crc32(b"123456789") == 0xCBF43926
    assert png_common.crc32(b"") == 0
    rng = seeded(5)
    for size in (1, 2, 3, 100, 1000):
        data = random_bytes(rng, size)
        assert png_common.crc32(data) == crc32_bitwise(data)


def test_iend_and_ihdr_known_answers():
    assert png_writer.make_chunk(b"IEND", b"") == IEND
    assert png_writer.make_chunk(b"IHDR", png_writer.ihdr_payload(1, 1)) == IHDR_1X1_RGB8
    png = png_writer.write_png([[(255, 0, 0)]], 1, 1)
    assert png.startswith(png_common.PNG_SIGNATURE + IHDR_1X1_RGB8)
    assert png.endswith(IEND)


def test_default_output_is_ihdr_idat_iend_with_correct_crcs():
    pixels = [[(x * 20, y * 30, (x + y) * 10) for x in range(5)] for y in range(4)]
    png = png_writer.write_png(pixels, 5, 4)
    chunks = _chunks(png)
    assert [kind for kind, _, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]
    for kind, data, crc in chunks:
        assert crc == crc32_bitwise(kind + data)
    header = chunks[0][1]
    assert int.from_bytes(header[0:4], "big") == 5
    assert int.from_bytes(header[4:8], "big") == 4
    assert header[8:] == bytes((8, 2, 0, 0, 0))
    raw = zlib.decompress(chunks[1][1])
    assert len(raw) == 4 * (1 + 5 * 3)
    for y in range(4):
        line = raw[y * 16:(y + 1) * 16]
        assert line[0] == 0
        assert line[1:] == bytes(c for pixel in pixels[y] for c in pixel)


@pytest.mark.parametrize("kind", png_common.FILTER_TYPES)
def test_filters_match_the_specification(kind):
    rng = seeded(kind)
    width, height = 7, 6
    raw = random_bytes(rng, width * height * 3)
    assert png_writer.filter_scanlines(raw, width, height, kind) == _reference_filter(raw, width, height, kind)


@pytest.mark.parametrize("kind", png_common.FILTER_TYPES)
def test_round_trip_through_the_reader_for_every_filter(kind):
    pixels, width, height = _random_image(seeded(100 + kind), 20)
    png = png_writer.write_png(pixels, width, height, filter_type=kind)
    image = png_reader.read_png(png)
    assert (image.width, image.height) == (width, height)
    assert image.rows() == pixels
    assert image.transparent is None


def test_transparency_chunk():
    png = png_writer.write_png([[(1, 2, 3), (4, 5, 6)]], 2, 1, transparent=(1, 2, 3))
    chunks = _chunks(png)
    assert [kind for kind, _, _ in chunks] == [b"IHDR", b"tRNS", b"IDAT", b"IEND"]
    assert chunks[1][1] == b"\x00\x01\x00\x02\x00\x03"
    assert png_reader.read_png(png).transparent == (1, 2, 3)


def test_idat_splitting():
    pixels, width, height = _random_image(seeded(7), 16)
    whole = png_writer.write_png(pixels, width, height)
    split = png_writer.write_png(pixels, width, height, idat_size=5)
    parts = [data for kind, data, _ in _chunks(split) if kind == b"IDAT"]
    assert len(parts) > 1 and all(len(part) <= 5 for part in parts)
    assert b"".join(parts) == [data for kind, data, _ in _chunks(whole) if kind == b"IDAT"][0]
    assert png_reader.read_png(split).rows() == pixels


@pytest.mark.parametrize("level", range(10))
def test_every_compression_level_decodes(level):
    pixels, width, height = _random_image(seeded(level), 9)
    assert png_reader.read_png(png_writer.write_png(pixels, width, height, level=level)).rows() == pixels


def test_rgb_entry_point_and_pixel_entry_point_agree():
    pixels, width, height = _random_image(seeded(8), 10)
    raw = bytes(c for row in pixels for pixel in row for c in pixel)
    assert png_writer.pack_pixels(pixels, width, height) == raw
    assert png_writer.write_png_rgb(raw, width, height) == png_writer.write_png(pixels, width, height)
    assert png_writer.write_png_rgb(bytearray(raw), width, height) == png_writer.write_png_rgb(memoryview(raw), width, height)


def test_output_is_deterministic():
    pixels, width, height = _random_image(seeded(9), 10)
    assert png_writer.write_png(pixels, width, height) == png_writer.write_png([list(r) for r in pixels], width, height)


def test_alternative_pixel_containers():
    rows = (((1, 2, 3), [4, 5, 6]), [b"\x07\x08\x09", (10, 11, 12)])
    png = png_writer.write_png(rows, 2, 2)
    assert png_reader.read_png(png).rows() == [[(1, 2, 3), (4, 5, 6)], [(7, 8, 9), (10, 11, 12)]]


def test_largest_allowed_dimensions_are_accepted():
    assert png_writer.check_dimensions(png_common.MAX_DIMENSION, 1) == (png_common.MAX_DIMENSION, 1)
    assert png_writer.check_dimensions(4096, 4096) == (4096, 4096)


@pytest.mark.parametrize("width,height", [
    (0, 1), (1, 0), (-1, 5), (png_common.MAX_DIMENSION + 1, 1), (1, png_common.MAX_DIMENSION + 1),
    (8192, 8192), (True, 1), (1.0, 1), ("1", 1), (None, 1),
])
def test_bad_dimensions_are_rejected(width, height):
    with pytest.raises(InputError):
        png_writer.write_png([[(0, 0, 0)]], width, height)
    with pytest.raises(InputError):
        png_writer.write_png_rgb(b"\x00\x00\x00", width, height)


@pytest.mark.parametrize("pixels", [
    [],
    [[(0, 0, 0)], [(0, 0, 0)]],
    [[(0, 0, 0), (0, 0, 0)]],
    [[(0, 0)]],
    [[(0, 0, 0, 0)]],
    [[(256, 0, 0)]],
    [[(0, -1, 0)]],
    [[(0, 0, 1.0)]],
    [[(True, 0, 0)]],
    [[(0, 0, "0")]],
    [["abc"]],
    [[None]],
    [[7]],
    [b"\x00\x00\x00"],
    ["abc"],
    [None],
    b"\x00\x00\x00",
    "pixels",
    None,
    ((0, 0, 0) for _ in range(1)),
])
def test_bad_pixels_are_rejected(pixels):
    with pytest.raises(InputError):
        png_writer.write_png(pixels, 1, 1)


def test_bad_options_are_rejected():
    raw = bytes(3)
    for kwargs in ({"filter_type": 5}, {"filter_type": -1}, {"filter_type": True}, {"level": 10}, {"level": -1},
                   {"idat_size": 0}, {"transparent": (0, 0)}, {"transparent": (0, 0, 256)}, {"transparent": "red"}):
        with pytest.raises(InputError):
            png_writer.write_png_rgb(raw, 1, 1, **kwargs)
    with pytest.raises(InputError):
        png_writer.write_png_rgb(bytes(4), 1, 1)
    with pytest.raises(InputError):
        png_writer.write_png_rgb("abc", 1, 1)
    with pytest.raises(InputError):
        png_writer.filter_scanlines(bytes(2), 1, 1)
    with pytest.raises(InputError):
        png_writer.filter_scanlines(bytes(3), 1, 1, 9)


def test_oversized_chunk_payload_is_rejected(monkeypatch):
    # the real limit is 2**31 - 1 bytes; lower it instead of allocating 2 GiB
    monkeypatch.setattr(png_writer, "MAX_CHUNK_LENGTH", 4)
    assert png_writer.make_chunk(b"tEXt", b"1234")
    with pytest.raises(InputError, match="too large"):
        png_writer.make_chunk(b"tEXt", b"12345")


@pytest.mark.parametrize("kind", [b"IDA", b"IDATA", b"ID1T", b"ID T", "IDAT", None])
def test_bad_chunk_types_are_rejected(kind):
    with pytest.raises(InputError):
        png_writer.make_chunk(kind, b"")


def test_fuzz_round_trip():
    rng = random.Random(42)
    for _ in range(2000):
        pixels, width, height = _random_image(rng, 8)
        kind = rng.choice(png_common.FILTER_TYPES)
        transparent = rng.choice((None, pixels[0][0], (1, 2, 3)))
        png = png_writer.write_png(pixels, width, height, filter_type=kind, level=rng.randint(0, 9),
                                   transparent=transparent, idat_size=rng.choice((1, 7, 64, 1 << 20)))
        image = png_reader.read_png(png)
        assert (image.width, image.height, image.transparent) == (width, height, transparent)
        assert image.rows() == pixels


def test_fuzz_malformed_writer_input_only_raises_input_error():
    rng = random.Random(42)
    junk = (None, "x", 1.5, -1, 256, 1 << 70, True, b"ab", [], (1, 2), (1, 2, 3, 4), object())
    for _ in range(2000):
        pixels, width, height = _random_image(rng, 4)
        rows = [list(row) for row in pixels]
        target = rng.randrange(4)
        y = rng.randrange(height)
        if target == 0:
            rows[y][rng.randrange(width)] = rng.choice(junk)
        elif target == 1:
            pixel = list(rows[y][rng.randrange(width)])
            pixel[rng.randrange(3)] = rng.choice(junk)
            rows[y][rng.randrange(width)] = tuple(pixel)
        elif target == 2:
            rows[y] = rows[y][: rng.randrange(width)] if width > 1 else rng.choice(junk)
        else:
            width, height = rng.choice(junk), height
        try:
            png = png_writer.write_png(rows, width, height)
        except InputError:
            continue
        assert png_reader.read_png(png).width == width  # the mutation happened to keep the input valid


def test_pillow_decodes_our_output():
    image_module = pytest.importorskip("PIL.Image")
    rng = seeded(44)
    for kind in png_common.FILTER_TYPES:
        pixels, width, height = _random_image(rng, 24)
        png = png_writer.write_png(pixels, width, height, filter_type=kind, transparent=(9, 9, 9))
        with image_module.open(io.BytesIO(png)) as image:
            image.load()
            assert image.mode == "RGB" and image.size == (width, height)
            assert image.info.get("transparency") == (9, 9, 9)
            decoded = image.tobytes()
        assert decoded == bytes(c for row in pixels for pixel in row for c in pixel)
