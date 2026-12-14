"""Randomness statistics that tell encrypted data from compressed data.

Entropy alone cannot separate the two: both score close to 8 bits per byte.
As in John Walker's ``ent``, the chi-square test of the byte histogram
against a uniform distribution does: good ciphertext and random data give a
p-value well inside (0.01, 0.99), while most compressed data (zlib, bzip2),
whose byte frequencies are slightly but consistently uneven, fails it once a
few kilobytes are tested.  Entropy-coded compression such as LZMA (xz, 7z,
UPX --lzma) is the exception: its byte frequencies are uniform too, so it
passes the test like ciphertext does, and the verdict says so.  The lag-1 serial correlation (Pearson correlation of
each byte with the next) is about 0 for random data.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from .digraph import PairCounter
from .errors import InputError
from .stream import Reader, check_reader, read_exact
from .validation import ProgressCallback, as_int, as_real, check_progress, tick

__all__ = [
    "MIN_CHI_SQUARE_BYTES",
    "DEFAULT_SAMPLE",
    "LOW_P",
    "HIGH_P",
    "RandomnessStats",
    "chi_square_uniform",
    "chi_square_p_value",
    "upper_gamma_q",
    "verdict",
    "ByteStatistics",
    "randomness",
]

#: Below this many bytes (5 expected per byte value) the chi-square test says little.
MIN_CHI_SQUARE_BYTES = 5 * 256
#: Most bytes read per region; longer regions are tested on evenly spaced samples.
DEFAULT_SAMPLE = 1 << 22
_SAMPLE_PIECE = 1 << 16
#: Most bytes tallied per Counter.update call, so a large piece never holds the GIL in one long C call.
_HISTOGRAM_SLICE = 1 << 18
LOW_P = 0.01
HIGH_P = 0.99
_MAX_ITERATIONS = 10000
_EPSILON = 1e-15


def chi_square_uniform(counts: Sequence[int]) -> float:
    """Chi-square statistic of a 256-bin byte histogram against the uniform distribution (0.0 when empty)."""
    if isinstance(counts, (str, bytes)) or not isinstance(counts, Sequence) or len(counts) != 256:
        raise InputError("counts must be a sequence of 256 integers")
    values = [as_int(count, "count", 0) for count in counts]
    total = sum(values)
    if not total:
        return 0.0
    # sum((c - E)^2 / E) with E = n / 256, computed exactly in integers first
    return (256 * sum(c * c for c in values) - total * total) / total


def _lower_series(a: float, x: float) -> float:
    """``P(a, x)`` from the power series ``P = x**a * exp(-x) * sum(x**k / Gamma(a + k + 1), k >= 0)``.

    The series (DLMF 8.7.1; Abramowitz and Stegun 6.5.29) is used for
    ``x < a + 1``, where every ratio ``x / (a + k + 1)`` between consecutive
    terms is below 1, so the terms only shrink.
    """
    term = math.exp(a * math.log(x) - x - math.lgamma(a + 1.0))
    total = term
    k = 0
    while term > total * _EPSILON and k < _MAX_ITERATIONS:
        k += 1
        term *= x / (a + k)
        total += term
    return total


def _upper_fraction(a: float, x: float) -> float:
    """``Q(a, x)`` from Legendre's continued fraction, for ``x >= a + 1``.

    ``Gamma(a, x) = exp(-x) * x**a * K`` with
    ``K = 1 / (x + (1 - a) / (1 + 1 / (x + (2 - a) / (1 + 2 / (x + ...)))))``
    (DLMF 8.9.2; Abramowitz and Stegun 6.5.31).  ``K`` is evaluated through
    the convergents ``A(n) / B(n)`` of the fraction, with
    ``A(n) = b(n) A(n-1) + a(n) A(n-2)`` and the same recurrence for ``B``,
    rescaled after every step so that ``B(n)`` stays 1.
    """
    older_a, newer_a = 1.0, 0.0  # A(-1), A(0)
    older_b, newer_b = 0.0, 1.0  # B(-1), B(0)
    value = 0.0
    for step in range(1, 2 * _MAX_ITERATIONS):
        half = step // 2
        if step % 2:  # partial numerator 1 (first step) or k, partial denominator x
            numerator, denominator = (1.0 if step == 1 else float(half)), x
        else:  # partial numerator k - a, partial denominator 1
            numerator, denominator = half - a, 1.0
        older_a, newer_a = newer_a, denominator * newer_a + numerator * older_a
        older_b, newer_b = newer_b, denominator * newer_b + numerator * older_b
        if newer_b == 0.0:  # this convergent is undefined; the next one is not
            continue
        scale = 1.0 / newer_b
        older_a, newer_a, older_b, newer_b = older_a * scale, newer_a * scale, older_b * scale, 1.0
        if step % 2:  # compare every second convergent, each after a partial denominator x
            converged = abs(newer_a - value) <= _EPSILON * abs(newer_a)
            value = newer_a
            if converged and step > 1:
                break
    return math.exp(a * math.log(x) - x - math.lgamma(a)) * value


def upper_gamma_q(a: float, x: float) -> float:
    """Regularised upper incomplete gamma function ``Q(a, x) = Gamma(a, x) / Gamma(a)`` for ``a > 0``, ``x >= 0``.

    Computed as ``1 - P(a, x)`` from the power series when ``x < a + 1`` and
    from Legendre's continued fraction otherwise (see :func:`_lower_series`
    and :func:`_upper_fraction` for the formulas).
    """
    shape = as_real(a, "a")
    point = as_real(x, "x")
    if not shape > 0.0 or not point >= 0.0 or math.isinf(shape):
        raise InputError("upper_gamma_q needs a > 0 and x >= 0")
    if point == 0.0:
        return 1.0
    if math.isinf(point):
        return 0.0
    if point < shape + 1.0:
        value = 1.0 - _lower_series(shape, point)
    else:
        value = _upper_fraction(shape, point)
    return min(1.0, max(0.0, value))


def chi_square_p_value(statistic: float, dof: int = 255) -> float:
    """Probability that uniform random data gives a chi-square statistic at least this large."""
    value = as_real(statistic, "statistic")
    degrees = as_int(dof, "dof", 1)
    if math.isnan(value):
        raise InputError("statistic must not be NaN")
    return upper_gamma_q(degrees / 2.0, max(value, 0.0) / 2.0)


def verdict(size: int, p_value: float) -> str:
    """A one-line reading of the chi-square result for a high-entropy region."""
    count = as_int(size, "size", 0)
    p = as_real(p_value, "p_value")
    if count < MIN_CHI_SQUARE_BYTES:
        return "too short to tell"
    if p < LOW_P:
        return "likely compressed (byte frequencies are not uniform)"
    if p > HIGH_P:
        return "too even for random data (a table or counter?)"
    return "likely encrypted or random, or LZMA-style compressed (uniform byte frequencies)"


@dataclass(frozen=True)
class RandomnessStats:
    """Chi-square and serial-correlation results for one stretch of bytes."""

    #: Bytes tested.
    size: int
    #: Whether only evenly spaced samples of a longer stretch were tested.
    sampled: bool
    chi_square: float
    p_value: float
    #: Lag-1 serial correlation in ``[-1, 1]``; ``None`` when undefined (constant data).
    correlation: Optional[float]
    verdict: str


class ByteStatistics:
    """Accumulates a byte histogram and adjacent-pair moments over pieces of data."""

    __slots__ = ("_histogram", "_pairs", "size")

    def __init__(self) -> None:
        self._histogram: Counter = Counter()
        self._pairs = PairCounter()
        self.size = 0

    def add(self, data: Any, *, continues: bool = True) -> None:
        """Add a piece; ``continues=False`` marks it as unrelated to the previous piece."""
        if continues:
            self._pairs.add(data)
        else:
            self._pairs.add_separate(data)
        buf = bytes(data)
        view = memoryview(buf)
        for low in range(0, len(buf), _HISTOGRAM_SLICE):
            self._histogram.update(view[low:low + _HISTOGRAM_SLICE])
        self.size += len(buf)

    def histogram(self) -> list:
        return [self._histogram.get(value, 0) for value in range(256)]

    def correlation(self) -> Optional[float]:
        """Pearson correlation of every byte with the byte after it (``None`` when undefined)."""
        n = sx = sy = sxx = syy = sxy = 0
        for a, b, count in self._pairs.items():
            if count:
                n += count
                sx += a * count
                sy += b * count
                sxx += a * a * count
                syy += b * b * count
                sxy += a * b * count
        if n < 2:
            return None
        spread = (n * sxx - sx * sx) * (n * syy - sy * sy)
        if spread <= 0:
            return None
        return max(-1.0, min(1.0, (n * sxy - sx * sy) / math.sqrt(spread)))

    def result(self, sampled: bool = False) -> RandomnessStats:
        histogram = self.histogram()
        chi = chi_square_uniform(histogram)
        p = chi_square_p_value(chi) if self.size else 1.0
        return RandomnessStats(self.size, sampled, chi, p, self.correlation(), verdict(self.size, p))


def randomness(
    reader: Reader,
    offset: int,
    length: int,
    *,
    sample: int = DEFAULT_SAMPLE,
    progress: Optional[ProgressCallback] = None,
) -> RandomnessStats:
    """Randomness statistics of source bytes ``[offset, offset + length)``.

    Stretches longer than ``sample`` bytes are tested on evenly spaced
    64 KiB pieces adding up to about ``sample`` bytes.
    """
    read = check_reader(reader)
    start = as_int(offset, "offset", 0)
    size = as_int(length, "length", 0)
    budget = as_int(sample, "sample", _SAMPLE_PIECE)
    check_progress(progress)
    stats = ByteStatistics()
    if size <= budget:
        done = 0
        while done < size:
            want = min(_SAMPLE_PIECE * 16, size - done)
            stats.add(read_exact(read, start + done, want))
            done += want
            tick(progress, done, size)
        return stats.result(False)
    pieces = budget // _SAMPLE_PIECE
    for index in range(pieces):
        position = start + (size - _SAMPLE_PIECE) * index // max(pieces - 1, 1)
        stats.add(read_exact(read, position, _SAMPLE_PIECE), continues=False)
        tick(progress, index + 1, pieces)
    return stats.result(True)
