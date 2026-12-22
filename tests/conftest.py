"""Test bootstrap.

The fake ``binaryninja`` package must win over any real installation, so a
real ``binaryninja`` already imported (for example by a site customisation)
is dropped from ``sys.modules`` and the fake package directory is put at the
front of ``sys.path`` before anything imports the plugin.  The repository
root (holding the ``byte_atlas`` package) and this directory (for the
``_support`` helpers) follow.
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAKE_BN = os.path.join(HERE, "fake_binaryninja")

for _name in [name for name in sys.modules if name == "binaryninja" or name.startswith("binaryninja.")]:
    del sys.modules[_name]

for _path in (HERE, ROOT, FAKE_BN):
    while _path in sys.path:
        sys.path.remove(_path)
    sys.path.insert(0, _path)

import binaryninja  # noqa: E402  (must resolve to the fake package)
import pytest  # noqa: E402

assert os.path.dirname(os.path.dirname(os.path.abspath(binaryninja.__file__))) == FAKE_BN, (
    "tests must run against the fake binaryninja package"
)


@pytest.fixture(autouse=True)
def _fresh_fake_binaryninja():
    """Reset everything the fake API records (and what the adapter remembers per view), around every test."""
    from byte_atlas import bn_adapter

    binaryninja._reset()
    bn_adapter._LEGACY.clear()
    bn_adapter._PRESENT.clear()
    yield
    binaryninja._reset()
    bn_adapter._LEGACY.clear()
    bn_adapter._PRESENT.clear()


@pytest.fixture
def bn():
    return binaryninja


@pytest.fixture
def plugin(monkeypatch):
    """The plugin module with fresh registration state and its settings registered."""
    from byte_atlas import plugin as module

    monkeypatch.setattr(module, "_REGISTERED", False)
    module._register_settings()
    return module
