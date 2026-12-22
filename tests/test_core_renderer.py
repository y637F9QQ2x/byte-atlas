from __future__ import annotations

import random
import re

import pytest
from _support import random_bytes, seeded

from byte_atlas.core import colormap, entropy, hilbert, png_reader, renderer
from byte_atlas.core.errors import Cancelled, InputError
from byte_atlas.core.stream import bytes_reader

MAGENTA = renderer.BACKGROUND
BLUE, GREEN, RED = (0, 0, 255), (0, 255, 0), (255, 0, 0)


def _decode(png):
    return png_reader.read_png(png)


def _pixel_at(image, order, index):
    x, y = hilbert.d2xy(1 << order, index)
    return image.pixel(x, y)


@pytest.mark.parametrize("length,order,per_pixel,used", [
    (0, 3, 1, 0),
    (1, 0, 1, 1),
    (2, 0, 2, 1),
    (64, 3, 1, 64),
    (65, 3, 2, 33),
    (128, 3, 2, 64),
    (129, 3, 3, 43),
    (1000, 1, 250, 4),
    (10 ** 9, 10, 954, 1048219),
])
def test_layout(length, order, per_pixel, used):
    layout = renderer.plan_layout(length, order)
    assert (layout.side, layout.bytes_per_pixel, layout.pixels_used) == (1 << order, per_pixel, used)
    assert layout.capacity == 4 ** order
    assert layout.pixels_used <= layout.capacity
    assert (layout.pixels_used - 1) * per_pixel < length <= layout.pixels_used * per_pixel or length == 0


def test_layout_chunks_cover_every_byte_once():
    for length in (0, 1, 7, 64, 65, 100, 1000):
        layout = renderer.plan_layout(length, 3)
        covered = []
        for index in range(layout.capacity):
            start, end = layout.chunk(index)
            assert 0 <= start <= end <= length
            if index >= layout.pixels_used:
                assert start == end == length
            covered.extend(range(start, end))
        assert covered == list(range(length))
    with pytest.raises(InputError):
        renderer.plan_layout(10, 2).chunk(16)


@pytest.mark.parametrize("length,order", [(-1, 2), (1.5, 2), (True, 2), (10, -1), (10, renderer.MAX_ORDER + 1), (10, "3")])
def test_layout_rejects_bad_arguments(length, order):
    with pytest.raises(InputError):
        renderer.plan_layout(length, order)


@pytest.mark.parametrize("mode", renderer.MODES)
@pytest.mark.parametrize("order", range(0, 7))
def test_output_dimensions(mode, order):
    data = random_bytes(seeded(order), 300)
    image = _decode(renderer.render_hilbert(data, order, mode))
    assert (image.width, image.height) == (1 << order, 1 << order)
    assert image.chunk_types == ("IHDR", "IDAT", "IEND")


def test_class_mode_known_answer():
    image = _decode(renderer.render_hilbert(b"\x00A\x01\x80", 1, "class"))
    # curve order 1 visits (0, 0), (0, 1), (1, 1), (1, 0)
    assert image.pixel(0, 0) == colormap.CLASS_COLORS[0]
    assert image.pixel(0, 1) == colormap.CLASS_COLORS[1]
    assert image.pixel(1, 1) == colormap.CLASS_COLORS[2]
    assert image.pixel(1, 0) == colormap.CLASS_COLORS[3]


def test_value_mode_places_byte_i_at_curve_position_i():
    image = _decode(renderer.render_hilbert(bytes(range(256)), 4, "value"))
    for index in range(256):
        assert _pixel_at(image, 4, index) == (index, index, index)


@pytest.mark.parametrize("data,expected", [
    (b"\x00\xff", (127, 127, 127)),
    (b"\x0a\x14\x1f", (20, 20, 20)),
    (b"\xff" * 9, (255, 255, 255)),
])
def test_value_mode_averages_each_chunk(data, expected):
    assert _decode(renderer.render_hilbert(data, 0, "value")).pixel(0, 0) == expected


