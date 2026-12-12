"""Byte-pair (digraph) statistics: how often byte ``a`` is directly followed by byte ``b``.

Counting runs at C speed: the buffer is viewed twice as a sequence of 16-bit
words (starting at offset 0 and at offset 1), which together cover every
adjacent pair exactly once, and the words are tallied with ``Counter`` in
slices of at most ``_WORDS_PER_CALL`` words, so no single C call covers a
large buffer.
"""

from __future__ import annotations

import heapq
from collections import Counter
from collections.abc import Sequence
from typing import Any, Iterator, List, Optional, Tuple

from .errors import InputError
from .validation import as_bytes, as_int

__all__ = ["PAIR_COUNT", "pair_index", "PairCounter", "byte_pair_counts", "byte_pair_matrix", "top_pairs"]

#: Number of distinct byte pairs (256 * 256).
PAIR_COUNT = 1 << 16

# True when memoryview.cast("H") puts the first byte of a pair in the low bits
# (little-endian hosts); probed once, never modified.
_FIRST_BYTE_IS_LOW = memoryview(b"\x01\x02").cast("H")[0] == 0x0201

#: Most 16-bit words counted per Counter.update call (about 10 ms of C work), so a
#: large buffer never holds the GIL in one long C call.
_WORDS_PER_CALL = 1 << 16


def pair_index(first: int, second: int) -> int:
    """Index of the pair ``(first, second)`` in :func:`byte_pair_counts` output."""
    return (as_int(first, "first", 0, 255) << 8) | as_int(second, "second", 0, 255)


def _split_word(word: int, first_is_low: bool) -> Tuple[int, int]:
    if first_is_low:
        return word & 0xFF, word >> 8
    return word >> 8, word & 0xFF


def _count_words(counter: Counter, view: memoryview, start: int, stop: int) -> None:
    """Count the 16-bit words of ``view[start:stop]`` (``stop - start`` is even) in slices of _WORDS_PER_CALL words.

    Every slice starts at an even offset from ``start`` and has an even length,
    so the words counted are exactly those of the whole range.
    """
    step = 2 * _WORDS_PER_CALL
    for low in range(start, stop, step):
        counter.update(view[low:min(low + step, stop)].cast("H"))


def _tally(buf: bytes, first_is_low: bool) -> List[int]:
    flat = [0] * PAIR_COUNT
    size = len(buf)
    if size < 2:
        return flat
    words: Counter = Counter()
    view = memoryview(buf)
    even = size & ~1  # pairs (0, 1), (2, 3), ...
    _count_words(words, view, 0, even)
    odd = (size - 1) & ~1  # pairs (1, 2), (3, 4), ...
    if odd:
        _count_words(words, view, 1, 1 + odd)
    for word, count in words.items():
        first, second = _split_word(word, first_is_low)
        flat[(first << 8) | second] = count
    return flat


class PairCounter:
    """Count byte pairs over data that arrives in pieces.

    :meth:`add` continues the previous piece (the pair formed by its last byte
    and the new piece's first byte is counted); :meth:`add_separate` starts an
    unrelated piece, such as the next sample of a sampled source.
    """

    __slots__ = ("_words", "_extra", "_last", "_first_is_low")

    def __init__(self) -> None:
        self._words: Counter = Counter()
        self._extra: Counter = Counter()  # pairs across piece boundaries, keyed by flat index
        self._last: Optional[int] = None
        self._first_is_low = _FIRST_BYTE_IS_LOW

    def _count(self, buf: bytes) -> None:
        size = len(buf)
        if size < 2:
            return
        view = memoryview(buf)
        _count_words(self._words, view, 0, size & ~1)
        odd = (size - 1) & ~1
        if odd:
            _count_words(self._words, view, 1, 1 + odd)

    def add(self, data: Any) -> None:
        """Count the pairs of ``data`` and the pair joining it to the previous piece."""
        buf = as_bytes(data)
        if not buf:
            return
        if self._last is not None:
            self._extra[(self._last << 8) | buf[0]] += 1
        self._count(buf)
        self._last = buf[-1]

    def add_separate(self, data: Any) -> None:
        """Count the pairs of ``data`` as a piece unrelated to the previous one."""
        self._last = None
        self.add(data)

    def items(self) -> Iterator[Tuple[int, int, int]]:
        """``(first, second, count)`` for the pairs seen; a pair may be listed more than once (counts add up)."""
        for word, count in self._words.items():
            first, second = _split_word(word, self._first_is_low)
            yield first, second, count
        for index, count in self._extra.items():
            yield index >> 8, index & 0xFF, count

    def counts(self) -> List[int]:
        """The 65536 counts, indexed like :func:`byte_pair_counts`."""
        flat = [0] * PAIR_COUNT
        for word, count in self._words.items():
            first, second = _split_word(word, self._first_is_low)
            flat[(first << 8) | second] += count
        for index, count in self._extra.items():
            flat[index] += count
        return flat


def top_pairs(counts: Any, limit: int = 10) -> List[Tuple[int, int, int]]:
    """The ``limit`` most frequent pairs as ``(first, second, count)``, most frequent first (ties by pair)."""
    if isinstance(counts, (str, bytes)) or not isinstance(counts, Sequence) or len(counts) != PAIR_COUNT:
        raise InputError(f"counts must be a sequence of {PAIR_COUNT} integers")
    keep = as_int(limit, "limit", 0)
    ranked = heapq.nsmallest(
        keep, (index for index in range(PAIR_COUNT) if counts[index] > 0), key=lambda index: (-counts[index], index)
    )
    return [(index >> 8, index & 0xFF, counts[index]) for index in ranked]


def byte_pair_counts(data: Any) -> List[int]:
    """Return 65536 counts; entry ``(a << 8) | b`` counts positions ``i`` where
    ``data[i] == a`` and ``data[i + 1] == b``.  The counts sum to ``len(data) - 1``
    (or 0 for inputs shorter than two bytes).
    """
    return _tally(as_bytes(data), _FIRST_BYTE_IS_LOW)


def byte_pair_matrix(data: Any) -> List[List[int]]:
    """Return the 256 x 256 bigram matrix ``m`` with ``m[a][b]`` = count of ``a`` followed by ``b``."""
    flat = byte_pair_counts(data)
    return [flat[row << 8:(row + 1) << 8] for row in range(256)]
