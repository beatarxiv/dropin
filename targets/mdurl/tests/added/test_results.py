"""What upstream's tests leave out.  The expected results are those of mdurl 0.1.2."""

from __future__ import annotations

import sys
import threading
import tracemalloc
from string import punctuation

import mdurl
import pytest
from mdurl import URL

COMPONENT = mdurl.DECODE_COMPONENT_CHARS


# Bug: bytes that are not UTF-8 turn into "/" or a surrogate, or into too few U+FFFD.
# Upstream lists such cases in tests/decode.js, which it has not ported to Python yet.
@pytest.mark.parametrize(
    ("string", "exclude", "expected"),
    [
        ("x%20xx%20%2520", mdurl.DECODE_DEFAULT_CHARS, "x xx %20"),
        ("%2g%z1%%", mdurl.DECODE_DEFAULT_CHARS, "%2g%z1%%"),
        ("%20%25%20", "%", " %25 "),
        ("%2f%3F%c3%a9%23", mdurl.DECODE_DEFAULT_CHARS, "%2F%3Fé%23"),
        ("%f4%8f%bf%bf", COMPONENT, "\U0010ffff"),
        ("%c0%af", COMPONENT, "\ufffd" * 2),  # "/" in too many bytes
        ("%ed%a0%80", COMPONENT, "\ufffd" * 3),  # a surrogate
        ("%f4%90%80%80", COMPONENT, "\ufffd" * 4),  # above U+10FFFF
        ("%f0%9f%98a%e2%82%2F", COMPONENT, "\ufffd" * 3 + "a" + "\ufffd" * 2 + "/"),  # cut short
    ],
)
def test_decode(string: str, exclude: str, expected: str) -> None:
    assert mdurl.decode(string, exclude) == expected


# Bug: a character that has a meaning in HTML is let through, or one that a URL needs is not.
@pytest.mark.parametrize(
    ("exclude", "expected"),
    [
        (
            mdurl.ENCODE_DEFAULT_CHARS,
            "!%22#$%25&'()*+,-./:;%3C=%3E?@%5B%5C%5D%5E_%60%7B%7C%7D~",
        ),
        (
            mdurl.ENCODE_COMPONENT_CHARS,
            "!%22%23%24%25%26'()*%2B%2C-.%2F%3A%3B%3C%3D%3E%3F%40%5B%5C%5D%5E_%60%7B%7C%7D~",
        ),
    ],
)
def test_encode_punctuation(exclude: str, expected: str) -> None:
    assert mdurl.encode(punctuation, exclude) == expected


# Bug: a surrogate pair is encoded as two bad characters, or as the character it stands for.
def test_encode_surrogate_pair() -> None:
    with pytest.raises(UnicodeEncodeError) as caught:
        mdurl.encode("é\ud800/\ud83d\ude00")
    assert caught.value.object == "\ud83d\ude00"


# Bug: the error is raised on every call, or a later call ignores all of `exclude`.
@pytest.mark.parametrize(
    ("function", "string", "expected"),
    [(mdurl.encode, "/?é", "/%3F%C3%A9"), (mdurl.decode, "%2f%3f", "%2F?")],
)
def test_exclude_outside_ascii_raises_once(function, string: str, expected: str) -> None:
    with pytest.raises(IndexError):
        function(string, "/é?")
    assert function(string, "/é?") == expected


# Bug: a thread uses a table that another thread has not finished.  The original does:
# https://github.com/executablebooks/mdurl/issues/27
def test_first_use_of_exclude_in_several_threads() -> None:
    results: set[str] = set()

    def work(exclude: str, start: threading.Barrier) -> None:
        start.wait()
        results.add(mdurl.decode("%2F%3A%40", exclude))

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-9)
    try:
        for i in range(200):
            exclude = f"{i}{'a' * 300}/:@"  # long, so that the table takes a while to finish
            start = threading.Barrier(4)
            threads = [threading.Thread(target=work, args=(exclude, start)) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert results == {"%2F%3A%40"}


# Bug: a shortcut returns the argument itself, so a caller gets a `Markup` or a list back.
def test_arguments_that_are_not_plain_str() -> None:
    class Text(str):
        pass

    assert type(mdurl.decode(Text("a"))) is type(mdurl.encode(Text("a"))) is str
    for function in (mdurl.encode, mdurl.decode):
        with pytest.raises(TypeError):
            function(None)
    with pytest.raises(TypeError):
        mdurl.decode([])


# Bug: text after the host is taken for the user or the host, or a host that is too long is kept.
@pytest.mark.parametrize(
    ("url", "slashes_denote_host", "expected"),
    [
        ("//a.org/b", True, URL(None, True, None, None, "a.org", None, None, "/b")),
        ("//a.org/b", False, URL(None, False, None, None, None, None, None, "//a.org/b")),
        ("//u@a.org/b#c", False, URL(None, True, "u", None, "a.org", "#c", None, "/b")),
        ("http://a.org/b@c", False, URL("http:", True, None, None, "a.org", None, None, "/b@c")),
        ("http://a.org?b@c", False, URL("http:", True, None, None, "a.org", None, "?b@c", "")),
        ("http://a.org#b@c", False, URL("http:", True, None, None, "a.org", "#b@c", None, "")),
        ("http://a.org:x", False, URL("http:", True, None, None, "a.org", None, None, ":x")),
        ("http://a.org'b:80", False, URL("http:", True, None, None, "a.org", None, None, "'b:80")),
        ("http://a.org::/b", False, URL("http:", True, None, None, "a.org", None, None, ":/b")),
        ("HTTP:a.org", False, URL("HTTP:", False, None, None, "a.org", None, None, "")),
        ("http:a.org", False, URL("http:", False, None, None, None, None, None, "a.org")),
        (
            f"http://é.{'é' * 64}.org/",
            False,
            URL("http:", True, None, None, "é.", None, None, f"{'é' * 64}.org/"),
        ),
        (
            f"http://{'a.' * 127}a/",
            False,
            URL("http:", True, None, None, f"{'a.' * 127}a", None, None, "/"),
        ),
        (
            f"http://{'a.' * 128}/",
            False,
            URL("http:", True, None, None, "", None, None, "/"),
        ),
    ],
)
def test_parse(url: str, slashes_denote_host: bool, expected: URL) -> None:
    parsed = mdurl.parse(url, slashes_denote_host=slashes_denote_host)
    assert parsed == expected
    assert mdurl.parse(parsed) is parsed


# Bug: the parser remembers every protocol it has seen, as the original does.
def test_parse_keeps_nothing() -> None:
    mdurl.parse("warm-up://a")
    tracemalloc.start()
    try:
        for i in range(2000):
            mdurl.parse(f"protocol-{i}://a")
        kept, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert kept < 20_000  # the original keeps more than 300,000 bytes
