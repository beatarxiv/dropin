"""Tests for what CPython's own suite leaves out.

Most of them make the same calls to this module and to the difflib of CPython 3.13.15, and
compare the results.  If the running Python has another difflib, pytest skips those.
"""

import difflib
import doctest
import hashlib
import importlib.util
import inspect
import math
import pickle
import random
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src" / "difflib" / "__init__.py"

# Lib/difflib.py at tag v3.13.15.  Version 3.13.16 has the same file.
CPYTHON_SHA256 = "1593ae08143632f4f81fea3beeeb279d803f8a9be922b12fe79664d78bba879d"


@pytest.fixture(scope="session")
def cpython() -> ModuleType:
    """CPython's difflib, loaded from its file under a name of its own."""
    path = Path(sysconfig.get_path("stdlib")) / "difflib.py"
    if hashlib.sha256(path.read_bytes()).hexdigest() != CPYTHON_SHA256:
        pytest.skip("this Python does not have the difflib.py of CPython 3.13.15")
    spec = importlib.util.spec_from_file_location("cpython_difflib", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_suite_uses_the_module_in_src(cpython: ModuleType) -> None:
    """Bug: pytest has already imported CPython's difflib, so CPython is tested instead."""
    assert Path(difflib.__file__).resolve() == SOURCE
    assert Path(cpython.__file__).resolve() != SOURCE


def test_matching_is_the_same_as_in_cpython(cpython: ModuleType) -> None:
    """Bug: a wrong tie-break, junk or popularity rule, or a cache that outlives its data."""
    filters = [None, None, lambda x: x in (" ", 0), lambda x: x == x]

    for seed in range(400):
        rng = random.Random(seed)
        alphabet = rng.choice(["ab ", "abcdef ", [0, False, 1, 1.0, math.nan], range(99)])
        # CPython looks for popular elements in sequences of 200 or more.
        a = rng.choices(alphabet, k=rng.choice([0, 1, 5, 20, 200]))
        b = a.copy()
        for _ in range(rng.randrange(6)):
            at = rng.randrange(len(b) + 1)
            b[at : at + rng.randrange(4)] = rng.choices(alphabet, k=rng.randrange(4))
        isjunk, autojunk, n = rng.choice(filters), rng.random() < 0.7, rng.randrange(4)

        def results(module: ModuleType) -> list[object]:
            matcher = module.SequenceMatcher(isjunk, a, b, autojunk)
            first = [
                matcher.find_longest_match(len(a) // 4, len(a), 0, len(b) // 2),
                matcher.get_matching_blocks(),
                list(matcher.get_grouped_opcodes(n)),
                matcher.get_opcodes(),
                matcher.ratio(),
                matcher.quick_ratio(),
                matcher.real_quick_ratio(),
            ]
            matcher.set_seq1(b[::-1])
            second = [matcher.get_opcodes(), matcher.ratio(), matcher.quick_ratio()]
            matcher.set_seq2(a)
            third = [matcher.get_opcodes(), matcher.ratio(), matcher.quick_ratio()]
            close = module.get_close_matches(a, [b, a[1:], b[:9]], n + 1, cutoff=0.3)
            return first + second + third + close

        assert results(difflib) == results(cpython), f"seed {seed}"


def test_text_diffs_are_the_same_as_in_cpython(cpython: ModuleType) -> None:
    """Bug: a line, a guide, a line number or a piece of HTML that comes out differently."""
    words = ["if x < 1:", "return", "&amp;", "#", "é", "日\u3000本", "\t", "  ", ""]

    for seed in range(400):
        rng = random.Random(seed)

        def new_line() -> str:
            return " ".join(rng.choices(words, k=rng.randrange(5))) + "\n"

        a = [new_line() for _ in range(rng.randrange(15))]
        b = []
        for line in a:
            chance = rng.random()
            if chance < 0.2:
                at = rng.randrange(len(line))
                b.append(line[:at] + rng.choice("x< \t") + line[at + rng.randrange(2) :])
            elif chance < 0.4:
                b.append(new_line())
            elif chance < 0.9:
                b.append(line)
        b += [new_line() for _ in range(rng.randrange(3))]
        n, context, junk = rng.randrange(4), rng.random() < 0.5, rng.random() < 0.5
        layout = {"tabsize": rng.choice([4, 8]), "wrapcolumn": rng.choice([None, 1, 14])}
        headers = rng.choice(["old", ""]), rng.choice(["new", ""])

        def results(module: ModuleType) -> list[object]:
            filters = (module.IS_LINE_JUNK, None) if junk else ()
            delta = list(module.ndiff(a, b, *filters))
            as_bytes = [[line.encode() for line in lines] for lines in (a, b)]
            module.HtmlDiff._default_prefix = 0  # CPython's own tests do this too.
            html = module.HtmlDiff(**layout)
            return [
                delta,
                list(module.restore(delta, 1)),
                list(module.restore(delta, 2)),
                list(module.unified_diff(a, b, "old", "new", "2001", n=n)),
                list(module.context_diff(a, b, "old", "new", "", "2001", n)),
                list(module.diff_bytes(module.unified_diff, *as_bytes, b"\xff", n=n)),
                html.make_table(a, b, *headers, context, numlines=n),
                html.make_file(a, b, context=context, charset="ascii"),
            ]

        assert results(difflib) == results(cpython), f"seed {seed}"


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda m: list(m.ndiff([1, 2, 3], [1, 3])), id="lines are numbers"),
        pytest.param(lambda m: m.SequenceMatcher(None, [], [[]]), id="unhashable element"),
        pytest.param(lambda m: type(m.unified_diff([b""], [])), id="lazy unified_diff"),
        pytest.param(lambda m: type(m.context_diff([b""], [])), id="lazy context_diff"),
        pytest.param(lambda m: type(m.restore([], 3)), id="lazy restore"),
        pytest.param(lambda m: type(m.SequenceMatcher[str]), id="type alias"),
    ],
)
def test_unusual_calls_do_the_same_as_in_cpython(
    cpython: ModuleType, call: Callable[[ModuleType], object]
) -> None:
    """Bug: a call that works in CPython fails, or an error comes too early or not at all."""

    def outcome(module: ModuleType) -> object:
        try:
            return call(module)
        except Exception as error:
            return type(error)

    assert outcome(difflib) == outcome(cpython)


