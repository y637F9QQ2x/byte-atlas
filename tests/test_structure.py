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
FORBIDDEN_OS_CALLS = {"system", "popen", "execv", "execve", "execl", "spawnl", "spawnv", "startfile", "fork", "forkpty",
                      "remove", "unlink", "rmdir", "removedirs"}
#: os.exec*, os.spawn* and os.posix_spawn* in all their variants
FORBIDDEN_OS_PREFIXES = ("exec", "spawn", "posix_spawn")
DELETE_CALLS = {"remove", "unlink", "rmdir", "removedirs", "rmtree"}
#: ``(file, function)`` pairs allowed to delete a file: only the plugin's own temporary file
DELETE_ALLOWED = {(os.path.join(PACKAGE, "plugin.py"), "_discard_temporary")}
#: File I/O the core must not do (the plugin glue writes files)
CORE_FILE_IO_OS_CALLS = {"open", "fdopen", "replace", "rename", "fsync", "write", "makedirs", "mkdir", "truncate"}
CORE_FILE_IO_MODULES = {"tempfile", "shutil", "pathlib", "io"}


def _python_files(base):
    for directory, subdirectories, files in os.walk(base):
        subdirectories[:] = [name for name in subdirectories if name != "__pycache__"]
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(directory, name)


def _parse(path):
    with open(path, encoding="utf-8") as handle:
        return ast.parse(handle.read(), filename=path)


def _calls_by_function(tree):
    """``(name of the enclosing function or None, call)`` for every call in ``tree``."""

    def visit(node, function):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else function
            if isinstance(child, ast.Call):
                yield inner, child
            yield from visit(child, inner)

    yield from visit(tree, None)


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
        "except ImportError as _exc:\n"
        "    # Nothing to register without Binary Ninja, or when a tool imports this file on its own.\n"
        "    # Any other import failure inside the plugin package is a real error: let it reach Binary Ninja's log.\n"
        "    if __package__ and (_exc.name or \"\").partition(\".\")[0] != \"binaryninja\":\n"
        "        raise\n"
    )
    # the same contract, structurally: one try statement whose ImportError handler re-raises
    # every failure that is not a missing Binary Ninja, and never silently passes
    tree = ast.parse(text)
    assert len(tree.body) == 1 and isinstance(tree.body[0], ast.Try)
    statement = tree.body[0]
    assert not statement.orelse and not statement.finalbody and len(statement.handlers) == 1
    handler = statement.handlers[0]
    assert isinstance(handler.type, ast.Name) and handler.type.id == "ImportError" and handler.name == "_exc"
    last = handler.body[-1]
    assert isinstance(last, ast.If) and len(last.body) == 1 and isinstance(last.body[0], ast.Raise)
    assert last.body[0].exc is None and not last.orelse
    assert not any(isinstance(node, ast.Pass) for node in ast.walk(tree))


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
    for function, node in _calls_by_function(tree):
        func = node.func
        if isinstance(func, ast.Name):
            assert func.id not in FORBIDDEN_CALLS, (path, node.lineno)
        if not isinstance(func, ast.Attribute):
            continue
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        deletes = func.attr in ("unlink", "rmtree") or (owner == "os" and func.attr in DELETE_CALLS)
        if deletes:
            assert (path, function) in DELETE_ALLOWED, f"{path}:{node.lineno} deletes a file in {function}()"
        elif owner == "os":
            assert func.attr not in FORBIDDEN_OS_CALLS, (path, node.lineno)
            assert not func.attr.startswith(FORBIDDEN_OS_PREFIXES), (path, node.lineno)
        if owner == "importlib":
            assert func.attr != "import_module", (path, node.lineno)


