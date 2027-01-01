"""Make the same random calls to the original mdurl 0.1.2, and compare what comes back."""

from __future__ import annotations

import hashlib
import importlib
import sys
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from random import Random
from types import ModuleType

import mdurl as ours
import pytest

CASES = 10_000

# Of the source files at tag 0.1.2, which are the ones on PyPI too.  It makes sure that this copy
# is not compared with itself.
ORIGINAL_SHA256 = "882dbc37bb3c736326e8d7e96748d0bcd071d64c2cf545fc7a56c13b558be276"

PIECES = [
    *"abZ09:/?#@[].;%-_+~!$&'()*,={}|\\^`<>\" \t\n\x00\x7f\x80é日\u2028\ufffd😀\ud800\udc00",
    *("http://", "HTTP:", "https:", "file:///", "ftp:", "gopher:", "javascript:", "x-y:", "//"),
    *("www.", "a.org", "[::1]", ":80", "user:pw@", "a" * 63, "é" * 64, "a." * 100),
    *("%20", "%2f", "%25", "%zz", "%4", "%C3%A9", "%f0%9f%98%80", "%e2%82", "%c0%af", "%ed%a0%80"),
]
EXCLUDES = [
    ours.ENCODE_DEFAULT_CHARS,
    ours.ENCODE_COMPONENT_CHARS,
    ours.DECODE_DEFAULT_CHARS,
    ours.DECODE_DEFAULT_CHARS + "%",  # markdown-it-py decodes with this one
    *("", "%", "aZ0 ", "^]\\-[", "\x00\x7f", "/é%", "😀/"),
]


def sha256_of_sources(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(folder.glob("*.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


@pytest.fixture
def original(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    try:
        folder = Path(str(distribution("mdurl").locate_file("mdurl")))
    except PackageNotFoundError:
        pytest.skip("this test needs the original: pip install mdurl==0.1.2")
    if sha256_of_sources(folder) != ORIGINAL_SHA256:
        pytest.skip(f"{folder} is not the original mdurl 0.1.2")
    # The original imports its own modules by the name `mdurl`.
    for name in [name for name in sys.modules if name.split(".")[0] == "mdurl"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(folder.parent)
    return importlib.import_module("mdurl")


def outcome(call: Callable[[], object]) -> tuple[object, ...]:
    try:
        result = call()
    except Exception as error:
        return type(error), error.args
    return type(result).__name__, result


# Bug: any other difference in results or errors.
def test_random_calls_match_the_original(original: ModuleType) -> None:
    assert original is not ours
    rng = Random(12)
    for _ in range(CASES):
        text = "".join(rng.choices(PIECES, k=rng.randrange(8)))
        exclude = rng.choice(EXCLUDES)
        flag = rng.random() < 0.5

        def calls(module: ModuleType) -> list[tuple[object, ...]]:
            return [
                outcome(lambda: module.encode(text, exclude, keep_escaped=flag)),
                outcome(lambda: module.decode(text, exclude)),
                outcome(lambda: module.parse(text, slashes_denote_host=flag)),
                outcome(lambda: module.format(module.parse(text, slashes_denote_host=flag))),
            ]

        assert calls(ours) == calls(original), (text, exclude, flag)
