from __future__ import annotations

import pytest

from byte_atlas.core import png_reader, profile
from byte_atlas.core.errors import InputError


def test_columns_collect_range_and_weighted_mean():
    chart = profile.EntropyProfile(4096, width=4)
    chart.add(0, 512, 2.0)
    chart.add(512, 512, 6.0)
    chart.add(1024, 1024, 8.0)  # spans one column exactly
    chart.add(2048, 2048, 4.0)  # spans two columns
    chart.add(100, 0, 1.0)  # empty: ignored
    chart.add(0, 10, 9.0)  # impossible entropy: ignored
    assert chart.columns() == [(2.0, 4.0, 6.0), (8.0, 8.0, 8.0), (4.0, 4.0, 4.0), (4.0, 4.0, 4.0)]
    assert chart.column(-5) == 0 and chart.column(10 ** 9) == 3
    sparse = profile.EntropyProfile(100, width=10)
    sparse.add(0, 5, 1.0)
    assert sparse.columns()[0] == (1.0, 1.0, 1.0) and sparse.columns()[5] is None


def test_width_shrinks_to_the_length():
    assert profile.EntropyProfile(10).width == 10
    assert profile.EntropyProfile(0).width == 1
    assert profile.EntropyProfile(10 ** 9).width == profile.DEFAULT_WIDTH
    with pytest.raises(InputError):
        profile.EntropyProfile(-1)
    with pytest.raises(InputError):
        profile.EntropyProfile(10, width=profile.MAX_WIDTH + 1)


def test_render_profile_draws_axes_threshold_and_boundaries():
    chart = profile.EntropyProfile(800, width=8)
    for index in range(8):
        chart.add(index * 100, 100, float(index))
    image = profile.render_profile(chart, threshold=7.0, boundaries=[400, 0, 9999], height=81)
    png = png_reader.read_png(image.png)
    assert (png.width, png.height) == (image.width, image.height) == (8, 81)
    row = profile._y(7.0, 81)
    assert row == 10
    assert png.pixel(0, row) == (220, 0, 0)  # dashed threshold line at 7 bits per byte
    assert png.pixel(7, row) == (220, 0, 0)  # drawn over the mean line of the last column
    assert png.pixel(4, row) == (150, 150, 150)  # a gap in the dashes shows the boundary at offset 400
    assert png.pixel(4, 1) == (150, 150, 150)
    assert png.pixel(1, profile._y(1.0, 81)) == (20, 20, 20)  # mean line
    assert png.pixel(0, profile._y(4.0, 81)) == (225, 225, 225)  # grid line at 4 bits


def test_render_profile_marks_columns_without_data_and_checks_arguments():
    chart = profile.EntropyProfile(100, width=4)
    image = png_reader.read_png(profile.render_profile(chart, threshold=99.0).png)
    assert image.pixel(0, 0) == (245, 245, 245)
    with pytest.raises(InputError):
        profile.render_profile("chart")
    with pytest.raises(InputError):
        profile.render_profile(chart, height=4)
    with pytest.raises(InputError):
        profile.render_profile(chart, threshold="7")


def test_tick_offsets():
    assert profile.tick_offsets(800, 4) == [(0.0, 0), (0.25, 200), (0.5, 400), (0.75, 600), (1.0, 800)]
    assert len(profile.tick_offsets(10)) == 9
    with pytest.raises(InputError):
        profile.tick_offsets(10, 0)


def test_render_profile_without_a_threshold():
    chart = profile.EntropyProfile(10, width=10)
    chart.add(0, 10, 8.0)
    image = png_reader.read_png(profile.render_profile(chart, height=16).png)
    assert all(image.pixel(x, profile._y(8.0, 16)) == (20, 20, 20) for x in range(10))
