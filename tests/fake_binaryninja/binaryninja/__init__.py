"""Minimal stand-in for the Binary Ninja Python API, used only by the tests.

Only the names Byte Atlas touches (plus the generic pieces every extension
test suite here relies on) exist.  Signatures and enum values follow the
Binary Ninja Python API; ``tests/test_api_conformance.py`` compares them with
a local installation when one is available.  State that tests inspect
(registered commands, settings, log lines, prompts, reports) lives on
module-level containers; call :func:`_reset` between tests.
"""

from __future__ import annotations

import contextlib
import copy
import enum
import itertools
import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

__version__ = "0.0.0-fake"

# ---------------------------------------------------------------------------
# logging
# ---------------------------------------------------------------------------

LOG: List[Tuple[str, str, str]] = []


def _log(level: str, text: Any, logger: str) -> None:
    LOG.append((level, str(text), logger))


def log_debug(text: Any, logger: str = "") -> None:
    _log("debug", text, logger)


def log_info(text: Any, logger: str = "") -> None:
    _log("info", text, logger)


def log_warn(text: Any, logger: str = "") -> None:
    _log("warn", text, logger)


def log_error(text: Any, logger: str = "") -> None:
    _log("error", text, logger)


# ---------------------------------------------------------------------------
# enums (values copied from binaryninja/enums.py)
# ---------------------------------------------------------------------------


class SymbolType(enum.IntEnum):
    FunctionSymbol = 0
    ImportAddressSymbol = 1
    ImportedFunctionSymbol = 2
    DataSymbol = 3
    ImportedDataSymbol = 4
    ExternalSymbol = 5
    LibraryFunctionSymbol = 6
    SymbolicFunctionSymbol = 7
    LocalLabelSymbol = 8


class HighlightStandardColor(enum.IntEnum):
    NoHighlightColor = 0
    BlueHighlightColor = 1
    GreenHighlightColor = 2
    CyanHighlightColor = 3
    RedHighlightColor = 4
    MagentaHighlightColor = 5
    YellowHighlightColor = 6
    OrangeHighlightColor = 7
    WhiteHighlightColor = 8
    BlackHighlightColor = 9


class MessageBoxButtonSet(enum.IntEnum):
    OKButtonSet = 0
    YesNoButtonSet = 1
    YesNoCancelButtonSet = 2


class MessageBoxIcon(enum.IntEnum):
    InformationIcon = 0
    QuestionIcon = 1
    WarningIcon = 2
    ErrorIcon = 3


class MessageBoxButtonResult(enum.IntEnum):
    NoButton = 0
    YesButton = 1
    OKButton = 2
    CancelButton = 3


class SettingsScope(enum.IntFlag):
    SettingsInvalidScope = 0
    SettingsAutoScope = 1
    SettingsDefaultScope = 2
    SettingsUserScope = 4
    SettingsProjectScope = 8
    SettingsResourceScope = 16


class SegmentFlag(enum.IntFlag):
    SegmentExecutable = 1
    SegmentWritable = 2
    SegmentReadable = 4
    SegmentContainsData = 8
    SegmentContainsCode = 16
    SegmentDenyWrite = 32
    SegmentDenyExecute = 64


# ---------------------------------------------------------------------------
# settings: dictionary backed, validating registrations like the core schema
# ---------------------------------------------------------------------------

_SETTING_TYPES: Dict[str, Any] = {
    "array": list,
    "boolean": bool,
    "number": (int, float),
    "string": str,
    "object": dict,
}
_ALLOWED_PROPERTIES = {
    "title", "type", "sorted", "isSerialized", "enum", "enumDescriptions", "minValue", "maxValue",
    "precision", "default", "aliases", "description", "ignore", "message", "readOnly", "optional",
    "hidden", "requiresRestart", "uiSelectionAction", "quickSettingsGroup",
}
_SCOPES = {"SettingsDefaultScope", "SettingsUserScope", "SettingsProjectScope", "SettingsResourceScope"}


