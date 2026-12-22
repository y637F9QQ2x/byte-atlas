from __future__ import annotations

import lzma
import math
import random
import zlib

import pytest
from _support import random_bytes, seeded

from byte_atlas.core import entropy, profile, regions
from byte_atlas.core.errors import Cancelled, InputError
from byte_atlas.core.regions import Region, RegionScan


def test_single_random_run_between_zeros():
    data = bytes(10000) + random_bytes(seeded(1), 20000) + bytes(10000)
    scan = regions.find_regions(data, base=0x1000, block=1024)
    assert scan.blocks == 40 and not scan.truncated
    (region,) = scan.regions
    # block 10 is the first block made only of random bytes, block 29 the first one past them
    assert (region.start, region.end, region.length) == (0x1000 + 10 * 1024, 0x1000 + 29 * 1024, 19 * 1024)
    assert 7.5 <= region.mean_entropy <= region.peak_entropy <= 8.0


def test_compressed_data_is_found_and_plain_text_is_not():
    rng = seeded(8)
    words = ("the of and to in is that it for as with was on be by this are or from at an which have not but "
             "they his all one their has more will can about been would other there time into some what only").split()
    text = " ".join(rng.choice(words) for _ in range(60000)).encode("ascii")
    assert max(entropy.block_entropy(text, 1024)) < 5.0
    assert regions.find_regions(text).regions == ()
    for packed in (zlib.compress(text, 9), zlib.compress(text, 1), lzma.compress(text)):
        full_blocks = entropy.block_entropy(packed, 1024)[: len(packed) // 1024]
        assert sum(full_blocks) / len(full_blocks) > regions.DEFAULT_THRESHOLD
        lead = text[:16384]
        scan = regions.find_regions(lead + packed + lead)
        inside = sum(min(r.end, len(lead) + len(packed)) - max(r.start, len(lead)) for r in scan.regions)
        assert all(len(lead) <= r.start and r.end <= len(lead) + len(packed) + 1024 for r in scan.regions)
        assert inside >= 0.9 * len(packed)


def test_block_aligned_region_and_exact_entropy():
    data = bytes(4096) + bytes(range(256)) * 32 + bytes(4096)
    (region,) = regions.find_regions(data, block=1024, threshold=8.0).regions
    assert (region.start, region.length, region.mean_entropy, region.peak_entropy) == (4096, 8192, 8.0, 8.0)
    assert region.end == 12288


def test_threshold_is_inclusive():
    data = bytes(range(256)) * 8
    assert regions.find_regions(data, block=256, threshold=8.0).regions == (Region(0, 2048, 8.0, 8.0),)
    data = bytes(range(16)) * 64  # every block holds exactly 4 bits per byte
    assert len(regions.find_regions(data, block=256, threshold=4.0).regions) == 1
    assert regions.find_regions(data, block=256, threshold=4.0000001).regions == ()


def test_separate_regions_are_reported_in_order():
    rng = seeded(2)
    data = random_bytes(rng, 2048) + bytes(4096) + random_bytes(rng, 3072) + bytes(100)
    scan = regions.find_regions(data, block=1024, base=0x400000)
    assert [(r.start - 0x400000, r.length) for r in scan.regions] == [(0, 2048), (6144, 3072)]


def test_short_partial_tail_block_cannot_reach_the_threshold():
    data = random_bytes(seeded(3), 2048 + 100)
    (region,) = regions.find_regions(data, block=1024).regions
    assert region.length == 2048


def test_qualifying_partial_tail_extends_the_region():
    data = bytes(1024) + bytes(range(256)) * 4 + bytes(range(256))
    (region,) = regions.find_regions(data, block=1024, threshold=8.0).regions
    assert (region.start, region.end) == (1024, len(data))
    assert region.mean_entropy == 8.0


def test_minimum_length():
    data = bytes(2048) + random_bytes(seeded(4), 1024) + bytes(2048)
    assert len(regions.find_regions(data, block=1024).regions) == 1
    assert regions.find_regions(data, block=1024, min_length=2048).regions == ()
    assert len(regions.find_regions(data, block=1024, min_length=1).regions) == 1


def test_limit_and_truncation():
    rng = seeded(5)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(6))
    scan = regions.find_regions(data, block=1024, limit=3)
    assert len(scan.regions) == 3 and scan.truncated
    exact = regions.find_regions(data, block=1024, limit=6)
    assert len(exact.regions) == 6 and not exact.truncated
    tail = random_bytes(rng, 1024) + bytes(1024) + random_bytes(rng, 1024)
    capped = regions.find_regions(tail, block=1024, limit=1)
    assert len(capped.regions) == 1 and capped.truncated


