"""Hilbert curve: conversion between curve index and grid coordinates.

The curve follows David Hilbert's construction (1891).  The curve of order 0
is the single cell ``(0, 0)``.  The curve of order ``k`` covers a grid of side
``2h`` (``h = 2**(k - 1)``) and runs through its four ``h x h`` quadrants in
turn, each holding a copy of the curve of order ``k - 1`` placed as follows:

* quadrant 0 (``x < h``, ``y < h``): the copy transposed, ``(x, y) -> (y, x)``;
* quadrant 1 (``x < h``, ``y >= h``): the copy moved, ``(x, y) -> (x, y + h)``;
* quadrant 2 (``x >= h``, ``y >= h``): the copy moved, ``(x, y) -> (x + h, y + h)``;
* quadrant 3 (``x >= h``, ``y < h``): the copy reflected in its anti-diagonal
  and moved, ``(x, y) -> (2h - 1 - y, h - 1 - x)``.

On an ``n x n`` grid (``n = 2**order``) the curve therefore starts at
``(0, 0)``, ends at ``(n - 1, 0)``, and consecutive indices are always
horizontally or vertically adjacent cells.  Written in base 4, a curve index
names one quadrant per level, the most significant digit for the largest
quadrants.

The scalar conversions apply these placements one base-4 digit at a time and
run in O(log n).  :func:`curve` and :func:`raster_indices` build whole-curve
tables for the renderer by assembling the four placed copies of the previous
order, which is much faster than calling :func:`d2xy` once per cell.
"""

from __future__ import annotations

from array import array
from typing import Tuple

from .errors import InputError
from .validation import as_int

__all__ = [
    "MAX_ORDER",
    "MAX_TABLE_ORDER",
    "side_for_order",
    "order_for_side",
    "d2xy",
    "xy2d",
    "curve",
    "raster_indices",
]

#: Largest order accepted by the scalar conversions (grid side ``2**32``).
MAX_ORDER = 32
#: Largest order for whole-curve tables (2048 x 2048 = 4,194,304 cells).
MAX_TABLE_ORDER = 11

_INDEX_TYPECODE = "I" if array("I").itemsize >= 4 else "L"


def side_for_order(order: int) -> int:
    """Return the grid side ``2**order`` of a curve of the given order."""
    return 1 << as_int(order, "order", 0, MAX_ORDER)


def order_for_side(n: int) -> int:
    """Return the order of an ``n x n`` curve; ``n`` must be a power of two."""
    side = as_int(n, "n", 1, 1 << MAX_ORDER)
    if side & (side - 1):
        raise InputError(f"n must be a power of two, got {side}")
    return side.bit_length() - 1


def _place(quadrant: int, half: int, x: int, y: int) -> Tuple[int, int]:
    """Where cell ``(x, y)`` of a ``half x half`` curve lands when its copy fills ``quadrant``."""
    if quadrant == 0:
        return y, x
    if quadrant == 1:
        return x, y + half
    if quadrant == 2:
        return x + half, y + half
    return 2 * half - 1 - y, half - 1 - x


def d2xy(n: int, d: int) -> Tuple[int, int]:
    """Return the ``(x, y)`` cell of index ``d`` (``0 <= d < n*n``) on the ``n x n`` curve."""
    levels = order_for_side(n)
    index = as_int(d, "d", 0, n * n - 1)
    x = y = 0
    # Start from the order-0 curve and place it into ever larger quadrants,
    # least significant base-4 digit (smallest quadrants) first.
    for level in range(levels):
        x, y = _place((index >> (2 * level)) & 3, 1 << level, x, y)
    return x, y


def xy2d(n: int, x: int, y: int) -> int:
    """Return the curve index of cell ``(x, y)`` on the ``n x n`` curve (inverse of :func:`d2xy`)."""
    levels = order_for_side(n)
    cx = as_int(x, "x", 0, n - 1)
    cy = as_int(y, "y", 0, n - 1)
    index = 0
    # Find the quadrant holding the cell, largest quadrants first, and undo its placement.
    for level in range(levels - 1, -1, -1):
        half = 1 << level
        if cx < half:
            if cy < half:
                quadrant = 0
                cx, cy = cy, cx
            else:
                quadrant = 1
                cy -= half
        elif cy >= half:
            quadrant = 2
            cx -= half
            cy -= half
        else:
            quadrant = 3
            cx, cy = half - 1 - cy, 2 * half - 1 - cx
        index = (index << 2) | quadrant
    return index


def curve(order: int) -> Tuple[array, array]:
    """Return ``(xs, ys)``: the coordinates of every cell in curve order.

    ``(xs[d], ys[d]) == d2xy(2**order, d)`` for every ``d``.  The arrays use
    typecode ``"H"`` (coordinates are below 2**16).
    """
    levels = as_int(order, "order", 0, MAX_TABLE_ORDER)
    xs = array("H", [0])
    ys = array("H", [0])
    s = 1
    for _ in range(levels):
        top = 2 * s - 1
        low = s - 1
        # the four placed copies of the previous order, as in _place: quadrant 0 transposed,
        # 1 and 2 moved, 3 reflected in its anti-diagonal and moved
        next_x = array("H", ys)
        next_x.extend(xs)
        next_x.extend(x + s for x in xs)
        next_x.extend(top - y for y in ys)
        raised = array("H", (y + s for y in ys))
        next_y = array("H", xs)
        next_y.extend(raised)
        next_y.extend(raised)
        next_y.extend(low - x for x in xs)
        xs, ys = next_x, next_y
        s <<= 1
    return xs, ys


def raster_indices(order: int) -> array:
    """Return ``r`` with ``r[d] == y * 2**order + x`` for cell ``d`` of the curve.

    ``r`` maps a curve index to a row-major pixel index (row 0 at the top).
    """
    levels = as_int(order, "order", 0, MAX_TABLE_ORDER)
    xs, ys = curve(levels)
    return array(_INDEX_TYPECODE, [(y << levels) | x for x, y in zip(xs, ys)])
