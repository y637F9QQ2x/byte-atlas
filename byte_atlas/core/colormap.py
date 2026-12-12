"""Colour maps used by the renderer.  Every colour is an 8-bit ``(r, g, b)`` triple."""

from __future__ import annotations

import math
from typing import Any, Sequence, Tuple

from .errors import InputError
from .validation import as_int, as_real, as_rgb

__all__ = [
    "Rgb",
    "CLASS_COLORS",
    "UNBACKED_COLOR",
    "entropy_to_rgb",
    "class_to_rgb",
    "value_to_rgb",
    "heat_to_rgb",
    "blend_class_colors",
    "outline_rgb",
    "hex_color",
]

Rgb = Tuple[int, int, int]

#: Colours of the five byte classes (see ``entropy.byte_class``): black for
#: the zero byte, blue for printable ASCII, green for ASCII control
#: characters, red for high bytes and white for 0xFF (padding, erased flash).
CLASS_COLORS: Tuple[Rgb, Rgb, Rgb, Rgb, Rgb] = (
    (0, 0, 0),  # 0: zero byte
    (40, 100, 220),  # 1: printable ASCII (blue)
    (40, 160, 70),  # 2: ASCII control (green)
    (210, 40, 40),  # 3: high byte 0x80-0xFE (red)
    (255, 255, 255),  # 4: 0xFF (white)
)

#: Pixels that only show zero-fill memory with no file bytes behind it
#: (``.bss``): green 0 with red and blue non-zero.  The entropy, heat and
#: value maps never produce such a colour, and every class colour with
#: non-zero red has at least 0.19 times as much green, so neither a class
#: colour nor a blend of them can be this one: it cannot be mistaken for data.
UNBACKED_COLOR: Rgb = (96, 0, 96)


def _unit(value: Any, name: str) -> float:
    """Clamp a number into [0, 1]; NaN becomes 0."""
    level = as_real(value, name)
    if math.isnan(level) or level <= 0.0:
        return 0.0
    if level >= 1.0:
        return 1.0
    return level


def _level(fraction: float) -> int:
    """Map a fraction in [0, 1] to 0..255, rounding half up."""
    return int(fraction * 255.0 + 0.5)


def entropy_to_rgb(val: float) -> Rgb:
    """Map a normalised entropy to a colour: blue (0.0) -> green (0.5) -> red (1.0).

    Each half is a linear blend of two primaries, so ``r + g + b == 255`` for
    every input.  Values are clamped to ``[0, 1]`` and NaN maps to blue.
    """
    level = _unit(val, "val")
    if level <= 0.5:
        green = _level(level * 2.0)
        return (0, green, 255 - green)
    red = _level((level - 0.5) * 2.0)
    return (red, 255 - red, 0)


def class_to_rgb(cls: int) -> Rgb:
    """Return the colour of byte class ``cls`` (0 zero, 1 printable, 2 control, 3 high, 4 0xFF)."""
    return CLASS_COLORS[as_int(cls, "cls", 0, len(CLASS_COLORS) - 1)]


def blend_class_colors(counts: Sequence[int]) -> Rgb:
    """Mix the class colours in proportion to ``counts`` (one count per class).

    A pixel with 49% zero bytes and 51% printable bytes becomes a darker blue
    instead of pure "printable" blue.  All-zero counts give black.
    """
    if isinstance(counts, (str, bytes)) or not isinstance(counts, Sequence) or len(counts) != len(CLASS_COLORS):
        raise InputError(f"counts must be a sequence of {len(CLASS_COLORS)} integers")
    values = [as_int(count, "count", 0) for count in counts]
    total = sum(values)
    if not total:
        return CLASS_COLORS[0]
    half = total // 2
    return (
        (sum(c * rgb[0] for c, rgb in zip(values, CLASS_COLORS)) + half) // total,
        (sum(c * rgb[1] for c, rgb in zip(values, CLASS_COLORS)) + half) // total,
        (sum(c * rgb[2] for c, rgb in zip(values, CLASS_COLORS)) + half) // total,
    )


def outline_rgb(rgb: Any) -> Rgb:
    """Colour of an outline drawn over ``rgb``: 60% towards white on dark colours, towards black on light ones.

    Neither blend can produce magenta (255, 0, 255), the transparent
    background key: blending towards white lifts green to at least 153, and
    blending towards black keeps red at most 102.
    """
    red, green, blue = as_rgb(rgb, "rgb")
    if 299 * red + 587 * green + 114 * blue < 140000:
        return (red + (255 - red) * 3 // 5, green + (255 - green) * 3 // 5, blue + (255 - blue) * 3 // 5)
    return (red * 2 // 5, green * 2 // 5, blue * 2 // 5)


def value_to_rgb(value: int) -> Rgb:
    """Grey level of a byte value: 0x00 is black, 0xFF is white."""
    level = as_int(value, "value", 0, 255)
    return (level, level, level)


def heat_to_rgb(val: float) -> Rgb:
    """Black -> red -> yellow -> white ramp (red, then green, then blue rise in thirds)."""
    level = _unit(val, "val") * 3.0
    return (
        _level(min(level, 1.0)),
        _level(min(max(level - 1.0, 0.0), 1.0)),
        _level(min(max(level - 2.0, 0.0), 1.0)),
    )


def hex_color(rgb: Any) -> str:
    """Format a colour as ``#rrggbb``."""
    red, green, blue = as_rgb(rgb, "rgb")
    return f"#{red:02x}{green:02x}{blue:02x}"
