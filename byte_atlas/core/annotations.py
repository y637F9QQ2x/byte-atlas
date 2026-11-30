"""Comment text for high-entropy region annotations (pure string logic).

Byte Atlas writes exactly one line per annotated address, starting with
:data:`MARKER`.  Merging replaces an earlier Byte Atlas line instead of adding a
second one, and stripping removes only Byte Atlas lines, so other comment text
is preserved byte for byte: ``strip_annotation(merge_comment(c, line)) == c``
for any comment ``c`` that holds no Byte Atlas line.
"""

from __future__ import annotations

from typing import Any

from .errors import InputError
from .regions import Region

__all__ = ["MARKER", "region_comment", "is_annotation", "strip_annotation", "merge_comment"]

MARKER = "Byte Atlas: high-entropy region"


def _text(value: Any, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InputError(f"{name} must be a string, not {type(value).__name__}")
    return value


def region_comment(region: Region, hint: Any = "") -> str:
    """The comment line describing ``region``; ``hint`` (one line, such as a chi-square verdict) is appended.

    The range is written half-open, ``[start, end)``: ``end`` is the first
    address after the region.
    """
    if not isinstance(region, Region):
        raise InputError("region must be a Region")
    extra = " ".join(_text(hint, "hint").split())
    return (
        f"{MARKER} [{region.start:#x}, {region.end:#x}) (end exclusive; {region.length:,} bytes, "
        f"mean {region.mean_entropy:.2f} bits/byte, peak {region.peak_entropy:.2f})"
        + (f"; {extra}" if extra else "")
    )


def is_annotation(line: Any) -> bool:
    """``True`` when ``line`` is a Byte Atlas annotation line."""
    return isinstance(line, str) and line.startswith(MARKER)


def strip_annotation(comment: Any) -> str:
    """Remove Byte Atlas lines from ``comment``; any other text is returned unchanged."""
    text = _text(comment, "comment")
    lines = text.split("\n")
    kept = [line for line in lines if not line.startswith(MARKER)]
    if len(kept) == len(lines):
        return text
    return "\n".join(kept)


def merge_comment(existing: Any, line: Any) -> str:
    """Return ``existing`` with its Byte Atlas line (if any) replaced by ``line``."""
    new_line = _text(line, "line")
    if not new_line.startswith(MARKER) or "\n" in new_line:
        raise InputError("line must be a single Byte Atlas annotation line")
    base = strip_annotation(existing)
    return new_line if not base else base + "\n" + new_line
