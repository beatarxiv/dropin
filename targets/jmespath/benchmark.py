"""Time this jmespath against the original on a few typical expressions.

It needs an interpreter that has the original, version 1.1.0:

    uv run --no-project --with jmespath==1.1.0 python3 benchmark.py

It prints the best CPU time of several rounds, in which the two copies take
turns, so that a busy machine affects both alike.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import jmespath as original

OURS = Path(__file__).resolve().parent / 'src' / 'jmespath'
ORIGINAL = Path(original.__file__).resolve().parent
ROUNDS = 25
SECONDS_PER_ROUND = 0.02

DOCUMENT = {
    'foo': {'bar': 1},
    'first': 0,
    'items': [{'type': 'abc'[i % 3], 'id': i} for i in range(50)],
}
ECS = ('length(services[?!(length(deployments) == `1` && '
       'runningCount == desiredCount)]) == `0`')
COMPILE = {'compile foo.bar': 'foo.bar', "compile botocore's ECS check": ECS}
SEARCH = {
    'foo.bar': 'foo.bar',
    "items[?type=='a'].id, 50 items": "items[?type=='a'].id",
    'items[?contains(`["a","b","c"]`, type)].id, 50 items':
        'items[?contains(`["a","b","c"]`, type)].id',
    'tags || `[]`': 'tags || `[]`',
    'contains(<1,000 numbers>, first)':
        f'contains(`{json.dumps(list(range(1000)))}`, first)',
}


def load_ours() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        'ours', OURS / '__init__.py', submodule_search_locations=[str(OURS)])
    module = importlib.util.module_from_spec(spec)
    sys.modules['ours'] = module
    spec.loader.exec_module(module)
    return module


def compiling(module: ModuleType, expression: str) -> Callable[[], object]:
    def call() -> object:
        module.parser.Parser.purge()
        return module.compile(expression)
    return call


def searching(module: ModuleType, expression: str) -> Callable[[], object]:
    compiled = module.compile(expression)
    return lambda: compiled.search(DOCUMENT)


def call_time(call: Callable[[], object], loops: int) -> float:
    start = time.process_time()
    for _ in range(loops):
        call()
    return (time.process_time() - start) / loops


def import_time(folder: Path) -> float:
    """Return the seconds that ``import jmespath`` takes in a new process."""
    script = (
        f'import sys, time; sys.path.insert(0, {str(folder)!r}); '
        'start = time.process_time(); import jmespath; '
        'print(time.process_time() - start)')
    # Without the site module, nothing else is imported first.
    command = [sys.executable, '-I', '-S', '-c', script]
    return float(
        subprocess.run(command, capture_output=True, check=True).stdout)


def report(label: str, before: Callable[[], float],
           after: Callable[[], float]) -> None:
    pairs = [(before(), after()) for _ in range(ROUNDS)]
    old, new = (min(times) * 1e6 for times in zip(*pairs))
    print(f'{label:54}{old:10.2f}{new:10.2f}{new / old:8.2f}')


def main() -> None:
    if original.__version__ != '1.1.0' or ORIGINAL == OURS:
        raise SystemExit('this needs the original jmespath 1.1.0 installed')
    ours = load_ours()
    print(f'Python {sys.version.split()[0]}, best of {ROUNDS} rounds, '
          'CPU microseconds')
    print(f'{"":54}{"original":>10}{"ours":>10}{"ratio":>8}')
    for prepare, cases in ((compiling, COMPILE), (searching, SEARCH)):
        for label, expression in cases.items():
            old, new = prepare(original, expression), prepare(ours, expression)
            assert repr(old()) == repr(new())
            loops = max(1, round(SECONDS_PER_ROUND / call_time(old, 200)))
            report(label, lambda: call_time(old, loops),
                   lambda: call_time(new, loops))
    report('import jmespath', lambda: import_time(ORIGINAL.parent),
           lambda: import_time(OURS.parent))


if __name__ == '__main__':
    main()