def test_truncated_scans_count_the_regions_left_out():
    rng = seeded(5)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(6))
    for limit in range(1, 8):
        scan = regions.find_regions(data, block=1024, limit=limit)
        assert len(scan.regions) + scan.dropped == 6  # every qualifying region is either listed or counted
        assert scan.truncated == (scan.dropped > 0)
    a = RegionScan((Region(0x1000, 10, 8.0, 8.0),), 4, True, 5)
    b = RegionScan((Region(0x2000, 10, 8.0, 8.0), Region(0x3000, 10, 8.0, 8.0)), 3, False)
    combined = regions.combine_scans([a, b], limit=2)
    assert len(combined.regions) == 2 and combined.truncated and combined.dropped == 5 + 1
    assert regions.combine_scans([a, b], limit=10).dropped == 5


def test_empty_and_low_entropy_input():
    assert regions.find_regions(b"") == RegionScan((), 0, False)
    assert regions.find_regions(b"A" * 5000).regions == ()
    everything = regions.find_regions(b"A" * 5000, threshold=0.0)
    assert everything.regions == (Region(0, 5000, 0.0, 0.0),)


def test_base_address_and_address_space_limit():
    data = random_bytes(seeded(6), 2048)
    top = regions.MAX_ADDRESS + 1 - 2048
    assert regions.find_regions(data, base=top).regions[0].end == regions.MAX_ADDRESS + 1
    with pytest.raises(InputError):
        regions.find_regions(data, base=top + 1)


@pytest.mark.parametrize("kwargs", [
    {"threshold": -0.1}, {"threshold": 8.1}, {"threshold": math.nan}, {"threshold": "7"}, {"threshold": True},
    {"block": 0}, {"block": entropy.MAX_WINDOW + 1}, {"block": 1.5},
    {"min_length": 0}, {"min_length": "1"},
    {"limit": 0}, {"limit": regions.MAX_LIMIT + 1},
    {"base": -1}, {"base": 1.0},
    {"progress": 1},
])
def test_bad_arguments_are_rejected(kwargs):
    with pytest.raises(InputError):
        regions.find_regions(b"abc", **kwargs)


def test_non_bytes_are_rejected():
    with pytest.raises(InputError):
        regions.find_regions("abc")


def test_progress_and_cancellation():
    data = random_bytes(seeded(7), 1 << 20)
    calls = []
    regions.find_regions(data, block=1024, progress=lambda done, total: calls.append((done, total)))
    assert calls[-1] == (1 << 20, 1 << 20)  # bytes scanned of bytes to scan
    with pytest.raises(Cancelled):
        regions.find_regions(data, block=1024, progress=lambda done, total: False)


def test_combine_scans():
    a = RegionScan((Region(0x5000, 10, 8.0, 8.0), Region(0x9000, 10, 7.6, 7.7)), 4, False)
    b = RegionScan((Region(0x1000, 10, 7.9, 8.0),), 3, False)
    combined = regions.combine_scans([a, b], limit=10)
    assert [r.start for r in combined.regions] == [0x1000, 0x5000, 0x9000]
    assert combined.blocks == 7 and not combined.truncated
    capped = regions.combine_scans([a, b], limit=2)
    assert [r.start for r in capped.regions] == [0x1000, 0x5000] and capped.truncated
    flagged = regions.combine_scans([RegionScan((), 1, True)], limit=5)
    assert flagged.truncated and flagged.regions == ()
    assert regions.combine_scans([]) == RegionScan((), 0, False)
    with pytest.raises(InputError):
        regions.combine_scans([a], limit=0)


