from __future__ import annotations

import random
from collections import Counter

import pytest
from _support import naive_pairs, random_bytes, seeded

from byte_atlas.core import digraph
from byte_atlas.core.errors import InputError


def _nonzero(matrix):
    return {(a, b): count for a, row in enumerate(matrix) for b, count in enumerate(row) if count}


def _transpose(matrix):
    return [list(column) for column in zip(*matrix)]


def test_known_answers():
    assert _nonzero(digraph.byte_pair_matrix(b"abab")) == {(0x61, 0x62): 2, (0x62, 0x61): 1}
    assert _nonzero(digraph.byte_pair_matrix(b"\x00\x00\x00")) == {(0, 0): 2}
    assert _nonzero(digraph.byte_pair_matrix(b"\x01\x02")) == {(1, 2): 1}
    assert _nonzero(digraph.byte_pair_matrix(b"\x05" * 100)) == {(5, 5): 99}
    assert _nonzero(digraph.byte_pair_matrix(bytes(range(256)))) == {(i, i + 1): 1 for i in range(255)}


@pytest.mark.parametrize("data", [b"", b"\x00", b"\xff"])
def test_inputs_shorter_than_two_bytes_have_no_pairs(data):
    matrix = digraph.byte_pair_matrix(data)
    assert len(matrix) == 256 and all(len(row) == 256 for row in matrix)
    assert not _nonzero(matrix)
    assert digraph.byte_pair_counts(data) == [0] * digraph.PAIR_COUNT


@pytest.mark.parametrize("size", [2, 3, 4, 5, 6, 7, 1000, 1001])
def test_every_adjacent_pair_is_counted_once(size):
    data = random_bytes(seeded(size), size)
    matrix = digraph.byte_pair_matrix(data)
    assert sum(map(sum, matrix)) == size - 1
    assert matrix == naive_pairs(data)


def test_reversing_the_data_transposes_the_matrix():
    data = random_bytes(seeded(1), 5000)
    assert digraph.byte_pair_matrix(data[::-1]) == _transpose(digraph.byte_pair_matrix(data))


def test_palindromes_give_symmetric_matrices():
    half = random_bytes(seeded(2), 777)
    for palindrome in (half + half[::-1], half + b"\x7f" + half[::-1]):
        matrix = digraph.byte_pair_matrix(palindrome)
        assert matrix == _transpose(matrix)


def test_row_and_column_sums_are_byte_frequencies():
    data = random_bytes(seeded(3), 4097)
    matrix = digraph.byte_pair_matrix(data)
    rows = Counter(data[:-1])
    columns = Counter(data[1:])
    for value in range(256):
        assert sum(matrix[value]) == rows.get(value, 0)
        assert sum(row[value] for row in matrix) == columns.get(value, 0)


def test_flat_counts_and_matrix_agree():
    data = random_bytes(seeded(4), 999)
    flat = digraph.byte_pair_counts(data)
    matrix = digraph.byte_pair_matrix(data)
    for a in range(256):
        for b in (0, 17, 255):
            assert flat[digraph.pair_index(a, b)] == matrix[a][b]


def test_both_word_byte_orders_are_decoded():
    data = random_bytes(seeded(5), 3001)
    correct = digraph._tally(data, digraph._FIRST_BYTE_IS_LOW)
    swapped = digraph._tally(data, not digraph._FIRST_BYTE_IS_LOW)
    # reading each word with the opposite byte order swaps every pair, i.e. transposes the matrix
    assert swapped == [correct[((index & 0xFF) << 8) | (index >> 8)] for index in range(digraph.PAIR_COUNT)]
    assert digraph._split_word(0x0201, True) == (0x01, 0x02)
    assert digraph._split_word(0x0201, False) == (0x02, 0x01)


def test_bytes_like_inputs():
    data = b"hello world, hello digraph"
    expected = digraph.byte_pair_matrix(data)
    assert digraph.byte_pair_matrix(bytearray(data)) == expected
    assert digraph.byte_pair_matrix(memoryview(data)) == expected


