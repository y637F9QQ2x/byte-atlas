"""Shannon entropy of byte windows, and byte classification.

Entropy is reported in bits per byte, from 0.0 (a single repeated value) to
8.0 (all 256 values equally often).  Every value is computed from the window's
byte histogram with one fixed-point formula::

    H = log2(w) - S / (w * 2**52),    S = sum(round(c * log2(c) * 2**52))

where ``c`` runs over the non-zero counts and ``w`` is the window length.
Scaling by 2**52 keeps every bit of the double ``c * log2(c)`` (for ``c >= 2``
it is at least 2, so its last bit is worth at least 2**-51), and ``S`` is an
exact integer.  The incremental path (which updates ``S`` as bytes enter and
leave a sliding window) and the direct path (which recounts the window)
therefore return bit-identical floats, and no rounding error accumulates
however far a window slides.  A window holding a single distinct value is
exactly 0.0; a window whose bytes are all distinct is exactly ``log2(w)``.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any, List, Optional, Tuple

from .errors import InputError
from .validation import ProgressCallback, as_bytes, as_int, as_real, check_progress, tick

__all__ = [
    "MAX_WINDOW",
    "MAX_VALUES",
    "ZERO",
    "PRINTABLE",
    "CONTROL",
    "HIGH",
    "FF",
    "CLASS_COUNT",
    "CLASS_NAMES",
    "CLASS_TABLE",
    "byte_class",
    "classify",
    "class_histogram",
    "shannon_entropy",
    "window_entropies",
    "sliding_entropy",
    "block_entropy",
    "max_entropy",
    "normalized_entropy",
    "expected_random_entropy",
    "relative_entropy",
]

#: Largest window/block length accepted (16 MiB).
MAX_WINDOW = 1 << 24
#: Largest number of values one call may return.
MAX_VALUES = 1 << 22

_FIXED_POINT_BITS = 52
_SCALE = float(1 << _FIXED_POINT_BITS)
_PROGRESS_BYTES = 1 << 18
#: Most bytes tallied per Counter.update call (about 12 ms of C work), so a long
#: window never holds the GIL in one long C call.
_COUNT_SLICE = 1 << 18

ZERO = 0
PRINTABLE = 1
CONTROL = 2
HIGH = 3
FF = 4
CLASS_COUNT = 5
CLASS_NAMES = ("zero", "printable", "control", "high", "0xFF")

#: ``CLASS_TABLE[b]`` is the class of byte value ``b`` (usable with ``bytes.translate``).
CLASS_TABLE = bytes(
    ZERO if value == 0
    else PRINTABLE if 0x20 <= value <= 0x7E
    else CONTROL if value < 0x80
    else FF if value == 0xFF
    else HIGH
    for value in range(256)
)


def byte_class(b: int) -> int:
    """Return the class of byte value ``b``.

    0: the zero byte; 1: printable ASCII (0x20-0x7E); 2: ASCII control
    characters (0x01-0x1F and 0x7F); 3: high bytes (0x80-0xFE); 4: 0xFF, the
    usual padding and erased-flash value.
    """
    return CLASS_TABLE[as_int(b, "b", 0, 255)]


def classify(data: Any) -> bytes:
    """Return a byte string of the same length holding the class of every byte."""
    return as_bytes(data).translate(CLASS_TABLE)


def class_histogram(data: Any) -> Tuple[int, int, int, int, int]:
    """Return how many bytes of ``data`` fall in each of the five classes."""
    classes = classify(data)
    return (
        classes.count(ZERO),
        classes.count(PRINTABLE),
        classes.count(CONTROL),
        classes.count(HIGH),
        classes.count(FF),
    )


class _FixedLog(dict):
    """Lazily filled table ``c -> round(c * log2(c) * 2**52)``, private to one computation."""

    __slots__ = ()

    def __missing__(self, count: int) -> int:
        value = round(count * math.log2(count) * _SCALE) if count > 1 else 0
        self[count] = value
        return value


def _entropy(fixed: int, distinct: int, top: float, denominator: int) -> float:
    """Entropy of a window from its fixed-point sum; ``top = log2(w)``, ``denominator = w << 52``."""
    if distinct <= 1:
        return 0.0
    if not fixed:
        return top
    value = top - fixed / denominator
    if value <= 0.0:
        return 0.0
    return min(value, top, 8.0)


def _histogram(buf: bytes, start: int, stop: int) -> Counter:
    """Byte histogram of ``buf[start:stop]``, tallied in slices of at most ``_COUNT_SLICE`` bytes."""
    view = memoryview(buf)
    counts: Counter = Counter()
    for low in range(start, stop, _COUNT_SLICE):
        counts.update(view[low:min(low + _COUNT_SLICE, stop)])
    return counts


def _histogram_entropy(counts: Any, length: int, table: _FixedLog) -> float:
    values = list(counts)
    if length <= 0:
        return 0.0
    fixed = sum(map(table.__getitem__, values))
    return _entropy(fixed, len(values), math.log2(length), length << _FIXED_POINT_BITS)


def shannon_entropy(data: Any) -> float:
    """Return the Shannon entropy of the whole buffer in bits per byte (0.0 for empty input)."""
    buf = as_bytes(data)
    return _histogram_entropy(_histogram(buf, 0, len(buf)).values(), len(buf), _FixedLog())


def window_entropies(
    data: Any,
    starts: Sequence,
    window: int,
    *,
    progress: Optional[ProgressCallback] = None,
) -> List[float]:
    """Return the entropy of ``data[s:s + window]`` for every ``s`` in ``starts``.

    ``starts`` must be a sequence of non-decreasing integers with
    ``0 <= s <= len(data) - window``.  Overlapping windows are updated
    incrementally; distant windows are recounted.  Both paths give identical
    results (see the module documentation).
    """
    buf = as_bytes(data)
    size = len(buf)
    width = as_int(window, "window", 1, MAX_WINDOW)
    if width > size:
        raise InputError(f"window of {width} bytes is larger than the data ({size} bytes)")
    if isinstance(starts, str) or not isinstance(starts, Sequence):
        raise InputError("starts must be a sequence of integers")
    total = len(starts)
    if total > MAX_VALUES:
        raise InputError(f"{total} windows exceed the limit of {MAX_VALUES}")
    check_progress(progress)
    last = size - width
    top = math.log2(width)
    denominator = width << _FIXED_POINT_BITS
    table = _FixedLog()
    lookup = table.__getitem__
    counts = [0] * 256
    # Histogram of the last recounted window; the per-value ``counts`` list is
    # only built from it when the next window slides (windows that never
    # overlap therefore skip that work entirely).
    pending: Optional[Counter] = None
    fixed = 0
    distinct = 0
    previous = -1
    work = 0
    report_at = _PROGRESS_BYTES
    out: List[float] = []
    for raw_start in starts:
        start = as_int(raw_start, "window start", 0, last)
        if previous >= 0 and start < previous:
            raise InputError("window starts must be non-decreasing")
        delta = start - previous
        # Recount once the shift is a sizeable part of the window: sliding costs
        # two Python-level updates per byte shifted, recounting is mostly C work.
        if previous < 0 or delta >= width or 4 * delta >= width + 128:
            pending = _histogram(buf, start, start + width)
            fixed = sum(map(lookup, pending.values()))
            distinct = len(pending)
            work += width
        elif delta:
            if pending is not None:
                counts = [0] * 256
                for value, count in pending.items():
                    counts[value] = count
                pending = None
            for value in buf[previous:start]:
                count = counts[value]
                fixed += table[count - 1] - table[count]
                counts[value] = count - 1
                if count == 1:
                    distinct -= 1
            for value in buf[previous + width:start + width]:
                count = counts[value]
                fixed += table[count + 1] - table[count]
                counts[value] = count + 1
                if not count:
                    distinct += 1
            work += 2 * delta
        previous = start
        out.append(_entropy(fixed, distinct, top, denominator))
        if progress is not None and work >= report_at:
            tick(progress, len(out), total)
            report_at = work + _PROGRESS_BYTES
    tick(progress, total, total)
    return out


def sliding_entropy(
    data: Any,
    window: int = 256,
    step: int = 1,
    *,
    progress: Optional[ProgressCallback] = None,
) -> List[float]:
    """Return the Shannon entropy (bits per byte) of every window of ``data``.

    Windows start at offsets ``0, step, 2*step, ...`` and are ``window`` bytes
    long; a window may not run past the end, so trailing bytes that do not
    fill a whole window after the last start are not covered.  When ``data``
    is shorter than ``window`` the window shrinks to the whole input and a
    single value is returned.  Empty input returns ``[]``.
    """
    buf = as_bytes(data)
    width = as_int(window, "window", 1, MAX_WINDOW)
    stride = as_int(step, "step", 1)
    size = len(buf)
    if not size:
        check_progress(progress)
        return []
    width = min(width, size)
    starts = range(0, size - width + 1, stride)
    if len(starts) > MAX_VALUES:
        raise InputError(f"{len(starts)} windows exceed the limit of {MAX_VALUES}; use a larger step")
    return window_entropies(buf, starts, width, progress=progress)


def block_entropy(
    data: Any,
    block: int = 256,
    *,
    progress: Optional[ProgressCallback] = None,
) -> List[float]:
    """Return the entropy of consecutive non-overlapping blocks of ``data``.

    Unlike :func:`sliding_entropy`, a trailing partial block is included; its
    entropy is computed over the bytes it actually holds.
    """
    buf = as_bytes(data)
    width = as_int(block, "block", 1, MAX_WINDOW)
    check_progress(progress)
    size = len(buf)
    count = -(-size // width)
    if count > MAX_VALUES:
        raise InputError(f"{count} blocks exceed the limit of {MAX_VALUES}; use a larger block")
    table = _FixedLog()
    interval = max(1, _PROGRESS_BYTES // width)
    out: List[float] = []
    for index in range(count):
        low = index * width
        high = min(low + width, size)
        out.append(_histogram_entropy(_histogram(buf, low, high).values(), high - low, table))
        if progress is not None and index % interval == interval - 1:
            tick(progress, index + 1, count)
    tick(progress, count, count)
    return out


def max_entropy(length: int) -> float:
    """Largest entropy a window of ``length`` bytes can have: ``log2(min(length, 256))``."""
    size = as_int(length, "length", 0)
    return math.log2(min(size, 256)) if size > 1 else 0.0


def normalized_entropy(value: float, length: int) -> float:
    """Scale an entropy of a ``length``-byte window into ``[0, 1]`` (NaN and negatives give 0)."""
    top = max_entropy(length)
    level = as_real(value, "value")
    if top <= 0.0 or not level > 0.0:
        return 0.0
    return min(level / top, 1.0)


#: Binomial terms further than this many standard deviations from the mean are
#: below 1e-30 of the total and are left out of :func:`expected_random_entropy`.
_TAIL_SIGMAS = 12


def _expected_random_entropy(size: int) -> float:
    if size < 2:
        return 0.0
    p = 1.0 / 256.0
    mean = size * p
    sigma = math.sqrt(size * p * (1.0 - p))
    low = max(2, int(mean - _TAIL_SIGMAS * sigma) - 30)
    high = min(size, int(mean + _TAIL_SIGMAS * sigma) + 30)
    log_p = math.log(p)
    log_q = math.log1p(-p)
    log_n = math.lgamma(size + 1)
    total = 0.0
    for count in range(low, high + 1):
        log_pmf = log_n - math.lgamma(count + 1) - math.lgamma(size - count + 1) + count * log_p + (size - count) * log_q
        total += math.exp(log_pmf) * count * math.log2(count)
    return max(0.0, math.log2(size) - 256.0 * total / size)


def expected_random_entropy(length: int) -> float:
    """Expected Shannon entropy (bits per byte) of ``length`` uniformly random bytes.

    The plug-in estimate is biased low for short windows: ``length`` random
    bytes cannot show all 256 values equally often.  This is the exact
    expectation ``log2(n) - (256 / n) * E[c * log2(c)]`` with ``c`` binomial
    ``(n, 1/256)``; it is about 7.17 for 256 bytes, 7.81 for 1024 bytes and
    approaches 8.0 for long windows.

    Each call computes the value afresh (the core keeps no module-level cache);
    callers that need it for many windows of one length compute it once and
    pass it to :func:`relative_entropy` as ``expected``.
    """
    return _expected_random_entropy(as_int(length, "length", 0, MAX_WINDOW))


def relative_entropy(value: float, length: int, *, expected: Optional[float] = None) -> float:
    """Entropy of a ``length``-byte window as a fraction of what random data scores, in ``[0, 1]``.

    Random data scores about 1.0 at any window length, so colours and
    thresholds based on this do not depend on the window or block size.
    NaN and negative values give 0.  ``expected``, when given, must be
    ``expected_random_entropy(length)`` computed by the caller (so a loop over
    many windows of one length computes it once); the result is identical.
    """
    size = as_int(length, "length", 0, MAX_WINDOW)
    top = _expected_random_entropy(size) if expected is None else as_real(expected, "expected")
    level = as_real(value, "value")
    if top <= 0.0 or not level > 0.0:
        return 0.0
    return min(level / top, 1.0)
