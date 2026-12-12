from __future__ import annotations

import io
import random
import zlib

import pytest
from _support import (
    SIGNATURE,
    chunk,
    encode_png,
    ihdr,
    png_file,
    random_bytes,
    scanlines,
    seeded,
    simple_png,
)

from byte_atlas.core import png_reader, png_writer
from byte_atlas.core.errors import InputError, ParseError

# Every PNG below is generated here, from the PNG specification, by the helpers in _support (which do
# not use the code under test).  The repository bundles no third-party image files.

# One red pixel: IHDR 1 x 1, 8-bit RGB; one scanline with filter type 0 followed by (255, 0, 0).
RED_PIXEL_PNG = png_file(ihdr(1, 1), chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")), chunk(b"IEND"))

SIDE = 32


def _pixels(channels, seed, *, depth=8):
    """``SIDE x SIDE`` pixels of a gradient with a little noise, so every filter type has work to do."""
    rng = seeded(seed)
    width = depth // 8
    return bytes(
        ((x * 8 + y * 5 + channel * 40) ^ rng.randrange(8)) & 0xFF
        for y in range(SIDE) for x in range(SIDE) for channel in range(channels) for _ in range(width)
    )


RGB = _pixels(3, 1)
# The same pixels with a white block in the top-left corner, for the transparent-colour image.
RGB_WITH_WHITE = bytes(255 if (index // 3) % SIDE < 4 and index // (3 * SIDE) < 4 else value
                       for index, value in enumerate(RGB))

#: Images the reader decodes: name -> (PNG, expected RGB bytes, expected transparent colour).
DECODED = {
    "rgb8": (encode_png(RGB, SIDE, SIDE), RGB, None),
    **{f"rgb8-filter-{kind}": (encode_png(RGB, SIDE, SIDE, kind=kind), RGB, None) for kind in range(5)},
    **{f"rgb8-zlib-{level}": (encode_png(RGB, SIDE, SIDE, level=level), RGB, None) for level in (0, 3, 6, 9)},
    "rgb8-trns-white": (encode_png(RGB_WITH_WHITE, SIDE, SIDE, extra_before_idat=[chunk(b"tRNS", b"\x00\xff" * 3)]),
                        RGB_WITH_WHITE, (255, 255, 255)),
}
#: Valid PNG files in formats the reader does not decode.
UNSUPPORTED = {
    "rgb8-adam7": encode_png(RGB, SIDE, SIDE, interlace=1),
    "grey8": encode_png(_pixels(1, 2), SIDE, SIDE, color=0),
    "rgba8": encode_png(_pixels(4, 3), SIDE, SIDE, color=6),
    "rgb16": encode_png(_pixels(3, 4, depth=16), SIDE, SIDE, depth=16),
}


def _corrupt():
    """Damaged files: name -> (PNG, expected message)."""
    good = DECODED["rgb8"][0]
    idat = chunk(b"IDAT", zlib.compress(scanlines([bytes(3)])))
    cases = {}
    for index in range(8):
        damaged = bytearray(good)
        damaged[index] ^= 0x20
        cases[f"signature-byte-{index}"] = (bytes(damaged), "signature")
    cases["signature-cr-for-lf"] = (good.replace(b"\r\n", b"\r\r", 1), "signature")
    cases["signature-lf-for-cr"] = (good.replace(b"\r\n", b"\n\n", 1), "signature")
    header = png_file(ihdr(1, 1))
    cases["ihdr-crc"] = (header[:-1] + bytes((header[-1] ^ 1,)) + idat + chunk(b"IEND"), "CRC")
    cases["idat-crc"] = (header + idat[:-1] + bytes((idat[-1] ^ 1,)) + chunk(b"IEND"), "CRC")
    for color in (1, 9):
        cases[f"colour-type-{color}"] = (png_file(ihdr(1, 1, color=color), idat, chunk(b"IEND")), "colour type")
    for depth in (0, 3, 99):
        cases[f"bit-depth-{depth}"] = (png_file(ihdr(1, 1, depth=depth), idat, chunk(b"IEND")), "bit depth")
    cases["no-idat"] = (png_file(ihdr(1, 1), chunk(b"tEXt", b"k\x00v"), chunk(b"IEND")), "IDAT")
    return cases


CORRUPT = _corrupt()


def _split(png):
    """[(type, data)] of a structurally valid PNG, parsed independently of the reader."""
    out, pos = [], 8
    while pos < len(png):
        length = int.from_bytes(png[pos:pos + 4], "big")
        out.append((png[pos + 4:pos + 8], png[pos + 8:pos + 8 + length]))
        pos += 12 + length
    return out


def _join(chunks):
    return png_file(*(chunk(kind, data) for kind, data in chunks))


@pytest.mark.parametrize("name", sorted(DECODED))
def test_synthetic_rgb_images_decode(name):
    png, rgb, transparent = DECODED[name]
    image = png_reader.read_png(png)
    assert (image.width, image.height) == (SIDE, SIDE)
    assert image.rgb == rgb
    assert image.transparent == transparent


def test_synthetic_filter_images_use_the_named_filter():
    for kind in range(5):
        chunks = _split(DECODED[f"rgb8-filter-{kind}"][0])
        raw = zlib.decompress(b"".join(data for tag, data in chunks if tag == b"IDAT"))
        filters = {raw[row * (1 + SIDE * 3)] for row in range(SIDE)}
        assert filters == {kind}, kind
        assert len(raw) == SIDE * (1 + SIDE * 3)


@pytest.mark.parametrize("name", sorted(UNSUPPORTED))
def test_formats_outside_rgb8_are_reported_as_unsupported(name):
    with pytest.raises(ParseError, match="unsupported"):
        png_reader.read_png(UNSUPPORTED[name])


@pytest.mark.parametrize("name", sorted(CORRUPT))
def test_corrupt_files_are_rejected(name):
    png, message = CORRUPT[name]
    with pytest.raises(ParseError, match=message):
        png_reader.read_png(png)


def test_one_red_pixel_built_from_the_specification():
    image = png_reader.read_png(RED_PIXEL_PNG)
    assert (image.width, image.height, image.rgb) == (1, 1, b"\xff\x00\x00")
    assert image.pixel(0, 0) == (255, 0, 0)
    assert image.rows() == [[(255, 0, 0)]]
    assert image.chunk_types == ("IHDR", "IDAT", "IEND")


def test_pixel_access_is_bounds_checked():
    image = png_reader.read_png(simple_png(3, 2))
    assert image.pixel(2, 1) == tuple(image.rgb[15:18])
    for x, y in ((3, 0), (0, 2), (-1, 0), (0, -1), (True, 0)):
        with pytest.raises(InputError):
            image.pixel(x, y)


def test_parse_chunks_reports_types_offsets_and_criticality():
    chunks = png_reader.parse_chunks(simple_png(2, 2, extra_before_idat=[chunk(b"tEXt", b"k\x00v")]))
    assert [c.kind for c in chunks] == ["IHDR", "tEXt", "IDAT", "IEND"]
    assert chunks[0].offset == 8 and chunks[1].offset == 8 + 25
    assert [c.critical for c in chunks] == [True, False, True, True]


def test_every_truncation_is_rejected():
    png = simple_png(4, 3)
    for size in range(len(png)):
        with pytest.raises(ParseError):
            png_reader.read_png(png[:size])


def test_trailing_data_after_iend_is_rejected():
    with pytest.raises(ParseError, match="trailing"):
        png_reader.read_png(simple_png(2, 2) + b"\x00")


@pytest.mark.parametrize("index", [0, 1, 2])
def test_crc_errors_are_rejected(index):
    png = simple_png(2, 2)
    chunks = _split(png)
    parts = [chunk(kind, data, crc=(zlib.crc32(kind + data) ^ 1) if i == index else None)
             for i, (kind, data) in enumerate(chunks)]
    with pytest.raises(ParseError, match="CRC"):
        png_reader.read_png(png_file(*parts))


@pytest.mark.parametrize("chunks,message", [
    ([chunk(b"IHDR", bytes(12)), chunk(b"IEND")], "13 bytes"),
    ([chunk(b"IHDR", bytes(14)), chunk(b"IEND")], "13 bytes"),
    ([chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")), chunk(b"IEND")], "first chunk"),
    ([chunk(b"IEND")], "first chunk"),
    ([ihdr(0, 1), chunk(b"IEND")], "width"),
    ([ihdr(1, 0), chunk(b"IEND")], "height"),
    ([ihdr(1 << 31, 1), chunk(b"IEND")], "width"),
    ([ihdr(1, 1, compression=1), chunk(b"IEND")], "compression"),
    ([ihdr(1, 1, filter_method=1), chunk(b"IEND")], "filter method"),
    ([ihdr(1, 1, interlace=2), chunk(b"IEND")], "interlace"),
    ([ihdr(1, 1, depth=4, color=2), chunk(b"IEND")], "bit depth"),
    ([ihdr(1, 1, color=5), chunk(b"IEND")], "colour type"),
])
def test_bad_headers_are_rejected(chunks, message):
    with pytest.raises(ParseError, match=message):
        png_reader.read_png(png_file(*chunks))


def test_chunk_structure_errors():
    good = simple_png(1, 1)
    with pytest.raises(ParseError, match="2\\*\\*31"):
        png_reader.read_png(SIGNATURE + (1 << 31).to_bytes(4, "big") + b"IHDR")
    with pytest.raises(ParseError, match="truncated"):
        png_reader.read_png(SIGNATURE + (1000).to_bytes(4, "big") + b"IHDR" + bytes(20))
    for kind in (b"ID@T", b"\x00\x00\x00\x00", b"I DT", b"idat"[:3] + b"\xc3"):
        with pytest.raises(ParseError, match="chunk type"):
            png_reader.read_png(good[:8 + 25] + chunk(kind, b"abc") + good[8 + 25:])
    with pytest.raises(ParseError, match="signature"):
        png_reader.read_png(b"")
    with pytest.raises(ParseError, match="signature"):
        png_reader.read_png(b"GIF89a" + good[6:])
    with pytest.raises(ParseError, match="IEND"):
        png_reader.read_png(SIGNATURE)


@pytest.mark.parametrize("arrangement,message", [
    ("duplicate-ihdr", "duplicate IHDR"),
    ("split-idat", "consecutive"),
    ("no-idat", "no IDAT"),
    ("iend-data", "IEND"),
    ("critical", "unknown critical"),
    ("plte-after-idat", "PLTE must precede IDAT"),
    ("plte-twice", "duplicate PLTE"),
    ("plte-empty", "PLTE length"),
    ("plte-ragged", "PLTE length"),
    ("plte-huge", "PLTE length"),
    ("trns-after-idat", "tRNS must precede IDAT"),
    ("trns-twice", "duplicate tRNS"),
    ("trns-short", "6 bytes"),
    ("trns-deep", "bit depth"),
    ("trns-then-plte", "PLTE must precede tRNS"),
])
def test_chunk_ordering_rules(arrangement, message):
    header = ihdr(1, 1)
    idat = chunk(b"IDAT", zlib.compress(b"\x00\x01\x02\x03"))
    plte = chunk(b"PLTE", bytes(6))
    trns = chunk(b"tRNS", bytes(6))
    end = chunk(b"IEND")
    layouts = {
        "duplicate-ihdr": [header, header, idat, end],
        "split-idat": [header, idat, chunk(b"tEXt", b"x"), idat, end],
        "no-idat": [header, chunk(b"tEXt", b"x"), end],
        "iend-data": [header, idat, chunk(b"IEND", b"x")],
        "critical": [header, chunk(b"ABCD", b""), idat, end],
        "plte-after-idat": [header, idat, plte, end],
        "plte-twice": [header, plte, plte, idat, end],
        "plte-empty": [header, chunk(b"PLTE", b""), idat, end],
        "plte-ragged": [header, chunk(b"PLTE", bytes(4)), idat, end],
        "plte-huge": [header, chunk(b"PLTE", bytes(3 * 257)), idat, end],
        "trns-after-idat": [header, idat, trns, end],
        "trns-twice": [header, trns, trns, idat, end],
        "trns-short": [header, chunk(b"tRNS", bytes(4)), idat, end],
        "trns-deep": [header, chunk(b"tRNS", b"\x01\x00\x00\x00\x00\x00"), idat, end],
        "trns-then-plte": [header, trns, plte, idat, end],
    }
    with pytest.raises(ParseError, match=message):
        png_reader.read_png(png_file(*layouts[arrangement]))


@pytest.mark.parametrize("color,extra,message", [
    (0, [chunk(b"PLTE", bytes(3))], "greyscale"),
    (4, [chunk(b"PLTE", bytes(3))], "greyscale"),
    (6, [chunk(b"tRNS", bytes(6))], "alpha"),
    (4, [chunk(b"tRNS", bytes(2))], "alpha"),
    (3, [], "PLTE is required"),
    (3, [chunk(b"tRNS", b"\x00")], "tRNS must follow PLTE"),
    (3, [chunk(b"PLTE", bytes(6)), chunk(b"tRNS", bytes(3))], "more entries"),
    (0, [chunk(b"tRNS", bytes(6))], "2 bytes"),
])
def test_colour_type_specific_rules(color, extra, message):
    png = png_file(ihdr(1, 1, depth=8, color=color), *extra, chunk(b"IDAT", zlib.compress(bytes(5))), chunk(b"IEND"))
    with pytest.raises(ParseError, match=message):
        png_reader.read_png(png)


def test_palette_larger_than_the_bit_depth_allows():
    png = png_file(ihdr(1, 1, depth=1, color=3), chunk(b"PLTE", bytes(9)), chunk(b"IDAT", zlib.compress(bytes(2))),
                   chunk(b"IEND"))
    with pytest.raises(ParseError, match="bit depth 1"):
        png_reader.read_png(png)


def test_valid_non_rgb_layouts_reach_the_unsupported_check():
    palette = png_file(ihdr(1, 1, depth=8, color=3), chunk(b"PLTE", bytes(6)), chunk(b"tRNS", b"\x00"),
                       chunk(b"IDAT", zlib.compress(bytes(2))), chunk(b"IEND"))
    grey = png_file(ihdr(1, 1, depth=16, color=0), chunk(b"tRNS", b"\x01\x00"), chunk(b"IDAT", zlib.compress(bytes(3))),
                    chunk(b"IEND"))
    for png in (palette, grey):
        with pytest.raises(ParseError, match="unsupported"):
            png_reader.read_png(png)


def test_ancillary_chunks_and_rgb_palettes_are_accepted():
    rgb = bytes(range(12))
    png = simple_png(2, 2, rgb, extra_before_idat=[chunk(b"PLTE", bytes(9)), chunk(b"gAMA", b"\x00\x00\xb1\x8f"),
                                                    chunk(b"abCd", b"anything")],
                     extra_after_idat=[chunk(b"tEXt", b"Comment\x00hi")])
    image = png_reader.read_png(png)
    assert image.rgb == rgb
    assert image.chunk_types == ("IHDR", "PLTE", "gAMA", "abCd", "IDAT", "tEXt", "IEND")


def test_multiple_and_empty_idat_chunks():
    rgb = bytes(range(48))
    stream = zlib.compress(scanlines([rgb[:24], rgb[24:]]))
    parts = [stream[i:i + 3] for i in range(0, len(stream), 3)]
    png = png_file(ihdr(8, 2), chunk(b"IDAT", b""), *(chunk(b"IDAT", part) for part in parts), chunk(b"IDAT", b""),
                   chunk(b"IEND"))
    assert png_reader.read_png(png).rgb == rgb


def _idat_png(width, height, payload):
    return png_file(ihdr(width, height), chunk(b"IDAT", payload), chunk(b"IEND"))


def test_compressed_data_errors():
    rows = scanlines([bytes(6), bytes(6)])
    stream = zlib.compress(rows)
    with pytest.raises(ParseError, match="corrupt zlib"):
        png_reader.read_png(_idat_png(2, 2, b"\x00\x01\x02\x03"))
    with pytest.raises(ParseError, match="truncated zlib"):
        png_reader.read_png(_idat_png(2, 2, stream[:-6]))
    with pytest.raises(ParseError, match="after the end"):
        png_reader.read_png(_idat_png(2, 2, stream + b"\x00"))
    with pytest.raises(ParseError, match="after the end"):
        png_reader.read_png(png_file(ihdr(2, 2), chunk(b"IDAT", stream), chunk(b"IDAT", b"x"), chunk(b"IEND")))
    with pytest.raises(ParseError, match="expected"):
        png_reader.read_png(_idat_png(2, 2, zlib.compress(rows[:-1])))
    with pytest.raises(ParseError, match="more than"):
        png_reader.read_png(_idat_png(2, 2, zlib.compress(rows + b"\x00")))
    with pytest.raises(ParseError):
        dictionary = zlib.compressobj(zdict=b"abc")
        png_reader.read_png(_idat_png(2, 2, dictionary.compress(rows) + dictionary.flush()))


def test_decompression_bomb_is_cut_off():
    bomb = zlib.compress(bytes(16 << 20), 9)  # 16 MiB of zeros in about 16 KiB
    with pytest.raises(ParseError, match="more than"):
        png_reader.read_png(_idat_png(1, 1, bomb))


def test_invalid_filter_type_byte():
    rows = b"\x00" + bytes(3) + b"\x05" + bytes(3)
    with pytest.raises(ParseError, match="filter type 5"):
        png_reader.read_png(_idat_png(1, 2, zlib.compress(rows)))


def test_size_limits():
    with pytest.raises(ParseError, match="per side"):
        png_reader.read_png(_idat_png(20000, 1, zlib.compress(b"")))
    with pytest.raises(ParseError, match="limit"):
        png_reader.read_png(_idat_png(5000, 5000, zlib.compress(b"")))
    small = simple_png(4, 4)
    with pytest.raises(ParseError, match="limit"):
        png_reader.read_png(small, max_pixels=15)
    with pytest.raises(ParseError, match="per side"):
        png_reader.read_png(small, max_dimension=3)
    assert png_reader.read_png(small, max_pixels=16, max_dimension=4).width == 4
    with pytest.raises(ParseError, match="chunks"):
        png_reader.parse_chunks(small, max_chunks=2)
    with pytest.raises(ParseError, match="exceeds"):
        png_reader.parse_chunks(small, max_size=len(small) - 1)
    many = png_file(ihdr(1, 1), *([chunk(b"tEXt", b"")] * png_reader.MAX_CHUNKS), chunk(b"IEND"))
    with pytest.raises(ParseError, match="chunks"):
        png_reader.read_png(many)


@pytest.mark.parametrize("data", ["png", None, 3, [137, 80]])
def test_non_bytes_input_is_rejected(data):
    with pytest.raises(InputError):
        png_reader.read_png(data)


def test_bad_limit_arguments_are_rejected():
    for kwargs in ({"max_pixels": 0}, {"max_dimension": 0}, {"max_pixels": "1"}):
        with pytest.raises(InputError):
            png_reader.read_png(RED_PIXEL_PNG, **kwargs)


def test_bytes_like_input():
    assert png_reader.read_png(bytearray(RED_PIXEL_PNG)).rgb == b"\xff\x00\x00"
    assert png_reader.read_png(memoryview(RED_PIXEL_PNG)).rgb == b"\xff\x00\x00"


def test_decodes_pillow_output_with_adaptive_filters():
    image_module = pytest.importorskip("PIL.Image")
    rng = seeded(21)
    for size in ((1, 1), (5, 3), (33, 17), (64, 64)):
        raw = bytes((x * y + rng.randrange(8)) & 0xFF for y in range(size[1]) for x in range(size[0] * 3))
        image = image_module.frombytes("RGB", size, raw)
        buffer = io.BytesIO()
        image.save(buffer, "PNG", optimize=True, transparency=(1, 2, 3))
        decoded = png_reader.read_png(buffer.getvalue())
        assert decoded.rgb == raw and decoded.transparent == (1, 2, 3)


def test_pillow_agrees_on_the_synthetic_images():
    # An independent decoder confirms both the generated corpus and the reader.
    image_module = pytest.importorskip("PIL.Image")
    for name, (png, rgb, _) in DECODED.items():
        with image_module.open(io.BytesIO(png)) as image:
            image.load()
            assert image.tobytes() == rgb == png_reader.read_png(png).rgb, name
    expected = {"rgb8-adam7": ("RGB", RGB), "grey8": ("L", _pixels(1, 2)), "rgba8": ("RGBA", _pixels(4, 3))}
    for name, (mode, raw) in expected.items():
        with image_module.open(io.BytesIO(UNSUPPORTED[name])) as image:
            image.load()
            assert image.mode == mode and image.size == (SIDE, SIDE) and image.tobytes() == raw, name


def _seed_files():
    rng = seeded(99)
    files = [RED_PIXEL_PNG, DECODED["rgb8-filter-4"][0], DECODED["rgb8-trns-white"][0], DECODED["rgb8-zlib-9"][0]]
    for kind in range(5):
        width, height = rng.randint(1, 6), rng.randint(1, 6)
        raw = random_bytes(rng, width * height * 3)
        files.append(png_writer.write_png_rgb(raw, width, height, filter_type=kind, idat_size=rng.choice((4, 64)),
                                              transparent=(1, 2, 3) if kind == 3 else None))
    return files


def _check_outcome(data):
    try:
        image = png_reader.read_png(data)
    except ParseError:
        return False
    assert 1 <= image.width <= png_reader.MAX_DIMENSION and 1 <= image.height <= png_reader.MAX_DIMENSION
    assert len(image.rgb) == image.width * image.height * 3
    return True


def test_fuzz_raw_byte_mutations():
    rng = random.Random(42)
    seeds = _seed_files()
    accepted = 0
    for _ in range(3000):
        data = bytearray(rng.choice(seeds))
        for _ in range(rng.randint(1, 4)):
            action = rng.randrange(6)
            position = rng.randrange(len(data) + 1)
            if action == 0 and data:
                index = rng.randrange(len(data))
                data[index] ^= 1 << rng.randrange(8)
            elif action == 1 and data:
                data[rng.randrange(len(data))] = rng.randrange(256)
            elif action == 2:
                data[position:position] = random_bytes(rng, rng.randint(1, 16))
            elif action == 3:
                del data[position:position + rng.randint(1, 32)]
            elif action == 4:
                del data[rng.randrange(len(data) + 1):]
            else:
                data[position:position + 4] = rng.choice((b"\xff\xff\xff\xff", b"\x7f\xff\xff\xff", b"\x00\x00\x00\x00"))
        accepted += _check_outcome(bytes(data))
    assert accepted < 3000


def test_fuzz_structure_aware_mutations_with_valid_crcs():
    rng = random.Random(42)
    seeds = [_split(png) for png in _seed_files()]
    outcomes = {True: 0, False: 0}
    for _ in range(3000):
        chunks = [list(item) for item in rng.choice(seeds)]
        for _ in range(rng.randint(1, 3)):
            action = rng.randrange(7)
            index = rng.randrange(len(chunks))
            kind, data = chunks[index]
            if action == 0 and data:
                data = bytearray(data)
                data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
                chunks[index][1] = bytes(data)
            elif action == 1:
                chunks[index][1] = data[: rng.randrange(len(data) + 1)]
            elif action == 2:
                chunks.insert(rng.randrange(len(chunks) + 1), [rng.choice((b"IDAT", b"PLTE", b"tRNS", b"IHDR", b"tEXt",
                                                                          b"IEND", b"XYZW")), random_bytes(rng, rng.randint(0, 8))])
            elif action == 3 and len(chunks) > 1:
                del chunks[index]
            elif action == 4:
                other = rng.randrange(len(chunks))
                chunks[index], chunks[other] = chunks[other], chunks[index]
            elif action == 5 and kind == b"IHDR" and len(data) == 13:
                field = bytearray(data)
                field[rng.randrange(13)] = rng.choice((0, 1, 2, 3, 4, 6, 8, 16, 255))
                chunks[index][1] = bytes(field)
            else:
                chunks.append([kind, data])
        outcomes[_check_outcome(_join(chunks))] += 1
    assert outcomes[False] > 0 and outcomes[True] > 0


def test_fuzz_random_input():
    rng = random.Random(42)
    for index in range(2000):
        body = random_bytes(rng, rng.randint(0, 200))
        data = SIGNATURE + body if index % 2 else body
        assert _check_outcome(data) is False
