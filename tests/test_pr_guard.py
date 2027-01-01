"""Tests for the pull request guard. Each one judges a small repository's base and head commits."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pr_guard import LABEL, ViolationKind, review  # noqa: E402

CANONICAL = "targets/old/tests/upstream/test_api.py"
LEGACY = "targets/legacy/upstream_tests/test_api.py"
PRIVATE = "tests/upstream/test_api.py::TestApi::test_private"
UPSTREAM = """import api

LIMIT = 3


class TestApi:
    def test_private(self):
        assert api._limit == LIMIT


def test_public():
    text = '''a

b'''
    assert api.join("a", "b") == text
"""


class Repo:
    """A repository with two targets, whose upstream tests are in the new and the old layout."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "main")
        for path in (CANONICAL, LEGACY):
            self.write(path, UPSTREAM)
        self.write("targets/old/waivers.json", waivers())
        self.write("targets/old/tests/added/test_more.py", "def test_limit(): pass\n")
        self.write("targets/old/src/api.py", "_limit = 3\n")
        self.write(".github/workflows/ci.yml", "name: CI\n")
        self.write("scripts/pr_guard.py", "raise SystemExit(1)\n")
        self.commit()
        self.git("switch", "-q", "-c", "pull")

    def git(self, *args: str) -> None:
        identity = ["-c", "user.name=Alice", "-c", "user.email=alice@example.org", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(self.root), *identity, *args], check=True, stdout=subprocess.DEVNULL)

    def write(self, path: str, text: str) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text, encoding="utf-8")

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Change")

    def found(self, *labels: str) -> set[tuple[ViolationKind, str]]:
        self.commit()
        report = review(self.root, "main", "pull", frozenset(labels))
        assert report.ok is (not report.violations or LABEL in labels)
        return {(violation.kind, violation.path) for violation in report.violations}


def waivers(*test_ids: str, replacement: str = "tests/added/test_more.py::test_limit") -> str:
    entry = {
        "reason": "It reads a private name.",
        "replacement_test": replacement,
        "auditor": "Alice",
        "audited_at_utc": "2027-01-01T00:00:00+00:00",
    }
    return json.dumps({"schema": "dropin-waivers/1", "waivers": [{"test_id": i, **entry} for i in test_ids]})


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def test_ordinary_work_and_a_new_target_need_no_label(repo: Repo) -> None:
    """A guard that stops normal pull requests would soon be switched off."""
    repo.write("targets/old/src/api.py", "_limit = 4\n")
    repo.write("targets/old/tests/added/test_more.py", "def test_other(): pass\n")
    repo.write("targets/new/tests/upstream/test_new.py", UPSTREAM)
    repo.write("scripts/helper.py", "")
    assert repo.found() == set()


