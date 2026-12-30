"""Pure-Python, zero-urllib percent-encoding matching mdurl 0.1.2."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import re
from string import ascii_letters, digits

ENCODE_DEFAULT_CHARS = ";/?:@&=+$,-_.!~*'()#"
ENCODE_COMPONENT_CHARS = "-_.!~*'()"

_ASCII_ALNUM = frozenset(ascii_letters + digits)
_HEX_BYTES: tuple[str, ...] = tuple(f"%{i:02X}" for i in range(256))


@lru_cache(maxsize=64)
def _get_encode_spec(
    exclude: str,
) -> tuple[
    dict[int, str],
    bool,
    re.Pattern[str],
    re.Pattern[str],
    Callable[[re.Match[str]], str],
]:
    safe = set(_ASCII_ALNUM)
    for ch in exclude:
        code = ord(ch)
        if code >= 128:
            raise IndexError("list assignment index out of range")
        safe.add(ch)

    ascii_trans: dict[int, str] = {
        i: _HEX_BYTES[i] for i in range(128) if chr(i) not in safe
    }
    percent_is_safe = "%" in safe

    escaped_safe = "".join(re.escape(ch) for ch in sorted(safe))
    unsafe_all_re = re.compile(f"[^{escaped_safe}]+")

    if percent_is_safe:
        unsafe_keep_escaped_re = unsafe_all_re
    else:
        escaped_safe_pct = "".join(re.escape(ch) for ch in sorted(safe | {"%"}))
        unsafe_keep_escaped_re = re.compile(
            f"%(?![0-9a-fA-F]{{2}})|[^{escaped_safe_pct}]+"
        )

    def _replace_ascii_keep_escaped(match: re.Match[str]) -> str:
        text = match.group()
        return "%25" if text == "%" else text.translate(ascii_trans)

    return (
        ascii_trans,
        percent_is_safe,
        unsafe_all_re,
        unsafe_keep_escaped_re,
        _replace_ascii_keep_escaped,
    )


def _encode_span_utf8(span: str) -> str:
    try:
        raw = span.encode("utf-8")
    except UnicodeEncodeError:
        out: list[str] = []
        i = 0
        n = len(span)
        while i < n:
            ch = span[i]
            code = ord(ch)
            if 0xD800 <= code <= 0xDFFF:
                if 0xD800 <= code <= 0xDBFF and i + 1 < n:
                    next_code = ord(span[i + 1])
                    if 0xDC00 <= next_code <= 0xDFFF:
                        (ch + span[i + 1]).encode("utf-8")
                out.append("%EF%BF%BD")
            else:
                for b in ch.encode("utf-8"):
                    out.append(_HEX_BYTES[b])
            i += 1
        return "".join(out)
    return "".join(_HEX_BYTES[b] for b in raw)


def _replace_utf8_match(match: re.Match[str]) -> str:
    return _encode_span_utf8(match.group())


def encode(
    string: str, exclude: str = ENCODE_DEFAULT_CHARS, *, keep_escaped: bool = True
) -> str:
    """Percent-encode unsafe characters while preserving valid escape sequences."""
    (
        ascii_trans,
        percent_is_safe,
        unsafe_all_re,
        unsafe_keep_escaped_re,
        replace_ascii_keep_escaped,
    ) = _get_encode_spec(exclude)
    if not string:
        return ""

    if string.isascii():
        if not keep_escaped or percent_is_safe or "%" not in string:
            return string.translate(ascii_trans)
        return unsafe_keep_escaped_re.sub(replace_ascii_keep_escaped, string)

    pattern = (
        unsafe_all_re
        if (not keep_escaped or percent_is_safe)
        else unsafe_keep_escaped_re
    )
    return pattern.sub(_replace_utf8_match, string)
