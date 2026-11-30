"""Hilbert curve: conversion between curve index and grid coordinates.

The curve is the one produced by the iterative ``d2xy``/``xy2d`` algorithm in
Wikipedia's "Hilbert curve" article.  On an ``n x n`` grid (``n`` a power of
two, ``n = 2**order``) it starts at ``(0, 0)`` and ends at ``(n - 1, 0)``, and
consecutive indices are always horizontally or vertically adjacent cells.  For
odd orders the curve equals Hilbert's Hamiltonian walk of OEIS A059252 (x) and
A059253 (y); for even orders it is that walk transposed (checked against the
OEIS b-files up to order 8 by the test suite).

Both scalar conversions are iterative and run in O(log n).  :func:`curve` and
:func:`raster_indices` build whole-curve tables for the renderer by repeatedly
assembling four transformed copies of the previous order, which is much faster
than calling :func:`d2xy` once per cell.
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


def d2xy(n: int, d: int) -> Tuple[int, int]:
    """Return the ``(x, y)`` cell of index ``d`` (``0 <= d < n*n``) on the ``n x n`` curve."""
    order_for_side(n)
    t = as_int(d, "d", 0, n * n - 1)
    x = y = 0
    s = 1
    while s < n:
        rx = (t >> 1) & 1
        ry = (t ^ rx) & 1
        if not ry:
            if rx:
                x = s - 1 - x
                y = s - 1 - y
            x, y = y, x
        if rx:
            x += s
        if ry:
            y += s
        t >>= 2
        s <<= 1
    return x, y


def xy2d(n: int, x: int, y: int) -> int:
    """Return the curve index of cell ``(x, y)`` on the ``n x n`` curve (inverse of :func:`d2xy`)."""
    order_for_side(n)
    cx = as_int(x, "x", 0, n - 1)
    cy = as_int(y, "y", 0, n - 1)
    d = 0
    s = n >> 1
    while s:
        rx = 1 if cx & s else 0
        ry = 1 if cy & s else 0
        d += s * s * ((3 * rx) ^ ry)
        cx &= s - 1
        cy &= s - 1
        if not ry:
            if rx:
                cx = s - 1 - cx
                cy = s - 1 - cy
            cx, cy = cy, cx
        s >>= 1
    return d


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
        # quadrant 0: transpose; 1: shift up; 2: shift up and right; 3: anti-transpose, shift right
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