class Settings:
    groups: Dict[str, str] = {}
    schema: Dict[str, Dict[str, Any]] = {}
    values: Dict[str, Any] = {}
    rejected: List[Tuple[str, str]] = []

    def __init__(self, instance_id: str = "default", handle: Any = None) -> None:
        self._instance_id = instance_id

    @property
    def instance_id(self) -> str:
        return self._instance_id

    def register_group(self, group: str, title: str) -> bool:
        Settings.groups[group] = title
        return True

    def register_setting(self, key: str, properties: str) -> bool:
        try:
            props = json.loads(properties)
        except (TypeError, ValueError):
            Settings.rejected.append((key, "invalid JSON"))
            return False
        problem = self._validate(key, props)
        if problem:
            Settings.rejected.append((key, problem))
            return False
        Settings.schema[key] = props
        return True

    @staticmethod
    def _validate(key: str, props: Any) -> Optional[str]:
        if not isinstance(props, dict):
            return "properties must be an object"
        if "." not in key or key.split(".", 1)[0] not in Settings.groups:
            return "unknown group"
        for required in ("title", "type", "description"):
            if not isinstance(props.get(required), str) or not props[required]:
                return f"missing {required}"
        if props["type"] not in _SETTING_TYPES:
            return "bad type"
        unknown = set(props) - _ALLOWED_PROPERTIES
        if unknown:
            return f"unknown properties {sorted(unknown)}"
        expected = _SETTING_TYPES[props["type"]]
        default = props.get("default")
        if default is not None:
            if isinstance(default, bool) and props["type"] != "boolean":
                return "default has the wrong type"
            if not isinstance(default, expected):
                return "default has the wrong type"
        if props["type"] == "number":
            low, high = props.get("minValue"), props.get("maxValue")
            for bound in (low, high):
                if bound is not None and (isinstance(bound, bool) or not isinstance(bound, (int, float))):
                    return "bounds must be numbers"
            if low is not None and high is not None and low > high:
                return "minValue above maxValue"
            if default is not None and ((low is not None and default < low) or (high is not None and default > high)):
                return "default outside bounds"
        if "enum" in props:
            choices = props["enum"]
            if props["type"] != "string" or not isinstance(choices, list) or not choices:
                return "enum needs a string setting and a non-empty list"
            if default is not None and default not in choices:
                return "default not in enum"
            descriptions = props.get("enumDescriptions")
            if descriptions is not None and len(descriptions) != len(choices):
                return "enumDescriptions length mismatch"
        for scope in props.get("ignore", []):
            if scope not in _SCOPES:
                return f"bad ignore scope {scope}"
        aliases = props.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(alias, str) and "." in alias for alias in aliases):
            return "aliases must be a list of setting keys"
        if key in aliases or any(alias in Settings.schema for alias in aliases):
            return "an alias names a registered setting"
        return None

    def contains(self, key: str) -> bool:
        # an alias of a registered setting counts as present too
        return key in Settings.schema or any(key in props.get("aliases", []) for props in Settings.schema.values())

    def _get(self, key: str) -> Any:
        # ``values`` stands for the stored settings, which (like a settings file read at start-up) may hold
        # keys that no registered setting uses any more.
        if key in Settings.values:
            return Settings.values[key]
        if key in Settings.schema:
            # The schema's "aliases" name deprecated keys of a renamed setting: a value stored under an old
            # key is the setting's value until one is stored under the new key.
            for alias in Settings.schema[key].get("aliases", []):
                if alias in Settings.values:
                    return Settings.values[alias]
            return copy.deepcopy(Settings.schema[key].get("default"))
        return None

    def get_bool(self, key: str, resource: Any = None) -> bool:
        return bool(self._get(key) or False)

    def get_double(self, key: str, resource: Any = None) -> float:
        return float(self._get(key) or 0.0)

    def get_integer(self, key: str, resource: Any = None) -> int:
        return int(self._get(key) or 0)

    def get_string(self, key: str, resource: Any = None) -> str:
        value = self._get(key)
        return "" if value is None else str(value)

    def get_string_list(self, key: str, resource: Any = None) -> List[str]:
        value = self._get(key)
        return list(value) if isinstance(value, list) else []

    def get_json(self, key: str, resource: Any = None) -> str:
        return json.dumps(self._get(key))

    def _set(self, key: str, value: Any) -> bool:
        if key not in Settings.schema:
            return False
        Settings.values[key] = value
        return True

    def set_bool(self, key: str, value: bool, resource: Any = None,
                 scope: SettingsScope = SettingsScope.SettingsAutoScope) -> bool:
        return self._set(key, bool(value))

    def set_double(self, key: str, value: float, resource: Any = None,
                   scope: SettingsScope = SettingsScope.SettingsAutoScope) -> bool:
        return self._set(key, float(value))

    def set_integer(self, key: str, value: int, resource: Any = None,
                    scope: SettingsScope = SettingsScope.SettingsAutoScope) -> bool:
        return self._set(key, int(value))

    def set_string(self, key: str, value: str, resource: Any = None,
                   scope: SettingsScope = SettingsScope.SettingsAutoScope) -> bool:
        return self._set(key, str(value))

    def set_string_list(self, key: str, value: List[str], resource: Any = None,
                        scope: SettingsScope = SettingsScope.SettingsAutoScope) -> bool:
        return self._set(key, list(value))

    @classmethod
    def _reset(cls) -> None:
        cls.groups = {}
        cls.schema = {}
        cls.values = {}
        cls.rejected = []


