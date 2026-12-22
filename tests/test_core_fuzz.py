"""Seeded randomized tests of the non-parser cores (the PNG reader has its own mutation fuzz).

Every case draws random but valid-or-invalid inputs and checks that only the
plugin's own exceptions escape and that the documented invariants hold.  The
PNG reader, ByteReader, annotation and colour map fuzz live in their module
tests; this file covers region scans (also with failing readers), Hilbert map
rendering, map navigation, pixel parsing and the stored-state decoder.
"""

from __future__ import annotations

import json

import pytest
from _support import random_bytes, seeded

from byte_atlas import bn_adapter as adapter
from byte_atlas.core import colormap, hilbert, navigation, png_reader, regions, renderer
from byte_atlas.core.errors import ByteAtlasError, InputError
from byte_atlas.core.profile import EntropyProfile
from byte_atlas.core.stream import bytes_reader

CASES = 2000


class _ReaderFailure(Exception):
    """Raised by a failing test reader; it must reach the caller unchanged."""


def _structured(rng, size):
    """Random data mixed with zero, 0xFF and text runs, so scans find, merge and refine regions."""
    parts = []
    while sum(len(part) for part in parts) < size:
        kind = rng.randrange(4)
        run = rng.randrange(1, 1200)
        if kind == 0:
            parts.append(random_bytes(rng, run))
        elif kind == 1:
            parts.append(bytes(run))
        elif kind == 2:
            parts.append(b"\xff" * run)
        else:
            parts.append((b"the quick brown fox " * (run // 20 + 1))[:run])
    return b"".join(parts)[:size]


def _faulty_reader(rng, data):
    """A reader over ``data`` that, after some calls, raises, returns short data or the wrong type."""
    good = bytes_reader(data)
    mode = rng.choice(("raise", "short", "type", "long"))
    after = rng.randrange(0, 4)
    calls = [0]

    def read(offset, size):
        calls[0] += 1
        if calls[0] <= after:
            return good(offset, size)
        if mode == "raise":
            raise _ReaderFailure(offset)
        if mode == "short":
            return good(offset, size)[: max(size - 1 - rng.randrange(4), 0)]
        if mode == "long":
            return good(offset, size) + b"\x00"
        return 12345

    return read


def _check_scan(scan, base, size, limit):
    assert isinstance(scan, regions.RegionScan)
    assert len(scan.regions) <= limit
    assert scan.dropped >= 0 and (scan.dropped == 0 or scan.truncated)
    previous_end = base
    for region in scan.regions:
        assert region.length >= 1
        assert previous_end <= region.start and region.end <= base + size  # sorted, inside, no overlap
        assert 0.0 <= region.mean_entropy <= region.peak_entropy + 1e-9 <= 8.0 + 1e-9
        previous_end = region.end


def test_region_scans_hold_their_invariants():
    rng = seeded(2026)
    for case in range(CASES):
        size = rng.randrange(0, 4097)
        data = _structured(rng, size)
        offset = rng.randrange(0, 64)
        padded = random_bytes(rng, offset) + data + random_bytes(rng, rng.randrange(0, 16))
        base = rng.choice((0, 0x1000, 0x400000, (1 << 64) - 1 - size))
        limit = rng.randrange(1, 12)
        options = dict(
            offset=offset,
            base=base,
            block=rng.choice((1, 16, 64, 100, 256, 1024)),
            threshold=rng.uniform(0.0, 8.0),
            limit=limit,
            relative=rng.random() < 0.5,
            refine=rng.random() < 0.5,
            merge_gap=rng.randrange(0, 4),
            chunk=rng.choice((1, 7, 64, 4096, 1 << 22)),
        )
        if rng.random() < 0.3:
            options["min_length"] = rng.randrange(1, 2048)
        if rng.random() < 0.2 and size:
            options["profile"] = EntropyProfile(offset + size)
        scan = regions.scan_source(bytes_reader(padded), size, **options)
        _check_scan(scan, base, size, limit)
        if case % 4 == 0:
            again = regions.find_regions(data, base=base, block=options["block"], threshold=options["threshold"],
                                         limit=limit, relative=options["relative"], refine=options["refine"],
                                         merge_gap=options["merge_gap"], min_length=options.get("min_length"))
            assert again == scan  # the reader offset and chunking never change the result


def test_region_scans_with_failing_readers_raise_only_input_errors_or_the_readers_own():
    rng = seeded(7)
    outcomes = set()
    for _ in range(CASES):
        size = rng.randrange(1, 3000)
        data = _structured(rng, size)
        reader = _faulty_reader(rng, data)
        try:
            scan = regions.scan_source(reader, size, block=rng.choice((16, 64, 256)),
                                       threshold=rng.uniform(0.0, 8.0), refine=rng.random() < 0.5,
                                       chunk=rng.choice((32, 500, 4096)), relative=rng.random() < 0.5)
        except InputError:
            outcomes.add("input")
        except _ReaderFailure:
            outcomes.add("reader")
        else:
            _check_scan(scan, 0, size, regions.DEFAULT_LIMIT)  # every failure came after the last read
            outcomes.add("ok")
    assert outcomes == {"input", "reader", "ok"}


def test_region_scans_reject_bad_options_with_input_errors():
    rng = seeded(11)
    bad_values = (-1, 1.5, True, None, "8", 10 ** 30, float("nan"), float("inf"), 9.0, -0.5)
    keys = ("offset", "base", "block", "threshold", "min_length", "limit", "merge_gap", "chunk", "relative", "refine")
    for _ in range(CASES):
        key = rng.choice(keys)
        value = rng.choice(bad_values)
        try:
            scan = regions.scan_source(bytes_reader(bytes(300)), 300, **{key: value})
        except InputError:
            continue
        assert isinstance(scan, regions.RegionScan)  # some values are valid for some options (a huge min_length)


def _transparent_key_never_drawn(result, fill):
    layout = result.layout
    canvas = result.canvas
    assert len(canvas) == layout.capacity * 3
    if not result.transparent:
        return
    assert layout.capacity > layout.pixels_used  # some pixels are background
    # no data pixel (swatch, hole, outline or marker over it) has the key colour
    raster = hilbert.raster_indices(layout.order)
    for position in range(layout.pixels_used):
        pixel = raster[position] * 3
        assert canvas[pixel:pixel + 3] != fill, position


def test_hilbert_maps_hold_their_invariants():
    rng = seeded(99)
    keys = [colormap.outline_rgb(colour) for colour in colormap.CLASS_COLORS]
    keys += [tuple(colormap.UNBACKED_COLOR), tuple(renderer.MARKER_COLOR), tuple(renderer.BACKGROUND),
             (0, 0, 0), (255, 255, 255), (153, 153, 153)]
    for case in range(CASES):
        order = rng.randrange(0, 5)
        size = rng.randrange(0, 3000)
        data = _structured(rng, size)
        mode = rng.choice(renderer.MODES)
        fill = rng.choice(keys) if rng.random() < 0.7 else tuple(rng.randrange(256) for _ in range(3))
        boundaries = [rng.randrange(0, size + 10) for _ in range(rng.randrange(0, 5))]
        holes = [(rng.randrange(0, size + 10), rng.randrange(0, 500)) for _ in range(rng.randrange(0, 3))]
        marker = rng.randrange(0, size) if size and rng.random() < 0.3 else None
        result = renderer.hilbert_map_source(
            bytes_reader(data), size, order, mode,
            window=rng.choice((1, 16, 256, 4096)),
            background=fill,
            transparent_background=rng.random() < 0.8,
            max_bytes=rng.choice((None, 1, 64, 1000, 10 ** 6)),
            blend=rng.random() < 0.5,
            boundaries=boundaries,
            unbacked=holes,
            marker=marker,
        )
        layout = result.layout
        assert layout.side == 1 << order and layout.pixels_used <= layout.capacity
        assert result.boundaries >= 0 and (result.marker is None) == (marker is None)
        _transparent_key_never_drawn(result, bytes(fill))
        if case % 16 == 0:
            image = png_reader.read_png(result.png)
            assert (image.width, image.height) == (layout.side, layout.side)
            assert image.transparent == (fill if result.transparent else None)


def test_hilbert_maps_with_failing_readers_raise_only_input_errors_or_the_readers_own():
    rng = seeded(5)
    outcomes = set()
    for _ in range(CASES // 4):
        size = rng.randrange(1, 2000)
        reader = _faulty_reader(rng, _structured(rng, size))
        try:
            renderer.hilbert_map_source(reader, size, rng.randrange(1, 4), rng.choice(renderer.MODES),
                                        max_bytes=rng.choice((None, 100)))
        except InputError:
            outcomes.add("input")
        except _ReaderFailure:
            outcomes.add("reader")
        else:
            outcomes.add("ok")
    assert {"input", "reader"} <= outcomes


def test_navigation_round_trips_offsets_and_pixels():
    rng = seeded(31)
    for _ in range(CASES):
        order = rng.randrange(0, renderer.MAX_ORDER + 1)
        length = rng.choice((0, 1, rng.randrange(1, 5000), rng.randrange(1, 10 ** 12)))
        layout = renderer.plan_layout(length, order)
        if length:
            offset = rng.randrange(0, length)
            x, y = navigation.pixel_of_offset(layout, offset)
            start, end = navigation.pixel_range(layout, x, y)
            assert start <= offset < end <= length
        else:
            with pytest.raises(InputError):
                navigation.pixel_of_offset(layout, 0)
        x, y = rng.randrange(0, layout.side), rng.randrange(0, layout.side)
        start, end = navigation.pixel_range(layout, x, y)
        assert 0 <= start <= end <= length
        for bad in ((layout.side, 0), (0, layout.side), (-1, 0)):
            with pytest.raises(InputError):
                navigation.pixel_range(layout, *bad)
        if order <= 6:
            grid = navigation.tiles(layout)
            count = navigation.tiles_per_side(layout.side)
            assert len(grid) == count and all(len(row) == count for row in grid)
            covered = 0
            for row in grid:
                for tile in row:
                    assert 0 <= tile.start <= tile.end <= length
                    covered += tile.end - tile.start
            assert covered == length  # tiles cover every byte exactly once


def test_parse_pixel_accepts_or_rejects_mutated_text_with_input_errors_only():
    rng = seeded(17)
    alphabet = "0123456789 ,()-+x\t\n.;"
    for _ in range(CASES):
        side = rng.choice((1, 2, 64, 512, 1024))
        base = f"{rng.randrange(0, side + 3)}, {rng.randrange(0, side + 3)}"
        text = list(rng.choice((base, f"({base})", base.replace(",", " "))))
        for _ in range(rng.randrange(0, 4)):
            position = rng.randrange(0, len(text) + 1)
            if rng.random() < 0.5 and text:
                del text[min(position, len(text) - 1)]
            else:
                text.insert(position, rng.choice(alphabet))
        value = "".join(text)
        if rng.random() < 0.1:
            value = value.encode("utf-8") + random_bytes(rng, rng.randrange(0, 3))
        if rng.random() < 0.02:
            value = value * 40
        try:
            x, y = navigation.parse_pixel(value, side)
        except InputError:
            continue
        assert 0 <= x < side and 0 <= y < side


def test_stored_state_decoder_never_raises_on_mutated_json():
    rng = seeded(23)
    valid = json.dumps({"format": adapter.STATE_FORMAT, "version": adapter.STATE_VERSION,
                        "annotated": [0x1000, 0x2000, 0x401000]})
    for _ in range(CASES):
        raw = bytearray(valid.encode("utf-8"))
        for _ in range(rng.randrange(1, 6)):
            choice = rng.randrange(4)
            if choice == 0 and raw:
                raw[rng.randrange(len(raw))] ^= 1 << rng.randrange(8)
            elif choice == 1:
                raw = raw[: rng.randrange(len(raw) + 1)]
            elif choice == 2:
                raw.insert(rng.randrange(len(raw) + 1), rng.choice(b'[]{}",:0123456789-e.'))
            else:
                raw = bytearray(b"[" * rng.randrange(1, 3000)) + raw
        text = raw.decode("utf-8", "replace")
        value, version = adapter._parse_state(text)
        assert isinstance(value, list) and isinstance(version, int) and version >= 0
        if version > adapter.STATE_VERSION:
            assert value == []

        class _View:
            def query_metadata(self, key):
                if key == adapter.STATE_KEY:
                    return text
                raise KeyError(key)

        addresses, stored_version = adapter._stored_state(_View())
        assert addresses == sorted(set(addresses))
        assert all(isinstance(item, int) and 0 <= item <= regions.MAX_ADDRESS for item in addresses)
        assert stored_version == version


def test_only_plugin_errors_are_input_errors():
    # the fuzz above relies on InputError being the plugin's own exception type
    assert issubclass(InputError, ByteAtlasError)
