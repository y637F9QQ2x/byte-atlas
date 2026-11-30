from __future__ import annotations

import random

import pytest
from _support import random_bytes

from byte_atlas.core.bytereader import ByteReader
from byte_atlas.core.errors import InputError, ParseError


def test_big_endian_reads_and_position_tracking():
    reader = ByteReader(b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a")
    assert reader.u8() == 0x01
    assert reader.u16() == 0x0203
    assert reader.offset == 3 and reader.remaining == 7
    assert reader.peek(2) == b"\x04\x05" and reader.offset == 3
    assert reader.u32() == 0x04050607
    reader.skip(1)
    assert reader.read(2) == b"\x09\x0a"
    assert reader.at_end() and reader.remaining == 0
    assert reader.read(0) == b""


def test_reads_past_the_end_raise_parse_error_and_do_not_move():
    reader = ByteReader(b"\x01\x02\x03")
    for call in (lambda: reader.u32(), lambda: reader.read(4), lambda: reader.skip(4), lambda: reader.peek(4)):
        with pytest.raises(ParseError, match="truncated"):
            call()
        assert reader.offset == 0
    with pytest.raises(ParseError, match="negative"):
        reader.read(-1)


def test_bounds_restrict_the_window():
    reader = ByteReader(b"abcdefgh", 2, 5)
    assert reader.offset == 2 and reader.remaining == 3
    assert reader.read(3) == b"cde"
    with pytest.raises(ParseError):
        reader.u8()
    assert ByteReader(bytearray(b"xy")).read(2) == b"xy"
    assert ByteReader(memoryview(b"xy"), 1).read(1) == b"y"


@pytest.mark.parametrize("start,end", [(-1, None), (0, 9), (5, 4), (9, None), (True, None), (0, 2.0)])
def test_invalid_bounds_are_input_errors(start, end):
    with pytest.raises(InputError):
        ByteReader(b"abcdefgh", start, end)


def test_bad_arguments_are_input_errors():
    with pytest.raises(InputError):
        ByteReader("text")
    reader = ByteReader(b"abc")
    for size in (1.0, "1", None, True):
        with pytest.raises(InputError):
            reader.read(size)


def test_fuzz_reader_operations():
    rng = random.Random(42)
    for _ in range(3000):
        data = random_bytes(rng, rng.randint(0, 40))
        start = rng.randint(0, len(data))
        end = rng.randint(start, len(data))
        reader = ByteReader(data, start, end)
        for _ in range(rng.randint(1, 12)):
            operation = rng.randrange(6)
            before = reader.offset
            try:
                if operation == 0:
                    value = reader.u8()
                    assert value == data[before]
                elif operation == 1:
                    assert reader.u16() == int.from_bytes(data[before:before + 2], "big")
                elif operation == 2:
                    assert reader.u32() == int.from_bytes(data[before:before + 4], "big")
                elif operation == 3:
                    size = rng.randint(-2, 10)
                    assert reader.read(size) == data[before:before + size]
                elif operation == 4:
                    reader.skip(rng.randint(0, 10))
                else:
                    size = rng.randint(0, 10)
                    assert reader.peek(size) == data[before:before + size]
                    assert reader.offset == before
            except ParseError:
                assert reader.offset == before
            assert start <= reader.offset <= end
