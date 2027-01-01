#!/usr/bin/env python3
"""Check that a pull request leaves the original libraries' tests, the workflows and this guard alone.

    python3 -I scripts/pr_guard.py --base origin/main --head HEAD

CI runs the copy from the base branch, so a pull request cannot change the rules that judge it. The
guard asks git what a merge would change. It never checks out or runs the pull request's files.

These need the `maintainer-change` label:

- Any change under a target's tests/upstream/, or upstream_tests/ in the old layout, once the base
  branch has tests there. A rename counts as a deletion and an addition, and a new file mode counts
  too. A target that has no such tests yet can add them.
- Any change to .github/workflows/ or to this file.
- A symlink or submodule in place of one of these folders, or anywhere in upstream tests. What it
  leads to could change later without the guard noticing.

One change to upstream tests needs no label: new code inside the body of a test that waivers.json
waives. The waiver must be valid and name a test that is still there, as `dropin verify` requires.
Everything else in that file must stay as it is. A waiver for one case of a parametrized test does
not count, because the other cases share its code.

Needs Python 3.10 and git 2.38 or later. Exits 0 if the pull request may go ahead and 1 if not.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parent.parent
# Last, so that no file in the repository can stand in for a standard library module.
sys.path.append(str(REPO))
from dropin.targets import WaiversFile  # noqa: E402

LABEL = "maintainer-change"
GUARD = "scripts/pr_guard.py"
SYMLINK, SUBMODULE = "120000", "160000"


class ViolationKind(Enum):
    CONFLICT = "conflict"
    UPSTREAM_TEST_ADDED = "upstream_test_added"
    UPSTREAM_TEST_CHANGED = "upstream_test_changed"
    UPSTREAM_TEST_DELETED = "upstream_test_deleted"
    LINK = "link"
    WORKFLOW = "workflow"
    GUARD = "guard"


@dataclass(frozen=True)
class Violation:
    kind: ViolationKind
    path: str
    detail: str


@dataclass(frozen=True)
class Report:
    violations: tuple[Violation, ...]
    label_present: bool

    @property
    def ok(self) -> bool:
        """The label excuses everything except a conflict, which leaves nothing to judge."""
        if any(violation.kind is ViolationKind.CONFLICT for violation in self.violations):
            return False
        return self.label_present or not self.violations


@dataclass(frozen=True)
class Change:
    path: str
    old_mode: str
    new_mode: str
    status: str


class Repository:
    """Reads commits through git, and never touches the files of the checkout."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _run(self, *args: str) -> bytes:
        return subprocess.run(["git", "-C", str(self.path), *args], stdout=subprocess.PIPE, check=True).stdout

    def merge(self, base: str, head: str) -> str | None:
        """Return the tree that merging `head` into `base` would give, or None on a conflict."""
        try:
            return self._run("merge-tree", "--write-tree", "--no-messages", base, head).split()[0].decode()
        except subprocess.CalledProcessError as error:
            if error.returncode == 1:
                return None
            raise

    def changes(self, before: str, after: str) -> Iterator[Change]:
        fields = self._run(
            "diff-tree", "-r", "-z", "--raw", "--no-abbrev", "--no-renames", "--ignore-submodules=none", before, after
        ).split(b"\0")
        for info, path in zip(fields[::2], fields[1::2]):
            old_mode, new_mode, _, _, status = info.decode().lstrip(":").split()
            yield Change(os.fsdecode(path), old_mode, new_mode, status)

    def files(self, tree: str) -> set[str]:
        return {os.fsdecode(name) for name in self._run("ls-tree", "-r", "-z", "--name-only", tree).split(b"\0")[:-1]}

    def read(self, tree: str, path: str) -> bytes:
        return self._run("cat-file", "blob", f"{tree}:{path}")


def _folded(path: str) -> list[str]:
    """Split a path, ignoring letter case because some file systems do."""
    return [part.casefold() for part in PurePosixPath(path).parts]


def _upstream_tests_of(path: str) -> str | None:
    """Return the target whose upstream tests hold this path, in either layout."""
    match _folded(path):
        case ["targets", target, "tests", "upstream", *_] | ["targets", target, "upstream_tests", *_]:
            return target
    return None


def _is_above_protected(path: str) -> bool:
    match _folded(path):
        case ["targets"] | ["targets", _] | ["targets", _, "tests"] | [".github"] | ["scripts"]:
            return True
    return False


def _waived_tests(repo: Repository, tree: str, path: str) -> set[str]:
    """Name the tests in one upstream test file that the merged waivers.json validly waives."""
    parts = PurePosixPath(path).parts
    folder, relative = "/".join(parts[:2]), "/".join(parts[2:])
    try:
        waivers = WaiversFile.from_raw(json.loads(repo.read(tree, f"{folder}/waivers.json"))).waivers
    except (subprocess.CalledProcessError, ValueError, RecursionError):
        return set()
    files = repo.files(tree)
    tests = set()
    for waiver in waivers:
        file, _, test = waiver.test_id.partition("::")
        replacement = waiver.replacement_test.partition("::")[0]
        # A helper that other tests call is not a test, so a waiver cannot cover it.
        if file == relative and test.split("::")[-1].startswith("test") and f"{folder}/{replacement}" in files:
            tests.add(test)
    return tests