Edit = Callable[[Repo], object]


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (lambda r: r.write(CANONICAL, UPSTREAM + "\n"), {(ViolationKind.UPSTREAM_TEST_CHANGED, CANONICAL)}),
        (lambda r: r.write(LEGACY, ""), {(ViolationKind.UPSTREAM_TEST_CHANGED, LEGACY)}),
        (lambda r: (r.root / CANONICAL).unlink(), {(ViolationKind.UPSTREAM_TEST_DELETED, CANONICAL)}),
        (
            lambda r: (r.write("targets/old/waivers.json", waivers(PRIVATE)), (r.root / CANONICAL).chmod(0o755)),
            {(ViolationKind.UPSTREAM_TEST_CHANGED, CANONICAL)},
        ),
        (
            lambda r: r.git("mv", CANONICAL, "targets/old/tests/added/test_api.py"),
            {(ViolationKind.UPSTREAM_TEST_DELETED, CANONICAL)},
        ),
        (
            lambda r: r.write("targets/old/tests/upstream/conftest.py", "collect_ignore = ['test_api.py']\n"),
            {(ViolationKind.UPSTREAM_TEST_ADDED, "targets/old/tests/upstream/conftest.py")},
        ),
        (
            # dropin runs tests/upstream/ when there is one, so this would hide the real tests.
            lambda r: r.write("targets/legacy/tests/upstream/test_api.py", "def test_nothing(): pass\n"),
            {(ViolationKind.UPSTREAM_TEST_ADDED, "targets/legacy/tests/upstream/test_api.py")},
        ),
        (
            lambda r: r.write("targets/OLD/tests/upstream/test_api.py", ""),
            {(ViolationKind.UPSTREAM_TEST_ADDED, "targets/OLD/tests/upstream/test_api.py")},
        ),
        (lambda r: r.write(".github/workflows/x.yml", ""), {(ViolationKind.WORKFLOW, ".github/workflows/x.yml")}),
        (lambda r: r.write("scripts/pr_guard.py", ""), {(ViolationKind.GUARD, "scripts/pr_guard.py")}),
    ],
)
def test_protected_changes_need_the_label(
    repo: Repo, edit: Edit, expected: set[tuple[ViolationKind, str]]
) -> None:
    edit(repo)
    assert repo.found() == expected
    assert review(repo.root, "main", "pull", frozenset({LABEL})).ok


@pytest.mark.parametrize("path", ["targets/new/tests", "targets/new/tests/upstream/data", "targets/linked"])
def test_a_new_target_cannot_link_to_its_upstream_tests(repo: Repo, path: str) -> None:
    """Tests behind a symlink could be edited later without a change under tests/upstream/."""
    (repo.root / path).parent.mkdir(parents=True, exist_ok=True)
    (repo.root / path).symlink_to("../old")
    assert repo.found() == {(ViolationKind.LINK, path)}


EDITED = UPSTREAM.replace("assert api._limit == LIMIT", "value = api.limit()\n        assert value == LIMIT")


@pytest.mark.parametrize(
    ("text", "waiver", "allowed"),
    [
        (EDITED, waivers(PRIVATE), True),
        (EDITED, waivers("tests/upstream/test_api.py::test_public"), False),
        (EDITED, waivers(PRIVATE, replacement="tests/added/test_gone.py::test_limit"), False),
        (EDITED, '{"schema": "dropin-waivers/1", "waivers": [{"test_id": "' + PRIVATE + '"}]}', False),
        (EDITED.replace("LIMIT = 3", "LIMIT = 4"), waivers(PRIVATE), False),
        (EDITED.replace("'''a\n\nb'''", "'''a\nb'''"), waivers(PRIVATE), False),
        (EDITED.replace("    def test_private", "    @print\n    def test_private"), waivers(PRIVATE), False),
        ("def test_nothing(): pass\n", waivers(PRIVATE), False),
    ],
    ids=["waived", "other test", "no replacement", "invalid", "constant", "blank line", "decorator", "gutted"],
)
def test_a_waiver_covers_only_the_body_of_its_own_test(repo: Repo, text: str, waiver: str, allowed: bool) -> None:
    repo.write(CANONICAL, text)
    repo.write("targets/old/waivers.json", waiver)
    assert repo.found() == (set() if allowed else {(ViolationKind.UPSTREAM_TEST_CHANGED, CANONICAL)})


def test_only_the_pull_requests_own_changes_count(repo: Repo) -> None:
    """The base branch may move on, and a conflict with it is never allowed."""
    repo.write("targets/old/src/api.py", "_limit = 5\n")
    repo.commit()
    repo.git("switch", "-q", "main")
    repo.write(CANONICAL, UPSTREAM + "# new\n")
    repo.commit()
    assert review(repo.root, "main", "pull").ok

    repo.write("targets/old/src/api.py", "_limit = 6\n")
    repo.commit()
    report = review(repo.root, "main", "pull", frozenset({LABEL}))
    assert [violation.kind for violation in report.violations] == [ViolationKind.CONFLICT]
    assert not report.ok