def test_names_and_parameters_are_the_same_as_in_cpython(cpython: ModuleType) -> None:
    """Bug: a parameter has another name, place or default, which breaks its callers."""

    def interface(module: ModuleType) -> dict[str, list[tuple[object, ...]]]:
        functions = {}
        for name in module.__all__:
            value = getattr(module, name)
            members = vars(value).items() if inspect.isclass(value) else []
            functions[name] = value
            for member_name, member in members:
                if inspect.isfunction(member) and not member_name.startswith("_"):
                    functions[f"{name}.{member_name}"] = member
        return {
            name: [
                (p.name, p.kind, getattr(p.default, "__name__", p.default))
                for p in inspect.signature(function).parameters.values()
            ]
            for name, function in functions.items()
        }

    assert difflib.__all__ == cpython.__all__
    assert interface(difflib) == interface(cpython)


def test_examples_in_docstrings_work(cpython: ModuleType) -> None:
    """Bug: an example is wrong, in our docstrings or for the behavior CPython documents.

    CPython's suite runs its examples through ``load_tests``, which pytest ignores.
    """
    for documented in (difflib, cpython):
        runner = doctest.DocTestRunner()
        for examples in doctest.DocTestFinder().find(documented, globs=vars(difflib)):
            runner.run(examples)
        assert runner.tries > 0
        assert runner.failures == 0


def test_pickled_match_loads_with_the_standard_library() -> None:
    """Bug: Match lives in a submodule, so a Python without this package cannot load it."""
    data = pickle.dumps(difflib.Match(a=1, b=2, size=3))
    script = "import pickle, sys; print(*pickle.load(sys.stdin.buffer))"
    result = subprocess.run(
        [sys.executable, "-I", "-c", script], input=data, capture_output=True, check=True
    )
    assert result.stdout.split() == [b"1", b"2", b"3"]


def test_other_functions_use_a_replaced_sequence_matcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug: assigning to difflib.SequenceMatcher, as cdifflib says to do, has no effect."""

    class Used(Exception):
        pass

    def replacement(*args: object, **kwargs: object) -> None:
        raise Used

    monkeypatch.setattr(difflib, "SequenceMatcher", replacement)
    for call in (
        lambda: difflib.get_close_matches("a", ["a"]),
        lambda: list(difflib.ndiff(["a"], ["b"])),
        lambda: list(difflib.unified_diff(["a"], ["b"])),
        lambda: list(difflib.context_diff(["a"], ["b"])),
    ):
        with pytest.raises(Used):
            call()
