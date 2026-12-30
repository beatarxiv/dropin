"""Time this difflib against the standard library's on a few realistic inputs.

Run it with ``python benchmark.py``.  It prints the best CPU time of several rounds, in which
the two modules take turns, so that a busy machine affects both alike.
"""

import argparse
import importlib.util
import keyword
import random
import subprocess
import sys
import sysconfig
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

OURS = Path(__file__).resolve().parent / "src" / "difflib" / "__init__.py"
STDLIB = Path(sysconfig.get_path("stdlib")) / "difflib.py"
ROUNDS = 15


def load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def edited(lines: list[str], share: float) -> list[str]:
    """Return a copy with a share of the lines changed, removed or added to."""
    rng = random.Random(0)
    result = []
    for line in lines:
        if rng.random() < share:
            line = rng.choice([line.replace("e", "E", 1), "", line + "    new = line\n"])
        result += line.splitlines(keepends=True)
    return result


def cpu_time(call: Callable[[], object]) -> float:
    start = time.process_time()
    call()
    return time.process_time() - start


def import_time(folder: Path, preload: str) -> float:
    """Return the seconds that ``import difflib`` takes in a new process."""
    script = (
        f"import sys, time, {preload}; sys.path.insert(0, {str(folder)!r}); "
        "start = time.process_time(); import difflib; print(time.process_time() - start)"
    )
    # Without the site module, nothing else is imported first.
    command = [sys.executable, "-I", "-S", "-c", script]
    return float(subprocess.run(command, capture_output=True, check=True).stdout)


def main() -> None:
    source = Path(argparse.__file__).read_text(encoding="utf-8").splitlines(keepends=True)
    changed = edited(source, 0.03)
    text, changed_text = "".join(source[:60]), "".join(edited(source[:60], 0.2))
    names = sorted({name for module in list(sys.modules.values()) for name in dir(module)})

    cases: dict[str, Callable[[ModuleType], object]] = {
        f"unified_diff, {len(source)} lines": lambda m: list(m.unified_diff(source, changed)),
        f"ndiff, {len(source)} lines": lambda m: list(m.ndiff(source, changed)),
        "HtmlDiff.make_file, 500 lines": lambda m: m.HtmlDiff(wrapcolumn=80).make_file(
            source[:500], changed[:500]
        ),
        f"get_close_matches, {len(names)} names": lambda m: m.get_close_matches(
            "splitlnies", names
        ),
        f"get_close_matches, {len(keyword.kwlist)} keywords, 100 times": lambda m: [
            m.get_close_matches("improt", keyword.kwlist) for _ in range(100)
        ],
        f"ratio, {len(text)} characters": lambda m: m.SequenceMatcher(
            None, text, changed_text
        ).ratio(),
    }
    ours, stdlib = load(OURS, "ours"), load(STDLIB, "stdlib")
    print(f"Python {sys.version.split()[0]}, best of {ROUNDS} rounds, CPU milliseconds")
    print(f"{'':48}{'stdlib':>9}{'ours':>9}{'ours/stdlib':>13}")

    def report(label: str, before: list[float], after: list[float]) -> None:
        old, new = min(before) * 1000, min(after) * 1000
        print(f"{label:48}{old:9.2f}{new:9.2f}{new / old:13.2f}")

    for label, call in cases.items():
        assert call(ours) is not None
        pairs = [
            (cpu_time(lambda: call(stdlib)), cpu_time(lambda: call(ours)))
            for _ in range(ROUNDS)
        ]
        report(label, *map(list, zip(*pairs)))
    folders = STDLIB.parent, OURS.parents[1]
    for label, preload in (("import", "sys"), ("import, typing already loaded", "typing")):
        pairs = [
            (import_time(folders[0], preload), import_time(folders[1], preload))
            for _ in range(ROUNDS)
        ]
        report(label, *map(list, zip(*pairs)))


if __name__ == "__main__":
    main()