# ---------------------------------------------------------------------------
# plugin commands and background tasks
# ---------------------------------------------------------------------------


@dataclass
class RegisteredCommand:
    kind: str
    name: str
    description: str
    action: Callable[..., Any]
    is_valid: Optional[Callable[..., bool]]


class PluginCommand:
    registered: List[RegisteredCommand] = []

    @classmethod
    def _add(cls, kind: str, name: str, description: str, action: Any, is_valid: Any) -> None:
        if not isinstance(name, str) or not isinstance(description, str):
            raise TypeError("name and description must be strings")
        if not callable(action) or (is_valid is not None and not callable(is_valid)):
            raise TypeError("action and is_valid must be callable")
        cls.registered.append(RegisteredCommand(kind, name, description, action, is_valid))

    @classmethod
    def register(cls, name: str, description: str, action: Callable[..., Any],
                 is_valid: Optional[Callable[..., bool]] = None) -> None:
        cls._add("view", name, description, action, is_valid)

    @classmethod
    def register_for_address(cls, name: str, description: str, action: Callable[..., Any],
                             is_valid: Optional[Callable[..., bool]] = None) -> None:
        cls._add("address", name, description, action, is_valid)

    @classmethod
    def register_for_range(cls, name: str, description: str, action: Callable[..., Any],
                           is_valid: Optional[Callable[..., bool]] = None) -> None:
        cls._add("range", name, description, action, is_valid)

    @classmethod
    def register_for_function(cls, name: str, description: str, action: Callable[..., Any],
                              is_valid: Optional[Callable[..., bool]] = None) -> None:
        cls._add("function", name, description, action, is_valid)

    @classmethod
    def _reset(cls) -> None:
        cls.registered = []


class BackgroundTask:
    def __init__(self, initial_progress_text: str = "", can_cancel: bool = False, handle: Any = None) -> None:
        self._progress = initial_progress_text
        self._can_cancel = can_cancel
        self._cancelled = False
        self._finished = False
        self.progress_history: List[str] = []

    @property
    def progress(self) -> str:
        return self._progress

    @progress.setter
    def progress(self, value: str) -> None:
        self._progress = str(value)
        self.progress_history.append(self._progress)
        limit = BackgroundTaskThread.auto_cancel_after
        if limit is not None and len(self.progress_history) >= limit:
            self._cancelled = True

    @property
    def can_cancel(self) -> bool:
        return self._can_cancel

    @property
    def finished(self) -> bool:
        return self._finished

    def finish(self) -> None:
        self._finished = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True


