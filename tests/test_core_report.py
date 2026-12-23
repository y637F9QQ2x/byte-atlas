from __future__ import annotations

import base64
import re

import pytest
from _support import random_bytes, seeded

from byte_atlas.core import entropy, png_reader, renderer, report
from byte_atlas.core.errors import InputError
from byte_atlas.core.regions import Region, RegionScan
from byte_atlas.core.report import RegionRow
from byte_atlas.core.sources import SourceMap, Span
from byte_atlas.core.statistics import RandomnessStats
from byte_atlas.core.stream import bytes_reader

HOSTILE = 'evil <script>alert("x")</script> & | * _ [link](http://x)'


def _embedded_png(html_text):
    match = re.search(r'src="data:image/png;base64,([A-Za-z0-9+/=]+)"', html_text)
    assert match, "no embedded PNG"
    return base64.b64decode(match.group(1))


def _embedded_pngs(html_text):
    return [base64.b64decode(m) for m in re.findall(r'src="data:image/png;base64,([A-Za-z0-9+/=]+)"', html_text)]


@pytest.mark.parametrize("size,text", [
    (0, "0 bytes"), (1023, "1023 bytes"), (1024, "1.0 KiB"), (1536, "1.5 KiB"), (1 << 20, "1.0 MiB"),
    (5 << 30, "5.0 GiB"), (1 << 40, "1.0 TiB"), (1 << 50, "1.0 PiB"), (1 << 60, "1024.0 PiB"),
])
def test_human_size(size, text):
    assert report.human_size(size) == text


def test_format_size():
    assert report.format_size(0) == "0 bytes"
    assert report.format_size(1536) == "1,536 bytes (1.5 KiB)"
    with pytest.raises(InputError):
        report.format_size(-1)


def test_data_uri_round_trip():
    png = renderer.render_hilbert(b"abc", 1, "value")
    uri = report.data_uri(png)
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == png
    with pytest.raises(InputError):
        report.data_uri("not bytes")


def test_hilbert_report():
    data = random_bytes(seeded(1), 3000)
    result = renderer.hilbert_map(data, 5, "entropy", transparent_background=True)
    html_text, text = report.hilbert_report("Byte Atlas: entropy map", HOSTILE, 5000, result, ["note <b>"])
    tiles = _embedded_pngs(html_text)
    assert len(tiles) == 256  # 16 x 16 tiles of 2 x 2 pixels, each shown 16 x 16
    assert 'width="16" height="16"' in html_text
    corner = png_reader.read_png(tiles[0])
    assert corner.pixel(0, 0) == png_reader.read_png(result.png).pixel(0, 0)
    assert "<script>" not in html_text and "&lt;script&gt;" in html_text
    assert "note &lt;b&gt;" in html_text
    assert "#0000ff" in html_text and "#ff0000" in html_text
    assert "3,000 bytes (2.9 KiB) of 5,000" in html_text
    assert "Entropy window" in html_text and "transparent (they show the report background)" in html_text
    assert "what random data scores in 256-byte windows" in html_text
    assert "data:" not in text
    assert HOSTILE in text and "note <b>" in text
    assert "32 x 32 pixels (Hilbert curve order 5)" in text
    assert re.search(r"^Bytes per pixel +3$", text, re.M)
    assert "source offsets [i x 3, (i + 1) x 3)" in text
    assert "binaryninja://" not in html_text  # no spans: nothing to link to
    assert "magenta" not in text


def test_hilbert_report_for_large_images_and_other_modes():
    result = renderer.hilbert_map(b"\x00A\x01\x80\xff" * 100, 9, "class")
    html_text, text = report.hilbert_report("t", "src", 500, result)
    assert 'width="32" height="32"' in html_text  # 32-pixel tiles at full size
    assert "Entropy window" not in html_text
    assert "printable ASCII" in text and "#2864dc" in text and "0xFF (padding, erased flash)" in text
    assert "Pixels without data are magenta." in text
    full = renderer.hilbert_map(bytes(4), 1, "value")
    assert "without data" not in report.hilbert_report("t", "src", 4, full)[1]
    bare = renderer.HilbertMap(result.png, result.layout, "class", 0, False)  # no canvas: one image
    assert len(_embedded_pngs(report.hilbert_report("t", "s", 500, bare)[0])) == 1


