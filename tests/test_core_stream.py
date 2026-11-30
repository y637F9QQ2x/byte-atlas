from __future__ import annotations

import random

import pytest

from byte_atlas.core import stream
from byte_atlas.core.errors import InputError


def test_bytes_reader_and_read_exact():
    read = stream.bytes_reader(bytearray(b"abcdef"))
    assert stream.read_exact(read, 1, 3) == b"bcd"
    assert stream.read_exact(read, 6, 0) == b""
    with pytest.raises(InputError, match="returned 2 bytes at offset 4, expected 3"):
        stream.read_exact(read, 4, 3)
    with pytest.raises(InputError, match="instead of bytes"):
        stream.read_exact(lambda offset, size: "text", 0, 1)
    with pytest.raises(InputError):
        stream.read_exact(read, -1, 1)
    with pytest.raises(InputError):
        stream.read_exact(read, 0, -1)
    with pytest.raises(InputError):
        stream.bytes_reader("abc")


def test_check_reader():
    assert stream.check_reader(len) is len
    with pytest.raises(InputError):
        stream.check_reader(b"not callable")


def test_read_chunks_covers_the_range_in_order():
    data = bytes(range(100))
    read = stream.bytes_reader(data)
    pieces = list(stream.read_chunks(read, 10, 75, 20))
    assert [(offset, len(piece)) for offset, piece in pieces] == [(10, 20), (30, 20), (50, 20), (70, 15)]
    assert b"".join(piece for _, piece in pieces) == data[10:85]
    assert list(stream.read_chunks(read, 0, 0)) == []
    with pytest.raises(InputError):
        list(stream.read_chunks(read, 0, 10, 0))


def test_window_groups_coalesce_nearby_windows():
    starts = [0, 10, 20, 5000, 5010, 20000]
    ends = [16, 26, 36, 5016, 5026, 20016]
    groups = list(stream.window_groups(starts, ends, max_span=1 << 20, max_gap=100))
    assert groups == [(0, 3, 0, 36), (3, 5, 5000, 5026), (5, 6, 20000, 20016)]
    capped = list(stream.window_groups(starts[:3], ends[:3], max_span=26, max_gap=100))
    assert capped == [(0, 2, 0, 26), (2, 3, 20, 36)]
    huge = list(stream.window_groups([0], [1000], max_span=10))
    assert huge == [(0, 1, 0, 1000)]
    assert list(stream.window_groups([], [])) == []
    with pytest.raises(InputError):
        list(stream.window_groups([0], []))
    with pytest.raises(InputError):
        list(stream.window_groups([0], [1], max_span=0))


def test_fuzz_window_groups_cover_every_window_once():
    rng = random.Random(42)
    for _ in range(500):
        count = rng.randint(0, 40)
        starts = sorted(rng.randrange(10000) for _ in range(count))
        width = rng.randint(1, 300)
        ends = [start + width for start in starts]
        span = rng.randint(1, 2000)
        gap = rng.randint(0, 500)
        seen = []
        for first, stop, low, high in stream.window_groups(starts, ends, max_span=span, max_gap=gap):
            assert first < stop
            for index in range(first, stop):
                assert low <= starts[index] and ends[index] <= high
            assert high - low <= max(span, width)
            seen.extend(range(first, stop))
        assert seen == list(range(count))
