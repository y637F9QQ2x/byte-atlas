"""Check the Binary Ninja API surface Byte Atlas uses against a real installation.

The real ``binaryninja`` package cannot be imported without a licensed core,
so its Python sources are parsed with ``ast`` instead: every member the
plugin calls must exist with the parameter names (in order) that the plugin
and the fake rely on, and the fake's enum values must match the real ones.
The module is skipped when no installation is found; set ``BN_INSTALL_DIR``
to point at one.
"""

from __future__ import annotations

import ast
import enum
import inspect
import os

import binaryninja as fake
import pytest


def _candidates():
    env = os.environ.get("BN_INSTALL_DIR")
    if env:
        yield env
    local = os.environ.get("LOCALAPPDATA")
    if local:
        yield os.path.join(local, "Programs", "Vector35", "BinaryNinja")
    yield r"C:\Program Files\Vector35\BinaryNinja"
    yield "/Applications/Binary Ninja.app/Contents/Resources"
    yield os.path.expanduser("~/binaryninja")
    yield "/opt/binaryninja"


def _api_dir():
    for base in _candidates():
        path = os.path.join(base, "python", "binaryninja")
        if os.path.isfile(os.path.join(path, "__init__.py")) and os.path.isfile(os.path.join(path, "binaryview.py")):
            return path
    return None


API = _api_dir()
if API is None:
    pytest.skip("no Binary Ninja installation found (set BN_INSTALL_DIR)", allow_module_level=True)

_TREES = {}


def _tree(module):
    if module not in _TREES:
        with open(os.path.join(API, module), encoding="utf-8") as handle:
            _TREES[module] = ast.parse(handle.read())
    return _TREES[module]


def _class(module, name):
    for node in _tree(module).body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(f"{module}: class {name} not found")


def _member(module, class_name, name):
    container = _class(module, class_name).body if class_name else _tree(module).body
    for node in container:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{module}: {class_name or '<module>'}.{name} not found")


def _parameters(function):
    args = function.args
    names = [arg.arg for arg in args.posonlyargs + args.args + args.kwonlyargs]
    return [name for name in names if name not in ("self", "cls")]


