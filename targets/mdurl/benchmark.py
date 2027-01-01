"""Time this mdurl against the original on a few typical URLs.

It needs an interpreter that has the original, version 0.1.2:

    uv run --no-project --with mdurl==0.1.2 python3 benchmark.py

It prints the best CPU time of several rounds, in which the two copies take turns, so that a busy
machine affects both alike.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
from collections.abc import Callable
from itertools import count
from pathlib import Path
from types import ModuleType

import mdurl as original

OURS = Path(__file__).resolve().parent / "src" / "mdurl"
ORIGINAL = Path(original.__file__).resolve().parent
ROUNDS = 25
SECONDS_PER_ROUND = 0.02

PLAIN = "https://user@example.org:8443/docs/guide/intro?page=2&q=hello#top"
SPACES = "https://example.org/a b/c%20d/100%?q=hello world"
ACCENT = "https://example.org/café/menu?q=hello"
JAPANESE = "https://ja.wikipedia.org/wiki/日本語の文章"
JAPANESE_ESCAPED = original.encode(JAPANESE)
PARSED = original.parse(PLAIN)
numbers = count()


def normalize(module: ModuleType, url: str) -> str:
    """Do what markdown-it-py does with the URL of each link."""
    return module.encode(module.format(module.parse(url, slashes_denote_host=True)))


CASES: dict[str, Callable[[ModuleType], object]] = {
    "encode a URL that needs no escapes": lambda m: m.encode(PLAIN),
    "encode spaces and a stray %": lambda m: m.encode(SPACES),
    "encode one é": lambda m: m.encode(ACCENT),
    "encode six Japanese characters": lambda m: m.encode(JAPANESE),
    "encode with a new `exclude` each time": lambda m: m.encode(PLAIN, f"/{next(numbers)}"),
    "decode a URL without escapes": lambda m: m.decode(PLAIN),
    "decode two %20": lambda m: m.decode("https://example.org/a%20b/c%20d"),
    "decode six Japanese characters": lambda m: m.decode(JAPANESE_ESCAPED),
    "parse a URL with all parts": lambda m: m.parse(PLAIN),
    "parse a path": lambda m: m.parse("/docs/guide?page=2"),
    "parse a URL with a Japanese host": lambda m: m.parse("https://日本語.example/a"),
    "format a URL with all parts": lambda m: m.format(PARSED),
    "parse, format and encode a link": lambda m: normalize(m, PLAIN),
}


def load_ours() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ours", OURS / "__init__.py", submodule_search_locations=[str(OURS)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["ours"] = module
    spec.loader.exec_module(module)
    return module


def call_time(call: Callable[[ModuleType], object], module: ModuleType, loops: int) -> float:
    start = time.process_time()
    for _ in range(loops):
        call(module)
    return (time.process_time() - start) / loops


def import_time(folder: Path, preload: str) -> float:
    """Return the seconds that ``import mdurl`` takes in a new process."""
    script = (
        f"import sys, time, {preload}; sys.path.insert(0, {str(folder)!r}); "
        "start = time.process_time(); import mdurl; print(time.process_time() - start)"
    )
    # Without the site module, nothing else is imported first.
    command = [sys.executable, "-I", "-S", "-c", script]
    return float(subprocess.run(command, capture_output=True, check=True).stdout)


def report(label: str, before: Callable[[], float], after: Callable[[], float]) -> None:
    pairs = [(before(), after()) for _ in range(ROUNDS)]
    old, new = (min(times) * 1e6 for times in zip(*pairs))
    print(f"{label:46}{old:10.2f}{new:10.2f}{new / old:8.2f}")


def main() -> None:
    if original.__version__ != "0.1.2" or ORIGINAL == OURS:
        raise SystemExit("this needs the original mdurl 0.1.2 installed")
    ours = load_ours()
    print(f"Python {sys.version.split()[0]}, best of {ROUNDS} rounds, CPU microseconds")
    print(f"{'':46}{'original':>10}{'ours':>10}{'ratio':>8}")
    for label, call in CASES.items():
        if "new `exclude`" not in label:
            assert tuple(call(original)) == tuple(call(ours))
        loops = max(1, round(SECONDS_PER_ROUND / call_time(call, original, 200)))
        report(
            label,
            lambda: call_time(call, original, loops),
            lambda: call_time(call, ours, loops),
        )
    for label, preload in (
        ("import mdurl", "sys"),
        ("import mdurl, `urllib.parse` already loaded", "urllib.parse"),
    ):
        report(
            label,
            lambda: import_time(ORIGINAL.parent, preload),
            lambda: import_time(OURS.parent, preload),
        )


if __name__ == "__main__":
    main()