def test_hilbert_report_links_tiles_and_lists_spans():
    data = bytes(0x100) + random_bytes(seeded(4), 0xF00)
    spans = (
        Span(0, 0x100, 0, None, "not mapped (headers)"),
        Span(0x100, len(data) - 0x100, 0x100, 0x401000, ".text <x>", "r-x"),
    )
    result = renderer.hilbert_map(data, 4, "entropy", boundaries=[0x100], transparent_background=True)
    html_text, text = report.hilbert_report("T", "file", len(data), result, spans=spans)
    assert 'href="binaryninja://?expr=0x401000"' in html_text  # the first tile showing mapped bytes
    assert "click to go to 0x401000" in html_text and "not mapped (headers)" in html_text
    assert ".text &lt;x&gt;" in html_text and "<x>" not in html_text
    assert "Where the bytes come from" in text
    assert re.search(r"\.text <x> +\[0x100, 0x1000\) +\[0x401000, 0x401f00\) +r-x", text)
    assert "1 section or segment boundary is outlined" in text
    many = tuple(Span(i, 1, i, 0x1000 + i, f"s{i}") for i in range(report.MAX_SPAN_ROWS + 5))
    small = renderer.hilbert_map(bytes(len(many)), 6, "value")
    html_text, text = report.hilbert_report("T", "f", len(many), small, spans=many)
    assert "5 more pieces are not listed" in html_text and "... 5 more pieces are not listed" in text
    assert ", ..." in html_text  # tiles holding many pieces list only the first few
    with pytest.raises(InputError):
        report.hilbert_report("T", "f", 1, small, spans="abc")
    with pytest.raises(InputError):
        report.hilbert_report("T", "f", 1, small, spans=[1, 2])


def test_hilbert_report_describes_samples_markers_and_blending():
    data = random_bytes(seeded(5), 50000)
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 3, "entropy", max_bytes=4096, marker=100)
    text = report.hilbert_report("T", "f", len(data), result, marker_address=0x401064)[1]
    assert "256 bytes sampled from the middle of each pixel" in text
    assert "evenly spaced samples of 256 bytes per pixel" in text  # lengthened from 4096 / 64 = 64 bytes
    assert "Entropy samples are never shorter than 256 bytes" in text and "more than byte_atlas.maxBytes" in text
    x, y = result.marker
    assert f"0x401064 at pixel ({x}, {y}), yellow crosshair" in text
    assert "marked offset at pixel" in report.hilbert_report("T", "f", len(data), result)[1]
    blended = renderer.hilbert_map(b"\x00A" * 300, 3, "class", blend=True, unbacked=[(0, 64)])
    text = report.hilbert_report("T", "f", 600, blended)[1]
    assert "(colours blended by share)" in text and "mixed pixels blend these colours" in text
    assert "#600060  zero-fill memory" in text


def test_report_title():
    assert report.report_title("entropy map", "sample.exe") == "Byte Atlas: entropy map - sample.exe"
    assert report.report_title("byte-pair map", "", (0x401000, 0x1000)) == (
        "Byte Atlas: byte-pair map - untitled [0x401000, 0x402000)")
    for bad in ("", None):
        with pytest.raises(InputError):
            report.report_title(bad, "x")
    with pytest.raises(InputError):
        report.report_title("x", "y", (-1, 4))


def test_digraph_report():
    result = renderer.digraph_map(b"abcabc")
    html_text, text = report.digraph_report("Byte Atlas: byte-pair map", "file x", 6, result)
    assert _embedded_png(html_text) == result.png
    assert 'width="512"' in html_text
    assert "Byte pairs counted" in text and "5" in text
    assert "3 of 65,536" in text
    assert "Most frequent pair  0x61 0x62 ('ab'), 2 occurrences" in text
    assert "never" in text
    assert "0x62 0x63 ('bc')  2      40.00%" in text
    assert "<h3>Most frequent pairs</h3>" in html_text
    assert ">0x00&nbsp;<" in html_text and ">0xE0<" in html_text
    single = renderer.digraph_map(b"\x00\xff")
    assert "0x00 0xFF ('..'), 1 occurrence" in report.digraph_report("t", "s", 2, single)[1]
    empty = renderer.digraph_map(b"x")
    html_text, text = report.digraph_report("t", "s", 1, empty)
    assert "none (fewer than two bytes)" in text and "Most frequent pairs" not in html_text
    sampled = renderer.digraph_map_source(bytes_reader(bytes(10000)), 10000, max_bytes=4096)
    assert "(evenly spaced samples)" in report.digraph_report("t", "s", 10000, sampled)[1]


