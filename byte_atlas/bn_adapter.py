"""Binary Ninja glue: describe the bytes of views, read them, and apply results back.

This module and ``plugin.py`` are the only ones that import ``binaryninja``;
all algorithms live in ``core`` and are tested without it.
"""

from __future__ import annotations

import bisect
import json
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Sequence, Set, Tuple

import binaryninja

from .core import annotations
from .core.errors import InputError
from .core.regions import MAX_ADDRESS, MAX_LIMIT, Region, RegionScan, combine_scans, scan_source
from .core.report import RegionRow
from .core.sources import MAX_SPANS, Piece, SourceMap, SpanReader, build_source_map, format_range, split_by_labels
from .core.validation import ProgressCallback, as_int, subrange, tick

__all__ = [
    "LOGGER",
    "STATE_KEY",
    "STATE_FORMAT",
    "STATE_VERSION",
    "ANNOTATION_KEY",
    "TAG_TYPE",
    "TAG_ICON",
    "SOURCE_FILE",
    "SOURCE_VIEW",
    "SOURCES",
    "Source",
    "AnnotateResult",
    "log_info",
    "log_warn",
    "log_error",
    "notify",
    "navigate",
    "view_name",
    "has_data",
    "raw_view",
    "segment_ranges",
    "file_source",
    "view_source",
    "selection_source",
    "collect",
    "unmapped_file_bytes",
    "scan_regions",
    "annotated_addresses",
    "has_annotations",
    "annotate_regions",
    "clear_annotations",
    "show_html",
    "show_markdown",
]

LOGGER = "Byte Atlas"
MAX_PARENT_DEPTH = 16
MAX_SEGMENTS = 1 << 16
MAX_SECTIONS = 1 << 12
MAX_TRACKED_ADDRESSES = 1 << 20
#: Metadata key of the per-view state: versioned JSON listing the addresses that carry a Byte Atlas
#: comment line, ``{"format": STATE_FORMAT, "version": STATE_VERSION, "annotated": [address, ...]}``.
STATE_KEY = "byte_atlas.state"
STATE_FORMAT = "byte-atlas-state"
STATE_VERSION = 1
#: Metadata key of Byte Atlas 1.0.0, a bare list of addresses; still read (and removed on the next
#: write) so annotations made by that version can be cleared or replaced.
ANNOTATION_KEY = "byte_atlas.annotated_addresses"
#: Tag type used for the data tags added at region starts (listed in the Tags sidebar).
TAG_TYPE = "High Entropy"
TAG_ICON = "\U0001F512"

SOURCE_FILE = "file"
SOURCE_VIEW = "view"
SOURCES = (SOURCE_FILE, SOURCE_VIEW)


@dataclass
class Source:
    """The bytes a command works on: where they come from and how to read them."""

    kind: str
    label: str
    source_map: SourceMap
    reader: SpanReader
    #: Explanations for reports (bytes left out, gaps skipped ...).
    notes: List[str] = field(default_factory=list)

    @property
    def length(self) -> int:
        return self.source_map.length

    def unreadable_note(self) -> str:
        """A note when some bytes could not be read (they were used as zeros), also logged at warn level.

        The note names the first read error, when the reader raised one.
        """
        missing = self.reader.unreadable
        if not missing:
            return ""
        note = f"{missing:,} byte{'s' if missing != 1 else ''} could not be read and were treated as zero bytes."
        errors = self.reader.errors
        if errors:
            count = self.reader.error_count
            note += (f" {count:,} read{'s' if count != 1 else ''} failed; the first error was "
                     f"{errors[0]}.")
        log_warn(f"{self.label}: {note}")
        for error in errors:
            log_warn(f"{self.label}: read error: {error}")
        return note


@dataclass(frozen=True)
class AnnotateResult:
    """What one Annotate run changed."""

    added: int
    updated: int
    removed: int
    tagged: int
    tag_errors: int = 0


@dataclass(frozen=True)
class _Segment:
    start: int
    end: int
    data_offset: int
    #: Bytes of the segment backed by the file (the rest is zero-fill).
    data_length: int
    perms: str


def log_info(message: str) -> None:
    binaryninja.log_info(message, LOGGER)


def log_warn(message: str) -> None:
    binaryninja.log_warn(message, LOGGER)


def log_error(message: str) -> None:
    binaryninja.log_error(message, LOGGER)


