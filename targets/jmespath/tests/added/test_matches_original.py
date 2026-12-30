"""Compare with the original ``jmespath`` 1.1.0 on seeded random searches."""
from __future__ import annotations

import json
import subprocess
import sys
from random import Random
from typing import Any

import pytest
import search_worker

SEED = 110
CASES = 3000

# Of the source files in the 1.1.0 tag, which are the ones on PyPI too.  It
# stops this copy from being compared with itself.
ORIGINAL_SHA256 = (
    'c2b603e7e2c43f6328b0831485978852f2b44a730d8c291c1fc7880104e55b24')

# The original is looked for in this interpreter, then in uv's local cache.
# -I ignores PYTHONPATH, which may point at this copy.
ORIGINALS = (
    [sys.executable, '-I'],
    ['uv', 'run', '--no-project', '--offline', '--python', sys.executable,
     '--with', 'jmespath==1.1.0', 'python3', '-I'],
)

LEAVES = (
    'a', 'b', 'c', '"a b"', '@', '*', '[0]', '[-1]', '[]', '[*]', '[1:]',
    '[::-1]', '[?a]', '`0`', '`1`', '`-1.5`', '`true`', '`false`', '`null`',
    '`"a"`', '`old syntax`', "'a'", "'b c'", "''", '`[]`', '`{}`',
    '`[0, 1, true, false, "a", null]`',
)
# Arguments that suit a function: a number, a string, a list, some rows, an
# object, an expression reference, or anything at all.
SUITED = {
    'n': ('`0`', '`7`', '`-1.5`'),
    's': ("'abc'", "'c'", "'10'", "'2.5'", "''"),
    'l': ('`[3, 1.5, 2, 3]`', '`["b", "a"]`', '`[]`'),
    'r': ('`[{"a": 2, "b": "x"}, {"a": 1, "b": "y"}, {"a": 2, "b": "z"}]`',),
    'o': ('`{"b": [2], "a": 1}`', '`{"a": null}`'),
    '&': ('&a', '&b', '&[b, a]'),
    '.': LEAVES,
}
ARGUMENTS = {
    'abs': 'n', 'avg': 'l', 'ceil': 'n', 'contains': 'l.', 'ends_with': 'ss',
    'floor': 'n', 'join': 'sl', 'keys': 'o', 'length': 'l', 'map': '&r',
    'max': 'l', 'max_by': 'r&', 'merge': 'oo', 'min': 'l', 'min_by': 'r&',
    'not_null': '..', 'reverse': 'l', 'sort': 'l', 'sort_by': 'r&',
    'starts_with': 'ss', 'sum': 'l', 'to_array': '.', 'to_number': 's',
    'to_string': '.', 'type': '.', 'values': 'o', 'no_such_function': '.',
}
SCALARS = (None, True, False, 0, 1, 2, -1, 1.0, 0.5, 10**20,
           '', 'a', 'b', '1', '1.5', 'é')
SYNTAX = '.[]{}()*|&!<>=,:@`\'"\\-0a $'


def random_expression(rng: Random, depth: int) -> str:
    if depth == 0:
        return rng.choice(LEAVES)

    def part() -> str:
        return random_expression(rng, rng.randrange(depth))

    def key() -> str:
        return rng.choice('abc')

    def call() -> str:
        name, kinds = rng.choice(list(ARGUMENTS.items()))
        if rng.random() < 0.1:
            kinds = rng.choice(['', 'nn', 'l&', '&s'])
        arguments = [
            rng.choice(SUITED[kind]) if rng.random() < 0.6
            else '&' + part() if kind == '&' else part()
            for kind in kinds]
        return f'{name}({", ".join(arguments)})'

    return rng.choice([
        lambda: f'{part()}.{key()}',
        lambda: f'{part()}.{call()}',
        lambda: part() + rng.choice(['[0]', '[-1]', '[1:]', '[::2]']),
        lambda: part() + rng.choice(['[]', '[*]', '.*']) + '.' + key(),
        lambda: f'{part()}[?{part()}]',
        lambda: f'{part()} {rng.choice(["||", "&&", "|"])} {part()}',
        lambda: (f'{part()} {rng.choice(["==", "!=", "<", "<=", ">", ">="])} '
                 f'{part()}'),
        lambda: f'{part()}[?@ == {rng.choice(LEAVES)}]',
        lambda: f'!{part()}',
        lambda: f'({part()})',
        lambda: f'[{part()}, {part()}]',
        lambda: f'{{{key()}: {part()}, "a b": {part()}}}',
        call, call, call,
    ])()


def random_document(rng: Random, depth: int) -> Any:
    if depth == 0 or rng.random() < 0.15:
        return rng.choice(SCALARS)
    children = [random_document(rng, depth - 1)
                for _ in range(rng.randrange(5))]
    if rng.random() < 0.4:
        return children
    return dict(zip(rng.sample(['a', 'b', 'c', 'a b'], 4), children))


def random_case(rng: Random) -> tuple[str, Any]:
    expression = random_expression(rng, 3)
    if rng.random() < 0.15:
        # Break the syntax, to compare the errors.
        position = rng.randrange(len(expression) + 1)
        expression = (expression[:position] + rng.choice(SYNTAX)
                      + expression[position + rng.randrange(2):])
    return expression, random_document(rng, 3)


def original_outcomes(cases: list[tuple[str, Any]]) -> list[list[str]]:
    for command in ORIGINALS:
        try:
            completed = subprocess.run(
                [*command, search_worker.__file__], input=json.dumps(cases),
                capture_output=True, text=True, timeout=120, check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            continue
        reply = json.loads(completed.stdout)
        if reply['source_sha256'] == ORIGINAL_SHA256:
            return reply['outcomes']
    pytest.skip('could not run the original: this test needs jmespath 1.1.0 '
                'installed for this interpreter, or in the local uv cache')


# Bug: any difference in parsing, results, key order, number types or errors
# that the compliance files do not happen to cover.
def test_random_searches_match_the_original() -> None:
    assert search_worker.source_sha256() != ORIGINAL_SHA256
    rng = Random(SEED)
    cases = [random_case(rng) for _ in range(CASES)]
    expected = original_outcomes(cases)
    actual = search_worker.outcomes(cases)
    assert len(expected) == len(actual) == CASES
    different = [
        {'case': case, 'original': theirs, 'here': ours}
        for case, theirs, ours in zip(cases, expected, actual)
        if theirs != ours]
    assert different == []
