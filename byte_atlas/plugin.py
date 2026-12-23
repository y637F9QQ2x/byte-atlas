"""Binary Ninja registration: settings, menu commands and background tasks."""

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import shutil
import stat
import threading
import traceback
from collections import OrderedDict
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import binaryninja

from . import bn_adapter as adapter
from .core import fileio, navigation, profile, regions, renderer, report, statistics
from .core.entropy import expected_random_entropy
from .core.errors import ByteAtlasError, Cancelled, InputError
from .core.renderer import Layout
from .core.sources import SourceMap, format_range
from .core.validation import as_bytes, subrange, tick

__all__ = [
    "GROUP",
    "LEGACY_GROUP",
    "LEGACY_KEYS",
    "SETTINGS",
    "COMMANDS",
    "Config",
    "LastImage",
    "load_config",
    "register",
    "render_hilbert_map",
    "render_digraph_map",
    "locate_address",
    "go_to_pixel",
    "save_last_image",
    "show_high_entropy_regions",
    "annotate_high_entropy_regions",
    "clear_region_annotations",
]

_REGISTERED = False

GROUP = "byte_atlas"
GROUP_TITLE = "Byte Atlas"
#: The settings group of Byte Atlas 1.0.0, whose keys were ``byteatlas.<name>``.  Every
#: setting lists its old key in Binary Ninja's ``aliases`` property (the schema field for
#: deprecated keys of a renamed setting), so values saved under the old names carry over.
LEGACY_GROUP = "byteatlas"
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
MESSAGE_TITLE = "Byte Atlas"
#: Most views whose last image is remembered for Save Last Image As... and Go to Pixel...
MAX_REMEMBERED = 16
#: Byte Atlas settings do not affect analysis, so they are kept out of the scopes Binary Ninja snapshots
#: into a view (Resource) when a file is first opened; later User changes then apply to every view.
_NOT_PROJECT_OR_RESOURCE = ("SettingsProjectScope", "SettingsResourceScope")

_SCHEMA: Tuple[Tuple[str, Dict[str, Any]], ...] = (
    (
        "byte_atlas.hilbertOrder",
        {
            "title": "Hilbert map order",
            "type": "number",
            "default": renderer.DEFAULT_ORDER,
            "minValue": 1,
            "maxValue": renderer.MAX_ORDER,
            "description": "Hilbert maps are 2^order pixels wide and high (order 9 gives 512 x 512).",
        },
    ),
    (
        "byte_atlas.entropyWindow",
        {
            "title": "Entropy window",
            "type": "number",
            "default": renderer.DEFAULT_WINDOW,
            "minValue": 16,
            "maxValue": 65536,
            "description": "Bytes around each pixel used for its entropy in entropy maps; never fewer than the "
            "bytes one pixel covers. Colours are relative to what random data scores in a window of this length, "
            "so encrypted data is fully red at any window size.",
        },
    ),
    (
        "byte_atlas.source",
        {
            "title": "Data source",
            "type": "string",
            "default": adapter.SOURCE_FILE,
            "enum": [adapter.SOURCE_FILE, adapter.SOURCE_VIEW],
            "enumDescriptions": [
                "The raw file contents, including headers and overlays that no segment maps",
                "The mapped segments of the current view, joined in address order",
            ],
            "description": "Which bytes the whole-view map and high-entropy region commands work on.",
        },
    ),
    (
        "byte_atlas.maxBytes",
        {
            "title": "Maximum bytes read per map",
            "type": "number",
            "default": DEFAULT_MAX_BYTES,
            "minValue": 4096,
            "maxValue": 1 << 32,
            "description": "Hilbert and byte-pair maps of larger sources are computed from evenly spaced samples "
            "that still cover the whole source, reading about this many bytes. Entropy samples are never shorter "
            "than 256 bytes (or the entropy window, if shorter), so entropy maps may read more. Region scans always "
            "read every byte.",
        },
    ),
    (
        "byte_atlas.includeUnbacked",
        {
            "title": "Include zero-fill memory",
            "type": "boolean",
            "default": False,
            "description": "With the mapped-segments source and for selections, also draw segment parts that have "
            "no file bytes behind them (such as .bss) in their own colour, instead of leaving them out.",
        },
    ),
    (
        "byte_atlas.drawBoundaries",
        {
            "title": "Outline sections and segments",
            "type": "boolean",
            "default": True,
            "description": "Outline where each section, segment or unmapped part of the source begins in Hilbert maps.",
        },
    ),
    (
        "byte_atlas.classBlend",
        {
            "title": "Blend byte-class colours",
            "type": "boolean",
            "default": False,
            "description": "In byte-class maps where one pixel covers several bytes, mix the class colours in "
            "proportion to their counts instead of showing only the most common class.",
        },
    ),
    (
        "byte_atlas.saveImages",
        {
            "title": "Save images as PNG files",
            "type": "boolean",
            "default": False,
            "description": "Ask for a file name and also save every rendered image as a PNG file. "
            "Byte Atlas > Save Last Image As... saves the last image without this setting.",
        },
    ),
    (
        "byte_atlas.regionBlockSize",
        {
            "title": "Region block size",
            "type": "number",
            "default": regions.DEFAULT_BLOCK,
            "minValue": 64,
            "maxValue": 1 << 20,
            "description": "Block length, in bytes, whose entropy the high-entropy region commands compare "
            "with the threshold. Region edges are then refined to the byte.",
        },
    ),
    (
        "byte_atlas.regionThreshold",
        {
            "title": "Region entropy threshold",
            "type": "number",
            "default": regions.DEFAULT_THRESHOLD,
            "minValue": 0,
            "maxValue": 8,
            "precision": 2,
            "description": "Blocks scoring at least this much form high-entropy regions. The score is the entropy "
            "scaled so that random data scores 8.0 at any block size (random data measures only about 7.8 bits "
            "per byte in 1024-byte blocks and 7.2 in 256-byte blocks), so this does not need changing with the "
            "block size.",
        },
    ),
    (
        "byte_atlas.regionMergeGap",
        {
            "title": "Region merge gap",
            "type": "number",
            "default": 0,
            "minValue": 0,
            "maxValue": regions.MAX_GAP_BLOCKS,
            "description": "Join high-entropy runs separated by at most this many low-entropy blocks (for example "
            "a small header inside a packed blob) into one region. 0 keeps every run separate.",
        },
    ),
    (
        "byte_atlas.regionLimit",
        {
            "title": "Maximum regions",
            "type": "number",
            "default": regions.DEFAULT_LIMIT,
            "minValue": 1,
            "maxValue": regions.MAX_LIMIT,
            "description": "The region commands list or annotate at most this many regions.",
        },
    ),
    (
        "byte_atlas.annotateTags",
        {
            "title": "Tag annotated regions",
            "type": "boolean",
            "default": True,
            "description": "Annotate also adds a \"High Entropy\" data tag at each region start, so the regions "
            "are listed in the Tags sidebar.",
        },
    ),
)


