from __future__ import annotations

import json

import pytest
from _support import random_bytes, seeded

from byte_atlas import bn_adapter as adapter
from byte_atlas.core import annotations, regions
from byte_atlas.core.errors import Cancelled, InputError
from byte_atlas.core.profile import EntropyProfile
from byte_atlas.core.regions import Region


class _Broken:
    """An object whose every attribute access fails, like a disposed view."""

    def __getattr__(self, name):
        raise RuntimeError("disposed")


def _spans(source):
    return [(s.offset, s.length, s.read_at, s.address, s.name, s.unbacked) for s in source.source_map.spans]


def _pe_like(bn, overlay=b"OVERLAY!" * 64):
    """Headers (0x400 bytes), .text mapped from file 0x400, .data (with .bss tail) from 0x1400, then an overlay."""
    rng = seeded(11)
    headers = b"MZ" + bytes(0x3FE)
    text = b"\x55\x8b\xec" * 1365 + b"\xc3"  # 4096 bytes
    data = random_bytes(rng, 0x1000)
    raw = headers + text + data + overlay
    sections = [bn.Section(".text", 0x401000, 0x1000), bn.Section(".data", 0x402000, 0x1000),
                bn.Section(".bss", 0x403000, 0x800)]
    bv = bn.BinaryView(segments=[(0x401000, text, 0x400), (0x402000, data, 0x1400, 0x1800)], raw=raw,
                       filename="C:\\samples\\pe.exe", sections=sections)
    return bv, raw


def test_view_name(bn):
    assert adapter.view_name(bn.BinaryView(b"x", filename="C:\\samples\\a.exe")) == "a.exe"
    assert adapter.view_name(bn.BinaryView(b"x", filename="/tmp/b.elf")) == "b.elf"
    assert adapter.view_name(bn.BinaryView(b"x", filename="")) == "untitled"
    assert adapter.view_name(_Broken()) == "untitled"


def test_has_data(bn):
    assert adapter.has_data(None) is False
    assert adapter.has_data(bn.BinaryView()) is False
    assert adapter.has_data(bn.BinaryView(b"\x00")) is True
    assert adapter.has_data(_Broken()) is False


def test_raw_view_prefers_the_file_raw_view(bn):
    bv = bn.BinaryView(b"mapped", 0x400000, raw=b"raw file bytes")
    assert adapter.raw_view(bv) is bv.file.raw
    parent = bn.BinaryView(b"parent")
    child = bn.BinaryView(b"child", parent=parent)
    assert adapter.raw_view(child) is parent
    lonely = bn.BinaryView(b"alone")
    assert adapter.raw_view(lonely) is lonely


def test_raw_view_survives_cycles_and_broken_parents(bn):
    looped = bn.BinaryView(b"loop")
    looped._parent = looped
    assert adapter.raw_view(looped) is looped

    class Odd:
        file = None

        @property
        def parent_view(self):
            raise RuntimeError("no parent")

    odd = Odd()
    assert adapter.raw_view(odd) is odd


def test_segment_ranges(bn):
    bv = bn.BinaryView(segments=[(0x3000, b"c" * 16), (0x1000, b"a" * 16), (0x2000, b"b" * 16)])
    assert adapter.segment_ranges(bv) == [(0x1000, 16), (0x2000, 16), (0x3000, 16)]
    bv._segments = [bn.Segment(0x1000, 0x100), bn.Segment(0x1080, 0x100), bn.Segment(0x1180, 0x10),
                    bn.Segment(0x5000, 0), bn.Segment(-16, 8), bn.Segment(0x9000, 0x10)]
    assert adapter.segment_ranges(bv) == [(0x1000, 0x190), (0x9000, 0x10)]
    bv._segments = []
    assert adapter.segment_ranges(bv) == [(0x1000, 0x2010)]
    assert adapter.segment_ranges(bn.BinaryView()) == []

    class BadSegment:
        @property
        def start(self):
            raise RuntimeError("bad")

    bv._segments = [BadSegment(), bn.Segment(0x1000, 4)]
    assert adapter.segment_ranges(bv) == [(0x1000, 4)]
    assert adapter.segment_ranges(_Broken()) == []


def test_segments_without_file_backing_details_count_as_backed(bn):
    class Plain:
        start, end, readable, writable, executable = 0x1000, 0x1010, True, False, True

        @property
        def data_offset(self):
            raise RuntimeError("old API")

    bv = bn.BinaryView(b"x" * 16, 0x1000)
    bv._segments = [Plain()]
    source = adapter.view_source(bv)
    assert _spans(source) == [(0, 16, 0x1000, 0x1000, "segment 0x1000", False)]
    assert source.source_map.spans[0].perms == "r-x"


def test_file_source_maps_file_offsets_to_addresses(bn):
    bv, raw = _pe_like(bn)
    source = adapter.file_source(bv)
    assert source.kind == "file" and source.label == 'file "pe.exe"' and source.length == len(raw)
    assert _spans(source) == [
        (0, 0x400, 0, None, "not mapped (headers)", False),
        (0x400, 0x1000, 0x400, 0x401000, ".text", False),
        (0x1400, 0x1000, 0x1400, 0x402000, ".data", False),
        (0x2400, 512, 0x2400, None, "not mapped (overlay: data after the last mapped byte)", False),
    ]
    assert source.reader(0, len(raw)) == raw
    assert source.source_map.address_of(0x1404) == 0x402004
    assert source.source_map.offset_of(0x401010) == 0x410
    assert source.unreadable_note() == ""
    assert adapter.unmapped_file_bytes(bv) == 0x400 + 512


def test_file_source_of_the_raw_view_itself(bn):
    raw = bn.BinaryView(b"just bytes", 0)
    source = adapter.file_source(raw)
    assert _spans(source) == [(0, 10, 0, 0, "file", False)]
    assert adapter.file_source(bn.BinaryView()).length == 0
    assert adapter.file_source(_Broken()).length == 0


def test_file_source_handles_overlapping_and_out_of_file_segments(bn):
    raw = bytes(range(256)) * 4
    bv = bn.BinaryView(segments=[(0x1000, raw[0:512], 0), (0x9000, raw[256:768], 256), (0x20000, b"z" * 64, 5000)],
                       raw=raw)
    spans = _spans(adapter.file_source(bv))
    # the second segment re-maps file bytes 256..511; only its new part (512..767) gets a span
    assert spans == [
        (0, 512, 0, 0x1000, "segment 0x1000", False),
        (512, 256, 512, 0x9100, "segment 0x9000", False),
        (768, 256, 768, None, "not mapped (overlay: data after the last mapped byte)", False),
    ]
    unmapped = bn.BinaryView(segments=[(0x1000, b"q" * 8, 9999)], raw=b"abc")
    assert _spans(adapter.file_source(unmapped)) == [(0, 3, 0, None, "not mapped", False)]