@pytest.mark.parametrize("data", ["ab", [1, 2], None, 7])
def test_non_bytes_are_rejected(data):
    with pytest.raises(InputError):
        digraph.byte_pair_matrix(data)


@pytest.mark.parametrize("first,second", [(-1, 0), (0, 256), (True, 0), (0, 1.0)])
def test_pair_index_validation(first, second):
    with pytest.raises(InputError):
        digraph.pair_index(first, second)


def test_large_input_matches_the_reference():
    data = random_bytes(seeded(6), 200001)
    assert digraph.byte_pair_matrix(data) == naive_pairs(data)


def test_fuzz_against_the_reference():
    rng = random.Random(42)
    for _ in range(2500):
        size = rng.randint(0, 64)
        alphabet = rng.choice((1, 2, 4, 256))
        data = bytes(rng.randrange(alphabet) for _ in range(size))
        expected = Counter(zip(data, data[1:]))
        flat = digraph.byte_pair_counts(data)
        backwards = digraph.byte_pair_counts(data[::-1])
        # every expected pair matches and the totals agree, so no other entry can be non-zero
        assert sum(flat) == sum(backwards) == max(0, size - 1)
        for (first, second), count in expected.items():
            assert flat[(first << 8) | second] == count
            assert backwards[(second << 8) | first] == count


def test_pair_counter_matches_one_shot_counting():
    rng = seeded(5)
    data = random_bytes(rng, 5000)
    counter = digraph.PairCounter()
    for start in range(0, len(data), 333):
        counter.add(data[start:start + 333])
    counter.add(b"")
    assert counter.counts() == digraph.byte_pair_counts(data)
    separate = digraph.PairCounter()
    separate.add(b"ab")
    separate.add_separate(b"cd")
    assert _nonzero([separate.counts()[row << 8:(row + 1) << 8] for row in range(256)]) == {
        (0x61, 0x62): 1, (0x63, 0x64): 1}
    joined = digraph.PairCounter()
    joined.add(b"a")
    joined.add(b"b")
    assert sorted(joined.items()) == [(0x61, 0x62, 1)]
    with pytest.raises(InputError):
        joined.add("text")


def _recording_counter(sizes):
    class RecordingCounter(Counter):
        def update(self, iterable=None, /, **kwds):
            if iterable is not None:
                sizes.append(len(iterable))
            super().update(iterable, **kwds)

    return RecordingCounter


def test_counting_runs_in_bounded_slices(monkeypatch):
    # no single Counter.update call may cover more than _WORDS_PER_CALL words (a long C call holds the GIL)
    sizes = []
    monkeypatch.setattr(digraph, "Counter", _recording_counter(sizes))
    monkeypatch.setattr(digraph, "_WORDS_PER_CALL", 64)
    rng = seeded(11)
    for size in (2, 3, 127, 128, 129, 130, 255, 256, 257, 1000, 1001, 4097, 4098):
        data = random_bytes(rng, size)
        sizes.clear()
        flat = digraph.byte_pair_counts(data)
        assert sizes and max(sizes) <= 64
        if size > 4 * 64:
            assert len(sizes) > 2  # the range really was split
        assert [flat[row << 8:(row + 1) << 8] for row in range(256)] == naive_pairs(data)
        sizes.clear()
        counter = digraph.PairCounter()
        start = 0
        while start < size:
            step = rng.randint(1, 700)
            counter.add(data[start:start + step])
            start += step
        assert not sizes or max(sizes) <= 64
        assert counter.counts() == flat


def test_top_pairs():
    counts = digraph.byte_pair_counts(b"abababcc")
    assert digraph.top_pairs(counts, 3) == [(0x61, 0x62, 3), (0x62, 0x61, 2), (0x62, 0x63, 1)]
    assert digraph.top_pairs(counts, 0) == []
    assert digraph.top_pairs([0] * digraph.PAIR_COUNT) == []
    for bad in ([0] * 10, "x", None):
        with pytest.raises(InputError):
            digraph.top_pairs(bad)
