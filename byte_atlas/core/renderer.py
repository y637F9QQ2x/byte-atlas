"""Hilbert-curve and byte-pair images of binary data, encoded as PNG.

Hilbert map layout
------------------
An order-``k`` map is a square of ``side = 2**k`` pixels.  The input is cut
into consecutive chunks of ``bytes_per_pixel = max(1, ceil(len / side**2))``
bytes; chunk ``i`` is drawn at position ``i`` along the Hilbert curve (see
:mod:`.hilbert`), so bytes that are close in the file stay close in the
image.  Pixels past the last chunk get the background colour.

Modes
-----
``entropy``
    Shannon entropy of a window of ``max(window, bytes_per_pixel)`` bytes
    (at most :data:`.entropy.MAX_WINDOW`, taken from the middle of longer
    chunks) centred on the chunk (shifted inwards at the ends of the data), divided by
    what uniformly random data of that window length scores on average
    (:func:`.entropy.relative_entropy`, capped at 1), then coloured
    blue (0) -> green (0.5) -> red (1).  Encrypted or random data is therefore
    fully red whatever the window length.
``class``
    The most common byte class in the chunk (ties go to the lower class
    number): zero, printable ASCII, ASCII control, high byte (0x80-0xFE) or
    0xFF.  With ``blend`` the class colours are mixed in proportion to how
    often each class occurs instead.
``value``
    The mean byte value of the chunk as a grey level.

Large sources
-------------
The data is read through a reader callback (see :mod:`.stream`) in groups of
nearby windows, so it never has to be in memory at once.  When ``max_bytes``
is given and the source is longer, every pixel is computed from a sample of
``max_bytes // pixels`` bytes taken from the middle of its chunk: the map
still covers the whole source, at a bounded cost.

In entropy mode a sample is never shorter than ``min(window,
MIN_SAMPLED_WINDOW)`` bytes, even when that reads more than ``max_bytes``
(at most ``MIN_SAMPLED_WINDOW`` bytes per pixel): the entropy of a few bytes
says nothing about the data (a one-byte window always scores 0, a four-byte
window almost always scores as random).  When even that sample would cover a
whole chunk, every byte is read and the full window is used.  A window longer
than ``MIN_SAMPLED_WINDOW`` may still be shortened to fit the budget; the
result records both the requested and the used window
(:attr:`HilbertMap.window_shrunk`), so reports can warn about it.

Overlays
--------
``boundaries`` (source offsets where a new section or segment begins) are
outlined; pixels covering only zero-fill memory (``unbacked``) get
:data:`.colormap.UNBACKED_COLOR`; ``marker`` draws a crosshair on the pixel
holding one source offset.
"""

from __future__ import annotations

import math
from array import array
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .colormap import (
    UNBACKED_COLOR,
    Rgb,
    blend_class_colors,
    class_to_rgb,
    entropy_to_rgb,
    heat_to_rgb,
    outline_rgb,
    value_to_rgb,
)
from .digraph import PAIR_COUNT, PairCounter, top_pairs
from .entropy import CLASS_COUNT, CLASS_TABLE, MAX_WINDOW, expected_random_entropy, relative_entropy, window_entropies
from .errors import InputError
from .hilbert import curve, raster_indices
from .png_writer import write_png_rgb
from .stream import DEFAULT_CHUNK, MAX_GAP, Reader, bytes_reader, check_reader, read_chunks, read_exact, window_groups
from .validation import ProgressCallback, as_bytes, as_int, as_rgb, check_progress, subrange, tick

__all__ = [
    "MODES",
    "MAX_ORDER",
    "DEFAULT_ORDER",
    "DEFAULT_WINDOW",
    "MIN_SAMPLED_WINDOW",
    "BACKGROUND",
    "MARKER_COLOR",
    "Layout",
    "HilbertMap",
    "DigraphMap",
    "plan_layout",
    "hilbert_map",
    "hilbert_map_source",
    "render_hilbert",
    "digraph_map",
    "digraph_map_source",
    "render_digraph",
    "crop",
]