def test_view_source_joins_segments_and_leaves_out_zero_fill(bn):
    bv, raw = _pe_like(bn)
    source = adapter.view_source(bv)
    assert source.label == 'mapped segments of "pe.exe"'
    assert _spans(source) == [(0, 0x1000, 0x401000, 0x401000, ".text", False),
                              (0x1000, 0x1000, 0x402000, 0x402000, ".data", False)]
    assert source.reader(0, source.length) == raw[0x400:0x2400]
    assert any("2,048 bytes of zero-fill memory" in note and "byte_atlas.includeUnbacked" in note
               for note in source.notes)
    included = adapter.view_source(bv, include_unbacked=True)
    assert _spans(included)[-1] == (0x2000, 0x800, 0x403000, 0x403000, ".bss", True)
    assert included.source_map.unbacked_ranges() == [(0x2000, 0x800)]
    assert included.reader(0x1FFE, 4) == raw[0x23FE:0x2400] + b"\x00\x00"
    assert not any("zero-fill" in note for note in included.notes)


def test_view_source_mentions_gaps_and_overlaps_are_read_once(bn):
    bv = bn.BinaryView(segments=[(0x2000, b"second"), (0x1000, b"first")], filename="a.bin")
    source = adapter.view_source(bv)
    assert source.reader(0, source.length) == b"firstsecond"
    assert [(s.address, s.length) for s in source.source_map.spans] == [(0x1000, 5), (0x2000, 6)]
    assert any("gaps between them (1)" in note for note in source.notes)
    overlapping = bn.BinaryView(b"x" * 32, 0x1000)
    overlapping._segments = [bn.Segment(0x1000, 0x20), bn.Segment(0x1010, 0x20)]
    assert [(s.address, s.length) for s in adapter.view_source(overlapping).source_map.spans] == [(0x1000, 0x20),
                                                                                                    (0x1020, 0x10)]
    empty = adapter.view_source(bn.BinaryView())
    assert (empty.length, empty.notes) == (0, [])


def test_view_without_segments_is_one_piece(bn):
    bv = bn.BinaryView(b"abcdef", 0x500)
    bv._segments = []
    source = adapter.view_source(bv)
    assert _spans(source) == [(0, 6, 0x500, 0x500, "view", False)]


def test_short_reads_keep_later_offsets_aligned(bn, monkeypatch):
    first, second = b"A" * 100, b"B" * 100
    bv = bn.BinaryView(segments=[(0x1000, first), (0x2000, second)])
    real = bv.read
    monkeypatch.setattr(bv, "read", lambda addr, length: real(addr, min(length, 40)) if addr < 0x1050 else b"")
    source = adapter.view_source(bv)
    data = source.reader(0, 200)
    assert len(data) == 200
    assert data[:80] == b"A" * 80 and data[80:] == bytes(120)
    assert source.unreadable_note() == "120 bytes could not be read and were treated as zero bytes."
    assert any(level == "warn" and "120 bytes could not be read" in text for level, text, _ in bn.LOG)


def test_unreadable_bytes_read_twice_are_noted_once_with_the_error(bn, monkeypatch):
    bv = bn.BinaryView(segments=[(0x1000, b"A" * 100)])
    real = bv.read

    def failing(addr, length):
        if addr >= 0x1040:
            raise OSError("page not present")
        return real(addr, min(length, 0x1040 - addr))

    monkeypatch.setattr(bv, "read", failing)
    source = adapter.view_source(bv)
    for _ in range(4):  # scanning, edge refinement and statistics read the same bytes again
        assert source.reader(0, 100) == b"A" * 64 + bytes(36)
    note = source.unreadable_note()
    assert note.startswith("36 bytes could not be read and were treated as zero bytes. 4 reads failed; the first "
                           "error was OSError: page not present (reading 36 bytes at 0x1040).")
    warnings = [text for level, text, _ in bn.LOG if level == "warn"]
    assert any("36 bytes could not be read" in text for text in warnings)
    assert sum("read error: OSError: page not present" in text for text in warnings) == 4


def test_selection_source_walks_segments_and_skips_gaps(bn):
    bv = bn.BinaryView(segments=[(0x1000, bytes(range(16)) * 4), (0x2000, b"X" * 32)], filename="s.bin")
    source = adapter.selection_source(bv, 0x1030, 0x1000)
    assert source.label == 'selection [0x1030, 0x2030) of "s.bin"'
    assert source.reader(0, source.length) == bytes(range(16)) + b"X" * 32
    assert [(s.address, s.length) for s in source.source_map.spans] == [(0x1030, 16), (0x2000, 32)]
    assert source.notes == ["4,048 bytes of the selection are not in any segment and were skipped."]
    inside = adapter.selection_source(bv, 0x1004, 8)
    assert inside.reader(0, 8) == bytes(range(4, 12)) and inside.notes == []
    assert adapter.selection_source(bv, -5, -1).length == 0


def test_selection_over_zero_fill(bn):
    bv, raw = _pe_like(bn)
    source = adapter.selection_source(bv, 0x402F00, 0x200)
    assert source.length == 0x100
    assert any("256 bytes of zero-fill memory" in note for note in source.notes)
    included = adapter.selection_source(bv, 0x402F00, 0x200, include_unbacked=True)
    assert included.length == 0x200 and included.source_map.unbacked_ranges() == [(0x100, 0x100)]


def test_collect_dispatch(bn):
    bv = bn.BinaryView(b"mapped", 0x1000, raw=b"rawfile")
    read = lambda source: source.reader(0, source.length)  # noqa: E731
    assert read(adapter.collect(bv, adapter.SOURCE_FILE)) == b"rawfile"
    assert read(adapter.collect(bv, adapter.SOURCE_VIEW)) == b"mapped"
    assert read(adapter.collect(bv, adapter.SOURCE_VIEW, selection=(0x1001, 3))) == b"app"
    assert read(adapter.collect(bv, "unknown")) == b"rawfile"