def notify(title: str, text: str, *, error: bool = False) -> None:
    """Show a message box on the main thread (also safe from background tasks); the text is logged too."""
    (log_error if error else log_info)(text)
    icon = binaryninja.MessageBoxIcon.ErrorIcon if error else binaryninja.MessageBoxIcon.InformationIcon

    def show() -> None:
        try:
            binaryninja.show_message_box(title, text, binaryninja.MessageBoxButtonSet.OKButtonSet, icon)
        except Exception as exc:  # headless or UI gone: the log line above remains
            log_warn(f"could not show a message box: {exc}")

    try:
        binaryninja.execute_on_main_thread(show)
    except Exception:
        show()


def navigate(bv: Any, address: int) -> bool:
    """Move the current view of ``bv`` to ``address``; ``False`` when that is not possible (headless)."""
    try:
        return bool(bv.file.navigate(bv.file.view, address))
    except Exception:
        return False


def view_name(bv: Any) -> str:
    """Base name of the file behind ``bv`` (``"untitled"`` when unknown)."""
    try:
        name = bv.file.filename
    except Exception:
        name = ""
    base = os.path.basename(str(name or "").replace("\\", "/"))
    return base or "untitled"


def has_data(bv: Any) -> bool:
    """``True`` when ``bv`` is a view with at least one address."""
    if bv is None:
        return False
    try:
        return int(bv.end) > int(bv.start)
    except Exception:
        return False


def raw_view(bv: Any) -> Any:
    """The "Raw" view holding the file contents (else the outermost parent view, else ``bv``)."""
    try:
        raw = bv.file.raw
    except Exception:
        raw = None
    if raw is not None:
        return raw
    view = bv
    for _ in range(MAX_PARENT_DEPTH):
        try:
            parent = view.parent_view
        except Exception:
            parent = None
        if parent is None:
            break
        view = parent
    return view


def is_raw_of(raw: Any, bv: Any) -> bool:
    """Whether ``bv`` is the Raw view ``raw`` (``raw_view(bv)``) itself.

    The real ``FileMetadata.raw`` builds a new wrapper object on every access,
    so identity is not enough: wrappers compare equal when they hold the same
    view, and a Raw view reports the view type ``"Raw"``.
    """
    if raw is bv:
        return True
    try:
        if bool(raw == bv):
            return True
    except Exception:
        pass
    try:
        return str(bv.view_type) == "Raw"
    except Exception:
        return False


def _perms(segment: Any) -> str:
    try:
        return ("r" if segment.readable else "-") + ("w" if segment.writable else "-") + ("x" if segment.executable else "-")
    except Exception:
        return ""


def _segments(bv: Any, notes: Optional[List[str]] = None) -> List[_Segment]:
    """Valid segments of ``bv`` in address order (unreadable attributes skip the segment).

    Only the first :data:`MAX_SEGMENTS` are used; ``notes`` gets a line when more exist.
    """
    try:
        listed = list(bv.segments)
    except Exception:
        listed = []
    if len(listed) > MAX_SEGMENTS:
        if notes is not None:
            notes.append(f"The view has {len(listed):,} segments; only the first {MAX_SEGMENTS:,} are used.")
        listed = listed[:MAX_SEGMENTS]
    found: List[_Segment] = []
    for segment in listed:
        try:
            start, end = int(segment.start), int(segment.end)
        except Exception:
            continue
        if not 0 <= start < end <= MAX_ADDRESS + 1:
            continue
        try:
            data_offset = max(0, int(segment.data_offset))
            data_length = min(max(0, int(segment.data_length)), end - start)
        except Exception:
            data_offset, data_length = 0, end - start
        found.append(_Segment(start, end, data_offset, data_length, _perms(segment)))
    found.sort(key=lambda segment: (segment.start, segment.end))
    return found


def _sections(bv: Any, notes: Optional[List[str]] = None) -> List[Tuple[int, int, str]]:
    """``(start, end, name)`` of the sections of ``bv``.

    Only the first :data:`MAX_SECTIONS` are used; ``notes`` gets a line when more exist.
    """
    try:
        listed = list(bv.sections.values())
    except Exception:
        return []
    if len(listed) > MAX_SECTIONS:
        if notes is not None:
            notes.append(f"The view has {len(listed):,} sections; only the first {MAX_SECTIONS:,} name the pieces "
                         "of the map.")
        listed = listed[:MAX_SECTIONS]
    found = []
    for section in listed:
        try:
            start, end, name = int(section.start), int(section.end), str(section.name)
        except Exception:
            continue
        if 0 <= start < end:
            found.append((start, end, name or f"section {start:#x}"))
    return found


