"""From a pixel of a Hilbert map to the bytes it shows, and back.

The Hilbert curve visits every aligned ``2**j x 2**j`` square of the grid in
one go, so such a square (a *tile*) always shows one contiguous range of the
source.  Reports cut the map into tiles that link to the first address they
show; :func:`pixel_range` and :func:`pixel_of_offset` give the exact mapping
for a single pixel.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Tuple

from .errors import InputError
from .hilbert import d2xy, xy2d
from .renderer import Layout
from .validation import as_int

__all__ = [
    "MAX_TILES_PER_SIDE",
    "MAX_PIXEL_TEXT",
    "Tile",
    "pixel_range",
    "pixel_of_offset",
    "tiles_per_side",
    "tiles",
    "parse_pixel",
]

#: Reports cut maps into at most this many tiles per side (16 x 16 = 256 tiles).
MAX_TILES_PER_SIDE = 16
#: Longest pixel text (after stripping) that is matched at all; longer text cannot be
#: a pixel, and refusing it keeps the regular expression from backtracking over it.
MAX_PIXEL_TEXT = 64

_PIXEL = re.compile(r"^\s*\(?\s*(\d{1,6})\s*[,;\s]\s*(\d{1,6})\s*\)?\s*$")


@dataclass(frozen=True)
class Tile:
    """An aligned square of ``size x size`` pixels with its top-left corner at ``(x, y)``."""

    x: int
    y: int
    size: int
    #: Source offsets ``[start, end)`` shown by the tile (``start == end`` when it holds no data).
    start: int
    end: int


def _check_layout(layout: Layout) -> Layout:
    if not isinstance(layout, Layout):
        raise InputError("layout must be a Layout")
    return layout


def pixel_range(layout: Layout, x: int, y: int) -> Tuple[int, int]:
    """Source offsets ``[start, end)`` shown by pixel ``(x, y)`` (empty past the end of the data)."""
    plan = _check_layout(layout)
    column = as_int(x, "x", 0, plan.side - 1)
    row = as_int(y, "y", 0, plan.side - 1)
    return plan.chunk(xy2d(plan.side, column, row))


def pixel_of_offset(layout: Layout, offset: int) -> Tuple[int, int]:
    """The ``(x, y)`` pixel showing source ``offset``."""
    plan = _check_layout(layout)
    if not plan.length:
        raise InputError("the map holds no data")
    position = as_int(offset, "offset", 0, plan.length - 1) // plan.bytes_per_pixel
    return d2xy(plan.side, position)


def tiles_per_side(side: int) -> int:
    """How many tiles a report puts along each side of a ``side``-pixel map."""
    return min(as_int(side, "side", 1), MAX_TILES_PER_SIDE)


def tiles(layout: Layout) -> List[List[Tile]]:
    """The map cut into ``tiles_per_side`` rows of tiles, top row first."""
    plan = _check_layout(layout)
    count = tiles_per_side(plan.side)
    size = plan.side // count
    area = size * size
    grid: List[List[Tile]] = []
    for row in range(count):
        line: List[Tile] = []
        for column in range(count):
            x, y = column * size, row * size
            first = xy2d(plan.side, x, y) // area * area
            start = min(first * plan.bytes_per_pixel, plan.length)
            end = min((first + area) * plan.bytes_per_pixel, plan.length)
            line.append(Tile(x, y, size, start, end))
        grid.append(line)
    return grid


def parse_pixel(text: object, side: int) -> Tuple[int, int]:
    """Parse ``"x, y"`` (also ``"x y"`` or ``"(x, y)"``) and check it lies on a ``side``-pixel map."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    if not isinstance(text, str):
        raise InputError("enter the pixel as two numbers, for example 120, 64")
    stripped = text.strip()
    if len(stripped) > MAX_PIXEL_TEXT:
        raise InputError("enter the pixel as two numbers, for example 120, 64")
    match = _PIXEL.match(stripped)
    if not match:
        raise InputError(f"{stripped!r} is not a pixel; enter two numbers such as 120, 64")
    x, y = int(match.group(1)), int(match.group(2))
    limit = as_int(side, "side", 1) - 1
    if x > limit or y > limit:
        raise InputError(f"pixel ({x}, {y}) is outside the map; x and y run from 0 to {limit}")
    return x, y
