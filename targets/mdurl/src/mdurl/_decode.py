"""Percent-decoding."""

from __future__ import annotations

import re

DECODE_DEFAULT_CHARS = ";/?:@&=+$,#"
DECODE_COMPONENT_CHARS = ""

_ESCAPES = re.compile(r"%[0-9A-Fa-f]{2}(?:%[0-9A-Fa-f]{2})*")
_ESCAPED_BYTE = re.compile(r"[\udc80-\udcff]")

_tables: dict[str, list[str]] = {}


def _get_table(exclude: str) -> list[str]:
    """Return what each ASCII character becomes once it is decoded."""
    if exclude in _tables:
        return _tables[exclude]
    table = [chr(i) for i in range(128)]
    try:
        for ch in exclude:
            table[ord(ch)] = f"%{ord(ch):02X}"
    finally:
        # A character outside ASCII raises IndexError.  As in the original, that happens only
        # once: later calls use the table as it was when the error occurred.
        _tables[exclude] = table
    return table


def decode(string: str, exclude: str = DECODE_DEFAULT_CHARS) -> str:
    """Decode sequences such as ``%20``, except those of the characters in ``exclude``.

    Each byte that is not valid UTF-8 becomes U+FFFD.
    """
    table = _get_table(exclude)

    def decode_run(match: re.Match[str]) -> str:
        data = bytes.fromhex(match.group().replace("%", ""))
        try:
            text = data.decode()
        except UnicodeDecodeError:
            # surrogateescape gives one surrogate for each invalid byte.
            text = _ESCAPED_BYTE.sub("\ufffd", data.decode("utf-8", "surrogateescape"))
        return text.translate(table)

    return _ESCAPES.sub(decode_run, string)