def segment_ranges(bv: Any) -> List[Tuple[int, int]]:
    """``(start, length)`` of every segment in address order, overlaps merged.

    A view without segments is treated as one range from ``start`` to ``end``.
    """
    merged: List[List[int]] = []
    for segment in _segments(bv):
        if merged and segment.start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], segment.end)
        else:
            merged.append([segment.start, segment.end])
    if not merged and has_data(bv):
        merged.append([int(bv.start), int(bv.end)])
    return [(start, end - start) for start, end in merged]


#: ``(address, end, name, perms, unbacked)`` of one piece of a view, in address order.
_ViewPiece = Tuple[int, int, str, str, bool]


class _SectionIndex:
    """Sections sorted by start, so the ones overlapping a range are found without scanning them all."""

    def __init__(self, sections: Sequence[Tuple[int, int, str]]) -> None:
        self._sections = sorted(sections)
        self._starts = [start for start, _, _ in self._sections]
        self._longest = max((end - start for start, end, _ in self._sections), default=0)

    def overlapping(self, start: int, end: int) -> List[Tuple[int, int, str]]:
        """Sections with ``section_start < end`` and ``section_end > start``, in start order."""
        # a section that ends after ``start`` starts after ``start - longest``
        first = bisect.bisect_right(self._starts, start - self._longest)
        stop = bisect.bisect_left(self._starts, end)
        return [section for section in self._sections[first:stop] if section[1] > start]


def _labelled(start: int, end: int, sections: _SectionIndex, fallback: str) -> List[Tuple[int, int, str]]:
    return split_by_labels(start, end, sections.overlapping(start, end), fallback)


def _view_pieces(bv: Any, label_sections: bool = True, notes: Optional[List[str]] = None) -> List[_ViewPiece]:
    """Every byte of the view's segments, once, cut at section boundaries; zero-fill tails flagged."""
    sections = _SectionIndex(_sections(bv, notes) if label_sections else [])
    pieces: List[_ViewPiece] = []
    covered = 0
    segments = _segments(bv, notes)
    if not segments and has_data(bv):
        start, end = int(bv.start), int(bv.end)
        return [(a, b, name, "", False) for a, b, name in _labelled(start, end, sections, "view")]
    for segment in segments:
        start = max(segment.start, covered)
        if start >= segment.end:
            continue
        backed_end = segment.start + segment.data_length
        fallback = f"segment {segment.start:#x}"
        if start < backed_end:
            pieces.extend((a, b, name, segment.perms, False) for a, b, name in _labelled(start, backed_end, sections, fallback))
        hole = max(start, backed_end)
        if hole < segment.end:
            pieces.extend((a, b, name, segment.perms, True) for a, b, name in _labelled(hole, segment.end, sections, fallback))
        covered = segment.end
    return pieces


def _map_pieces(pieces: Sequence[_ViewPiece], include_unbacked: bool) -> Tuple[List[Piece], int]:
    """Source pieces for view pieces; returns them and the number of zero-fill bytes left out."""
    out: List[Piece] = []
    skipped = 0
    for start, end, name, perms, unbacked in pieces:
        if unbacked and not include_unbacked:
            skipped += end - start
            continue
        out.append((start, end - start, start, name, perms, unbacked))
    return out, skipped


def _unbacked_note(skipped: int) -> str:
    return (f"{skipped:,} bytes of zero-fill memory (such as .bss) have no file bytes behind them and were left "
            "out (setting byte_atlas.includeUnbacked).")


def _continues(left: Piece, right: Piece) -> bool:
    """Whether ``right`` continues ``left`` both where it is read and at its address (or neither is mapped)."""
    read_at, length, address, _, _, unbacked = left
    if right[5] != unbacked or read_at + length != right[0]:
        return False
    if address is None or right[2] is None:
        return address is None and right[2] is None
    return address + length == right[2]


def _merge_contiguous(pieces: Sequence[Piece]) -> List[Piece]:
    """Join runs of pieces that continue each other; a joined piece is named ``"<first> (+N more)"``.

    Reading and addresses stay linear inside a joined piece, so the source
    map is as exact as before; only names (and mixed permissions) are lost.
    """
    runs: List[List[Piece]] = []
    for piece in pieces:
        if runs and _continues(runs[-1][-1], piece):
            runs[-1].append(piece)
        else:
            runs.append([piece])
    merged: List[Piece] = []
    for run in runs:
        first = run[0]
        if len(run) == 1:
            merged.append(first)
            continue
        perms = first[4] if all(piece[4] == first[4] for piece in run) else ""
        merged.append((first[0], sum(piece[1] for piece in run), first[2], f"{first[3]} (+{len(run) - 1} more)", perms,
                       first[5]))
    return merged


