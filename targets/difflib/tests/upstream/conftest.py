"""Stand in for ``test.support``, which most Python installations leave out.

CPython's test_difflib.py only needs ``findfile`` from it, to find its HTML file.
"""

import sys
from pathlib import Path
from types import ModuleType


def findfile(filename: str) -> str:
    return str(Path(__file__).with_name(filename))


support = ModuleType("test.support")
support.findfile = findfile
sys.modules["test.support"] = support
