"""The result of parsing a URL."""

from __future__ import annotations

from typing import NamedTuple


class URL(NamedTuple):
    """The parts of a URL, each as it was written.  A part that is missing is ``None``."""

    protocol: str | None  # with the colon, such as "http:"
    slashes: bool  # whether "//" comes before the host
    auth: str | None
    port: str | None
    hostname: str | None  # an IPv6 address has no brackets here
    hash: str | None  # noqa: A003  # with the "#"
    search: str | None  # with the "?"
    pathname: str | None
