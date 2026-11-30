from __future__ import annotations

import pytest
from _support import random_bytes, seeded

from byte_atlas import bn_adapter as adapter
from byte_atlas.core import annotations
from byte_atlas.core.errors import Cancelled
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
    assert any("2,048 bytes of zero-fill memory" in note and "byteatlas.includeUnbacked" in note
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
    assert bv.metadata[adapter.ANNOTATION_KEY] == [0x401000, 0x405000]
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
    assert adapter.ANNOTATION_KEY not in bv.metadata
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
    assert bv.metadata[adapter.ANNOTATION_KEY] == [0x401000, 0x408000]
    # a run that finds nothing removes everything it added before
    empty = adapter.annotate_regions(bv, [])
    assert (empty.added, empty.removed) == (0, 2)
    assert bv.comments == {0x402000: "keep this"} and bv.tags == {}
    assert adapter.ANNOTATION_KEY not in bv.metadata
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
    assert adapter.ANNOTATION_KEY not in bv.metadata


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
    assert adapter.ANNOTATION_KEY not in bv.metadata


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
