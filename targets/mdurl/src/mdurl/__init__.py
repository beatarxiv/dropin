"""Percent-encoding, percent-decoding, parsing and formatting of URLs, as in mdurl 0.1.2."""

from __future__ import annotations

__all__ = (
    "decode",
    "DECODE_DEFAULT_CHARS",
    "DECODE_COMPONENT_CHARS",
    "encode",
    "ENCODE_DEFAULT_CHARS",
    "ENCODE_COMPONENT_CHARS",
    "format",
    "parse",
    "URL",
)
__version__ = "0.1.2"

from ._decode import DECODE_COMPONENT_CHARS, DECODE_DEFAULT_CHARS, decode
from ._encode import ENCODE_COMPONENT_CHARS, ENCODE_DEFAULT_CHARS, encode
from ._format import format
from ._parse import url_parse as parse
from ._url import URL
