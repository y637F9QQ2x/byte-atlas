from __future__ import annotations

import math
import random

import pytest

from byte_atlas.core import colormap
from byte_atlas.core.errors import InputError

SAMPLES = [i / 1000 for i in range(1001)]


@pytest.mark.parametrize("value,expected", [
    (0.0, (0, 0, 255)),
    (0.25, (0, 128, 127)),
    (0.5, (0, 255, 0)),
    (0.75, (128, 127, 0)),
    (1.0, (255, 0, 0)),
    (0, (0, 0, 255)),
    (1, (255, 0, 0)),
])
def test_entropy_ramp_anchor_points(value, expected):
    assert colormap.entropy_to_rgb(value) == expected


def test_entropy_ramp_is_a_two_segment_blend():
    previous = colormap.entropy_to_rgb(0.0)
    for value in SAMPLES:
        r, g, b = colormap.entropy_to_rgb(value)
        assert r + g + b == 255
        assert (r == 0) if value <= 0.5 else (b == 0)
        assert r >= previous[0] and b <= previous[2]
        if value <= 0.5:
            assert g >= previous[1]
        else:
            assert g <= previous[1]
        previous = (r, g, b)


@pytest.mark.parametrize("value,expected", [
    (-1.0, (0, 0, 255)),
    (-math.inf, (0, 0, 255)),
    (math.nan, (0, 0, 255)),
    (1.5, (255, 0, 0)),
    (math.inf, (255, 0, 0)),
    (10 ** 400, (255, 0, 0)),
    (-(10 ** 400), (0, 0, 255)),
])
def test_entropy_ramp_clamps_out_of_range_input(value, expected):
    assert colormap.entropy_to_rgb(value) == expected


@pytest.mark.parametrize("value", ["0.5", None, True, [0.5], complex(0.5, 0)])
def test_entropy_ramp_rejects_non_numbers(value):
    with pytest.raises(InputError):
        colormap.entropy_to_rgb(value)
    with pytest.raises(InputError):
        colormap.heat_to_rgb(value)


def test_class_colours_are_distinct_black_blue_green_red_white():
    colours = [colormap.class_to_rgb(cls) for cls in range(5)]
    assert colours == [(0, 0, 0), (40, 100, 220), (40, 160, 70), (210, 40, 40), (255, 255, 255)]
    assert len(set(colours)) == 5
    assert tuple(colours) == colormap.CLASS_COLORS
    blue, green, red = colours[1:4]
    assert blue[2] == max(blue) and green[1] == max(green) and red[0] == max(red)


@pytest.mark.parametrize("cls", [-1, 5, True, 1.0, "1", None])
def test_class_colours_reject_bad_classes(cls):
    with pytest.raises(InputError):
        colormap.class_to_rgb(cls)


def test_value_ramp_is_grey():
    assert [colormap.value_to_rgb(v) for v in (0, 1, 128, 255)] == [(0, 0, 0), (1, 1, 1), (128, 128, 128), (255, 255, 255)]
    for bad in (-1, 256, 3.0, False):
        with pytest.raises(InputError):
            colormap.value_to_rgb(bad)


def test_heat_ramp():
    assert colormap.heat_to_rgb(0.0) == (0, 0, 0)
    assert colormap.heat_to_rgb(1 / 3) == (255, 0, 0)
    assert colormap.heat_to_rgb(2 / 3) == (255, 255, 0)
    assert colormap.heat_to_rgb(1.0) == (255, 255, 255)
    assert colormap.heat_to_rgb(math.nan) == (0, 0, 0)
    assert colormap.heat_to_rgb(7) == (255, 255, 255)
    previous = (0, 0, 0)
    for value in SAMPLES:
        colour = colormap.heat_to_rgb(value)
        assert colour[0] >= colour[1] >= colour[2]
        assert all(now >= before for now, before in zip(colour, previous))
        previous = colour


def test_hex_colour():
    assert colormap.hex_color((255, 0, 128)) == "#ff0080"
    assert colormap.hex_color([1, 2, 3]) == "#010203"
    for bad in ((256, 0, 0), (0, 0), "red", None, (0, 0, -1), (0.0, 0, 0)):
        with pytest.raises(InputError):
            colormap.hex_color(bad)


def test_no_palette_produces_the_magenta_background():
    magenta = (255, 0, 255)
    assert all(colormap.entropy_to_rgb(v) != magenta for v in SAMPLES)
    assert all(colormap.heat_to_rgb(v) != magenta for v in SAMPLES)
    assert all(colormap.value_to_rgb(v) != magenta for v in range(256))
    assert magenta not in colormap.CLASS_COLORS


def test_fuzz_colour_maps_always_return_valid_triples():
    rng = random.Random(42)
    for _ in range(3000):
        value = rng.uniform(-2.0, 3.0)
        for colour in (colormap.entropy_to_rgb(value), colormap.heat_to_rgb(value)):
            assert isinstance(colour, tuple) and len(colour) == 3
            assert all(isinstance(c, int) and 0 <= c <= 255 for c in colour)


def test_unbacked_colour_is_outside_every_palette():
    assert colormap.UNBACKED_COLOR == (96, 0, 96)
    assert all(colormap.entropy_to_rgb(v) != colormap.UNBACKED_COLOR for v in SAMPLES)
    assert all(colormap.heat_to_rgb(v) != colormap.UNBACKED_COLOR for v in SAMPLES)
    assert colormap.UNBACKED_COLOR not in colormap.CLASS_COLORS
    # the documented reason no class blend can produce it
    assert all(green >= 0.19 * red for red, green, _ in colormap.CLASS_COLORS)
    rng = random.Random(11)
    for _ in range(5000):
        counts = [rng.choice((0, 0, 1, 2, 5, 50, 1000)) for _ in range(5)]
        assert colormap.blend_class_colors(counts) != colormap.UNBACKED_COLOR, counts


def test_blend_class_colors():
    assert colormap.blend_class_colors([1, 0, 0, 0, 0]) == (0, 0, 0)
    assert colormap.blend_class_colors([0, 0, 0, 0, 9]) == (255, 255, 255)
    assert colormap.blend_class_colors([0, 0, 0, 0, 0]) == (0, 0, 0)
    # (51 * (40, 100, 220) + 50) // 100 and ((40, 100, 220) + (40, 160, 70) + 1) // 2, rounding half up
    assert colormap.blend_class_colors([49, 51, 0, 0, 0]) == (20, 51, 112)
    assert colormap.blend_class_colors((0, 1, 1, 0, 0)) == (40, 130, 145)
    for bad in ([1, 2, 3, 4], "abcde", None, [1, 2, 3, 4, -1], [1.0, 0, 0, 0, 0]):
        with pytest.raises(InputError):
            colormap.blend_class_colors(bad)


def test_outline_colour_contrasts_and_never_hits_the_background_key():
    assert colormap.outline_rgb((0, 0, 0)) == (153, 153, 153)
    assert colormap.outline_rgb((255, 255, 255)) == (102, 102, 102)
    assert colormap.outline_rgb((0, 0, 255)) == (153, 153, 255)
    rng = random.Random(7)
    for _ in range(5000):
        colour = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        out = colormap.outline_rgb(colour)
        assert out != (255, 0, 255) and out != colour
    with pytest.raises(InputError):
        colormap.outline_rgb((0, 0))
