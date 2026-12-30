"""Evaluate a parsed expression by walking its tree."""
from __future__ import annotations

import operator
from collections.abc import Callable
from numbers import Number
from typing import Any

from . import functions
from .ast import Node
from .compat import string_type


def _equals(x: Any, y: Any) -> bool:
    if _is_special_number_case(x, y):
        return False
    else:
        return x == y  # type: ignore[no-any-return]


def _is_special_number_case(x: Any, y: Any) -> bool:
    # We need to special case comparing 0 or 1 to
    # True/False.  While normally comparing any
    # integer other than 0/1 to True/False will always
    # return False.  However 0/1 have this:
    # >>> 0 == True
    # False
    # >>> 0 == False
    # True
    # >>> 1 == True
    # True
    # >>> 1 == False
    # False
    #
    # Also need to consider that:
    # >>> 0 in [True, False]
    # True
    if _is_actual_number(x) and x in (0, 1):
        return isinstance(y, bool)
    elif _is_actual_number(y) and y in (0, 1):
        return isinstance(x, bool)
    return False


def _is_comparable(x: Any) -> bool:
    # The spec doesn't officially support string types yet,
    # but enough people are relying on this behavior that
    # it's been added back.  This should eventually become
    # part of the official spec.
    return _is_actual_number(x) or isinstance(x, string_type)


def _is_actual_number(x: Any) -> bool:
    # We need to handle python's quirkiness with booleans,
    # specifically:
    #
    # >>> isinstance(False, int)
    # True
    # >>> isinstance(True, int)
    # True
    if isinstance(x, bool):
        return False
    return isinstance(x, Number)


# What ``json.loads`` returns for an array and for an object.
_CONTAINERS = frozenset({list, dict})


def _copy_json(value: Any) -> Any:
    """Copy a JSON list or dict, along with every list and dict inside it.

    This uses a work list, not recursion, because a literal can be nested
    deeper than Python's recursion limit.
    """
    copied = value.copy()
    pending = [copied]
    while pending:
        container = pending.pop()
        is_dict = type(container) is dict
        # A long literal is usually a flat list, which this skips quickly.
        if _CONTAINERS.isdisjoint(
                map(type, container.values() if is_dict else container)):
            continue
        for key, item in (container.items() if is_dict
                          else enumerate(container)):
            if type(item) in _CONTAINERS:
                container[key] = item.copy()
                pending.append(container[key])
    return copied


class Options(object):
    """Options to control how a JMESPath function is evaluated."""
    def __init__(self, dict_cls: Callable[[], Any] | None = None,
                 custom_functions: functions.Functions | None = None) -> None:
        #: The class to use when creating a dict.  The interpreter
        #  may create dictionaries during the evaluation of a JMESPath
        #  expression.  For example, a multi-select hash will
        #  create a dictionary.  By default we use a dict() type.
        #  You can set this value to change what dict type is used.
        #  The most common reason you would change this is if you
        #  want to set a collections.OrderedDict so that you can
        #  have predictable key ordering.
        self.dict_cls = dict_cls
        self.custom_functions = custom_functions


class _Expression(object):
    def __init__(self, expression: Node,
                 interpreter: TreeInterpreter) -> None:
        self.expression = expression
        self.interpreter = interpreter

    def visit(self, node: Node, *args: Any, **kwargs: Any) -> Any:
        return self.interpreter.visit(node, *args, **kwargs)


