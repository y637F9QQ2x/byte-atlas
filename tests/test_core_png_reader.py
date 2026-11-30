from __future__ import annotations

import base64
import hashlib
import io
import os
import random
import zlib

import pytest
from _support import PNGSUITE, SIGNATURE, chunk, ihdr, png_file, pngsuite, random_bytes, scanlines, seeded, simple_png

from byte_atlas.core import png_reader, png_writer
from byte_atlas.core.errors import InputError, ParseError

# The widely published 1 x 1 PNG holding one red pixel.
RED_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)

# PngSuite (Willem van Schaik, http://www.schaik.com/pngsuite/): SHA-256 of each file, and for
# the 8-bit RGB images the SHA-256 of the decoded RGB data as produced by Pillow 12.2.0.
PNGSUITE_FILES = {
    "basi2c08.png": "b2690d4475cdc39faf5a7d2de20de4e14eb96c6360fa791ec2003b4085ecacde",
    "basn0g08.png": "268d061075d1dd2eeec62b31303d09f6998549e1bfb447a5f09c80a2b0978ac3",
    "basn2c08.png": "c90e86090a625661b19960cafdde6e347d6e32d73837aaae533f66dd3f099506",
    "basn6a08.png": "559c594166eb156f461c9beff0f053196730dc998fdb0d2b801c89e6680860a5",
    "f00n2c08.png": "0fe92b2aa2da04c885d1dbd85c834716f6cdd946364d97dcd597bb79d9e14427",
    "f01n2c08.png": "ef072ec6815ebf9b33e0553d2e4e4e7ed6911860a2512c67bcd10a9f0f09b9de",
    "f02n2c08.png": "ca4b937b3c587d5c007f193a2eec14dc96b0d23ff7d6aa9004e3badd1af9fe8f",
    "f03n2c08.png": "2d101e3ef4f78a69437034671e93fe11faac0cfc4d44210dcca1b944caa886f7",
    "f04n2c08.png": "c365c24153cb69fd3c162f00b296ae23a71a1595645d1aeb0ad23af680d7b4be",
    "oi1n2c16.png": "1e1c28ec0ee5da6224404b4005076dd30e2335a1a80c0ca722046a245c4a2b3b",
    "tbrn2c08.png": "8223d8b0c5f84b149f0c1f0e1f658346e07fcbd03ffc02b2e9eeea1481eb19bf",
    "xc1n0g08.png": "4059f7e6a1c5bac1801f70e09f9ec1e1297dcdce34055c13ab2703d6d9613c7e",
    "xc9n2c08.png": "e252a0e7df3e794e52ce4a831edafef76e7043d0d8d84019db0f7fd0b30e20f4",
    "xcrn0g04.png": "3c0c2a68dd416a7be79400e0e2ceb358ba3191d5309d4bad9dd04b32ff6d5b60",
    "xcsn0g01.png": "71e4b2826f61556eda39f3a93c8769b14d3ac90f135177b9373061199dbef39a",
    "xd0n2c08.png": "c1287690808e809dc5d4fb89d8a7fd69ed93521f290abd42021ca00a061a1ba4",
    "xd3n2c08.png": "00b53c3bbd0641454521b982bc6f6bcfda7c91f1874cefb3a9bac37d80a1a269",
    "xd9n2c08.png": "16e5b40fb2600db1af20fb79ff715c2869255e2d4bef20702f16534e5dd6a847",
    "xdtn0g01.png": "f9d1fb2a708703518368c392c74765a6e3e5b49dbb9717df3974452291032df9",
    "xhdn0g08.png": "318864720c8fc0dbe4884035f2183cc3bd3d92ec60d447879982942600e9fe2e",
    "xlfn0g04.png": "968fd21abb8acf40fbca90676de3abcb3a6e35b01ba7a3b9190184eafb99c83d",
    "xs1n0g01.png": "776701227c7094dd10b78f508430b8ea4f03471d072096382cbcca628dea1d2b",
    "xs2n0g01.png": "9dd7e93ba9211f0caee09d8f12e37742936c469f45fcad21e577c9f0640cf99e",
    "xs4n0g01.png": "166c8633d116d1c26631cb98f3a75340cf4385fa7ae6a67913bc78e709bcb30d",
    "xs7n0g01.png": "7a380568beeac969908196ac89cd2347c96ac2f26fdc2b8e0314b62c59f0e308",
    "z00n2c08.png": "e4767d3259e1b331c9ece9fb07fc30f385879ac12b3cd0e1cb923f3bfac81dcf",
    "z03n2c08.png": "939abfc6e0a3e349bb5bcd8c4e427a6cdb2c7e0c23a773aefa1c4fc9f07e4cb4",
    "z06n2c08.png": "21652fe42f472acd83dcb207806add5737db0020b21d6b38b0a00be3e9e37990",
    "z09n2c08.png": "98d90a7e61aa1a9ac9d99af44dd25c70cd5a7b4a11a85da60f82923e18a78f9f",
}
DECODED_RGB = {
    "basn2c08.png": "3ff78c7d0ac9033c81fbcc389478d7a594ef5508979e1b6a63cfd5b7f1949beb",
    "f00n2c08.png": "48ebbeec090aeee19eaf5c530de7206558ebeb7e764b3d64622b23f7d35d8c34",
    "f01n2c08.png": "83c42af816dfbfe062ab0556496475918886770ae49282f0cf9772a0c0429006",
    "f02n2c08.png": "e23c806d2ff0b835bf8106530be6fe47a9c252780904931525ce44a72c7e937e",
    "f03n2c08.png": "fa2426c1c6eae9e320c1dd24934dfd2174441e3d6c2c89b58f26568073715b4e",
    "f04n2c08.png": "0e5f940eb50e220ecc68536b9adc6dd8f408c7d069a080b7865a999e99e1a405",
    "tbrn2c08.png": "ebefb12e340b9af9e649bebb3506b17e89726a47af24cfa9fd03a918ee5599c3",
    "z00n2c08.png": "2d2e86be37826088a285f0420d94744c522bdb162202ab5ea5fc3c14a1fb3aae",
    "z03n2c08.png": "2d2e86be37826088a285f0420d94744c522bdb162202ab5ea5fc3c14a1fb3aae",
    "z06n2c08.png": "2d2e86be37826088a285f0420d94744c522bdb162202ab5ea5fc3c14a1fb3aae",
    "z09n2c08.png": "2d2e86be37826088a285f0420d94744c522bdb162202ab5ea5fc3c14a1fb3aae",
}
UNSUPPORTED = ["basi2c08.png", "basn0g08.png", "basn6a08.png", "oi1n2c16.png"]
CORRUPT = {
    "xs1n0g01.png": "signature",
    "xs2n0g01.png": "signature",
    "xs4n0g01.png": "signature",
    "xs7n0g01.png": "signature",
    "xcrn0g04.png": "signature",
    "xlfn0g04.png": "signature",
    "xhdn0g08.png": "CRC",
    "xcsn0g01.png": "CRC",
    "xc1n0g08.png": "colour type",
    "xc9n2c08.png": "colour type",
    "xd0n2c08.png": "bit depth",
    "xd3n2c08.png": "bit depth",
    "xd9n2c08.png": "bit depth",
    "xdtn0g01.png": "IDAT",
}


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


