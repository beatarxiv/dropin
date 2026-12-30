"""Leak-free, fast URL parser matching mdurl 0.1.2."""

from __future__ import annotations

import re

from ._url import URL

PROTOCOL_PATTERN = re.compile(r"^([a-z0-9.+-]+:)", flags=re.IGNORECASE)
PORT_PATTERN = re.compile(r":[0-9]*$")
SIMPLE_PATH_PATTERN = re.compile(r"^(//?(?!/)[^?\s]*)(\?[^\s]*)?$")
_USER_AT_HOST_PATTERN = re.compile(r"^//[^@/]+@[^@/]+")
_HOST_ENDING_PATTERN = re.compile(r"[/?#]")
_NON_HOST_PATTERN = re.compile(r"[%/?;#'{}|\\^`<>\" \r\n\t]")
HOSTNAME_MAX_LEN = 255
HOSTNAME_PART_PATTERN = re.compile(r"^[+a-z0-9A-Z_-]{0,63}$")
HOSTNAME_PART_START = re.compile(r"^([+a-z0-9A-Z_-]{0,63})(.*)$")
_VALID_HOSTNAME_PATTERN = re.compile(
    r"^[+a-z0-9A-Z_-]{0,63}(?:\.[+a-z0-9A-Z_-]{0,63})*\Z"
)
_NON_ASCII_PATTERN = re.compile(r"[^\x00-\x7f]")

_HOSTLESS_PROTOCOLS = frozenset({"javascript", "javascript:"})
_SLASHED_PROTOCOLS = frozenset(
    {
        "http",
        "https",
        "ftp",
        "gopher",
        "file",
        "http:",
        "https:",
        "ftp:",
        "gopher:",
        "file:",
    }
)


def url_parse(url: URL | str, *, slashes_denote_host: bool = False) -> URL:
    """Parse a URL string (or pass through an existing URL) into a URL tuple."""
    if isinstance(url, URL):
        return url

    rest = url.strip()

    if not slashes_denote_host and "#" not in url:
        simple_path = SIMPLE_PATH_PATTERN.match(rest)
        if simple_path is not None:
            return URL(
                None,
                False,
                None,
                None,
                None,
                None,
                simple_path.group(2) or None,
                simple_path.group(1),
            )

    protocol: str | None = None
    slashes_flag = False
    auth: str | None = None
    port: str | None = None
    hostname: str | None = None
    hash_val: str | None = None
    search: str | None = None
    pathname: str | None = None

    proto = ""
    lower_proto = ""
    proto_match = PROTOCOL_PATTERN.match(rest)
    if proto_match is not None:
        proto = proto_match.group()
        lower_proto = proto.lower()
        protocol = proto
        rest = rest[len(proto) :]

    is_hostless = proto in _HOSTLESS_PROTOCOLS

    slashes = False
    if slashes_denote_host or proto or _USER_AT_HOST_PATTERN.search(rest) is not None:
        slashes = rest.startswith("//")
        if slashes and not (proto and is_hostless):
            rest = rest[2:]
            slashes_flag = True

    if not is_hostless and (slashes or (proto and proto not in _SLASHED_PROTOCOLS)):
        host_end_match = _HOST_ENDING_PATTERN.search(rest)
        if host_end_match is None:
            at_sign = rest.rfind("@")
        else:
            at_sign = rest.rfind("@", 0, host_end_match.start() + 1)

        if at_sign != -1:
            auth = rest[:at_sign]
            rest = rest[at_sign + 1 :]

        non_host_match = _NON_HOST_PATTERN.search(rest)
        host_end = len(rest) if non_host_match is None else non_host_match.start()
        if host_end > 0 and rest[host_end - 1] == ":":
            host_end -= 1

        host = rest[:host_end]
        rest = rest[host_end:]

        if ":" in host:
            port_match = PORT_PATTERN.search(host)
            if port_match is not None:
                port_str = port_match.group()
                if port_str != ":":
                    port = port_str[1:]
                host = host[: -len(port_str)]

        hostname = host if host else ""
        ipv6_hostname = hostname.startswith("[") and hostname.endswith("]")

        if not ipv6_hostname and _VALID_HOSTNAME_PATTERN.match(hostname) is None:
            hostparts = hostname.split(".")
            for idx, part in enumerate(hostparts):
                if not part:
                    continue
                if HOSTNAME_PART_PATTERN.search(part) is None:
                    newpart = _NON_ASCII_PATTERN.sub("x", part)
                    if HOSTNAME_PART_PATTERN.search(newpart) is None:
                        valid_parts = hostparts[:idx]
                        not_host = hostparts[idx + 1 :]
                        bit = HOSTNAME_PART_START.search(part)
                        if bit is not None:
                            valid_parts.append(bit.group(1))
                            not_host.insert(0, bit.group(2))
                        if not_host:
                            rest = ".".join(not_host) + rest
                        hostname = ".".join(valid_parts)
                        break

        if len(hostname) > HOSTNAME_MAX_LEN:
            hostname = ""

        if ipv6_hostname:
            hostname = hostname[1:-1]

    hash_idx = rest.find("#")
    if hash_idx != -1:
        hash_val = rest[hash_idx:]
        rest = rest[:hash_idx]

    qm_idx = rest.find("?")
    if qm_idx != -1:
        search = rest[qm_idx:]
        rest = rest[:qm_idx]

    if rest:
        pathname = rest
    if lower_proto in _SLASHED_PROTOCOLS and hostname and not pathname:
        pathname = ""

    return URL(protocol, slashes_flag, auth, port, hostname, hash_val, search, pathname)