def _build(pieces: List[Piece], fallback: Callable[[], List[Piece]], segment_count: Callable[[], int]) -> SourceMap:
    """Build the source map of ``pieces`` within :data:`MAX_SPANS` spans.

    With too many pieces (sections), retry with the segment-level pieces from
    ``fallback()``; when those are still too many, join runs of contiguous
    pieces.  Only a view that does not fit even then is refused, with an
    error naming its segment count.
    """
    if len(pieces) > MAX_SPANS:
        pieces = fallback()
    if len(pieces) > MAX_SPANS:
        pieces = _merge_contiguous(pieces)
    if len(pieces) > MAX_SPANS:
        raise InputError(f"the view has {segment_count():,} segments, which make {len(pieces):,} separate pieces "
                         f"even after joining contiguous ones; a map can show at most {MAX_SPANS:,}")
    return build_source_map(pieces)


def file_source(bv: Any) -> Source:
    """The raw file behind ``bv``; parts that a segment maps get their virtual addresses."""
    raw = raw_view(bv)
    try:
        raw_start = int(raw.start)
        size = max(0, int(raw.end) - raw_start)
    except Exception:
        raw_start, size = 0, 0
    label = f'file "{view_name(bv)}"'
    notes: List[str] = []

    is_raw = is_raw_of(raw, bv)

    def pieces_for(label_sections: bool, limit_notes: Optional[List[str]] = None) -> List[Piece]:
        if is_raw:
            return [(raw_start, size, raw_start, "file", "", False)] if size else []
        sections = _SectionIndex(_sections(bv, limit_notes) if label_sections else [])
        mapped = []
        for segment in _segments(bv, limit_notes):
            length = min(segment.data_length, max(0, size - segment.data_offset))
            if length > 0:
                mapped.append((segment.data_offset, segment.data_offset + length, segment))
        mapped.sort(key=lambda item: (item[0], item[2].start))
        out: List[Piece] = []
        position = 0
        for low, high, segment in mapped:
            low = max(low, position)
            if low >= high:
                continue
            if position < low:
                name = "not mapped (headers)" if position == 0 else "not mapped"
                out.append((raw_start + position, low - position, None, name, "", False))
            va = segment.start + (low - segment.data_offset)
            for a, b, name in _labelled(va, va + (high - low), sections, f"segment {segment.start:#x}"):
                file_offset = low + (a - va)
                out.append((raw_start + file_offset, b - a, a, name, segment.perms, False))
            position = high
        if position < size:
            name = "not mapped (overlay: data after the last mapped byte)" if mapped else "not mapped"
            out.append((raw_start + position, size - position, None, name, "", False))
        return out

    source_map = _build(pieces_for(True, notes), lambda: pieces_for(False), lambda: len(_segments(bv)))
    return Source(SOURCE_FILE, label, source_map, SpanReader(source_map, _reader_of(raw)), notes)


def _reader_of(view: Any) -> Any:
    """``view.read``, or a reader that finds nothing when the view is unusable."""
    try:
        read = view.read
    except Exception:
        read = None
    if callable(read):
        return read
    return lambda address, size: b""


def view_source(bv: Any, *, include_unbacked: bool = False) -> Source:
    """The mapped segments of ``bv`` in address order, joined (gaps between segments are skipped)."""
    notes: List[str] = []
    pieces, skipped = _map_pieces(_view_pieces(bv, notes=notes), include_unbacked)
    source_map = _build(pieces, lambda: _map_pieces(_view_pieces(bv, False), include_unbacked)[0],
                        lambda: len(_segments(bv)))
    if skipped:
        notes.append(_unbacked_note(skipped))
    gaps = sum(1 for left, right in zip(source_map.spans, source_map.spans[1:])
               if left.address is not None and right.address is not None and left.address + left.length != right.address)
    if gaps:
        notes.append(f"The map joins the segments end to end, so the address gaps between them ({gaps:,}) take no "
                     "space in the image; the address table below shows where each piece starts.")
    return Source(SOURCE_VIEW, f'mapped segments of "{view_name(bv)}"', source_map, SpanReader(source_map, _reader_of(bv)),
                  notes)


