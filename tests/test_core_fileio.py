from __future__ import annotations

import pytest

from byte_atlas.core import fileio
from byte_atlas.core.errors import InputError


@pytest.mark.parametrize("stem,suffix,expected", [
    ("sample.exe", ".png", "sample.exe.png"),
    ("..hidden", ".png", "hidden.png"),
    ("a/b\\c:d", ".x", "a_b_c_d.x"),
    ("", ".png", "untitled.png"),
    ("...", ".png", "untitled.png"),
    ("\u00e9t\u00e9", ".png", "_t_.png"),
])
def test_safe_file_name(stem, suffix, expected):
    assert fileio.safe_file_name(stem, suffix) == expected


def test_safe_file_name_limits_the_length():
    name = fileio.safe_file_name("x" * 500, ".hilbert-entropy.png")
    assert len(name) == fileio.MAX_NAME_LENGTH and name.endswith(".hilbert-entropy.png")
    with pytest.raises(InputError):
        fileio.safe_file_name("x", "." + "y" * fileio.MAX_NAME_LENGTH)
    with pytest.raises(InputError):
        fileio.safe_file_name(None, ".png")


def test_with_extension():
    assert fileio.with_extension("out", ".png") == "out.png"
    assert fileio.with_extension("out.PNG", ".png") == "out.PNG"
    assert fileio.with_extension("out.png.bak", ".png") == "out.png.bak.png"
    for path, extension in (("", ".png"), (None, ".png"), ("x", "png"), ("x", None)):
        with pytest.raises(InputError):
            fileio.with_extension(path, extension)
