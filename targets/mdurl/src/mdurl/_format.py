"""URL serialization matching mdurl 0.1.2."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._url import URL


def format(url: URL) -> str:  # noqa: A001
    """Format a parsed URL tuple back into its string representation."""
    parts: list[str] = []
    if url.protocol:
        parts.append(url.protocol)
    if url.slashes:
        parts.append("//")
    if url.auth:
        parts.append(url.auth)
        parts.append("@")
    if url.hostname:
        if ":" in url.hostname:
            parts.append("[")
            parts.append(url.hostname)
            parts.append("]")
        else:
            parts.append(url.hostname)
    if url.port:
        parts.append(":")
        parts.append(url.port)
    if url.pathname:
        parts.append(url.pathname)
    if url.search:
        parts.append(url.search)
    if url.hash:
        parts.append(url.hash)
    return "".join(parts)