def _without_bodies(source: bytes, tests: set[str]) -> list[str] | None:
    """Return the file's lines with a mark in place of each of these tests' bodies.

    Returns None for a file that cannot be read this way. Decorators and arguments stay, because
    Python runs them when it loads the file, whether or not the test runs.
    """
    try:
        text = source.decode("utf-8")
        module = ast.parse(text)
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return None
    if "\r" in text:
        return None  # Python would count the lines differently.
    lines = text.split("\n")
    bodies: list[tuple[int, int]] = []

    def visit(statements: list[ast.stmt], prefix: str) -> None:
        for node in statements:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}::")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and f"{prefix}{node.name}" in tests:
                first = node.body[0]
                starts_its_line = not lines[first.lineno - 1].encode()[: first.col_offset].strip()
                if starts_its_line and node.end_lineno is not None:
                    bodies.append((first.lineno - 1, node.end_lineno))

    visit(module.body, "")
    for start, end in sorted(bodies, reverse=True):
        lines[start:end] = ["<waived>"]
    return lines


def _only_waived_bodies_changed(repo: Repository, base: str, merged: str, change: Change) -> bool:
    if change.status != "M" or change.old_mode != change.new_mode or not change.path.endswith(".py"):
        return False
    waived = _waived_tests(repo, merged, change.path)
    if not waived:
        return False
    before = _without_bodies(repo.read(base, change.path), waived)
    return before is not None and before == _without_bodies(repo.read(merged, change.path), waived)


def review(repo_path: Path, base: str, head: str, labels: frozenset[str] = frozenset()) -> Report:
    """Judge what merging `head` into `base` would change."""
    repo = Repository(repo_path)
    labelled = LABEL in labels
    merged = repo.merge(base, head)
    if merged is None:
        conflict = Violation(ViolationKind.CONFLICT, "", "resolve the conflicts with the base branch first")
        return Report((conflict,), labelled)

    frozen = {target for path in repo.files(base) if (target := _upstream_tests_of(path))}
    violations = []
    for change in repo.changes(base, merged):
        path = change.path
        target = _upstream_tests_of(path)
        parts = _folded(path)

        def add(kind: ViolationKind, detail: str) -> None:
            violations.append(Violation(kind, path, detail))

        if change.new_mode in (SYMLINK, SUBMODULE) and (target or _is_above_protected(path)):
            add(ViolationKind.LINK, "a symlink or submodule could hide a later change")
        elif parts[:2] == [".github", "workflows"]:
            add(ViolationKind.WORKFLOW, "this decides what CI runs")
        elif parts == GUARD.split("/"):
            add(ViolationKind.GUARD, "this file judges pull requests")
        elif target in frozen:
            if change.status == "A":
                add(ViolationKind.UPSTREAM_TEST_ADDED, "this target's upstream tests are fixed; use tests/added/")
            elif change.status == "D":
                add(ViolationKind.UPSTREAM_TEST_DELETED, "upstream tests stay; waive a failing one in waivers.json")
            elif not _only_waived_bodies_changed(repo, base, merged, change):
                add(ViolationKind.UPSTREAM_TEST_CHANGED, "no valid waiver covers all of this change")
    return Report(tuple(violations), labelled)


def parse_labels(text: str) -> frozenset[str]:
    labels = json.loads(text)
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        raise argparse.ArgumentTypeError("expected a JSON list of label names")
    return frozenset(labels)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check which protected files a pull request changes.")
    parser.add_argument("--base", required=True, help="latest commit of the branch it would be merged into")
    parser.add_argument("--head", required=True, help="latest commit of the pull request")
    parser.add_argument("--labels", type=parse_labels, default="[]", help="its labels, as a JSON list")
    parser.add_argument("--repo", type=Path, default=REPO, help="repository to read")
    args = parser.parse_args(argv)
    report = review(args.repo, args.base, args.head, args.labels)
    level = "notice" if report.ok else "error"
    for violation in report.violations:
        # repr() keeps a line break in a file name from starting a command of its own in the CI log.
        print(f"::{level}::{violation.path!r} [{violation.kind.value}]: {violation.detail}", file=sys.stderr)
    if report.ok and report.violations:
        print(f"Allowed by the {LABEL} label.")
    elif report.ok:
        print("OK: no protected file changes.")
    elif all(violation.kind is not ViolationKind.CONFLICT for violation in report.violations):
        print(f"A maintainer can allow changes to protected files with the {LABEL} label.", file=sys.stderr)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