@pytest.mark.parametrize("data,cls", [
    (b"AAB\x00\x00", 1),
    (b"\x00A", 0),
    (b"\x01\x80", 2),
    (b"\x80\x80\x01", 3),
    (b"\x00\x00\x00\x00\x01", 0),
])
def test_class_mode_uses_the_most_common_class(data, cls):
    assert _decode(renderer.render_hilbert(data, 0, "class")).pixel(0, 0) == colormap.CLASS_COLORS[cls]


def test_class_mode_majority_with_many_bytes_per_pixel():
    data = (b"A" * 3 + b"\x90") * 64 + b"\x00" * 256
    image = _decode(renderer.render_hilbert(data, 1, "class"))
    assert [_pixel_at(image, 1, i) for i in range(4)] == [colormap.CLASS_COLORS[1]] * 2 + [colormap.CLASS_COLORS[0]] * 2


def test_entropy_mode_on_constant_data_is_blue():
    image = _decode(renderer.render_hilbert(bytes(1000), 5, "entropy"))
    colours = [_pixel_at(image, 5, i) for i in range(1000)]
    assert set(colours) == {BLUE}


def test_entropy_mode_on_cyclic_data_is_red():
    # every 256-byte window of 0, 1, ..., 255, 0, 1, ... holds each value once: 8 bits/byte
    result = renderer.hilbert_map(bytes(range(256)) * 64, 7, "entropy")
    image = _decode(result.png)
    assert result.window == 256
    assert {_pixel_at(image, 7, i) for i in range(16384)} == {RED}


def test_entropy_mode_separates_structure_from_noise():
    data = bytes(4096) + random_bytes(seeded(1), 4096)
    image = _decode(renderer.render_hilbert(data, 7, "entropy", window=64))
    low = [_pixel_at(image, 7, i) for i in range(0, 4000, 37)]
    high = [_pixel_at(image, 7, i) for i in range(4200, 8192, 37)]
    assert all(colour == BLUE for colour in low)
    assert all(colour[0] > 150 and colour[2] == 0 for colour in high)


def test_entropy_window_grows_to_the_pixel_size_and_shrinks_to_the_data():
    assert renderer.hilbert_map(random_bytes(seeded(2), 5000), 2, "entropy", window=64).window == 313
    assert renderer.hilbert_map(b"abcd", 3, "entropy", window=256).window == 4
    assert renderer.hilbert_map(b"abcd", 3, "class").window == 0


def test_short_data_uses_one_window():
    image = _decode(renderer.render_hilbert(b"\x00\x01", 2, "entropy"))
    assert _pixel_at(image, 2, 0) == _pixel_at(image, 2, 1) == RED  # 1 bit of 1 possible bit


def test_background_and_transparency():
    plain = renderer.hilbert_map(b"\x41" * 10, 2, "class")
    image = _decode(plain.png)
    assert not plain.transparent and image.transparent is None
    assert [_pixel_at(image, 2, i) for i in range(10, 16)] == [MAGENTA] * 6
    clear = renderer.hilbert_map(b"\x41" * 10, 2, "class", transparent_background=True)
    assert clear.transparent and _decode(clear.png).transparent == MAGENTA
    assert _decode(clear.png).chunk_types == ("IHDR", "tRNS", "IDAT", "IEND")
    full = renderer.hilbert_map(b"\x41" * 16, 2, "class", transparent_background=True)
    assert not full.transparent and _decode(full.png).transparent is None
    clash = renderer.hilbert_map(b"\x00" * 10, 2, "class", background=(0, 0, 0), transparent_background=True)
    assert not clash.transparent and _decode(clash.png).transparent is None
    custom = _decode(renderer.render_hilbert(b"A", 1, "class", background=(1, 2, 3)))
    assert _pixel_at(custom, 1, 3) == (1, 2, 3)


def test_empty_data_renders_only_background():
    result = renderer.hilbert_map(b"", 3, "entropy", transparent_background=True)
    image = _decode(result.png)
    assert result.layout.pixels_used == 0 and result.window == 0
    assert set(image.rows()[0]) == {MAGENTA} and image.transparent == MAGENTA


def test_render_hilbert_returns_the_map_png():
    data = random_bytes(seeded(3), 999)
    for mode in renderer.MODES:
        assert renderer.render_hilbert(data, 4, mode) == renderer.hilbert_map(data, 4, mode).png