class BackgroundTaskThread(BackgroundTask):
    """``start()`` runs ``run()`` synchronously, then finishes the task."""

    started: List["BackgroundTaskThread"] = []
    #: Cancel a task once it has reported progress this many times (None: never).
    auto_cancel_after: Optional[int] = None

    def __init__(self, initial_progress_text: str = "", can_cancel: bool = False) -> None:
        super().__init__(initial_progress_text, can_cancel)

    def run(self) -> None:
        pass

    def start(self) -> None:
        BackgroundTaskThread.started.append(self)
        try:
            self.run()
        finally:
            self.finish()

    def join(self, timeout: Optional[float] = None) -> None:
        pass


# ---------------------------------------------------------------------------
# interaction (scripted answers)
# ---------------------------------------------------------------------------

RESPONSES: Dict[str, List[Any]] = {}
PROMPTS: List[Tuple[str, str]] = []
MESSAGES: List[Tuple[str, str, Any]] = []
REPORTS: List[Tuple[str, str, str, str]] = []


def queue_response(kind: str, value: Any) -> None:
    RESPONSES.setdefault(kind, []).append(value)


def _answer(kind: str, prompt: str) -> Any:
    PROMPTS.append((kind, prompt))
    queue = RESPONSES.get(kind)
    if not queue:
        return None
    value = queue.pop(0)
    if isinstance(value, BaseException):
        raise value
    return value


def get_text_line_input(prompt: str, title: str) -> Optional[bytes]:
    return _answer("text_line", prompt)


def get_int_input(prompt: str, title: str) -> Optional[int]:
    return _answer("int", prompt)


def get_choice_input(prompt: str, title: str, choices: List[str]) -> Optional[int]:
    return _answer("choice", prompt)


def get_open_filename_input(prompt: str, ext: str = "") -> Optional[str]:
    return _answer("open_filename", prompt)


def get_save_filename_input(prompt: str, ext: str = "", default_name: str = "") -> Optional[str]:
    return _answer("save_filename", prompt)


def get_directory_name_input(prompt: str, default_name: str = "") -> Optional[str]:
    return _answer("directory", prompt)


def show_message_box(title: str, text: str, buttons: Any = MessageBoxButtonSet.OKButtonSet,
                     icon: Any = MessageBoxIcon.InformationIcon) -> Any:
    MESSAGES.append((title, text, icon))
    return MessageBoxButtonResult.OKButton


MAIN_THREAD: List[Any] = []


def execute_on_main_thread(func: Callable[[], Any]) -> Any:
    """Runs ``func`` at once (the fake has no UI thread) and records the call."""
    MAIN_THREAD.append(func)
    func()
    return None


def show_plain_text_report(title: str, contents: str) -> None:
    REPORTS.append(("text", title, contents, contents))


def show_markdown_report(title: str, contents: str, plaintext: str = "") -> None:
    REPORTS.append(("markdown", title, contents, plaintext))


def show_html_report(title: str, contents: str, plaintext: str = "") -> None:
    REPORTS.append(("html", title, contents, plaintext))


# ---------------------------------------------------------------------------
# symbols, segments, sections, functions, files and binary views
# ---------------------------------------------------------------------------


class CoreSymbol:
    def __init__(self, sym_type: SymbolType, address: int, name: str, raw_name: Optional[str] = None) -> None:
        self._type = sym_type
        self._address = address
        self._name = name
        self._raw_name = raw_name if raw_name is not None else name

    @property
    def type(self) -> SymbolType:
        return self._type

    @property
    def address(self) -> int:
        return self._address

    @property
    def name(self) -> str:
        return self._name

    @property
    def short_name(self) -> str:
        return self._name

    @property
    def full_name(self) -> str:
        return self._name

    @property
    def raw_name(self) -> str:
        return self._raw_name


