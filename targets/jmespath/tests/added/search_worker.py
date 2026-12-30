"""Search with whichever ``jmespath`` this interpreter imports.

``test_matches_original.py`` runs this file on its own to get the original's
answers, and imports it to get ours, so both are recorded the same way.  Read
from stdin: ``[[expression, document], ...]``.  Written to stdout: the SHA-256
of the package's source, and one outcome per case.
"""
from __future__ import annotations

import hashlib
import json
import sys
import warnings
from pathlib import Path
from typing import Any

import jmespath


def source_sha256() -> str:
    digest = hashlib.sha256()
    for path in sorted(Path(jmespath.__file__).parent.glob('*.py')):
        digest.update(path.name.encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest()


def outcome(expression: str, document: Any) -> list[str]:
    """The parse tree and the result, or the error with all its fields.

    The parts are text, because ``1 == 1.0 == True`` and dicts that differ
    only in key order would otherwise compare as equal.
    """
    try:
        compiled = jmespath.compile(expression)
        return [repr(compiled), json.dumps(compiled.search(document))]
    except Exception as error:
        fields = {'args': error.args, **vars(error)}
        return [type(error).__name__, json.dumps(fields, default=_type_name)]


def _type_name(value: object) -> str:
    return type(value).__name__


def outcomes(cases: list[Any]) -> list[list[str]]:
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return [outcome(*case) for case in cases]


if __name__ == '__main__':
    json.dump({'source_sha256': source_sha256(),
               'outcomes': outcomes(json.load(sys.stdin))}, sys.stdout)