def test_output_is_deterministic():
    data = random_bytes(seeded(4), 5000)
    for mode in renderer.MODES:
        assert renderer.render_hilbert(data, 5, mode) == renderer.render_hilbert(bytearray(data), 5, mode)


@pytest.mark.parametrize("kwargs", [
    {"mode": "ENTROPY"}, {"mode": ""}, {"mode": None}, {"mode": 1},
    {"order": -1}, {"order": renderer.MAX_ORDER + 1}, {"order": 2.0},
    {"window": 0}, {"window": "256"},
    {"background": (0, 0)}, {"background": (0, 0, 300)}, {"background": "white"},
    {"transparent_background": 1}, {"transparent_background": None},
    {"progress": "no"},
])
def test_bad_arguments_are_rejected(kwargs):
    arguments = {"data": b"abc", "order": 2, "mode": "entropy"}
    arguments.update(kwargs)
    with pytest.raises(InputError):
        renderer.hilbert_map(**arguments)


@pytest.mark.parametrize("data", ["text", None, [1, 2, 3]])
def test_non_bytes_data_is_rejected(data):
    with pytest.raises(InputError):
        renderer.render_hilbert(data, 2, "value")
    with pytest.raises(InputError):
        renderer.render_digraph(data)


@pytest.mark.parametrize("mode", renderer.MODES)
def test_progress_and_cancellation(mode):
    data = random_bytes(seeded(5), 300000)
    calls = []
    renderer.hilbert_map(data, 9, mode, progress=lambda done, total: calls.append((done, total)))
    # one steadily rising figure across reading, computing, painting and encoding
    assert calls[-1] == (renderer.PROGRESS_TOTAL, renderer.PROGRESS_TOTAL)
    assert all(total == renderer.PROGRESS_TOTAL for _, total in calls)
    assert [done for done, _ in calls] == sorted(done for done, _ in calls)
    with pytest.raises(Cancelled):
        renderer.hilbert_map(data, 9, mode, progress=lambda done, total: False)
    with pytest.raises(Cancelled):
        renderer.hilbert_map(random_bytes(seeded(6), 1 << 20), 8, mode, progress=lambda done, total: done < 1000)


def test_largest_order():
    data = random_bytes(seeded(7), 1_500_000)
    result = renderer.hilbert_map(data, renderer.MAX_ORDER, "value")
    image = _decode(result.png)
    assert (image.width, image.height) == (1024, 1024)
    assert result.layout.bytes_per_pixel == 2
    index = 123456
    expected = sum(data[2 * index:2 * index + 2]) // 2
    assert _pixel_at(image, renderer.MAX_ORDER, index) == (expected, expected, expected)


def test_fuzz_hilbert_maps():
    rng = random.Random(42)
    for _ in range(2000):
        size = rng.randint(0, 600)
        data = random_bytes(rng, size) if rng.random() < 0.5 else bytes(rng.choice(b"\x00\x00AB\x01\xff") for _ in range(size))
        order = rng.randint(0, 5)
        mode = rng.choice(renderer.MODES)
        result = renderer.hilbert_map(data, order, mode, window=rng.randint(1, 512))
        image = _decode(result.png)
        side = 1 << order
        assert (image.width, image.height) == (side, side)
        assert result.layout.length == size
        pixels = [pixel for row in image.rows() for pixel in row]
        data_pixels = [pixel for pixel in pixels if pixel != MAGENTA]
        assert len(data_pixels) == result.layout.pixels_used
        if mode == "class":
            assert set(data_pixels) <= set(colormap.CLASS_COLORS)
        elif mode == "value":
            assert all(r == g == b for r, g, b in data_pixels)
        else:
            assert all(r + g + b == 255 and (r == 0 or b == 0) for r, g, b in data_pixels)


def test_digraph_map_known_answers():
    empty = renderer.digraph_map(b"")
    image = _decode(empty.png)
    assert (image.width, image.height) == (256, 256)
    assert (empty.length, empty.pairs, empty.distinct, empty.peak) == (0, 0, 0, 0)
    assert set(image.rgb) == {0}
    single = renderer.digraph_map(b"AB")
    image = _decode(single.png)
    assert (single.length, single.pairs, single.distinct, single.peak) == (2, 1, 1, 1)
    assert image.pixel(0x42, 0x41) == (255, 255, 255)  # column = second byte, row = first byte
    assert image.pixel(0x41, 0x42) == (0, 0, 0)
    assert sum(1 for row in image.rows() for pixel in row if pixel != (0, 0, 0)) == 1