def test_pngsuite_files_are_intact():
    assert sorted(os.listdir(PNGSUITE)) == sorted(list(PNGSUITE_FILES) + ["PROVENANCE.md"])
    for name, digest in PNGSUITE_FILES.items():
        assert hashlib.sha256(pngsuite(name)).hexdigest() == digest, name


@pytest.mark.parametrize("name", sorted(DECODED_RGB))
def test_pngsuite_rgb_images_decode(name):
    image = png_reader.read_png(pngsuite(name))
    assert (image.width, image.height) == (32, 32)
    assert hashlib.sha256(image.rgb).hexdigest() == DECODED_RGB[name]
    assert image.transparent == ((255, 255, 255) if name == "tbrn2c08.png" else None)


def test_pngsuite_filter_images_use_the_named_filter():
    for kind in range(5):
        chunks = _split(pngsuite(f"f0{kind}n2c08.png"))
        raw = zlib.decompress(b"".join(data for tag, data in chunks if tag == b"IDAT"))
        filters = {raw[row * (1 + 32 * 3)] for row in range(32)}
        assert filters == {kind}, kind


@pytest.mark.parametrize("name", UNSUPPORTED)
def test_pngsuite_formats_outside_rgb8_are_reported_as_unsupported(name):
    with pytest.raises(ParseError, match="unsupported"):
        png_reader.read_png(pngsuite(name))


@pytest.mark.parametrize("name", sorted(CORRUPT))
def test_pngsuite_corrupt_files_are_rejected(name):
    with pytest.raises(ParseError, match=CORRUPT[name]):
        png_reader.read_png(pngsuite(name))


def test_widely_published_red_pixel():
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


def test_pillow_agrees_on_the_pngsuite_images():
    image_module = pytest.importorskip("PIL.Image")
    for name in DECODED_RGB:
        with image_module.open(io.BytesIO(pngsuite(name))) as image:
            image.load()
            assert image.tobytes() == png_reader.read_png(pngsuite(name)).rgb, name


def _seed_files():
    rng = seeded(99)
    files = [RED_PIXEL_PNG, pngsuite("f04n2c08.png"), pngsuite("tbrn2c08.png"), pngsuite("z09n2c08.png")]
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
