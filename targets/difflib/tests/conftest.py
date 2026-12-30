"""Make sure that all tests run against the difflib in ``src/``.

pytest imports unittest, and unittest imports the standard library's difflib, before the
``pythonpath`` setting in pyproject.toml takes effect.  Without this file, a plain
``pytest`` run would test CPython against itself, and pass.
"""

import importlib
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "src" / "difflib" / "__init__.py"


def is_from_source(module: object) -> bool:
    return Path(getattr(module, "__file__", None) or "").resolve() == SOURCE


if not is_from_source(sys.modules.get("difflib")):
    sys.modules.pop("difflib", None)
    sys.path.insert(0, str(SOURCE.parents[1]))
    importlib.import_module("difflib")


@pytest.fixture(scope="module", autouse=True)
def module_uses_source(request: pytest.FixtureRequest) -> None:
    """Fail every test in a file that has imported some other difflib."""
    assert is_from_source(request.module.difflib), request.module.difflib