def test_digraph_brightness_follows_the_counts():
    data = b"ab" * 50 + b"cd"
    result = renderer.digraph_map(data)
    image = _decode(result.png)
    assert result.peak == 50 and result.distinct == 4  # ab, ba, bc, cd
    frequent, rare = image.pixel(ord("b"), ord("a")), image.pixel(ord("d"), ord("c"))
    assert frequent == (255, 255, 255)
    assert sum(rare) < sum(frequent) and rare != (0, 0, 0)
    assert renderer.render_digraph(data) == result.png
    assert renderer.render_digraph(bytearray(data)) == result.png


def test_fuzz_digraph_maps():
    rng = random.Random(42)
    for _ in range(300):
        data = random_bytes(rng, rng.randint(0, 300))
        result = renderer.digraph_map(data)
        assert result.pairs == max(0, len(data) - 1)
        image = _decode(result.png)
        lit = {match.start() // 3 for match in re.finditer(rb"[^\x00]", image.rgb)}
        assert lit == {(first << 8) | second for first, second in zip(data, data[1:])}


# -- streaming, sampling and overlays ----------------------------------------------------


class _CountingReader:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def __call__(self, offset, size):
        self.calls.append((offset, size))
        return self.data[offset:offset + size]


@pytest.mark.parametrize("mode", renderer.MODES)
def test_reader_and_buffer_give_identical_maps(mode):
    data = random_bytes(seeded(8), 40000) + bytes(30000)
    reader = _CountingReader(data)
    streamed = renderer.hilbert_map_source(reader, len(data), 6, mode, window=128)
    assert streamed.png == renderer.hilbert_map(data, 6, mode, window=128).png
    assert streamed.bytes_read >= len(data) and not streamed.sampled
    assert len(streamed.canvas) == 64 * 64 * 3


@pytest.mark.parametrize("mode", renderer.MODES)
def test_large_sources_are_sampled_over_their_whole_length(mode):
    data = bytes(50000) + random_bytes(seeded(9), 50000)
    reader = _CountingReader(data)
    result = renderer.hilbert_map_source(reader, len(data), 4, mode, max_bytes=8192)
    # 8192 bytes over 256 pixels is 32 bytes each; entropy samples are lengthened to the 256-byte window
    sample = renderer.MIN_SAMPLED_WINDOW if mode == "entropy" else 32
    assert result.sampled and result.sample == sample and result.budget == 8192
    assert result.samples_lengthened == (mode == "entropy") and not result.read_everything
    assert result.bytes_read <= sample * 256 * 2 and max(offset + size for offset, size in reader.calls) > 90000
    image = _decode(result.png)
    first, last = _pixel_at(image, 4, 0), _pixel_at(image, 4, 255)
    assert first != last  # zeros at the start, random data at the end are both drawn
    if mode == "entropy":
        assert first == BLUE and last[0] > 200 and result.window == 256 and not result.window_shrunk
    unsampled = renderer.hilbert_map_source(reader, len(data), 4, mode, max_bytes=len(data))
    assert not unsampled.sampled and unsampled.sample == 0


def test_reader_errors_are_reported():
    with pytest.raises(InputError):
        renderer.hilbert_map_source("reader", 10, 2, "value")
    with pytest.raises(InputError, match="reader returned"):
        renderer.hilbert_map_source(lambda offset, size: b"x", 10, 2, "value")
    with pytest.raises(InputError):
        renderer.hilbert_map_source(lambda o, s: bytes(s), 10, 2, "value", max_bytes=0)
    with pytest.raises(InputError):
        renderer.hilbert_map(b"abc", 2, "class", blend=1)


def test_class_blending():
    data = (b"\x00" * 49 + b"A" * 51) * 4
    plain = _decode(renderer.render_hilbert(data, 1, "class"))
    mixed = renderer.hilbert_map(data, 1, "class", blend=True)
    assert mixed.blend and not renderer.hilbert_map(data, 1, "value", blend=True).blend
    assert _pixel_at(plain, 1, 0) == colormap.CLASS_COLORS[1]
    assert _pixel_at(_decode(mixed.png), 1, 0) == colormap.blend_class_colors([49, 51, 0, 0, 0])
    single = renderer.hilbert_map(b"\x00A\x01\x80\xff", 3, "class", blend=True)
    assert [_pixel_at(_decode(single.png), 3, i) for i in range(5)] == list(colormap.CLASS_COLORS)


def test_ff_bytes_have_their_own_class_colour():
    image = _decode(renderer.render_hilbert(b"\xff\xfe", 1, "class"))
    assert _pixel_at(image, 1, 0) == (255, 255, 255) and _pixel_at(image, 1, 1) == colormap.CLASS_COLORS[3]


def test_boundaries_are_outlined():
    data = bytes(64) + b"A" * 64
    plain = renderer.hilbert_map(data, 4, "class")
    outlined = renderer.hilbert_map(data, 4, "class", boundaries=[64, 64, 0, 10 ** 6])
    assert outlined.boundaries == 1 and plain.boundaries == 0
    before, after = _decode(plain.png), _decode(outlined.png)
    changed = [(x, y) for y in range(16) for x in range(16) if before.pixel(x, y) != after.pixel(x, y)]
    assert changed
    for x, y in changed:
        index = hilbert.xy2d(16, x, y)
        neighbours = [(x + 1, y), (x, y + 1)]
        assert any(0 <= nx < 16 and 0 <= ny < 16 and (hilbert.xy2d(16, nx, ny) < 64) != (index < 64)
                   and hilbert.xy2d(16, nx, ny) < 128 for nx, ny in neighbours)
        assert after.pixel(x, y) == colormap.outline_rgb(before.pixel(x, y))
    assert renderer.hilbert_map(b"", 2, "class", boundaries=[1]).boundaries == 0


def test_outline_colour_is_never_the_transparent_key():
    data = bytes(64) + b"A" * 64  # 128 of 256 pixels used: background pixels exist
    plain = _decode(renderer.hilbert_map(data, 4, "class").png)
    swatches = {_pixel_at(plain, 4, i) for i in range(128)}
    outlines = {colormap.outline_rgb(colour) for colour in swatches} - swatches
    assert outlines
    clashes = 0
    for key in sorted(outlines):
        result = renderer.hilbert_map(data, 4, "class", boundaries=[64], background=key,
                                      transparent_background=True)
        image = _decode(result.png)
        drawn = {image.pixel(x, y) for y in range(16) for x in range(16)
                 if hilbert.xy2d(16, x, y) < 128}
        if key in drawn:
            clashes += 1
            assert not result.transparent and image.transparent is None
    assert clashes  # at least one outline pixel carried a candidate key
    # without outlines the same background still becomes the transparent key
    key = sorted(outlines)[0]
    free = renderer.hilbert_map(data, 4, "class", background=key, transparent_background=True)
    assert free.transparent and _decode(free.png).transparent == key
    # the default magenta key is unaffected by outlines
    default = renderer.hilbert_map(data, 4, "class", boundaries=[64], transparent_background=True)
    assert default.transparent and _decode(default.png).transparent == MAGENTA


def test_unbacked_ranges_get_their_own_colour():
    data = b"A" * 32 + bytes(32)
    result = renderer.hilbert_map(data, 3, "class", unbacked=[(32, 32), (0, 0)], transparent_background=True)
    image = _decode(result.png)
    assert result.unbacked
    assert [_pixel_at(image, 3, i) for i in (31, 32, 63)] == [colormap.CLASS_COLORS[1], (96, 0, 96), (96, 0, 96)]
    partial = renderer.hilbert_map(bytes(128), 3, "class", unbacked=[(3, 10)])  # 2 bytes per pixel
    pixels = [_pixel_at(_decode(partial.png), 3, i) for i in range(8)]
    assert pixels[1] == (0, 0, 0) and pixels[2:6] == [(96, 0, 96)] * 4 and pixels[6] == (0, 0, 0)
    clash = renderer.hilbert_map(b"A" * 8, 3, "class", unbacked=[(0, 4)], background=(96, 0, 96),
                                 transparent_background=True)
    assert not clash.transparent


def test_marker_draws_a_crosshair():
    data = bytes(4096)
    result = renderer.hilbert_map(data, 6, "value", marker=2000)
    x, y = hilbert.d2xy(64, 2000)
    assert result.marker == (x, y)
    image = _decode(result.png)
    assert image.pixel(x, y) == (0, 0, 0)  # the marked pixel itself stays visible
    yellow = {(px, py) for py in range(64) for px in range(64) if image.pixel(px, py) == renderer.MARKER_COLOR}
    assert (x + 2, y) in yellow or (x - 2, y) in yellow
    assert len(yellow) > 8
    with pytest.raises(InputError):
        renderer.hilbert_map(data, 6, "value", marker=4096)
    assert renderer.hilbert_map(b"", 2, "value", marker=0).marker is None
    corner = renderer.hilbert_map(bytes(16), 2, "value", marker=0)
    assert corner.marker == (0, 0)


def test_crop():
    canvas = bytes(range(48))  # 4 x 4 pixels
    assert renderer.crop(canvas, 4, 1, 1, 2, 2) == bytes(range(15, 21)) + bytes(range(27, 33))
    assert renderer.crop(canvas, 4, 0, 0, 4, 4) == canvas
    for args in ((canvas, 3, 0, 0, 1, 1), (canvas, 4, 4, 0, 1, 1), (canvas, 4, 3, 0, 2, 1), (canvas, 4, 0, 0, 0, 1)):
        with pytest.raises(InputError):
            renderer.crop(*args)


def test_digraph_from_a_reader_and_sampling():
    data = random_bytes(seeded(10), 300000)
    reader = _CountingReader(data)
    full = renderer.digraph_map_source(reader, len(data))
    assert full.png == renderer.digraph_map(data).png and full.pairs == len(data) - 1 and not full.sampled
    sampled = renderer.digraph_map_source(_CountingReader(data), len(data), max_bytes=65536)
    assert sampled.sampled and sampled.bytes_read == 65536 and sampled.pairs == 65536 - 16
    assert len(full.top) == 10 and full.top[0][2] == full.peak
    tiny = renderer.digraph_map_source(lambda o, s: bytes(s), 100, max_bytes=8)
    assert tiny.sampled and tiny.bytes_read == 8
    with pytest.raises(Cancelled):
        renderer.digraph_map_source(reader, len(data), progress=lambda d, t: False)
    with pytest.raises(Cancelled):
        renderer.digraph_map_source(reader, len(data), max_bytes=4096, progress=lambda d, t: False)


# -- sampled entropy windows -------------------------------------------------------------


_ALL_BYTES = bytes(range(256))


def _entropy_reds(result):
    image = _decode(result.png)
    return [_pixel_at(image, result.layout.order, index)[0] for index in range(result.layout.pixels_used)]


@pytest.mark.parametrize("budget", [4096, 16384])
def test_tiny_samples_never_turn_random_data_blue_or_text_red(budget):
    # 8 bytes per pixel: a budget of 4096 (or 16384) bytes would give 1-byte (4-byte) samples, whose
    # entropy is always 0 (nearly always "random"); the 256-byte window is kept and every byte read
    data = random_bytes(seeded(21), 16384) + (b"text " * 4000)[:16384]
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 6, "entropy", max_bytes=budget)
    assert result.layout.bytes_per_pixel == 8
    assert not result.sampled and result.sample == 0 and result.read_everything
    assert result.window == 256 and result.requested_window == 256 and not result.window_shrunk
    assert result.bytes_read >= len(data)
    reds = _entropy_reds(result)
    half = len(reds) // 2
    assert min(reds[:half - 32]) > 200  # random data is red (windows near the middle reach the text)
    assert max(reds[half + 32:]) < 128  # ASCII text is not
    assert result.png == renderer.hilbert_map(data, 6, "entropy").png