# (module, class or None, member, leading parameters the plugin relies on; None for properties)
USED = [
    ("binaryview.py", "BinaryView", "read", ["addr", "length"]),
    ("binaryview.py", "BinaryView", "get_comment_at", ["addr"]),
    ("binaryview.py", "BinaryView", "set_comment_at", ["addr", "comment"]),
    ("binaryview.py", "BinaryView", "store_metadata", ["key", "md"]),
    ("binaryview.py", "BinaryView", "query_metadata", ["key"]),
    ("binaryview.py", "BinaryView", "remove_metadata", ["key"]),
    ("binaryview.py", "BinaryView", "undoable_transaction", []),
    ("binaryview.py", "BinaryView", "show_html_report", ["title", "contents", "plaintext"]),
    ("binaryview.py", "BinaryView", "show_markdown_report", ["title", "contents", "plaintext"]),
    ("binaryview.py", "BinaryView", "segments", None),
    ("binaryview.py", "BinaryView", "start", None),
    ("binaryview.py", "BinaryView", "end", None),
    ("binaryview.py", "BinaryView", "length", None),
    ("binaryview.py", "BinaryView", "file", None),
    ("binaryview.py", "BinaryView", "parent_view", None),
    ("binaryview.py", "BinaryView", "sections", None),
    ("binaryview.py", "BinaryView", "functions", None),
    ("binaryview.py", "BinaryView", "get_functions_containing", ["addr"]),
    ("binaryview.py", "BinaryView", "get_tag_type", ["name"]),
    ("binaryview.py", "BinaryView", "create_tag_type", ["name", "icon"]),
    ("binaryview.py", "BinaryView", "add_tag", ["addr", "tag_type_name", "data", "user"]),
    ("binaryview.py", "BinaryView", "get_tags_at", ["addr", "auto"]),
    ("binaryview.py", "BinaryView", "remove_user_data_tag", ["addr", "tag"]),
    ("binaryview.py", "BinaryView", "tags_for_data_by_type", ["tag_type"]),
    ("binaryview.py", "BinaryView", "address_comments", None),
    ("binaryview.py", "BinaryView", "view_type", None),
    ("binaryview.py", "Segment", "start", None),
    ("binaryview.py", "Segment", "end", None),
    ("binaryview.py", "Segment", "data_offset", None),
    ("binaryview.py", "Segment", "data_length", None),
    ("binaryview.py", "Segment", "readable", None),
    ("binaryview.py", "Segment", "writable", None),
    ("binaryview.py", "Segment", "executable", None),
    ("binaryview.py", "Section", "name", None),
    ("binaryview.py", "Section", "start", None),
    ("binaryview.py", "Section", "end", None),
    ("binaryview.py", "Tag", "type", None),
    ("binaryview.py", "Tag", "data", None),
    ("binaryview.py", "TagType", "name", None),
    ("filemetadata.py", "FileMetadata", "navigate", ["view", "offset"]),
    ("filemetadata.py", "FileMetadata", "view", None),
    ("filemetadata.py", "FileMetadata", "session_id", None),
    ("filemetadata.py", "FileMetadata", "raw", None),
    ("filemetadata.py", "FileMetadata", "filename", None),
    ("plugin.py", "PluginCommand", "register", ["name", "description", "action", "is_valid"]),
    ("plugin.py", "PluginCommand", "register_for_range", ["name", "description", "action", "is_valid"]),
    ("plugin.py", "PluginCommand", "register_for_address", ["name", "description", "action", "is_valid"]),
    ("mainthread.py", None, "execute_on_main_thread", ["func"]),
    ("interaction.py", None, "get_text_line_input", ["prompt", "title"]),
    ("plugin.py", "BackgroundTask", "progress", None),
    ("plugin.py", "BackgroundTask", "cancelled", None),
    ("plugin.py", "BackgroundTask", "finish", []),
    ("plugin.py", "BackgroundTaskThread", "__init__", ["initial_progress_text", "can_cancel"]),
    ("plugin.py", "BackgroundTaskThread", "start", []),
    ("settings.py", "Settings", "register_group", ["group", "title"]),
    ("settings.py", "Settings", "register_setting", ["key", "properties"]),
    ("settings.py", "Settings", "contains", ["key"]),
    ("settings.py", "Settings", "get_bool", ["key", "resource"]),
    ("settings.py", "Settings", "get_double", ["key", "resource"]),
    ("settings.py", "Settings", "get_string", ["key", "resource"]),
    ("settings.py", "Settings", "set_bool", ["key", "value", "resource", "scope"]),
    ("settings.py", "Settings", "set_double", ["key", "value", "resource", "scope"]),
    ("settings.py", "Settings", "set_integer", ["key", "value", "resource", "scope"]),
    ("settings.py", "Settings", "set_string", ["key", "value", "resource", "scope"]),
    ("interaction.py", None, "get_save_filename_input", ["prompt", "ext", "default_name"]),
    ("interaction.py", None, "show_message_box", ["title", "text", "buttons", "icon"]),
    ("interaction.py", None, "show_html_report", ["title", "contents", "plaintext"]),
    ("interaction.py", None, "show_markdown_report", ["title", "contents", "plaintext"]),
    ("log.py", None, "log_debug", ["text", "logger"]),
    ("log.py", None, "log_info", ["text", "logger"]),
    ("log.py", None, "log_warn", ["text", "logger"]),
    ("log.py", None, "log_error", ["text", "logger"]),
]

# fake objects whose parameter lists must start like the real ones
FAKES = {
    ("BinaryView", "read"): fake.BinaryView.read,
    ("BinaryView", "set_comment_at"): fake.BinaryView.set_comment_at,
    ("BinaryView", "store_metadata"): fake.BinaryView.store_metadata,
    ("BinaryView", "show_html_report"): fake.BinaryView.show_html_report,
    ("BinaryView", "show_markdown_report"): fake.BinaryView.show_markdown_report,
    ("PluginCommand", "register"): fake.PluginCommand.register,
    ("PluginCommand", "register_for_range"): fake.PluginCommand.register_for_range,
    ("PluginCommand", "register_for_address"): fake.PluginCommand.register_for_address,
    ("BinaryView", "add_tag"): fake.BinaryView.add_tag,
    ("BinaryView", "get_tags_at"): fake.BinaryView.get_tags_at,
    ("BinaryView", "remove_user_data_tag"): fake.BinaryView.remove_user_data_tag,
    ("BinaryView", "create_tag_type"): fake.BinaryView.create_tag_type,
    ("BinaryView", "get_functions_containing"): fake.BinaryView.get_functions_containing,
    ("FileMetadata", "navigate"): fake.FileMetadata.navigate,
    (None, "get_text_line_input"): fake.get_text_line_input,
    (None, "execute_on_main_thread"): fake.execute_on_main_thread,
    (None, "show_message_box"): fake.show_message_box,
    ("BackgroundTaskThread", "__init__"): fake.BackgroundTaskThread.__init__,
    ("Settings", "register_setting"): fake.Settings.register_setting,
    ("Settings", "get_double"): fake.Settings.get_double,
    ("Settings", "set_double"): fake.Settings.set_double,
    (None, "get_save_filename_input"): fake.get_save_filename_input,
    (None, "log_info"): fake.log_info,
}


