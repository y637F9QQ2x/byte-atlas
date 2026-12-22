from __future__ import annotations

import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALLOWED_TYPES = {"core", "ui", "architecture", "binaryview", "helper", "sync"}
FORBIDDEN_NAME_WORDS = ("binary ninja", "binaryninja", "binja", "plugin", "extension")
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
INSTALL_TEXT = "Install via the Extension Manager (Plugins > Manage Extensions)."
REQUIRED = {
    "pluginmetadataversion": int,
    "name": str,
    "type": list,
    "api": list,
    "description": str,
    "longdescription": str,
    "license": dict,
    "platforms": list,
    "installinstructions": dict,
    "dependencies": dict,
    "version": str,
    "author": str,
    "minimumbinaryninjaversion": int,
}


@pytest.fixture(scope="module")
def manifest():
    with open(os.path.join(ROOT, "plugin.json"), encoding="utf-8") as handle:
        return json.load(handle)


def _read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        return handle.read()


def _raw(name):
    with open(os.path.join(ROOT, name), "rb") as handle:
        return handle.read()


def test_required_keys_and_types(manifest):
    for key, expected in REQUIRED.items():
        assert key in manifest, key
        assert isinstance(manifest[key], expected), key
        assert not isinstance(manifest[key], bool), key
    assert set(manifest) == set(REQUIRED)
    assert manifest["pluginmetadataversion"] == 2


def test_name(manifest):
    name = manifest["name"]
    assert name == "Byte Atlas"
    assert 0 < len(name) <= 64
    assert not any(word in name.lower() for word in FORBIDDEN_NAME_WORDS)


def test_type_api_and_platforms(manifest):
    assert manifest["type"] == ["helper"]
    assert manifest["type"] and set(manifest["type"]) <= ALLOWED_TYPES
    assert manifest["api"] == ["python3"]
    assert manifest["platforms"] == ["Darwin", "Linux", "Windows"]
    assert set(manifest["installinstructions"]) == set(manifest["platforms"])
    assert manifest["installinstructions"] == {platform: INSTALL_TEXT for platform in manifest["platforms"]}


def test_descriptions(manifest):
    assert manifest["description"] == "Hilbert curve and entropy binary visualization"
    assert 0 < len(manifest["description"]) <= 50
    long = manifest["longdescription"]
    assert 200 < len(long) < 4000
    from byte_atlas import plugin

    for _, name, _, _, _ in plugin.COMMANDS:  # every command is described, by its menu path
        leaf = name.split("\\", 1)[1].replace("\\", " > ")
        assert leaf.split(" > ")[-1].rstrip(".") in long or leaf.startswith("Selection"), name
    for key in ("byte_atlas.source", "byte_atlas.maxBytes", "byte_atlas.regionThreshold", "Plugins > Byte Atlas"):
        assert key in long
    # Markdown shown by the Extension Manager instead of the README (whose relative links would break there)
    assert "## Features" in long and "## Usage" in long
    assert long.index("## Features") < long.index("## Usage")
    assert "](" not in long  # no links, relative or otherwise
    assert "byteatlas." not in long.replace("the old `byteatlas.` names", "")  # only the migration note


def test_no_personal_or_machine_paths_in_shipped_files():
    # A drive path into a user or tools folder, or a Unix home directory.  The words are joined at run time so
    # that this file does not match itself.
    users = "Us" + "ers"
    pattern = re.compile("|".join((
        r"\b[A-Za-z]:[\\/]+(?:%s|Tools)\b" % users,
        r"(?<![\w.])/home/[A-Za-z0-9_]",
        r"(?<![\w.])/%s/[A-Za-z0-9_]" % users,
    )))
    skipped = {".git", "__pycache__", ".pytest_cache", "htmlcov"}
    for folder, directories, files in os.walk(ROOT):
        directories[:] = [name for name in directories if name not in skipped]
        for name in files:
            if name == ".coverage":
                continue
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                text = handle.read().decode("utf-8", "replace")
            assert not pattern.search(text), os.path.relpath(path, ROOT)