def test_sampled_entropy_reads_at_least_the_window_per_pixel():
    data = random_bytes(seeded(22), 1 << 19) + (b"text " * 110000)[:1 << 19]  # 4096 bytes per pixel
    reader = _CountingReader(data)
    result = renderer.hilbert_map_source(reader, len(data), 4, "entropy", max_bytes=4096)
    assert result.sampled and result.sample == result.window == renderer.MIN_SAMPLED_WINDOW
    assert result.samples_lengthened and not result.window_shrunk and not result.read_everything
    assert result.bytes_read == 256 * 256  # one 256-byte window per pixel, more than the 4096-byte budget
    assert all(size <= 256 for _, size in reader.calls)
    reds = _entropy_reds(result)
    assert min(reds[:128]) > 200 and max(reds[128:]) < 128


def test_a_short_configured_window_is_the_sampling_floor():
    data = random_bytes(seeded(23), 1 << 18)  # 1024 bytes per pixel
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "entropy", window=64, max_bytes=4096)
    assert result.sampled and result.sample == result.window == 64 and result.requested_window == 64
    assert result.samples_lengthened and not result.window_shrunk
    assert min(_entropy_reds(result)) > 200
    # a generous budget gives samples longer than the floor, without lengthening
    roomy = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "entropy", window=64,
                                        max_bytes=1 << 17)
    assert roomy.sampled and roomy.sample == 512 and not roomy.samples_lengthened


