"""One-dimensional entropy profile: entropy against offset, drawn as a PNG line chart.

This is the classic companion of a Hilbert entropy map (``binwalk -E``): the
x axis is the source offset, so exact positions can be read off.  Blocks are
gathered into at most ``width`` columns; each column shows the range of its
block entropies (light band) and their length-weighted mean (dark line).
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

from .colormap import Rgb, entropy_to_rgb
from .errors import InputError
from .png_writer import write_png_rgb
from .validation import as_int, as_real

__all__ = [
    "DEFAULT_WIDTH",
    "DEFAULT_HEIGHT",
    "MAX_WIDTH",
    "EntropyProfile",
    "ProfileImage",
    "render_profile",
    "tick_offsets",
]

DEFAULT_WIDTH = 1024
DEFAULT_HEIGHT = 200
MAX_WIDTH = 4096
MAX_HEIGHT = 1024

_PAPER: Rgb = (255, 255, 255)
_GRID: Rgb = (225, 225, 225)
_BOUNDARY: Rgb = (150, 150, 150)
_THRESHOLD: Rgb = (220, 0, 0)
_MEAN: Rgb = (20, 20, 20)
_EMPTY: Rgb = (245, 245, 245)


class EntropyProfile:
    """Accumulates block entropies of a ``length``-byte source into ``width`` columns."""

    __slots__ = ("length", "width", "_low", "_high", "_sum", "_bytes")

    def __init__(self, length: int, width: int = DEFAULT_WIDTH) -> None:
        self.length = as_int(length, "length", 0)
        columns = as_int(width, "width", 1, MAX_WIDTH)
        self.width = max(1, min(columns, self.length))
        self._low = array("d", [9.0]) * self.width
        self._high = array("d", [-1.0]) * self.width
        self._sum = array("d", [0.0]) * self.width
        self._bytes = array("d", [0.0]) * self.width

    def column(self, offset: int) -> int:
        """Column holding source ``offset``."""
        position = min(max(as_int(offset, "offset"), 0), max(self.length - 1, 0))
        return min(position * self.width // max(self.length, 1), self.width - 1)

    def add(self, offset: int, length: int, entropy: float) -> None:
        """Record that ``length`` bytes at ``offset`` have ``entropy`` bits per byte."""
        size = as_int(length, "length", 0)
        value = as_real(entropy, "entropy")
        if not size or not 0.0 <= value <= 8.0:
            return
        first = self.column(offset)
        last = self.column(offset + size - 1)
        share = size / (last - first + 1)
        for index in range(first, last + 1):
            if value < self._low[index]:
                self._low[index] = value
            if value > self._high[index]:
                self._high[index] = value
            self._sum[index] += value * share
            self._bytes[index] += share

    def columns(self) -> List[Optional[Tuple[float, float, float]]]:
        """``(low, mean, high)`` of every column, ``None`` for columns without data."""
        out: List[Optional[Tuple[float, float, float]]] = []
        for index in range(self.width):
            if self._high[index] < 0.0:
                out.append(None)
            else:
                mean = self._sum[index] / self._bytes[index]
                out.append((self._low[index], min(max(mean, self._low[index]), self._high[index]), self._high[index]))
        return out


@dataclass(frozen=True)
class ProfileImage:
    png: bytes
    width: int
    height: int


def _y(value: float, height: int) -> int:
    return min(height - 1, max(0, height - 1 - int(round(value / 8.0 * (height - 1)))))


def render_profile(
    profile: EntropyProfile,
    *,
    threshold: Optional[float] = None,
    boundaries: Iterable[int] = (),
    height: int = DEFAULT_HEIGHT,
) -> ProfileImage:
    """Draw ``profile``: y from 0 (bottom) to 8 bits per byte (top), grid lines every 2 bits.

    ``threshold`` (bits per byte) is drawn as a red line and ``boundaries``
    (source offsets) as grey vertical lines.
    """
    if not isinstance(profile, EntropyProfile):
        raise InputError("profile must be an EntropyProfile")
    rows = as_int(height, "height", 16, MAX_HEIGHT)
    width = profile.width
    canvas = bytearray(bytes(_PAPER) * (width * rows))

    def put(x: int, y: int, rgb: Rgb) -> None:
        offset = (y * width + x) * 3
        canvas[offset:offset + 3] = bytes(rgb)

    for bits in (2.0, 4.0, 6.0):
        y = _y(bits, rows)
        for x in range(width):
            put(x, y, _GRID)
    for offset in boundaries:
        position = as_int(offset, "boundary", 0)
        if 0 < position < profile.length:
            x = profile.column(position)
            for y in range(rows):
                put(x, y, _BOUNDARY)
    for x, column in enumerate(profile.columns()):
        if column is None:
            for y in range(rows):
                put(x, y, _EMPTY)
            continue
        low, mean, high = column
        band = entropy_to_rgb(mean / 8.0)
        light = (band[0] + (255 - band[0]) * 3 // 5, band[1] + (255 - band[1]) * 3 // 5, band[2] + (255 - band[2]) * 3 // 5)
        for y in range(_y(high, rows), _y(low, rows) + 1):
            put(x, y, light)
        put(x, _y(mean, rows), _MEAN)
    if threshold is not None:
        level = as_real(threshold, "threshold")
        if 0.0 <= level <= 8.0:
            y = _y(level, rows)
            for x in range(width):
                if x % 6 < 4:  # dashed
                    put(x, y, _THRESHOLD)
    return ProfileImage(write_png_rgb(bytes(canvas), width, rows), width, rows)


def tick_offsets(length: int, ticks: int = 8) -> List[Tuple[float, int]]:
    """``(fraction, offset)`` for ``ticks + 1`` evenly spaced positions from 0 to ``length``."""
    size = as_int(length, "length", 0)
    count = as_int(ticks, "ticks", 1, 64)
    return [(index / count, size * index // count) for index in range(count + 1)]
