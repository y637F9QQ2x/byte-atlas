from __future__ import annotations

import math

import pytest

from byte_atlas.core import validation
from byte_atlas.core.errors import ByteAtlasError, Cancelled, InputError, ParseError


def test_error_hierarchy():
    assert issubclass(InputError, ByteAtlasError) and issubclass(InputError, ValueError)
    assert issubclass(ParseError, ByteAtlasError) and issubclass(ParseError, ValueError)
    assert issubclass(Cancelled, ByteAtlasError) and not issubclass(Cancelled, ValueError)


def test_as_bytes():
    data = b"abc"
    assert validation.as_bytes(data) is data
    assert validation.as_bytes(bytearray(data)) == data
    assert validation.as_bytes(memoryview(data)) == data
    assert validation.as_bytes(memoryview(b"\x01\x00\x02\x00").cast("H")) == b"\x01\x00\x02\x00"
    for bad in ("abc", None, 3, [1, 2]):
        with pytest.raises(InputError, match="data"):
            validation.as_bytes(bad)
    view = memoryview(b"x")
    view.release()
    with pytest.raises(InputError, match="readable"):
        validation.as_bytes(view, "buffer")


def test_as_int():
    assert validation.as_int(5, "n") == 5
    class Count(int):
        pass

    assert type(validation.as_int(Count(7), "n")) is int
    assert validation.as_int(0, "n", 0, 0) == 0
    for bad, low, high in ((True, None, None), (1.0, None, None), ("1", None, None), (-1, 0, None), (11, 0, 10)):
        with pytest.raises(InputError):
            validation.as_int(bad, "n", low, high)


def test_as_real():
    assert validation.as_real(1, "x") == 1.0 and isinstance(validation.as_real(1, "x"), float)
    assert validation.as_real(10 ** 400, "x") == math.inf
    assert validation.as_real(-(10 ** 400), "x") == -math.inf
    assert math.isnan(validation.as_real(math.nan, "x"))
    for bad in (True, "1.0", None, 1j):
        with pytest.raises(InputError):
            validation.as_real(bad, "x")


def test_as_rgb():
    assert validation.as_rgb([1, 2, 3]) == (1, 2, 3)
    for bad in ((1, 2), (1, 2, 3, 4), "abc", (256, 0, 0), (0, -1, 0), (0, 0, 1.5), None):
        with pytest.raises(InputError):
            validation.as_rgb(bad)


def test_progress_helpers():
    assert validation.check_progress(None) is None
    callback = lambda done, total: True  # noqa: E731
    assert validation.check_progress(callback) is callback
    with pytest.raises(InputError):
        validation.check_progress("callback")
    validation.tick(None, 1, 2)
    validation.tick(lambda done, total: None, 1, 2)
    validation.tick(lambda done, total: 0, 1, 2)  # only False itself cancels
    with pytest.raises(Cancelled):
        validation.tick(lambda done, total: False, 1, 2)
    seen = []
    validation.tick(lambda done, total: seen.append((done, total)), 3, 9)
    assert seen == [(3, 9)]


def test_subrange_maps_phases_onto_one_scale():
    calls = []
    phase = validation.subrange(lambda done, total: calls.append((done, total)), 200, 600, 1000)
    phase(0, 10)
    phase(5, 10)
    phase(10, 10)
    phase(20, 10)  # clamped
    phase(3, 0)  # no total: the start of the phase
    assert calls == [(200, 1000), (400, 1000), (600, 1000), (600, 1000), (200, 1000)]
    assert validation.subrange(None, 0, 1, 1) is None
    stop = validation.subrange(lambda done, total: False, 0, 10, 10)
    with pytest.raises(Cancelled):
        validation.tick(stop, 1, 2)
    for start, stop_at, total in ((-1, 2, 3), (5, 4, 10), (0, 5, 4)):
        with pytest.raises(InputError):
            validation.subrange(lambda d, t: None, start, stop_at, total)
