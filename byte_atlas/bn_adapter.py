"""Binary Ninja glue: describe the bytes of views, read them, and apply results back.

This module and ``plugin.py`` are the only ones that import ``binaryninja``;
all algorithms live in ``core`` and are tested without it.
"""

from __future__ import annotations

import bisect
import os
from dataclasses import dataclass, field
from typing import Any, List, Optional, Sequence, Tuple

import binaryninja

from .core import annotations
from .core.regions import MAX_ADDRESS, Region, RegionScan, combine_scans, scan_source
from .core.report import RegionRow
from .core.sources import MAX_SPANS, Piece, SourceMap, SpanReader, build_source_map, format_range, split_by_labels
from .core.validation import ProgressCallback, subrange

__all__ = [
    "LOGGER",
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
#: Metadata key listing the addresses that carry a Byte Atlas comment line.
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
        """A note when some bytes could not be read (they were used as zeros)."""
        missing = self.reader.unreadable
        if not missing:
            return ""
        return f"{missing:,} byte{'s' if missing != 1 else ''} could not be read and were treated as zero bytes."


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


def _perms(segment: Any) -> str:
    try:
        return ("r" if segment.readable else "-") + ("w" if segment.writable else "-") + ("x" if segment.executable else "-")
    except Exception:
        return ""


def _segments(bv: Any) -> List[_Segment]:
    """Valid segments of ``bv`` in address order (unreadable attributes skip the segment)."""
    try:
        listed = list(bv.segments)[:MAX_SEGMENTS]
    except Exception:
        listed = []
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


def _sections(bv: Any) -> List[Tuple[int, int, str]]:
    try:
        listed = list(bv.sections.values())[:MAX_SECTIONS]
    except Exception:
        return []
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


def _labelled(start: int, end: int, sections: Sequence[Tuple[int, int, str]], fallback: str) -> List[Tuple[int, int, str]]:
    return split_by_labels(start, end, sections, fallback)


def _view_pieces(bv: Any, label_sections: bool = True) -> List[_ViewPiece]:
    """Every byte of the view's segments, once, cut at section boundaries; zero-fill tails flagged."""
    sections = _sections(bv) if label_sections else []
    pieces: List[_ViewPiece] = []
    covered = 0
    segments = _segments(bv)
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
            "out (setting byteatlas.includeUnbacked).")


def _build(pieces: List[Piece], fallback: Any) -> SourceMap:
    """Build the source map; with too many sections, retry with segment-level pieces from ``fallback()``."""
    if len(pieces) > MAX_SPANS:
        pieces = fallback()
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

    def pieces_for(label_sections: bool) -> List[Piece]:
        if raw is bv:
            return [(raw_start, size, raw_start, "file", "", False)] if size else []
        sections = _sections(bv) if label_sections else []
        mapped = []
        for segment in _segments(bv):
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

    source_map = _build(pieces_for(True), lambda: pieces_for(False))
    return Source(SOURCE_FILE, label, source_map, SpanReader(source_map, _reader_of(raw)))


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
    pieces, skipped = _map_pieces(_view_pieces(bv), include_unbacked)
    source_map = _build(pieces, lambda: _map_pieces(_view_pieces(bv, False), include_unbacked)[0])
    notes = [_unbacked_note(skipped)] if skipped else []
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
    clipped: List[_ViewPiece] = []
    for low, high, name, perms, unbacked in _view_pieces(bv):
        a, b = max(low, begin), min(high, end)
        if a < b:
            clipped.append((a, b, name, perms, unbacked))
    pieces, skipped = _map_pieces(clipped, include_unbacked)
    source_map = build_source_map(pieces)
    notes = []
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
    """How many bytes of the raw file no segment of ``bv`` maps (headers, overlays, appended data)."""
    source = file_source(bv)
    return sum(span.length for span in source.source_map.spans if span.address is None)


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
    """
    scans: List[RegionScan] = []
    total = max(source.length, 1)
    for span in source.source_map.spans:
        if span.unbacked:
            continue  # zero-fill memory cannot be high-entropy
        scans.append(
            scan_source(
                source.reader,
                span.length,
                offset=span.offset,
                base=span.offset,
                block=block,
                threshold=threshold,
                limit=limit,
                relative=relative,
                refine=refine,
                merge_gap=merge_gap,
                profile=profile,
                progress=subrange(progress, span.offset, span.end, total),
            )
        )
    scan = combine_scans(scans, limit)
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


def annotated_addresses(bv: Any) -> List[int]:
    """Addresses recorded as carrying a Byte Atlas comment line (malformed metadata is ignored)."""
    try:
        value = bv.query_metadata(ANNOTATION_KEY)
    except Exception:  # KeyError when absent
        return []
    if not isinstance(value, (list, tuple)):
        return []
    return sorted(
        {
            item
            for item in value[:MAX_TRACKED_ADDRESSES]
            if isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= MAX_ADDRESS
        }
    )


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


def annotate_regions(bv: Any, entries: Sequence[Tuple[Region, str]], *, tags: bool = True) -> AnnotateResult:
    """Annotate the start of every region, in one undoable transaction.

    ``entries`` holds ``(region, hint)`` pairs whose regions use virtual
    addresses.  Each start gets one comment line (existing comment text is
    kept) and, with ``tags``, a data tag of type :data:`TAG_TYPE`.  Addresses
    annotated by an earlier run that are no longer region starts lose their
    line and tag, so the view always shows the current result.
    """
    wanted = {}
    for region, hint in entries:
        wanted.setdefault(region.start, annotations.region_comment(region, hint))
    tracked = set(annotated_addresses(bv))
    if not wanted and not tracked:
        return AnnotateResult(0, 0, 0, 0)
    added = updated = removed = tagged = errors = 0
    with bv.undoable_transaction():
        for address in sorted(tracked - set(wanted)):
            if _strip(bv, address):
                removed += 1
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
        if wanted:
            bv.store_metadata(ANNOTATION_KEY, sorted(wanted)[:MAX_TRACKED_ADDRESSES])
        else:
            bv.remove_metadata(ANNOTATION_KEY)
    return AnnotateResult(added, updated, removed, tagged, errors)


def clear_annotations(bv: Any) -> int:
    """Remove every Byte Atlas comment line and tag recorded in the metadata; other comment text stays.

    Returns the number of addresses changed.
    """
    addresses = annotated_addresses(bv)
    if not addresses:
        return 0
    removed = 0
    with bv.undoable_transaction():
        for address in addresses:
            if _strip(bv, address):
                removed += 1
        bv.remove_metadata(ANNOTATION_KEY)
    return removed


def show_html(bv: Any, title: str, html_text: str, plaintext: str) -> None:
    bv.show_html_report(title, html_text, plaintext)


def show_markdown(bv: Any, title: str, markdown: str, plaintext: str) -> None:
    bv.show_markdown_report(title, markdown, plaintext)
