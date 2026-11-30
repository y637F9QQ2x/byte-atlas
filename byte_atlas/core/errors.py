"""Exception hierarchy shared by every core module.

``InputError`` and ``ParseError`` derive from ``ValueError`` as well as from
``ByteAtlasError``, so callers can catch either the package-specific base class
or the standard one.  Core code never lets ``IndexError``, ``struct.error``,
``zlib.error``, ``RecursionError`` or ``MemoryError`` escape on bad input.
"""

from __future__ import annotations

__all__ = ["ByteAtlasError", "InputError", "ParseError", "Cancelled"]


class ByteAtlasError(Exception):
    """Base class of every error Byte Atlas raises on purpose."""


class InputError(ByteAtlasError, ValueError):
    """An argument is outside the documented domain (wrong type, range or size)."""


class ParseError(ByteAtlasError, ValueError):
    """Data handed to a parser is malformed, truncated, unsupported or over a hard limit."""


class Cancelled(ByteAtlasError):
    """A progress callback asked the running operation to stop."""
