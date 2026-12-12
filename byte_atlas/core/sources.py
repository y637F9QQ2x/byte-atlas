"""Where every byte of a visualised source comes from.

A source (the raw file, the mapped segments of a view, or a selection) is
treated as one run of bytes numbered from 0: the *source offset*.  A
:class:`SourceMap` cuts that run into :class:`Span` pieces and records, for
each piece, where its bytes are read from and which virtual address (if any)
they have in the analysed view.  Reports use it to turn a pixel or a region
back into an address, and :class:`SpanReader` uses it to read the bytes while
keeping every later offset aligned when some bytes cannot be read.
"""

from __future__ import annotations

import bisect
import heapq
from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

from .errors import InputError
from .validation import as_int

__all__ = [
    "MAX_SPANS",
    "MAX_ADDRESS",
    "Span",
    "SourceMap",
    "build_source_map",
    "split_by_labels",
    "SpanReader",
    "format_range",
]

#: Most spans one source may have (:class:`SourceMap` refuses more; the plugin first falls back from
#: sections to segments, then joins runs of contiguous segments, to stay within it).
MAX_SPANS = 1 << 14
MAX_ADDRESS = (1 << 64) - 1


@dataclass(frozen=True)
class Span:
    """Source offsets ``[offset, offset + length)``, read from ``read_at`` onwards."""

    offset: int
    length: int
    #: Where the first byte is read (an address of the view the bytes come from).
    read_at: int
    #: Virtual address of the first byte in the analysed view, ``None`` when not mapped.
    address: Optional[int]
    #: Section or segment name, or a description such as ``"not mapped"``.
    name: str
    #: Permissions such as ``"r-x"`` ("" when unknown).
    perms: str = ""
    #: Zero-fill memory with no file bytes behind it (for example ``.bss``).
    unbacked: bool = False

    @property
    def end(self) -> int:
        """First source offset after the span."""
        return self.offset + self.length

    def address_of(self, offset: int) -> Optional[int]:
        """Address of source ``offset`` (which must lie in the span), ``None`` when not mapped."""
        if self.address is None:
            return None
        return self.address + (offset - self.offset)


def _check_span(span: Any, offset: int) -> Span:
    if not isinstance(span, Span):
        raise InputError("spans must be Span objects")
    if span.offset != offset:
        raise InputError(f"span at offset {span.offset} should start at {offset}")
    as_int(span.length, "span length", 1)
    as_int(span.read_at, "span read_at", 0, MAX_ADDRESS)
    if span.address is not None:
        as_int(span.address, "span address", 0, MAX_ADDRESS)
        if span.address + span.length > MAX_ADDRESS + 1:
            raise InputError("span runs past the 64-bit address space")
    if not isinstance(span.name, str) or not isinstance(span.perms, str) or not isinstance(span.unbacked, bool):
        raise InputError("span name and perms must be strings and unbacked a bool")
    return span


class SourceMap:
    """Consecutive spans covering source offsets ``[0, length)``."""

    __slots__ = ("_spans", "_starts", "_length")

    def __init__(self, spans: Iterable[Span]) -> None:
        checked: List[Span] = []
        offset = 0
        for span in spans:
            if len(checked) >= MAX_SPANS:
                raise InputError(f"a source may have at most {MAX_SPANS} spans")
            checked.append(_check_span(span, offset))
            offset += span.length
        self._spans = tuple(checked)
        self._starts = tuple(span.offset for span in checked)
        self._length = offset

    @property
    def spans(self) -> Tuple[Span, ...]:
        return self._spans

    @property
    def length(self) -> int:
        """Total number of source bytes."""
        return self._length

    def index_of(self, offset: int) -> Optional[int]:
        """Index of the span holding source ``offset`` (``None`` outside ``[0, length)``)."""
        position = as_int(offset, "offset")
        if not 0 <= position < self._length:
            return None
        return bisect.bisect_right(self._starts, position) - 1

    def span_at(self, offset: int) -> Optional[Span]:
        index = self.index_of(offset)
        return None if index is None else self._spans[index]

    def address_of(self, offset: int) -> Optional[int]:
        """Virtual address of source ``offset``, ``None`` when it is not mapped or out of range."""
        span = self.span_at(offset)
        return None if span is None else span.address_of(offset)

    def offset_of(self, address: int) -> Optional[int]:
        """Source offset of virtual ``address`` (the first span holding it), ``None`` when absent."""
        target = as_int(address, "address")
        for span in self._spans:
            if span.address is not None and span.address <= target < span.address + span.length:
                return span.offset + (target - span.address)
        return None

    def first_mapped(self, start: int, end: int) -> Optional[Tuple[int, int]]:
        """``(offset, address)`` of the first mapped byte in source offsets ``[start, end)``."""
        low = max(as_int(start, "start"), 0)
        high = min(as_int(end, "end"), self._length)
        index = self.index_of(low)
        while index is not None and index < len(self._spans) and self._spans[index].offset < high:
            span = self._spans[index]
            if span.address is not None:
                offset = max(low, span.offset)
                return offset, span.address + (offset - span.offset)
            index += 1
        return None

    def names_in(self, start: int, end: int, limit: int = 4) -> List[str]:
        """Distinct span names overlapping source offsets ``[start, end)``, at most ``limit`` of them."""
        low = max(as_int(start, "start"), 0)
        high = min(as_int(end, "end"), self._length)
        names: List[str] = []
        index = self.index_of(low)
        while index is not None and index < len(self._spans) and self._spans[index].offset < high:
            name = self._spans[index].name
            if name not in names:
                if len(names) >= limit:
                    names.append("...")
                    break
                names.append(name)
            index += 1
        return names

    def unbacked_ranges(self) -> List[Tuple[int, int]]:
        """``(offset, length)`` of every zero-fill span."""
        return [(span.offset, span.length) for span in self._spans if span.unbacked]