def test_regions_report():
    scan = RegionScan((Region(0x401000, 4096, 7.91, 7.99), Region(0x500000, 1024, 7.6, 7.6)), 100, True)
    markdown, text = report.regions_report("Byte Atlas: high-entropy regions", HOSTILE, 102400, scan, 1024, 7.5,
                                           ["only partially scanned"])
    assert "[0x401000](binaryninja://?expr=0x401000)" in markdown
    assert r"| 0x402000 | 4,096 | \- | \- | \- | 7.91 | 7.99 | \- | \- | \- |" in markdown
    assert "list truncated" in markdown
    assert "<script>" not in markdown and "&lt;script&gt;" in markdown
    assert r"\[link\]" in markdown and r"\|" in markdown
    assert "only partially scanned" in markdown
    assert "7.50 bits/byte" in markdown and "1,024 bytes" in markdown
    assert "End (exclusive)" in markdown and "Ranges are half-open" in markdown
    assert "0x401000" in text and "0x402000" in text and "End (exclusive)" in text
    assert "only partially scanned" in text
    assert "Entropy profile" not in markdown


def test_regions_report_with_context_profile_and_relative_threshold():
    stats = RandomnessStats(4096, False, 250.0, 0.55, 0.01, "likely encrypted or random (uniform byte frequencies)")
    rows = [
        RegionRow(Region(0x2000, 4096, 7.9, 7.95), 0x402000, 0x2000, "UPX1", "rwx", True, stats),
        RegionRow(Region(0x9000, 2048, 7.8, 7.9), None, 0x9000, "not mapped (overlay)", "", None,
                  RandomnessStats(1 << 22, True, 900.0, 0.0, 0.2, "likely compressed")),
        RegionRow(Region(0xA000, 1024, 7.8, 7.9), 0x40A000, 0xA000, "", "", False),
    ]
    scan = RegionScan(tuple(row.region for row in rows), 40, False)
    markdown, text = report.regions_report("T", "file", 40960, scan, 256, 7.2, rows=rows, relative=True,
                                           merge_gap=2, profile_png=b"\x89PNG", ticks=[("0%", "0x0", "0x400000")])
    assert ("| [0x402000](binaryninja://?expr=0x402000) | 0x403000 | 4,096 | UPX1 | rwx | yes | 7.90 | 7.95 | "
            "0.550 |") in markdown
    assert r"| file 0x9000 | file 0x9800 | 2,048 | not mapped \(overlay\) | \- | \- |" in markdown
    assert r"0.000 \(sampled\) | \+0.200 | likely compressed |" in markdown
    assert r"| 0.550 | \+0.010 | likely encrypted" in markdown and "Serial correlation" in text
    no_serial = RegionRow(Region(0, 2048, 7.9, 7.9), 0x1000, 0, stats=RandomnessStats(2048, False, 1.0, 0.5, None, "x"))
    assert "| n/a | x |" in report.regions_report("T", "f", 1, RegionScan((no_serial.region,), 2, False), 256, 7.2,
                                                  rows=[no_serial])[0]
    assert r"| 1,024 | \- | \- | no |" in markdown
    assert "random data scores 8.0 at any block size (about 6.46 bits/byte for 256-byte blocks)" in text
    assert re.search(r"^Merge gap +2 low blocks$", text, re.M)
    assert "![Entropy against offset](data:image/png;base64,iVBORw==)" in markdown
    assert "| 0% | 0x0 | 0x400000 |" in markdown
    bare = report.regions_report("T", "f", 1, RegionScan((), 0, False), 256, 7.2, profile_png=b"PNG")[0]
    assert "## Entropy profile" in bare and "| Position |" not in bare
    single = renderer.hilbert_map(b"ab", 0, "value")
    html_text = report.hilbert_report("T", "f", 2, single)[0]
    assert "tiles: hover" not in html_text and len(_embedded_pngs(html_text)) == 1
    one = report.regions_report("T", "f", 1, RegionScan((), 0, False), 256, 7.2, merge_gap=1)[1]
    assert re.search(r"^Merge gap +1 low block$", one, re.M)
    with pytest.raises(InputError):
        report.regions_report("T", "f", 1, scan, 256, 7.2, rows=[object()])