def selection_source(bv: Any, start: int, length: int, *, include_unbacked: bool = False) -> Source:
    """The selection ``[start, start + length)`` of ``bv``; bytes outside every segment are skipped."""
    begin = max(0, int(start))
    end = min(begin + max(0, int(length)), MAX_ADDRESS + 1)

    def clip(view_pieces: List[_ViewPiece]) -> List[_ViewPiece]:
        kept: List[_ViewPiece] = []
        for low, high, name, perms, unbacked in view_pieces:
            a, b = max(low, begin), min(high, end)
            if a < b:
                kept.append((a, b, name, perms, unbacked))
        return kept

    notes: List[str] = []
    clipped = clip(_view_pieces(bv, notes=notes))
    pieces, skipped = _map_pieces(clipped, include_unbacked)
    source_map = _build(pieces, lambda: _map_pieces(clip(_view_pieces(bv, False)), include_unbacked)[0],
                        lambda: len(_segments(bv)))
    covered = sum(b - a for a, b, _, _, _ in clipped)
    outside = (end - begin) - covered
    if outside > 0:
        notes.append(f"{outside:,} bytes of the selection are not in any segment and were skipped.")
    if skipped:
        notes.append(_unbacked_note(skipped))
    label = f'selection {format_range(begin, end)} of "{view_name(bv)}"'
    return Source("selection", label, source_map, SpanReader(source_map, _reader_of(bv)), notes)


def collect(
    bv: Any, source: str, *, selection: Optional[Tuple[int, int]] = None, include_unbacked: bool = False
) -> Source:
    """The bytes for a command: the selection if given, else the configured ``source``."""
    if selection is not None:
        return selection_source(bv, selection[0], selection[1], include_unbacked=include_unbacked)
    if source == SOURCE_VIEW:
        return view_source(bv, include_unbacked=include_unbacked)
    return file_source(bv)


def unmapped_file_bytes(bv: Any) -> int:
    """How many bytes of the raw file no segment of ``bv`` maps (headers, overlays, appended data).

    Counted from the segments' file ranges, without building the file's
    source map, so a layout too fragmented for a map still gets its count.
    """
    raw = raw_view(bv)
    try:
        size = max(0, int(raw.end) - int(raw.start))
    except Exception:
        return 0
    if not size or is_raw_of(raw, bv):
        return 0
    ranges = []
    for segment in _segments(bv):
        length = min(segment.data_length, max(0, size - segment.data_offset))
        if length > 0:
            ranges.append((segment.data_offset, segment.data_offset + length))
    ranges.sort()
    covered = position = 0
    for low, high in ranges:
        low = max(low, position)
        if low < high:
            covered += high - low
            position = high
    return size - covered


def _code_checker(bv: Any) -> Any:
    try:
        starts = sorted(int(function.start) for function in bv.functions)
    except Exception:
        starts = []

    def overlaps(address: int, length: int) -> Optional[bool]:
        index = bisect.bisect_left(starts, address)
        if index < len(starts) and starts[index] < address + length:
            return True
        try:
            return bool(bv.get_functions_containing(address))
        except Exception:
            return None if not starts else False

    return overlaps


def scan_regions(
    bv: Any,
    source: Source,
    *,
    block: int,
    threshold: float,
    limit: int,
    merge_gap: int = 0,
    relative: bool = True,
    refine: bool = True,
    profile: Any = None,
    progress: Optional[ProgressCallback] = None,
) -> Tuple[RegionScan, List[RegionRow]]:
    """Scan every piece of ``source`` for high-entropy regions (regions never span two pieces).

    The scan's regions are in source offsets; the rows add addresses
    (``None`` for unmapped file bytes), section, permissions and whether code
    overlaps them.

    Spans are scanned in source order, so only the first ``limit`` regions
    can be kept: each span is scanned (and refined) for at most the regions
    still missing, and once ``limit`` regions are found the remaining spans
    are only scanned for the profile and to tell whether more regions exist.
    """
    cap = as_int(limit, "limit", 1, MAX_LIMIT)
    scans: List[RegionScan] = []
    total = max(source.length, 1)
    found = 0
    for span in source.source_map.spans:
        if span.unbacked:
            continue  # zero-fill memory cannot be high-entropy
        remaining = cap - found
        piece = scan_source(
            source.reader,
            span.length,
            offset=span.offset,
            base=span.offset,
            block=block,
            threshold=threshold,
            limit=max(remaining, 1),
            relative=relative,
            refine=refine and remaining > 0,
            merge_gap=merge_gap,
            profile=profile,
            progress=subrange(progress, span.offset, span.end, total),
        )
        found += len(piece.regions)
        scans.append(piece)
    scan = combine_scans(scans, cap)
    code = _code_checker(bv)
    rows: List[RegionRow] = []
    for region in scan.regions:
        span = source.source_map.span_at(region.start)
        address = span.address_of(region.start) if span is not None else None
        rows.append(
            RegionRow(
                region,
                address,
                (span.read_at + (region.start - span.offset)) if span is not None and source.kind == SOURCE_FILE
                else region.start,
                span.name if span is not None else "",
                span.perms if span is not None else "",
                code(address, region.length) if address is not None else None,
            )
        )
    return scan, rows