@pytest.mark.parametrize("module,class_name,name,expected", USED, ids=lambda value: str(value))
def test_member_exists_with_expected_parameters(module, class_name, name, expected):
    node = _member(module, class_name, name)
    if expected is None:
        assert any(isinstance(d, ast.Name) and d.id == "property" for d in node.decorator_list), name
    else:
        assert _parameters(node)[: len(expected)] == expected, (name, _parameters(node))


@pytest.mark.parametrize("key", sorted(FAKES, key=str), ids=str)
def test_fake_signatures_match_the_real_ones(key):
    class_name, name = key
    module = {"BinaryView": "binaryview.py", "PluginCommand": "plugin.py", "BackgroundTaskThread": "plugin.py",
              "Settings": "settings.py", "FileMetadata": "filemetadata.py"}.get(class_name)
    if module is None:
        module = ("log.py" if name.startswith("log_") else "mainthread.py" if name == "execute_on_main_thread"
                  else "interaction.py")
    real = _parameters(_member(module, class_name, name))
    fake_params = [p for p in inspect.signature(FAKES[key]).parameters if p not in ("self", "cls")]
    common = min(len(real), len(fake_params))
    assert fake_params[:common] == real[:common], (key, fake_params, real)


def _enum_values(class_name):
    values = {}
    for node in _class("enums.py", class_name).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            values[node.targets[0].id] = node.value.value
    return values


@pytest.mark.parametrize("name", ["SymbolType", "HighlightStandardColor", "MessageBoxButtonSet", "MessageBoxIcon",
                                  "MessageBoxButtonResult", "SettingsScope", "SegmentFlag"])
def test_fake_enum_values_match(name):
    fake_enum = getattr(fake, name)
    assert issubclass(fake_enum, enum.Enum)
    real = _enum_values(name)
    # __members__ also lists zero-valued flags, which iterating an IntFlag skips
    assert {key: int(member.value) for key, member in fake_enum.__members__.items()} == real


def test_names_the_plugin_uses_are_exported_by_the_package():
    with open(os.path.join(API, "__init__.py"), encoding="utf-8") as handle:
        source = handle.read()
    for star_module in ("binaryview", "plugin", "settings", "interaction", "enums", "mainthread", "filemetadata"):
        assert f"from .{star_module} import *" in source, star_module
    for name in ("log_info", "log_warn", "log_error", "log_debug"):
        assert name in source


#: Shortest string constant (whitespace-normalized, with at least one space) treated as prose that could be copied.
MIN_COPIED_TEXT = 24
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _texts(path):
    """The string constants of a Python file that read like prose, whitespace-normalized."""
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    texts = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = " ".join(node.value.split())
            if len(text) >= MIN_COPIED_TEXT and " " in text:
                texts.append(text)
    return texts


def test_no_text_is_copied_from_the_real_api():
    """The plugin and the stand-in share names and signatures with the real API, never its messages or docs."""
    corpus = []
    for folder, _, names in os.walk(API):
        for name in sorted(names):
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                    corpus.append(" ".join(handle.read().split()))
    real = "\n".join(corpus)
    ours = [os.path.join(ROOT, "tests", "fake_binaryninja", "binaryninja", "__init__.py")]
    for folder, _, names in os.walk(os.path.join(ROOT, "byte_atlas")):
        ours.extend(os.path.join(folder, name) for name in sorted(names) if name.endswith(".py"))
    copied = [(os.path.relpath(path, ROOT), text) for path in ours for text in _texts(path) if text in real]
    assert not copied, f"text found verbatim in the Binary Ninja API sources: {copied}"