MODES = ("entropy", "class", "value")
#: Largest Hilbert map order (1024 x 1024 pixels).
MAX_ORDER = 10
DEFAULT_ORDER = 9
DEFAULT_WINDOW = 256
#: Shortest entropy sample of a sampled map (unless the configured window is shorter).
MIN_SAMPLED_WINDOW = 256
#: Background of pixels without data.  Magenta never occurs in any palette used
#: here, so it cannot be mistaken for data (and it is safe as a tRNS key).
BACKGROUND: Rgb = (255, 0, 255)
#: Colour of the crosshair drawn by ``marker``.
MARKER_COLOR: Rgb = (255, 255, 0)

_TICK_PIXELS = 1 << 16
_CLASS_SWATCHES = tuple(bytes(class_to_rgb(cls)) for cls in range(CLASS_COUNT))
_VALUE_SWATCHES = tuple(bytes(value_to_rgb(value)) for value in range(256))
_CLASS_KEYS = tuple(bytes((cls,)) for cls in range(CLASS_COUNT))
#: Progress is reported on a 0..1000 scale: reading and computing, then painting, then encoding.
PROGRESS_TOTAL = 1000
_COMPUTE_SHARE = 880
_PAINT_SHARE = 960
#: Bytes per digraph sample when the source is sampled.
_PAIR_SAMPLE = 1 << 16


@dataclass(frozen=True)
class Layout:
    """How ``length`` bytes are spread over an order-``order`` Hilbert map."""

    order: int
    side: int
    length: int
    bytes_per_pixel: int
    pixels_used: int

    @property
    def capacity(self) -> int:
        """Total number of pixels (``side * side``)."""
        return self.side * self.side

    def chunk(self, index: int) -> Tuple[int, int]:
        """Byte range ``[start, end)`` drawn by the pixel at curve position ``index``."""
        position = as_int(index, "index", 0, self.capacity - 1)
        start = min(position * self.bytes_per_pixel, self.length)
        return start, min(start + self.bytes_per_pixel, self.length)


