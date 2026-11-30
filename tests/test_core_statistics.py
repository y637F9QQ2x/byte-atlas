from __future__ import annotations

import math
import random
import zlib

import pytest
from _support import random_bytes, seeded

from byte_atlas.core import statistics
from byte_atlas.core.errors import Cancelled, InputError
from byte_atlas.core.stream import bytes_reader


def _q_integer(k, x):
    """Closed form of Q(k, x) for a positive integer k (an independent oracle)."""
    return sum(math.exp(i * math.log(x) - x - math.lgamma(i + 1)) for i in range(k))


def test_chi_square_known_answers():
    assert statistics.chi_square_uniform([4] * 256) == 0.0
    assert statistics.chi_square_uniform([0] * 256) == 0.0
    counts = [0] * 256
    counts[0] = 256
    assert statistics.chi_square_uniform(counts) == 255 * 256  # all mass in one bin
    counts = [2, 0] * 128
    assert statistics.chi_square_uniform(counts) == 256.0
    for bad in ([1] * 255, "x" * 256, None, [-1] + [0] * 255, [1.5] * 256):
        with pytest.raises(InputError):
            statistics.chi_square_uniform(bad)


@pytest.mark.parametrize("k,x", [(1, 0.5), (1, 30.0), (3, 2.0), (10, 4.0), (10, 25.0), (127, 100.0), (127, 127.0),
                                 (127, 160.0), (127, 400.0)])
def test_upper_gamma_matches_the_closed_form(k, x):
    assert statistics.upper_gamma_q(k, x) == pytest.approx(_q_integer(k, x), rel=1e-9, abs=1e-300)


def test_upper_gamma_edges_and_errors():
    assert statistics.upper_gamma_q(127.5, 0.0) == 1.0
    assert statistics.upper_gamma_q(127.5, math.inf) == 0.0
    assert statistics.upper_gamma_q(0.5, 1e-9) == pytest.approx(1.0, abs=1e-4)
    for a, x in ((0, 1.0), (-1, 1.0), (1.0, -1.0), (math.nan, 1.0), (1.0, math.nan), (math.inf, 1.0), ("1", 1.0)):
        with pytest.raises(InputError):
            statistics.upper_gamma_q(a, x)


def test_chi_square_p_value():
    assert statistics.chi_square_p_value(0.0) == 1.0
    assert statistics.chi_square_p_value(-3.0) == 1.0
    assert statistics.chi_square_p_value(4.0, dof=2) == pytest.approx(math.exp(-2.0))
    assert statistics.chi_square_p_value(254.0, dof=254) == pytest.approx(_q_integer(127, 127.0), rel=1e-9)
    assert 0.45 < statistics.chi_square_p_value(255.0) < 0.52
    assert statistics.chi_square_p_value(1e6) == 0.0
    with pytest.raises(InputError):
        statistics.chi_square_p_value(math.nan)
    with pytest.raises(InputError):
        statistics.chi_square_p_value(1.0, dof=0)


def test_verdicts():
    assert statistics.verdict(100, 0.5) == "too short to tell"
    assert statistics.verdict(4096, 0.5).startswith("likely encrypted or random")
    assert statistics.verdict(4096, 0.001).startswith("likely compressed")
    assert statistics.verdict(4096, 0.999).startswith("too even")
    assert statistics.verdict(4096, statistics.LOW_P).startswith("likely encrypted")
    assert statistics.verdict(4096, statistics.HIGH_P).startswith("likely encrypted")
    with pytest.raises(InputError):
        statistics.verdict(-1, 0.5)


def _english(rng, words=40000):
    vocabulary = ("the of and to in is that it for as with was on be by this are or from at an which have not but "
                  "they his all one their has more will can about been would other there time into some").split()
    return " ".join(rng.choice(vocabulary) for _ in range(words)).encode("ascii")


def test_encrypted_and_compressed_data_are_told_apart():
    rng = seeded(2)
    random_data = random_bytes(rng, 1 << 18)
    packed = zlib.compress(_english(random.Random(3)), 9)
    random_stats = statistics.randomness(bytes_reader(random_data), 0, len(random_data))
    packed_stats = statistics.randomness(bytes_reader(packed), 0, len(packed))
    assert 0.01 <= random_stats.p_value <= 0.99 and random_stats.verdict.startswith("likely encrypted")
    assert packed_stats.p_value < 0.01 and packed_stats.verdict.startswith("likely compressed")
    assert abs(random_stats.correlation) < 0.01
    assert random_stats.size == len(random_data) and not random_stats.sampled


def test_correlation_known_answers():
    def correlation(data):
        stats = statistics.ByteStatistics()
        stats.add(data)
        return stats.correlation()

    assert correlation(b"\x00\xff" * 100) == pytest.approx(-1.0)
    assert correlation(bytes(range(256)) * 4) > 0.95
    assert correlation(b"A" * 50) is None
    assert correlation(b"A") is None
    assert correlation(b"") is None


def test_table_like_data_is_too_even():
    table = bytes(range(256)) * 64
    stats = statistics.randomness(bytes_reader(table), 0, len(table))
    assert stats.chi_square == 0.0 and stats.p_value == 1.0 and stats.verdict.startswith("too even")


def test_pieces_continue_or_stand_alone():
    joined = statistics.ByteStatistics()
    joined.add(b"\x00\xff\x00")
    joined.add(b"\xff\x00\xff")
    separate = statistics.ByteStatistics()
    separate.add(b"\x00\xff\x00")
    separate.add(b"\xff\x00\xff", continues=False)
    assert joined.size == separate.size == 6 and joined.histogram()[0] == 3
    assert joined.correlation() == pytest.approx(-1.0)
    assert separate.correlation() == pytest.approx(-1.0)
    empty = statistics.ByteStatistics().result()
    assert (empty.size, empty.chi_square, empty.p_value, empty.verdict) == (0, 0.0, 1.0, "too short to tell")


def test_long_stretches_are_sampled_and_progress_is_reported():
    data = random_bytes(seeded(8), 1 << 20)
    calls = []
    stats = statistics.randomness(bytes_reader(data), 1000, len(data) - 1000, sample=1 << 18,
                                  progress=lambda done, total: calls.append((done, total)))
    assert stats.sampled and stats.size == 1 << 18
    assert calls[-1] == (4, 4)
    whole = []
    statistics.randomness(bytes_reader(data), 0, 3 << 20 >> 2, progress=lambda d, t: whole.append((d, t)))
    assert whole[-1][0] == whole[-1][1]
    with pytest.raises(Cancelled):
        statistics.randomness(bytes_reader(data), 0, len(data), progress=lambda d, t: False)
    with pytest.raises(Cancelled):
        statistics.randomness(bytes_reader(data), 0, len(data), sample=1 << 16, progress=lambda d, t: False)
    with pytest.raises(InputError):
        statistics.randomness(bytes_reader(data), 0, 10, sample=10)
    with pytest.raises(InputError):
        statistics.randomness("reader", 0, 10)
    with pytest.raises(InputError):
        statistics.randomness(bytes_reader(data), 0, 10, progress=5)
