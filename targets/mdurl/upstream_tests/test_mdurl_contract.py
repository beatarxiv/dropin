"""Frozen behavioral ground-truth contract tests for mdurl==0.1.2.

These tests verify the public API and exact behavioral contract of upstream
mdurl 0.1.2 without inspecting private helpers or internal data structures.
"""

from __future__ import annotations

import pytest

import mdurl


def test_public_exports_and_url_shape() -> None:
    expected_exports = {
        "decode",
        "DECODE_DEFAULT_CHARS",
        "DECODE_COMPONENT_CHARS",
        "encode",
        "ENCODE_DEFAULT_CHARS",
        "ENCODE_COMPONENT_CHARS",
        "format",
        "parse",
        "URL",
    }
    assert set(mdurl.__all__) == expected_exports
    assert mdurl.__version__ == "0.1.2"
    assert mdurl.ENCODE_DEFAULT_CHARS == ";/?:@&=+$,-_.!~*'()#"
    assert mdurl.ENCODE_COMPONENT_CHARS == "-_.!~*'()"
    assert mdurl.DECODE_DEFAULT_CHARS == ";/?:@&=+$,#"
    assert mdurl.DECODE_COMPONENT_CHARS == ""
    assert mdurl.URL._fields == (
        "protocol",
        "slashes",
        "auth",
        "port",
        "hostname",
        "hash",
        "search",
        "pathname",
    )


@pytest.mark.parametrize(
    ("raw", "exclude", "keep_escaped", "expected"),
    [
        ("", mdurl.ENCODE_DEFAULT_CHARS, True, ""),
        ("hello world", mdurl.ENCODE_DEFAULT_CHARS, True, "hello%20world"),
        ("%20%2f%aF", mdurl.ENCODE_DEFAULT_CHARS, True, "%20%2f%aF"),
        ("%20%2f%aF", mdurl.ENCODE_DEFAULT_CHARS, False, "%2520%252f%25aF"),
        ("%%20%2g%2%a", mdurl.ENCODE_DEFAULT_CHARS, True, "%25%20%252g%252%25a"),
        ("a%b%", mdurl.ENCODE_DEFAULT_CHARS, True, "a%25b%25"),
        ("https://example.com/a?b=1&c=2#d", mdurl.ENCODE_DEFAULT_CHARS, True, "https://example.com/a?b=1&c=2#d"),
        ("https://example.com/a?b=1&c=2#d", mdurl.ENCODE_COMPONENT_CHARS, True, "https%3A%2F%2Fexample.com%2Fa%3Fb%3D1%26c%3D2%23d"),
        ("café/日本語/😀", mdurl.ENCODE_DEFAULT_CHARS, True, "caf%C3%A9/%E6%97%A5%E6%9C%AC%E8%AA%9E/%F0%9F%98%80"),
        ("\ud800", mdurl.ENCODE_DEFAULT_CHARS, True, "%EF%BF%BD"),
        ("\udfff", mdurl.ENCODE_DEFAULT_CHARS, True, "%EF%BF%BD"),
        ("\ud800a", mdurl.ENCODE_DEFAULT_CHARS, True, "%EF%BF%BDa"),
        ("a\udc00", mdurl.ENCODE_DEFAULT_CHARS, True, "a%EF%BF%BD"),
        ("100% pure", "%", True, "100%%20pure"),
        ("100% pure", "%", False, "100%%20pure"),
        ("a-b_c.d!e~f*g'h(i)j", "", True, "a%2Db%5Fc%2Ed%21e%7Ef%2Ag%27h%28i%29j"),
        ("<>\"`{}|\\^ \t\r\n", mdurl.ENCODE_DEFAULT_CHARS, True, "%3C%3E%22%60%7B%7D%7C%5C%5E%20%09%0D%0A"),
    ],
)
def test_encode_contract(
    raw: str,
    exclude: str,
    keep_escaped: bool,
    expected: str,
) -> None:
    assert mdurl.encode(raw, exclude, keep_escaped=keep_escaped) == expected


def test_encode_errors() -> None:
    with pytest.raises(UnicodeEncodeError):
        mdurl.encode("\ud83d\ude00")
    with pytest.raises(IndexError):
        mdurl.encode("abc", exclude="é")