def _parse_state(raw: Any) -> Tuple[Any, int]:
    """``(annotated list, format version)`` of a stored state.

    Missing, corrupt or foreign data gives ``([], 0)``; a state from a newer
    format version gives ``([], version)`` (its layout is unknown here).
    """
    if not isinstance(raw, str):
        return [], 0
    try:
        state = json.loads(raw)
    except (ValueError, RecursionError):
        return [], 0
    if not isinstance(state, dict) or state.get("format") != STATE_FORMAT:
        return [], 0
    version = state.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return [], 0
    if version > STATE_VERSION:
        return [], version
    annotated = state.get("annotated")
    return (annotated if isinstance(annotated, list) else []), version


def _stored_state(bv: Any) -> Tuple[List[int], int]:
    """Tracked addresses and the format version of the state (0: none, corrupt, or the 1.0.0 list).

    The state under :data:`STATE_KEY` is read first; a view annotated by Byte
    Atlas 1.0.0 has only the bare list under :data:`ANNOTATION_KEY`.
    """
    try:
        value, version = _parse_state(bv.query_metadata(STATE_KEY))
    except KeyError:  # no state: fall back to the 1.0.0 list
        version = 0
        try:
            value = bv.query_metadata(ANNOTATION_KEY)
        except Exception:  # KeyError when absent
            return [], 0
    except Exception:
        return [], 0
    if not isinstance(value, (list, tuple)):
        return [], version
    addresses = sorted(
        {
            item
            for item in value[:MAX_TRACKED_ADDRESSES]
            if isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= MAX_ADDRESS
        }
    )
    return addresses, version


def _newer_state_text(version: int) -> str:
    return (f"the Byte Atlas state of this view has format version {version}, written by a newer version of Byte "
            "Atlas")


def annotated_addresses(bv: Any) -> List[int]:
    """Addresses recorded as carrying a Byte Atlas comment line (missing or malformed state is ignored).

    A state written by a newer Byte Atlas is ignored with a warning (see
    :func:`annotate_regions` and :func:`clear_annotations`, which leave it alone).
    """
    addresses, version = _stored_state(bv)
    if version > STATE_VERSION:
        log_warn(f"{_newer_state_text(version)}; it is ignored")
        return []
    return addresses


def _our_tag_type(bv: Any) -> Any:
    try:
        return bv.get_tag_type(TAG_TYPE)
    except Exception:
        return None


def _tagged_addresses(bv: Any, tag_type: Any) -> Set[int]:
    """Addresses holding a data tag of ``tag_type`` whose text is a Byte Atlas line."""
    try:
        pairs = list(bv.tags_for_data_by_type(tag_type))
    except Exception:
        return set()
    found: Set[int] = set()
    for pair in pairs:
        try:
            address, tag = pair
            if annotations.is_annotation(tag.data):
                found.add(int(address))
        except Exception:
            continue
    return found


def _any_tagged(bv: Any, tag_type: Any) -> bool:
    """Whether a data tag of ``tag_type`` carries a Byte Atlas line (stops at the first one found)."""
    try:
        pairs = bv.tags_for_data_by_type(tag_type)
        for pair in pairs:
            try:
                _, tag = pair
                if annotations.is_annotation(tag.data):
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def _addresses_in_view(bv: Any) -> Set[int]:
    """Addresses whose comment or data tags carry a Byte Atlas line, found in the view itself.

    Binary Ninja's undo restores comments and tags but not metadata, so after
    an Edit > Undo the stored state can miss annotations that are back in the
    view; Annotate and Clear Annotations also visit the addresses found here.
    """
    found: Set[int] = set()
    tag_type = _our_tag_type(bv)
    if tag_type is not None:
        found |= _tagged_addresses(bv, tag_type)
    try:
        comments = dict(bv.address_comments)
    except Exception:
        comments = {}
    for address, text in comments.items():
        if isinstance(text, str) and annotations.MARKER in text:
            if any(annotations.is_annotation(line) for line in text.split("\n")):
                found.add(address)
    return {address for address in found
            if isinstance(address, int) and not isinstance(address, bool) and 0 <= address <= MAX_ADDRESS}


