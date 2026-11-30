from __future__ import annotations

import ast
import hashlib
import inspect
import random

import pytest
from _support import seeded

from byte_atlas.core import hilbert
from byte_atlas.core.errors import InputError

# OEIS A059252 / A059253, "Hilbert's Hamiltonian walk on N X N projected onto x axis" /
# "... onto y axis", terms 0..63, copied from the b-files
# https://oeis.org/A059252/b059252.txt and https://oeis.org/A059253/b059253.txt.
A059252 = (
    0, 0, 1, 1, 2, 3, 3, 2, 2, 3, 3, 2, 1, 1, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1, 2, 2, 3, 3, 3, 2, 2, 3,
    4, 5, 5, 4, 4, 4, 5, 5, 6, 6, 7, 7, 7, 6, 6, 7, 7, 7, 6, 6, 5, 4, 4, 5, 5, 4, 4, 5, 6, 6, 7, 7,
)
A059253 = (
    0, 1, 1, 0, 0, 0, 1, 1, 2, 2, 3, 3, 3, 2, 2, 3, 4, 4, 5, 5, 6, 7, 7, 6, 6, 7, 7, 6, 5, 5, 4, 4,
    4, 4, 5, 5, 6, 7, 7, 6, 6, 7, 7, 6, 5, 5, 4, 4, 3, 2, 2, 3, 3, 3, 2, 2, 1, 1, 0, 0, 0, 1, 1, 0,
)
# SHA-256 over the terms (one byte each) of the same b-files: all 65536 terms (n = 0..65535),
# and the first 16384 terms.
A059252_SHA256 = "71896249347d2c99f7e4815c0e30946510a53e3b7e0f5354bd43b65f4947a047"
A059253_SHA256 = "be7479844146d8592ca533484b1b6f22b0660ffb9de4658beb753900a54e386c"
A059252_16384_SHA256 = "3ec89a3b7bc76f61dc78b30277cd577d1105439219e504f29865ba93cd0fa279"
A059253_16384_SHA256 = "3bea389c31026089fee22ff4c8bab27f9f5572561b0eda2bad47d8f36baabccb"


def _digest(values) -> str:
    # one byte per term (an array("H") would otherwise contribute its raw two-byte items)
    return hashlib.sha256(bytes(list(values))).hexdigest()


def test_odd_orders_follow_the_oeis_walk():
    for n in (2, 8):
        for d in range(n * n):
            assert hilbert.d2xy(n, d) == (A059252[d], A059253[d]), (n, d)


def test_even_orders_follow_the_transposed_oeis_walk():
    assert hilbert.d2xy(1, 0) == (0, 0)
    for d in range(16):
        assert hilbert.d2xy(4, d) == (A059253[d], A059252[d]), d


def test_order_4_table():
    # The order-2 curve (n = 4) written out cell by cell.
    expected = [(0, 0), (1, 0), (1, 1), (0, 1), (0, 2), (0, 3), (1, 3), (1, 2),
                (2, 2), (2, 3), (3, 3), (3, 2), (3, 1), (2, 1), (2, 0), (3, 0)]
    assert [hilbert.d2xy(4, d) for d in range(16)] == expected
    assert [hilbert.xy2d(4, x, y) for x, y in expected] == list(range(16))


def test_order_8_curve_matches_the_full_oeis_b_files():
    xs, ys = hilbert.curve(8)
    assert len(xs) == len(ys) == 65536
    # even order: x is the OEIS y-projection and y the x-projection
    assert _digest(ys) == A059252_SHA256
    assert _digest(xs) == A059253_SHA256
    scalar = [hilbert.d2xy(256, d) for d in range(65536)]
    assert _digest(y for _, y in scalar) == A059252_SHA256
    assert _digest(x for x, _ in scalar) == A059253_SHA256


def test_order_7_curve_matches_the_oeis_prefix():
    xs, ys = hilbert.curve(7)
    assert _digest(xs) == A059252_16384_SHA256
    assert _digest(ys) == A059253_16384_SHA256


@pytest.mark.parametrize("order", range(0, 8))
def test_bijection_over_every_cell(order):
    n = 1 << order
    seen = set()
    for d in range(n * n):
        x, y = hilbert.d2xy(n, d)
        assert 0 <= x < n and 0 <= y < n
        assert hilbert.xy2d(n, x, y) == d
        seen.add((x, y))
    assert len(seen) == n * n


@pytest.mark.parametrize("order", range(1, 8))
def test_consecutive_indices_are_adjacent_cells(order):
    xs, ys = hilbert.curve(order)
    for d in range(1, len(xs)):
        assert abs(xs[d] - xs[d - 1]) + abs(ys[d] - ys[d - 1]) == 1, d


@pytest.mark.parametrize("order", [1, 2, 3, 5, 10, 16, 20, 31, 32])
def test_curve_starts_at_the_origin_and_ends_at_the_far_end_of_row_zero(order):
    n = 1 << order
    assert hilbert.d2xy(n, 0) == (0, 0)
    assert hilbert.d2xy(n, n * n - 1) == (n - 1, 0)
    assert hilbert.xy2d(n, n - 1, 0) == n * n - 1


