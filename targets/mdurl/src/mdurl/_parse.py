# Copyright Joyent, Inc. and other Node contributors.
#
# Permission is hereby granted, free of charge, to any person obtaining a
# copy of this software and associated documentation files (the
# "Software"), to deal in the Software without restriction, including
# without limitation the rights to use, copy, modify, merge, publish,
# distribute, sublicense, and/or sell copies of the Software, and to permit
# persons to whom the Software is furnished to do so, subject to the
# following conditions:
#
# The above copyright notice and this permission notice shall be included
# in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
# OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
# NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
# DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
# OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
# USE OR OTHER DEALINGS IN THE SOFTWARE.


# Changes from joyent/node:
#
# 1. No leading slash in paths,
#    e.g. in `url.parse('http://foo?bar')` pathname is ``, not `/`
#
# 2. Backslashes are not replaced with slashes,
#    so `http:\\example.org\` is treated like a relative path
#
# 3. Trailing colon is treated like a part of the path,
#    i.e. in `http://example.org:foo` pathname is `:foo`
#
# 4. Nothing is URL-encoded in the resulting object,
#    (in joyent/node some chars in auth and paths are encoded)
#
# 5. `url.parse()` does not have `parseQueryString` argument
#
# 6. Removed extraneous result properties: `host`, `path`, `query`, etc.,
#    which can be constructed using other parts of the url.

"""URL parsing."""

from __future__ import annotations

import re

from ._url import URL

_PROTOCOL = re.compile(r"^[a-z0-9.+-]+:", flags=re.IGNORECASE)
_PORT = re.compile(r":[0-9]*$")

# A path, with or without a query, needs no further work.
_SIMPLE_PATH = re.compile(r"^(//?(?!/)[^?\s]*)(\?[^\s]*)?$")

_USER_AT_HOST = re.compile(r"^//[^@/]+@[^@/]+")
_HOST_ENDING_CHAR = re.compile(r"[/?#]")
_NON_HOST_CHAR = re.compile(r"[%/?;#'{}|\\^`<>\" \r\n\t]")

_HOSTNAME_MAX_LEN = 255
_HOSTNAME = re.compile(r"^[+a-z0-9A-Z_-]{0,63}(?:\.[+a-z0-9A-Z_-]{0,63})*$")
_HOSTNAME_PART = re.compile(r"^[+a-z0-9A-Z_-]{0,63}$")
_HOSTNAME_PART_START = re.compile(r"^[+a-z0-9A-Z_-]{0,63}")
_NON_ASCII_CHAR = re.compile(r"[^\x00-\x7f]")

# Protocols that never have a host.
_HOSTLESS = frozenset({"javascript:"})
# Protocols that always have "//" before the host.
_SLASHED = frozenset({"http:", "https:", "ftp:", "gopher:", "file:"})


def url_parse(url: URL | str, *, slashes_denote_host: bool = False) -> URL:
    """Split a URL into its parts.  Nothing is decoded, and no URL is rejected.

    ``//host/path`` is read as a path, unless ``slashes_denote_host`` is true.
    """
    if isinstance(url, URL):
        return url

    rest = url.strip()

    if not slashes_denote_host and "#" not in url:
        simple_path = _SIMPLE_PATH.match(rest)
        if simple_path:
            pathname, search = simple_path.groups()
            return URL(None, False, None, None, None, None, search, pathname)

    protocol = auth = port = hostname = hash_ = search = None

    protocol_match = _PROTOCOL.match(rest)
    if protocol_match:
        protocol = protocol_match.group()
        rest = rest[len(protocol) :]

    # user@server is always read as a host.
    slashes = False
    if slashes_denote_host or protocol or _USER_AT_HOST.search(rest):
        slashes = rest.startswith("//") and protocol not in _HOSTLESS
        if slashes:
            rest = rest[2:]

    # "HTTP:example.com" has a host and "http:example.com" does not, because the case of the
    # protocol counts here.  It does not count at the end of this function.
    if slashes or (protocol and protocol not in _HOSTLESS and protocol not in _SLASHED):
        # Before the last "@" any character may occur, except the ones that end a host:
        # http://a@b@c/ has the user a@b and the host c,
        # http://a@b?@c has the user a and the host b.
        ending = _HOST_ENDING_CHAR.search(rest)
        at_sign = rest.rfind("@", 0, ending.start() if ending else len(rest))
        if at_sign != -1:
            auth = rest[:at_sign]
            rest = rest[at_sign + 1 :]

        non_host = _NON_HOST_CHAR.search(rest)
        host_end = non_host.start() if non_host else len(rest)
        if host_end > 0 and rest[host_end - 1] == ":":
            host_end -= 1
        hostname = rest[:host_end]
        rest = rest[host_end:]

        port_match = _PORT.search(hostname)
        if port_match:
            port = port_match.group()[1:] or None
            hostname = hostname[: port_match.start()]

        is_ipv6 = hostname.startswith("[") and hostname.endswith("]")
        if not is_ipv6 and not _HOSTNAME.search(hostname):
            # Cut the host off at the first character that cannot be in one, or that makes a
            # part too long.  A part may have characters outside ASCII if it is short enough.
            parts = hostname.split(".")
            for i, part in enumerate(parts):
                if not _HOSTNAME_PART.search(_NON_ASCII_CHAR.sub("x", part)):
                    start = _HOSTNAME_PART_START.match(part)
                    kept = start.group() if start else ""
                    hostname = ".".join([*parts[:i], kept])
                    rest = ".".join([part[len(kept) :], *parts[i + 1 :]]) + rest
                    break

        if len(hostname) > _HOSTNAME_MAX_LEN:
            hostname = ""
        if is_ipv6:
            hostname = hostname[1:-1]

    hash_start = rest.find("#")
    if hash_start != -1:
        hash_ = rest[hash_start:]
        rest = rest[:hash_start]
    search_start = rest.find("?")
    if search_start != -1:
        search = rest[search_start:]
        rest = rest[:search_start]
    pathname = rest or None
    if pathname is None and hostname and protocol and protocol.lower() in _SLASHED:
        pathname = ""

    return URL(protocol, slashes, auth, port, hostname, hash_, search, pathname)
