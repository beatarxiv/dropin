"""JMESPath, a query language for JSON.

A drop-in for jmespath 1.1.0, with the same API and the same results.
"""
from __future__ import annotations

from typing import Any

# After a plain ``import jmespath``, callers use the submodules as attributes,
# for example ``jmespath.functions`` and ``jmespath.exceptions``.
from . import ast, compat, exceptions, functions, lexer, parser, visitor
from .visitor import Options

__all__ = [
    'Options', 'ast', 'compat', 'compile', 'exceptions', 'functions',
    'lexer', 'parser', 'search', 'visitor',
]
__version__ = '1.1.0'


def compile(expression: str) -> parser.ParsedResult:
    """Parse ``expression`` once, to search many documents with it."""
    return parser.Parser().parse(expression)


def search(expression: str, data: Any, options: Options | None = None) -> Any:
    """Return what ``expression`` selects from ``data``."""
    return parser.Parser().parse(expression).search(data, options=options)
