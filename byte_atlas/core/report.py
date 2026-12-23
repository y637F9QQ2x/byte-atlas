"""Report documents (HTML, Markdown and plain text) built from core results.

All user-controlled text (file names, labels, section names) is escaped for
the target format before it is embedded.  Address ranges are always written
half-open, ``[start, end)``, and say so.
"""

from __future__ import annotations

import base64
import html
import math
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Tuple

from .colormap import CLASS_COLORS, UNBACKED_COLOR, Rgb, entropy_to_rgb, heat_to_rgb, hex_color, value_to_rgb
from .entropy import expected_random_entropy
from .errors import InputError
from .fileio import safe_file_name
from .navigation import pixel_of_offset, tiles
from .png_writer import write_png_rgb
from .profile import tick_offsets
from .regions import Region, RegionScan
from .renderer import BACKGROUND, MODES, DigraphMap, HilbertMap, crop
from .sources import SourceMap, Span
from .statistics import RandomnessStats
from .validation import as_bytes, as_int, as_real

__all__ = [
    "MODE_TITLES",
    "MIN_DISPLAY",
    "MAX_SPAN_ROWS",
    "MAX_REGION_ROWS",
    "LINK_PREFIX",
    "Fact",
    "Swatch",
    "RegionRow",
    "human_size",
    "format_size",
    "data_uri",
    "report_title",
    "hilbert_legend",
    "digraph_legend",
    "html_document",
    "text_document",
    "hilbert_report",
    "digraph_report",
    "regions_report",
    "unlisted_region_lines",
    "profile_ticks",
    "image_file_name",
]

Fact = Tuple[str, str]
Swatch = Tuple[str, Rgb]

MODE_TITLES: Mapping[str, str] = MappingProxyType({"entropy": "Entropy", "class": "Byte class", "value": "Byte value"})
#: Images smaller than this are displayed scaled up (by a power of two) to this size.
MIN_DISPLAY = 256
#: Most rows of the "where the bytes come from" table.
MAX_SPAN_ROWS = 64
#: Most rows of the high-entropy region table (a larger table is too slow to lay out in the report view).
MAX_REGION_ROWS = 2000
#: Columns of the high-entropy region table.
_REGION_HEADER = ("Start", "End (exclusive)", "Length", "Section", "Perms", "Code", "Mean (bits/byte)", "Peak",
                  "Chi-square p", "Serial correlation", "Likely")
#: Links in reports navigate the view that shows the report.
LINK_PREFIX = "binaryninja://?expr="

_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|~-])")
#: C0 control characters and DEL: a CR or LF would end a table row or heading early.
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_UNITS = ("KiB", "MiB", "GiB", "TiB", "PiB")


def human_size(size: int) -> str:
    """Binary-prefixed size such as ``"1.5 KiB"`` (plain ``"N bytes"`` below 1 KiB)."""
    count = as_int(size, "size", 0)
    if count < 1024:
        return f"{count} bytes"
    value = float(count)
    unit = _UNITS[0]
    for unit in _UNITS:
        value /= 1024.0
        if value < 1024.0:
            break
    return f"{value:.1f} {unit}"


def format_size(size: int) -> str:
    """``"1,536 bytes (1.5 KiB)"``; the parenthesis is omitted below 1 KiB."""
    count = as_int(size, "size", 0)
    text = f"{count:,} bytes"
    return text if count < 1024 else f"{text} ({human_size(count)})"


def data_uri(png: Any) -> str:
    """Embed PNG bytes as a ``data:image/png;base64,...`` URI."""
    return "data:image/png;base64," + base64.b64encode(as_bytes(png, "png")).decode("ascii")