def _legacy_key(key: str) -> str:
    """The 1.0.0 name of setting ``key`` (``byte_atlas.x`` -> ``byteatlas.x``)."""
    return f"{LEGACY_GROUP}.{key[len(GROUP) + 1:]}"


#: ``(key, properties)`` of every setting, as registered; each lists its 1.0.0 key under ``aliases``.
SETTINGS: Tuple[Tuple[str, Dict[str, Any]], ...] = tuple(
    (key, {**properties, "aliases": [_legacy_key(key)], "ignore": list(_NOT_PROJECT_OR_RESOURCE)})
    for key, properties in _SCHEMA
)
#: New key -> the key Byte Atlas 1.0.0 used for the same setting.
LEGACY_KEYS: Mapping[str, str] = MappingProxyType({key: _legacy_key(key) for key, _ in _SCHEMA})

_PROPERTIES: Dict[str, Dict[str, Any]] = dict(SETTINGS)


@dataclass(frozen=True)
class Config:
    """Settings snapshot taken when a command starts."""

    order: int = renderer.DEFAULT_ORDER
    window: int = renderer.DEFAULT_WINDOW
    source: str = adapter.SOURCE_FILE
    max_bytes: int = DEFAULT_MAX_BYTES
    save_images: bool = False
    region_block: int = regions.DEFAULT_BLOCK
    region_threshold: float = regions.DEFAULT_THRESHOLD
    region_limit: int = regions.DEFAULT_LIMIT
    region_merge_gap: int = 0
    annotate_tags: bool = True
    include_unbacked: bool = False
    draw_boundaries: bool = True
    class_blend: bool = False


def _number(settings: Any, key: str, resource: Any, integer: bool) -> Any:
    properties = _PROPERTIES[key]
    default = properties["default"]
    try:
        if not settings.contains(key):
            return default
        value = settings.get_double(key, resource)
    except Exception:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    value = min(max(value, properties["minValue"]), properties["maxValue"])
    return int(value) if integer else float(value)


def _flag(settings: Any, key: str, resource: Any) -> bool:
    default = _PROPERTIES[key]["default"]
    try:
        if not settings.contains(key):
            return default
        return settings.get_bool(key, resource) is True
    except Exception:
        return default