#: ``(read_at, length, address, name, perms, unbacked)`` of one piece, in source order.
Piece = Tuple[int, int, Optional[int], str, str, bool]


def build_source_map(pieces: Iterable[Piece]) -> SourceMap:
    """Number the pieces consecutively from source offset 0; empty pieces are dropped."""
    spans: List[Span] = []
    offset = 0
    for read_at, length, address, name, perms, unbacked in pieces:
        size = as_int(length, "length", 0)
        if not size:
            continue
        spans.append(Span(offset, size, read_at, address, name, perms, unbacked))
        offset += size
    return SourceMap(spans)


def split_by_labels(
    start: int, end: int, labels: Sequence[Tuple[int, int, str]], fallback: str
) -> List[Tuple[int, int, str]]:
    """Cut ``[start, end)`` wherever a label range (a section) begins or ends.

    Each piece is named after the label covering it (the one that starts
    first, then ends first, then by name, when labels overlap) or
    ``fallback`` when none does.  Returns ``(start, end, name)`` pieces in
    order.  The pieces are found in one sweep over the cuts, so many labels
    cost ``O(n log n)``, not ``O(n^2)``.
    """
    low = as_int(start, "start", 0)
    high = as_int(end, "end", low)
    if low == high:
        return []
    usable = sorted(
        (max(a, low), min(b, high), name)
        for a, b, name in labels
        if isinstance(a, int) and isinstance(b, int) and a < b and a < high and b > low
    )
    cuts = sorted({low, high, *(a for a, _, _ in usable), *(b for _, b, _ in usable)})
    pieces: List[Tuple[int, int, str]] = []
    # labels that started at or before the current cut, smallest (start, end, name) first; labels that
    # ended are dropped once they reach the top, so the top is the smallest label covering ``left``
    active: List[Tuple[int, int, str]] = []
    waiting = 0
    for left, right in zip(cuts, cuts[1:]):
        while waiting < len(usable) and usable[waiting][0] <= left:
            heapq.heappush(active, usable[waiting])
            waiting += 1
        while active and active[0][1] <= left:
            heapq.heappop(active)
        name = active[0][2] if active else fallback
        if pieces and pieces[-1][2] == name and pieces[-1][1] == left:
            pieces[-1] = (pieces[-1][0], right, name)
        else:
            pieces.append((left, right, name))
    return pieces


class SpanReader:
    """Reader over a :class:`SourceMap`: always returns exactly the bytes asked for.

    ``read(read_at, size)`` fetches raw bytes and may return fewer (or raise);
    bytes that cannot be read are replaced by zeros so that every later offset
    keeps its place, and are counted in :attr:`unreadable`.  Zero-fill spans
    are returned as zeros without reading.
    """

    def __init__(self, source_map: SourceMap, read: Callable[[int, int], Any]) -> None:
        if not isinstance(source_map, SourceMap):
            raise InputError("source_map must be a SourceMap")
        if not callable(read):
            raise InputError("read must be callable")
        self.source_map = source_map
        self._read = read
        #: Number of bytes that could not be read and were replaced by zeros.
        self.unreadable = 0

    def _fetch(self, address: int, size: int) -> bytes:
        parts: List[bytes] = []
        done = 0
        while done < size:
            try:
                piece = self._read(address + done, size - done)
            except Exception:
                piece = b""
            if not isinstance(piece, (bytes, bytearray, memoryview)):
                piece = b""
            piece = bytes(piece[:size - done])
            if not piece:
                break
            parts.append(piece)
            done += len(piece)
        if done < size:
            self.unreadable += size - done
            parts.append(bytes(size - done))
        return b"".join(parts)

    def __call__(self, offset: int, size: int) -> bytes:
        start = as_int(offset, "offset", 0)
        want = as_int(size, "size", 0)
        if start + want > self.source_map.length:
            raise InputError(f"read of {want} bytes at {start} runs past the source ({self.source_map.length} bytes)")
        parts: List[bytes] = []
        position = start
        stop = start + want
        index = self.source_map.index_of(position) if want else None
        spans = self.source_map.spans
        while position < stop and index is not None:
            span = spans[index]
            count = min(stop, span.end) - position
            if span.unbacked:
                parts.append(bytes(count))
            else:
                parts.append(self._fetch(span.read_at + (position - span.offset), count))
            position += count
            index += 1
        return b"".join(parts)


def format_range(start: int, end: int) -> str:
    """Half-open range notation ``[0x1000, 0x2000)``: the end is the first byte *after* the range."""
    return f"[{as_int(start, 'start'):#x}, {as_int(end, 'end'):#x})"
