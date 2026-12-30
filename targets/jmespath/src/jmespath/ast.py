"""Constructors for the nodes of a parsed expression."""
from __future__ import annotations

from typing import Any, TypedDict


class _NodeBase(TypedDict):
    type: str
    children: list[Any]


class Node(_NodeBase, total=False):
    """A node of a parsed expression, as found in ``ParsedResult.parsed``.

    Nodes are plain dicts.  ``children`` holds nodes, except in a ``slice``
    node, where it holds the start, the end and the step.  ``value`` is only
    set on the node types that need one.
    """
    value: Any


def comparator(name: str, first: Node, second: Node) -> Node:
    return {'type': 'comparator', 'children': [first, second], 'value': name}


def current_node() -> Node:
    return {'type': 'current', 'children': []}


def expref(expression: Node) -> Node:
    return {'type': 'expref', 'children': [expression]}


def function_expression(name: str, args: list[Node]) -> Node:
    return {'type': 'function_expression', 'children': args, 'value': name}


def field(name: str) -> Node:
    return {"type": "field", "children": [], "value": name}


def filter_projection(left: Node, right: Node, comparator: Node) -> Node:
    return {'type': 'filter_projection', 'children': [left, right, comparator]}


def flatten(node: Node) -> Node:
    return {'type': 'flatten', 'children': [node]}


def identity() -> Node:
    return {"type": "identity", 'children': []}


def index(index: int) -> Node:
    return {"type": "index", "value": index, "children": []}


def index_expression(children: list[Node]) -> Node:
    return {"type": "index_expression", 'children': children}


def key_val_pair(key_name: str, node: Node) -> Node:
    return {"type": "key_val_pair", 'children': [node], "value": key_name}


def literal(literal_value: Any) -> Node:
    return {'type': 'literal', 'value': literal_value, 'children': []}


def multi_select_dict(nodes: list[Node]) -> Node:
    return {"type": "multi_select_dict", "children": nodes}


def multi_select_list(nodes: list[Node]) -> Node:
    return {"type": "multi_select_list", "children": nodes}


def or_expression(left: Node, right: Node) -> Node:
    return {"type": "or_expression", "children": [left, right]}


def and_expression(left: Node, right: Node) -> Node:
    return {"type": "and_expression", "children": [left, right]}


def not_expression(expr: Node) -> Node:
    return {"type": "not_expression", "children": [expr]}


def pipe(left: Node, right: Node) -> Node:
    return {'type': 'pipe', 'children': [left, right]}


def projection(left: Node, right: Node) -> Node:
    return {'type': 'projection', 'children': [left, right]}


def subexpression(children: list[Node]) -> Node:
    return {"type": "subexpression", 'children': children}


def slice(start: int | None, end: int | None, step: int | None) -> Node:
    return {"type": "slice", "children": [start, end, step]}


def value_projection(left: Node, right: Node) -> Node:
    return {'type': 'value_projection', 'children': [left, right]}
