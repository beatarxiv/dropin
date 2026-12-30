"""Make every test use the jmespath in ``src/``, even if pytest has imported another one."""

import importlib
import sys
from pathlib import Path

PACKAGE = "jmespath"
SRC = Path(__file__).resolve().parents[1] / "src"

for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
    del sys.modules[name]
sys.path.insert(0, str(SRC))

module = importlib.import_module(PACKAGE)
if SRC not in Path(module.__file__ or "").resolve().parents:
    raise ImportError(f"the tests would use {module.__file__} instead of {SRC}")