def load_config(bv: Any = None) -> Config:
    """Read the settings; out-of-range values are clamped."""
    settings = binaryninja.Settings()
    source = adapter.SOURCE_FILE
    try:
        if settings.contains("byte_atlas.source"):
            source = settings.get_string("byte_atlas.source", bv)
    except Exception:
        pass
    if source not in adapter.SOURCES:
        source = adapter.SOURCE_FILE
    return Config(
        order=_number(settings, "byte_atlas.hilbertOrder", bv, True),
        window=_number(settings, "byte_atlas.entropyWindow", bv, True),
        source=source,
        max_bytes=_number(settings, "byte_atlas.maxBytes", bv, True),
        save_images=_flag(settings, "byte_atlas.saveImages", bv),
        region_block=_number(settings, "byte_atlas.regionBlockSize", bv, True),
        region_threshold=_number(settings, "byte_atlas.regionThreshold", bv, False),
        region_limit=_number(settings, "byte_atlas.regionLimit", bv, True),
        region_merge_gap=_number(settings, "byte_atlas.regionMergeGap", bv, True),
        annotate_tags=_flag(settings, "byte_atlas.annotateTags", bv),
        include_unbacked=_flag(settings, "byte_atlas.includeUnbacked", bv),
        draw_boundaries=_flag(settings, "byte_atlas.drawBoundaries", bv),
        class_blend=_flag(settings, "byte_atlas.classBlend", bv),
    )


# -- remembered images -----------------------------------------------------------------------


@dataclass(frozen=True)
class LastImage:
    """The last image rendered for a view (for Save Last Image As... and Go to Pixel...)."""

    title: str
    kind: str
    png: bytes
    mode: str = ""
    layout: Optional[Layout] = None
    source_map: Optional[SourceMap] = None


_LAST: "OrderedDict[Any, LastImage]" = OrderedDict()
_LAST_LOCK = threading.Lock()


def _view_key(bv: Any) -> Any:
    """The view's key: every view of one file (Raw, PE, ...) shares the session, so the view type is added."""
    try:
        session = int(bv.file.session_id)
    except Exception:
        return ("object", id(bv))
    try:
        view_type = str(bv.view_type)
    except Exception:
        view_type = ""
    return ("session", session, view_type)


def _remember(bv: Any, image: LastImage) -> None:
    key = _view_key(bv)
    with _LAST_LOCK:
        _LAST[key] = image
        _LAST.move_to_end(key)
        while len(_LAST) > MAX_REMEMBERED:
            _LAST.popitem(last=False)


def last_image(bv: Any) -> Optional[LastImage]:
    """The last image rendered for ``bv`` in this session, if any."""
    if bv is None:
        return None
    with _LAST_LOCK:
        return _LAST.get(_view_key(bv))


# -- background jobs -----------------------------------------------------------------------------

Work = Callable[[Callable[[int, int], bool]], Optional[str]]


