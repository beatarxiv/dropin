"""Expressions nested nearly as deep as the original can take."""
from __future__ import annotations

import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import jmespath
import pytest


# Bug: one more stack frame per level, from a wrapper around a parser or
# visitor method or from copying a literal with a recursive function.  Then
# expressions that work with the original raise RecursionError here.
@pytest.mark.parametrize('frames_per_level, build, step_in', [
    pytest.param(2, lambda n: '(' * n + '@' + ')' * n, None, id='parentheses'),
    pytest.param(4, lambda n: '{a:' * n + '@' + '}' * n,
                 lambda value: value['a'], id='multi-select hash'),
    pytest.param(1, lambda n: '`' + '[' * n + '"leaf"' + ']' * n + '`',
                 lambda value: value[0], id='literal'),
])
def test_deep_expressions_still_work(
        frames_per_level: int, build: Callable[[int], str],
        step_in: Callable[[Any], Any] | None) -> None:
    depth = (sys.getrecursionlimit() - 40) // frames_per_level
    # A new thread starts with an empty stack, however pytest was started.
    with ThreadPoolExecutor(max_workers=1) as pool:
        value = pool.submit(jmespath.search, build(depth), 'leaf').result()
    for _ in range(depth if step_in else 0):
        value = step_in(value)
    assert value == 'leaf'