def test_long_windows_may_shrink_and_say_so():
    data = random_bytes(seeded(24), 1 << 20)  # 4096 bytes per pixel
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "entropy", window=4096,
                                         max_bytes=1 << 16)
    assert result.sampled and result.window == 256 and result.requested_window == 4096 and result.window_shrunk
    assert not result.samples_lengthened  # 65536 / 256 pixels is exactly 256 bytes
    assert min(_entropy_reds(result)) > 200
    full = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "entropy", window=4096)
    assert not full.sampled and full.window == 4096 and not full.window_shrunk and full.budget is None


def test_short_inputs_are_one_window_without_a_warning():
    result = renderer.hilbert_map(bytes(100), 3, "entropy")
    assert result.window == 100 and result.requested_window == 256 and not result.window_shrunk
    assert renderer.hilbert_map(bytes(100), 3, "class").requested_window == 0


def test_pixels_of_one_byte_are_read_whole_whatever_the_budget():
    data = bytes(range(200))
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "value", max_bytes=100)
    assert not result.sampled and result.read_everything and result.bytes_read == 200
    assert result.png == renderer.hilbert_map(data, 4, "value").png


def test_windows_longer_than_the_maximum_come_from_the_middle_of_the_chunk(monkeypatch):
    monkeypatch.setattr(renderer, "MAX_WINDOW", 1024)
    # one pixel of 4096 bytes: all byte values at both ends, zeros in the middle
    data = _ALL_BYTES * 6 + bytes(1024) + _ALL_BYTES * 6
    result = renderer.hilbert_map(data, 0, "entropy", window=256)
    assert result.window == 1024 and result.layout.bytes_per_pixel == 4096
    assert _decode(result.png).pixel(0, 0) == BLUE  # bytes [1536, 2560): zeros only