class _Job(binaryninja.BackgroundTaskThread):
    """Runs one command's work in a cancellable background task; failures are shown to the user."""

    def __init__(self, label: str, work: Work) -> None:
        super().__init__(f"Byte Atlas: {label}", True)
        self.label = label
        self._work = work
        self._shown = -1
        self.outcome = "pending"
        self.error = ""

    def report_progress(self, done: int, total: int) -> bool:
        if total > 0:
            percent = min(100, max(0, done * 100 // total))
            if percent > self._shown:  # never step backwards
                self._shown = percent
                self.progress = f"Byte Atlas: {self.label} ({percent}%)"
        return not self.cancelled

    def run(self) -> None:
        try:
            result = self._work(self.report_progress)
        except Cancelled:
            self.outcome = "cancelled"
            adapter.log_info(f"{self.label}: cancelled")
        except ByteAtlasError as exc:
            self.outcome = "failed"
            self.error = str(exc)
            adapter.notify(MESSAGE_TITLE, f"{self.label} failed: {exc}", error=True)
        except Exception as exc:
            self.outcome = "failed"
            self.error = f"{type(exc).__name__}: {exc}"
            adapter.log_error(f"{self.label} failed unexpectedly:\n{traceback.format_exc()}")
            adapter.notify(MESSAGE_TITLE, f"{self.label} failed unexpectedly: {self.error} (details in the log)",
                           error=True)
        else:
            self.outcome = result or "done"


def _start(label: str, work: Work) -> _Job:
    job = _Job(label, work)
    job.start()
    return job


#: Views that an Annotate or Clear Annotations job is changing right now (keys from _view_key).
#: It holds running jobs only, so it stays small.
_BUSY: set = set()
_BUSY_LOCK = threading.Lock()
_BUSY_TEXT = "Byte Atlas is already annotating or clearing this view; try again when it finishes."


def _claim(bv: Any) -> bool:
    """Mark ``bv`` as being changed by a job; ``False`` when another job already is."""
    key = _view_key(bv)
    with _BUSY_LOCK:
        if key in _BUSY:
            return False
        _BUSY.add(key)
        return True


def _release(bv: Any) -> None:
    with _BUSY_LOCK:
        _BUSY.discard(_view_key(bv))


def _exclusive(bv: Any, work: Work) -> Work:
    """``work``, run only while no other Annotate or Clear Annotations job changes ``bv`` (else "busy")."""

    def run(progress: Callable[[int, int], bool]) -> Optional[str]:
        if not _claim(bv):
            adapter.notify(MESSAGE_TITLE, _BUSY_TEXT)
            return "busy"
        try:
            return work(progress)
        finally:
            _release(bv)

    return run


# -- saving --------------------------------------------------------------------------------------


@dataclass
class _SaveTarget:
    """Where an image should be saved; ``note`` explains when it will not be."""

    path: Optional[str] = None
    note: str = ""


def _ask_save_path(bv: Any, kind: str) -> _SaveTarget:
    default = report.image_file_name(adapter.view_name(bv), kind)
    try:
        answer = binaryninja.get_save_filename_input("Save image as", "*.png", default)
    except Exception as exc:
        adapter.log_warn(f"could not ask for a file name: {exc}")
        return _SaveTarget(None, f"Not saved: could not ask for a file name ({exc}).")
    if isinstance(answer, bytes):
        answer = answer.decode("utf-8", "replace")
    if not isinstance(answer, str) or not answer.strip():
        return _SaveTarget(None, "Not saved: no file name was given.")
    return _SaveTarget(fileio.with_extension(answer.strip(), ".png"))


def _discard_temporary(path: str) -> None:
    """Remove the temporary file that the failing :func:`_write_atomic` call itself just created.

    This is the plugin's only file deletion, and the engineering-rules test
    allows ``os.unlink`` nowhere else.  Its single caller passes the
    ``.byte-atlas-<random>.tmp`` path it created with ``O_CREAT | O_EXCL``
    moments before, so no other file (and never the user's target) can be
    removed here.
    """
    try:
        os.unlink(path)
        return
    except FileNotFoundError:
        return
    except OSError:
        pass
    # Windows refuses to delete a read-only file; the bits came from the target through copymode
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        os.unlink(path)


def _write_atomic(path: Any, data: Any) -> str:
    """Write ``data`` to ``path`` through a temporary file in the same directory.

    The target either keeps its old content or receives the complete new
    content, never a partial file.  The temporary file is created the way
    ``open()`` creates files (mode 0o666 less the umask), and an existing
    target's permission bits are carried over.  Returns the absolute path
    written; ``OSError`` is propagated to the caller.
    """
    if not isinstance(path, str) or not path:
        raise InputError("path must be a non-empty string")
    payload = as_bytes(data)
    target = os.path.abspath(path)
    temporary = os.path.join(os.path.dirname(target), f".byte-atlas-{secrets.token_hex(8)}.tmp")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        with contextlib.suppress(OSError):  # no target yet, or a file system without permission bits
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
    except BaseException:
        _discard_temporary(temporary)
        raise
    return target


def _save(target: _SaveTarget, png: bytes) -> str:
    """Write ``png`` and return the note for the report ("" when saving was not requested)."""
    if not target.path:
        return target.note
    try:
        written = _write_atomic(target.path, png)
    except (OSError, ByteAtlasError) as exc:
        adapter.log_error(f"could not save {target.path}: {exc}")
        return f"Not saved: could not write {target.path} ({exc})."
    adapter.log_info(f"saved {written}")
    return f"Saved as {written}"


def _empty(source: adapter.Source) -> str:
    adapter.notify(MESSAGE_TITLE, f"Nothing to render: {source.label} holds no readable bytes.")
    return "empty"


# -- Hilbert and byte-pair maps ----------------------------------------------------------------


def _map_kind(mode: str) -> str:
    return f"{report.MODE_TITLES[mode].lower()} map"


def render_hilbert_map(
    bv: Any, mode: str, selection: Optional[Tuple[int, int]] = None, *, marker_address: Optional[int] = None
) -> _Job:
    """Render a Hilbert map of the configured source (or of ``selection``) and show it.

    ``marker_address`` draws a crosshair on the pixel holding that address.
    """
    config = load_config(bv)
    target = _ask_save_path(bv, f"hilbert-{mode}") if config.save_images else _SaveTarget()
    title = report.report_title(_map_kind(mode), adapter.view_name(bv), selection)

    def work(progress: Callable[[int, int], bool]) -> Optional[str]:
        source = adapter.collect(bv, config.source, selection=selection, include_unbacked=config.include_unbacked)
        if not source.length:
            return _empty(source)
        notes = list(source.notes)
        marker = None
        if marker_address is not None:
            marker = source.source_map.offset_of(marker_address)
            if marker is None:
                text = f"Address {marker_address:#x} is not part of {source.label}, so it is not marked."
                notes.append(text)
                adapter.notify(MESSAGE_TITLE, text)
        spans = source.source_map.spans
        result = renderer.hilbert_map_source(
            source.reader,
            source.length,
            config.order,
            mode,
            window=config.window,
            transparent_background=True,
            max_bytes=config.max_bytes,
            blend=config.class_blend,
            boundaries=[span.offset for span in spans[1:]] if config.draw_boundaries else (),
            unbacked=source.source_map.unbacked_ranges(),
            marker=marker,
            progress=progress,
        )
        unreadable = source.unreadable_note()
        if unreadable:
            notes.append(unreadable)
        saved = _save(target, result.png)
        if saved:
            notes.append(saved)
        html_text, text = report.hilbert_report(
            title, source.label, source.length, result, notes,
            spans=spans, marker_address=marker_address if marker is not None else None,
        )
        _remember(bv, LastImage(title, f"hilbert-{mode}", result.png, mode, result.layout, source.source_map))
        adapter.show_html(bv, title, html_text, text)
        return "done"

    return _start(_map_kind(mode), work)


def render_digraph_map(bv: Any, selection: Optional[Tuple[int, int]] = None) -> _Job:
    """Render the byte-pair map of the configured source (or of ``selection``) and show it."""
    config = load_config(bv)
    target = _ask_save_path(bv, "byte-pairs") if config.save_images else _SaveTarget()
    title = report.report_title("byte-pair map", adapter.view_name(bv), selection)

    def work(progress: Callable[[int, int], bool]) -> Optional[str]:
        source = adapter.collect(bv, config.source, selection=selection, include_unbacked=config.include_unbacked)
        if not source.length:
            return _empty(source)
        result = renderer.digraph_map_source(source.reader, source.length, max_bytes=config.max_bytes,
                                             progress=progress)
        notes = list(source.notes)
        if result.sampled:
            notes.append(f"The source holds {source.length:,} bytes, more than byte_atlas.maxBytes "
                         f"({config.max_bytes:,}): pairs were counted in evenly spaced samples across the whole "
                         "source.")
        unreadable = source.unreadable_note()
        if unreadable:
            notes.append(unreadable)
        saved = _save(target, result.png)
        if saved:
            notes.append(saved)
        html_text, text = report.digraph_report(title, source.label, source.length, result, notes)
        _remember(bv, LastImage(title, "byte-pairs", result.png))
        adapter.show_html(bv, title, html_text, text)
        return "done"

    return _start("byte-pair map", work)


def locate_address(bv: Any, address: int) -> _Job:
    """Render a Hilbert map (in the mode used last, else entropy) with a crosshair on ``address``."""
    previous = last_image(bv)
    mode = previous.mode if previous is not None and previous.mode in renderer.MODES else "entropy"
    return render_hilbert_map(bv, mode, marker_address=int(address))


def go_to_pixel(bv: Any) -> Optional[int]:
    """Ask for a pixel of the last Hilbert map and navigate to the first address it shows."""
    image = last_image(bv)
    if image is None or image.layout is None or image.source_map is None:
        adapter.notify(MESSAGE_TITLE, "Render a Hilbert map of this view first; Go to Pixel uses the last one.")
        return None
    side = image.layout.side
    try:
        answer = binaryninja.get_text_line_input(
            f"Pixel of \"{image.title}\" as x, y (0 to {side - 1}; 0, 0 is the top-left corner; the report's "
            "edge labels and tile tooltips give coordinates):", "Go to Pixel"
        )
    except Exception as exc:
        adapter.log_warn(f"could not ask for a pixel: {exc}")
        return None
    if answer is None or (isinstance(answer, (str, bytes)) and not answer.strip()):
        return None
    try:
        x, y = navigation.parse_pixel(answer, side)
    except ByteAtlasError as exc:
        adapter.notify(MESSAGE_TITLE, f"Go to Pixel: {exc}.", error=True)
        return None
    start, end = navigation.pixel_range(image.layout, x, y)
    if start >= end:
        adapter.notify(MESSAGE_TITLE, f"Pixel ({x}, {y}) is past the end of the data; it shows nothing.")
        return None
    mapped = image.source_map.first_mapped(start, end)
    where = f"source offsets {format_range(start, end)}"
    if mapped is None:
        span = image.source_map.span_at(start)
        name = f" ({span.name})" if span is not None else ""
        adapter.notify(MESSAGE_TITLE, f"Pixel ({x}, {y}) shows {where}{name}, which no segment maps to an address.")
        return None
    _, address = mapped
    if adapter.navigate(bv, address):
        adapter.log_info(f"pixel ({x}, {y}) shows {where}; navigated to {address:#x}")
    else:
        adapter.notify(MESSAGE_TITLE, f"Pixel ({x}, {y}) shows {where}, starting at address {address:#x}.")
    return address


def save_last_image(bv: Any) -> Optional[str]:
    """Ask for a file name and save the last image rendered for ``bv``."""
    image = last_image(bv)
    if image is None:
        adapter.notify(MESSAGE_TITLE, "There is no image of this view to save yet; render a map first.")
        return None
    target = _ask_save_path(bv, image.kind)
    note = _save(target, image.png)
    if target.path and note.startswith("Saved as "):
        adapter.notify(MESSAGE_TITLE, f"{image.title}: {note}.")
        return note[len("Saved as "):]
    if target.path:
        adapter.notify(MESSAGE_TITLE, note, error=True)
    return None


# -- high-entropy regions ------------------------------------------------------------------------


def _scan(
    bv: Any, config: Config, source: adapter.Source, progress: Callable[[int, int], bool], *, with_profile: bool
) -> Tuple[Any, List[report.RegionRow], Optional[profile.EntropyProfile]]:
    chart = profile.EntropyProfile(source.length) if with_profile and source.length else None
    scan, rows = adapter.scan_regions(
        bv,
        source,
        block=config.region_block,
        threshold=config.region_threshold,
        limit=config.region_limit,
        merge_gap=config.region_merge_gap,
        profile=chart,
        progress=subrange(progress, 0, 800, 1000),
    )
    if scan.truncated:
        adapter.log_warn(f"{source.label}: at least {len(rows) + max(scan.dropped, 1):,} high-entropy regions "
                         f"qualify; only the first {len(rows):,} are kept (byte_atlas.regionLimit is "
                         f"{config.region_limit:,})")
    tested = subrange(progress, 800, 1000, 1000)
    total = max(sum(row.region.length for row in rows), 1)
    done = 0
    with_stats: List[report.RegionRow] = []
    for row in rows:
        stats = statistics.randomness(source.reader, row.region.start, row.region.length,
                                      progress=subrange(tested, done, done + row.region.length, total))
        done += row.region.length
        with_stats.append(report.RegionRow(row.region, row.address, row.offset, row.section, row.perms, row.code,
                                           stats))
    tick(tested, 1, 1)
    return scan, with_stats, chart


def _coverage_notes(bv: Any, config: Config, source: adapter.Source, rows: List[report.RegionRow]) -> List[str]:
    notes = list(source.notes)
    if source.kind == adapter.SOURCE_VIEW:
        outside = adapter.unmapped_file_bytes(bv)
        if outside:
            notes.append(f"{outside:,} bytes of the file are outside every segment (headers, overlays, appended "
                         "data) and were not scanned; set byte_atlas.source to \"file\" to include them.")
    else:
        unmapped = sum(1 for row in rows if row.address is None)
        if unmapped:
            notes.append(f"{unmapped:,} region{'s are' if unmapped != 1 else ' is'} in file bytes that no segment "
                         "maps (listed by file offset, without a link).")
    unreadable = source.unreadable_note()
    if unreadable:
        notes.append(unreadable)
    return notes


def show_high_entropy_regions(bv: Any) -> _Job:
    """List the high-entropy regions of the configured source in a Markdown report."""
    config = load_config(bv)
    title = report.report_title("high-entropy regions", adapter.view_name(bv))

    def work(progress: Callable[[int, int], bool]) -> Optional[str]:
        source = adapter.collect(bv, config.source)
        if not source.length:
            return _empty(source)
        scan, rows, chart = _scan(bv, config, source, progress, with_profile=True)
        notes = _coverage_notes(bv, config, source, rows)
        profile_png = None
        ticks: List[Tuple[str, str, str]] = []
        if chart is not None:
            raw_threshold = config.region_threshold * expected_random_entropy(config.region_block) / 8.0
            boundaries = [span.offset for span in source.source_map.spans[1:]]
            profile_png = profile.render_profile(chart, threshold=raw_threshold, boundaries=boundaries).png
            ticks = report.profile_ticks(source.source_map)
        markdown, text = report.regions_report(
            title, source.label, source.length, scan, config.region_block, config.region_threshold, notes,
            rows=rows, relative=True, merge_gap=config.region_merge_gap, profile_png=profile_png, ticks=ticks,
        )
        adapter.show_markdown(bv, title, markdown, text)
        _log_unlisted_regions(source.label, rows)
        return "done"

    return _start("high-entropy regions", work)


#: Table rows per log entry when the rows past the report cap are written to the log.
_UNLISTED_LOG_BATCH = 500


def _log_unlisted_regions(label: str, rows: List[report.RegionRow]) -> None:
    """Warn when the report table drops rows, and write the dropped rows to the log so none is lost."""
    lines = report.unlisted_region_lines(rows)
    if not lines:
        return
    unlisted = len(rows) - report.MAX_REGION_ROWS
    adapter.log_warn(f"{label}: the region report lists only the first {report.MAX_REGION_ROWS:,} of {len(rows):,} "
                     f"high-entropy regions; the other {unlisted:,} follow in the log")
    # one bounded log entry per batch (the header repeated in each) instead of one multi-megabyte entry
    header, body = lines[0], lines[1:]
    for first in range(0, len(body), _UNLISTED_LOG_BATCH):
        batch = body[first:first + _UNLISTED_LOG_BATCH]
        start = report.MAX_REGION_ROWS + first + 1
        end = report.MAX_REGION_ROWS + first + len(batch)
        adapter.log_info("\n".join([f"{label}: high-entropy regions not listed in the report "
                                    f"(regions {start:,} to {end:,} of {len(rows):,}):", header] + batch))


def annotate_high_entropy_regions(bv: Any) -> _Job:
    """Comment (and tag) the start of every high-entropy region, replacing the previous run's annotations."""
    config = load_config(bv)

    def work(progress: Callable[[int, int], bool]) -> Optional[str]:
        source = adapter.collect(bv, config.source)
        scan, rows, _ = _scan(bv, config, source, subrange(progress, 0, 900, 1000), with_profile=False)
        entries = []
        for row in rows:
            if row.address is not None:
                region = regions.Region(row.address, row.region.length, row.region.mean_entropy,
                                        row.region.peak_entropy)
                entries.append((region, row.stats.verdict if row.stats is not None else ""))
        result = adapter.annotate_regions(bv, entries, tags=config.annotate_tags,
                                          progress=subrange(progress, 900, 1000, 1000))
        parts = [f"Found {len(rows):,} high-entropy region{'s' if len(rows) != 1 else ''} in {source.label}."]
        parts.append(f"Comments: {result.added:,} added, {result.updated:,} updated, {result.removed:,} stale "
                     "removed" + (f"; {result.tagged:,} tagged \"{adapter.TAG_TYPE}\"" if config.annotate_tags else "")
                     + ".")
        skipped = len(rows) - len(entries)
        if skipped:
            parts.append(f"{skipped:,} region{'s are' if skipped != 1 else ' is'} in file bytes no segment maps and "
                         "could not be annotated (see Show Report).")
        if scan.truncated:
            parts.append(f"More regions exist than byte_atlas.regionLimit ({config.region_limit:,}) allows. At least "
                         f"{len(rows) + max(scan.dropped, 1):,} qualify.")
        if result.tag_errors:
            parts.append("Some tags could not be added (details in the log).")
        if source.kind == adapter.SOURCE_VIEW:
            outside = adapter.unmapped_file_bytes(bv)
            if outside:
                parts.append(f"{outside:,} file bytes outside every segment were not scanned.")
        parts.append("Edit > Undo reverts this.")
        adapter.notify(MESSAGE_TITLE, " ".join(parts))
        return "done"

    return _start("annotate high-entropy regions", _exclusive(bv, work))


def clear_region_annotations(bv: Any) -> _Job:
    """Remove the comment lines and tags added by Annotate, in a cancellable background task (undoable)."""

    def work(progress: Callable[[int, int], bool]) -> Optional[str]:
        try:
            removed = adapter.clear_annotations(bv, progress=progress)
        except Cancelled:
            raise  # the transaction was reverted; the job reports the cancellation
        except Exception as exc:
            adapter.notify(MESSAGE_TITLE, f"Could not clear the annotations: {exc}", error=True)
            return "failed"
        adapter.notify(MESSAGE_TITLE, f"Removed Byte Atlas annotations from {removed:,} address"
                                      f"{'es' if removed != 1 else ''}. Edit > Undo restores them.")
        return "done"

    return _start("clear annotations", _exclusive(bv, work))


# -- command table -------------------------------------------------------------------------------


def _hilbert_entropy(bv: Any) -> _Job:
    return render_hilbert_map(bv, "entropy")


def _hilbert_class(bv: Any) -> _Job:
    return render_hilbert_map(bv, "class")


def _hilbert_value(bv: Any) -> _Job:
    return render_hilbert_map(bv, "value")


def _digraph(bv: Any) -> _Job:
    return render_digraph_map(bv)


def _selection_entropy(bv: Any, start: int, length: int) -> _Job:
    return render_hilbert_map(bv, "entropy", (start, length))


def _selection_class(bv: Any, start: int, length: int) -> _Job:
    return render_hilbert_map(bv, "class", (start, length))


def _selection_value(bv: Any, start: int, length: int) -> _Job:
    return render_hilbert_map(bv, "value", (start, length))


def _selection_digraph(bv: Any, start: int, length: int) -> _Job:
    return render_digraph_map(bv, (start, length))


def _view_is_valid(bv: Any) -> bool:
    return adapter.has_data(bv)


def _address_is_valid(bv: Any, address: Any) -> bool:
    try:
        return adapter.has_data(bv) and int(address) >= 0
    except Exception:
        return False


def _range_is_valid(bv: Any, start: Any, length: Any) -> bool:
    try:
        return bv is not None and int(start) >= 0 and int(length) > 0
    except Exception:
        return False


def _clear_is_valid(bv: Any) -> bool:
    return bv is not None and adapter.has_annotations(bv)


def _pixel_is_valid(bv: Any) -> bool:
    image = last_image(bv)
    return image is not None and image.layout is not None


def _saved_is_valid(bv: Any) -> bool:
    return last_image(bv) is not None


_SOURCE_HINT = "of the configured source (setting byte_atlas.source: the raw file or the mapped segments)"

#: ``(kind, name, description, action, is_valid)`` for every command, in menu order.
COMMANDS: Tuple[Tuple[str, str, str, Callable[..., Any], Callable[..., bool]], ...] = (
    ("view", "Byte Atlas\\Hilbert Map\\Entropy",
     f"Show a Hilbert-curve map {_SOURCE_HINT} coloured by local entropy", _hilbert_entropy, _view_is_valid),
    ("view", "Byte Atlas\\Hilbert Map\\Byte Class",
     f"Show a Hilbert-curve map {_SOURCE_HINT} coloured by byte class", _hilbert_class, _view_is_valid),
    ("view", "Byte Atlas\\Hilbert Map\\Byte Value",
     f"Show a Hilbert-curve map {_SOURCE_HINT} shaded by byte value", _hilbert_value, _view_is_valid),
    ("address", "Byte Atlas\\Hilbert Map\\Locate Current Address",
     "Show a Hilbert-curve map with a crosshair on the pixel holding the current address", locate_address,
     _address_is_valid),
    ("view", "Byte Atlas\\Hilbert Map\\Go to Pixel...",
     "Go to the address shown by one pixel (x, y) of the last Hilbert map", go_to_pixel, _pixel_is_valid),
    ("view", "Byte Atlas\\Byte-Pair Map",
     f"Show a 256 x 256 map {_SOURCE_HINT} of how often each byte follows each other byte", _digraph,
     _view_is_valid),
    ("view", "Byte Atlas\\High-Entropy Regions\\Show Report",
     f"List runs of high-entropy blocks {_SOURCE_HINT}, with chi-square hints and an entropy profile",
     show_high_entropy_regions, _view_is_valid),
    ("view", "Byte Atlas\\High-Entropy Regions\\Annotate",
     "Comment and tag the start of every high-entropy region, replacing earlier Byte Atlas annotations (undoable)",
     annotate_high_entropy_regions, _view_is_valid),
    ("view", "Byte Atlas\\High-Entropy Regions\\Clear Annotations",
     "Remove the comments and tags added by Annotate (undoable)", clear_region_annotations, _clear_is_valid),
    ("range", "Byte Atlas\\Selection\\Hilbert Map (Entropy)",
     "Show a Hilbert-curve entropy map of the selected bytes", _selection_entropy, _range_is_valid),
    ("range", "Byte Atlas\\Selection\\Hilbert Map (Byte Class)",
     "Show a Hilbert-curve byte-class map of the selected bytes", _selection_class, _range_is_valid),
    ("range", "Byte Atlas\\Selection\\Hilbert Map (Byte Value)",
     "Show a Hilbert-curve byte-value map of the selected bytes", _selection_value, _range_is_valid),
    ("range", "Byte Atlas\\Selection\\Byte-Pair Map",
     "Show the byte-pair map of the selected bytes", _selection_digraph, _range_is_valid),
    ("view", "Byte Atlas\\Save Last Image As...",
     "Save the last image Byte Atlas rendered for this view as a PNG file", save_last_image, _saved_is_valid),
)


def _register_settings() -> None:
    settings = binaryninja.Settings()
    settings.register_group(GROUP, GROUP_TITLE)
    for key, properties in SETTINGS:
        if not settings.register_setting(key, json.dumps(properties)):
            adapter.log_warn(f"could not register setting {key}")


def register() -> bool:
    """Register the settings and commands once; later calls do nothing and return ``False``."""
    global _REGISTERED
    if _REGISTERED:
        return False
    _REGISTERED = True
    _register_settings()
    for kind, name, description, action, is_valid in COMMANDS:
        if kind == "range":
            binaryninja.PluginCommand.register_for_range(name, description, action, is_valid)
        elif kind == "address":
            binaryninja.PluginCommand.register_for_address(name, description, action, is_valid)
        else:
            binaryninja.PluginCommand.register(name, description, action, is_valid)
    return True
