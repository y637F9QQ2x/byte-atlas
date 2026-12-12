"""File name helpers: safe default file names and extensions.

The core does no file I/O; the plugin glue writes the files.
"""

from __future__ import annotations

import re
from typing import Any

from .errors import InputError

__all__ = ["MAX_NAME_LENGTH", "safe_file_name", "with_extension"]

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

