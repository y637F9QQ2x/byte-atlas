from __future__ import annotations

import random

import pytest

from byte_atlas.core import annotations
from byte_atlas.core.errors import InputError
from byte_atlas.core.regions import Region

REGION = Region(0x401000, 0x2000, 7.912, 7.98)
LINE = annotations.region_comment(REGION)


def test_comment_text():
    assert LINE == (
        "Byte Atlas: high-entropy region [0x401000, 0x403000) (end exclusive; 8,192 bytes, "
        "mean 7.91 bits/byte, peak 7.98)"
    )
    hinted = annotations.region_comment(REGION, "likely compressed\nsecond line")
    assert hinted == LINE + "; likely compressed second line"
    assert "\n" not in hinted and annotations.is_annotation(hinted)
    assert annotations.region_comment(REGION, None) == annotations.region_comment(REGION, "  ") == LINE
    with pytest.raises(InputError):
        annotations.region_comment(REGION, 5)
    assert annotations.is_annotation(LINE)
    assert not annotations.is_annotation("user note")
    assert not annotations.is_annotation(None)


@pytest.mark.parametrize("existing,expected", [
    ("", LINE),
    (None, LINE),
    ("user note", "user note\n" + LINE),
    ("user note\n", "user note\n\n" + LINE),
    ("line 1\r\nline 2", "line 1\r\nline 2\n" + LINE),
    ("Byte Atlas: high-entropy region 0x1-0x2 (old)", LINE),
    ("keep\nByte Atlas: high-entropy region 0x1-0x2 (old)\nalso keep", "keep\nalso keep\n" + LINE),
])
def test_merge(existing, expected):
    assert annotations.merge_comment(existing, LINE) == expected


@pytest.mark.parametrize("comment", ["", "user note", "user note\n", "a\n\nb", "  spaced  ", "unicode \u00e9\u4e2d",
                                     "line 1\r\nline 2", "\n", "Byte Atlas without the full marker"])
def test_strip_restores_the_original_comment(comment):
    merged = annotations.merge_comment(comment, LINE)
    assert annotations.strip_annotation(merged) == comment
    assert annotations.merge_comment(merged, LINE) == merged


def test_strip_leaves_comments_without_annotations_untouched():
    for comment in ("x", "x\r\ny\r\n", "\u2028odd separator\u2028", ""):
        assert annotations.strip_annotation(comment) is comment or annotations.strip_annotation(comment) == comment
    assert annotations.strip_annotation(None) == ""


def test_strip_removes_every_annotation_line():
    comment = "\n".join([LINE, "keep", LINE, "also"])
    assert annotations.strip_annotation(comment) == "keep\nalso"
    assert annotations.strip_annotation(LINE) == ""


@pytest.mark.parametrize("line", ["not ours", LINE + "\nsecond line", "", None, 5])
def test_merge_rejects_foreign_lines(line):
    with pytest.raises(InputError):
        annotations.merge_comment("x", line)


@pytest.mark.parametrize("comment", [5, b"bytes", ["list"]])
def test_non_string_comments_are_rejected(comment):
    with pytest.raises(InputError):
        annotations.strip_annotation(comment)
    with pytest.raises(InputError):
        annotations.merge_comment(comment, LINE)


def test_region_comment_needs_a_region():
    with pytest.raises(InputError):
        annotations.region_comment((0, 1, 2.0, 3.0))


def test_fuzz_merge_and_strip_invariants():
    rng = random.Random(42)
    fragments = ["", "note", "TODO", " ", "\r", LINE, annotations.MARKER, annotations.MARKER + " other", "x" * 40, "\u00e9"]
    for _ in range(3000):
        comment = "\n".join(rng.choice(fragments) for _ in range(rng.randint(0, 6)))
        line = annotations.region_comment(Region(rng.randrange(1 << 32), rng.randint(1, 1 << 20), rng.uniform(0, 8), 8.0))
        merged = annotations.merge_comment(comment, line)
        stripped = annotations.strip_annotation(comment)
        assert merged.split("\n").count(line) == 1
        assert sum(1 for part in merged.split("\n") if part.startswith(annotations.MARKER)) == 1
        assert annotations.strip_annotation(merged) == stripped
        assert annotations.strip_annotation(stripped) == stripped
        assert annotations.merge_comment(merged, line) == merged