def test_control_characters_cannot_break_the_markdown_table():
    hostile = "evil\n| x | y |\r\nmore\x00\x1b\x7f"
    rows = [
        RegionRow(Region(0x2000, 4096, 7.9, 7.95), 0x402000, 0x2000, hostile, "rw\n-", True),
        RegionRow(Region(0x9000, 2048, 7.8, 7.9), None, 0x9000, hostile, "", None),
    ]
    scan = RegionScan(tuple(row.region for row in rows), 40, False)
    markdown, _ = report.regions_report("Byte Atlas: regions - a\nb.exe\r# heading", 'file "x\ny"', 40960, scan,
                                        1024, 7.2, ["note\nwith | a break"], rows=rows)
    lines = markdown.split("\n")
    assert len([line for line in lines if line.startswith(("| [0x", "| file"))]) == len(rows)
    assert not any(line.startswith(("| x", "more", 'y"', "b.exe", "# heading", "with")) for line in lines)
    assert lines[0] == r"# Byte Atlas: regions \- a b.exe \# heading"
    assert not any(character in markdown for character in "\r\x00\x1b\x7f")
    assert r"evil \| x \| y \|  more" in markdown


def test_regions_report_without_regions():
    markdown, text = report.regions_report("t", "src", 10, RegionScan((), 1, False), 1024, 7.5)
    assert "No block reached the threshold." in markdown
    assert "No block reached the threshold." in text
    assert "(list truncated" not in markdown


def test_truncated_region_counts_are_lower_bounds():
    found = (Region(0x1000, 1024, 7.9, 8.0), Region(0x3000, 1024, 7.9, 8.0))
    markdown, text = report.regions_report("t", "src", 0x10000, RegionScan(found, 40, True, 7), 1024, 7.5)
    summary = "at least 9 (2 listed; list truncated by the region limit, byte_atlas.regionLimit)"
    assert summary in text and r"| Regions | at least 9 \(2 listed; list truncated" in markdown
    assert "| Regions | 2 |" not in markdown
    # a truncated scan that did not count what it left out still left out at least one region
    uncounted, _ = report.regions_report("t", "src", 0x10000, RegionScan(found, 40, True), 1024, 7.5)
    assert r"at least 3 \(2 listed;" in uncounted
    exact, _ = report.regions_report("t", "src", 0x10000, RegionScan(found, 40, False), 1024, 7.5)
    assert "| Regions | 2 |" in exact and "listed; list truncated" not in exact


def test_legends():
    entropy_legend = report.hilbert_legend("entropy", 256)
    top = entropy.expected_random_entropy(256)
    assert [label for label, _ in entropy_legend][:4] == [f"{v * top:.2f} bits/byte" for v in (0, 0.25, 0.5, 0.75)]
    assert entropy_legend[-1] == (f"{top:.2f} bits/byte or more: what random data scores in 256-byte windows",
                                  (255, 0, 0))
    assert report.hilbert_legend("entropy", 16)[-1][0].startswith("3.94 bits/byte or more")
    assert len(report.hilbert_legend("class")) == 5
    assert len(report.hilbert_legend("class", blend=True)) == 6
    assert report.hilbert_legend("value")[-1] == ("0xFF", (255, 255, 255))
    assert report.hilbert_legend("value", unbacked=True)[-1][1] == (96, 0, 96)
    with pytest.raises(InputError):
        report.hilbert_legend("nope")
    assert report.digraph_legend(0) == [("never", (0, 0, 0))]
    assert [label for label, _ in report.digraph_legend(1)] == ["never", "1 time"]
    assert [label for label, _ in report.digraph_legend(100)] == ["never", "1 time", "10 times", "100 times"]
    assert report.digraph_legend(100)[-1][1] == (255, 255, 255)
    assert report.blend_example() == (20, 50, 110)  # half black, half printable blue (40, 100, 220), rounded up


