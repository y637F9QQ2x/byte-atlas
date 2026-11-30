"""File helpers: atomic writes and safe default file names."""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from typing import Any

from .errors import InputError
from .validation import as_bytes

__all__ = ["MAX_NAME_LENGTH", "safe_file_name", "with_extension", "write_atomic"]

MAX_NAME_LENGTH = 120
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_file_name(stem: Any, suffix: Any) -> str:
    """Build a file name from ``stem`` + ``suffix`` using only ``[A-Za-z0-9._-]``.

    Runs of other characters become ``_``; leading dots are dropped (no hidden
    files, no ``..``) and the stem is shortened so the name stays within
    :data:`MAX_NAME_LENGTH` characters.
    """
    if not isinstance(stem, str) or not isinstance(suffix, str):
        raise InputError("stem and suffix must be strings")
    clean_suffix = _UNSAFE.sub("_", suffix)
    if len(clean_suffix) >= MAX_NAME_LENGTH:
        raise InputError("suffix is too long")
    clean_stem = _UNSAFE.sub("_", stem).lstrip(".") or "untitled"
    clean_stem = clean_stem[: MAX_NAME_LENGTH - len(clean_suffix)]
    return clean_stem + clean_suffix


def with_extension(path: Any, extension: Any) -> str:
    """Append ``extension`` (for example ``".png"``) unless ``path`` already ends with it (any case)."""
    if not isinstance(path, str) or not path:
        raise InputError("path must be a non-empty string")
    if not isinstance(extension, str) or not extension.startswith("."):
        raise InputError("extension must be a string starting with '.'")
    return path if path.lower().endswith(extension.lower()) else path + extension


def write_atomic(path: Any, data: Any) -> str:
    """Write ``data`` to ``path`` through a temporary file in the same directory.

    The target either keeps its old content or receives the complete new
    content, never a partial file.  Returns the absolute path written.
    ``OSError`` is propagated to the caller.
    """
    if not isinstance(path, str) or not path:
        raise InputError("path must be a non-empty string")
    payload = as_bytes(data)
    target = os.path.abspath(path)
    handle, temporary = tempfile.mkstemp(prefix=".byte-atlas-", suffix=".tmp", dir=os.path.dirname(target))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    return target