def test_scan_regions_works_per_piece_with_virtual_addresses(bn):
    rng = seeded(2)
    first = bytes(2048) + random_bytes(rng, 2048)
    second = random_bytes(rng, 4096)
    bv = bn.BinaryView(segments=[(0x10000, second), (0x1000, first)])
    bv.add_function(0x10100, "decrypt", 0x40)
    source = adapter.view_source(bv)
    scan, rows = adapter.scan_regions(bv, source, block=1024, threshold=7.5, limit=10)
    assert [(row.address, row.region.length) for row in rows] == [(0x1800, 0x800), (0x10000, 0x1000)]
    assert [row.code for row in rows] == [False, True]
    assert [row.section for row in rows] == ["segment 0x1000", "segment 0x10000"]
    assert scan.blocks == 8 and not scan.truncated
    capped, rows = adapter.scan_regions(bv, source, block=1024, threshold=7.5, limit=1)
    assert len(rows) == 1 and capped.truncated


def test_scan_regions_of_the_file_lists_unmapped_regions_by_file_offset(bn):
    payload = random_bytes(seeded(12), 8192)
    bv, raw = _pe_like(bn, overlay=payload)
    source = adapter.file_source(bv)
    chart = EntropyProfile(source.length)
    calls = []
    scan, rows = adapter.scan_regions(bv, source, block=1024, threshold=7.2, limit=10, profile=chart,
                                      progress=lambda done, total: calls.append((done, total)))
    by_section = {row.section: row for row in rows}
    data, overlay = by_section[".data"], by_section["not mapped (overlay: data after the last mapped byte)"]
    assert (data.address, data.region.length) == (0x402000, 0x1000)
    assert (overlay.address, overlay.offset, overlay.region.length) == (None, 0x2400, 8192)
    assert overlay.code is None
    assert any(column is not None for column in chart.columns())
    assert calls and calls[-1][0] <= calls[-1][1] == source.length
    with pytest.raises(Cancelled):
        adapter.scan_regions(bv, source, block=1024, threshold=7.2, limit=10, progress=lambda d, t: False)


def test_scan_regions_skips_zero_fill_and_tolerates_broken_function_lists(bn):
    bv, _ = _pe_like(bn)
    source = adapter.view_source(bv, include_unbacked=True)

    class NoFunctions:
        @property
        def functions(self):
            raise RuntimeError("analysis not ready")

        def get_functions_containing(self, address):
            raise RuntimeError("analysis not ready")

    scan, rows = adapter.scan_regions(NoFunctions(), source, block=1024, threshold=7.2, limit=10)
    assert [(row.address, row.code) for row in rows] == [(0x402000, None)]
    assert scan.blocks == 8  # .text and .data, not the zero-fill tail


def test_annotated_addresses_tolerates_bad_metadata(bn):
    bv = bn.BinaryView(b"x")
    assert adapter.annotated_addresses(bv) == []
    for value, expected in ((5, []), ("text", []), ({"a": 1}, []), ([3, 1, 2, 1], [1, 2, 3]),
                            ([1, "x", True, -4, None, 1 << 64, 7], [1, 7])):
        bv.metadata[adapter.ANNOTATION_KEY] = value
        assert adapter.annotated_addresses(bv) == expected

    class Exploding:
        def query_metadata(self, key):
            raise RuntimeError("database closed")

    assert adapter.annotated_addresses(Exploding()) == []


def _entries(*regions):
    return [(region, "likely compressed") for region in regions]


def test_annotate_and_clear_round_trip(bn):
    bv = bn.BinaryView(bytes(0x10000), 0x400000)
    bv.set_comment_at(0x401000, "user note")
    regions = [Region(0x401000, 0x1000, 7.9, 8.0), Region(0x405000, 0x800, 7.6, 7.7)]
    result = adapter.annotate_regions(bv, _entries(*regions))
    assert result == adapter.AnnotateResult(added=2, updated=0, removed=0, tagged=2)
    assert bv.transactions == 1
    line = annotations.region_comment(regions[0], "likely compressed")
    assert bv.get_comment_at(0x401000) == "user note\n" + line
    assert json.loads(bv.metadata[adapter.STATE_KEY]) == {
        "format": "byte-atlas-state", "version": 1, "annotated": [0x401000, 0x405000]}
    assert adapter.ANNOTATION_KEY not in bv.metadata
    assert [(tag.type.name, tag.data) for tag in bv.tags[0x401000]] == [(adapter.TAG_TYPE, line)]
    assert bv.tag_type_map[adapter.TAG_TYPE].icon == adapter.TAG_ICON
    # running it again changes no comment and keeps exactly one tag per address
    again = adapter.annotate_regions(bv, _entries(*regions))
    assert (again.added, again.updated, again.removed) == (0, 0, 0)
    assert all(len(tags) == 1 for tags in bv.tags.values())
    # newer results replace the old line instead of adding a second one
    updated = adapter.annotate_regions(bv, _entries(Region(0x401000, 0x1000, 7.95, 8.0), regions[1]))
    assert (updated.added, updated.updated, updated.removed) == (0, 1, 0)
    assert adapter.clear_annotations(bv) == 2
    assert bv.comments == {0x401000: "user note"} and bv.tags == {}
    assert adapter.ANNOTATION_KEY not in bv.metadata and adapter.STATE_KEY not in bv.metadata
    assert adapter.clear_annotations(bv) == 0


def test_annotate_removes_stale_annotations_from_earlier_runs(bn):
    bv = bn.BinaryView(bytes(0x10000), 0x400000)
    bv.set_comment_at(0x402000, "keep this")
    first = [Region(0x401000, 0x1000, 7.9, 8.0), Region(0x402000, 0x1000, 7.9, 8.0)]
    adapter.annotate_regions(bv, _entries(*first))
    # a later run (other threshold, patched data ...) finds a different set of regions
    second = adapter.annotate_regions(bv, _entries(Region(0x401000, 0x1000, 7.9, 8.0), Region(0x408000, 0x400, 7.5, 7.6)))
    assert (second.added, second.updated, second.removed) == (1, 0, 1)
    assert bv.get_comment_at(0x402000) == "keep this"
    assert 0x402000 not in bv.tags
    assert json.loads(bv.metadata[adapter.STATE_KEY])["annotated"] == [0x401000, 0x408000]
    # a run that finds nothing removes everything it added before
    empty = adapter.annotate_regions(bv, [])
    assert (empty.added, empty.removed) == (0, 2)
    assert bv.comments == {0x402000: "keep this"} and bv.tags == {}
    assert adapter.ANNOTATION_KEY not in bv.metadata and adapter.STATE_KEY not in bv.metadata
    assert bv.transactions == 3


