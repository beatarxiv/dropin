"""Python 2 and 3 helpers, kept for code that imports them from here."""
from __future__ import annotations

from collections.abc import Iterator
from itertools import zip_longest as zip_longest
from types import FunctionType
from typing import TypeVar

_T = TypeVar('_T')

text_type = str
string_type = str


def with_str_method(cls: _T) -> _T:
    # In python3, we don't need to do anything, we return a str type.
    return cls


def with_repr_method(cls: _T) -> _T:
    return cls


def get_methods(cls: type) -> Iterator[tuple[str, FunctionType]]:
    """Yield ``(name, function)`` for every plain function found on ``cls``.

    This gives what ``inspect.getmembers(cls, inspect.isfunction)`` gives,
    without importing ``inspect``.  ``dir()`` and ``getattr()`` follow Python's
    own lookup rules, so inherited methods are found, an override replaces the
    method it overrides, and an override that is not a function hides it.
    """
    for name in dir(cls):
        method = getattr(cls, name, None)
        if isinstance(method, FunctionType):
            yield name, method
