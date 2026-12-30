"""Which functions an expression can call, now that ``inspect`` is gone."""
from __future__ import annotations

from typing import Any

import jmespath
import pytest
from jmespath.exceptions import UnknownFunctionError
from jmespath.functions import Functions, signature


class Mixin:
    """Not a ``Functions`` class, so its own methods register nothing."""

    @signature({'types': ['number']})
    def _func_double(self, value: float) -> float:
        return value * 2


class Custom(Mixin, Functions):
    @signature({'types': ['array']})
    def _func_length(self, value: list[Any]) -> str:
        return 'overridden'

    _func_abs = None

    def _func_ceil(self, value: float) -> float:
        """Has no signature, so it hides the built-in without replacing it."""
        return value


CUSTOM = jmespath.Options(custom_functions=Custom())


# Bug: looking only at the class's own methods, or letting a base class win.
@pytest.mark.parametrize('expression, expected', [
    ('sum(@)', 6),
    ('double(@[0])', 2),
    ('length(@)', 'overridden'),
])
def test_inherited_mixed_in_and_overriding_functions_are_called(
        expression: str, expected: object) -> None:
    assert jmespath.search(expression, [1, 2, 3], CUSTOM) == expected


# Bug: walking the base classes one by one, which finds the hidden built-in.
@pytest.mark.parametrize('expression', ['abs(@[0])', 'ceil(@[0])'])
def test_a_subclass_can_hide_a_built_in(expression: str) -> None:
    assert jmespath.search(expression, [1, 2, 3]) == 1
    with pytest.raises(UnknownFunctionError):
        jmespath.search(expression, [1, 2, 3], CUSTOM)


# Bug: working out the accepted types once, when the class is made.  Ansible's
# json_query filter extends this table before each search.
def test_types_added_later_are_accepted(
        monkeypatch: pytest.MonkeyPatch) -> None:
    class TaggedText(str):
        pass

    accepted = jmespath.functions.REVERSE_TYPES_MAP
    monkeypatch.setitem(
        accepted, 'string', (*accepted['string'], 'TaggedText'))
    assert jmespath.search('length(@)', TaggedText('abc')) == 3
