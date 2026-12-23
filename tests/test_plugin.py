from __future__ import annotations

import base64
import json
import os
import re
import stat

import pytest
from _support import random_bytes, seeded

from byte_atlas import bn_adapter as adapter
from byte_atlas.core import hilbert, png_reader, renderer
from byte_atlas.core.errors import InputError


def _pngs_from_html(html_text):
    return [base64.b64decode(match) for match in re.findall(r'src="data:image/png;base64,([A-Za-z0-9+/=]+)"', html_text)]


def _view(bn, size=3000, **kwargs):
    rng = seeded(size)
    data = bytes(size // 2) + random_bytes(rng, size - size // 2)
    kwargs.setdefault("filename", "/samples/sample.exe")
    return bn.BinaryView(data, 0x400000, **kwargs)


def _set(bn, key, value):
    settings = bn.Settings()
    if isinstance(value, bool):
        assert settings.set_bool(key, value)
    elif isinstance(value, str):
        assert settings.set_string(key, value)
    elif isinstance(value, float):
        assert settings.set_double(key, value)
    else:
        assert settings.set_integer(key, value)


def _messages(bn):
    return [text for _, text, _ in bn.MESSAGES]


@pytest.fixture(autouse=True)
def _forget_images():
    from byte_atlas import plugin as module

    module._LAST.clear()
    yield
    module._LAST.clear()


# -- settings -----------------------------------------------------------------


def test_every_setting_registers_cleanly(plugin, bn):
    assert bn.Settings.groups == {"byte_atlas": "Byte Atlas"}
    assert plugin.GROUP == "byte_atlas" and plugin.LEGACY_GROUP == "byteatlas"
    assert set(bn.Settings.schema) == {key for key, _ in plugin.SETTINGS}
    assert bn.Settings.rejected == []
    for key, properties in plugin.SETTINGS:
        assert key.startswith("byte_atlas.")
        assert json.loads(json.dumps(properties)) == bn.Settings.schema[key]


def test_every_setting_names_its_1_0_0_key_as_an_alias(plugin):
    expected = {
        f"byte_atlas.{name}": f"byteatlas.{name}"
        for name in ("hilbertOrder", "entropyWindow", "source", "maxBytes", "includeUnbacked", "drawBoundaries",
                     "classBlend", "saveImages", "regionBlockSize", "regionThreshold", "regionMergeGap",
                     "regionLimit", "annotateTags")
    }
    assert dict(plugin.LEGACY_KEYS) == expected
    assert {key: properties["aliases"] for key, properties in plugin.SETTINGS} == {
        key: [old] for key, old in expected.items()
    }
    with pytest.raises(TypeError):
        plugin.LEGACY_KEYS["byte_atlas.source"] = "x"


def test_settings_saved_by_byte_atlas_1_0_0_carry_over(plugin, bn):
    # A settings store written by 1.0.0 holds the old keys only.
    old = {"byteatlas.hilbertOrder": 6, "byteatlas.entropyWindow": 512, "byteatlas.source": "view",
           "byteatlas.maxBytes": 1 << 20, "byteatlas.saveImages": True, "byteatlas.regionBlockSize": 4096,
           "byteatlas.regionThreshold": 6.5, "byteatlas.regionLimit": 50, "byteatlas.regionMergeGap": 3,
           "byteatlas.annotateTags": False, "byteatlas.includeUnbacked": True, "byteatlas.drawBoundaries": False,
           "byteatlas.classBlend": True}
    assert set(old) == set(plugin.LEGACY_KEYS.values())
    assert all(bn.Settings().contains(key) for key in old)  # each old key is an alias of a registered setting
    bn.Settings.values.update(old)
    expected = plugin.Config(6, 512, "view", 1 << 20, True, 4096, 6.5, 50, 3, False, True, False, True)
    assert plugin.load_config() == expected
    # full registration, then a second one (another import of the plugin), changes nothing
    assert plugin.register() is True
    assert plugin.register() is False
    assert bn.Settings.rejected == []
    assert plugin.load_config() == expected
    # a value saved under the new key takes precedence over the old one
    _set(bn, "byte_atlas.hilbertOrder", 4)
    _set(bn, "byte_atlas.source", "file")
    assert (plugin.load_config().order, plugin.load_config().source) == (4, "file")
    # out-of-range old values are clamped like new ones
    bn.Settings.values["byteatlas.regionLimit"] = -5
    assert plugin.load_config().region_limit == 1


def test_defaults_match_the_config_defaults(plugin):
    assert plugin.load_config() == plugin.Config()
    config = plugin.Config()
    assert (config.order, config.window, config.source, config.max_bytes) == (9, 256, "file", 64 * 1024 * 1024)
    assert (config.region_block, config.region_threshold, config.region_limit) == (1024, 7.2, 1000)
    assert config.save_images is False
    assert (config.region_merge_gap, config.annotate_tags, config.include_unbacked) == (0, True, False)
    assert (config.draw_boundaries, config.class_blend) == (True, False)


def test_custom_settings_are_read(plugin, bn):
    for key, value in (("byte_atlas.hilbertOrder", 4), ("byte_atlas.entropyWindow", 64), ("byte_atlas.source", "view"),
                       ("byte_atlas.maxBytes", 8192), ("byte_atlas.saveImages", True), ("byte_atlas.regionBlockSize", 256),
                       ("byte_atlas.regionThreshold", 6.25), ("byte_atlas.regionLimit", 3)):
        _set(bn, key, value)
    assert plugin.load_config() == plugin.Config(4, 64, "view", 8192, True, 256, 6.25, 3)
    for key, value in (("byte_atlas.regionMergeGap", 2), ("byte_atlas.annotateTags", False),
                       ("byte_atlas.includeUnbacked", True), ("byte_atlas.drawBoundaries", False),
                       ("byte_atlas.classBlend", True)):
        _set(bn, key, value)
    assert plugin.load_config() == plugin.Config(4, 64, "view", 8192, True, 256, 6.25, 3, 2, False, True, False, True)


def test_out_of_range_settings_are_clamped(plugin, bn):
    for key, value in (("byte_atlas.hilbertOrder", 99), ("byte_atlas.entropyWindow", 1), ("byte_atlas.maxBytes", 0),
                       ("byte_atlas.regionThreshold", 9.5), ("byte_atlas.regionLimit", -4), ("byte_atlas.source", "disk"),
                       ("byte_atlas.regionMergeGap", 1000)):
        _set(bn, key, value)
    config = plugin.load_config()
    assert (config.order, config.window, config.max_bytes) == (10, 16, 4096)
    assert (config.region_threshold, config.region_limit, config.source) == (8.0, 1, "file")
    assert config.region_merge_gap == 64


def test_broken_settings_fall_back_to_defaults(plugin, bn, monkeypatch):
    bn.Settings.values["byte_atlas.hilbertOrder"] = float("nan")

    def explode(self, key, resource=None):
        raise RuntimeError("settings backend unavailable")

    assert plugin.load_config().order == 9
    monkeypatch.setattr(bn.Settings, "get_double", explode)
    monkeypatch.setattr(bn.Settings, "get_string", explode)
    monkeypatch.setattr(bn.Settings, "get_bool", explode)
    assert plugin.load_config() == plugin.Config()


def test_unregistered_settings_give_defaults(bn):
    from byte_atlas import plugin as module

    assert not bn.Settings.schema
    assert module.load_config() == module.Config()


def test_settings_descriptions_explain_the_relative_threshold(plugin):
    properties = dict(plugin.SETTINGS)
    threshold = properties["byte_atlas.regionThreshold"]["description"]
    assert "random data scores 8.0 at any block size" in threshold and "7.2 in 256-byte blocks" in threshold
    assert "samples" in properties["byte_atlas.maxBytes"]["description"]


# -- Hilbert maps ---------------------------------------------------------------


@pytest.mark.parametrize("mode", renderer.MODES)
def test_hilbert_map_of_the_file(plugin, bn, mode):
    _set(bn, "byte_atlas.hilbertOrder", 5)
    bv = _view(bn, raw=b"MZ" + random_bytes(seeded(1), 2000))
    job = plugin.render_hilbert_map(bv, mode)
    assert job.outcome == "done" and job.finished
    ((kind, title, html_text, text),) = bv.reports
    assert kind == "html" and title.startswith("Byte Atlas: ") and title.endswith(" map - sample.exe")
    image = png_reader.read_png(plugin.last_image(bv).png)
    assert (image.width, image.height) == (32, 32)
    assert image.transparent == renderer.BACKGROUND  # 2002 bytes leave part of the 1024 pixels empty
    assert 'file "sample.exe"' in text and "2,002 bytes" in text
    assert "transparent (they show the report background)" in text
    assert any("(100%)" in line for line in job.progress_history)
    percents = [int(re.search(r"\((\d+)%\)", line).group(1)) for line in job.progress_history]
    assert percents == sorted(percents)  # one rising figure, never back to 0%
    tiles = _pngs_from_html(html_text)
    assert len(tiles) == 16 * 16 and png_reader.read_png(tiles[0]).width == 2
    assert html_text.count('href="binaryninja://?expr=') >= 1


def test_hilbert_map_tiles_link_to_mapped_addresses(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    raw = bytes(0x100) + random_bytes(seeded(3), 0x700)
    bv = bn.BinaryView(segments=[(0x401000, raw[0x100:], 0x100)], raw=raw, filename="pe.exe",
                       sections=[bn.Section(".text", 0x401000, 0x700)])
    plugin.render_hilbert_map(bv, "entropy")
    _, title, html_text, text = bv.reports[0]
    assert title == "Byte Atlas: entropy map - pe.exe"
    assert 'href="binaryninja://?expr=0x401000"' in html_text  # the tile holding the start of .text
    assert "click to go to 0x401000" in html_text
    assert "not mapped (headers)" in text and ".text" in text
    assert "[0x100, 0x800)" in text and "[0x401000, 0x401700)" in text
    assert "1 section or segment boundary is outlined" in text


def test_hilbert_map_of_the_mapped_view(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    _set(bn, "byte_atlas.source", "view")
    bv = bn.BinaryView(segments=[(0x2000, b"B" * 100), (0x1000, b"\x00" * 100)], filename="fw.bin", raw=b"ignored")
    job = plugin.render_hilbert_map(bv, "class")
    assert job.outcome == "done"
    _, _, html_text, text = bv.reports[0]
    assert 'mapped segments of "fw.bin"' in text and "200 bytes" in text
    image = png_reader.read_png(plugin.last_image(bv).png)
    assert image.pixel(0, 0) == (0, 0, 0)  # the zero-filled segment at 0x1000 comes first
    assert "[0x2000, 0x2064)" in text and "address gaps between them (1)" in text


def test_zero_fill_is_drawn_in_its_own_colour_when_included(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    _set(bn, "byte_atlas.source", "view")
    bv = bn.BinaryView(segments=[(0x1000, b"\x41" * 64, 0, 256)], raw=b"\x41" * 64)
    plugin.render_hilbert_map(bv, "class")
    assert "zero-fill memory" in bv.reports[0][3] and "64 bytes" in bv.reports[0][3]
    _set(bn, "byte_atlas.includeUnbacked", True)
    plugin.render_hilbert_map(bv, "class")
    image = png_reader.read_png(plugin.last_image(bv).png)
    x, y = hilbert.d2xy(16, 200)
    assert image.pixel(x, y) == (96, 0, 96)
    assert "(.bss)" in bv.reports[1][3]


def test_hilbert_map_of_a_selection(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    bv = _view(bn, raw=b"raw")
    job = plugin._selection_value(bv, 0x400010, 0x40)
    assert job.outcome == "done"
    _, title, html_text, text = bv.reports[0]
    assert title == "Byte Atlas: byte value map - sample.exe [0x400010, 0x400050)"
    assert 'selection [0x400010, 0x400050) of "sample.exe"' in text
    image = png_reader.read_png(plugin.last_image(bv).png)
    assert (image.width, image.height) == (8, 8)


def test_selection_across_a_gap_keeps_both_sides(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    bv = bn.BinaryView(segments=[(0x1000, b"a" * 16), (0x3000, b"b" * 16)], filename="gap.bin")
    plugin._selection_class(bv, 0x1008, 0x2010)
    text = bv.reports[0][3]
    assert "24 bytes" in text and "8,184 bytes of the selection are not in any segment and were skipped." in text


def test_large_sources_are_sampled_across_their_whole_length(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    _set(bn, "byte_atlas.maxBytes", 4096)
    raw = bytes(6000) + random_bytes(seeded(2), 6000)
    bv = _view(bn, raw=raw)
    plugin.render_hilbert_map(bv, "class")
    text = bv.reports[0][3]
    assert "12,000 bytes (11.7 KiB)" in text and "evenly spaced samples of 64 bytes per pixel" in text
    assert "every pixel was computed from 64 bytes in the middle of its chunk" in text
    # 188 bytes per pixel: a 256-byte entropy sample would hold whole chunks, so the entropy map reads them all
    plugin.render_hilbert_map(bv, "entropy")
    text = bv.reports[1][3]
    assert "more than byte_atlas.maxBytes (4,096), but samples that fit it would have been shorter" in text
    assert re.search(r"^Bytes read +12,000 bytes \(11\.7 KiB\) \(every byte\)$", text, re.M)
    assert re.search(r"^Entropy window +256 bytes$", text, re.M)
    image = png_reader.read_png(plugin.last_image(bv).png)
    last = hilbert.d2xy(8, 63)
    assert image.pixel(*last)[0] > 200  # the random end of the file is drawn, not cut off
    plugin.render_digraph_map(bv)
    assert "pairs were counted in evenly spaced samples" in bv.reports[2][3]


def test_sampled_entropy_maps_keep_a_meaningful_window(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    _set(bn, "byte_atlas.maxBytes", 4096)
    raw = (b"text " * 4000)[:9600] + random_bytes(seeded(4), 9600)  # 300 bytes per pixel
    bv = _view(bn, raw=raw)
    plugin.render_hilbert_map(bv, "entropy")
    text = bv.reports[0][3]
    assert "evenly spaced samples of 256 bytes per pixel" in text  # not 4096 // 64 = 64
    assert "Entropy samples are never shorter than 256 bytes" in text and "Warning" not in text
    html_text = bv.reports[0][2]
    assert re.findall(r'valign="bottom"><small>(\d+)</small>', html_text) == [str(x) for x in range(8)]
    assert "read x and y off the edge labels" in html_text
    image = png_reader.read_png(plugin.last_image(bv).png)
    assert image.pixel(*hilbert.d2xy(8, 0))[0] < 128  # ASCII text is not shown as random
    assert image.pixel(*hilbert.d2xy(8, 63))[0] > 200
    _set(bn, "byte_atlas.entropyWindow", 4096)
    plugin.render_hilbert_map(bv, "entropy")
    text = bv.reports[1][3]
    assert "Warning: the entropy window was shortened from the configured 4,096 bytes to 256 bytes" in text


def test_empty_source_is_reported_in_a_message_box(plugin, bn):
    bv = bn.BinaryView(filename="empty.bin")
    job = plugin.render_hilbert_map(bv, "entropy")
    assert job.outcome == "empty" and not bv.reports
    assert _messages(bn) == ['Nothing to render: file "empty.bin" holds no readable bytes.']
    job = plugin.render_digraph_map(bv)
    assert job.outcome == "empty" and not bv.reports
    assert plugin.show_high_entropy_regions(bv).outcome == "empty"


def test_unreadable_bytes_are_noted(plugin, bn, monkeypatch):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    bv = _view(bn, raw=b"x" * 100)
    monkeypatch.setattr(bv.file.raw, "read", lambda addr, length: b"x" * min(length, 60) if addr < 60 else b"")
    plugin.render_hilbert_map(bv, "value")
    plugin.render_digraph_map(bv)
    plugin.show_high_entropy_regions(bv)
    for report in bv.reports:
        assert "40 bytes could not be read and were treated as zero bytes." in report[3]
    assert any(level == "warn" and "40 bytes could not be read" in message for level, message, _ in bn.LOG)


def test_images_can_be_saved(plugin, bn, tmp_path):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    _set(bn, "byte_atlas.saveImages", True)
    bv = _view(bn, raw=b"\x00\x01" * 300)
    bn.queue_response("save_filename", str(tmp_path / "entropy"))
    job = plugin.render_hilbert_map(bv, "entropy")
    assert job.outcome == "done"
    assert bn.PROMPTS == [("save_filename", "Save image as")]
    saved = tmp_path / "entropy.png"
    text = bv.reports[0][3]
    assert saved.read_bytes() == plugin.last_image(bv).png
    assert f"Saved as {saved}" in text
    bn.queue_response("save_filename", (str(tmp_path / "pairs.PNG")).encode("utf-8"))
    plugin.render_digraph_map(bv)
    assert png_reader.read_png((tmp_path / "pairs.PNG").read_bytes()).width == 256


def test_cancelled_or_failed_saves_still_show_the_report(plugin, bn, tmp_path):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    _set(bn, "byte_atlas.saveImages", True)
    bv = _view(bn, raw=b"abc" * 50)
    bn.queue_response("save_filename", None)
    assert plugin.render_hilbert_map(bv, "value").outcome == "done"
    bn.queue_response("save_filename", "   ")
    assert plugin.render_hilbert_map(bv, "value").outcome == "done"
    bn.queue_response("save_filename", str(tmp_path / "missing" / "x.png"))
    assert plugin.render_hilbert_map(bv, "value").outcome == "done"
    bn.queue_response("save_filename", RuntimeError("dialog crashed"))
    assert plugin.render_hilbert_map(bv, "value").outcome == "done"
    texts = [report[3] for report in bv.reports]
    assert len(texts) == 4 and all("Saved as" not in text for text in texts)
    assert "Not saved: no file name was given." in texts[0] and "Not saved: no file name was given." in texts[1]
    assert "Not saved: could not write" in texts[2]
    assert "Not saved: could not ask for a file name (dialog crashed)." in texts[3]
    assert any(level == "error" and "could not save" in text for level, text, _ in bn.LOG)
    assert any(level == "warn" and "could not ask for a file name" in text for level, text, _ in bn.LOG)
    assert list(tmp_path.iterdir()) == []


def _leftovers(directory):
    return [name for name in os.listdir(directory) if name.startswith(".byte-atlas-")]


def test_write_atomic_creates_and_replaces(plugin, tmp_path):
    target = tmp_path / "image.png"
    written = plugin._write_atomic(str(target), b"first")
    assert written == str(target) and target.read_bytes() == b"first"
    plugin._write_atomic(str(target), bytearray(b"second"))
    assert target.read_bytes() == b"second"
    assert not _leftovers(tmp_path)


def test_write_atomic_relative_path(plugin, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    written = plugin._write_atomic("relative.png", b"data")
    assert os.path.isabs(written) and (tmp_path / "relative.png").read_bytes() == b"data"


def test_write_atomic_keeps_the_old_file_when_the_final_rename_fails(plugin, tmp_path, monkeypatch):
    target = tmp_path / "image.png"
    target.write_bytes(b"old")

    def broken_replace(source, destination):
        raise OSError("disk on fire")

    monkeypatch.setattr(plugin.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk on fire"):
        plugin._write_atomic(str(target), b"new")
    assert target.read_bytes() == b"old"
    assert not _leftovers(tmp_path)


def test_write_atomic_into_a_missing_directory(plugin, tmp_path):
    with pytest.raises(OSError):
        plugin._write_atomic(str(tmp_path / "missing" / "image.png"), b"x")


@pytest.mark.parametrize("path,data", [("", b"x"), (None, b"x"), (5, b"x"), ("x.png", "text"), ("x.png", None)])
def test_write_atomic_rejects_bad_arguments(plugin, path, data, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(InputError):
        plugin._write_atomic(path, data)
    assert not os.listdir(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_written_images_get_the_usual_permissions(plugin, tmp_path):
    previous = os.umask(0o022)
    try:
        fresh = tmp_path / "new.png"
        plugin._write_atomic(str(fresh), b"x")
        assert stat.S_IMODE(os.stat(fresh).st_mode) == 0o666 & ~0o022  # as open() would create it, not 0600
        shared = tmp_path / "shared.png"
        shared.write_bytes(b"old")
        os.chmod(shared, 0o664)
        plugin._write_atomic(str(shared), b"new")
        assert stat.S_IMODE(os.stat(shared).st_mode) == 0o664 and shared.read_bytes() == b"new"
    finally:
        os.umask(previous)
    assert not _leftovers(tmp_path)


def test_save_last_image(plugin, bn, tmp_path):
    bv = _view(bn, raw=b"abcd" * 100)
    assert plugin._saved_is_valid(bv) is False
    assert plugin.save_last_image(bv) is None
    assert "There is no image of this view to save yet" in _messages(bn)[-1]
    plugin.render_digraph_map(bv)
    assert plugin._saved_is_valid(bv) is True
    bn.queue_response("save_filename", str(tmp_path / "pairs"))
    written = plugin.save_last_image(bv)
    assert written == str(tmp_path / "pairs.png")
    assert (tmp_path / "pairs.png").read_bytes() == plugin.last_image(bv).png
    assert _messages(bn)[-1].startswith("Byte Atlas: byte-pair map - sample.exe: Saved as ")
    bn.queue_response("save_filename", None)
    assert plugin.save_last_image(bv) is None
    bn.queue_response("save_filename", str(tmp_path / "no" / "such" / "dir.png"))
    assert plugin.save_last_image(bv) is None
    assert _messages(bn)[-1].startswith("Not saved: could not write")
    assert plugin.last_image(None) is None


def test_remembered_images_are_bounded(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 1)
    views = [_view(bn, raw=b"ab") for _ in range(plugin.MAX_REMEMBERED + 3)]
    for bv in views:
        plugin.render_hilbert_map(bv, "value")
    assert len(plugin._LAST) == plugin.MAX_REMEMBERED
    assert plugin.last_image(views[0]) is None and plugin.last_image(views[-1]) is not None

    class NoSession:
        @property
        def file(self):
            raise RuntimeError("closed")

    assert plugin._view_key(NoSession())[0] == "object"


def test_byte_pair_map(plugin, bn):
    bv = _view(bn, raw=b"abababab")
    job = plugin.render_digraph_map(bv)
    assert job.outcome == "done"
    kind, title, html_text, text = bv.reports[0]
    assert (kind, title) == ("html", "Byte Atlas: byte-pair map - sample.exe")
    image = png_reader.read_png(_pngs_from_html(html_text)[0])
    assert image.pixel(ord("b"), ord("a")) == (255, 255, 255)
    assert "Byte pairs counted" in text and "7" in text
    assert "Most frequent pair  0x61 0x62 ('ab'), 4 occurrences" in text
    assert "0x62 0x61 ('ba')  3" in text
    assert ">0x20<" in html_text and ">0xE0<" in html_text  # axis labels every 0x20
    assert plugin._selection_digraph(bv, 0x400000, 16).outcome == "done"


# -- locate and go to pixel ----------------------------------------------------------------------


def test_locate_current_address_marks_its_pixel(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 5)
    _set(bn, "byte_atlas.source", "view")
    bv = _view(bn, size=1024)
    plugin.render_hilbert_map(bv, "class")
    job = plugin.locate_address(bv, 0x400000 + 300)
    assert job.outcome == "done"
    text = bv.reports[-1][3]
    x, y = hilbert.d2xy(32, 300)
    assert f"Marked address    0x40012c at pixel ({x}, {y}), yellow crosshair" in text
    assert bv.reports[-1][1].startswith("Byte Atlas: byte class map")  # the mode of the last map
    image = png_reader.read_png(plugin.last_image(bv).png)
    assert (255, 255, 0) in {image.pixel(px, py) for px in range(32) for py in range(32)}


def test_locate_an_address_outside_the_source(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 3)
    bv = bn.BinaryView(segments=[(0x400000, b"q" * 64, 9999)], raw=b"r" * 64)  # no segment maps the file
    plugin.locate_address(bv, 0x400010)
    assert "Address 0x400010 is not part of file" in bv.reports[0][3]
    assert any("is not part of" in text for text in _messages(bn))
    assert bv.reports[0][1].startswith("Byte Atlas: entropy map")


def test_go_to_pixel(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    _set(bn, "byte_atlas.source", "view")
    bv = _view(bn, size=200)
    assert plugin._pixel_is_valid(bv) is False
    assert plugin.go_to_pixel(bv) is None
    assert "Render a Hilbert map of this view first" in _messages(bn)[-1]
    plugin.render_hilbert_map(bv, "value")
    assert plugin._pixel_is_valid(bv) is True
    x, y = hilbert.d2xy(16, 37)
    bn.queue_response("text_line", f"{x}, {y}")
    assert plugin.go_to_pixel(bv) == 0x400000 + 37
    assert "starting at address 0x400025" in _messages(bn)[-1]  # headless: no navigation possible
    assert bv.file.navigations == [("", 0x400025)]
    bv.file.navigate_result = True
    bn.queue_response("text_line", f"({x} {y})".encode())
    count = len(bn.MESSAGES)
    assert plugin.go_to_pixel(bv) == 0x400025 and len(bn.MESSAGES) == count
    assert any("navigated to 0x400025" in text for _, text, _ in bn.LOG)


def test_go_to_pixel_rejects_bad_input(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    bv = bn.BinaryView(segments=[(0x400000, b"q" * 64, 9999)], raw=bytes(200))  # no segment maps the file
    plugin.render_hilbert_map(bv, "value")
    bn.queue_response("text_line", "nonsense")
    assert plugin.go_to_pixel(bv) is None
    assert "is not a pixel" in _messages(bn)[-1]
    bn.queue_response("text_line", "99, 1")
    assert plugin.go_to_pixel(bv) is None and "outside the map" in _messages(bn)[-1]
    bn.queue_response("text_line", "15, 0")  # the last pixel of the curve: past the 200 bytes
    assert plugin.go_to_pixel(bv) is None and "past the end of the data" in _messages(bn)[-1]
    bn.queue_response("text_line", "0, 0")  # the raw file is not mapped by any segment here
    assert plugin.go_to_pixel(bv) is None and "which no segment maps to an address" in _messages(bn)[-1]
    count = len(bn.MESSAGES)
    bn.queue_response("text_line", None)
    assert plugin.go_to_pixel(bv) is None
    bn.queue_response("text_line", "  ")
    assert plugin.go_to_pixel(bv) is None
    bn.queue_response("text_line", RuntimeError("no dialog"))
    assert plugin.go_to_pixel(bv) is None
    assert len(bn.MESSAGES) == count
    plugin.render_digraph_map(bv)  # the last image is no longer a Hilbert map
    assert plugin._pixel_is_valid(bv) is False


# -- high-entropy regions ---------------------------------------------------------


def _packed_view(bn, overlay=b""):
    rng = seeded(3)
    first = bytes(4096) + random_bytes(rng, 8192)
    second = b"text " * 400
    raw = bytes(0x200) + first + second + overlay
    return bn.BinaryView(segments=[(0x401000, first, 0x200), (0x500000, second, 0x200 + len(first))],
                         filename="packed.exe", raw=raw)


def test_region_report(plugin, bn):
    _set(bn, "byte_atlas.source", "view")
    bv = _packed_view(bn)
    job = plugin.show_high_entropy_regions(bv)
    assert job.outcome == "done"
    kind, title, markdown, text = bv.reports[0]
    assert (kind, title) == ("markdown", "Byte Atlas: high-entropy regions - packed.exe")
    assert "| [0x402000](binaryninja://?expr=0x402000) | 0x404000 | 8,192 | segment 0x401000 | r\\-\\- | no |" in markdown
    assert 'mapped segments of "packed.exe"' in markdown
    assert "Bytes scanned" in text and "14,288 bytes" in text
    assert "End (exclusive)" in markdown and "Ranges are half-open" in markdown
    assert "likely encrypted or random" in markdown
    assert "## Entropy profile" in markdown and "![Entropy against offset](data:image/png;base64," in markdown
    assert "| 0% from the left | 0x0 | 0x401000 |" in markdown
    assert "| 12.5% from the left | 0x6fa | 0x4016fa |" in markdown
    # the right edge is the last byte (offset 14,287 in the second segment), for both columns
    assert r"| 100% from the left \(last byte\) | 0x37cf | 0x5007cf |" in markdown
    assert "512 bytes of the file are outside every segment" in markdown


def test_region_report_of_the_file_includes_overlays(plugin, bn):
    bv = _packed_view(bn, overlay=random_bytes(seeded(9), 4096))
    plugin.show_high_entropy_regions(bv)
    markdown, text = bv.reports[0][2:]
    assert 'file "packed.exe"' in text
    assert "| [0x402000](binaryninja://?expr=0x402000) |" in markdown
    assert "file 0x39d0" in text and "not mapped (overlay" in text
    assert "1 region is in file bytes that no segment maps" in text


def test_region_report_without_regions(plugin, bn):
    bv = bn.BinaryView(b"plain text " * 500, 0x1000, raw=b"plain text " * 500)
    plugin.show_high_entropy_regions(bv)
    assert "No block reached the threshold." in bv.reports[0][3]


def test_annotate_and_clear_commands(plugin, bn):
    bv = _packed_view(bn)
    assert plugin._clear_is_valid(bv) is False
    job = plugin.annotate_high_entropy_regions(bv)
    assert job.outcome == "done"
    assert bv.get_comment_at(0x402000).startswith("Byte Atlas: high-entropy region [0x402000, 0x404000)")
    assert [tag.type.name for tag in bv.tags[0x402000]] == ["High Entropy"]
    summary = _messages(bn)[-1]
    assert summary.startswith('Found 1 high-entropy region in file "packed.exe".')
    assert "Comments: 1 added, 0 updated, 0 stale removed; 1 tagged \"High Entropy\"." in summary
    assert "Edit > Undo reverts this." in summary
    assert plugin._clear_is_valid(bv) is True
    clear = plugin.clear_region_annotations(bv)
    assert clear.outcome == "done" and clear.finished
    assert bv.comments == {} and bv.tags == {} and plugin._clear_is_valid(bv) is False
    assert _messages(bn)[-1] == "Removed Byte Atlas annotations from 1 address. Edit > Undo restores them."


def test_annotate_again_with_other_settings_replaces_stale_annotations(plugin, bn):
    rng = seeded(21)
    data = random_bytes(rng, 2048) + bytes(4096) + bytes(range(1, 65)) * 32 + bytes(4096)
    bv = bn.BinaryView(data, 0x1000, raw=data)
    _set(bn, "byte_atlas.regionThreshold", 5.0)
    plugin.annotate_high_entropy_regions(bv)
    assert sorted(bv.comments) == [0x1000, 0x1000 + 6144]
    _set(bn, "byte_atlas.regionThreshold", 7.2)
    plugin.annotate_high_entropy_regions(bv)
    assert sorted(bv.comments) == [0x1000]
    assert "Comments: 0 added, 0 updated, 1 stale removed" in _messages(bn)[-1]
    _set(bn, "byte_atlas.annotateTags", False)
    plugin.annotate_high_entropy_regions(bv)
    assert "tagged" not in _messages(bn)[-1] and bv.tags == {}


def test_annotate_reports_limits_unmapped_regions_and_unscanned_bytes(plugin, bn):
    _set(bn, "byte_atlas.regionLimit", 1)
    rng = seeded(4)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(3))
    bv = bn.BinaryView(data, 0x1000, raw=data + random_bytes(rng, 2048))
    plugin.annotate_high_entropy_regions(bv)
    assert len(bv.comments) == 1
    assert "More regions exist than byte_atlas.regionLimit (1) allows." in _messages(bn)[-1]
    _set(bn, "byte_atlas.regionLimit", 10)
    plugin.annotate_high_entropy_regions(bv)
    assert "1 region is in file bytes no segment maps and could not be annotated" in _messages(bn)[-1]
    _set(bn, "byte_atlas.source", "view")
    plugin.annotate_high_entropy_regions(bv)
    assert "2,048 file bytes outside every segment were not scanned." in _messages(bn)[-1]


def test_region_limit_truncation_is_logged_and_counted_as_a_lower_bound(plugin, bn):
    _set(bn, "byte_atlas.regionLimit", 1)
    rng = seeded(4)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(3))
    bv = bn.BinaryView(data, 0x1000, raw=data)
    plugin.show_high_entropy_regions(bv)
    markdown, text = bv.reports[-1][2:]
    assert "at least 3 (1 listed; list truncated by the region limit, byte_atlas.regionLimit)" in text
    assert r"| Regions | at least 3 \(1 listed;" in markdown
    warnings = [message for level, message, _ in bn.LOG if level == "warn"]
    assert any("at least 3 high-entropy regions qualify; only the first 1 are kept (byte_atlas.regionLimit is 1)"
               in message for message in warnings)
    bn.LOG.clear()
    plugin.annotate_high_entropy_regions(bv)
    assert "More regions exist than byte_atlas.regionLimit (1) allows. At least 3 qualify." in _messages(bn)[-1]
    assert any(level == "warn" and "at least 3 high-entropy regions qualify" in message
               for level, message, _ in bn.LOG)
    _set(bn, "byte_atlas.regionLimit", 3)
    bn.LOG.clear()
    plugin.show_high_entropy_regions(bv)
    assert not any(level == "warn" and "qualify" in message for level, message, _ in bn.LOG)


def test_rows_past_the_report_cap_are_warned_about_and_logged(plugin, bn, monkeypatch):
    monkeypatch.setattr(plugin.report, "MAX_REGION_ROWS", 1)
    rng = seeded(4)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(3))
    bv = bn.BinaryView(data, 0x1000, raw=data)
    plugin.show_high_entropy_regions(bv)
    warnings = [message for level, message, _ in bn.LOG if level == "warn"]
    assert any("lists only the first 1 of 3 high-entropy regions; the other 2 follow in the log" in message
               for message in warnings)
    infos = [message for level, message, _ in bn.LOG if level == "info" and "not listed in the report" in message]
    assert len(infos) == 1 and "Serial correlation" in infos[0]
    assert "0x1800" in infos[0] and "0x2000" in infos[0]
    monkeypatch.setattr(plugin.report, "MAX_REGION_ROWS", 2000)
    bn.LOG.clear()
    plugin.show_high_entropy_regions(bv)
    assert not any("not listed in the report" in message or "lists only the first" in message
                   for _, message, _ in bn.LOG)


def test_rows_past_the_report_cap_are_logged_in_bounded_entries_that_cover_every_row(plugin, bn):
    from byte_atlas.core.regions import Region

    unlisted = 2 * plugin._UNLISTED_LOG_BATCH + 201
    count = plugin.report.MAX_REGION_ROWS + unlisted
    rows = [plugin.report.RegionRow(Region(0x1000 + 0x100 * index, 0x80, 7.9, 7.95), 0x1000 + 0x100 * index,
                                    0x1000 + 0x100 * index) for index in range(count)]
    bn.LOG.clear()
    plugin._log_unlisted_regions("src", rows)
    infos = [message for level, message, _ in bn.LOG if level == "info" and "not listed in the report" in message]
    assert len(infos) == 3
    first = plugin.report.MAX_REGION_ROWS + 1
    assert f"(regions {first:,} to {first + plugin._UNLISTED_LOG_BATCH - 1:,} of {count:,})" in infos[0]
    assert f"(regions {count - 200:,} to {count:,} of {count:,})" in infos[-1]
    logged = []
    for message in infos:
        assert len(message) < 128 * 1024
        lines = message.split("\n")
        assert "Serial correlation" in lines[1]
        assert len(lines) - 2 <= plugin._UNLISTED_LOG_BATCH
        logged.extend(line.split()[0] for line in lines[2:])
    assert logged == [f"{0x1000 + 0x100 * index:#x}" for index in range(plugin.report.MAX_REGION_ROWS, count)]


def test_annotate_mentions_tag_errors(plugin, bn, monkeypatch):
    bv = _packed_view(bn)
    monkeypatch.setattr(bv, "create_tag_type", lambda name, icon: (_ for _ in ()).throw(RuntimeError("no")))
    plugin.annotate_high_entropy_regions(bv)
    assert "Some tags could not be added" in _messages(bn)[-1]


def test_annotate_and_clear_leave_a_newer_state_alone(plugin, bn):
    bv = _packed_view(bn)
    newer = json.dumps({"format": adapter.STATE_FORMAT, "version": adapter.STATE_VERSION + 1, "annotated": [1]})
    bv.metadata[adapter.STATE_KEY] = newer
    job = plugin.annotate_high_entropy_regions(bv)
    assert job.outcome == "failed" and "written by a newer version of Byte Atlas" in job.error
    assert "nothing was changed" in _messages(bn)[-1] and bn.MESSAGES[-1][2] == bn.MessageBoxIcon.ErrorIcon
    clear = plugin.clear_region_annotations(bv)
    assert clear.outcome == "failed"
    assert _messages(bn)[-1].startswith("Could not clear the annotations: the Byte Atlas state of this view")
    assert bv.metadata == {adapter.STATE_KEY: newer} and bv.comments == {} and bv.tags == {}


def test_clear_failure_is_shown(plugin, bn, monkeypatch):
    def broken(bv, **kwargs):
        raise RuntimeError("database locked")

    monkeypatch.setattr(adapter, "clear_annotations", broken)
    job = plugin.clear_region_annotations(bn.BinaryView(b"x"))
    assert job.outcome == "failed" and job.finished
    assert any(level == "error" and "database locked" in text for level, text, _ in bn.LOG)
    assert bn.MESSAGES[-1][2] == bn.MessageBoxIcon.ErrorIcon
    assert bn.MESSAGES[-1][1] == "Could not clear the annotations: database locked"


def test_clear_annotations_runs_as_a_cancellable_job_that_reverts(plugin, bn):
    rng = seeded(4)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(3))
    bv = bn.BinaryView(data, 0x1000, raw=data)
    plugin.annotate_high_entropy_regions(bv)
    comments, metadata = dict(bv.comments), dict(bv.metadata)
    tags = {address: [tag.data for tag in found] for address, found in bv.tags.items()}
    assert len(comments) == 3 and len(tags) == 3
    bn.BackgroundTaskThread.auto_cancel_after = 1  # cancel at the first progress report: after one address
    job = plugin.clear_region_annotations(bv)
    assert job.outcome == "cancelled" and job.cancelled
    assert bv.comments == comments and bv.metadata == metadata
    assert {address: [tag.data for tag in found] for address, found in bv.tags.items()} == tags
    assert plugin._clear_is_valid(bv) is True and not plugin._BUSY
    bn.BackgroundTaskThread.auto_cancel_after = None
    assert plugin.clear_region_annotations(bv).outcome == "done" and bv.comments == {}


def test_annotate_and_clear_never_overlap_on_one_view(plugin, bn, monkeypatch):
    bv = _packed_view(bn)
    inner = []
    original = adapter.annotate_regions

    def second_click(view, entries, **kwargs):
        # another Annotate (and a Clear) started while this one is still running
        inner.append(plugin.annotate_high_entropy_regions(view))
        inner.append(plugin.clear_region_annotations(view))
        return original(view, entries, **kwargs)

    monkeypatch.setattr(adapter, "annotate_regions", second_click)
    job = plugin.annotate_high_entropy_regions(bv)
    assert job.outcome == "done"
    assert [other.outcome for other in inner] == ["busy", "busy"]
    assert _messages(bn).count(plugin._BUSY_TEXT) == 2
    assert [len(tags) for tags in bv.tags.values()] == [1]  # exactly one tag at the region start
    assert not plugin._BUSY  # released afterwards
    monkeypatch.setattr(adapter, "annotate_regions", original)
    assert plugin.annotate_high_entropy_regions(bv).outcome == "done"  # a third run works
    assert [len(tags) for tags in bv.tags.values()] == [1]
    assert plugin._claim(bv) is True  # a job of another view (or a stuck one) holds the key
    assert plugin.clear_region_annotations(bv).outcome == "busy" and bv.comments
    plugin._release(bv)
    assert plugin.clear_region_annotations(bv).outcome == "done" and bv.comments == {}
    assert not plugin._BUSY


# -- background jobs --------------------------------------------------------------


def test_jobs_can_be_cancelled(plugin, bn):
    _set(bn, "byte_atlas.hilbertOrder", 9)
    bn.BackgroundTaskThread.auto_cancel_after = 1
    bv = _view(bn, raw=random_bytes(seeded(5), 600000))
    job = plugin.render_hilbert_map(bv, "entropy")
    assert job.outcome == "cancelled" and job.cancelled and not bv.reports
    assert any("cancelled" in text for _, text, _ in bn.LOG)
    assert bn.MESSAGES == []  # the user asked for it: no message box


def test_core_errors_are_shown(plugin, bn, monkeypatch):
    def refuse(*args, **kwargs):
        raise InputError("bad input")

    monkeypatch.setattr(renderer, "hilbert_map_source", refuse)
    job = plugin.render_hilbert_map(_view(bn, raw=b"abc"), "entropy")
    assert (job.outcome, job.error) == ("failed", "bad input")
    assert any(level == "error" and "failed: bad input" in text for level, text, _ in bn.LOG)
    assert bn.MESSAGES == [("Byte Atlas", "entropy map failed: bad input", bn.MessageBoxIcon.ErrorIcon)]


def test_unexpected_errors_are_logged_with_a_traceback(plugin, bn, monkeypatch):
    def crash(*args, **kwargs):
        raise ZeroDivisionError("boom")

    monkeypatch.setattr(renderer, "digraph_map_source", crash)
    job = plugin.render_digraph_map(_view(bn, raw=b"abc"))
    assert job.outcome == "failed" and job.error == "ZeroDivisionError: boom"
    assert any(level == "error" and "Traceback" in text for level, text, _ in bn.LOG)
    assert "failed unexpectedly: ZeroDivisionError: boom (details in the log)" in _messages(bn)[-1]


def test_progress_text_without_a_total_and_never_backwards(plugin, bn):
    job = plugin._Job("demo", lambda progress: "done" if progress(5, 0) else "stopped")
    job.start()
    assert job.outcome == "done" and job.progress_history == []

    def phases(progress):
        progress(50, 100)
        progress(10, 100)  # a phase that restarts must not move the bar back
        progress(100, 100)
        return None

    job = plugin._Job("demo", phases)
    job.start()
    assert job.outcome == "done"
    assert job.progress_history == ["Byte Atlas: demo (50%)", "Byte Atlas: demo (100%)"]


def test_region_progress_rises_steadily(plugin, bn):
    bv = _packed_view(bn)
    job = plugin.show_high_entropy_regions(bv)
    percents = [int(re.search(r"\((\d+)%\)", line).group(1)) for line in job.progress_history]
    assert percents and percents == sorted(percents) and percents[-1] == 100


# -- commands -------------------------------------------------------------------------


def test_command_table(plugin):
    names = [name for _, name, _, _, _ in plugin.COMMANDS]
    assert len(names) == len(set(names)) == 14
    assert all(name.startswith("Byte Atlas\\") for name in names)
    assert {kind for kind, *_ in plugin.COMMANDS} == {"view", "range", "address"}
    assert all(description and description[0].isupper() for _, _, description, _, _ in plugin.COMMANDS)
    whole_view = [description for kind, name, description, _, _ in plugin.COMMANDS
                  if kind == "view" and ("Hilbert Map\\" in name and "Pixel" not in name or "Byte-Pair" in name)]
    assert len(whole_view) == 4 and all("byte_atlas.source" in description for description in whole_view)
    assert not any("of the file" in description for _, _, description, _, _ in plugin.COMMANDS)


def test_validity_checks(plugin, bn):
    bv = _view(bn)
    assert plugin._view_is_valid(bv) and not plugin._view_is_valid(None) and not plugin._view_is_valid(bn.BinaryView())
    assert plugin._range_is_valid(bv, 0x400000, 1)
    assert not plugin._range_is_valid(bv, 0x400000, 0)
    assert not plugin._range_is_valid(bv, -1, 4)
    assert not plugin._range_is_valid(None, 0, 4)
    assert not plugin._range_is_valid(bv, "start", 4)
    assert not plugin._clear_is_valid(None)
    assert plugin._address_is_valid(bv, 0x400000)
    assert not plugin._address_is_valid(None, 0) and not plugin._address_is_valid(bv, "x")
    assert not plugin._address_is_valid(bv, -1)
    assert not plugin._pixel_is_valid(None) and not plugin._saved_is_valid(None)


def test_every_command_runs_end_to_end(plugin, bn, tmp_path):
    _set(bn, "byte_atlas.hilbertOrder", 4)
    for kind, name, _, action, is_valid in plugin.COMMANDS:
        bv = _packed_view(bn)
        if name.endswith("Clear Annotations"):
            plugin.annotate_high_entropy_regions(bv)
            assert is_valid(bv)
            job = action(bv)
            assert job.outcome == "done" and bv.comments == {} and not is_valid(bv)
            assert _messages(bn)[-1].startswith("Removed Byte Atlas annotations from 1 address.")
            continue
        if name.endswith("Go to Pixel..."):
            plugin.render_hilbert_map(bv, "entropy")
            assert is_valid(bv)
            bn.queue_response("text_line", "0, 0")
            action(bv)
            continue
        if name.endswith("Save Last Image As..."):
            plugin.render_hilbert_map(bv, "entropy")
            assert is_valid(bv)
            bn.queue_response("save_filename", str(tmp_path / "last.png"))
            assert action(bv) == str(tmp_path / "last.png")
            continue
        if kind == "view":
            result = action(bv)
        elif kind == "address":
            result = action(bv, 0x402000)
        else:
            result = action(bv, 0x401000, 0x2000)
        assert result.outcome == "done", name
        if "Annotate" in name:
            assert bv.comments
        else:
            assert len(bv.reports) == 1, name


def test_register_is_idempotent(plugin, bn):
    assert plugin.register() is True
    registered = [(command.kind, command.name) for command in bn.PluginCommand.registered]
    assert registered == [(kind, name) for kind, name, _, _, _ in plugin.COMMANDS]
    assert plugin.register() is False
    assert len(bn.PluginCommand.registered) == len(plugin.COMMANDS)


def test_rejected_settings_are_logged(plugin, bn, monkeypatch):
    monkeypatch.setattr(bn.Settings, "register_setting", lambda self, key, properties: False)
    plugin._register_settings()
    warnings = [text for level, text, _ in bn.LOG if level == "warn"]
    assert len(warnings) == len(plugin.SETTINGS)


# -- settings schema: fractional values, scopes ---------------------------------------------------


def test_fractional_number_settings_have_a_precision(plugin):
    for key, properties in plugin.SETTINGS:
        if properties["type"] != "number":
            continue
        values = [properties["default"], properties["minValue"], properties["maxValue"]]
        if any(float(value) != int(value) for value in values) or key == "byte_atlas.regionThreshold":
            precision = properties.get("precision")
            assert isinstance(precision, int) and not isinstance(precision, bool) and precision >= 1, key
            assert round(properties["default"], precision) == properties["default"], key


def test_settings_stay_out_of_the_project_and_resource_scopes(plugin, bn):
    for key, properties in plugin.SETTINGS:
        assert set(properties["ignore"]) == {"SettingsProjectScope", "SettingsResourceScope"}, key
    registered = bn.Settings()
    for key, _ in plugin.SETTINGS:
        assert registered.contains(key)


# -- remembered images belong to one view of a file, not to every view sharing its session --------


def test_remembered_images_are_kept_per_view_type(plugin, bn):
    pe = _view(bn, raw=bytes(0x200) + random_bytes(seeded(150), 3000))
    raw = pe.file.raw
    raw._file = pe.file  # every view of one file shares its FileMetadata (and session id)
    assert raw.view_type == "Raw" and pe.view_type != raw.view_type
    assert plugin.render_hilbert_map(pe, "entropy").outcome == "done"
    assert plugin.last_image(pe) is not None and plugin._pixel_is_valid(pe) is True
    assert plugin.last_image(raw) is None and plugin._pixel_is_valid(raw) is False
    assert plugin._saved_is_valid(raw) is False
    assert plugin.go_to_pixel(raw) is None and not pe.file.navigations

    def closed(self):
        raise RuntimeError("closed")

    class NoType(bn.BinaryView):
        view_type = property(closed, lambda self, value: None)

    assert plugin._view_key(NoType(b"x"))[2] == ""


# -- a read-only target leaves no temporary file behind ----------------------------------------------


def test_failed_save_over_a_read_only_target_removes_its_temporary_file(plugin, tmp_path, monkeypatch):
    target = tmp_path / "x.png"
    target.write_bytes(b"old")
    os.chmod(target, stat.S_IREAD)
    real_unlink = os.unlink

    def windows_unlink(path, *args, **kwargs):  # Windows refuses to delete a read-only file
        if not os.stat(path).st_mode & stat.S_IWRITE:
            raise PermissionError(13, "Access is denied", path)
        return real_unlink(path, *args, **kwargs)

    def refused(source, destination):
        raise PermissionError(13, "Access is denied", destination)

    monkeypatch.setattr(os, "unlink", windows_unlink)
    monkeypatch.setattr(os, "replace", refused)
    try:
        for _ in range(3):
            note = plugin._save(plugin._SaveTarget(str(target)), b"\x89PNG new")
            assert note.startswith("Not saved: could not write")
        assert _leftovers(tmp_path) == []
        assert target.read_bytes() == b"old"
    finally:
        monkeypatch.undo()
        os.chmod(target, stat.S_IREAD | stat.S_IWRITE)
    plugin._discard_temporary(str(tmp_path / "missing.tmp"))  # an already removed file is no error


# -- notes after Annotate and Show Report never fail a finished job ---------------------------------


def test_annotate_and_report_succeed_when_the_file_layout_is_too_fragmented_for_a_map(plugin, bn):
    _set(bn, "byte_atlas.source", "view")
    count = 9000
    bv = bn.BinaryView(segments=[(0x400000 + index, b"\x90", 2 * index) for index in range(count)],
                       raw=bytes(2 * count))
    job = plugin.annotate_high_entropy_regions(bv)
    assert job.outcome == "done", job.error
    assert f"{count:,} file bytes outside every segment" in _messages(bn)[-1]
    report = plugin.show_high_entropy_regions(bv)
    assert report.outcome == "done", report.error
    assert bv.reports and any(f"{count:,} bytes of the file are outside every segment" in part
                              for part in bv.reports[-1])


# -- Annotate's writes are part of the job's progress and can be cancelled ----------------------------


def test_annotate_writes_report_progress_and_can_be_cancelled(plugin, bn, monkeypatch):
    rng = seeded(149)
    data = b"".join(random_bytes(rng, 1024) + bytes(1024) for _ in range(40))
    bv = bn.BinaryView(data, 0x1000, raw=data)
    polls = []
    real = adapter.annotate_regions

    def spy(view, entries, **kwargs):
        progress = kwargs["progress"]

        def counting(done, total):
            polls.append((done, total))
            return progress(done, total)

        return real(view, entries, **{**kwargs, "progress": counting})

    monkeypatch.setattr(adapter, "annotate_regions", spy)
    job = plugin.annotate_high_entropy_regions(bv)
    assert job.outcome == "done" and len(bv.comments) == 40
    assert polls[-1] == (40, 40) and len(polls) == 40
    assert job.progress_history[-1].endswith("(100%)")
    writing = [text for text in job.progress_history if int(text.rsplit("(", 1)[1].rstrip("%)")) > 90]
    assert len(writing) >= 5  # the writes move the bar from 90% to 100%
    comments, metadata = dict(bv.comments), dict(bv.metadata)
    polls.clear()
    stop = len(job.progress_history) - len(writing) // 2  # cancel in the middle of the writes
    bn.BackgroundTaskThread.auto_cancel_after = stop
    try:
        cancelled = plugin.annotate_high_entropy_regions(bv)
    finally:
        bn.BackgroundTaskThread.auto_cancel_after = None
    assert cancelled.outcome == "cancelled" and 0 < len(polls) < 40
    assert bv.comments == comments and bv.metadata == metadata