@pytest.mark.parametrize("order", [1, 2, 4, 6])
def test_each_quarter_of_the_curve_fills_one_quadrant(order):
    n = 1 << order
    half = n // 2
    quarter = n * n // 4
    quadrants = [(False, False), (False, True), (True, True), (True, False)]  # (x >= half, y >= half)
    for d in range(n * n):
        x, y = hilbert.d2xy(n, d)
        assert ((x >= half), (y >= half)) == quadrants[d // quarter], (n, d)


@pytest.mark.parametrize("order", range(0, 8))
def test_tables_match_the_scalar_conversion(order):
    n = 1 << order
    xs, ys = hilbert.curve(order)
    raster = hilbert.raster_indices(order)
    assert xs.typecode == ys.typecode == "H"
    assert raster.itemsize >= 4
    assert sorted(raster) == list(range(n * n))
    for d in range(n * n):
        x, y = hilbert.d2xy(n, d)
        assert (xs[d], ys[d]) == (x, y)
        assert raster[d] == y * n + x


def test_largest_table_order():
    raster = hilbert.raster_indices(hilbert.MAX_TABLE_ORDER)
    n = 1 << hilbert.MAX_TABLE_ORDER
    assert len(raster) == n * n
    rng = seeded()
    for _ in range(200):
        d = rng.randrange(n * n)
        x, y = hilbert.d2xy(n, d)
        assert raster[d] == y * n + x


def test_fuzz_round_trip_d_to_xy_to_d():
    rng = random.Random(42)
    for _ in range(3000):
        order = rng.randint(0, hilbert.MAX_ORDER)
        n = 1 << order
        d = rng.randrange(n * n)
        x, y = hilbert.d2xy(n, d)
        assert 0 <= x < n and 0 <= y < n
        assert hilbert.xy2d(n, x, y) == d


def test_fuzz_round_trip_xy_to_d_to_xy():
    rng = random.Random(42)
    for _ in range(3000):
        n = 1 << rng.randint(0, hilbert.MAX_ORDER)
        x, y = rng.randrange(n), rng.randrange(n)
        d = hilbert.xy2d(n, x, y)
        assert 0 <= d < n * n
        assert hilbert.d2xy(n, d) == (x, y)


def test_fuzz_neighbouring_indices_on_large_grids():
    rng = random.Random(42)
    for _ in range(2000):
        n = 1 << rng.randint(1, hilbert.MAX_ORDER)
        d = rng.randrange(n * n - 1)
        (x0, y0), (x1, y1) = hilbert.d2xy(n, d), hilbert.d2xy(n, d + 1)
        assert abs(x1 - x0) + abs(y1 - y0) == 1


def test_side_and_order_helpers():
    assert [hilbert.side_for_order(k) for k in range(5)] == [1, 2, 4, 8, 16]
    assert hilbert.side_for_order(hilbert.MAX_ORDER) == 1 << 32
    assert [hilbert.order_for_side(1 << k) for k in range(33)] == list(range(33))


@pytest.mark.parametrize("n", [0, -1, -4, 3, 6, 12, 1000, (1 << 32) + 1, 1 << 33])
def test_bad_side_is_rejected(n):
    with pytest.raises(InputError):
        hilbert.d2xy(n, 0)
    with pytest.raises(InputError):
        hilbert.xy2d(n, 0, 0)
    with pytest.raises(InputError):
        hilbert.order_for_side(n)


@pytest.mark.parametrize("value", [True, 2.0, "4", None, b"\x04"])
def test_non_integer_arguments_are_rejected(value):
    with pytest.raises(InputError):
        hilbert.d2xy(value, 0)
    with pytest.raises(InputError):
        hilbert.d2xy(4, value)
    with pytest.raises(InputError):
        hilbert.xy2d(4, value, 0)
    with pytest.raises(InputError):
        hilbert.xy2d(4, 0, value)
    with pytest.raises(InputError):
        hilbert.curve(value)


@pytest.mark.parametrize("n,d", [(1, 1), (2, 4), (2, -1), (4, 16), (1 << 32, 1 << 64)])
def test_index_out_of_range_is_rejected(n, d):
    with pytest.raises(InputError):
        hilbert.d2xy(n, d)


@pytest.mark.parametrize("x,y", [(-1, 0), (0, -1), (4, 0), (0, 4), (4, 4)])
def test_coordinates_out_of_range_are_rejected(x, y):
    with pytest.raises(InputError):
        hilbert.xy2d(4, x, y)


@pytest.mark.parametrize("order", [-1, hilbert.MAX_TABLE_ORDER + 1, 64])
def test_table_order_out_of_range_is_rejected(order):
    with pytest.raises(InputError):
        hilbert.curve(order)
    with pytest.raises(InputError):
        hilbert.raster_indices(order)


@pytest.mark.parametrize("order", [-1, hilbert.MAX_ORDER + 1])
def test_scalar_order_out_of_range_is_rejected(order):
    with pytest.raises(InputError):
        hilbert.side_for_order(order)


def test_conversions_are_iterative():
    tree = ast.parse(inspect.getsource(hilbert))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            calls = {
                sub.func.id for sub in ast.walk(node) if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
            }
            assert node.name not in calls, f"{node.name} is recursive"
