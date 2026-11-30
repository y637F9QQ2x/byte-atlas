from __future__ import annotations

import os

import pytest

from byte_atlas.core import fileio
from byte_atlas.core.errors import InputError


def _leftovers(directory):
    return [name for name in os.listdir(directory) if name.startswith(".byte-atlas-")]


def test_write_atomic_creates_and_replaces(tmp_path):
    target = tmp_path / "image.png"
    written = fileio.write_atomic(str(target), b"first")
    assert written == str(target) and target.read_bytes() == b"first"
    fileio.write_atomic(str(target), bytearray(b"second"))
    assert target.read_bytes() == b"second"
    assert not _leftovers(tmp_path)


def test_write_atomic_relative_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    written = fileio.write_atomic("relative.png", b"data")
    assert os.path.isabs(written) and (tmp_path / "relative.png").read_bytes() == b"data"


def test_write_atomic_keeps_the_old_file_when_the_final_rename_fails(tmp_path, monkeypatch):
    target = tmp_path / "image.png"
    target.write_bytes(b"old")

    def broken_replace(source, destination):
        raise OSError("disk on fire")

    monkeypatch.setattr(fileio.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk on fire"):
        fileio.write_atomic(str(target), b"new")
    assert target.read_bytes() == b"old"
    assert not _leftovers(tmp_path)


def test_write_atomic_into_a_missing_directory(tmp_path):
    with pytest.raises(OSError):
        fileio.write_atomic(str(tmp_path / "missing" / "image.png"), b"x")


@pytest.mark.parametrize("path,data", [("", b"x"), (None, b"x"), (5, b"x"), ("x.png", "text"), ("x.png", None)])
def test_write_atomic_rejects_bad_arguments(path, data, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(InputError):
        fileio.write_atomic(path, data)
    assert not os.listdir(tmp_path)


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
