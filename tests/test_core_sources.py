from __future__ import annotations

import random
import time

import pytest

from byte_atlas.core import sources
from byte_atlas.core.errors import InputError
from byte_atlas.core.sources import Span, SourceMap, SpanReader


def _map():
    return sources.build_source_map([
        (0, 0x400, None, "not mapped (headers)", "", False),
        (0x400, 0x1000, 0x401000, ".text", "r-x", False),
        (0, 0, 0x999, "empty pieces are dropped", "", False),
        (0x1400, 0x800, 0x402000, ".data", "rw-", False),
        (0, 0x200, 0x402800, ".bss", "rw-", True),
    ])


def test_build_source_map_numbers_pieces():
    source_map = _map()
    assert source_map.length == 0x400 + 0x1000 + 0x800 + 0x200
    assert [(s.offset, s.length, s.name) for s in source_map.spans] == [
        (0, 0x400, "not mapped (headers)"), (0x400, 0x1000, ".text"), (0x1400, 0x800, ".data"), (0x1C00, 0x200, ".bss")]
    assert source_map.spans[1].end == 0x1400
    assert source_map.unbacked_ranges() == [(0x1C00, 0x200)]


def test_lookups():
    source_map = _map()
    assert source_map.index_of(0) == 0 and source_map.index_of(0x3FF) == 0 and source_map.index_of(0x400) == 1
    assert source_map.index_of(-1) is None and source_map.index_of(source_map.length) is None
    assert source_map.span_at(0x1500).name == ".data" and source_map.span_at(1 << 40) is None
    assert source_map.address_of(0x10) is None
    assert source_map.address_of(0x410) == 0x401010
    assert source_map.address_of(0x1C01) == 0x402801
    assert source_map.address_of(source_map.length) is None
    assert source_map.offset_of(0x401010) == 0x410
    assert source_map.offset_of(0x402000) == 0x1400
    assert source_map.offset_of(0x500000) is None
    assert source_map.first_mapped(0, 0x500) == (0x400, 0x401000)
    assert source_map.first_mapped(0x500, 0x600) == (0x500, 0x401100)
    assert source_map.first_mapped(0, 0x400) is None
    assert source_map.first_mapped(-5, 2) is None
    assert source_map.names_in(0, source_map.length) == ["not mapped (headers)", ".text", ".data", ".bss"]
    assert source_map.names_in(0, source_map.length, limit=2) == ["not mapped (headers)", ".text", "..."]
    assert source_map.names_in(0x400, 0x401) == [".text"]
    assert source_map.spans[0].address_of(5) is None
    with pytest.raises(InputError):
        source_map.address_of("0x10")


def test_spans_are_validated():
    with pytest.raises(InputError):
        SourceMap([Span(1, 4, 0, None, "x")])  # must start at 0
    with pytest.raises(InputError):
        SourceMap([Span(0, 0, 0, None, "x")])
    with pytest.raises(InputError):
        SourceMap([Span(0, 4, -1, None, "x")])
    with pytest.raises(InputError):
        SourceMap([Span(0, 4, 0, sources.MAX_ADDRESS, "x")])
    with pytest.raises(InputError):
        SourceMap([Span(0, 4, 0, None, 5)])
    with pytest.raises(InputError):
        SourceMap([(0, 4)])
    with pytest.raises(InputError):
        sources.build_source_map([(0, -1, None, "x", "", False)])
    assert SourceMap([]).length == 0


def test_too_many_spans_are_refused(monkeypatch):
    monkeypatch.setattr(sources, "MAX_SPANS", 2)
    with pytest.raises(InputError, match="at most 2 spans"):
        sources.build_source_map([(i, 1, None, "x", "", False) for i in range(3)])


def test_split_by_labels():
    labels = [(0x1000, 0x1800, ".text"), (0x1800, 0x1900, ".rdata"), (0x1880, 0x2000, "overlap"), ("x", 1, "bad")]
    assert sources.split_by_labels(0x800, 0x2400, labels, "segment") == [
        (0x800, 0x1000, "segment"),
        (0x1000, 0x1800, ".text"),
        (0x1800, 0x1900, ".rdata"),
        (0x1900, 0x2000, "overlap"),
        (0x2000, 0x2400, "segment"),
    ]
    assert sources.split_by_labels(0x1100, 0x1200, labels, "segment") == [(0x1100, 0x1200, ".text")]
    assert sources.split_by_labels(5, 5, labels, "segment") == []
    assert sources.split_by_labels(0, 10, [], "whole") == [(0, 10, "whole")]
    with pytest.raises(InputError):
        sources.split_by_labels(10, 5, labels, "x")


