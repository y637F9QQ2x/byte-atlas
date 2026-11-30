"""Reading data through a callback, so large sources never have to sit in memory.

A *reader* is any callable ``reader(offset, size)`` that returns exactly
``size`` bytes starting at ``offset`` of a source of known length.  The
analysis functions take a reader instead of a ``bytes`` object and fetch the
data piece by piece; :func:`bytes_reader` adapts an in-memory buffer.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator, Sequence, Tuple

from .errors import InputError
from .validation import as_bytes, as_int

__all__ = [
    "Reader",
    "DEFAULT_CHUNK",
    "MAX_GAP",
    "bytes_reader",
    "check_reader",
    "read_exact",
    "read_chunks",
    "window_groups",
]

Reader = Callable[[int, int], Any]

#: Bytes fetched per read when a source is walked sequentially (4 MiB).
DEFAULT_CHUNK = 1 << 22
#: Windows closer than this are fetched with one read (the gap is read and skipped).
MAX_GAP = 1 << 12


def bytes_reader(data: Any) -> Reader:
    """A reader over an in-memory buffer."""
    buf = as_bytes(data)

    def read(offset: int, size: int) -> bytes:
        return buf[offset:offset + size]

    return read


def check_reader(reader: Any) -> Reader:
    """Validate a reader callback."""
    if not callable(reader):
        raise InputError("reader must be callable")
    return reader


def read_exact(reader: Reader, offset: int, size: int) -> bytes:
    """Call ``reader`` and insist on exactly ``size`` bytes back."""
    want = as_int(size, "size", 0)
    if not want:
        return b""
    data = reader(as_int(offset, "offset", 0), want)
    try:
        buf = as_bytes(data, "reader result")
    except InputError:
        raise InputError(f"reader returned {type(data).__name__} instead of bytes") from None
    if len(buf) != want:
        raise InputError(f"reader returned {len(buf)} bytes at offset {offset}, expected {want}")
    return buf


def read_chunks(reader: Reader, offset: int, length: int, chunk: int = DEFAULT_CHUNK) -> Iterator[Tuple[int, bytes]]:
    """Yield ``(offset, data)`` for consecutive pieces of ``[offset, offset + length)``."""
    start = as_int(offset, "offset", 0)
    size = as_int(length, "length", 0)
    step = as_int(chunk, "chunk", 1)
    done = 0
    while done < size:
        want = min(step, size - done)
        yield start + done, read_exact(reader, start + done, want)
        done += want


def window_groups(
    starts: Sequence[int], ends: Sequence[int], *, max_span: int = DEFAULT_CHUNK, max_gap: int = MAX_GAP
) -> Iterator[Tuple[int, int, int, int]]:
    """Group windows ``[starts[i], ends[i])`` into reads; yield ``(first, stop, low, high)``.

    Windows ``first .. stop - 1`` all lie inside ``[low, high)``, which is one
    read.  Both sequences must be non-decreasing and of equal length.  A group
    grows while the next window starts at most ``max_gap`` bytes after the
    group's end and the group stays within ``max_span`` bytes; a single window
    larger than ``max_span`` is a group of its own.
    """
    count = len(starts)
    if len(ends) != count:
        raise InputError("starts and ends must have the same length")
    span = as_int(max_span, "max_span", 1)
    gap = as_int(max_gap, "max_gap", 0)
    index = 0
    while index < count:
        first = index
        low = starts[index]
        high = ends[index]
        index += 1
        while index < count and starts[index] - high <= gap and ends[index] - low <= span:
            if ends[index] > high:
                high = ends[index]
            index += 1
        yield first, index, low, high