@pytest.mark.parametrize(
    ("raw", "exclude", "expected"),
    [
        ("", mdurl.DECODE_DEFAULT_CHARS, ""),
        ("plain-ascii/no-percent", mdurl.DECODE_DEFAULT_CHARS, "plain-ascii/no-percent"),
        ("%20%21%7e", mdurl.DECODE_DEFAULT_CHARS, " !~"),
        ("%2f%3b%3f%3a%40%26%3d%2b%24%2c%23", mdurl.DECODE_DEFAULT_CHARS, "%2F%3B%3F%3A%40%26%3D%2B%24%2C%23"),
        ("%2f%3b%3f%3a%40%26%3d%2b%24%2c%23", mdurl.DECODE_COMPONENT_CHARS, "/;?:@&=+$,#"),
        ("%c3%a9%E2%82%AC%f0%9f%98%80", mdurl.DECODE_DEFAULT_CHARS, "é€😀"),
        ("%25%20", mdurl.DECODE_DEFAULT_CHARS + "%", "%25 "),
        ("%2g%ZZ%2%", mdurl.DECODE_DEFAULT_CHARS, "%2g%ZZ%2%"),
        # Invalid UTF-8 sequences must match exact per-byte replacement count of mdurl 0.1.2.
        ("%80", mdurl.DECODE_DEFAULT_CHARS, "\ufffd"),
        ("%ff", mdurl.DECODE_DEFAULT_CHARS, "\ufffd"),
        ("%c0%af", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd"),
        ("%e0%80%af", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd\ufffd"),
        ("%ed%a0%80", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd\ufffd"),
        ("%f4%90%80%80", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd\ufffd\ufffd"),
        ("%e0%a0%20", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd "),
        ("%f0%90%80%20", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd\ufffd "),
        ("%c2", mdurl.DECODE_DEFAULT_CHARS, "\ufffd"),
        ("%e0%a0", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd"),
        ("%f0%90%80", mdurl.DECODE_DEFAULT_CHARS, "\ufffd\ufffd\ufffd"),
    ],
)
def test_decode_contract(raw: str, exclude: str, expected: str) -> None:
    assert mdurl.decode(raw, exclude) == expected


def test_decode_errors() -> None:
    with pytest.raises(IndexError):
        mdurl.decode("abc", exclude="é")


@pytest.mark.parametrize(
    ("raw", "slashes_denote_host", "expected"),
    [
        (
            "http://example.com/a/b?x=1#top",
            False,
            mdurl.URL("http:", True, None, None, "example.com", "#top", "?x=1", "/a/b"),
        ),
        (
            "  https://user:pass@example.org:8443/p?q=1#h \n",
            False,
            mdurl.URL("https:", True, "user:pass", "8443", "example.org", "#h", "?q=1", "/p"),
        ),
        (
            "http://foo?bar",
            False,
            mdurl.URL("http:", True, None, None, "foo", None, "?bar", ""),
        ),
        (
            "http://example.org:foo",
            False,
            mdurl.URL("http:", True, None, None, "example.org", None, None, ":foo"),
        ),
        (
            "http://example.org:/p",
            False,
            mdurl.URL("http:", True, None, None, "example.org", None, None, ":/p"),
        ),
        (
            "http:\\\\example.org\\",
            False,
            mdurl.URL("http:", False, None, None, None, None, None, "\\\\example.org\\"),
        ),
        (
            "/foo/bar?a=1",
            False,
            mdurl.URL(None, False, None, None, None, None, "?a=1", "/foo/bar"),
        ),
        (
            "//example.com/path",
            False,
            mdurl.URL(None, False, None, None, None, None, None, "//example.com/path"),
        ),
        (
            "//example.com/path",
            True,
            mdurl.URL(None, True, None, None, "example.com", None, None, "/path"),
        ),
        (
            "//user@example.com/path",
            False,
            mdurl.URL(None, False, None, None, None, None, None, "//user@example.com/path"),
        ),
        (
            "//user@example.com/path#frag",
            False,
            mdurl.URL(None, True, "user", None, "example.com", "#frag", None, "/path"),
        ),
        (
            "http://a@b@c/",
            False,
            mdurl.URL("http:", True, "a@b", None, "c", None, None, "/"),
        ),
        (
            "http://a@b?@c",
            False,
            mdurl.URL("http:", True, "a", None, "b", None, "?@c", ""),
        ),
        (
            "http://[2001:db8::1]:8080/v6",
            False,
            mdurl.URL("http:", True, None, "8080", "2001:db8::1", None, None, "/v6"),
        ),
        (
            "javascript:alert(1)",
            False,
            mdurl.URL("javascript:", False, None, None, None, None, None, "alert(1)"),
        ),
        (
            "javascript://host/path",
            False,
            mdurl.URL("javascript:", False, None, None, None, None, None, "//host/path"),
        ),
        (
            "JAVASCRIPT://host/path",
            False,
            mdurl.URL("JAVASCRIPT:", True, None, None, "host", None, None, "/path"),
        ),
        (
            "mailto:user@example.com",
            False,
            mdurl.URL("mailto:", False, "user", None, "example.com", None, None, None),
        ),
        (
            "file:///etc/hosts",
            False,
            mdurl.URL("file:", True, None, None, "", None, None, "/etc/hosts"),
        ),
        (
            "http://münchen.de/café",
            False,
            mdurl.URL("http:", True, None, None, "münchen.de", None, None, "/café"),
        ),
        (
            "http://bad!host.com/x",
            False,
            mdurl.URL("http:", True, None, None, "bad", None, None, "!host.com/x"),
        ),
        (
            "http://" + "a." * 140 + "com/x",
            False,
            mdurl.URL("http:", True, None, None, "", None, None, "/x"),
        ),
    ],
)
def test_parse_contract(
    raw: str,
    slashes_denote_host: bool,
    expected: mdurl.URL,
) -> None:
    parsed = mdurl.parse(raw, slashes_denote_host=slashes_denote_host)
    assert parsed == expected
    assert isinstance(parsed, mdurl.URL)
    # Passing an already-parsed URL returns it unchanged.
    assert mdurl.parse(parsed) is parsed


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            mdurl.URL("https:", True, "user:pw", "8443", "example.com", "#sec", "?a=1", "/p"),
            "https://user:pw@example.com:8443/p?a=1#sec",
        ),
        (
            mdurl.URL("http:", True, None, "8080", "2001:db8::1", None, None, "/v6"),
            "http://[2001:db8::1]:8080/v6",
        ),
        (
            mdurl.URL("mailto:", False, "alice", None, "example.org", None, None, None),
            "mailto:alice@example.org",
        ),
        (
            mdurl.URL(None, False, None, None, None, "#only", None, None),
            "#only",
        ),
        (
            mdurl.URL(None, False, None, None, None, None, None, None),
            "",
        ),
    ],
)
def test_format_contract(url: mdurl.URL, expected: str) -> None:
    assert mdurl.format(url) == expected
