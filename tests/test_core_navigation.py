from __future__ import annotations

import os
import random
import time

import pytest

from byte_atlas.core import hilbert, navigation, renderer
from byte_atlas.core.errors import InputError


def test_pixel_range_and_offset_are_inverse():
    layout = renderer.plan_layout(1000, 4)  # 4 bytes per pixel, 250 pixels
    for offset in (0, 3, 4, 517, 999):
        x, y = navigation.pixel_of_offset(layout, offset)
        start, end = navigation.pixel_range(layout, x, y)
        assert start <= offset < end and end - start <= 4
    assert navigation.pixel_of_offset(layout, 0) == (0, 0)
    end_x, end_y = hilbert.d2xy(16, 255)
    assert navigation.pixel_range(layout, end_x, end_y) == (1000, 1000)  # past the data
    with pytest.raises(InputError):
        navigation.pixel_of_offset(layout, 1000)
    with pytest.raises(InputError):
        navigation.pixel_of_offset(renderer.plan_layout(0, 2), 0)
    with pytest.raises(InputError):
        navigation.pixel_range(layout, 16, 0)
    with pytest.raises(InputError):
        navigation.pixel_range("layout", 0, 0)


@pytest.mark.parametrize("order", range(0, 7))
def test_tiles_cover_contiguous_ranges(order):
    length = 3 * 4 ** order - 5 if order else 1
    layout = renderer.plan_layout(length, order)
    grid = navigation.tiles(layout)
    count = navigation.tiles_per_side(layout.side)
    assert len(grid) == count and all(len(row) == count for row in grid)
    ranges = sorted((tile.start, tile.end) for row in grid for tile in row)
    covered = [(a, b) for a, b in ranges if a < b]
    assert covered[0][0] == 0 and covered[-1][1] == length
    assert all(left[1] == right[0] for left, right in zip(covered, covered[1:]))  # no gaps, no overlap
    for row in grid:
        for tile in row:
            for dy in range(tile.size):
                for dx in range(tile.size):
                    start, end = navigation.pixel_range(layout, tile.x + dx, tile.y + dy)
                    if start < end:
                        assert tile.start <= start and end <= tile.end


def test_tiles_per_side():
    assert [navigation.tiles_per_side(side) for side in (1, 2, 8, 16, 512, 1024)] == [1, 2, 8, 16, 16, 16]
    with pytest.raises(InputError):
        navigation.tiles_per_side(0)


@pytest.mark.parametrize("text,expected", [
    ("12, 34", (12, 34)), ("12 34", (12, 34)), ("(12,34)", (12, 34)), (" 0 ; 511 ", (0, 511)), (b"7,8", (7, 8)),
])
def test_parse_pixel(text, expected):
    assert navigation.parse_pixel(text, 512) == expected


@pytest.mark.parametrize("text", ["", "12", "a, b", "1, 2, 3", "-1, 4", "1.5, 2", None, 5, "512, 0", "3, 999999"])
def test_parse_pixel_rejects_bad_input(text):
    with pytest.raises(InputError):
        navigation.parse_pixel(text, 512)


def test_long_pixel_text_is_refused_quickly():
    # the regular expression backtracks quadratically over long whitespace runs: such text is refused unmatched
    started = time.perf_counter()
    for text in ("1" + " " * 100000 + "x", "1" + " " * 78 + "2", "\t" * 50000 + "1," + " " * 50000 + "2y"):
        with pytest.raises(InputError):
            navigation.parse_pixel(text, 512)
    elapsed = time.perf_counter() - started
    if os.environ.get("BYTE_ATLAS_PERF"):  # timing is opt-in; the refusals above always run
        assert elapsed < 1.0  # an algorithmic regression guard, not a benchmark
    with pytest.raises(InputError, match="enter the pixel as two numbers"):
        navigation.parse_pixel("7" * (navigation.MAX_PIXEL_TEXT + 1), 512)
    # padding around a pixel is stripped first, however long it is
    assert navigation.parse_pixel(" " * 100000 + "12, 7" + "\n" * 1000, 512) == (12, 7)
    assert navigation.parse_pixel("  12   7  ", 512) == (12, 7)
    assert navigation.parse_pixel("(12;7)", 512) == (12, 7)
    assert navigation.parse_pixel("12, 7", 512) == (12, 7)


def test_fuzz_tile_and_pixel_mapping():
    rng = random.Random(42)
    for _ in range(300):
        order = rng.randint(0, 6)
        length = rng.randint(1, 5 * 4 ** order)
        layout = renderer.plan_layout(length, order)
        offset = rng.randrange(length)
        x, y = navigation.pixel_of_offset(layout, offset)
        start, end = navigation.pixel_range(layout, x, y)
        assert start <= offset < end
        size = layout.side // navigation.tiles_per_side(layout.side)
        tile = navigation.tiles(layout)[y // size][x // size]
        assert tile.start <= offset < tile.end