def _addresses_to_change(bv: Any) -> List[int]:
    """The tracked addresses and those found carrying annotations, before Annotate or Clear changes the view.

    Raises :class:`InputError` for a state written by a newer Byte Atlas, so
    that state and the annotations it tracks are never overwritten or lost.
    """
    addresses, version = _stored_state(bv)
    if version > STATE_VERSION:
        raise InputError(f"{_newer_state_text(version)}; nothing was changed (use that version to change or "
                         "clear its annotations)")
    return sorted(set(addresses) | _addresses_in_view(bv))


#: Most views remembered by :func:`has_annotations` as holding the 1.0.0 address list.
_MAX_LEGACY_CACHED = 64
_LEGACY: "OrderedDict[Any, bool]" = OrderedDict()
#: Views :func:`has_annotations` found holding annotations (state, 1.0.0 list or tags), same bound.
_PRESENT: "OrderedDict[Any, bool]" = OrderedDict()
_LEGACY_LOCK = threading.Lock()


def _cache_key(bv: Any) -> Any:
    """A key naming ``bv`` across wrapper objects (``None``: the view cannot be named, nothing is cached)."""
    try:
        return int(bv.file.session_id), str(getattr(bv, "view_type", ""))
    except Exception:
        return None


def _forget_legacy(bv: Any) -> None:
    key = _cache_key(bv)
    with _LEGACY_LOCK:
        _LEGACY.pop(key, None)
        _PRESENT.pop(key, None)


def _has_metadata(bv: Any, key: str) -> bool:
    try:
        value = bv.query_metadata(key)
    except Exception:  # KeyError when absent
        return False
    return isinstance(value, (str, list, tuple)) and len(value) > 0


def _has_legacy_list(bv: Any) -> bool:
    """Whether the 1.0.0 address list is stored; a present list is remembered per view.

    Reading a stored list converts every element (up to 100,000) through the
    API, too slow for a menu validity check run on the UI thread, so a list
    found once is not read again.  Only Byte Atlas 1.0.0 wrote the list; this
    version only removes it, in Annotate and Clear Annotations, which forget
    the remembered answer (undo does not restore metadata).  An absent list
    costs no conversion, so that answer is not remembered.
    """
    key = _cache_key(bv)
    if key is not None:
        with _LEGACY_LOCK:
            if key in _LEGACY:
                return True
    present = _has_metadata(bv, ANNOTATION_KEY)
    if present and key is not None:
        with _LEGACY_LOCK:
            _LEGACY[key] = present
            _LEGACY.move_to_end(key)
            while len(_LEGACY) > _MAX_LEGACY_CACHED:
                _LEGACY.popitem(last=False)
    return present


def has_annotations(bv: Any) -> bool:
    """Whether ``bv`` has Byte Atlas annotations to clear (a cheap check for menu validity).

    True when annotation state is stored, or when data tags of
    :data:`TAG_TYPE` carrying a Byte Atlas line are in the view (an undo of
    Clear Annotations restores them but not the state).

    Binary Ninja runs this on the UI thread for every menu it builds, while
    the stored state can be megabytes of JSON and the view can hold many
    tags, so a view found holding annotations is remembered (per
    :func:`_cache_key`) until Annotate or Clear Annotations changes it, and
    the tag check stops at the first Byte Atlas tag.  An absent answer is
    not remembered (an undo can bring the tags back).
    """
    key = _cache_key(bv)
    if key is not None:
        with _LEGACY_LOCK:
            if key in _PRESENT:
                return True
    present = _has_metadata(bv, STATE_KEY) or _has_legacy_list(bv)
    if not present:
        tag_type = _our_tag_type(bv)
        present = tag_type is not None and _any_tagged(bv, tag_type)
    if present and key is not None:
        with _LEGACY_LOCK:
            _PRESENT[key] = True
            _PRESENT.move_to_end(key)
            while len(_PRESENT) > _MAX_LEGACY_CACHED:
                _PRESENT.popitem(last=False)
    return present


def _drop_metadata(bv: Any, key: str) -> None:
    try:
        bv.remove_metadata(key)
    except KeyError:  # not stored
        pass


def _our_tags(bv: Any, address: int) -> List[Any]:
    try:
        tags = list(bv.get_tags_at(address, auto=False))
    except Exception:
        return []
    found = []
    for tag in tags:
        try:
            if tag.type.name == TAG_TYPE and annotations.is_annotation(tag.data):
                found.append(tag)
        except Exception:
            continue
    return found


