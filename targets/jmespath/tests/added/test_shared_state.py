"""What one search may leave behind for the next, and what it may not."""
from __future__ import annotations

import gc
import platform
import weakref
from collections import OrderedDict

import jmespath
import pytest
from jmespath.functions import Functions, signature


class Custom(Functions):
    @signature({'types': []})
    def _func_type(self, value: object) -> str:
        return 'custom'


# Bug: returning a list that belongs to the cached expression, so that a caller
# who changes a result changes every later one.  The original does this
# (https://github.com/jmespath/jmespath.py/issues/318), so this test also
# fails if the original is imported by mistake.
def test_changing_a_result_does_not_change_later_searches() -> None:
    expression = 'settings || `{"tags": []}`'
    jmespath.search(expression, {})['tags'].append('mine')
    assert jmespath.search(expression, {}) == {'tags': []}


# Bug: fixing the one above by copying results.  botocore joins pages by
# extending a list that a search returned.
def test_results_are_the_callers_own_objects() -> None:
    page = {'Contents': [1]}
    jmespath.search('Contents || `[]`', page).append(2)
    assert page == {'Contents': [1, 2]}


# Bug: keeping the options on the cached expression.
def test_options_last_for_one_search() -> None:
    expression = '{kind: type(@)}'
    options = jmespath.Options(
        dict_cls=OrderedDict, custom_functions=Custom())
    custom = jmespath.search(expression, 'text', options)
    plain = jmespath.search(expression, 'text')
    assert (type(custom), custom['kind']) == (OrderedDict, 'custom')
    assert (type(plain), plain['kind']) == (dict, 'string')


# Bug: an interpreter that refers to itself, so that each search leaves garbage
# until the collector runs.  The original does this
# (https://github.com/jmespath/jmespath.py/issues/291).
@pytest.mark.skipif(platform.python_implementation() != 'CPython',
                    reason='needs reference counting')
def test_a_search_releases_what_it_was_given() -> None:
    functions = Custom()
    released = weakref.ref(functions)
    gc.disable()
    try:
        jmespath.search('type(@)', 1, jmespath.Options(
            custom_functions=functions))
        del functions
        assert released() is None
    finally:
        gc.enable()
