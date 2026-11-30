"""Bounds-checked sequential reader used by the parsers."""

from __future__ import annotations

from typing import Any, Optional

from .errors import InputError, ParseError
from .validation import as_bytes

__all__ = ["ByteReader"]


class ByteReader:
    """Read big-endian integers and byte strings from an immutable buffer.

    Every read checks the remaining length first and raises
    :class:`~.errors.ParseError` instead of returning short data, so a parser
    built on it never sees ``IndexError`` or ``struct.error``.  Integers are
    decoded with ``int.from_bytes``; ``struct`` is not used at all.
    """

    __slots__ = ("_buf", "_pos", "_end")

    def __init__(self, data: Any, start: int = 0, end: Optional[int] = None) -> None:
        buf = as_bytes(data)
        stop = len(buf) if end is None else end
        for name, value in (("start", start), ("end", stop)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise InputError(f"reader {name} must be an integer")
        if not 0 <= start <= stop <= len(buf):
            raise InputError(f"invalid reader bounds [{start}, {stop}) for {len(buf)} bytes")
        self._buf = buf
        self._pos = start
        self._end = stop

    @property
    def offset(self) -> int:
        """Absolute offset of the next byte to be read."""
        return self._pos

    @property
    def remaining(self) -> int:
        """Number of bytes left before the end bound."""
        return self._end - self._pos

    def at_end(self) -> bool:
        """``True`` when every byte up to the end bound has been consumed."""
        return self._pos >= self._end

    def _claim(self, size: Any) -> int:
        if isinstance(size, bool) or not isinstance(size, int):
            raise InputError(f"read size must be an integer, not {type(size).__name__}")
        if size < 0:
            raise ParseError(f"negative length {size} at offset {self._pos}")
        if size > self._end - self._pos:
            raise ParseError(
                f"truncated data: {size} bytes needed at offset {self._pos}, {self._end - self._pos} available"
            )
        start = self._pos
        self._pos = start + size
        return start

    def read(self, size: int) -> bytes:
        """Consume and return exactly ``size`` bytes."""
        start = self._claim(size)
        return self._buf[start:self._pos]

    def peek(self, size: int) -> bytes:
        """Return the next ``size`` bytes without consuming them."""
        start = self._claim(size)
        self._pos = start
        return self._buf[start:start + size]

    def skip(self, size: int) -> None:
        """Consume ``size`` bytes without copying them."""
        self._claim(size)

    def u8(self) -> int:
        """Consume one unsigned byte."""
        return self.read(1)[0]

    def u16(self) -> int:
        """Consume a big-endian unsigned 16-bit integer."""
        return int.from_bytes(self.read(2), "big")

    def u32(self) -> int:
        """Consume a big-endian unsigned 32-bit integer."""
        return int.from_bytes(self.read(4), "big")