# -- class and value windows longer than one read ---------------------------------------------

_MIB = 1 << 20


def _class_reference(piece, blend):
    """Swatch of a class-mode pixel computed from the whole window at once."""
    classes = piece.translate(entropy.CLASS_TABLE)
    counts = tuple(classes.count(bytes((cls,))) for cls in range(entropy.CLASS_COUNT))
    if blend:
        return tuple(colormap.blend_class_colors(counts))
    best = max(range(entropy.CLASS_COUNT), key=lambda cls: (counts[cls], -cls))  # ties go to the lower class
    return tuple(colormap.CLASS_COLORS[best])


def _window_reference(piece, mode, blend):
    if mode == "class":
        return _class_reference(piece, blend)
    return tuple(colormap.value_to_rgb(sum(piece) // len(piece)))


def _canvas_pixel(result, index):
    side = result.layout.side
    x, y = hilbert.d2xy(side, index)
    offset = (y * side + x) * 3
    return tuple(result.canvas[offset:offset + 3])


def _four_large_pixels():
    """20 MiB: four 5 MiB pixels at order 1, each with a different class mix and mean."""
    part = 5 * _MIB
    return (
        bytes(range(256)) * (part // 256)
        + (b"Hello, World! " * (part // 14 + 1))[:part]
        + bytes(part - 1000) + b"\xff" * 1000
        + b"\xff" * (3 * _MIB) + b"\x01" * (2 * _MIB)
    )


@pytest.mark.parametrize("mode,blend", [("class", False), ("class", True), ("value", False)])
def test_class_and_value_windows_longer_than_a_read_are_streamed(mode, blend):
    data = _four_large_pixels()
    reader = _CountingReader(data)
    result = renderer.hilbert_map_source(reader, len(data), 1, mode, blend=blend)
    assert result.layout.bytes_per_pixel == 5 * _MIB and result.layout.pixels_used == 4
    assert not result.sampled and result.bytes_read == len(data)
    assert max(size for _, size in reader.calls) <= renderer.DEFAULT_CHUNK
    part = result.layout.bytes_per_pixel
    expected = [_window_reference(data[index * part:(index + 1) * part], mode, blend) for index in range(4)]
    assert [_canvas_pixel(result, index) for index in range(4)] == expected
    assert len(set(expected)) > 1  # the pixels really differ


@pytest.mark.parametrize("mode,blend", [("class", False), ("class", True), ("value", False)])
def test_sampled_windows_longer_than_a_read_are_streamed(monkeypatch, mode, blend):
    data = random_bytes(seeded(31), 1 << 19) + (b"text " * 110000)[:1 << 19]  # 256 KiB per pixel at order 1
    budget = 4 * 100000
    whole = renderer.hilbert_map_source(bytes_reader(data), len(data), 1, mode, blend=blend, max_bytes=budget)
    monkeypatch.setattr(renderer, "DEFAULT_CHUNK", 1 << 16)
    reader = _CountingReader(data)
    result = renderer.hilbert_map_source(reader, len(data), 1, mode, blend=blend, max_bytes=budget)
    assert result.sampled and result.sample == 100000 > renderer.DEFAULT_CHUNK
    assert max(size for _, size in reader.calls) <= renderer.DEFAULT_CHUNK
    assert result.bytes_read == whole.bytes_read == budget
    assert result.canvas == whole.canvas and result.png == whole.png
    part = result.layout.bytes_per_pixel
    starts = [index * part + (part - result.sample) // 2 for index in range(4)]
    expected = [_window_reference(data[start:start + result.sample], mode, blend) for start in starts]
    assert [_canvas_pixel(result, index) for index in range(4)] == expected


def test_streamed_windows_report_progress_and_can_be_cancelled(monkeypatch):
    monkeypatch.setattr(renderer, "DEFAULT_CHUNK", 1 << 12)
    data = bytes(range(256)) * 256  # 16 KiB per pixel at order 1
    calls = []
    renderer.hilbert_map_source(bytes_reader(data), len(data), 1, "value",
                                progress=lambda done, total: calls.append((done, total)))
    assert calls and [done for done, _ in calls] == sorted(done for done, _ in calls)
    assert calls[-1] == (renderer.PROGRESS_TOTAL, renderer.PROGRESS_TOTAL)
    seen = []

    def stop_on_the_second_piece(done, total):
        seen.append(done)
        return len(seen) < 2

    with pytest.raises(Cancelled):
        renderer.hilbert_map_source(bytes_reader(data), len(data), 1, "class", progress=stop_on_the_second_piece)
    assert len(seen) == 2


def test_entropy_colours_compute_the_random_expectation_once_per_map(monkeypatch):
    calls = []
    original_expected = renderer.expected_random_entropy

    def counting(length):
        calls.append(length)
        return original_expected(length)

    checked = []
    original_relative = renderer.relative_entropy

    def checking(value, length, *, expected=None):
        result = original_relative(value, length, expected=expected)
        # the colour is exactly what the uncached computation gives
        assert expected is not None and result == original_relative(value, length)
        checked.append(value)
        return result

    monkeypatch.setattr(renderer, "expected_random_entropy", counting)
    monkeypatch.setattr(renderer, "relative_entropy", checking)
    data = random_bytes(seeded(32), 20000) + bytes(5000) + (b"text " * 2000)
    result = renderer.hilbert_map(data, 5, "entropy")
    assert calls == [result.window] and len(set(checked)) > 3
    calls.clear()
    renderer.hilbert_map(data, 5, "class")
    assert calls == []