def test_annotate_without_tags_and_with_failing_tag_api(bn, monkeypatch):
    bv = bn.BinaryView(bytes(0x100))
    result = adapter.annotate_regions(bv, _entries(Region(0x10, 0x40, 7.9, 8.0)), tags=False)
    assert result.tagged == 0 and bv.tags == {} and bv.comments
    monkeypatch.setattr(bv, "create_tag_type", lambda name, icon: (_ for _ in ()).throw(RuntimeError("no tags")))
    failed = adapter.annotate_regions(bv, _entries(Region(0x20, 0x40, 7.9, 8.0)))
    assert failed.tag_errors == 1 and failed.tagged == 0 and 0x20 in bv.comments
    monkeypatch.setattr(bv, "get_tag_type", lambda name: object())
    monkeypatch.setattr(bv, "add_tag", lambda *args: (_ for _ in ()).throw(RuntimeError("locked")))
    flaky = adapter.annotate_regions(bv, _entries(Region(0x30, 0x40, 7.9, 8.0)))
    assert flaky.tag_errors == 1
    assert any(level == "warn" and "could not tag" in text for level, text, _ in bn.LOG)


def test_foreign_tags_and_broken_tag_queries_are_left_alone(bn, monkeypatch):
    bv = bn.BinaryView(bytes(0x100))
    user = bv.create_tag_type(adapter.TAG_TYPE, "!")
    bv.add_tag(0x10, adapter.TAG_TYPE, "my own note")
    adapter.annotate_regions(bv, _entries(Region(0x10, 0x40, 7.9, 8.0)))
    assert [tag.data for tag in bv.tags[0x10]][0] == "my own note" and len(bv.tags[0x10]) == 2
    adapter.clear_annotations(bv)
    assert [tag.data for tag in bv.tags[0x10]] == ["my own note"] and user.icon == "!"

    class Weird:
        @property
        def type(self):
            raise RuntimeError("stale handle")

    bv.tags[0x10].append(Weird())
    adapter.annotate_regions(bv, _entries(Region(0x10, 0x40, 7.9, 8.0)))
    monkeypatch.setattr(bv, "get_tags_at", lambda addr, auto=None: (_ for _ in ()).throw(RuntimeError("x")))
    assert adapter.clear_annotations(bv) == 1


def test_tag_removal_failures_are_logged(bn, monkeypatch):
    bv = bn.BinaryView(bytes(0x100))
    adapter.annotate_regions(bv, _entries(Region(0x10, 0x40, 7.9, 8.0)))
    monkeypatch.setattr(bv, "remove_user_data_tag", lambda addr, tag: (_ for _ in ()).throw(RuntimeError("busy")))
    assert adapter.clear_annotations(bv) == 1  # the comment line still goes
    assert any(level == "warn" and "could not remove the tag" in text for level, text, _ in bn.LOG)


def test_annotate_with_nothing_to_do(bn):
    bv = bn.BinaryView(b"x")
    assert adapter.annotate_regions(bv, []) == adapter.AnnotateResult(0, 0, 0, 0)
    assert bv.transactions == 0 and not bv.metadata


def test_clear_skips_addresses_whose_comment_was_edited_away(bn):
    bv = bn.BinaryView(bytes(16))
    adapter.annotate_regions(bv, _entries(Region(4, 8, 7.8, 7.9)), tags=False)
    bv.set_comment_at(4, "rewritten by the user")
    assert adapter.clear_annotations(bv) == 0
    assert bv.comments == {4: "rewritten by the user"}
    assert adapter.ANNOTATION_KEY not in bv.metadata and adapter.STATE_KEY not in bv.metadata


def test_failed_annotation_is_rolled_back(bn, monkeypatch):
    bv = bn.BinaryView(bytes(0x100))
    bv.set_comment_at(0x10, "keep me")
    original = bv.set_comment_at
    calls = []

    def flaky(addr, comment):
        calls.append(addr)
        if len(calls) == 2:
            raise RuntimeError("core error")
        original(addr, comment)

    monkeypatch.setattr(bv, "set_comment_at", flaky)
    with pytest.raises(RuntimeError):
        adapter.annotate_regions(bv, _entries(Region(0x10, 0x10, 7.9, 8.0), Region(0x40, 0x10, 7.9, 8.0)))
    assert bv.comments == {0x10: "keep me"} and bv.tags == {}
    assert adapter.ANNOTATION_KEY not in bv.metadata and adapter.STATE_KEY not in bv.metadata


def test_notify_shows_a_message_box_on_the_main_thread(bn, monkeypatch):
    adapter.notify("Byte Atlas", "all good")
    adapter.notify("Byte Atlas", "it broke", error=True)
    assert bn.MESSAGES == [("Byte Atlas", "all good", bn.MessageBoxIcon.InformationIcon),
                           ("Byte Atlas", "it broke", bn.MessageBoxIcon.ErrorIcon)]
    assert len(bn.MAIN_THREAD) == 2
    assert ("info", "all good", "Byte Atlas") in bn.LOG and ("error", "it broke", "Byte Atlas") in bn.LOG
    monkeypatch.setattr(bn, "execute_on_main_thread", lambda func: (_ for _ in ()).throw(RuntimeError("no UI")))
    adapter.notify("Byte Atlas", "direct")
    assert bn.MESSAGES[-1][1] == "direct"
    monkeypatch.setattr(bn, "show_message_box", lambda *args: (_ for _ in ()).throw(RuntimeError("headless")))
    adapter.notify("Byte Atlas", "lost")
    assert any(level == "warn" and "could not show a message box" in text for level, text, _ in bn.LOG)


def test_navigate(bn):
    bv = bn.BinaryView(b"x" * 16, 0x1000)
    bv.file.view = "Linear:Raw"
    assert adapter.navigate(bv, 0x1004) is False  # headless: nothing to move
    bv.file.navigate_result = True
    assert adapter.navigate(bv, 0x1008) is True
    assert bv.file.navigations == [("Linear:Raw", 0x1004), ("Linear:Raw", 0x1008)]
    assert adapter.navigate(_Broken(), 0) is False


