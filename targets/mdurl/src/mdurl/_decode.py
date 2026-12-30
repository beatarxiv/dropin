"""Percent-decoding with bounded cache and fast valid-UTF-8 path matching mdurl 0.1.2."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import re

DECODE_DEFAULT_CHARS = ";/?:@&=+$,#"
DECODE_COMPONENT_CHARS = ""

_PERCENT_RUN_RE = re.compile(r"(?:%[0-9a-fA-F]{2})+")


@lru_cache(maxsize=64)
def _get_decode_spec(
    exclude: str,
) -> tuple[tuple[str, ...], dict[int, str], Callable[[re.Match[str]], str]]:
    cache_list = [chr(i) for i in range(128)]
    exclude_trans: dict[int, str] = {}
    for ch in exclude:
        code = ord(ch)
        if code >= 128:
            raise IndexError("list assignment index out of range")
        pct = f"%{code:02X}"
        cache_list[code] = pct
        exclude_trans[code] = pct
    cache = tuple(cache_list)

    def _replace(match: re.Match[str]) -> str:
        seq = match.group()
        if len(seq) == 3:
            b = int(seq[1:], 16)
            return cache[b] if b < 0x80 else "\ufffd"
        raw = bytes.fromhex(seq.replace("%", ""))
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError:
            return _decode_bytes_fallback(raw, cache)
        return decoded.translate(exclude_trans) if exclude_trans else decoded

    return (cache, exclude_trans, _replace)


def _decode_bytes_fallback(raw: bytes, cache: tuple[str, ...]) -> str:
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        b1 = raw[i]
        if b1 < 0x80:
            out.append(cache[b1])
            i += 1
            continue

        if (b1 & 0xE0) == 0xC0 and i + 1 < n:
            b2 = raw[i + 1]
            if (b2 & 0xC0) == 0x80:
                try:
                    out.append(raw[i : i + 2].decode("utf-8"))
                except UnicodeDecodeError:
                    out.append("\ufffd\ufffd")
                i += 2
                continue

        if (b1 & 0xF0) == 0xE0 and i + 2 < n:
            b2 = raw[i + 1]
            b3 = raw[i + 2]
            if (b2 & 0xC0) == 0x80 and (b3 & 0xC0) == 0x80:
                try:
                    out.append(raw[i : i + 3].decode("utf-8"))
                except UnicodeDecodeError:
                    out.append("\ufffd\ufffd\ufffd")
                i += 3
                continue

        if (b1 & 0xF8) == 0xF0 and i + 3 < n:
            b2 = raw[i + 1]
            b3 = raw[i + 2]
            b4 = raw[i + 3]
            if (b2 & 0xC0) == 0x80 and (b3 & 0xC0) == 0x80 and (b4 & 0xC0) == 0x80:
                try:
                    out.append(raw[i : i + 4].decode("utf-8"))
                except UnicodeDecodeError:
                    out.append("\ufffd\ufffd\ufffd\ufffd")
                i += 4
                continue

        out.append("\ufffd")
        i += 1

    return "".join(out)


def decode(string: str, exclude: str = DECODE_DEFAULT_CHARS) -> str:
    """Decode percent-encoded UTF-8 sequences while keeping excluded ASCII characters encoded."""
    _cache, _exclude_trans, replace_fn = _get_decode_spec(exclude)
    if "%" not in string:
        return string
    return _PERCENT_RUN_RE.sub(replace_fn, string)