Symbol = CoreSymbol


class Segment:
    def __init__(self, start: int, length: int, data_length: Optional[int] = None, readable: bool = True,
                 writable: bool = False, executable: bool = False, data_offset: int = 0) -> None:
        self._start = start
        self._length = length
        self._data_length = length if data_length is None else data_length
        self._data_offset = data_offset
        self._readable = readable
        self._writable = writable
        self._executable = executable

    @property
    def start(self) -> int:
        return self._start

    @property
    def end(self) -> int:
        return self._start + self._length

    @property
    def length(self) -> int:
        return self._length

    @property
    def data_length(self) -> int:
        return self._data_length

    @property
    def data_offset(self) -> int:
        return self._data_offset

    @property
    def readable(self) -> bool:
        return self._readable

    @property
    def writable(self) -> bool:
        return self._writable

    @property
    def executable(self) -> bool:
        return self._executable


class Section:
    def __init__(self, name: str, start: int, length: int, semantics: str = "ReadOnlyDataSectionSemantics") -> None:
        self._name = name
        self._start = start
        self._length = length
        self._semantics = semantics

    @property
    def name(self) -> str:
        return self._name

    @property
    def start(self) -> int:
        return self._start

    @property
    def end(self) -> int:
        return self._start + self._length

    @property
    def length(self) -> int:
        return self._length

    @property
    def semantics(self) -> str:
        return self._semantics


class TagType:
    def __init__(self, name: str, icon: str) -> None:
        self.name = name
        self.icon = icon


class Tag:
    def __init__(self, tag_type: TagType, data: str) -> None:
        self._type = tag_type
        self._data = data

    @property
    def type(self) -> TagType:
        return self._type

    @property
    def data(self) -> str:
        return self._data


class Function:
    def __init__(self, view: "BinaryView", start: int, name: str, length: int = 1) -> None:
        self._view = view
        self._start = start
        self._name = name
        self._length = length
        self.comments: Dict[int, str] = {}

    @property
    def view(self) -> "BinaryView":
        return self._view

    @property
    def start(self) -> int:
        return self._start

    @property
    def name(self) -> str:
        return self._name

    def get_comment_at(self, addr: int) -> str:
        return self.comments.get(addr, "")

    def set_comment_at(self, addr: int, comment: str) -> None:
        if comment:
            self.comments[addr] = comment
        else:
            self.comments.pop(addr, None)


_SESSIONS = itertools.count(1)


class FileMetadata:
    def __init__(self, filename: str = "sample.bin", raw: Optional["BinaryView"] = None,
                 session_id: Optional[int] = None) -> None:
        self.filename = filename
        self.original_filename = filename
        self._raw = raw
        self._session_id = next(_SESSIONS) if session_id is None else session_id
        self.transactions = 0
        self.view = ""
        self.navigations: List[Tuple[str, int]] = []
        self.navigate_result = False

    def navigate(self, view: str, offset: int) -> bool:
        self.navigations.append((view, offset))
        return self.navigate_result

    @property
    def raw(self) -> Optional["BinaryView"]:
        return self._raw

    @property
    def session_id(self) -> int:
        return self._session_id


