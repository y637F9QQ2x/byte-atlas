from __future__ import annotations

import collections
import math
import random

import pytest
from _support import naive_entropy, random_bytes, seeded

from byte_atlas.core import entropy
from byte_atlas.core.errors import Cancelled, InputError

# Four symbols seen 1, 2, 3 and 4 times out of 10: by the definition H = -sum(p * log2(p)) the entropy is
# about 1.8464 bits per symbol.
KNOWN_INPUT = b"wxxyyyzzzz"
KNOWN_ENTROPY = -sum(p * math.log2(p) for p in (0.1, 0.2, 0.3, 0.4))


def test_known_answer_from_the_definition():
    assert entropy.shannon_entropy(KNOWN_INPUT) == pytest.approx(KNOWN_ENTROPY, abs=1e-13)
    assert entropy.sliding_entropy(KNOWN_INPUT, window=10) == [pytest.approx(KNOWN_ENTROPY, abs=1e-13)]


@pytest.mark.parametrize("bits", range(0, 9))
def test_uniform_distributions_have_exact_entropy(bits):
    # 2**bits equally frequent symbols carry exactly ``bits`` bits.
    symbols = 1 << bits
    data = bytes(range(symbols)) * (256 // symbols)
    assert len(data) == 256
    assert entropy.shannon_entropy(data) == float(bits)
    assert entropy.sliding_entropy(data, window=256) == [float(bits)]


def test_all_byte_values_once_is_exactly_eight_bits():
    assert entropy.shannon_entropy(bytes(range(256))) == 8.0
    assert entropy.sliding_entropy(bytes(range(256)) * 3, window=256, step=1) == [8.0] * 513


@pytest.mark.parametrize("size", [1, 2, 3, 255, 256, 300, 4096, 65537])
def test_constant_data_is_exactly_zero(size):
    zeros = bytes(size)
    assert entropy.shannon_entropy(zeros) == 0.0
    assert entropy.shannon_entropy(b"\xab" * size) == 0.0
    values = entropy.sliding_entropy(zeros, window=256, step=1)
    assert values and all(value == 0.0 for value in values)
    assert all(math.copysign(1.0, value) == 1.0 for value in values)  # +0.0, never -0.0


def test_two_symbol_known_answers():
    assert entropy.shannon_entropy(b"aab") == pytest.approx(math.log2(3) - 2 / 3, abs=1e-14)
    assert entropy.shannon_entropy(b"ab") == 1.0
    assert entropy.shannon_entropy(b"\x00\x01" * 2048) == 1.0
    assert entropy.sliding_entropy(b"\x00\xff" * 1000, window=256, step=7) == [1.0] * ((2000 - 256) // 7 + 1)


def test_empty_input():
    assert entropy.shannon_entropy(b"") == 0.0
    assert entropy.sliding_entropy(b"") == []
    assert entropy.block_entropy(b"") == []


def test_uniform_random_data_is_close_to_eight_bits():
    data = random_bytes(seeded(42), 1 << 20)
    assert entropy.shannon_entropy(data) > 7.9998
    values = entropy.sliding_entropy(data, window=65536, step=65536)
    assert len(values) == 16
    assert all(7.99 < value <= 8.0 for value in values)
    # smaller windows of random data hold fewer distinct values, so they score lower
    blocks = entropy.block_entropy(data[: 1 << 18], 1024)
    assert 7.75 < sum(blocks) / len(blocks) < 7.88
    small = entropy.sliding_entropy(data[:65536], window=256, step=256)
    assert 7.0 < sum(small) / len(small) < 7.4


@pytest.mark.parametrize("size,window,step", [(1000, 256, 1), (1000, 256, 3), (1000, 1000, 1), (257, 256, 1),
                                              (10, 3, 4), (4096, 64, 64), (4096, 64, 100)])
def test_sliding_window_positions(size, window, step):
    data = random_bytes(seeded(size), size)
    values = entropy.sliding_entropy(data, window=window, step=step)
    starts = list(range(0, size - window + 1, step))
    assert len(values) == len(starts)
    assert values == [entropy.shannon_entropy(data[s:s + window]) for s in starts]


def test_window_shrinks_to_short_input():
    data = b"abcabcab"
    assert entropy.sliding_entropy(data, window=256) == [entropy.shannon_entropy(data)]


def test_incremental_path_is_drift_free_over_long_slides():
    rng = seeded(1)
    data = bytes(rng.choice(b"\x00\x01\x02\x41\x42\xff") for _ in range(20000)) + random_bytes(rng, 20000)
    values = entropy.sliding_entropy(data, window=512, step=1)
    for start in (0, 1, 5000, 19999, 25000, len(data) - 512):
        assert values[start] == entropy.shannon_entropy(data[start:start + 512])


def test_window_entropies_with_arbitrary_non_decreasing_starts():
    rng = seeded(3)
    data = random_bytes(rng, 3000)
    starts = sorted(rng.randrange(0, 3000 - 200 + 1) for _ in range(300))
    starts += [starts[-1]] * 3  # repeated starts are allowed
    assert entropy.window_entropies(data, starts, 200) == [entropy.shannon_entropy(data[s:s + 200]) for s in starts]
    assert entropy.window_entropies(data, (), 200) == []


@pytest.mark.parametrize("starts", [[5, 4], [0, 2, 1]])
def test_window_entropies_rejects_decreasing_starts(starts):
    with pytest.raises(InputError):
        entropy.window_entropies(bytes(100), starts, 10)


@pytest.mark.parametrize("starts", [[-1], [91], [True], [1.5], ["0"]])
def test_window_entropies_rejects_bad_starts(starts):
    with pytest.raises(InputError):
        entropy.window_entropies(bytes(100), starts, 10)


def test_window_entropies_rejects_non_sequences_and_oversized_requests():
    with pytest.raises(InputError):
        entropy.window_entropies(bytes(100), (s for s in range(3)), 10)
    with pytest.raises(InputError):
        entropy.window_entropies(bytes(100), "012", 10)
    with pytest.raises(InputError):
        entropy.window_entropies(bytes(100), [0], 101)
    with pytest.raises(InputError):
        entropy.window_entropies(bytes(100), range(entropy.MAX_VALUES + 1), 1)


def test_block_entropy_includes_the_partial_tail():
    data = bytes(range(256)) * 2 + b"\x00\x00\x01\x01"
    values = entropy.block_entropy(data, block=256)
    assert values == [8.0, 8.0, 1.0]
    data = random_bytes(seeded(9), 10000)
    assert entropy.block_entropy(data, 1000) == [entropy.shannon_entropy(data[i:i + 1000]) for i in range(0, 10000, 1000)]
    assert entropy.block_entropy(data, 3000) == [entropy.shannon_entropy(data[i:i + 3000]) for i in range(0, 10000, 3000)]


def test_value_caps_are_enforced():
    with pytest.raises(InputError):
        entropy.sliding_entropy(bytes(entropy.MAX_VALUES + 1), window=1, step=1)
    with pytest.raises(InputError):
        entropy.block_entropy(bytes(entropy.MAX_VALUES + 1), block=1)


@pytest.mark.parametrize("window", [0, -1, entropy.MAX_WINDOW + 1, True, 2.5, "8", None])
def test_bad_window_is_rejected(window):
    with pytest.raises(InputError):
        entropy.sliding_entropy(b"abc", window=window)
    with pytest.raises(InputError):
        entropy.block_entropy(b"abc", block=window)


@pytest.mark.parametrize("step", [0, -3, False, 1.0])
def test_bad_step_is_rejected(step):
    with pytest.raises(InputError):
        entropy.sliding_entropy(b"abc", window=2, step=step)


@pytest.mark.parametrize("data", ["text", [1, 2, 3], None, 42, (0,)])
def test_non_bytes_input_is_rejected(data):
    for call in (entropy.shannon_entropy, entropy.sliding_entropy, entropy.block_entropy, entropy.classify):
        with pytest.raises(InputError):
            call(data)


def test_bytes_like_inputs_give_identical_results():
    data = random_bytes(seeded(11), 2000)
    expected = entropy.sliding_entropy(data, 128, 5)
    assert entropy.sliding_entropy(bytearray(data), 128, 5) == expected
    assert entropy.sliding_entropy(memoryview(data), 128, 5) == expected
    view = memoryview(data)
    view.release()
    with pytest.raises(InputError):
        entropy.shannon_entropy(view)


def test_results_are_deterministic():
    data = random_bytes(seeded(5), 5000)
    assert entropy.sliding_entropy(data, 300, 7) == entropy.sliding_entropy(bytes(data), 300, 7)
    assert entropy.block_entropy(data, 333) == entropy.block_entropy(bytes(data), 333)


def test_progress_reports_and_cancellation():
    data = random_bytes(seeded(6), 600000)
    calls = []
    values = entropy.sliding_entropy(data, window=4096, step=4096, progress=lambda done, total: calls.append((done, total)))
    assert calls and calls[-1] == (len(values), len(values))
    assert all(0 <= done <= total for done, total in calls)
    with pytest.raises(Cancelled):
        entropy.sliding_entropy(data, window=4096, step=4096, progress=lambda done, total: False)
    with pytest.raises(Cancelled):
        entropy.block_entropy(data, block=64, progress=lambda done, total: False)
    # only an explicit False cancels
    assert entropy.block_entropy(data, block=4096, progress=lambda done, total: None)
    with pytest.raises(InputError):
        entropy.sliding_entropy(data, progress="yes")
    with pytest.raises(InputError):
        entropy.sliding_entropy(b"", progress=3)


def test_reference_byte_classes():
    for value in range(256):
        if value == 0:
            expected = entropy.ZERO
        elif 0x20 <= value <= 0x7E:
            expected = entropy.PRINTABLE
        elif value < 0x80:
            expected = entropy.CONTROL
        elif value == 0xFF:
            expected = entropy.FF
        else:
            expected = entropy.HIGH
        assert entropy.byte_class(value) == expected == entropy.CLASS_TABLE[value], value


@pytest.mark.parametrize("value,expected", [(0x00, 0), (0x01, 2), (0x09, 2), (0x0A, 2), (0x1F, 2), (0x20, 1),
                                            (0x41, 1), (0x7E, 1), (0x7F, 2), (0x80, 3), (0xFE, 3), (0xFF, 4)])
def test_byte_class_boundaries(value, expected):
    assert entropy.byte_class(value) == expected


@pytest.mark.parametrize("value", [-1, 256, 1 << 40, True, 1.0, "a", None, b"a"])
def test_byte_class_rejects_bad_values(value):
    with pytest.raises(InputError):
        entropy.byte_class(value)


def test_classify_and_histogram():
    every = bytes(range(256))
    assert entropy.classify(every) == entropy.CLASS_TABLE
    assert entropy.class_histogram(every) == (1, 95, 32, 127, 1)
    assert entropy.class_histogram(b"") == (0, 0, 0, 0, 0)
    assert entropy.class_histogram(b"Hi\x00\n\x90") == (1, 2, 1, 1, 0)
    assert entropy.class_histogram(b"\xff" * 7 + b"\xfe") == (0, 0, 0, 1, 7)
    assert entropy.CLASS_NAMES == ("zero", "printable", "control", "high", "0xFF")
    assert entropy.CLASS_COUNT == len(entropy.CLASS_NAMES) == 5


def test_entropy_formula_guards_against_impossible_sums():
    # these sums cannot come from a real histogram; the formula still stays within [0, log2(w)]
    scale = 1 << 52
    assert entropy._entropy(10 * scale, 2, 3.0, scale) == 0.0
    assert entropy._entropy(1, 2, 3.0, scale << 8) == 3.0
    assert entropy._entropy(0, 1, 3.0, scale) == 0.0
    assert entropy._histogram_entropy([], 0, entropy._FixedLog()) == 0.0


def test_max_and_normalized_entropy():
    assert [entropy.max_entropy(n) for n in (0, 1, 2, 4, 16, 256, 1000)] == [0.0, 0.0, 1.0, 2.0, 4.0, 8.0, 8.0]
    assert entropy.normalized_entropy(4.0, 256) == 0.5
    assert entropy.normalized_entropy(4.0, 16) == 1.0
    assert entropy.normalized_entropy(9.0, 256) == 1.0
    assert entropy.normalized_entropy(-1.0, 256) == 0.0
    assert entropy.normalized_entropy(float("nan"), 256) == 0.0
    assert entropy.normalized_entropy(3.0, 1) == 0.0
    with pytest.raises(InputError):
        entropy.max_entropy(-1)
    with pytest.raises(InputError):
        entropy.normalized_entropy("4", 256)


def test_fuzz_sliding_entropy_against_the_definition():
    rng = random.Random(42)
    for _ in range(2500):
        size = rng.randint(0, 256)
        alphabet = rng.choice((2, 3, 16, 200, 256))
        data = bytes(rng.randrange(alphabet) for _ in range(size))
        window = rng.randint(1, 300)
        step = rng.randint(1, 64)
        values = entropy.sliding_entropy(data, window=window, step=step)
        if not size:
            assert values == []
            continue
        width = min(window, size)
        starts = range(0, size - width + 1, step)
        assert len(values) == len(starts)
        top = min(8.0, math.log2(width)) if width > 1 else 0.0
        for start, value in zip(starts, values):
            piece = data[start:start + width]
            assert value == entropy.shannon_entropy(piece)
            assert value == pytest.approx(naive_entropy(piece), abs=1e-9)
            assert 0.0 <= value <= top


# -- small-sample bias ----------------------------------------------------------------


def test_expected_random_entropy_known_answers():
    assert entropy.expected_random_entropy(0) == entropy.expected_random_entropy(1) == 0.0
    # two bytes are equal with probability 1/256 (entropy 0), else 1 bit
    assert entropy.expected_random_entropy(2) == pytest.approx(1.0 - 1.0 / 256.0, abs=1e-12)
    # three bytes: all equal (H = 0), exactly two equal (H = log2 3 - 2/3), all distinct (H = log2 3)
    p_all = 1.0 / 256 ** 2
    p_two = 3 * 255 / 256 ** 2
    p_none = 1.0 - p_all - p_two
    exact = p_two * (math.log2(3) - 2.0 / 3.0) + p_none * math.log2(3)
    assert entropy.expected_random_entropy(3) == pytest.approx(exact, abs=1e-12)
    assert entropy.expected_random_entropy(256) == pytest.approx(7.17497, abs=1e-4)
    assert entropy.expected_random_entropy(1024) == pytest.approx(7.80876, abs=1e-4)
    assert 7.99998 < entropy.expected_random_entropy(entropy.MAX_WINDOW) < 8.0
    values = [entropy.expected_random_entropy(n) for n in (2, 16, 64, 256, 1024, 4096, 65536)]
    assert values == sorted(values)
    with pytest.raises(InputError):
        entropy.expected_random_entropy(-1)
    with pytest.raises(InputError):
        entropy.expected_random_entropy(entropy.MAX_WINDOW + 1)


@pytest.mark.parametrize("size", [64, 256, 1024, 4096])
def test_expected_random_entropy_matches_random_data(size):
    rng = seeded(size)
    samples = [entropy.shannon_entropy(random_bytes(rng, size)) for _ in range(400 if size < 4096 else 60)]
    assert sum(samples) / len(samples) == pytest.approx(entropy.expected_random_entropy(size), abs=0.01)


def test_relative_entropy_removes_the_window_size_bias():
    rng = seeded(3)
    for size in (64, 256, 1024, 8192):
        values = [entropy.relative_entropy(entropy.shannon_entropy(random_bytes(rng, size)), size) for _ in range(40)]
        assert 0.98 < sum(values) / len(values) <= 1.0
    assert entropy.relative_entropy(8.0, 256) == 1.0
    assert entropy.relative_entropy(0.0, 256) == 0.0
    assert entropy.relative_entropy(float("nan"), 256) == 0.0
    assert entropy.relative_entropy(-2.0, 256) == 0.0
    assert entropy.relative_entropy(1.0, 1) == 0.0
    with pytest.raises(InputError):
        entropy.relative_entropy("7", 256)


def _reference(chunk):
    """Entropy of ``chunk`` from one whole-chunk collections.Counter (the computation before slicing)."""
    return entropy._histogram_entropy(collections.Counter(chunk).values(), len(chunk), entropy._FixedLog())


def test_histograms_are_counted_in_bounded_slices(monkeypatch):
    # no single Counter call may tally more than _COUNT_SLICE bytes (a long C call holds the GIL)
    sizes = []

    class RecordingCounter(collections.Counter):
        def update(self, iterable=None, /, **kwds):
            if iterable is not None:
                sizes.append(len(iterable))
            super().update(iterable, **kwds)

    monkeypatch.setattr(entropy, "Counter", RecordingCounter)
    monkeypatch.setattr(entropy, "_COUNT_SLICE", 4096)
    rng = seeded(40)
    data = random_bytes(rng, 60000) + bytes(30000) + bytes(range(256)) * 200 + random_bytes(rng, 7)
    width = 50000  # about 13 slices per recount
    starts = [0, 1, 7, 20000, 40001, 40011, len(data) - width]
    values = entropy.window_entropies(data, starts, width)
    assert sizes and max(sizes) <= 4096 and len(sizes) > 13
    assert values == [_reference(data[start:start + width]) for start in starts]  # bit-identical, not approx
    sizes.clear()
    assert entropy.shannon_entropy(data) == _reference(data)
    assert sizes and max(sizes) <= 4096
    sizes.clear()
    blocks = entropy.block_entropy(data, 10000)
    assert sizes and max(sizes) <= 4096
    assert blocks == [_reference(data[low:low + 10000]) for low in range(0, len(data), 10000)]
    assert entropy.shannon_entropy(b"") == 0.0 and entropy.block_entropy(b"", 16) == []