def test_reports_are_forwarded(bn):
    bv = bn.BinaryView(b"x")
    adapter.show_html(bv, "T", "<p>x</p>", "x")
    adapter.show_markdown(bv, "M", "# x", "x")
    assert bv.reports == [("html", "T", "<p>x</p>", "x"), ("markdown", "M", "# x", "x")]


def test_logging_uses_the_plugin_logger(bn):
    adapter.log_info("i")
    adapter.log_warn("w")
    adapter.log_error("e")
    assert bn.LOG == [("info", "i", "Byte Atlas"), ("warn", "w", "Byte Atlas"), ("error", "e", "Byte Atlas")]


def test_too_many_sections_fall_back_to_segments(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SPANS", 3)
    sections = [bn.Section(f"s{i}", 0x1000 + 16 * i, 16) for i in range(8)]
    bv = bn.BinaryView(b"y" * 128, 0x1000, sections=sections, raw=b"y" * 128)
    assert [s.name for s in adapter.view_source(bv).source_map.spans] == ["segment 0x1000"]
    assert [s.name for s in adapter.file_source(bv).source_map.spans] == ["segment 0x1000"]
    broken = bn.BinaryView(b"y" * 16, 0x1000)

    class BadSection:
        @property
        def start(self):
            raise RuntimeError("gone")

    broken._sections = {"bad": BadSection(), "ok": bn.Section("", 0x1000, 8)}
    assert [s.name for s in adapter.view_source(broken).source_map.spans] == ["section 0x1000", "segment 0x1000"]
    broken._sections = None  # .values() fails
    assert [s.name for s in adapter.view_source(broken).source_map.spans] == ["segment 0x1000"]


# -- versioned per-view state ----------------------------------------------------------------


def test_annotations_from_the_legacy_key_are_cleared_and_replaced(bn):
    bv = bn.BinaryView(bytes(0x10000), 0x400000)
    old = Region(0x401000, 0x1000, 7.9, 8.0)
    line = annotations.region_comment(old, "likely compressed")
    bv.set_comment_at(0x401000, "user note\n" + line)
    bv.metadata[adapter.ANNOTATION_KEY] = [0x401000]  # what Byte Atlas 1.0.0 stored
    assert adapter.annotated_addresses(bv) == [0x401000] and adapter.has_annotations(bv)
    result = adapter.annotate_regions(bv, _entries(Region(0x403000, 0x800, 7.6, 7.7)))
    assert (result.added, result.removed) == (1, 1)
    assert bv.get_comment_at(0x401000) == "user note"
    assert adapter.ANNOTATION_KEY not in bv.metadata
    assert json.loads(bv.metadata[adapter.STATE_KEY])["annotated"] == [0x403000]
    legacy = bn.BinaryView(bytes(0x100))
    adapter.annotate_regions(legacy, _entries(Region(0x10, 0x40, 7.9, 8.0)), tags=False)
    del legacy.metadata[adapter.STATE_KEY]  # as if 1.0.0 had annotated it
    legacy.metadata[adapter.ANNOTATION_KEY] = [0x10]
    assert adapter.clear_annotations(legacy) == 1
    assert legacy.comments == {} and not legacy.metadata and not adapter.has_annotations(legacy)


def test_state_round_trips_with_version_1(bn):
    bv = bn.BinaryView(bytes(0x100))
    adapter.annotate_regions(bv, _entries(Region(0x40, 8, 7.9, 8.0), Region(0x10, 8, 7.9, 8.0)), tags=False)
    raw = bv.metadata[adapter.STATE_KEY]
    assert isinstance(raw, str)
    assert json.loads(raw) == {"format": adapter.STATE_FORMAT, "version": adapter.STATE_VERSION,
                               "annotated": [0x10, 0x40]}
    assert adapter.STATE_VERSION == 1 and adapter.annotated_addresses(bv) == [0x10, 0x40]
    assert set(bv.metadata) == {adapter.STATE_KEY}


@pytest.mark.parametrize("raw", [
    "{not json",
    json.dumps({"format": "something-else", "version": 1, "annotated": [16]}),
    json.dumps({"format": "byte-atlas-state", "version": 1, "annotated": ["16", None, True, -1]}),
    json.dumps({"format": "byte-atlas-state", "version": 1, "annotated": {"16": 1}}),
    json.dumps({"format": "byte-atlas-state", "version": "1", "annotated": [16]}),
    json.dumps({"format": "byte-atlas-state", "version": 0, "annotated": [16]}),
    json.dumps(["byte-atlas-state", 1, [16]]),
    "[" * 100000,
    16,
    [16],
])
def test_corrupt_state_is_treated_as_empty(bn, raw):
    bv = bn.BinaryView(bytes(0x100))
    bv.metadata[adapter.STATE_KEY] = raw
    bv.metadata[adapter.ANNOTATION_KEY] = [0x20]  # a present state wins over the legacy list
    assert adapter.annotated_addresses(bv) == []


def test_state_from_a_newer_version_is_ignored_with_a_warning(bn):
    bv = bn.BinaryView(bytes(0x100))
    bv.metadata[adapter.STATE_KEY] = json.dumps({"format": "byte-atlas-state", "version": 2, "annotated": [16]})
    assert adapter.annotated_addresses(bv) == []
    assert any(level == "warn" and "format version 2" in text for level, text, _ in bn.LOG)


def test_state_from_a_newer_version_is_never_overwritten(bn):
    bv = bn.BinaryView(bytes(0x100))
    newer = json.dumps({"format": "byte-atlas-state", "version": 2, "annotated": [16], "extra": {"kept": True}})
    bv.metadata[adapter.STATE_KEY] = newer
    bv.set_comment_at(0x10, "Byte Atlas: high-entropy region [0x10, 0x20) written by a newer version")
    for change in (lambda: adapter.annotate_regions(bv, _entries(Region(0x40, 8, 7.9, 8.0)), tags=False),
                   lambda: adapter.clear_annotations(bv)):
        with pytest.raises(InputError, match="newer version of Byte Atlas; nothing was changed"):
            change()
        assert bv.metadata == {adapter.STATE_KEY: newer}
        assert bv.comments == {0x10: "Byte Atlas: high-entropy region [0x10, 0x20) written by a newer version"}
    assert adapter.has_annotations(bv) is True


def test_has_annotations_is_a_cheap_presence_check(bn):
    bv = bn.BinaryView(bytes(0x100))
    assert adapter.has_annotations(bv) is False
    bv.metadata[adapter.ANNOTATION_KEY] = []
    assert adapter.has_annotations(bv) is False
    bv.metadata[adapter.ANNOTATION_KEY] = [5]
    assert adapter.has_annotations(bv) is True
    del bv.metadata[adapter.ANNOTATION_KEY]
    bv.metadata[adapter.STATE_KEY] = json.dumps({"format": "byte-atlas-state", "version": 1, "annotated": [5]})
    assert adapter.has_annotations(bv) is True

    class Exploding:
        def query_metadata(self, key):
            raise RuntimeError("database closed")

    assert adapter.has_annotations(Exploding()) is False


def test_clearing_polls_progress_and_cancelling_reverts_everything(bn):
    bv = bn.BinaryView(bytes(0x1000))
    bv.set_comment_at(0x100, "user note")
    adapter.annotate_regions(bv, _entries(*(Region(0x100 * i, 0x40, 7.9, 8.0) for i in range(1, 5))))
    comments, tags, metadata = dict(bv.comments), {k: list(v) for k, v in bv.tags.items()}, dict(bv.metadata)
    calls = []

    def stop_after_the_first(done, total):
        calls.append((done, total))
        return False

    with pytest.raises(Cancelled):
        adapter.clear_annotations(bv, progress=stop_after_the_first)
    assert calls == [(1, 4)]
    assert bv.comments == comments and bv.metadata == metadata
    assert {k: [t.data for t in v] for k, v in bv.tags.items()} == {k: [t.data for t in v] for k, v in tags.items()}
    seen = []
    assert adapter.clear_annotations(bv, progress=lambda done, total: seen.append((done, total))) == 4
    assert seen == [(1, 4), (2, 4), (3, 4), (4, 4)] and bv.comments == {0x100: "user note"}


# -- region limits across spans ----------------------------------------------------------------


def test_later_spans_are_scanned_only_for_the_regions_still_missing(bn, monkeypatch):
    rng = seeded(13)
    one = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(3))  # 3 regions per segment
    bv = bn.BinaryView(segments=[(0x1000, one), (0x10000, one), (0x20000, one)])
    source = adapter.view_source(bv)
    calls = []
    original = adapter.scan_source

    def spy(reader, length, **kwargs):
        calls.append((kwargs["offset"], kwargs["limit"], kwargs["refine"]))
        return original(reader, length, **kwargs)

    monkeypatch.setattr(adapter, "scan_source", spy)
    scan, rows = adapter.scan_regions(bv, source, block=1024, threshold=7.2, limit=4)
    assert calls == [(0, 4, True), (len(one), 1, True), (2 * len(one), 1, False)]
    assert len(rows) == 4 and scan.truncated
    # the result is what scanning every span with the full limit gives
    full = regions.combine_scans([original(source.reader, span.length, offset=span.offset, base=span.offset,
                                           block=1024, threshold=7.2, limit=4, relative=True, refine=True)
                                  for span in source.source_map.spans], 4)
    assert scan == full
    calls.clear()
    exact, rows = adapter.scan_regions(bv, source, block=1024, threshold=7.2, limit=9)
    assert [limit for _, limit, _ in calls] == [9, 6, 3] and len(rows) == 9 and not exact.truncated
    with pytest.raises(InputError):
        adapter.scan_regions(bv, source, block=1024, threshold=7.2, limit=0)