def _remove_tags(bv: Any, address: int) -> int:
    removed = 0
    for tag in _our_tags(bv, address):
        try:
            bv.remove_user_data_tag(address, tag)
            removed += 1
        except Exception as exc:
            log_warn(f"could not remove the tag at {address:#x}: {exc}")
    return removed


def _strip(bv: Any, address: int) -> bool:
    """Remove the Byte Atlas comment line and tags at ``address``; ``True`` when anything changed."""
    existing = bv.get_comment_at(address) or ""
    updated = annotations.strip_annotation(existing)
    changed = updated != existing
    if changed:
        bv.set_comment_at(address, updated)
    return bool(_remove_tags(bv, address)) or changed


def annotate_regions(bv: Any, entries: Sequence[Tuple[Region, str]], *, tags: bool = True,
                     progress: Optional[ProgressCallback] = None) -> AnnotateResult:
    """Annotate the start of every region, in one undoable transaction.

    ``progress`` is polled after every address; cancelling reverts the whole
    transaction and stores no state.

    ``entries`` holds ``(region, hint)`` pairs whose regions use virtual
    addresses.  Each start gets one comment line (existing comment text is
    kept) and, with ``tags``, a data tag of type :data:`TAG_TYPE`.  Addresses
    annotated by an earlier run that are no longer region starts lose their
    line and tag, so the view always shows the current result.
    """
    wanted = {}
    for region, hint in entries:
        wanted.setdefault(region.start, annotations.region_comment(region, hint))
    tracked = set(_addresses_to_change(bv))
    if not wanted and not tracked:
        _forget_legacy(bv)
        return AnnotateResult(0, 0, 0, 0)
    added = updated = removed = tagged = errors = 0
    stale = sorted(tracked - set(wanted))
    total = len(stale) + len(wanted)
    done = 0
    with bv.undoable_transaction():
        for address in stale:
            if _strip(bv, address):
                removed += 1
            done += 1
            tick(progress, done, total)
        if tags and wanted:
            try:
                if bv.get_tag_type(TAG_TYPE) is None:
                    bv.create_tag_type(TAG_TYPE, TAG_ICON)
            except Exception as exc:
                log_warn(f"could not create the {TAG_TYPE!r} tag type: {exc}")
                errors += 1
        for address, line in sorted(wanted.items()):
            existing = bv.get_comment_at(address) or ""
            merged = annotations.merge_comment(existing, line)
            if merged != existing:
                had_line = any(annotations.is_annotation(part) for part in existing.split("\n"))
                bv.set_comment_at(address, merged)
                if had_line:
                    updated += 1
                else:
                    added += 1
            _remove_tags(bv, address)
            if tags and not errors:
                try:
                    bv.add_tag(address, TAG_TYPE, line, True)
                    tagged += 1
                except Exception as exc:
                    log_warn(f"could not tag {address:#x}: {exc}")
                    errors += 1
            done += 1
            tick(progress, done, total)
        if wanted:
            state = {"format": STATE_FORMAT, "version": STATE_VERSION,
                     "annotated": sorted(wanted)[:MAX_TRACKED_ADDRESSES]}
            bv.store_metadata(STATE_KEY, json.dumps(state, separators=(",", ":")))
        else:
            _drop_metadata(bv, STATE_KEY)
        _drop_metadata(bv, ANNOTATION_KEY)
        _forget_legacy(bv)
    return AnnotateResult(added, updated, removed, tagged, errors)


def clear_annotations(bv: Any, *, progress: Optional[ProgressCallback] = None) -> int:
    """Remove every Byte Atlas comment line and tag recorded in the metadata or found in the view.

    Other comment text stays.

    Returns the number of addresses changed.  ``progress`` is polled between
    addresses; cancelling reverts the whole transaction.  A state written by
    a newer Byte Atlas raises :class:`InputError` and is left unchanged.
    """
    addresses = _addresses_to_change(bv)
    if not addresses:
        _forget_legacy(bv)
        return 0
    removed = 0
    with bv.undoable_transaction():
        for index, address in enumerate(addresses):
            if _strip(bv, address):
                removed += 1
            tick(progress, index + 1, len(addresses))
        _drop_metadata(bv, STATE_KEY)
        _drop_metadata(bv, ANNOTATION_KEY)
        _forget_legacy(bv)
    return removed


def show_html(bv: Any, title: str, html_text: str, plaintext: str) -> None:
    bv.show_html_report(title, html_text, plaintext)


def show_markdown(bv: Any, title: str, markdown: str, plaintext: str) -> None:
    bv.show_markdown_report(title, markdown, plaintext)
