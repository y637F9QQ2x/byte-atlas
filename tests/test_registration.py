"""Load the extension the way Binary Ninja does: the repository folder imported as a package.

Binary Ninja chooses the install folder name, so the entry point is imported
under a random package name here.  An absolute import of the inner package
anywhere in the plugin would either fail or load a second copy under the plain
name, which these tests detect.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import uuid

import binaryninja as bn
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE_DIR = "byte_atlas"


def _load_entry(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "__init__.py"),
                                                  submodule_search_locations=[ROOT])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _unload(name):
    for module_name in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[module_name]


def _plain_package_modules():
    return {m for m in sys.modules if m == PACKAGE_DIR or m.startswith(PACKAGE_DIR + ".")}


def test_entry_point_registers_under_a_random_package_name():
    name = "bnplugin_" + uuid.uuid4().hex[:12]
    before = _plain_package_modules()
    try:
        _load_entry(name)
        plugin = sys.modules[f"{name}.{PACKAGE_DIR}.plugin"]
        for module in ("bn_adapter", "core.renderer", "core.hilbert", "core.png_writer", "core.entropy"):
            assert f"{name}.{PACKAGE_DIR}.{module}" in sys.modules, module
        assert _plain_package_modules() == before

        registered = [(command.kind, command.name) for command in bn.PluginCommand.registered]
        assert registered == [(kind, command) for kind, command, _, _, _ in plugin.COMMANDS]
        assert len(registered) == 14
        assert all(command.startswith("Byte Atlas\\") for _, command in registered)
        assert set(bn.Settings.schema) == {key for key, _ in plugin.SETTINGS}
        assert bn.Settings.rejected == []

        # a second call is a no-op
        assert plugin.register() is False
        assert len(bn.PluginCommand.registered) == 14
    finally:
        _unload(name)


def test_every_registered_command_has_a_working_validity_check():
    name = "bnplugin_" + uuid.uuid4().hex[:12]
    try:
        _load_entry(name)
        bv = bn.BinaryView(bytes(range(256)) * 4, 0x1000)
        for command in bn.PluginCommand.registered:
            assert command.description
            if command.kind == "range":
                assert command.is_valid(bv, 0x1000, 16) is True
                assert command.is_valid(None, 0x1000, 16) is False
                assert command.is_valid(bv, 0x1000, 0) is False
            elif command.kind == "address":
                assert command.is_valid(bv, 0x1000) is True
                assert command.is_valid(None, 0x1000) is False
            elif command.name.endswith(("Clear Annotations", "Go to Pixel...", "Save Last Image As...")):
                assert command.is_valid(bv) is False  # nothing annotated or rendered yet
                assert command.is_valid(None) is False
            else:
                assert command.is_valid(bv) is True
                assert command.is_valid(None) is False
    finally:
        _unload(name)


def test_entry_point_swallows_import_error_without_binary_ninja(monkeypatch):
    name = "bnplugin_" + uuid.uuid4().hex[:12]
    monkeypatch.setitem(sys.modules, "binaryninja", None)  # "import binaryninja" now raises ImportError
    try:
        module = _load_entry(name)
        assert module.__name__ == name
        assert bn.PluginCommand.registered == []
    finally:
        _unload(name)


def test_import_errors_inside_the_plugin_are_not_hidden(monkeypatch):
    # Inside Binary Ninja a broken plugin module must show up in the log, not silently drop the commands.
    name = "bnplugin_" + uuid.uuid4().hex[:12]
    monkeypatch.setitem(sys.modules, f"{name}.{PACKAGE_DIR}.core.report", None)
    try:
        with pytest.raises(ImportError, match="core.report"):
            _load_entry(name)
        assert bn.PluginCommand.registered == []
    finally:
        _unload(name)


def test_entry_point_imported_as_a_plain_module_is_silent():
    # pytest (--import-mode=importlib) or a linter may import the repository's __init__.py as a top-level
    # module without a parent package, so the relative import cannot work there.
    spec = importlib.util.spec_from_file_location("__init__", os.path.join(ROOT, "__init__.py"))
    module = importlib.util.module_from_spec(spec)
    assert not module.__package__
    spec.loader.exec_module(module)
    assert bn.PluginCommand.registered == []