@dataclass(frozen=True)
class HilbertMap:
    """A rendered Hilbert map and the parameters that produced it."""

    png: bytes
    layout: Layout
    mode: str
    #: Entropy window actually used, in bytes (0 for the other modes).
    window: int
    #: Whether the PNG marks the background colour transparent (tRNS).
    transparent: bool
    #: Row-major RGB pixels of the image (``side * side * 3`` bytes).
    canvas: bytes = b""
    #: Whether pixels were computed from samples (the source exceeded ``max_bytes``).
    sampled: bool = False
    #: Bytes analysed per pixel when sampled (0 otherwise).
    sample: int = 0
    #: Bytes read from the source.
    bytes_read: int = 0
    #: Whether class colours were blended (class mode only).
    blend: bool = False
    #: Number of boundaries outlined.
    boundaries: int = 0
    #: ``(x, y)`` of the marked pixel, or ``None``.
    marker: Optional[Tuple[int, int]] = None
    #: Whether any pixel shows zero-fill memory.
    unbacked: bool = False
    #: Entropy window that was asked for (0 for the other modes).
    requested_window: int = 0
    #: The ``max_bytes`` budget the map was rendered with (``None`` when unlimited).
    budget: Optional[int] = None

    @property
    def window_shrunk(self) -> bool:
        """Whether sampling made the entropy window shorter than requested (short inputs aside)."""
        return self.mode == "entropy" and self.window < min(self.requested_window, self.layout.length)

    @property
    def samples_lengthened(self) -> bool:
        """Whether entropy samples are longer than the budget allows, so that they stay meaningful."""
        return (self.sampled and self.budget is not None and self.layout.pixels_used > 0
                and self.sample > self.budget // self.layout.pixels_used)

    @property
    def read_everything(self) -> bool:
        """Whether every byte was read although the source is longer than ``budget``.

        This happens when the shortest useful sample would already hold a whole chunk.
        """
        return not self.sampled and self.budget is not None and self.layout.length > self.budget


@dataclass(frozen=True)
class DigraphMap:
    """A rendered 256 x 256 byte-pair map."""

    png: bytes
    #: Number of input bytes.
    length: int
    #: Number of adjacent pairs counted (``length - 1``, or 0; fewer when sampled).
    pairs: int
    #: Number of distinct pairs that occur at least once.
    distinct: int
    #: Count of the most frequent pair.
    peak: int
    #: The most frequent pairs as ``(first, second, count)``, most frequent first.
    top: Tuple[Tuple[int, int, int], ...] = ()
    #: Whether only evenly spaced samples of the source were counted.
    sampled: bool = False
    #: Bytes read from the source.
    bytes_read: int = 0


def plan_layout(length: int, order: int) -> Layout:
    """Compute the layout of ``length`` bytes on an order-``order`` map."""
    size = as_int(length, "length", 0)
    levels = as_int(order, "order", 0, MAX_ORDER)
    side = 1 << levels
    capacity = side * side
    per_pixel = max(1, -(-size // capacity))
    return Layout(levels, side, size, per_pixel, -(-size // per_pixel))


def _windows(layout: Layout, mode: str, window: int, sample: int) -> Tuple[List[int], List[int], int]:
    """``(starts, ends, entropy_width)`` of the bytes analysed for every pixel."""
    size = layout.length
    per_pixel = layout.bytes_per_pixel
    count = layout.pixels_used
    starts: List[int] = []
    if mode == "entropy":
        width = min(sample if sample else max(window, per_pixel), size, MAX_WINDOW)
        last = size - width
        for index in range(count):
            chunk_start = index * per_pixel
            if width <= per_pixel:  # the window fits in the chunk: take it from the middle
                start = chunk_start + (min(per_pixel, size - chunk_start) - width) // 2
            else:  # centred on the chunk, reaching into its neighbours
                start = chunk_start - (width - per_pixel) // 2
            starts.append(min(max(start, 0), last))
        return starts, [start + width for start in starts], width
    ends: List[int] = []
    for index in range(count):
        chunk_start = index * per_pixel
        chunk_end = min(chunk_start + per_pixel, size)
        if sample and chunk_end - chunk_start > sample:
            start = chunk_start + (chunk_end - chunk_start - sample) // 2
            starts.append(start)
            ends.append(start + sample)
        else:
            starts.append(chunk_start)
            ends.append(chunk_end)
    return starts, ends, 0


def _swatch_for_counts(counts: Tuple[int, ...], blend: bool, cache: Dict[Tuple[int, ...], bytes]) -> bytes:
    """Colour of a pixel whose bytes fall into the classes ``counts`` (memoised in ``cache``)."""
    swatch = cache.get(counts)
    if swatch is None:
        if blend:
            swatch = bytes(blend_class_colors(counts))
        else:
            best = 0
            for cls in range(1, CLASS_COUNT):
                if counts[cls] > counts[best]:
                    best = cls
            swatch = _CLASS_SWATCHES[best]
        cache[counts] = swatch
    return swatch


def _class_swatch(piece: bytes, blend: bool, cache: Dict[Tuple[int, ...], bytes]) -> bytes:
    """Colour of a pixel from its class bytes (``piece`` already translated with CLASS_TABLE)."""
    return _swatch_for_counts(tuple(piece.count(key) for key in _CLASS_KEYS), blend, cache)


def _compute(
    read: Reader,
    layout: Layout,
    mode: str,
    window: int,
    sample: int,
    blend: bool,
    progress: Optional[ProgressCallback],
) -> Tuple[List[bytes], int, int]:
    """Swatch of every pixel, the entropy window used and the number of bytes read."""
    if not layout.pixels_used:
        return [], 0, 0
    starts, ends, width = _windows(layout, mode, window, sample)
    origin = starts[0]
    planned = max(1, ends[-1] - origin)
    swatches: List[bytes] = []
    entropy_cache: Dict[float, bytes] = {}
    class_cache: Dict[Tuple[int, ...], bytes] = {}
    # what random data scores in a window of this width, computed once per map
    expected = expected_random_entropy(width) if mode == "entropy" else 0.0
    bytes_read = 0
    # samples are only read together when the gap between them is no longer than a
    # sample, so a sampled map reads at most about twice its budget
    gap = sample if sample else MAX_GAP
    for first, stop, low, high in window_groups(starts, ends, max_span=DEFAULT_CHUNK, max_gap=gap):
        if mode != "entropy" and high - low > DEFAULT_CHUNK:
            # A group longer than DEFAULT_CHUNK is a single window (stop == first + 1): stream it
            # in DEFAULT_CHUNK pieces instead of reading and processing it in one piece.
            total = 0
            counts = [0] * CLASS_COUNT
            for offset, piece in read_chunks(read, low, high - low, DEFAULT_CHUNK):
                if mode == "class":
                    classes = piece.translate(CLASS_TABLE)
                    for cls in range(CLASS_COUNT):
                        counts[cls] += classes.count(_CLASS_KEYS[cls])
                else:
                    total += sum(piece)
                tick(progress, offset + len(piece) - origin, planned)
            if mode == "class":
                swatches.append(_swatch_for_counts(tuple(counts), blend, class_cache))
            else:
                swatches.append(_VALUE_SWATCHES[total // (high - low)])
            bytes_read += high - low
            continue
        buf = read_exact(read, low, high - low)
        bytes_read += high - low
        if mode == "entropy":
            values = window_entropies(buf, [starts[i] - low for i in range(first, stop)], width)
            for value in values:
                swatch = entropy_cache.get(value)
                if swatch is None:
                    swatch = bytes(entropy_to_rgb(relative_entropy(value, width, expected=expected)))
                    entropy_cache[value] = swatch
                swatches.append(swatch)
        elif mode == "class":
            classes = buf.translate(CLASS_TABLE)
            if not blend and stop - first == len(classes):  # one byte per pixel, contiguous
                swatches.extend(_CLASS_SWATCHES[cls] for cls in classes)
            else:
                for index in range(first, stop):
                    piece = classes[starts[index] - low:ends[index] - low]
                    swatches.append(_class_swatch(piece, blend, class_cache))
        elif stop - first == len(buf):  # value mode, one byte per pixel, contiguous
            swatches.extend(_VALUE_SWATCHES[value] for value in buf)
        else:
            for index in range(first, stop):
                piece = buf[starts[index] - low:ends[index] - low]
                swatches.append(_VALUE_SWATCHES[sum(piece) // len(piece)])
        tick(progress, high - origin, planned)
    return swatches, width, bytes_read


def _group_ranges(layout: Layout, boundaries: Sequence[int]) -> List[Tuple[int, int]]:
    """Curve positions ``[first, stop)`` of each run of pixels between two boundaries."""
    per_pixel = layout.bytes_per_pixel
    cuts = [0]
    for offset in boundaries:
        position = -(-offset // per_pixel)  # first pixel starting at or after the boundary
        if cuts[-1] < position < layout.pixels_used:
            cuts.append(position)
    cuts.append(layout.pixels_used)
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]


def _draw_outlines(canvas: bytearray, layout: Layout, raster: Any, groups: List[Tuple[int, int]]) -> Set[bytes]:
    """Recolour every pixel whose right or lower neighbour belongs to another group.

    Returns the set of outline colours written, so the caller can keep the
    transparent background key from matching an outline pixel.
    """
    side = layout.side
    capacity = layout.capacity
    grid = array("i", [-1]) * capacity
    for group, (first, stop) in enumerate(groups):
        for position in range(first, stop):
            grid[raster[position]] = group
    edge: List[int] = []
    for pixel in range(capacity):
        here = grid[pixel]
        if here < 0:
            continue
        if (pixel + 1) % side:
            right = grid[pixel + 1]
            if right >= 0 and right != here:
                edge.append(pixel)
                continue
        if pixel + side < capacity:
            below = grid[pixel + side]
            if below >= 0 and below != here:
                edge.append(pixel)
    cache: Dict[bytes, bytes] = {}
    for pixel in edge:
        offset = pixel * 3
        old = bytes(canvas[offset:offset + 3])
        new = cache.get(old)
        if new is None:
            new = bytes(outline_rgb((old[0], old[1], old[2])))
            cache[old] = new
        canvas[offset:offset + 3] = new
    return set(cache.values())


def _draw_marker(canvas: bytearray, side: int, x: int, y: int) -> None:
    """A square ring around ``(x, y)`` with four arms, leaving the marked pixel itself visible."""
    radius = max(2, side // 64)
    arm = radius * 3
    colour = bytes(MARKER_COLOR)
    points = set()
    for d in range(-radius, radius + 1):
        points.update({(x + d, y - radius), (x + d, y + radius), (x - radius, y + d), (x + radius, y + d)})
    for d in range(radius + 1, arm + 1):
        points.update({(x + d, y), (x - d, y), (x, y + d), (x, y - d)})
    for px, py in points:
        if 0 <= px < side and 0 <= py < side:
            offset = (py * side + px) * 3
            canvas[offset:offset + 3] = colour


def hilbert_map_source(
    reader: Reader,
    length: int,
    order: int,
    mode: str,
    *,
    window: int = DEFAULT_WINDOW,
    background: Any = BACKGROUND,
    transparent_background: bool = False,
    max_bytes: Optional[int] = None,
    blend: bool = False,
    boundaries: Iterable[int] = (),
    unbacked: Iterable[Tuple[int, int]] = (),
    marker: Optional[int] = None,
    progress: Optional[ProgressCallback] = None,
) -> HilbertMap:
    """Render the ``length`` bytes behind ``reader`` as an order-``order`` Hilbert map.

    See the module documentation for ``max_bytes`` (sampling), ``boundaries``,
    ``unbacked`` (``(offset, length)`` ranges) and ``marker`` (a source
    offset).  With ``transparent_background`` the PNG gets a ``tRNS`` chunk
    naming the background colour, provided some pixels are background and no
    data pixel has that colour.  Progress runs from 0 to
    :data:`PROGRESS_TOTAL` once, across all phases.
    """
    read = check_reader(reader)
    if not isinstance(mode, str) or mode not in MODES:
        raise InputError(f"mode must be one of {', '.join(MODES)}; got {mode!r}")
    width = as_int(window, "window", 1, MAX_WINDOW)
    fill = bytes(as_rgb(background, "background"))
    for name, flag in (("transparent_background", transparent_background), ("blend", blend)):
        if not isinstance(flag, bool):
            raise InputError(f"{name} must be True or False")
    check_progress(progress)
    layout = plan_layout(length, order)
    size = layout.length
    budget = None if max_bytes is None else as_int(max_bytes, "max_bytes", 1)
    cuts = sorted({as_int(offset, "boundary", 0) for offset in boundaries})
    holes = [(as_int(start, "unbacked start", 0), as_int(count, "unbacked length", 0)) for start, count in unbacked]
    target = None if marker is None else as_int(marker, "marker", 0, max(size - 1, 0))
    sample = 0
    if budget is not None and size > budget and layout.pixels_used:
        # size > budget implies budget // pixels < bytes_per_pixel: samples never overlap
        sample = max(1, budget // layout.pixels_used)
        if mode == "entropy":
            # a window of a few bytes measures its own length, not the data: keep at least
            # MIN_SAMPLED_WINDOW bytes (or the whole configured window when shorter), past the budget
            sample = min(max(sample, min(width, MIN_SAMPLED_WINDOW)), MAX_WINDOW)
        if sample >= layout.bytes_per_pixel:
            sample = 0  # a sample would hold the whole chunk: read everything instead
    compute = subrange(progress, 0, _COMPUTE_SHARE, PROGRESS_TOTAL)
    swatches, used_window, bytes_read = _compute(read, layout, mode, width, sample, blend, compute)
    canvas = bytearray(fill * layout.capacity)
    raster = raster_indices(layout.order)
    paint = subrange(progress, _COMPUTE_SHARE, _PAINT_SHARE, PROGRESS_TOTAL)
    for position, swatch in enumerate(swatches):
        pixel = raster[position] * 3
        canvas[pixel:pixel + 3] = swatch
        if position % _TICK_PIXELS == _TICK_PIXELS - 1:
            tick(paint, position + 1, len(swatches))
    colours = set(swatches)
    per_pixel = layout.bytes_per_pixel
    hole_colour = bytes(UNBACKED_COLOR)
    any_hole = False
    for start, count in holes:
        if not count:
            continue
        first = -(-start // per_pixel)
        stop = layout.pixels_used if start + count >= size else (start + count) // per_pixel
        for position in range(first, min(stop, layout.pixels_used)):
            pixel = raster[position] * 3
            canvas[pixel:pixel + 3] = hole_colour
            any_hole = True
    if any_hole:
        colours.add(hole_colour)
    groups = _group_ranges(layout, cuts) if cuts and layout.pixels_used else []
    if len(groups) > 1:
        colours.update(_draw_outlines(canvas, layout, raster, groups))
    marked = None
    if target is not None and layout.pixels_used:
        xs, ys = curve(layout.order)
        position = target // per_pixel
        marked = (xs[position], ys[position])
        _draw_marker(canvas, layout.side, marked[0], marked[1])
        colours.add(bytes(MARKER_COLOR))
    transparent = transparent_background and layout.pixels_used < layout.capacity and fill not in colours
    tick(progress, _PAINT_SHARE, PROGRESS_TOTAL)
    pixels = bytes(canvas)
    png = write_png_rgb(pixels, layout.side, layout.side, transparent=tuple(fill) if transparent else None)
    tick(progress, PROGRESS_TOTAL, PROGRESS_TOTAL)
    return HilbertMap(
        png,
        layout,
        mode,
        used_window,
        transparent,
        pixels,
        bool(sample),
        sample,
        bytes_read,
        blend and mode == "class",
        max(len(groups) - 1, 0),
        marked,
        any_hole,
        width if mode == "entropy" else 0,
        budget,
    )


def hilbert_map(
    data: Any,
    order: int,
    mode: str,
    *,
    window: int = DEFAULT_WINDOW,
    background: Any = BACKGROUND,
    transparent_background: bool = False,
    blend: bool = False,
    boundaries: Iterable[int] = (),
    unbacked: Iterable[Tuple[int, int]] = (),
    marker: Optional[int] = None,
    progress: Optional[ProgressCallback] = None,
) -> HilbertMap:
    """Render the in-memory ``data`` as a Hilbert map (see :func:`hilbert_map_source`)."""
    buf = as_bytes(data)
    return hilbert_map_source(
        bytes_reader(buf),
        len(buf),
        order,
        mode,
        window=window,
        background=background,
        transparent_background=transparent_background,
        blend=blend,
        boundaries=boundaries,
        unbacked=unbacked,
        marker=marker,
        progress=progress,
    )


def render_hilbert(
    data: Any,
    order: int,
    mode: str,
    *,
    window: int = DEFAULT_WINDOW,
    background: Any = BACKGROUND,
    transparent_background: bool = False,
    progress: Optional[ProgressCallback] = None,
) -> bytes:
    """Return the PNG bytes of :func:`hilbert_map`."""
    return hilbert_map(
        data,
        order,
        mode,
        window=window,
        background=background,
        transparent_background=transparent_background,
        progress=progress,
    ).png


def crop(canvas: Any, side: int, x: int, y: int, width: int, height: int) -> bytes:
    """Row-major RGB pixels of the ``width x height`` rectangle at ``(x, y)`` of a ``side x side`` canvas."""
    pixels = as_bytes(canvas, "canvas")
    size = as_int(side, "side", 1)
    if len(pixels) != size * size * 3:
        raise InputError("canvas does not hold side * side RGB pixels")
    left = as_int(x, "x", 0, size - 1)
    top = as_int(y, "y", 0, size - 1)
    columns = as_int(width, "width", 1, size - left)
    rows = as_int(height, "height", 1, size - top)
    stride = size * 3
    return b"".join(
        pixels[(top + row) * stride + left * 3:(top + row) * stride + (left + columns) * 3] for row in range(rows)
    )


def _digraph_image(counts: List[int]) -> bytes:
    peak = max(counts)
    if not peak:
        return write_png_rgb(bytes(PAIR_COUNT * 3), 256, 256)
    scale = math.log1p(peak)
    cache: Dict[int, bytes] = {0: bytes(3)}
    parts: List[bytes] = []
    for count in counts:
        swatch = cache.get(count)
        if swatch is None:
            swatch = bytes(heat_to_rgb(math.log1p(count) / scale))
            cache[count] = swatch
        parts.append(swatch)
    return write_png_rgb(b"".join(parts), 256, 256)


def digraph_map_source(
    reader: Reader,
    length: int,
    *,
    max_bytes: Optional[int] = None,
    progress: Optional[ProgressCallback] = None,
) -> DigraphMap:
    """Render the byte-pair matrix of the ``length`` bytes behind ``reader`` as a 256 x 256 PNG.

    The pixel in row ``a`` and column ``b`` shows how often byte ``a`` is
    followed by byte ``b``: black for never, then a black -> red -> yellow ->
    white ramp of ``log(1 + count) / log(1 + peak)``.  When ``max_bytes`` is
    given and the source is longer, evenly spaced samples (64 KiB, or less
    so that there are at least 16) adding up to about ``max_bytes`` bytes are
    counted; pairs across samples are not.
    """
    read = check_reader(reader)
    size = as_int(length, "length", 0)
    budget = None if max_bytes is None else as_int(max_bytes, "max_bytes", 1)
    check_progress(progress)
    counter = PairCounter()
    bytes_read = 0
    sampled = budget is not None and size > budget
    count_phase = subrange(progress, 0, _COMPUTE_SHARE, PROGRESS_TOTAL)
    if not sampled:
        for offset, piece in read_chunks(read, 0, size, DEFAULT_CHUNK):
            counter.add(piece)
            bytes_read += len(piece)
            tick(count_phase, offset + len(piece), size)
    else:
        # at least 16 samples, so they really are spread over the whole source
        piece_size = max(2, min(_PAIR_SAMPLE, (budget or 1) // 16))
        pieces = max(1, (budget or 1) // piece_size)
        for index in range(pieces):
            offset = (size - piece_size) * index // max(pieces - 1, 1)
            counter.add_separate(read_exact(read, offset, piece_size))
            bytes_read += piece_size
            tick(count_phase, index + 1, pieces)
    counts = counter.counts()
    png = _digraph_image(counts)
    tick(progress, PROGRESS_TOTAL, PROGRESS_TOTAL)
    return DigraphMap(
        png,
        size,
        sum(counts),
        PAIR_COUNT - counts.count(0),
        max(counts),
        tuple(top_pairs(counts, 10)),
        sampled,
        bytes_read,
    )


def digraph_map(data: Any) -> DigraphMap:
    """Render the byte-pair matrix of the in-memory ``data`` (see :func:`digraph_map_source`)."""
    buf = as_bytes(data)
    return digraph_map_source(bytes_reader(buf), len(buf))


def render_digraph(data: Any) -> bytes:
    """Return the PNG bytes of :func:`digraph_map`."""
    return digraph_map(data).png
