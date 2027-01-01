"""Percent-encoding."""

from __future__ import annotations

import re
from string import ascii_letters, digits
from typing import NamedTuple

ENCODE_DEFAULT_CHARS = ";/?:@&=+$,-_.!~*'()#"
ENCODE_COMPONENT_CHARS = "-_.!~*'()"

_STRAY_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_NON_ASCII = re.compile(r"[^\x00-\x7f]+")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_SURROGATE_PAIR = re.compile(r"[\ud800-\udbff][\udc00-\udfff]")


class _Table(NamedTuple):
    percent: str  # what becomes of a "%" that is not kept as part of an escape
    ascii: list[str]  # what becomes of the other ASCII characters; "%" stays "%"


_tables: dict[str, _Table] = {}


def _get_table(exclude: str) -> _Table:
    if exclude in _tables:
        return _tables[exclude]
    chars = [
        chr(i) if chr(i) in ascii_letters + digits else f"%{i:02X}" for i in range(128)
    ]
    try:
        for ch in exclude:
            chars[ord(ch)] = ch
    finally:
        # A character outside ASCII raises IndexError.  As in the original, that happens only
        # once: later calls use the table as it was when the error occurred.
        percent, chars[ord("%")] = chars[ord("%")], "%"
        _tables[exclude] = _Table(percent, chars)
    return _tables[exclude]


def _escape_non_ascii(match: re.Match[str]) -> str:
    text = match.group()
    try:
        data = text.encode()
    except UnicodeEncodeError:
        pair = _SURROGATE_PAIR.search(text)
        if pair:
            pair.group().encode()  # raises UnicodeEncodeError, as in the original
        data = _SURROGATE.sub("\ufffd", text).encode()
    return "%" + data.hex("%").upper()


def encode(
    string: str, exclude: str = ENCODE_DEFAULT_CHARS, *, keep_escaped: bool = True
) -> str:
    """Percent-encode everything except ASCII letters, digits and the characters in ``exclude``.

    Sequences such as ``%20`` are left alone, unless ``keep_escaped`` is false.
    """
    percent, ascii_table = _get_table(exclude)
    if keep_escaped:
        string = _STRAY_PERCENT.sub(percent, string)
    else:
        string = str.replace(string, "%", percent)
    if not string.isascii():
        string = _NON_ASCII.sub(_escape_non_ascii, string)
    return string.translate(ascii_table)
