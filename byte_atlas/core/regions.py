"""Find runs of high-entropy blocks (typical of compressed, packed or encrypted data).

The data is cut into consecutive blocks of ``block`` bytes (the last one may be
shorter).  Every maximal run of blocks whose score is at least ``threshold``
becomes one :class:`Region`, provided it spans at least ``min_length`` bytes.

The score of a block is its Shannon entropy in bits per byte, or with
``relative=True`` its entropy scaled so that uniformly random data scores 8.0
at any block length (``8 * H / E[H_random(n)]``, see
:func:`.entropy.expected_random_entropy`).  The relative score makes one
threshold work for every block size: 256 random bytes measure only about 7.17
bits per byte, 1024 random bytes about 7.81, but both score about 8.0.  With
``relative`` a trailing partial block shorter than half a block is also scored
together with the block before it, so a short tail is not cut off by its small
sample.

``merge_gap`` joins runs separated by at most that many low-scoring blocks
(a small header or table inside a packed blob), and ``refine`` moves the
outer edges of each region from block boundaries to the byte where the
entropy changes most sharply (searched within one block of the boundary, and
further, a few blocks at most, while the sharpest change lies on the limit of
the search).  A region that reaches the start or end of the data loses a
leading or trailing run of at least 16 copies of one byte value (padding)
found within one block of that end.

Data is read through a reader callback in large pieces (see :mod:`.stream`),
so sources of any size can be scanned with bounded memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from .entropy import (
    MAX_VALUES,
    MAX_WINDOW,
    block_entropy,
    expected_random_entropy,
    relative_entropy,
    shannon_entropy,
    window_entropies,
)
from .errors import InputError
from .stream import DEFAULT_CHUNK, Reader, bytes_reader, check_reader, read_exact
from .validation import ProgressCallback, as_bytes, as_int, as_real, check_progress, tick

__all__ = [
    "DEFAULT_BLOCK",
    "DEFAULT_THRESHOLD",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "MAX_GAP_BLOCKS",
    "MAX_ADDRESS",
    "Region",
    "RegionScan",
    "find_regions",
    "scan_source",
    "combine_scans",
    "block_score",
]

DEFAULT_BLOCK = 1024
DEFAULT_THRESHOLD = 7.2
DEFAULT_LIMIT = 1000
MAX_LIMIT = 100000
#: Largest ``merge_gap`` accepted, in blocks.
MAX_GAP_BLOCKS = 64
MAX_ADDRESS = (1 << 64) - 1
#: An edge is only moved when the entropy on its two sides differs by at least this much (bits per byte).
_MIN_EDGE_STEP = 1.0
#: Most edge searches made for one edge whose best position keeps landing on the limit of the search.
_EDGE_HOPS = 4
#: Shortest run of one byte value that is trimmed as padding from a region reaching either end of the data.
_MIN_FILL_RUN = 16


@dataclass(frozen=True)
class Region:
    """A run of high-entropy bytes ``[start, start + length)``."""

    start: int
    length: int
    #: Length-weighted mean of the block entropies, in bits per byte.
    mean_entropy: float
    #: Highest block entropy in the run, in bits per byte.
    peak_entropy: float

    @property
    def end(self) -> int:
        """First address after the region."""
        return self.start + self.length


@dataclass(frozen=True)
class RegionScan:
    """Result of a scan: the regions found, the blocks examined, and whether ``limit`` cut the list short."""

    regions: Tuple[Region, ...]
    blocks: int
    truncated: bool
    #: Qualifying regions left out because of ``limit`` (so at least ``len(regions) + dropped`` exist).
    dropped: int = 0


def block_score(value: float, length: int, relative: bool, *, expected: Optional[float] = None) -> float:
    """The score compared with the threshold: the entropy itself, or ``8 * relative_entropy``.

    ``expected`` is passed on to :func:`.entropy.relative_entropy` (what random
    data scores in ``length`` bytes, when the caller already has it).
    """
    if not relative:
        return as_real(value, "value")
    return 8.0 * relative_entropy(value, length, expected=expected)


def _blocks(size: int, width: int, merge_tail: bool) -> Tuple[int, int]:
    """``(count, last_length)`` of the blocks covering ``size`` bytes."""
    if not size:
        return 0, 0
    full, tail = divmod(size, width)
    if not tail:
        return full, width
    if merge_tail and full and 2 * tail < width and width + tail <= MAX_WINDOW:
        return full, width + tail
    return full + 1, tail


def _block_values(
    read: Reader, offset: int, size: int, width: int, merge_tail: bool, chunk: int,
    progress: Optional[ProgressCallback],
) -> Iterator[Tuple[int, int, float]]:
    """Yield ``(local_start, length, entropy)`` for every block, reading ``chunk``-sized pieces."""
    count, last_length = _blocks(size, width, merge_tail)
    per_read = max(1, chunk // width)
    index = 0
    while index < count:
        stop = min(count, index + per_read)
        regular = stop if stop < count else count - 1  # blocks index..regular-1 are full width
        if regular > index:
            data = read_exact(read, offset + index * width, (regular - index) * width)
            for number, value in enumerate(block_entropy(data, width)):
                yield (index + number) * width, width, value
        if stop == count:
            start = (count - 1) * width
            yield start, last_length, shannon_entropy(read_exact(read, offset + start, last_length))
        index = stop
        tick(progress, min(index * width, size), size)


def _edge_bounds(size: int, edge: int, width: int) -> Tuple[int, int, int]:
    """``(window, low, high)`` of the edge search around ``edge`` (see :func:`_edge`)."""
    window = max(16, min(256, width // 4))
    radius = min(width, (MAX_VALUES - window - 1) // 2)
    return window, max(edge - radius, window), min(edge + radius, size - window)


def _edge(
    read: Reader, offset: int, size: int, edge: int, width: int, rising: bool,
    poll: Optional[ProgressCallback] = None,
) -> int:
    """Byte position near block boundary ``edge`` where the entropy steps up (``rising``) or down most.

    The search reaches one block (at most what one window_entropies call may
    return) to each side; ``poll`` is the progress callback of that call.
    """
    window, low, high = _edge_bounds(size, edge, width)
    if low > high:
        return edge
    base = low - window
    data = read_exact(read, offset + base, high + window - base)
    values = window_entropies(data, range(0, high - low + window + 1), window, progress=poll)
    best, best_step = edge, _MIN_EDGE_STEP
    for position in range(low, high + 1):
        step = values[position - low + window] - values[position - low]
        if not rising:
            step = -step
        if step > best_step or (step == best_step and abs(position - edge) < abs(best - edge)):
            best, best_step = position, step
    if best_step == _MIN_EDGE_STEP:
        return edge
    # Entropy windows cannot place an edge to the exact byte.  When the low side is
    # one repeated value (zero or 0xFF padding, the common case), the edge is where
    # that run of values ends.  (A window of entropy 0 holds one value only, so the
    # byte next to ``best`` on the quiet side is part of the run.)
    if rising and values[best - low] == 0.0:
        fill = data[best - base - 1]
        while best < high and data[best - base] == fill:
            best += 1
    elif not rising and values[best - low + window] == 0.0:
        fill = data[best - base]
        while best > low and data[best - base - 1] == fill:
            best -= 1
    return best


def _far_edge(
    read: Reader, offset: int, size: int, edge: int, width: int, rising: bool,
    poll: Optional[ProgressCallback] = None,
) -> int:
    """:func:`_edge`, searched again from its result while that lies on the limit of the search.

    A run's block boundary can be more than one search radius from the real
    edge (a short tail scored with the block before it makes the last block up
    to 1.5 blocks long), so a result on the limit means the step may lie
    further out.  At most :data:`_EDGE_HOPS` searches are made.
    """
    current = edge
    for _ in range(_EDGE_HOPS):
        moved = _edge(read, offset, size, current, width, rising, poll)
        if moved == current:
            break
        _, low, high = _edge_bounds(size, current, width)
        current = moved
        if moved not in (low, high):
            break
    return current


def _trim_fill(read: Reader, offset: int, low: int, high: int, width: int, leading: bool) -> int:
    """``low`` (``leading``) or ``high`` moved past a run of one repeated byte value at that end of the region.

    Only the first (last) ``min(width, high - low)`` bytes are examined; a run
    shorter than :data:`_MIN_FILL_RUN`, or one filling all of them, leaves the
    edge where it is.
    """
    span = min(width, high - low)
    keep = low if leading else high
    if span <= _MIN_FILL_RUN:
        return keep
    data = bytes(read_exact(read, offset + (low if leading else high - span), span))
    fill = bytes([data[0] if leading else data[-1]])
    run = span - len(data.lstrip(fill) if leading else data.rstrip(fill))
    if run < _MIN_FILL_RUN or run >= span:
        return keep
    return low + run if leading else high - run


class _Runs:
    """Turns a stream of scored blocks into regions."""

    def __init__(self, threshold: float, gap: int, shortest: int, cap: int) -> None:
        self.threshold = threshold
        self.gap = gap
        self.shortest = shortest
        self.cap = cap
        self.found: List[Tuple[int, int, float, float]] = []  # local start, end, weighted, peak
        self.truncated = False
        self.dropped = 0
        self.start = -1
        self.end = 0
        self.weighted = 0.0
        self.peak = 0.0
        self.low_blocks = 0
        self.low_weighted = 0.0

    def _close(self) -> None:
        if self.start >= 0 and self.end - self.start >= self.shortest:
            if len(self.found) >= self.cap:
                self.truncated = True
                self.dropped += 1
            else:
                self.found.append((self.start, self.end, self.weighted, self.peak))
        self.start = -1

    def add(self, start: int, length: int, value: float, score: float) -> None:
        if score >= self.threshold:
            if self.start >= 0 and self.low_blocks <= self.gap:
                self.weighted += self.low_weighted
            else:
                self._close()
                self.start, self.weighted, self.peak = start, 0.0, 0.0
            self.weighted += value * length
            self.peak = max(self.peak, value)
            self.end = start + length
            self.low_blocks = 0
            self.low_weighted = 0.0
        elif self.start >= 0:
            self.low_blocks += 1
            self.low_weighted += value * length
            if self.low_blocks > self.gap:
                self._close()

    def finish(self) -> None:
        self._close()


def scan_source(
    reader: Reader,
    length: int,
    *,
    offset: int = 0,
    base: int = 0,
    block: int = DEFAULT_BLOCK,
    threshold: float = DEFAULT_THRESHOLD,
    min_length: Optional[int] = None,
    limit: int = DEFAULT_LIMIT,
    relative: bool = False,
    refine: bool = False,
    merge_gap: int = 0,
    profile: Any = None,
    chunk: int = DEFAULT_CHUNK,
    progress: Optional[ProgressCallback] = None,
) -> RegionScan:
    """Scan bytes ``[offset, offset + length)`` of ``reader``; region addresses are ``base + (position - offset)``.

    ``profile``, when given, receives ``profile.add(position, length,
    entropy)`` for every block (positions are reader offsets).  At most
    ``limit`` regions are returned; ``truncated`` tells whether more
    qualifying regions exist.  See the module documentation for the other
    options.
    """
    read = check_reader(reader)
    size = as_int(length, "length", 0)
    start = as_int(offset, "offset", 0)
    origin = as_int(base, "base", 0, MAX_ADDRESS)
    width = as_int(block, "block", 1, MAX_WINDOW)
    level = as_real(threshold, "threshold")
    if not 0.0 <= level <= 8.0:
        raise InputError(f"threshold must be between 0 and 8 bits per byte, got {threshold!r}")
    shortest = width if min_length is None else as_int(min_length, "min_length", 1)
    cap = as_int(limit, "limit", 1, MAX_LIMIT)
    gap = as_int(merge_gap, "merge_gap", 0, MAX_GAP_BLOCKS)
    for name, flag in (("relative", relative), ("refine", refine)):
        if not isinstance(flag, bool):
            raise InputError(f"{name} must be True or False")
    if profile is not None and not callable(getattr(profile, "add", None)):
        raise InputError("profile must have an add(offset, length, entropy) method")
    piece = as_int(chunk, "chunk", 1)
    check_progress(progress)
    if origin + size > MAX_ADDRESS + 1:
        raise InputError("base + length exceeds the 64-bit address space")
    runs = _Runs(level, gap, shortest, cap)
    blocks = 0
    # what random data scores in a block of each length, computed once per length for this scan
    expected: Dict[int, float] = {}
    for local, count, value in _block_values(read, start, size, width, relative, piece, progress):
        blocks += 1
        top = None
        if relative:
            top = expected.get(count)
            if top is None:
                top = expected[count] = expected_random_entropy(count)
        runs.add(local, count, value, block_score(value, count, relative, expected=top))
        if profile is not None:
            profile.add(start + local, count, value)
    runs.finish()
    regions: List[Region] = []
    previous_end = 0
    # refinement polls the callback as (bytes scanned, bytes to scan) = (size, size), so it can be cancelled
    poll = None if progress is None else (lambda _done, _total: progress(size, size))
    for index, (low, high, weighted, peak) in enumerate(runs.found):
        mean = weighted / (high - low)
        if refine:
            tick(progress, size, size)
            next_start = runs.found[index + 1][0] if index + 1 < len(runs.found) else size
            if low > 0:
                new_low = _far_edge(read, start, size, low, width, True, poll)
            else:
                new_low = _trim_fill(read, start, low, high, width, True)
            if high < size:
                new_high = _far_edge(read, start, size, high, width, False, poll)
            else:
                new_high = _trim_fill(read, start, low, high, width, False)
            new_low = max(new_low, previous_end)
            new_high = min(new_high, next_start)
            if new_low < new_high:
                low, high = new_low, new_high
        regions.append(Region(origin + low, high - low, mean, peak))
        previous_end = high
    return RegionScan(tuple(regions), blocks, runs.truncated, runs.dropped)


def find_regions(
    data: Any,
    *,
    base: int = 0,
    block: int = DEFAULT_BLOCK,
    threshold: float = DEFAULT_THRESHOLD,
    min_length: Optional[int] = None,
    limit: int = DEFAULT_LIMIT,
    relative: bool = False,
    refine: bool = False,
    merge_gap: int = 0,
    profile: Any = None,
    progress: Optional[ProgressCallback] = None,
) -> RegionScan:
    """Return the high-entropy regions of the in-memory ``data``; region addresses are ``base + offset``.

    ``min_length`` defaults to one block.  See :func:`scan_source`.
    """
    buf = as_bytes(data)
    return scan_source(
        bytes_reader(buf),
        len(buf),
        base=base,
        block=block,
        threshold=threshold,
        min_length=min_length,
        limit=limit,
        relative=relative,
        refine=refine,
        merge_gap=merge_gap,
        profile=profile,
        progress=progress,
    )


def combine_scans(scans: Sequence[RegionScan], limit: int = DEFAULT_LIMIT) -> RegionScan:
    """Merge scans of separate ranges into one, sorted by address and capped at ``limit`` regions."""
    cap = as_int(limit, "limit", 1, MAX_LIMIT)
    regions = sorted((region for scan in scans for region in scan.regions), key=lambda region: region.start)
    truncated = any(scan.truncated for scan in scans) or len(regions) > cap
    dropped = sum(scan.dropped for scan in scans) + max(len(regions) - cap, 0)
    return RegionScan(tuple(regions[:cap]), sum(scan.blocks for scan in scans), truncated, dropped)