def test_documents_escape_everything():
    html_text = report.html_document(HOSTILE, [(HOSTILE, HOSTILE)], swatches=[(HOSTILE, (1, 2, 3))], notes=[HOSTILE])
    assert "<script>" not in html_text and html_text.count("&lt;script&gt;") == 5  # title, key, value, swatch, note
    assert "<img" not in html_text
    bare = report.html_document("T", [], png=b"\x89PNG", display=64)
    assert 'width="64"' in bare and "bgcolor" not in bare and "<p>" in bare
    text = report.text_document("T", [("a", "1"), ("longer key", "2")], swatches=[("s", (0, 0, 0))], notes=["n"])
    assert text.splitlines()[:4] == ["T", "=", "a".ljust(10) + "  1", "longer key  2"]
    assert "#000000  s" in text and text.endswith("n\n")


@pytest.mark.parametrize("name,kind,expected", [
    ("sample.exe", "hilbert-entropy", "sample.exe.hilbert-entropy.png"),
    ("../../etc/passwd", "byte-pairs", "_.._etc_passwd.byte-pairs.png"),
    ("", "x", "untitled.x.png"),
    (None, "x", "untitled.x.png"),
    ("a b:c*?", "x", "a_b_c_.x.png"),
])
def test_image_file_name(name, kind, expected):
    assert report.image_file_name(name, kind) == expected


def test_image_file_name_rejects_bad_kinds():
    for kind in ("", None, 3):
        with pytest.raises(InputError):
            report.image_file_name("x", kind)


def test_reports_check_their_inputs():
    with pytest.raises(InputError):
        report.hilbert_report("t", "s", 1, object())
    with pytest.raises(InputError):
        report.digraph_report("t", "s", 1, object())
    with pytest.raises(InputError):
        report.regions_report("t", "s", 1, object(), 1, 7.5)
    with pytest.raises(InputError):
        report.regions_report("t", "s", 1, RegionScan((), 0, False), 1, "7.5")


# -- sampling notes ------------------------------------------------------------------------


def test_one_byte_samples_are_described_in_the_singular():
    data = random_bytes(seeded(31), 100000)
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "class", max_bytes=300)
    assert result.sampled and result.sample == 1
    text = report.hilbert_report("T", "f", len(data), result)[1]
    assert "evenly spaced samples of 1 byte per pixel" in text
    assert "every pixel was computed from 1 byte in the middle of its chunk" in text
    assert not re.search(r"1 bytes", text) and "Entropy" not in text


def test_entropy_maps_that_read_everything_say_why():
    data = random_bytes(seeded(32), 32768)
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 6, "entropy", max_bytes=4096)
    text = report.hilbert_report("T", "f", len(data), result)[1]
    assert ("The source holds 32,768 bytes, more than byte_atlas.maxBytes (4,096), but samples that fit it would "
            "have been shorter than the entropy window (256 bytes)") in text
    assert "all 32,768 bytes (32.0 KiB) were read" in text
    assert re.search(r"^Bytes read +32,768 bytes \(32\.0 KiB\) \(every byte\)$", text, re.M)
    assert "Warning" not in text
    single = renderer.hilbert_map_source(bytes_reader(bytes(200)), 200, 4, "value", max_bytes=100)
    assert "every pixel shows a single byte, so all of them were read" in report.hilbert_report("T", "f", 200,
                                                                                                single)[1]
    unlimited = renderer.hilbert_map(data, 6, "entropy")
    text = report.hilbert_report("T", "f", len(data), unlimited)[1]
    assert "maxBytes" not in text and "Bytes read" not in text