class BinaryView:
    """``bytearray``-backed view (the spec's FakeBinaryView).

    ``segments`` is a list of ``(address, bytes)`` pairs, optionally followed
    by the segment's file offset and its full length (a length beyond the
    bytes is zero-fill, like ``.bss``); without it the view holds ``data`` at
    ``start`` as one segment.  ``raw`` (bytes) creates the view returned by
    ``file.raw`` (its ``view_type`` is ``"Raw"``); ``parent`` sets
    ``parent_view``; ``view_type`` names the view type.
    """

    def __init__(self, data: bytes = b"", start: int = 0, *, filename: str = "sample.bin",
                 segments: Optional[List[Tuple[int, bytes]]] = None, raw: Optional[bytes] = None,
                 parent: Optional["BinaryView"] = None, sections: Optional[List[Section]] = None,
                 view_type: str = "Mapped") -> None:
        self.view_type = view_type
        if segments is None:
            segments = [(start, data)] if data else []
        layout = []
        for entry in segments:
            address, blob = entry[0], bytes(entry[1])
            data_offset = entry[2] if len(entry) > 2 else 0
            length = entry[3] if len(entry) > 3 else len(blob)
            layout.append((address, blob, data_offset, max(length, len(blob))))
        layout.sort(key=lambda item: item[0])
        # memory holds the backed bytes followed by the zero-fill tail
        self._memory: List[Tuple[int, bytearray]] = [
            (address, bytearray(blob) + bytearray(length - len(blob))) for address, blob, _, length in layout
        ]
        self._segments = [Segment(address, length, data_length=len(blob), data_offset=data_offset)
                          for address, blob, data_offset, length in layout]
        self._sections = {section.name: section for section in (sections or [])}
        self._empty_start = start
        raw_view = BinaryView(raw, 0, filename=filename, view_type="Raw") if raw is not None else None
        self._file = FileMetadata(filename, raw_view)
        self._parent = parent
        self._functions: List[Function] = []
        self._symbols: List[CoreSymbol] = []
        self.comments: Dict[int, str] = {}
        self.metadata: Dict[str, Any] = {}
        self.tags: Dict[int, List[Tag]] = {}
        self.tag_type_map: Dict[str, TagType] = {}
        self.transactions = 0
        self.reports: List[Tuple[str, str, str, str]] = []
        self.reads: List[Tuple[int, int]] = []
        self.arch = None

    # -- layout ------------------------------------------------------------

    @property
    def file(self) -> FileMetadata:
        return self._file

    @property
    def parent_view(self) -> Optional["BinaryView"]:
        return self._parent

    @property
    def start(self) -> int:
        return self._memory[0][0] if self._memory else self._empty_start

    @property
    def end(self) -> int:
        if not self._memory:
            return self._empty_start
        address, blob = self._memory[-1]
        return address + len(blob)

    @property
    def length(self) -> int:
        return self.end - self.start

    def __len__(self) -> int:
        return self.length

    @property
    def segments(self) -> List[Segment]:
        return list(self._segments)

    @property
    def sections(self) -> Dict[str, Section]:
        return dict(self._sections)

    def get_sections_at(self, addr: int) -> List[Section]:
        return [section for section in self._sections.values() if section.start <= addr < section.end]

    def get_segment_at(self, addr: int) -> Optional[Segment]:
        for segment in self._segments:
            if segment.start <= addr < segment.end:
                return segment
        return None

    # -- data --------------------------------------------------------------

    def read(self, addr: int, length: int) -> bytes:
        if addr < 0 or length < 0:
            raise ValueError(f"stand-in read: negative address {addr} or size {length}")
        self.reads.append((addr, length))
        for address, blob in self._memory:
            if address <= addr < address + len(blob):
                offset = addr - address
                return bytes(blob[offset:offset + length])
        return b""

    def write(self, addr: int, data: bytes) -> int:
        for address, blob in self._memory:
            if address <= addr < address + len(blob):
                offset = addr - address
                count = min(len(data), len(blob) - offset)
                blob[offset:offset + count] = data[:count]
                return count
        return 0

    # -- functions and symbols ---------------------------------------------

    @property
    def functions(self) -> List[Function]:
        return list(self._functions)

    def add_function(self, start: int, name: str, length: int = 1) -> Function:
        func = Function(self, start, name, length)
        self._functions.append(func)
        return func

    def get_functions_containing(self, addr: int, plat: Any = None) -> List[Function]:
        return [func for func in self._functions if func._start <= addr < func._start + func._length]

    def get_function_at(self, addr: int, plat: Any = None) -> Optional[Function]:
        for func in self._functions:
            if func.start == addr:
                return func
        return None

    def add_symbol(self, symbol: CoreSymbol) -> None:
        self._symbols.append(symbol)

    def get_symbols_of_type(self, sym_type: SymbolType, start: Optional[int] = None,
                            length: Optional[int] = None, namespace: Any = None) -> List[CoreSymbol]:
        return [symbol for symbol in self._symbols if symbol.type == sym_type]

    # -- comments, metadata, undo ------------------------------------------

    def get_comment_at(self, addr: int) -> str:
        return self.comments.get(addr, "")

    def set_comment_at(self, addr: int, comment: str) -> None:
        if not isinstance(comment, str):
            raise TypeError("comment must be a string")
        if comment:
            self.comments[addr] = comment
        else:
            self.comments.pop(addr, None)

    # -- tags ----------------------------------------------------------------

    def create_tag_type(self, name: str, icon: str) -> TagType:
        tag_type = TagType(name, icon)
        self.tag_type_map[name] = tag_type
        return tag_type

    def get_tag_type(self, name: str) -> Optional[TagType]:
        return self.tag_type_map.get(name)

    def add_tag(self, addr: int, tag_type_name: str, data: str, user: bool = True) -> None:
        tag_type = self.get_tag_type(tag_type_name)
        if tag_type is None:
            return
        self.tags.setdefault(addr, []).append(Tag(tag_type, data))

    def get_tags_at(self, addr: int, auto: Optional[bool] = None) -> List[Tag]:
        return list(self.tags.get(addr, []))

    def tags_for_data_by_type(self, tag_type: TagType) -> List[Tuple[int, Tag]]:
        return [(addr, tag) for addr, tags in sorted(self.tags.items()) for tag in tags if tag.type is tag_type]

    @property
    def address_comments(self) -> Dict[int, str]:
        return dict(self.comments)

    def remove_user_data_tag(self, addr: int, tag: Tag) -> None:
        remaining = [item for item in self.tags.get(addr, []) if item is not tag]
        if remaining:
            self.tags[addr] = remaining
        else:
            self.tags.pop(addr, None)

    def store_metadata(self, key: str, md: Any, flags: Any = None, isAuto: Optional[bool] = None) -> None:
        json.dumps(md)  # the real API only stores plain data (ints, strings, lists, dicts ...)
        self.metadata[key] = copy.deepcopy(md)

    def query_metadata(self, key: str) -> Any:
        if key not in self.metadata:
            raise KeyError(key)
        return copy.deepcopy(self.metadata[key])

    def remove_metadata(self, key: str) -> None:
        self.metadata.pop(key, None)

    @contextlib.contextmanager
    def undoable_transaction(self) -> Iterator[None]:
        """Like the real API: changes are reverted when the block raises."""
        saved = (dict(self.comments), copy.deepcopy(self.metadata), {k: list(v) for k, v in self.tags.items()})
        self.transactions += 1
        try:
            yield
        except BaseException:
            self.comments, self.metadata, self.tags = saved
            raise

    # -- reports -------------------------------------------------------------

    def show_plain_text_report(self, title: str, contents: str) -> None:
        self.reports.append(("text", title, contents, contents))

    def show_markdown_report(self, title: str, contents: str, plaintext: str = "") -> None:
        self.reports.append(("markdown", title, contents, plaintext))

    def show_html_report(self, title: str, contents: str, plaintext: str = "") -> None:
        self.reports.append(("html", title, contents, plaintext))


FakeBinaryView = BinaryView


# ---------------------------------------------------------------------------
# test helpers
# ---------------------------------------------------------------------------


def _reset() -> None:
    """Forget everything recorded so far (registrations, settings, logs, prompts, reports)."""
    LOG.clear()
    MAIN_THREAD.clear()
    RESPONSES.clear()
    PROMPTS.clear()
    MESSAGES.clear()
    REPORTS.clear()
    Settings._reset()
    PluginCommand._reset()
    BackgroundTaskThread.started = []
    BackgroundTaskThread.auto_cancel_after = None