# -- very large views ----------------------------------------------------------------------------


def test_twenty_thousand_contiguous_segments_still_make_one_exact_map(bn):
    count = 20000
    chunks = [bytes((i & 0xFF, i >> 8)) * 8 for i in range(count)]
    raw = b"".join(chunks)
    bv = bn.BinaryView(segments=[(0x100000 + 16 * i, chunk, 16 * i) for i, chunk in enumerate(chunks)], raw=raw)
    for source in (adapter.view_source(bv), adapter.file_source(bv)):
        spans = source.source_map.spans
        assert len(spans) <= adapter.MAX_SPANS and source.length == len(raw)
        assert spans[0].name == f"segment 0x100000 (+{count - 1} more)"
        for i in range(0, count, 997):
            assert source.source_map.offset_of(0x100000 + 16 * i) == 16 * i
            assert source.source_map.address_of(16 * i + 3) == 0x100000 + 16 * i + 3
            assert source.reader(16 * i, 16) == chunks[i]


def test_views_that_do_not_fit_even_after_merging_are_refused_clearly(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SPANS", 2)
    bv = bn.BinaryView(segments=[(0x1000, b"a" * 16), (0x2000, b"b" * 16), (0x3000, b"c" * 16)])
    with pytest.raises(InputError, match="3 segments"):
        adapter.view_source(bv)
    contiguous = bn.BinaryView(segments=[(0x1000, b"a" * 16), (0x1010, b"b" * 16), (0x1020, b"c" * 16)])
    assert [s.name for s in adapter.view_source(contiguous).source_map.spans] == ["segment 0x1000 (+2 more)"]


def test_selection_with_too_many_sections_falls_back_to_segments(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SPANS", 3)
    sections = [bn.Section(f"s{i}", 0x1000 + 16 * i, 16) for i in range(8)]
    bv = bn.BinaryView(b"y" * 128, 0x1000, sections=sections)
    source = adapter.selection_source(bv, 0x1000, 128)
    assert [s.name for s in source.source_map.spans] == ["segment 0x1000"] and source.length == 128


def test_sections_and_segments_past_the_limits_are_noted(bn, monkeypatch):
    monkeypatch.setattr(adapter, "MAX_SECTIONS", 4)
    sections = [bn.Section(f"s{i}", 0x1000 + 16 * i, 16) for i in range(6)]
    bv = bn.BinaryView(b"y" * 128, 0x1000, sections=sections, raw=b"y" * 128)
    for source in (adapter.view_source(bv), adapter.file_source(bv), adapter.selection_source(bv, 0x1000, 64)):
        assert "The view has 6 sections; only the first 4 name the pieces of the map." in source.notes
    monkeypatch.setattr(adapter, "MAX_SEGMENTS", 2)
    many = bn.BinaryView(segments=[(0x1000 * (i + 1), b"z" * 16) for i in range(3)], raw=b"z" * 48)
    view = adapter.view_source(many)
    assert "The view has 3 segments; only the first 2 are used." in view.notes and view.length == 32
    note = "The view has 6 sections; only the first 4 name the pieces of the map."
    assert adapter.view_source(bv).notes.count(note) == 1


# -- the Raw view behind a fresh wrapper, fragmented file layouts ----------------------------


def _raw_view_class(bn, equal_wrappers):
    class RawWrapper(bn.BinaryView):
        """A Raw view as the real API shows it: no segments, and ``file.raw`` a new wrapper on every access."""

        @property
        def segments(self):
            return []

        def __eq__(self, other):  # the real BinaryView compares handles
            return equal_wrappers and isinstance(other, RawWrapper) and other._memory is self._memory

        __hash__ = object.__hash__

    return RawWrapper


def test_file_source_of_a_raw_view_reached_through_a_new_wrapper_maps_every_byte(bn):
    import copy

    data = random_bytes(seeded(142), 0x3000)
    for equal_wrappers, view_type in ((True, "Mapped"), (False, "Raw")):
        raw = _raw_view_class(bn, equal_wrappers)(data, 0, view_type=view_type)
        raw._file._raw = copy.copy(raw)
        assert raw.file.raw is not raw
        assert adapter.is_raw_of(raw.file.raw, raw)
        source = adapter.file_source(raw)
        assert _spans(source) == [(0, 0x3000, 0, 0, "file", False)]
        assert adapter.unmapped_file_bytes(raw) == 0
        assert source.reader(0x100, 16) == data[0x100:0x110]
    other = bn.BinaryView(data, 0x400000)
    assert not adapter.is_raw_of(object(), other)
    assert not adapter.is_raw_of(_Broken(), _Broken())


def _fragmented(bn, count=9000):
    """Segments contiguous in memory whose file bytes are separated by one-byte gaps (2 * count file pieces)."""
    return bn.BinaryView(segments=[(0x400000 + index, b"\x90", 2 * index) for index in range(count)],
                         raw=bytes(2 * count))


def test_unmapped_file_bytes_does_not_need_a_file_source_map(bn):
    bv = _fragmented(bn)
    with pytest.raises(InputError):
        adapter.file_source(bv)  # too many separate pieces for a map
    assert adapter.unmapped_file_bytes(bv) == 9000
    pe, raw = _pe_like(bn)
    expected = sum(span.length for span in adapter.file_source(pe).source_map.spans if span.address is None)
    assert adapter.unmapped_file_bytes(pe) == expected == len(raw) - 0x1000 - 0x1000
    overlapping = bn.BinaryView(segments=[(0x1000, bytes(0x100), 0), (0x2000, bytes(0x100), 0x80),
                                          (0x3000, bytes(0x10), 0x20)], raw=bytes(0x400))
    assert adapter.unmapped_file_bytes(overlapping) == 0x400 - 0x180
    assert adapter.unmapped_file_bytes(bn.BinaryView(segments=[(0x1000, b"x", 0)], raw=b"")) == 0
    assert adapter.unmapped_file_bytes(_Broken()) == 0


# -- annotations restored by Edit > Undo (comments and tags come back, metadata does not) ------


def _view_marks(bv):
    return ({address: text for address, text in bv.comments.items() if annotations.MARKER in text},
            {address: [tag.data for tag in found] for address, found in bv.tags.items() if found})


def _undo(bv, saved):
    """What Binary Ninja's undo restores: comments and tags, not metadata."""
    comments, tags = saved
    bv.comments = dict(comments)
    bv.tags = {address: list(found) for address, found in tags.items()}


def _save(bv):
    return dict(bv.comments), {address: list(found) for address, found in bv.tags.items()}


def test_clear_finds_annotations_that_undo_restored_without_the_state(bn):
    bv = bn.BinaryView(bytes(0x1000))
    bv.set_comment_at(0x100, "user note")
    adapter.annotate_regions(bv, _entries(Region(0x100, 0x40, 7.9, 8.0), Region(0x200, 0x40, 7.9, 8.0)))
    annotated = _save(bv)
    assert adapter.clear_annotations(bv) == 2 and adapter.has_annotations(bv) is False
    _undo(bv, annotated)  # Edit > Undo of Clear Annotations
    assert adapter.STATE_KEY not in bv.metadata
    assert adapter.has_annotations(bv) is True  # the restored tags enable Clear Annotations again
    assert adapter.clear_annotations(bv) == 2
    assert _view_marks(bv) == ({}, {}) and bv.comments == {0x100: "user note"}
    assert adapter.has_annotations(bv) is False


def test_annotate_replaces_annotations_that_undo_restored_without_the_state(bn):
    bv = bn.BinaryView(bytes(0x1000))
    adapter.annotate_regions(bv, _entries(Region(0x100, 0x40, 7.9, 8.0)))
    first = _save(bv)
    adapter.annotate_regions(bv, _entries(Region(0x300, 0x40, 7.9, 8.0)))
    _undo(bv, first)  # the view shows run 1 again while the state still lists run 2
    result = adapter.annotate_regions(bv, _entries(Region(0x500, 0x40, 7.9, 8.0)))
    assert result.removed == 1
    comments, tags = _view_marks(bv)
    assert sorted(comments) == sorted(tags) == [0x500]
    assert adapter.clear_annotations(bv) == 1 and _view_marks(bv) == ({}, {})


def test_comment_only_annotations_restored_by_undo_are_cleared(bn):
    bv = bn.BinaryView(bytes(0x1000))
    adapter.annotate_regions(bv, _entries(Region(0x100, 0x40, 7.9, 8.0)), tags=False)
    annotated = _save(bv)
    assert adapter.clear_annotations(bv) == 1
    _undo(bv, annotated)
    bv.set_comment_at(0x200, "Byte Atlas: high-entropy region, quoted in a user note\nkept")
    assert adapter.clear_annotations(bv) == 2
    assert bv.comments == {0x200: "kept"}


def test_view_scan_ignores_foreign_tags_and_unreadable_views(bn):
    bv = bn.BinaryView(bytes(0x1000))
    tag_type = bv.create_tag_type(adapter.TAG_TYPE, adapter.TAG_ICON)
    bv.add_tag(0x40, adapter.TAG_TYPE, "a note of the user's own")
    assert adapter.has_annotations(bv) is False and adapter._addresses_in_view(bv) == set()
    bv.add_tag(0x80, adapter.TAG_TYPE, annotations.MARKER + " [0x80, 0x100)")
    assert adapter._tagged_addresses(bv, tag_type) == {0x80} and adapter.has_annotations(bv) is True

    class Odd(bn.BinaryView):
        def tags_for_data_by_type(self, tag_type):
            return [(0x10,), (0x20, object())]

        @property
        def address_comments(self):
            raise RuntimeError("closed")

    odd = Odd(bytes(0x100))
    odd.create_tag_type(adapter.TAG_TYPE, adapter.TAG_ICON)
    assert adapter._addresses_in_view(odd) == set()

    class Failing(bn.BinaryView):
        def tags_for_data_by_type(self, tag_type):
            raise RuntimeError("closed")

        def get_tag_type(self, name):
            raise RuntimeError("closed")

    assert adapter._tagged_addresses(Failing(b"x"), tag_type) == set()
    assert adapter._our_tag_type(Failing(b"x")) is None
    weird = bn.BinaryView(bytes(0x100))
    weird.comments[-5] = annotations.MARKER
    weird.comments[True] = annotations.MARKER
    assert adapter._addresses_in_view(weird) == set()


# -- Annotate's writes poll for cancellation; the 1.0.0 list is read once for menu checks -------


def test_annotating_polls_progress_and_cancelling_reverts_everything(bn):
    bv = bn.BinaryView(bytes(0x1000))
    bv.set_comment_at(0x100, "user note")
    adapter.annotate_regions(bv, _entries(Region(0x100, 0x40, 7.9, 8.0), Region(0x200, 0x40, 7.9, 8.0)))
    before = (dict(bv.comments), json.loads(json.dumps(bv.metadata)), _view_marks(bv))
    calls = []

    def stop_after_three(done, total):
        calls.append((done, total))
        return len(calls) < 3

    entries = _entries(*(Region(0x100 * index, 0x40, 7.9, 8.0) for index in range(3, 9)))
    with pytest.raises(Cancelled):
        adapter.annotate_regions(bv, entries, progress=stop_after_three)
    assert calls == [(1, 8), (2, 8), (3, 8)]  # two stale addresses, then six new ones
    assert (dict(bv.comments), json.loads(json.dumps(bv.metadata)), _view_marks(bv)) == before
    seen = []
    adapter.annotate_regions(bv, entries, progress=lambda done, total: seen.append((done, total)) or True)
    assert seen[-1] == (8, 8) and len(seen) == 8


def test_has_annotations_reads_the_legacy_list_once(bn):
    reads = []

    class Counting(bn.BinaryView):
        def query_metadata(self, key):
            reads.append(key)
            return super().query_metadata(key)

    bv = Counting(bytes(0x1000))
    bv.metadata[adapter.ANNOTATION_KEY] = list(range(0x100, 0x200))
    for _ in range(5):
        assert adapter.has_annotations(bv) is True
    assert reads.count(adapter.ANNOTATION_KEY) == 1
    assert adapter.clear_annotations(bv) == 0  # nothing to strip, but the list is dropped and forgotten
    assert adapter.ANNOTATION_KEY not in bv.metadata and adapter.has_annotations(bv) is False
    bv.metadata[adapter.ANNOTATION_KEY] = [0x100]
    assert adapter.has_annotations(bv) is True
    assert adapter.annotate_regions(bv, []) == adapter.AnnotateResult(0, 0, 0, 0)
    assert adapter.ANNOTATION_KEY not in bv.metadata and adapter.has_annotations(bv) is False
    for index in range(adapter._MAX_LEGACY_CACHED + 5):
        view = bn.BinaryView(b"x")
        view.metadata[adapter.ANNOTATION_KEY] = [index]
        assert adapter.has_annotations(view) is True
    assert len(adapter._LEGACY) == adapter._MAX_LEGACY_CACHED
    unnamed = _Broken()
    assert adapter._cache_key(unnamed) is None and adapter.has_annotations(unnamed) is False


def test_has_annotations_stops_early_and_remembers_a_view_with_annotations(bn):
    state_reads, data_reads = [], []

    class CountingTag:
        def __init__(self, tag):
            self._tag = tag

        @property
        def data(self):
            data_reads.append(1)
            return self._tag.data

    class Counting(bn.BinaryView):
        def query_metadata(self, key):
            state_reads.append(key)
            return super().query_metadata(key)

        def tags_for_data_by_type(self, tag_type):
            return [(address, CountingTag(tag)) for address, tag in super().tags_for_data_by_type(tag_type)]

    bv = Counting(bytes(0x10000))
    adapter.annotate_regions(bv, _entries(*(Region(0x100 * index, 0x40, 7.9, 8.0) for index in range(1, 200))))
    state_reads.clear()
    for _ in range(5):  # every menu the UI builds asks again
        assert adapter.has_annotations(bv) is True
    assert state_reads.count(adapter.STATE_KEY) == 1
    # undo of Clear Annotations: the tags are back, the state is not
    saved = _save(bv)
    assert adapter.clear_annotations(bv) == 199 and adapter.has_annotations(bv) is False
    _undo(bv, saved)
    state_reads.clear()
    data_reads.clear()
    for _ in range(5):
        assert adapter.has_annotations(bv) is True
    assert len(data_reads) == 1  # the first Byte Atlas tag answers; the other 198 are never read
    assert state_reads.count(adapter.STATE_KEY) == 1
    # Annotate and Clear Annotations forget the answer; an absent answer is not remembered
    assert adapter.clear_annotations(bv) == 199 and adapter.has_annotations(bv) is False
    data_reads.clear()
    assert adapter.has_annotations(bv) is False and data_reads == []
    for index in range(adapter._MAX_LEGACY_CACHED + 5):
        view = bn.BinaryView(b"x")
        view.metadata[adapter.STATE_KEY] = "x"
        assert adapter.has_annotations(view) is True
    assert len(adapter._PRESENT) == adapter._MAX_LEGACY_CACHED
    foreign = bn.BinaryView(bytes(0x100))
    foreign.create_tag_type(adapter.TAG_TYPE, adapter.TAG_ICON)
    foreign.add_tag(0x10, adapter.TAG_TYPE, "a note of the user's own")
    assert adapter._any_tagged(foreign, foreign.get_tag_type(adapter.TAG_TYPE)) is False

    class Odd(bn.BinaryView):
        def tags_for_data_by_type(self, tag_type):
            return [(0x10,), (0x20, object())]

    assert adapter._any_tagged(Odd(b"x"), None) is False
    assert adapter._any_tagged(_Broken(), None) is False
