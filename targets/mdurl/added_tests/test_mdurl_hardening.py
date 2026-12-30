"""Added public-contract hardening, edge-case, and security regression tests for mdurl.

Every test here asserts public behavioral invariants that hold on both upstream
mdurl==0.1.2 and a conforming drop-in replacement, while catching real encoding,
decoding, URL-authority, and Unicode defects.
"""

from __future__ import annotations

import pytest

import mdurl


@pytest.mark.parametrize(
    "sample",
    [
        "https://example.com/path/with spaces/and?q=1&b=café#frag",
        "https://example.com/100%20percent%20and%25literal",
        "https://example.com/emoji/🚀/日本語/кириллица",
        "mailto:alice+tag@example.org?subject=hello world",
        "http://[2001:db8::1]:8080/a/b?k=v#h",
    ],
)
def test_encode_is_idempotent_with_keep_escaped(sample: str) -> None:
    once = mdurl.encode(sample)
    twice = mdurl.encode(once)
    assert once == twice


@pytest.mark.parametrize(
    "sample",
    [
        "hello world!",
        "café naïve résumé",
        "日本語/한국어/العربية",
        "🚀🧪🔐",
        "a/b?c=1&d=2#e;f:g@h+i$j,k",
        "100% raw %20 %zz %",
    ],
)
def test_component_encode_decode_roundtrip(sample: str) -> None:
    encoded = mdurl.encode(sample, mdurl.ENCODE_COMPONENT_CHARS, keep_escaped=False)
    assert mdurl.decode(encoded, mdurl.DECODE_COMPONENT_CHARS) == sample


def test_encode_escapes_xss_and_control_delimiters() -> None:
    payload = "<script>alert('xss')</script>\r\n\t\"`\\^{}|"
    encoded = mdurl.encode(payload)
    for forbidden in ("<", ">", '"', "`", "{", "}", "|", "\\", "^", "\r", "\n", "\t"):
        assert forbidden not in encoded


def test_decode_rejects_overlong_utf8_and_surrogate_byte_injection() -> None:
    # Overlong '/' (%c0%af, %e0%80%af) and UTF-8-encoded surrogate (%ed%a0%80)
    # must never decode to ASCII '/' or lone surrogates.
    for payload in ("%c0%af", "%e0%80%af", "%f0%80%80%af", "%ed%a0%80", "%ed%bf%bf"):
        decoded = mdurl.decode(payload, mdurl.DECODE_COMPONENT_CHARS)
        assert "/" not in decoded
        assert all(not (0xD800 <= ord(ch) <= 0xDFFF) for ch in decoded)
        assert "\ufffd" in decoded


def test_parse_authority_confusion_and_ipv6_roundtrip() -> None:
    # Authority boundary must stop before '/', '?', '#' even if '@' appears later.
    u1 = mdurl.parse("https://good.example/redirect@evil.example")
    assert u1.hostname == "good.example"
    assert u1.auth is None
    assert u1.pathname == "/redirect@evil.example"

    u2 = mdurl.parse("https://good.example?next=@evil.example")
    assert u2.hostname == "good.example"
    assert u2.auth is None
    assert u2.search == "?next=@evil.example"

    u3 = mdurl.parse("https://good.example#@evil.example")
    assert u3.hostname == "good.example"
    assert u3.auth is None
    assert u3.hash == "#@evil.example"

    # IPv6 literal round-trips cleanly through parse -> format -> parse.
    raw_v6 = "https://user@[2001:db8:85a3::8a2e:370:7334]:8443/api?x=1#s"
    parsed = mdurl.parse(raw_v6)
    assert parsed.hostname == "2001:db8:85a3::8a2e:370:7334"
    assert mdurl.format(parsed) == raw_v6
    assert mdurl.parse(mdurl.format(parsed)) == parsed


def test_parse_format_large_input_stability() -> None:
    long_path = "/" + "/".join(f"seg{i}%20é" for i in range(400))
    raw = f"https://example.com:443{long_path}?q={'a' * 1000}#end"
    parsed = mdurl.parse(raw)
    assert parsed.hostname == "example.com"
    assert parsed.port == "443"
    assert parsed.pathname == long_path
    assert mdurl.format(parsed) == raw
    encoded = mdurl.encode(raw)
    assert "%C3%A9" in encoded
    assert " " not in encoded


def test_custom_exclude_tables_do_not_bleed_between_calls() -> None:
    assert mdurl.encode("a/b", exclude="") == "a%2Fb"
    assert mdurl.encode("a/b", exclude="/") == "a/b"
    assert mdurl.encode("a/b", exclude="") == "a%2Fb"

    assert mdurl.decode("%2f", exclude="/") == "%2F"
    assert mdurl.decode("%2f", exclude="") == "/"
    assert mdurl.decode("%2f", exclude="/") == "%2F"