def test_fuzz_regions_are_maximal_runs_of_qualifying_blocks():
    rng = random.Random(42)
    for _ in range(2000):
        block = rng.choice((16, 32, 64, 100))
        pieces = []
        for _ in range(rng.randint(0, 12)):
            size = rng.randint(1, 3 * block)
            pieces.append(random_bytes(rng, size) if rng.random() < 0.5 else bytes(rng.randrange(3) for _ in range(size)))
        data = b"".join(pieces)
        threshold = rng.uniform(2.0, 6.5)
        base = rng.randrange(1 << 40)
        min_length = rng.choice((None, 1, block, 2 * block))
        scan = regions.find_regions(data, base=base, block=block, threshold=threshold, min_length=min_length)
        values = entropy.block_entropy(data, block)
        assert scan.blocks == len(values)
        qualifying = [value >= threshold for value in values]
        previous_end = base
        for region in scan.regions:
            assert region.start >= previous_end
            assert region.length >= (block if min_length is None else min_length)
            first = (region.start - base) // block
            last = -(-(region.end - base) // block)
            assert (region.start - base) % block == 0
            assert region.end - base == len(data) or (region.end - base) % block == 0
            assert all(qualifying[first:last])
            assert first == 0 or not qualifying[first - 1]
            assert last == len(values) or not qualifying[last]
            assert threshold - 1e-9 <= region.mean_entropy <= region.peak_entropy + 1e-9
            previous_end = region.end


# -- relative scoring, refinement, merging and streaming ------------------------------------


def test_relative_threshold_does_not_depend_on_the_block_size():
    data = bytes(8192) + random_bytes(seeded(20), 32768) + bytes(8192)
    for block in (64, 256, 1024, 4096):
        raw = regions.find_regions(data, block=block, threshold=7.2)
        relative = regions.find_regions(data, block=block, threshold=7.2, relative=True)
        assert len(relative.regions) == 1, block
        (region,) = relative.regions
        assert abs(region.start - 8192) <= block and abs(region.end - 40960) <= block
        if block == 64:
            assert raw.regions == ()  # random data measures under 6 bits/byte in 64-byte blocks
        if block == 256:
            assert len(raw.regions) > 1  # about 7.17: the raw threshold splits the run apart
    assert regions.block_score(7.0, 256, False) == 7.0
    assert regions.block_score(entropy.expected_random_entropy(256), 256, True) == 8.0


def test_refined_edges_are_exact_next_to_padding():
    payload = random_bytes(seeded(21), 10000)
    for lead in (1000, 1500, 2048, 3333):
        for fill in (0x00, 0xFF):
            data = bytes([fill]) * lead + payload + bytes([fill]) * 3000
            (region,) = regions.find_regions(data, block=1024, relative=True, refine=True).regions
            expected_start = lead + (1 if payload[0] == fill else 0)
            expected_end = lead + len(payload) - (1 if payload[-1] == fill else 0)
            assert (region.start, region.end) == (expected_start, expected_end), (lead, fill)


def test_refined_edges_next_to_text_are_close():
    rng = random.Random(5)
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda".split()
    text = " ".join(rng.choice(words) for _ in range(2000)).encode("ascii")
    payload = random_bytes(seeded(22), 12000)
    data = text[:5000] + payload + text[:5000]
    (region,) = regions.find_regions(data, block=1024, relative=True, refine=True).regions
    assert abs(region.start - 5000) <= 24 and abs(region.end - 17000) <= 24
    (coarse,) = regions.find_regions(data, block=1024, relative=True).regions
    assert coarse.start % 1024 == 0 and abs(region.start - 5000) < abs(coarse.start - 5000)


def test_refinement_keeps_edges_without_a_clear_step():
    data = random_bytes(seeded(23), 8192)
    plain = regions.find_regions(data, block=1024, threshold=7.95, relative=True)
    refined = regions.find_regions(data, block=1024, threshold=7.95, relative=True, refine=True)
    assert [(r.start, r.end) for r in plain.regions] == [(r.start, r.end) for r in refined.regions]
    tiny = bytes(100) + random_bytes(seeded(24), 200) + bytes(100)
    assert regions.find_regions(tiny, block=64, relative=True, refine=True).regions


def test_merge_gap_joins_runs_split_by_a_short_dip():
    rng = seeded(25)
    data = random_bytes(rng, 4096) + bytes(1024) + random_bytes(rng, 4096) + bytes(3072) + random_bytes(rng, 2048)
    split = regions.find_regions(data, block=1024, relative=True)
    assert len(split.regions) == 3
    merged = regions.find_regions(data, block=1024, relative=True, merge_gap=1)
    assert [(r.start, r.end) for r in merged.regions] == [(0, 9216), (12288, 14336)]
    assert merged.regions[0].mean_entropy < split.regions[0].mean_entropy  # the gap block counts in the mean
    wide = regions.find_regions(data, block=1024, relative=True, merge_gap=3)
    assert [(r.start, r.end) for r in wide.regions] == [(0, len(data))]
    with pytest.raises(InputError):
        regions.find_regions(data, merge_gap=regions.MAX_GAP_BLOCKS + 1)


def test_short_tail_is_scored_with_the_block_before_it():
    data = bytes(2048) + random_bytes(seeded(26), 2048 + 100)
    (plain,) = regions.find_regions(data, block=1024).regions
    assert plain.end == 4096  # the 100-byte tail scores low on its own
    (relative,) = regions.find_regions(data, block=1024, relative=True).regions
    assert relative.end == len(data)
    assert regions.find_regions(data, block=1024, relative=True).blocks == 4
    long_tail = bytes(2048) + random_bytes(seeded(27), 2048 + 700)
    assert regions.find_regions(long_tail, block=1024, relative=True).blocks == 5
    short = random_bytes(seeded(28), 300)
    assert regions.find_regions(short, block=1024, relative=True).regions == ()  # shorter than min_length
    assert regions.find_regions(short, block=1024, relative=True, min_length=1).regions[0].length == 300


def test_scan_source_reads_in_chunks_at_an_offset():
    data = bytes(5000) + random_bytes(seeded(29), 20000) + bytes(5000)
    calls = []

    def reader(offset, size):
        calls.append((offset, size))
        return data[offset:offset + size]

    chart = profile.EntropyProfile(len(data), width=30)
    scan = regions.scan_source(reader, 25000, offset=5000, base=0x401000, block=1000, relative=True, refine=True,
                               profile=chart, chunk=4096)
    (region,) = scan.regions
    assert (region.start, region.end) == (0x401000, 0x401000 + 20000)
    assert max(size for _, size in calls) <= 4096 and min(offset for offset, _ in calls) >= 5000
    columns = chart.columns()
    assert columns[0] is None and columns[10] is not None and columns[10][1] > 7.5
    with pytest.raises(InputError):
        regions.scan_source(reader, 10, profile=object())
    with pytest.raises(InputError):
        regions.scan_source(reader, 10, relative=1)
    with pytest.raises(InputError):
        regions.scan_source(reader, 10, chunk=0)
    with pytest.raises(InputError):
        regions.scan_source("reader", 10)


def test_fuzz_relative_refined_scans_stay_consistent():
    rng = random.Random(7)
    for _ in range(150):
        block = rng.choice((64, 128, 256))
        pieces = []
        for _ in range(rng.randint(0, 8)):
            size = rng.randint(1, 4 * block)
            pieces.append(random_bytes(rng, size) if rng.random() < 0.5 else bytes(size))
        data = b"".join(pieces)
        gap = rng.randint(0, 2)
        scan = regions.find_regions(data, block=block, relative=True, refine=rng.random() < 0.5, merge_gap=gap,
                                    threshold=rng.uniform(5.0, 7.8))
        previous = 0
        for region in scan.regions:
            assert previous <= region.start < region.end <= len(data)
            assert 0.0 <= region.mean_entropy <= region.peak_entropy + 1e-9 <= 8.0 + 1e-9
            previous = region.end


def test_refinement_leaves_edges_alone_when_it_cannot_help():
    # a span too short for two refinement windows on each side
    short = bytes(10) + random_bytes(seeded(30), 20)
    (region,) = regions.find_regions(short, block=16, relative=True, refine=True, min_length=1).regions
    assert region.start == 16
    # neighbouring blocks that differ by well under 1 bit per byte: no clear step, so the block edge stays
    lower = bytes(range(64)) * 16  # exactly 6 bits per byte
    higher = bytes(range(90)) * 12  # about 6.49 bits per byte
    data = lower * 2 + higher * 2 + lower * 2
    plain = regions.find_regions(data, block=1024, threshold=6.4, relative=True)
    refined = regions.find_regions(data, block=1024, threshold=6.4, relative=True, refine=True)
    assert [(r.start, r.end) for r in plain.regions] == [(r.start, r.end) for r in refined.regions] == [(2048, 4096)]


# -- cancelling refinement, clamped edge searches, capped tails, per-scan caches -------------


def test_refinement_polls_progress_between_regions(monkeypatch):
    rng = seeded(40)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(100))  # 100 one-block regions
    assert len(regions.find_regions(data, block=1024, relative=True, refine=True).regions) == 100
    edges = []
    original = regions._edge

    def spy(*args, **kwargs):
        edges.append(args[3])
        return original(*args, **kwargs)

    monkeypatch.setattr(regions, "_edge", spy)
    finished = []

    def stop_on_the_second_finish(done, total):
        if done == total:
            finished.append(done)
        return len(finished) < 2  # 1: the block scan is complete, 2: the first refinement poll

    with pytest.raises(Cancelled):
        regions.find_regions(data, block=1024, relative=True, refine=True, progress=stop_on_the_second_finish)
    assert len(finished) == 2 and len(edges) < 100


