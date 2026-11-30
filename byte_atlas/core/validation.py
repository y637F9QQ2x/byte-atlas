"""Argument checks shared by the core modules.

Each helper raises :class:`~.errors.InputError` for a bad argument, so public
functions fail early with a clear message instead of a bare ``TypeError`` from
deep inside a loop.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Optional, Tuple

from .errors import Cancelled, InputError

__all__ = [
    "ProgressCallback",
    "as_bytes",
    "as_int",
    "as_real",
    "as_rgb",
    "check_progress",
    "tick",
    "subrange",
]

#: ``progress(done, total)``; returning ``False`` (exactly) cancels the operation.
ProgressCallback = Callable[[int, int], Any]


def as_bytes(data: Any, name: str = "data") -> bytes:
    """Return ``data`` as ``bytes``; ``bytes``, ``bytearray`` and ``memoryview`` are accepted."""
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        try:
            return bytes(data)
        except (TypeError, ValueError, BufferError) as exc:
            raise InputError(f"{name} is not a readable byte buffer: {exc}") from None
    raise InputError(f"{name} must be bytes, bytearray or memoryview, not {type(data).__name__}")


def as_int(value: Any, name: str, minimum: Optional[int] = None, maximum: Optional[int] = None) -> int:
    """Return ``value`` as a plain ``int`` within ``[minimum, maximum]``; ``bool`` is rejected."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise InputError(f"{name} must be an integer, not {type(value).__name__}")
    result = int(value)
    if minimum is not None and result < minimum:
        raise InputError(f"{name} must be >= {minimum}, got {result}")
    if maximum is not None and result > maximum:
        raise InputError(f"{name} must be <= {maximum}, got {result}")
    return result


def as_real(value: Any, name: str) -> float:
    """Return ``value`` (an ``int`` or ``float``, not ``bool``) as a ``float``.

    Integers too large for a float become ``inf``/``-inf``; NaN is passed through
    for the caller to decide on.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{name} must be a number, not {type(value).__name__}")
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


def as_rgb(value: Any, name: str = "color") -> Tuple[int, int, int]:
    """Return ``value`` as an ``(r, g, b)`` tuple of integers in 0..255."""
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise InputError(f"{name} must be an (r, g, b) tuple")
    return (
        as_int(value[0], f"{name} red", 0, 255),
        as_int(value[1], f"{name} green", 0, 255),
        as_int(value[2], f"{name} blue", 0, 255),
    )


def check_progress(progress: Any) -> Optional[ProgressCallback]:
    """Validate an optional progress callback."""
    if progress is not None and not callable(progress):
        raise InputError("progress must be callable or None")
    return progress


def tick(progress: Optional[ProgressCallback], done: int, total: int) -> None:
    """Report progress; raise :class:`Cancelled` when the callback returns ``False``."""
    if progress is not None and progress(done, total) is False:
        raise Cancelled("operation cancelled")


def subrange(progress: Optional[ProgressCallback], start: int, stop: int, total: int) -> Optional[ProgressCallback]:
    """Map the progress of one phase onto ``[start, stop]`` of an overall ``total``.

    Lets an operation made of several phases (reading, computing, drawing)
    report one steadily rising figure instead of restarting at 0% per phase.
    """
    if progress is None:
        return None
    low = as_int(start, "start", 0)
    high = as_int(stop, "stop", low)
    whole = as_int(total, "total", high)

    def report(done: int, part: int) -> Any:
        if part <= 0:
            return progress(low, whole)
        fraction = min(max(done, 0), part) / part
        return progress(low + int((high - low) * fraction), whole)

    return report