def test_the_delete_allowlist_is_exact():
    # the allowed delete exists (so the allowlist cannot silently go stale) and removes only through os.unlink
    found = {(path, function) for path in PACKAGE_FILES for function, node in _calls_by_function(_parse(path))
             if isinstance(node.func, ast.Attribute) and node.func.attr in DELETE_CALLS
             and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"}
    assert found == DELETE_ALLOWED


@pytest.mark.parametrize("path", CORE_FILES, ids=os.path.basename)
def test_core_does_no_file_io(path):
    tree = _parse(path)
    for _, module, level in _imports(tree):
        if not level:
            assert module.split(".")[0] not in CORE_FILE_IO_MODULES, (path, module)
    for _, node in _calls_by_function(tree):
        func = node.func
        if isinstance(func, ast.Name):
            assert func.id != "open", (path, node.lineno)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.value.id == "os":
                assert func.attr not in CORE_FILE_IO_OS_CALLS, (path, node.lineno)
            assert (func.value.id, func.attr) != ("io", "open"), (path, node.lineno)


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
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # functools.lru_cache / functools.cache keep a module-level cache
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
                assert name not in ("lru_cache", "cache"), (path, node.lineno)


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


def _readme():
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
        return handle.read()


def _section(text, heading):
    start = text.index(f"\n{heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end < 0 else text[start:end]


def test_readme_documents_every_command_and_setting():
    from byte_atlas import plugin

    readme = _readme()
    for _, name, _, _, _ in plugin.COMMANDS:
        assert "Plugins > " + name.replace("\\", " > ") in readme, name
    for key, _ in plugin.SETTINGS:
        assert f"`{key}`" in readme, key
    for heading in ("## Installation", "## Usage", "## Settings", "## Limitations", "## Prior art", "## Development",
                    "## License"):
        assert f"\n{heading}\n" in readme, heading
    assert "Plugins > Manage Extensions" in _section(readme, "## Installation")
    development = _section(readme, "## Development")
    assert "BN_INSTALL_DIR" in development
    assert 'python -m pip install pytest "coverage[toml]"' in development
    assert "python -m coverage run -m pytest tests/ -v" in development
    assert "python -m coverage report" in development


def test_readme_settings_table_gives_every_key_with_its_title():
    from byte_atlas import plugin

    settings = _section(_readme(), "## Settings")
    assert "| Setting | Title | Default | Meaning |" in settings
    for key, properties in plugin.SETTINGS:
        assert f"| `{key}` | {properties['title']} | " in settings, key


def test_readme_limitations_document_the_region_table_cap():
    from byte_atlas.core import report

    limitations = " ".join(_section(_readme(), "## Limitations").split())
    assert (f"The region table of Show Report lists at most {report.MAX_REGION_ROWS:,} regions; the rest are "
            "written to the Binary Ninja log") in limitations


def test_readme_credits_prior_art():
    prior_art = _section(_readme(), "## Prior art")
    for name in ("binvis", "scurve", "Aldo Cortesi", "Cantor Dust", "Battelle", "Chris Domas", "Veles", "CodiLime",
                 "ent", "John Walker", "binwalk", "ReFirm Labs", "Ghidra", "IDAtropy", "Triage Summary", "Feature Map",
                 "Firmware Ninja", "BinaryView.get_entropy", "Vector 35", "Obfuscation Detection", "Tim Blazytko",
                 "bin2hilbert.py", "lwerdna"):
        assert name in prior_art, name
    for licence in ("MIT", "Apache-2.0", "GPL-2.0", "GPL-3.0", "public domain", "states no licence"):
        assert licence in prior_art, licence
    assert "No code from these projects is used; this implementation follows the public" in prior_art
    assert "not affiliated with or endorsed by" in prior_art
    assert "sincere thanks" in prior_art and "modest, partial helper" in prior_art
    words = set(prior_art.lower().replace(",", " ").replace(".", " ").split())
    for claim in ("first", "only", "best", "better", "faster", "superior", "unique"):
        assert claim not in words, claim


def _shipped_files():
    for directory, subdirectories, files in os.walk(ROOT):
        subdirectories[:] = [name for name in subdirectories
                             if name not in ("__pycache__", ".pytest_cache", ".git", "htmlcov")]
        for name in files:
            if name != ".coverage":
                yield os.path.join(directory, name)


def test_no_bundled_test_data_or_binary_files():
    # Every test input is generated by the tests (see tests/_support.py), so nothing third-party is bundled.
    assert not os.path.exists(os.path.join(ROOT, "tests", "data"))
    for path in _shipped_files():
        relative = os.path.relpath(path, ROOT).replace(os.sep, "/")
        if relative.startswith("tests/"):
            assert relative.endswith(".py") or relative == "tests/fake_binaryninja/PROVENANCE.md", relative
        assert not relative.lower().endswith((".png", ".jpg", ".gif", ".bin", ".exe", ".dll", ".so", ".zip", ".gz")), \
            relative


def test_third_party_material_carries_its_notice():
    with open(os.path.join(ROOT, ".github", "PROVENANCE.md"), encoding="utf-8") as handle:
        workflow = handle.read()
    assert "https://github.com/Vector35/sample_plugin" in workflow and "MIT License" in workflow
    assert "Copyright (c) <year> <copyright holders>" in workflow and "not affiliated with or endorsed by" in workflow
    with open(os.path.join(ROOT, "tests", "fake_binaryninja", "PROVENANCE.md"), encoding="utf-8") as handle:
        stand_in = handle.read()
    assert "https://github.com/Vector35/binaryninja-api" in stand_in and "MIT License" in stand_in
    assert "Copyright (c) 2015-2026 Vector 35 Inc" in stand_in and "not affiliated with or endorsed by" in stand_in
    with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as handle:
        assert handle.read().startswith("# Cut a new release of this Binary Ninja plugin.\n")  # kept unmodified


def test_no_material_from_removed_third_party_sources():
    # The names are joined at run time so that this file does not match itself.
    names = ("OE" + "IS", "Rosetta" + " Code", "Png" + "Suite", "Color" + "Brewer", "Wiki" + "pedia",
             "Numerical" + " Recipes", "Len" + "tz", "widely" + " published")
    for path in _shipped_files():
        if path.endswith((".py", ".md", ".json", ".toml", ".yml")):
            with open(path, encoding="utf-8") as handle:
                text = handle.read().lower()
            for name in names:
                assert name.lower() not in text, (os.path.relpath(path, ROOT), name)