def _escape_markdown(text: str) -> str:
    """One line of Markdown showing ``text`` literally (control characters become spaces)."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", html.escape(_CONTROL.sub(" ", str(text)), quote=False))


def _range(start: int, end: int) -> str:
    return f"[{start:#x}, {end:#x})"


def _count(number: int, unit: str) -> str:
    """``"1 byte"``, ``"2 bytes"``, ``"1,024 bytes"``."""
    return f"{number:,} {unit}{'' if number == 1 else 's'}"


def report_title(kind: str, view: Any, selection: Optional[Tuple[int, int]] = None) -> str:
    """``"Byte Atlas: entropy map - sample.exe [0x401000, 0x402000)"`` (the range only for selections)."""
    if not isinstance(kind, str) or not kind:
        raise InputError("kind must be a non-empty string")
    name = view if isinstance(view, str) and view else "untitled"
    title = f"Byte Atlas: {kind} - {name}"
    if selection is not None:
        start = as_int(selection[0], "selection start", 0)
        title += " " + _range(start, start + as_int(selection[1], "selection length", 0))
    return title


def hilbert_legend(mode: str, window: int = 256, *, blend: bool = False, unbacked: bool = False) -> List[Swatch]:
    """Colour legend for a Hilbert map ``mode`` (entropy labels depend on ``window``)."""
    legend: List[Swatch]
    if mode == "entropy":
        size = as_int(window, "window", 1)
        top = expected_random_entropy(size)
        legend = [(f"{fraction * top:.2f} bits/byte", entropy_to_rgb(fraction)) for fraction in (0.0, 0.25, 0.5, 0.75)]
        legend.append((f"{top:.2f} bits/byte or more: what random data scores in {size:,}-byte windows",
                       entropy_to_rgb(1.0)))
    elif mode == "class":
        names = (
            "0x00 (zero byte)",
            "0x20-0x7E (printable ASCII)",
            "0x01-0x1F, 0x7F (ASCII control)",
            "0x80-0xFE (high byte)",
            "0xFF (padding, erased flash)",
        )
        legend = list(zip(names, CLASS_COLORS))
        if blend:
            legend.append(("mixed pixels blend these colours by share", blend_example()))
    elif mode == "value":
        legend = [(f"0x{value:02X}", value_to_rgb(value)) for value in (0x00, 0x40, 0x80, 0xC0, 0xFF)]
    else:
        raise InputError(f"mode must be one of {', '.join(MODES)}; got {mode!r}")
    if unbacked:
        legend.append(("zero-fill memory with no file bytes behind it (.bss)", UNBACKED_COLOR))
    return legend


def blend_example() -> Rgb:
    """Colour of a pixel that is half zero bytes and half printable ASCII when blending."""
    zero, printable = CLASS_COLORS[0], CLASS_COLORS[1]
    return ((zero[0] + printable[0] + 1) // 2, (zero[1] + printable[1] + 1) // 2, (zero[2] + printable[2] + 1) // 2)


def digraph_legend(peak: int) -> List[Swatch]:
    """Colour legend for a byte-pair map whose most frequent pair occurs ``peak`` times."""
    top = as_int(peak, "peak", 0)
    legend: List[Swatch] = [("never", (0, 0, 0))]
    if not top:
        return legend
    scale = math.log1p(top)
    for count in sorted({1, max(1, int(round(math.sqrt(top)))), top}):
        legend.append((f"{count:,} time{'s' if count != 1 else ''}", heat_to_rgb(math.log1p(count) / scale)))
    return legend


def _facts_html(facts: Sequence[Fact]) -> List[str]:
    esc = html.escape
    parts = ['<table cellpadding="2">']
    for key, value in facts:
        parts.append(f"<tr><td><b>{esc(key)}</b></td><td>{esc(value)}</td></tr>")
    parts.append("</table>")
    return parts


def _swatches_html(swatches: Sequence[Swatch]) -> List[str]:
    if not swatches:
        return []
    parts = ['<table cellpadding="2">']
    for label, rgb in swatches:
        parts.append(f'<tr><td bgcolor="{hex_color(rgb)}" width="28">&nbsp;</td><td>{html.escape(label)}</td></tr>')
    parts.append("</table>")
    return parts


def html_document(
    title: str,
    facts: Sequence[Fact],
    *,
    png: Optional[bytes] = None,
    display: int = 0,
    swatches: Sequence[Swatch] = (),
    notes: Iterable[str] = (),
    body: Sequence[str] = (),
    after: Sequence[str] = (),
) -> str:
    """A small, Qt-friendly HTML page: title, facts, the image (or ``body``), a legend, notes and ``after``.

    ``body`` and ``after`` are trusted HTML fragments built by this module.
    """
    esc = html.escape
    parts = ["<html><body>", f"<h2>{esc(title)}</h2>"]
    parts.extend(_facts_html(facts))
    if png is not None:
        size = as_int(display, "display", 1)
        parts.append(f'<p><img src="{data_uri(png)}" width="{size}" height="{size}" alt="{esc(title)}"/></p>')
    parts.extend(body)
    parts.extend(_swatches_html(swatches))
    for note in notes:
        parts.append(f"<p>{esc(note)}</p>")
    parts.extend(after)
    parts.append("</body></html>")
    return "\n".join(parts)


def text_document(
    title: str, facts: Sequence[Fact], *, swatches: Sequence[Swatch] = (), notes: Iterable[str] = ()
) -> str:
    """Plain-text equivalent of :func:`html_document` (the image itself is omitted)."""
    lines = [title, "=" * len(title)]
    width = max((len(key) for key, _ in facts), default=0)
    lines.extend(f"{key.ljust(width)}  {value}" for key, value in facts)
    if swatches:
        lines.append("")
        lines.append("Legend:")
        lines.extend(f"  {hex_color(rgb)}  {label}" for label, rgb in swatches)
    for note in notes:
        lines.append("")
        lines.append(note)
    return "\n".join(lines) + "\n"


def _text_table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> List[str]:
    widths = [max(len(str(cell)) for cell in column) for column in zip(header, *rows)]
    lines = ["  " + "  ".join(str(cell).ljust(width) for cell, width in zip(header, widths)).rstrip()]
    for row in rows:
        lines.append("  " + "  ".join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip())
    return lines


def _bytes_fact(length: int, available: int) -> str:
    if length >= available:
        return format_size(length)
    return f"{format_size(length)} of {available:,}"


def _check_spans(spans: Any) -> Tuple[Span, ...]:
    if isinstance(spans, (str, bytes)):
        raise InputError("spans must be a sequence of Span objects")
    checked = tuple(spans)
    if not all(isinstance(span, Span) for span in checked):
        raise InputError("spans must be a sequence of Span objects")
    return checked


def _first_mapped(spans: Sequence[Span], start: int, end: int) -> Optional[int]:
    for span in spans:
        if span.end > start and span.offset < end and span.address is not None:
            offset = max(start, span.offset)
            return span.address + (offset - span.offset)
    return None


def _names(spans: Sequence[Span], start: int, end: int) -> List[str]:
    names: List[str] = []
    for span in spans:
        if span.end > start and span.offset < end and span.name not in names:
            names.append(span.name)
    return names


#: Axis labels of a Hilbert map are at least this many display pixels apart.
_MIN_LABEL_SPACING = 32


def _label_step(count: int, cell: int) -> int:
    """Label every ``step``-th of ``count`` tiles of ``cell`` display pixels (``step`` divides ``count``)."""
    step = 1
    while step < count and step * cell < _MIN_LABEL_SPACING:
        step *= 2
    return step


def _tile_grid(result: HilbertMap, spans: Sequence[Span], display: int) -> List[str]:
    """The map as a table of clickable tiles, each linking to the first address it shows.

    Pixel coordinates label the top (x) and left (y) edges at tile corners, so
    that a pixel can be read off the map for Go to Pixel.
    """
    layout = result.layout
    grid = tiles(layout)
    count = len(grid)
    scale = display // layout.side
    cell = display // count
    step = _label_step(count, cell)
    transparent = tuple(BACKGROUND) if result.transparent else None
    parts = ['<table cellspacing="0" cellpadding="0" border="0">', "<tr><td></td>"]
    for column in range(0, count, step):
        parts.append(f'<td colspan="{step}" width="{cell * step}" align="left" valign="bottom">'
                     f"<small>{grid[0][column].x}</small></td>")
    parts.append("</tr>")
    for index, row in enumerate(grid):
        parts.append("<tr>")
        if index % step == 0:
            parts.append(f'<td rowspan="{step}" height="{cell * step}" align="right" valign="top">'
                         f"<small>{row[0].y}&nbsp;</small></td>")
        for tile in row:
            pixels = crop(result.canvas, layout.side, tile.x, tile.y, tile.size, tile.size)
            png = write_png_rgb(pixels, tile.size, tile.size, transparent=transparent if bytes(BACKGROUND) in pixels
                                else None)
            size = tile.size * scale
            if tile.start < tile.end:
                tip = (f"pixels x {tile.x}-{tile.x + tile.size - 1}, y {tile.y}-{tile.y + tile.size - 1}: "
                       f"source offsets {_range(tile.start, tile.end)}")
                names = _names(spans, tile.start, tile.end)
                if names:
                    tip += " in " + ", ".join(names[:4]) + (", ..." if len(names) > 4 else "")
                address = _first_mapped(spans, tile.start, tile.end)
            else:
                tip, address = "no data", None
            image = (f'<img src="{data_uri(png)}" width="{size}" height="{size}" '
                     f'title="{html.escape(tip)}" alt=""/>')
            if address is not None:
                tip += f"; click to go to {address:#x}"
                image = f'<a href="{LINK_PREFIX}{address:#x}" title="{html.escape(tip)}">{image}</a>'
            parts.append(f"<td>{image}</td>")
        parts.append("</tr>")
    parts.append("</table>")
    size = grid[0][0].size
    intro = ""
    if count > 1:
        intro = (f"The map in {count} x {count} tiles of {size} x {size} pixel{'s' if size != 1 else ''}: hover "
                 "over a tile to see which pixels and bytes it shows, click it to go to its first address. ")
    parts.insert(0, f"<p>{intro}The numbers along the top and left edges are the x and y pixel coordinates of "
                    "the tile corners next to them.</p>")
    return parts


def _span_rows(result: HilbertMap, spans: Sequence[Span]) -> Tuple[List[List[str]], List[Optional[int]], int]:
    layout = result.layout
    rows: List[List[str]] = []
    links: List[Optional[int]] = []
    for span in spans[:MAX_SPAN_ROWS]:
        first = pixel_of_offset(layout, span.offset)
        last = pixel_of_offset(layout, span.end - 1)
        where = "not mapped" if span.address is None else _range(span.address, span.address + span.length)
        rows.append([
            span.name + (" (zero-fill)" if span.unbacked else ""),
            _range(span.offset, span.end),
            where,
            span.perms or "-",
            f"({first[0]}, {first[1]})",
            f"({last[0]}, {last[1]})",
        ])
        links.append(span.address)
    return rows, links, max(len(spans) - MAX_SPAN_ROWS, 0)


_SPAN_HEADER = ("Name", "Source offsets", "Addresses", "Perms", "First pixel", "Last pixel")


def hilbert_report(
    title: str,
    source_label: str,
    available: int,
    result: HilbertMap,
    notes: Iterable[str] = (),
    *,
    spans: Sequence[Span] = (),
    marker_address: Optional[int] = None,
) -> Tuple[str, str]:
    """Return ``(html, text)`` describing a rendered Hilbert map.

    ``spans`` (from the source map) let the report name what each part of the
    map shows and link tiles to addresses.
    """
    if not isinstance(result, HilbertMap):
        raise InputError("result must be a HilbertMap")
    pieces = _check_spans(spans)
    layout = result.layout
    total = as_int(available, "available", 0)
    per_pixel = layout.bytes_per_pixel
    facts: List[Fact] = [
        ("Source", str(source_label)),
        ("Bytes", _bytes_fact(layout.length, total)),
        ("Image", f"{layout.side} x {layout.side} pixels (Hilbert curve order {layout.order})"),
        ("Bytes per pixel", f"{per_pixel:,}"),
        ("Pixels with data", f"{layout.pixels_used:,} of {layout.capacity:,}"),
        ("Mode", MODE_TITLES[result.mode] + (" (colours blended by share)" if result.blend else "")),
    ]
    if result.mode == "entropy":
        window = _count(result.window, "byte")
        if result.sampled:
            window += " sampled from the middle of each pixel"
        elif result.window < per_pixel:
            window += " from the middle of each pixel (the longest window)"
        if result.window_shrunk:
            window += f" (shortened from the configured {_count(result.requested_window, 'byte')})"
        facts.append(("Entropy window", window))
    if result.sampled:
        facts.append(("Bytes read", f"{format_size(result.bytes_read)} (evenly spaced samples of "
                                    f"{_count(result.sample, 'byte')} per pixel)"))
    elif result.read_everything:
        facts.append(("Bytes read", f"{format_size(result.bytes_read)} (every byte)"))
    if result.marker is not None:
        where = f"{marker_address:#x}" if isinstance(marker_address, int) else "marked offset"
        facts.append(("Marked address", f"{where} at pixel ({result.marker[0]}, {result.marker[1]}), yellow crosshair"))
    all_notes = [
        f"Each pixel covers {per_pixel:,} byte{'s' if per_pixel != 1 else ''}: pixel number i along the curve "
        f"shows source offsets [i x {per_pixel:,}, (i + 1) x {per_pixel:,}). The curve starts in the top-left "
        "corner and ends in the top-right corner. Byte Atlas > Hilbert Map > Go to Pixel... jumps to the "
        "address of one pixel of this map: read x and y off the edge labels and the tile tooltips, or save the "
        "image (Save Last Image As...) and point at the pixel in an image viewer that shows the cursor position.",
    ]
    all_notes.extend(_budget_notes(result))
    if result.transparent:
        all_notes.append("Pixels without data are transparent (they show the report background).")
    elif layout.pixels_used < layout.capacity:
        all_notes.append("Pixels without data are magenta.")
    if result.boundaries:
        all_notes.append(f"{result.boundaries:,} section or segment boundar{'y is' if result.boundaries == 1 else 'ies are'} "
                         "outlined (pixels lightened or darkened along the edge).")
    all_notes.extend(notes)
    swatches = hilbert_legend(result.mode, result.window or 256, blend=result.blend, unbacked=result.unbacked)
    display = max(layout.side, MIN_DISPLAY)
    body: List[str] = []
    after: List[str] = []
    text_extra: List[str] = []
    if result.canvas and layout.length:
        body = _tile_grid(result, pieces, display)
    if pieces and layout.length:
        rows, links, hidden = _span_rows(result, pieces)
        after.append("<h3>Where the bytes come from</h3>")
        after.append('<table cellpadding="2" border="1" cellspacing="0">')
        after.append("<tr>" + "".join(f"<th>{html.escape(cell)}</th>" for cell in _SPAN_HEADER) + "</tr>")
        for row, address in zip(rows, links):
            cells = [html.escape(cell) for cell in row]
            if address is not None:
                cells[2] = f'<a href="{LINK_PREFIX}{address:#x}">{cells[2]}</a>'
            after.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        after.append("</table>")
        if hidden:
            after.append(f"<p>{hidden:,} more pieces are not listed.</p>")
        text_extra = ["", "Where the bytes come from (ranges are [start, end): end exclusive):"]
        text_extra.extend(_text_table(_SPAN_HEADER, rows))
        if hidden:
            text_extra.append(f"  ... {hidden:,} more pieces are not listed")
    html_text = html_document(
        title,
        facts,
        png=None if body else result.png,
        display=display,
        swatches=swatches,
        notes=all_notes,
        body=body,
        after=after,
    )
    text = text_document(title, facts, swatches=swatches, notes=all_notes)
    if text_extra:
        text += "\n".join(text_extra) + "\n"
    return html_text, text


def _budget_notes(result: HilbertMap) -> List[str]:
    """What sampling (``byte_atlas.maxBytes``) did to the map, and any warning about the entropy window."""
    layout = result.layout
    budget = result.budget
    notes: List[str] = []
    if budget is not None and layout.length > budget:
        head = f"The source holds {layout.length:,} bytes, more than byte_atlas.maxBytes ({budget:,})"
        if result.sampled:
            text = (f"{head}: every pixel was computed from {_count(result.sample, 'byte')} in the middle of its "
                    "chunk, so the whole source is shown.")
            if result.samples_lengthened:
                text += (f" Entropy samples are never shorter than {_count(result.sample, 'byte')} (a window of a "
                         "few bytes cannot tell data from noise), so this map read "
                         f"{format_size(result.bytes_read)}, more than byte_atlas.maxBytes.")
        elif result.mode == "entropy":
            text = (f"{head}, but samples that fit it would have been shorter than the entropy window "
                    f"({_count(result.window, 'byte')}) and shown noise instead of the data, so all "
                    f"{format_size(result.bytes_read)} were read.")
        else:
            text = f"{head}, but every pixel shows a single byte, so all of them were read."
        notes.append(text)
    if result.window_shrunk:
        notes.append(f"Warning: the entropy window was shortened from the configured "
                     f"{_count(result.requested_window, 'byte')} to {_count(result.window, 'byte')} to stay close to "
                     "byte_atlas.maxBytes. Shorter windows score less reliably; raise byte_atlas.maxBytes or lower "
                     "byte_atlas.hilbertOrder to use the full window.")
    elif result.mode == "entropy" and result.window < result.requested_window:
        notes.append(f"The source is shorter than the configured entropy window "
                     f"({_count(result.requested_window, 'byte')}), so every pixel uses all "
                     f"{_count(result.window, 'byte')}.")
    return notes


def _pair_text(first: int, second: int) -> str:
    def char(value: int) -> str:
        return chr(value) if 0x20 <= value <= 0x7E else "."

    return f"0x{first:02X} 0x{second:02X} ('{char(first)}{char(second)}')"


def _axis_image(result: DigraphMap) -> List[str]:
    """The byte-pair image with hex labels every 0x20 along both axes (each byte value is 2 x 2 pixels)."""
    labels = [f"0x{value:02X}" for value in range(0, 256, 0x20)]
    parts = ['<table cellspacing="0" cellpadding="0" border="0">', "<tr><td></td>"]
    parts.extend(f'<td width="64" align="left"><small>{label}</small></td>' for label in labels)
    parts.append("</tr><tr><td valign=\"top\">")
    parts.append('<table cellspacing="0" cellpadding="0" border="0">')
    parts.extend(f'<tr><td height="64" valign="top"><small>{label}&nbsp;</small></td></tr>' for label in labels)
    parts.append("</table></td>")
    parts.append(f'<td colspan="8" valign="top"><img src="{data_uri(result.png)}" width="512" height="512" '
                 'alt="byte-pair map"/></td></tr></table>')
    return parts


def digraph_report(
    title: str, source_label: str, available: int, result: DigraphMap, notes: Iterable[str] = ()
) -> Tuple[str, str]:
    """Return ``(html, text)`` describing a rendered byte-pair map."""
    if not isinstance(result, DigraphMap):
        raise InputError("result must be a DigraphMap")
    if result.top:
        first, second, count = result.top[0]
        most = f"{_pair_text(first, second)}, {count:,} occurrence{'s' if count != 1 else ''}"
    else:
        most = "none (fewer than two bytes)"
    facts: List[Fact] = [
        ("Source", str(source_label)),
        ("Bytes", _bytes_fact(result.length, as_int(available, "available", 0))),
        ("Byte pairs counted", f"{result.pairs:,}"),
        ("Distinct pairs", f"{result.distinct:,} of 65,536"),
        ("Most frequent pair", most),
    ]
    if result.sampled:
        facts.append(("Bytes read", f"{format_size(result.bytes_read)} (evenly spaced samples)"))
    all_notes = [
        "Row = first byte (0x00 at the top), column = second byte (0x00 at the left); each byte value is "
        "2 x 2 pixels, so the labels mark every 0x20 values. Brightness is log(1 + count) relative to the "
        "most frequent pair.",
    ]
    all_notes.extend(notes)
    swatches = digraph_legend(result.peak)
    header = ("Pair", "Count", "Share")
    rows = [[_pair_text(a, b), f"{c:,}", f"{100.0 * c / result.pairs:.2f}%"] for a, b, c in result.top] if result.pairs else []
    after: List[str] = []
    if rows:
        after.append("<h3>Most frequent pairs</h3>")
        after.append('<table cellpadding="2" border="1" cellspacing="0">')
        after.append("<tr>" + "".join(f"<th>{cell}</th>" for cell in header) + "</tr>")
        after.extend("<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in row) + "</tr>" for row in rows)
        after.append("</table>")
    text = text_document(title, facts, swatches=swatches, notes=all_notes)
    if rows:
        text += "\n" + "\n".join(["Most frequent pairs:"] + _text_table(header, rows)) + "\n"
    return (
        html_document(title, facts, swatches=swatches, notes=all_notes, body=_axis_image(result), after=after),
        text,
    )


@dataclass(frozen=True)
class RegionRow:
    """One region with the context a report shows next to it."""

    region: Region
    #: Virtual address of the region start, ``None`` when it is not mapped.
    address: Optional[int]
    #: Source offset (file offset for the raw file) of the region start.
    offset: int
    section: str = ""
    perms: str = ""
    #: Whether functions overlap the region (``None`` when unknown or not mapped).
    code: Optional[bool] = None
    stats: Optional[RandomnessStats] = None


def _region_cells(row: RegionRow) -> Tuple[str, str, List[str]]:
    region = row.region
    if row.address is not None:
        start, end = f"{row.address:#x}", f"{row.address + region.length:#x}"
    else:
        start, end = f"file {row.offset:#x}", f"file {row.offset + region.length:#x}"
    code = "-" if row.code is None else ("yes" if row.code else "no")
    stats = row.stats
    if stats is None:
        chi, serial, hint = "-", "-", "-"
    else:
        chi = f"{stats.p_value:.3f}" + (" (sampled)" if stats.sampled else "")
        serial = "n/a" if stats.correlation is None else f"{stats.correlation:+.3f}"
        hint = stats.verdict
    cells = [
        f"{region.length:,}",
        row.section or ("not mapped" if row.address is None else "-"),
        row.perms or "-",
        code,
        f"{region.mean_entropy:.2f}",
        f"{region.peak_entropy:.2f}",
        chi,
        serial,
        hint,
    ]
    return start, end, cells


def regions_report(
    title: str,
    source_label: str,
    scanned: int,
    scan: RegionScan,
    block: int,
    threshold: float,
    notes: Iterable[str] = (),
    *,
    rows: Optional[Sequence[RegionRow]] = None,
    relative: bool = False,
    merge_gap: int = 0,
    profile_png: Optional[bytes] = None,
    ticks: Sequence[Tuple[str, str, str]] = (),
) -> Tuple[str, str]:
    """Return ``(markdown, text)`` listing high-entropy regions with links to their addresses.

    ``rows`` adds section, permission, code and chi-square context (by
    default each region start is taken as its address).  ``profile_png`` is
    an entropy-against-offset chart; ``ticks`` are ``(position, offset,
    address)`` labels for its x axis.
    """
    if not isinstance(scan, RegionScan):
        raise InputError("scan must be a RegionScan")
    width = as_int(block, "block", 1)
    level = as_real(threshold, "threshold")
    entries = list(rows) if rows is not None else [RegionRow(r, r.start, r.start) for r in scan.regions]
    if not all(isinstance(entry, RegionRow) for entry in entries):
        raise InputError("rows must be RegionRow objects")
    count = len(entries)
    if scan.truncated:
        # a truncated scan left out at least one qualifying region, even when it did not count them
        summary = (f"at least {count + max(scan.dropped, 1):,} ({count:,} listed; list truncated by the region "
                   "limit, byte_atlas.regionLimit)")
    else:
        summary = f"{count:,}"
    if relative:
        raw = level * expected_random_entropy(width) / 8.0
        threshold_text = (f"{level:.2f} on a scale where random data scores 8.0 at any block size "
                          f"(about {raw:.2f} bits/byte for {width:,}-byte blocks)")
    else:
        threshold_text = f"{level:.2f} bits/byte"
    facts: List[Fact] = [
        ("Source", str(source_label)),
        ("Bytes scanned", format_size(as_int(scanned, "scanned", 0))),
        ("Block size", f"{width:,} bytes"),
        ("Threshold", threshold_text),
    ]
    gap = as_int(merge_gap, "merge_gap", 0)
    if gap:
        facts.append(("Merge gap", f"{gap} low block{'s' if gap != 1 else ''}"))
    facts.append(("Regions", summary))
    md = [f"# {_escape_markdown(title)}", "", "| Property | Value |", "|---|---|"]
    md.extend(f"| {_escape_markdown(key)} | {_escape_markdown(value)} |" for key, value in facts)
    md.append("")
    header = list(_REGION_HEADER)
    text_rows: List[List[str]] = []
    if entries:
        md.append("| " + " | ".join(header) + " |")
        md.append("|---|---|---:|---|---|---|---:|---:|---:|---:|---|")
        for entry in entries[:MAX_REGION_ROWS]:
            start, end, cells = _region_cells(entry)
            link = f"[{start}]({LINK_PREFIX}{entry.address:#x})" if entry.address is not None else _escape_markdown(start)
            md.append(f"| {link} | {_escape_markdown(end)} | " + " | ".join(_escape_markdown(cell) for cell in cells) + " |")
            text_rows.append([start, end] + cells)
        md.extend(["", "Ranges are half-open: the end is the first byte after the region. Chi-square p: the "
                   "chance that random data has byte frequencies at least this uneven (0.01 to 0.99 is typical of "
                   "encrypted, random or LZMA-compressed data, below 0.01 of other compressed data). Serial correlation: of each byte with "
                   "the next, about 0 for random data."])
    else:
        md.append("No block reached the threshold.")
    if profile_png is not None:
        md.extend(["", "## Entropy profile", "",
                   f"![Entropy against offset]({data_uri(profile_png)})", "",
                   "x: source offset from left to right; y: 0 (bottom) to 8 (top) bits per byte, grid lines every "
                   "2 bits. The light band is the range of block entropies in each column, the dark line their "
                   "mean, the dashed red line the threshold and grey lines section or segment boundaries."])
        if ticks:
            md.extend(["", "| Position | Source offset | Address |", "|---|---|---|"])
            md.extend(f"| {_escape_markdown(a)} | {_escape_markdown(b)} | {_escape_markdown(c)} |" for a, b, c in ticks)
    extra = list(notes)
    if count > MAX_REGION_ROWS:
        extra.insert(0, f"Only the first {MAX_REGION_ROWS:,} of the {count:,} regions are listed here; the other "
                        f"{count - MAX_REGION_ROWS:,} are written to the log. Annotate marks every mapped region "
                        "start with a comment (and a tag listed in the Tags sidebar).")
    for note in extra:
        md.extend(["", _escape_markdown(note)])
    text = text_document(title, facts, notes=extra)
    if text_rows:
        text += "\n" + "\n".join(_text_table(header, text_rows)) + "\n"
        text += "\nRanges are half-open: the end is the first byte after the region.\n"
    else:
        text += "\nNo block reached the threshold.\n"
    return "\n".join(md) + "\n", text


def unlisted_region_lines(rows: Sequence[RegionRow]) -> List[str]:
    """Plain-text table of the rows :func:`regions_report` leaves out (past :data:`MAX_REGION_ROWS`).

    Returns an empty list when every row fits in the report.  The table has
    the report's columns, so the regions it drops can still be found (for
    example in the log).
    """
    if isinstance(rows, (str, bytes, bytearray)):
        raise InputError("rows must be a sequence of RegionRow objects")
    try:
        entries = list(rows)
    except TypeError:
        raise InputError("rows must be a sequence of RegionRow objects") from None
    if not all(isinstance(entry, RegionRow) for entry in entries):
        raise InputError("rows must be RegionRow objects")
    if len(entries) <= MAX_REGION_ROWS:
        return []
    header = list(_REGION_HEADER)
    table: List[List[str]] = []
    for entry in entries[MAX_REGION_ROWS:]:
        start, end, cells = _region_cells(entry)
        table.append([start, end] + cells)
    return _text_table(header, table)


def profile_ticks(source_map: SourceMap, ticks: int = 8) -> List[Tuple[str, str, str]]:
    """``(position, source offset, address)`` rows labelling the x axis of an entropy profile.

    Every row names one byte, so its offset and address always agree: the
    right edge (100%) is the last byte, ``length - 1``, not the end of the
    source.
    """
    if not isinstance(source_map, SourceMap):
        raise InputError("source_map must be a SourceMap")
    length = source_map.length
    rows: List[Tuple[str, str, str]] = []
    if not length:
        return rows
    for fraction, offset in tick_offsets(length, ticks):
        byte = min(offset, length - 1)
        address = source_map.address_of(byte)
        position = f"{fraction * 100:g}% from the left" + (" (last byte)" if byte != offset else "")
        rows.append((position, f"{byte:#x}", f"{address:#x}" if address is not None else "not mapped"))
    return rows


def image_file_name(source_name: str, kind: str) -> str:
    """Default file name for a saved image, e.g. ``sample.exe.hilbert-entropy.png``."""
    if not isinstance(kind, str) or not kind:
        raise InputError("kind must be a non-empty string")
    return safe_file_name(source_name if isinstance(source_name, str) else "", f".{kind}.png")