class Visitor(object):
    def __init__(self) -> None:
        self._method_cache: dict[str, Any] = {}

    def visit(self, node: Node, *args: Any, **kwargs: Any) -> Any:
        node_type = node['type']
        method: Any = self._method_cache.get(node_type)
        if method is None:
            method = getattr(
                self, 'visit_%s' % node['type'], self.default_visit)
            self._method_cache[node_type] = method
        return method(node, *args, **kwargs)

    def default_visit(self, node: Node, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("default_visit")


class TreeInterpreter(Visitor):
    COMPARATOR_FUNC: dict[str, Callable[[Any, Any], Any]] = {
        'eq': _equals,
        'ne': lambda x, y: not _equals(x, y),
        'lt': operator.lt,
        'gt': operator.gt,
        'lte': operator.le,
        'gte': operator.ge
    }
    _EQUALITY_OPS = ['eq', 'ne']
    MAP_TYPE: Callable[[], Any] = dict

    def __init__(self, options: Options | None = None) -> None:
        super(TreeInterpreter, self).__init__()
        # id of a list or dict literal -> (the literal, this search's copy)
        self._literal_copies: dict[int, tuple[Any, Any]] = {}
        self._dict_cls = self.MAP_TYPE
        if options is None:
            options = Options()
        self._options = options
        if options.dict_cls is not None:
            self._dict_cls = options.dict_cls
        if options.custom_functions is not None:
            self._functions = options.custom_functions
        else:
            self._functions = functions.Functions()

    def default_visit(self, node: Node, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(node['type'])

    def visit_subexpression(self, node: Node, value: Any) -> Any:
        result = value
        for node in node['children']:
            result = self.visit(node, result)
        return result

    def visit_field(self, node: Node, value: Any) -> Any:
        try:
            return value.get(node['value'])
        except AttributeError:
            return None

    def visit_comparator(self, node: Node, value: Any) -> Any:
        # Common case: comparator is == or !=
        comparator_func = self.COMPARATOR_FUNC[node['value']]
        if node['value'] in self._EQUALITY_OPS:
            return comparator_func(
                self.visit(node['children'][0], value),
                self.visit(node['children'][1], value)
            )
        else:
            # Ordering operators are only valid for numbers.
            # Evaluating any other type with a comparison operator
            # will yield a None value.
            left = self.visit(node['children'][0], value)
            right = self.visit(node['children'][1], value)
            if not (_is_comparable(left) and
                    _is_comparable(right)):
                return None
            return comparator_func(left, right)

    def visit_current(self, node: Node, value: Any) -> Any:
        return value

    def visit_expref(self, node: Node, value: Any) -> Any:
        return _Expression(node['children'][0], self)

    def visit_function_expression(self, node: Node, value: Any) -> Any:
        resolved_args = []
        for child in node['children']:
            current = self.visit(child, value)
            resolved_args.append(current)
        return self._functions.call_function(node['value'], resolved_args)

    def visit_filter_projection(self, node: Node, value: Any) -> Any:
        base = self.visit(node['children'][0], value)
        if not isinstance(base, list):
            return None
        comparator_node = node['children'][2]
        collected = []
        for element in base:
            if self._is_true(self.visit(comparator_node, element)):
                current = self.visit(node['children'][1], element)
                if current is not None:
                    collected.append(current)
        return collected

    def visit_flatten(self, node: Node, value: Any) -> Any:
        base = self.visit(node['children'][0], value)
        if not isinstance(base, list):
            # Can't flatten the object if it's not a list.
            return None
        merged_list = []
        for element in base:
            if isinstance(element, list):
                merged_list.extend(element)
            else:
                merged_list.append(element)
        return merged_list

    def visit_identity(self, node: Node, value: Any) -> Any:
        return value

    def visit_index(self, node: Node, value: Any) -> Any:
        # Even though we can index strings, we don't
        # want to support that.
        if not isinstance(value, list):
            return None
        try:
            return value[node['value']]
        except IndexError:
            return None

    def visit_index_expression(self, node: Node, value: Any) -> Any:
        result = value
        for node in node['children']:
            result = self.visit(node, result)
        return result

    def visit_slice(self, node: Node, value: Any) -> Any:
        if not isinstance(value, list):
            return None
        s = slice(*node['children'])
        return value[s]

    def visit_key_val_pair(self, node: Node, value: Any) -> Any:
        return self.visit(node['children'][0], value)

    def visit_literal(self, node: Node, value: Any) -> Any:
        literal = node['value']
        if type(literal) not in _CONTAINERS:
            return literal
        # Parsed expressions are cached and shared.  Handing out the parsed
        # list itself would let a caller who changes a result change what
        # every later search returns, so each search gets a copy of its own.
        key = id(literal)
        if key not in self._literal_copies:
            # Holding on to the literal keeps its id from being reused.
            self._literal_copies[key] = (literal, _copy_json(literal))
        return self._literal_copies[key][1]

    def visit_multi_select_dict(self, node: Node, value: Any) -> Any:
        if value is None:
            return None
        collected = self._dict_cls()
        for child in node['children']:
            collected[child['value']] = self.visit(child, value)
        return collected

    def visit_multi_select_list(self, node: Node, value: Any) -> Any:
        if value is None:
            return None
        collected = []
        for child in node['children']:
            collected.append(self.visit(child, value))
        return collected

    def visit_or_expression(self, node: Node, value: Any) -> Any:
        matched = self.visit(node['children'][0], value)
        if self._is_false(matched):
            matched = self.visit(node['children'][1], value)
        return matched

    def visit_and_expression(self, node: Node, value: Any) -> Any:
        matched = self.visit(node['children'][0], value)
        if self._is_false(matched):
            return matched
        return self.visit(node['children'][1], value)

    def visit_not_expression(self, node: Node, value: Any) -> Any:
        original_result = self.visit(node['children'][0], value)
        if _is_actual_number(original_result) and original_result == 0:
            # Special case for 0, !0 should be false, not true.
            # 0 is not a special cased integer in jmespath.
            return False
        return not original_result

    def visit_pipe(self, node: Node, value: Any) -> Any:
        result = value
        for node in node['children']:
            result = self.visit(node, result)
        return result

    def visit_projection(self, node: Node, value: Any) -> Any:
        base = self.visit(node['children'][0], value)
        if not isinstance(base, list):
            return None
        collected = []
        for element in base:
            current = self.visit(node['children'][1], element)
            if current is not None:
                collected.append(current)
        return collected

    def visit_value_projection(self, node: Node, value: Any) -> Any:
        base = self.visit(node['children'][0], value)
        try:
            base = base.values()
        except AttributeError:
            return None
        collected = []
        for element in base:
            current = self.visit(node['children'][1], element)
            if current is not None:
                collected.append(current)
        return collected

    def _is_false(self, value: Any) -> bool:
        # This looks weird, but we're explicitly using equality checks
        # because the truth/false values are different between
        # python and jmespath.
        return (value == '' or value == [] or value == {} or value is None or
                value is False)

    def _is_true(self, value: Any) -> bool:
        return not self._is_false(value)


class GraphvizVisitor(Visitor):
    def __init__(self) -> None:
        super(GraphvizVisitor, self).__init__()
        self._lines: list[str] = []
        self._count = 1

    def visit(self, node: Node, *args: Any, **kwargs: Any) -> str:
        self._lines.append('digraph AST {')
        current = '%s%s' % (node['type'], self._count)
        self._count += 1
        self._visit(node, current)
        self._lines.append('}')
        return '\n'.join(self._lines)

    def _visit(self, node: Node, current: str) -> None:
        self._lines.append('%s [label="%s(%s)"]' % (
            current, node['type'], node.get('value', '')))
        for child in node.get('children', []):
            child_name = '%s%s' % (child['type'], self._count)
            self._count += 1
            self._lines.append('  %s -> %s' % (current, child_name))
            self._visit(child, child_name)