def test_shortened_entropy_windows_are_warned_about():
    data = random_bytes(seeded(33), 1 << 20)
    result = renderer.hilbert_map_source(bytes_reader(data), len(data), 4, "entropy", window=4096, max_bytes=1 << 16)
    text = report.hilbert_report("T", "f", len(data), result)[1]
    assert "Warning: the entropy window was shortened from the configured 4,096 bytes to 256 bytes" in text
    assert "(shortened from the configured 4,096 bytes)" in text
    assert "what random data scores in 256-byte windows" in text  # the legend matches the window used
    short = renderer.hilbert_map(bytes(100), 3, "entropy")
    text = report.hilbert_report("T", "f", 100, short)[1]
    assert "shorter than the configured entropy window (256 bytes), so every pixel uses all 100 bytes" in text
    assert "Warning" not in text


def test_windows_capped_at_the_maximum_are_described(monkeypatch):
    monkeypatch.setattr(renderer, "MAX_WINDOW", 1024)
    result = renderer.hilbert_map(bytes(4096), 0, "entropy")
    text = report.hilbert_report("T", "f", 4096, result)[1]
    assert re.search(r"^Entropy window +1,024 bytes from the middle of each pixel \(the longest window\)$", text, re.M)


# -- axis labels ---------------------------------------------------------------------------


def _top_labels(html_text):
    return [int(v) for v in re.findall(r'valign="bottom"><small>(\d+)</small>', html_text)]


def _left_labels(html_text):
    return [int(v) for v in re.findall(r'valign="top"><small>(\d+)&nbsp;</small>', html_text)]


@pytest.mark.parametrize("order,step", [(9, 32), (10, 64)])
def test_large_maps_are_labelled_at_every_tile(order, step):
    result = renderer.hilbert_map(bytes(1000), order, "value")
    html_text = report.hilbert_report("T", "f", 1000, result)[0]
    expected = list(range(0, 1 << order, step))
    assert _top_labels(html_text) == expected and _left_labels(html_text) == expected
    assert f'colspan="1" width="{step}"' in html_text and f'rowspan="1" height="{step}"' in html_text
    assert f"16 x 16 tiles of {step} x {step} pixels" in html_text
    assert "x and y pixel coordinates of the tile corners" in html_text


@pytest.mark.parametrize("order,labels", [
    (4, list(range(0, 16, 2))),  # 16 tiles of 1 pixel shown 16 x 16: every other tile, 32 display pixels apart
    (6, list(range(0, 64, 8))),
    (2, [0, 1, 2, 3]),  # 4 tiles shown 64 x 64
])
def test_small_maps_keep_labels_apart(order, labels):
    result = renderer.hilbert_map(bytes(10), order, "value")
    html_text = report.hilbert_report("T", "f", 10, result)[0]
    assert _top_labels(html_text) == labels and _left_labels(html_text) == labels
    assert html_text.count("<tr>") >= len(labels)


def test_single_pixel_map_has_one_label_and_no_tile_intro():
    html_text = report.hilbert_report("T", "f", 1, renderer.hilbert_map(b"x", 0, "value"))[0]
    assert _top_labels(html_text) == [0] and _left_labels(html_text) == [0]
    assert "tiles of" not in html_text and "x and y pixel coordinates" in html_text


def test_label_step():
    assert report._label_step(16, 32) == 1
    assert report._label_step(16, 16) == 2
    assert report._label_step(16, 8) == 4
    assert report._label_step(1, 1) == 1  # never more than the number of tiles
    assert report._label_step(2, 1) == 2


def test_go_to_pixel_note_says_where_coordinates_come_from():
    text = report.hilbert_report("T", "f", 10, renderer.hilbert_map(bytes(10), 3, "value"))[1]
    assert "read x and y off the edge labels and the tile tooltips" in text
    assert "Save Last Image As..." in text and "image viewer" in text


# -- entropy profile ticks -----------------------------------------------------------------


def test_profile_ticks_name_one_byte_each():
    spans = SourceMap([Span(0, 0x1000, 0, None, "headers"), Span(0x1000, 0x8000, 0x1000, 0x401000, ".text")])
    rows = report.profile_ticks(spans, 4)
    assert rows == [
        ("0% from the left", "0x0", "not mapped"),
        ("25% from the left", "0x2400", "0x402400"),
        ("50% from the left", "0x4800", "0x404800"),
        ("75% from the left", "0x6c00", "0x406c00"),
        ("100% from the left (last byte)", "0x8fff", "0x408fff"),
    ]
    for _, offset, address in rows[1:]:
        assert int(address, 16) - int(offset, 16) == 0x400000  # offset and address name the same byte
    assert len(report.profile_ticks(spans)) == 9