def test_refining_one_large_block_edge_can_be_cancelled(monkeypatch):
    lead = 1 << 17
    data = bytes(lead) + random_bytes(seeded(41), 1 << 17)
    block = 1 << 16
    (region,) = regions.find_regions(data, block=block, relative=True, refine=True).regions
    assert region.start == lead + (1 if data[lead] == 0 else 0) and region.end == len(data)
    calls = []
    original = regions._edge

    def spy(*args, **kwargs):
        calls.append("enter")
        result = original(*args, **kwargs)
        calls.append("leave")
        return result

    monkeypatch.setattr(regions, "_edge", spy)
    finished = []

    def stop_inside_the_edge(done, total):
        if done == total:
            finished.append(done)
        return len(finished) < 3  # 1: block scan complete, 2: before the region, 3: inside the edge search

    with pytest.raises(Cancelled):
        regions.find_regions(data, block=block, relative=True, refine=True, progress=stop_inside_the_edge)
    assert calls == ["enter"]


def test_edge_search_is_clamped_to_what_one_entropy_call_may_return(monkeypatch):
    payload = random_bytes(seeded(42), 16384)
    lead = 8192 + 500
    data = bytes(lead) + payload + bytes(8192)
    unclamped = regions.find_regions(data, block=4096, relative=True, refine=True).regions
    sizes = []
    original = regions.window_entropies

    def spy(buf, starts, window, **kwargs):
        sizes.append(len(starts))
        return original(buf, starts, window, **kwargs)

    monkeypatch.setattr(regions, "window_entropies", spy)
    monkeypatch.setattr(regions, "MAX_VALUES", 4096)  # radius (4096 - 257) // 2 = 1919 bytes, under one block
    clamped = regions.find_regions(data, block=4096, relative=True, refine=True).regions
    assert sizes and max(sizes) <= 4096
    expected_start = lead + (1 if payload[0] == 0 else 0)
    expected_end = lead + len(payload) - (1 if payload[-1] == 0 else 0)
    assert [(r.start, r.end) for r in clamped] == [(r.start, r.end) for r in unclamped] == [
        (expected_start, expected_end)]