def test_version(manifest):
    from byte_atlas import __version__

    assert manifest["version"] == "1.0.4" == __version__
    assert VERSION_RE.match(manifest["version"])


def test_author_dependencies_and_minimum_version(manifest):
    assert manifest["author"] == "Kazuma Matsumoto"
    assert manifest["dependencies"] == {}
    assert manifest["minimumbinaryninjaversion"] == 10601


def test_license_matches_the_license_file(manifest):
    raw = _raw("LICENSE")
    assert b"\r" not in raw and not raw.startswith(b"\xef\xbb\xbf")
    assert raw == manifest["license"]["text"].encode("utf-8")  # byte for byte, not after newline translation
    text = raw.decode("utf-8")
    assert manifest["license"] == {"name": "MIT", "text": text}
    assert text.startswith("MIT License\n\nCopyright (c) 2026 Kazuma Matsumoto\n\nPermission is hereby granted, free of charge")
    assert 'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND' in text
    assert text.endswith("OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\nSOFTWARE.\n")


def test_root_files_exist():
    for name in ("plugin.json", "LICENSE", "README.md", "__init__.py", "pyproject.toml", ".gitignore",
                 ".gitattributes", ".github/workflows/ci.yml", ".github/workflows/release.yml"):
        assert os.path.isfile(os.path.join(ROOT, name)), name


def test_gitattributes_forces_lf():
    # without it, Windows checkouts get a CRLF LICENSE that no longer matches plugin.json
    assert _raw(".gitattributes") == b"* text=auto eol=lf\n"


def test_gitignore_entries():
    entries = set(_read(".gitignore").split())
    assert {"__pycache__/", "*.pyc", ".pytest_cache/", "*.bndb", "dist/", "*.egg-info/", ".coverage",
            "htmlcov/"} <= entries


def test_pytest_configuration():
    text = _read("pyproject.toml")
    assert text.splitlines()[0] == "# Byte Atlas is a Binary Ninja plugin, not an installable Python distribution."
    assert "[tool.pytest.ini_options]" in text
    assert 'testpaths = ["tests"]' in text
    assert 'addopts = "--import-mode=importlib -q"' in text
    assert re.search(r"^branch = true$", text, re.M)
    assert re.search(r"^fail_under = 90$", text, re.M)  # what makes the CI coverage step enforce anything
    assert 'include = ["byte_atlas/core/*"]' in text


def test_ci_matrix_and_release_workflow():
    ci = _read(".github/workflows/ci.yml")
    assert "os: [ubuntu-latest, windows-latest]" in ci
    assert "macos" not in ci  # scarce macOS runners must never queue, cancel or fail a run
    assert 'python-version: ["3.10", "3.11", "3.12", "3.13"]' in ci
    assert "fail-fast: false" in ci
    assert 'python -m pip install pytest "coverage[toml]"' in ci
    assert "python -m coverage run -m pytest tests/ -v" in ci
    assert "python -m coverage report" in ci
    assert "Vector35/plugin_actions@v1" in _read(".github/workflows/release.yml")


def test_readme_has_no_generated_text_markers():
    readme = _read("README.md")
    for phrase in ("Cl" + "aude", "Anthro" + "pic", "Generated with", "Co-Authored-By", "Chat" + "GPT", "Open" + "AI"):
        assert phrase.lower() not in readme.lower(), phrase


def test_readme_license_line_and_no_byline():
    readme = _read("README.md")
    assert readme.endswith("\nMIT, see [LICENSE](LICENSE).\n")
    license_section = readme[readme.index("\n## License\n"):]
    # third-party notices, repeated from the PROVENANCE files
    for notice in (".github/PROVENANCE.md", "tests/fake_binaryninja/PROVENANCE.md", "Vector35/sample_plugin",
                   "Vector35/binaryninja-api", "Copyright (c) 2015-2026 Vector 35 Inc"):
        assert notice in license_section, notice
    assert "Kazuma Matsumoto" not in readme  # the copyright holder is named in LICENSE and plugin.json only
    for phrase in ("by Kazuma", "Author:", "Created by"):
        assert phrase not in readme, phrase