def test_profile_ticks_of_tiny_and_empty_sources():
    one = SourceMap([Span(0, 1, 0, 0x5000, "x")])
    assert report.profile_ticks(one, 2) == [("0% from the left", "0x0", "0x5000"),
                                            ("50% from the left", "0x0", "0x5000"),
                                            ("100% from the left (last byte)", "0x0", "0x5000")]
    assert report.profile_ticks(SourceMap([])) == []
    with pytest.raises(InputError):
        report.profile_ticks([Span(0, 1, 0, 0, "x")])
    with pytest.raises(InputError):
        report.profile_ticks(one, 0)


def test_regions_report_lists_a_bounded_number_of_rows():
    count = report.MAX_REGION_ROWS + 500
    found = tuple(Region(0x1000 + 0x100 * index, 0x80, 7.9, 7.95) for index in range(count))
    markdown, text = report.regions_report("t", "src", 0x1000 + 0x100 * count, RegionScan(found, count, False),
                                           1024, 7.2)
    assert markdown.count("](binaryninja://?expr=") == report.MAX_REGION_ROWS
    assert f"{count:,}" in markdown and f"first {report.MAX_REGION_ROWS:,} of the {count:,} regions" in text
    last_listed = f"{0x1000 + 0x100 * (report.MAX_REGION_ROWS - 1):#x}"
    first_hidden = f"{0x1000 + 0x100 * report.MAX_REGION_ROWS:#x}"
    assert last_listed in markdown and first_hidden not in markdown and first_hidden not in text
    small, _ = report.regions_report("t", "src", 0x2000, RegionScan(found[:3], 3, False), 1024, 7.2)
    assert "are listed" not in small


def test_unlisted_region_lines_cover_exactly_the_rows_the_report_drops():
    count = report.MAX_REGION_ROWS + 3
    found = tuple(Region(0x1000 + 0x100 * index, 0x80, 7.9, 7.95) for index in range(count))
    rows = [report.RegionRow(region, region.start, region.start) for region in found]
    rows[-1] = report.RegionRow(found[-1], None, 0x9000)  # an unmapped region is listed by file offset
    lines = report.unlisted_region_lines(rows)
    assert lines[0].split()[0] == "Start" and "Serial correlation" in lines[0]
    body = "\n".join(lines[1:])
    for index in range(report.MAX_REGION_ROWS, count - 1):
        assert f"{0x1000 + 0x100 * index:#x}" in body
    assert "file 0x9000" in body and "not mapped" in body
    assert f"{0x1000 + 0x100 * (report.MAX_REGION_ROWS - 1):#x}" not in body
    assert report.unlisted_region_lines(rows[:report.MAX_REGION_ROWS]) == []
    assert report.unlisted_region_lines([]) == []
    with pytest.raises(InputError):
        report.unlisted_region_lines([object()])


@pytest.mark.parametrize("bad", [None, 5, 1.5, "rows", b"rows", bytearray(b"rows")])
def test_unlisted_region_lines_rejects_a_non_sequence_with_input_error(bad):
    with pytest.raises(InputError, match="sequence of RegionRow"):
        report.unlisted_region_lines(bad)


def test_capped_region_note_says_where_the_other_rows_go_and_that_annotate_marks_mapped_starts():
    count = report.MAX_REGION_ROWS + 7
    found = tuple(Region(0x1000 + 0x100 * index, 0x80, 7.9, 7.95) for index in range(count))
    _, text = report.regions_report("t", "src", 0x1000 + 0x100 * count, RegionScan(found, count, False), 1024, 7.2)
    assert (f"Only the first {report.MAX_REGION_ROWS:,} of the {count:,} regions are listed here; the other 7 are "
            "written to the log. Annotate marks every mapped region start with a comment") in " ".join(text.split())