class _Lengths:
    def __init__(self):
        self.lengths = []

    def add(self, position, length, value):
        self.lengths.append(length)


def test_a_merged_tail_never_exceeds_the_longest_window(monkeypatch):
    data = random_bytes(seeded(43), 2 * 1000 + 300)
    merged = _Lengths()
    assert regions.find_regions(data, block=1000, relative=True, profile=merged).blocks == 2
    assert merged.lengths == [1000, 1300]  # the short tail joins the last block
    monkeypatch.setattr(regions, "MAX_WINDOW", 1024)  # 1000 + 300 would exceed it
    separate = _Lengths()
    scan = regions.find_regions(data, block=1000, relative=True, profile=separate, min_length=1)
    assert scan.blocks == 3 and separate.lengths == [1000, 1000, 300]
    with pytest.raises(InputError):
        regions.find_regions(data, block=1025)  # still validated against the (patched) maximum


def test_relative_scores_compute_the_expectation_once_per_length(monkeypatch):
    calls = []
    original = regions.expected_random_entropy

    def spy(length):
        calls.append(length)
        return original(length)

    monkeypatch.setattr(regions, "expected_random_entropy", spy)
    scores = []

    class RecordingRuns(regions._Runs):
        def add(self, start, length, value, score):
            scores.append((length, value, score))
            super().add(start, length, value, score)

    monkeypatch.setattr(regions, "_Runs", RecordingRuns)
    rng = seeded(44)
    data = random_bytes(rng, 20 * 1024) + bytes(5 * 1024) + random_bytes(rng, 30 * 1024 + 100)
    regions.find_regions(data, block=1024, relative=True)
    assert sorted(calls) == [1024, 1124]  # once per distinct block length (the tail joins the last block)
    assert scores and all(score == regions.block_score(value, length, True) for length, value, score in scores)
    calls.clear()
    regions.find_regions(data, block=1024)  # raw scores need no expectation at all
    assert calls == []