def _split_by_labels_reference(start, end, labels, fallback):
    """The original quadratic definition: each piece takes the smallest (start, end, name) label covering it."""
    if start == end:
        return []
    usable = sorted((max(a, start), min(b, end), name) for a, b, name in labels
                    if isinstance(a, int) and isinstance(b, int) and a < b and a < end and b > start)
    cuts = sorted({start, end, *(a for a, _, _ in usable), *(b for _, b, _ in usable)})
    pieces = []
    for left, right in zip(cuts, cuts[1:]):
        name = fallback
        for a, b, label in usable:
            if a <= left < b:
                name = label
                break
        if pieces and pieces[-1][2] == name and pieces[-1][1] == left:
            pieces[-1] = (pieces[-1][0], right, name)
        else:
            pieces.append((left, right, name))
    return pieces


def test_split_by_labels_matches_the_quadratic_definition():
    rng = random.Random(46)
    for _ in range(3000):
        labels = []
        for _ in range(rng.randint(0, 12)):
            a = rng.randint(-20, 120)
            b = a + rng.randint(-5, 60)
            labels.append((a, b, rng.choice("abcdef")))
        if labels and rng.random() < 0.3:
            labels.append(rng.choice(labels))  # duplicates
        if labels and rng.random() < 0.3:
            a, b, _ = rng.choice(labels)
            labels.append((a + 1, max(a + 2, b - 1), "nested"))
        low = rng.randint(0, 60)
        high = low + rng.randint(0, 80)
        assert sources.split_by_labels(low, high, labels, "fallback") == _split_by_labels_reference(
            low, high, labels, "fallback")


def test_split_by_labels_scales_to_many_labels():
    # an algorithmic regression guard, not a benchmark: the quadratic scan took far longer
    labels = [(16 * i, 16 * i + 24, f"s{i}") for i in range(4096)]  # each overlaps the next by 8 bytes
    started = time.perf_counter()
    pieces = sources.split_by_labels(0, 16 * 4096 + 8, labels, "segment")
    assert time.perf_counter() - started < 2.0
    # where two labels overlap, the one that starts first names the piece
    assert pieces == [(16 * i + 8 if i else 0, 16 * i + 24, f"s{i}") for i in range(4096)]


class _Device:
    """Raw reads from a ``bytes`` buffer; ``holes`` are unreadable ranges, ``limit`` caps each read."""

    def __init__(self, data, holes=(), limit=None, explode_at=None):
        self.data, self.holes, self.limit, self.explode_at = data, holes, limit, explode_at
        self.calls = []

    def __call__(self, address, size):
        self.calls.append((address, size))
        if self.explode_at is not None and address == self.explode_at:
            raise RuntimeError("device error")
        for low, high in self.holes:
            if low <= address < high:
                return b""
            if address < low < address + size:
                size = low - address
        if self.limit:
            size = min(size, self.limit)
        return self.data[address:address + size]


def test_span_reader_reads_across_spans():
    data = bytes(range(256)) * 32
    source_map = sources.build_source_map([(0x100, 0x100, 0x5000, "a", "", False), (0x1000, 0x80, None, "b", "", False),
                                           (0, 0x40, 0x9000, "zero", "", True)])
    device = _Device(data)
    reader = SpanReader(source_map, device)
    assert reader(0xF0, 0x20) == data[0x1F0:0x200] + data[0x1000:0x1010]
    assert reader(0x170, 0x50) == data[0x1070:0x1080] + bytes(0x40)
    assert reader(0, 0) == b""
    assert reader.unreadable == 0
    assert all(address < 0x2000 for address, _ in device.calls)  # zero-fill is not read
    with pytest.raises(InputError):
        reader(0x1C0, 1)
    with pytest.raises(InputError):
        SpanReader("map", device)
    with pytest.raises(InputError):
        SpanReader(source_map, "read")


def test_span_reader_pads_what_cannot_be_read():
    data = bytes(range(1, 101))
    source_map = sources.build_source_map([(0, 100, 0, "all", "", False)])
    short = SpanReader(source_map, _Device(data, limit=7))
    assert short(0, 100) == data  # short reads are continued
    holed = SpanReader(source_map, _Device(data, holes=[(40, 50)]))
    assert holed(0, 100) == data[:40] + bytes(60)
    assert holed.unreadable == 60
    broken = SpanReader(source_map, _Device(data, explode_at=0))
    assert broken(0, 10) == bytes(10) and broken.unreadable == 10
    odd = SpanReader(source_map, lambda address, size: 42)
    assert odd(0, 3) == bytes(3)


def test_format_range():
    assert sources.format_range(0x1000, 0x2000) == "[0x1000, 0x2000)"
    with pytest.raises(InputError):
        sources.format_range("a", 1)
