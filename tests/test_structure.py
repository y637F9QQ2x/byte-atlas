"""Static checks of the repository layout and the engineering rules (AST based)."""

from __future__ import annotations

import ast
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.join(ROOT, "byte_atlas")
CORE = os.path.join(PACKAGE, "core")
GLUE_MODULES = {"bn_adapter.py", "plugin.py"}
FORBIDDEN_MODULES = {
    "subprocess", "socket", "ssl", "urllib", "http", "ftplib", "smtplib", "telnetlib", "xmlrpc", "requests",
    "ctypes", "pickle", "marshal", "shelve", "multiprocessing", "webbrowser", "asyncio",
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint", "input"}
FORBIDDEN_OS_CALLS = {"system", "popen", "execv", "execve", "execl", "spawnl", "spawnv", "startfile", "fork"}


def _python_files(base):
    for directory, subdirectories, files in os.walk(base):
        subdirectories[:] = [name for name in subdirectories if name != "__pycache__"]
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(directory, name)


def _parse(path):
    with open(path, encoding="utf-8") as handle:
        return ast.parse(handle.read(), filename=path)


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name, 0
        elif isinstance(node, ast.ImportFrom):
            yield node, node.module or "", node.level


PACKAGE_FILES = list(_python_files(PACKAGE))
CORE_FILES = list(_python_files(CORE))
CORE_MODULES = ("hilbert", "entropy", "digraph", "colormap", "png_writer", "renderer")
# core modules whose tests live in a file named after a closely related module
TESTED_IN = {"errors": "test_core_validation.py", "png_common": "test_core_png_writer.py"}


def test_layout():
    for relative in (
        "__init__.py", "plugin.json", "LICENSE", "README.md", "pyproject.toml", ".gitignore",
        "byte_atlas/__init__.py", "byte_atlas/core/__init__.py", "byte_atlas/bn_adapter.py", "byte_atlas/plugin.py",
        "tests/conftest.py", "tests/fake_binaryninja/binaryninja/__init__.py", "tests/test_adapter.py",
        "tests/test_manifest.py", "tests/test_registration.py",
    ):
        assert os.path.isfile(os.path.join(ROOT, relative)), relative
    for module in CORE_MODULES:
        assert os.path.isfile(os.path.join(CORE, f"{module}.py")), module
    for path in CORE_FILES:
        name = os.path.basename(path)[:-3]
        if name != "__init__":
            test_file = TESTED_IN.get(name, f"test_core_{name}.py")
            assert os.path.isfile(os.path.join(ROOT, "tests", test_file)), name


def test_entry_point_contract():
    with open(os.path.join(ROOT, "__init__.py"), encoding="utf-8") as handle:
        text = handle.read()
    assert text == (
        "try:\n"
        "    from .byte_atlas.plugin import register as _r\n"
        "    _r()\n"
        "except ImportError:\n"
        "    pass\n"
    )


@pytest.mark.parametrize("path", CORE_FILES, ids=os.path.basename)
def test_core_imports_only_the_standard_library(path):
    for _, module, level in _imports(_parse(path)):
        if level:
            continue
        top = module.split(".")[0]
        assert top != "binaryninja", path
        assert top == "__future__" or top in sys.stdlib_module_names, (path, module)


@pytest.mark.parametrize("path", PACKAGE_FILES, ids=os.path.basename)
def test_only_glue_modules_import_binaryninja(path):
    uses_bn = any(module.split(".")[0] == "binaryninja" and not level for _, module, level in _imports(_parse(path)))
    if uses_bn:
        assert os.path.basename(path) in GLUE_MODULES and os.path.dirname(path) == PACKAGE


@pytest.mark.parametrize("path", PACKAGE_FILES, ids=os.path.basename)
def test_package_imports_are_relative(path):
    for node, module, level in _imports(_parse(path)):
        if level:
            continue
        top = module.split(".")[0]
        assert top != "byte_atlas", f"{path}:{node.lineno} imports the package by name"
        assert top in sys.stdlib_module_names or top in ("__future__", "binaryninja"), (path, module)


@pytest.mark.parametrize("path", PACKAGE_FILES + [os.path.join(ROOT, "__init__.py")], ids=os.path.basename)
def test_no_dynamic_code_execution_network_or_processes(path):
    tree = _parse(path)
    for _, module, level in _imports(tree):
        if not level:
            assert module.split(".")[0] not in FORBIDDEN_MODULES, (path, module)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in FORBIDDEN_CALLS, (path, node.lineno)
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "os":
                    assert node.func.attr not in FORBIDDEN_OS_CALLS, (path, node.lineno)
                if node.func.value.id == "importlib":
                    assert node.func.attr != "import_module", (path, node.lineno)


@pytest.mark.parametrize("path", PACKAGE_FILES, ids=os.path.basename)
def test_future_annotations(path):
    tree = _parse(path)
    body = [node for node in tree.body if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]
    if not body:
        return  # docstring-only package marker
    if os.path.basename(path) == "__init__.py" and not any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in body):
        return
    assert isinstance(body[0], ast.ImportFrom) and body[0].module == "__future__", path
    assert any(alias.name == "annotations" for alias in body[0].names), path


@pytest.mark.parametrize("path", CORE_FILES, ids=os.path.basename)
def test_core_has_no_mutable_module_state(path):
    """Module-level names in core are constants: no lists, dicts, sets or ``global`` rebinding."""
    tree = _parse(path)
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if all(isinstance(target, ast.Name) and target.id == "__all__" for target in targets):
                continue
            value = node.value
            assert not isinstance(value, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)), (
                path, node.lineno)
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                assert value.func.id not in ("list", "dict", "set", "bytearray", "Counter", "defaultdict"), (
                    path, node.lineno)
    for node in ast.walk(tree):
        assert not isinstance(node, ast.Global), (path, node.lineno)


@pytest.mark.parametrize("path", PACKAGE_FILES + list(_python_files(os.path.join(ROOT, "tests"))), ids=os.path.basename)
def test_python_310_compatible_constructs(path):
    tree = _parse(path)
    for _, module, level in _imports(tree):
        assert module not in ("tomllib",), path
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "typing":
            assert not {alias.name for alias in node.names} & {"Self", "override", "TypeAlias", "LiteralString"}, path
        if isinstance(node, ast.Name):
            assert node.id not in ("ExceptionGroup", "BaseExceptionGroup"), path
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            assert (node.value.id, node.attr) not in {("datetime", "UTC"), ("itertools", "batched")}, path
        for newer in ("TryStar", "TypeAlias", "TypeVar", "ParamSpec", "TypeVarTuple"):
            node_type = getattr(ast, newer, None)
            assert node_type is None or not isinstance(node, node_type), (path, newer)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert not getattr(node, "type_params", None), path


def test_text_files_are_utf8_without_bom_or_nul():
    for directory, subdirectories, files in os.walk(ROOT):
        subdirectories[:] = [name for name in subdirectories if name not in ("__pycache__", ".pytest_cache", ".git")]
        for name in files:
            if name.endswith((".py", ".md", ".json", ".toml")) or name in ("LICENSE", ".gitignore"):
                with open(os.path.join(directory, name), "rb") as handle:
                    raw = handle.read()
                assert not raw.startswith(b"\xef\xbb\xbf"), name
                assert b"\x00" not in raw, name
                raw.decode("utf-8")


def test_readme_documents_every_command_and_setting():
    from byte_atlas import plugin

    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
        readme = handle.read()
    for _, name, _, _, _ in plugin.COMMANDS:
        assert name.replace("\\", " > ") in readme, name
    for key, _ in plugin.SETTINGS:
        assert f"`{key}`" in readme, key