def test_block_score_with_a_known_expectation_is_bit_identical():
    rng = random.Random(45)
    for _ in range(300):
        length = rng.choice((0, 1, 2, 3, 16, 64, 100, 256, 1000, 1024, rng.randint(2, 70000)))
        value = rng.choice((0.0, -1.0, math.nan, 8.0, rng.uniform(0.0, 8.0)))
        top = entropy.expected_random_entropy(length)
        reference = 0.0 if top <= 0.0 or not value > 0.0 else 8.0 * min(value / top, 1.0)
        assert regions.block_score(value, length, True, expected=top) == regions.block_score(value, length, True)
        assert regions.block_score(value, length, True) == reference
        assert entropy.relative_entropy(value, length, expected=top) == entropy.relative_entropy(value, length)


# -- regions that reach either end of the data, edges further than one search radius -------


def test_refined_edges_are_exact_when_the_region_reaches_either_end_of_the_data():
    payload = random_bytes(seeded(146), 50000)
    for lead, tail in ((100, 100), (300, 300), (1500, 40), (0, 40), (40, 0)):
        for fill in (0x00, 0xFF):
            data = bytes([fill]) * lead + payload + bytes([fill]) * tail
            (region,) = regions.find_regions(data, block=1024, relative=True, refine=True).regions
            expected_start = lead + (1 if lead and payload[0] == fill else 0)
            expected_end = lead + len(payload) - (1 if tail and payload[-1] == fill else 0)
            assert (region.start, region.end) == (expected_start, expected_end), (lead, tail, fill)


def test_trimming_at_the_ends_keeps_short_runs_and_unrefined_scans():
    payload = random_bytes(seeded(147), 8192)
    data = bytes(15) + payload + bytes(15)  # runs shorter than 16 bytes may be data, so they stay
    (region,) = regions.find_regions(data, block=1024, relative=True, refine=True).regions
    assert (region.start, region.end) == (0, len(data))
    padded = bytes(100) + payload + bytes(100)
    (plain,) = regions.find_regions(padded, block=1024, relative=True).regions
    assert (plain.start, plain.end) == (0, len(padded))  # only refine moves edges
    assert regions._trim_fill(regions.bytes_reader(bytes(64)), 0, 0, 64, 1024, True) == 0  # all one value


def test_far_edge_stops_after_a_bounded_number_of_searches(monkeypatch):
    calls = []

    def always_on_the_limit(read, offset, size, edge, width, rising, poll=None):
        calls.append(edge)
        return regions._edge_bounds(size, edge, width)[2]

    monkeypatch.setattr(regions, "_edge", always_on_the_limit)
    moved = regions._far_edge(regions.bytes_reader(bytes(1 << 20)), 0, 1 << 20, 4096, 1024, False)
    assert len(calls) == regions._EDGE_HOPS and moved == 4096 + regions._EDGE_HOPS * 1024
