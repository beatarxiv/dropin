#!/usr/bin/env python3
"""Check that this repository, and a built site, are fit to publish.

    python3 scripts/check_public.py                  # the tracked files
    python3 scripts/check_public.py --site site      # and the built site
    python3 scripts/check_public.py --history        # and every commit on every branch and tag
    python3 scripts/check_public.py --history A..B   # and only the commits in that range

It exits 1 and lists each finding if something must be fixed first. Keys are never printed.

Standard library only (Python 3.11 or later). Needs git.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from build_site import DEFAULT_BASE_URL, parse_base_url
from target_records import (
    REPO,
    RecordError,
    TargetRecord,
    load_target,
    parse_json,
    target_folders,
)
from dropin import VETTING_POLICY_VERSION  # target_records puts the repository on the path


class FindingKind(str, Enum):
    HOME_PATH = "home_path"
    TEMP_PATH = "temp_path"
    LOCAL_NOTES = "local_notes"
    SECRET = "secret"
    OUTSIDE_LINK = "outside_link"
    INVALID_JSON = "invalid_json"
    INVALID_RECORD = "invalid_record"
    MISSING_RECEIPT = "missing_receipt"
    FAILED_RECEIPT = "failed_receipt"
    STALE_RECEIPT = "stale_receipt"
    OLD_POLICY = "old_policy"
    MISSING_STATUS = "missing_status"
    STALE_STATUS = "stale_status"
    UNEXPECTED_PAGE = "unexpected_page"
    MISSING_PAGE = "missing_page"
    BROKEN_LINK = "broken_link"


@dataclass(frozen=True, order=True)
class Finding:
    kind: FindingKind
    where: str
    detail: str


_START = r"(?<![\w.~-])"
_HOME_RE = re.compile(
    _START + r"/(?:home|Users)/([\w.-]+)|(?<!\w)[A-Za-z]:[\\/]{1,2}Users[\\/]{1,2}([\w.-]+)"
)
_TEMP_RE = re.compile(_START + r"/(?:tmp|var/tmp|private/tmp|var/folders|dev/shm)/([\w.-]+)")
# Any other name is taken for a real one. Add a name here only if it is made up.
EXAMPLE_USERS = frozenset({"alice", "bob", "example", "someone", "user", "username", "you"})
EXAMPLE_TEMP_NAMES = frozenset(
    {"a", "b", "out.txt", "vetting.json", "dropin-packages", "dropin_swap_", "pytest-of-alice"}
)
_SECRETS = {
    "private key": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY",
    "GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_[A-Za-z0-9_]{40,}",
    "Anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{20,}",
    "OpenAI key": r"\bsk-(?!ant-)(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}",
    "AWS key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "Google key": r"\bAIza[0-9A-Za-z_-]{35}",
    "Hugging Face token": r"\bhf_[A-Za-z0-9]{30,}",
    "PyPI token": r"\bpypi-[A-Za-z0-9_-]{50,}",
    "Slack token": r"\bxox[abeoprs]-[A-Za-z0-9-]{10,}",
}
_SECRET_RES = {name: re.compile(pattern) for name, pattern in _SECRETS.items()}
_OUTWARD_RE = re.compile(r"(?<![\w./-])((?:\.\./)+\.?[\w-][\w./-]*)")
_MARKDOWN_LINK_RE = re.compile(r"\]\(([^()\s]+)\)")


def is_local_notes(path: str) -> bool:
    return PurePosixPath(path).name.casefold().endswith(".local.md")


def scan_text(text: str, where: str) -> Iterator[Finding]:
    """Find paths of a real machine, and keys, in one file's text."""
    for pattern, kind, examples in (
        (_HOME_RE, FindingKind.HOME_PATH, EXAMPLE_USERS),
        (_TEMP_RE, FindingKind.TEMP_PATH, EXAMPLE_TEMP_NAMES),
    ):
        for match in pattern.finditer(text):
            name = next(group for group in match.groups() if group)
            if name.rstrip(".") not in examples:
                yield Finding(kind, f"{where}:{_line(text, match.start())}", f"{match[0]} is a path on a real machine")
    for label, secret in _SECRET_RES.items():
        for match in secret.finditer(text):
            yield Finding(FindingKind.SECRET, f"{where}:{_line(text, match.start())}", f"this looks like a {label}")


def _line(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def _names(output: bytes) -> list[str]:
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


def _content(path: Path) -> str:
    """Return a file as git stores it. For a symlink, that is the path it points to."""
    raw = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    return raw.decode("utf-8", errors="replace")


def check_tracked_files(repo: Path) -> Iterator[Finding]:
    for name in _names(_git(repo, "ls-files", "-z")):
        path = repo / name
        if is_local_notes(name):
            yield Finding(FindingKind.LOCAL_NOTES, name, "private notes must stay out of git")
        if not path.is_symlink() and not path.is_file():
            continue  # deleted but not yet committed, or a submodule
        text = _content(path)
        yield from scan_text(text, name)
        if name.endswith(".json"):
            yield from _check_json(text, name)
        yield from _check_outside_links(repo, name, text)


def _check_json(text: str, where: str) -> Iterator[Finding]:
    try:
        parse_json(text)
    except (ValueError, RecursionError) as exc:
        yield Finding(FindingKind.INVALID_JSON, where, str(exc) or type(exc).__name__)


def _check_outside_links(repo: Path, name: str, text: str) -> Iterator[Finding]:
    """Find relative paths that lead out of the repository, where nobody else has the same folders."""
    parts = PurePosixPath(name).parts
    if "tests" in parts or "upstream_tests" in parts:
        return  # Tests may use such paths as input.
    for match in _OUTWARD_RE.finditer(text):
        link = match[1].rstrip(".")
        target = posixpath.normpath(posixpath.join(posixpath.dirname(name), link))
        if target.startswith("..") or not (repo / target).exists():
            yield Finding(
                FindingKind.OUTSIDE_LINK, f"{name}:{_line(text, match.start())}", f"{link} is not in this repository"
            )


def check_targets(repo: Path) -> tuple[list[TargetRecord], list[Finding]]:
    """Compare each target's receipt and saved report with its source as it is now."""
    records, findings = [], []
    for folder in target_folders(repo):
        try:
            record = load_target(folder)
        except RecordError as exc:
            where = exc.path.relative_to(repo).as_posix()
            findings.append(Finding(FindingKind.INVALID_RECORD, where, exc.reason))
            continue
        records.append(record)

        def add(kind: FindingKind, file: str, detail: str) -> None:
            findings.append(Finding(kind, f"targets/{record.name}/{file}", detail))

        receipt, status = record.receipt, record.status
        if receipt is None:
            if record.active:
                add(FindingKind.MISSING_RECEIPT, "vetting.json", "an active target needs an audit receipt")
        else:
            if not receipt.passed:
                add(FindingKind.FAILED_RECEIPT, "vetting.json", f"{receipt.finding_count} audit findings")
            if receipt.tree_sha256 != record.tree_sha256:
                add(FindingKind.STALE_RECEIPT, "vetting.json", f"src/ has the digest {record.tree_sha256} now")
            if receipt.policy_version != VETTING_POLICY_VERSION:
                add(
                    FindingKind.OLD_POLICY, "vetting.json",
                    f"issued under {receipt.policy_version}, but the rules are {VETTING_POLICY_VERSION} now",
                )
        if status is None:
            if record.active:
                add(FindingKind.MISSING_STATUS, "status.json", "run dropin verify with --write-status")
        elif status.tree_sha256 != record.tree_sha256:
            add(FindingKind.STALE_STATUS, "status.json", f"src/ has the digest {record.tree_sha256} now")
    return records, findings


class _Page(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.ids: set[str] = set()
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("href", "src"):
                self.links.append(value or "")
            elif name == "data-copy":
                self.links.append(f"#{value}")
            elif name == "id" and value:
                self.ids.add(value)


def check_site(repo: Path, site: Path, active: Iterable[str], base_url: str) -> Iterator[Finding]:
    """Check the built files for leaks, pages that should not exist, and links that lead nowhere."""
    if not (site / "index.html").is_file():
        yield Finding(FindingKind.MISSING_PAGE, "index.html", f"no site in {site.name}/; run scripts/build_site.py")
        return
    texts: dict[str, str] = {}
    for path in sorted(site.rglob("*")):
        name = path.relative_to(site).as_posix()
        if path.is_symlink():
            yield Finding(FindingKind.UNEXPECTED_PAGE, name, "a published site cannot hold a symlink")
        elif path.is_file():
            texts[name] = _content(path)
    pages = {name: _Page(text) for name, text in texts.items() if name.endswith(".html")}

    expected = {f"targets/{name}/index.html" for name in active}
    shown = {name for name in texts if name.startswith("targets/")}
    for name in sorted(shown - expected):
        yield Finding(FindingKind.UNEXPECTED_PAGE, name, "only active targets belong on the site")
    for name in sorted(expected - shown):
        yield Finding(FindingKind.MISSING_PAGE, name, "this active target has no page")

    unpublished = {path.name for path in (repo / "docs").iterdir()} - texts.keys()
    absolute = re.compile(re.escape(base_url) + r"[^\s\"'<>()\\]*")
    for name, text in texts.items():
        where = f"{site.name}/{name}"
        if is_local_notes(name):
            yield Finding(FindingKind.LOCAL_NOTES, where, "private notes must not be published")
        yield from scan_text(text, where)
        if name.endswith(".json"):
            yield from _check_json(text, where)
        links = {match[0].rstrip(".,;:") for match in absolute.finditer(text)}
        if name in pages:
            links |= set(pages[name].links)
        elif name.endswith((".txt", ".md")):
            links |= {match[1] for match in _MARKDOWN_LINK_RE.finditer(text)}
            links |= {match[1].rstrip(".") for match in _OUTWARD_RE.finditer(text)}
            # join.txt names the documents beside it without any link syntax.
            links |= {doc for doc in unpublished if re.search(rf"(?<![\w./-]){re.escape(doc)}(?![\w-])", text)}
        for link in sorted(links):
            if problem := _link_problem(link, name, texts, pages, base_url):
                yield Finding(FindingKind.BROKEN_LINK, where, f"{link}: {problem}")


def _link_problem(link: str, source: str, texts: dict[str, str], pages: dict[str, _Page], base_url: str) -> str | None:
    """Return why a link within the site fails, or None if it works or leads to another site."""
    if link.startswith(base_url) or f"{link}/" == base_url:
        source, link = "index.html", link[len(base_url) :]
    parts = urlsplit(link)
    if parts.scheme in ("http", "https", "mailto"):
        return None
    if parts.scheme or parts.netloc or parts.path.startswith("/"):
        return "expected a relative link or an https address"
    target = source
    if parts.path:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(source), unquote(parts.path)))
        if target.startswith(".."):
            return "this leads out of the site"
        if target == "." or parts.path.endswith("/"):
            target = posixpath.normpath(posixpath.join(target, "index.html"))
    if target not in texts:
        return "there is no such file on the site"
    if parts.fragment and target in pages and unquote(parts.fragment) not in pages[target].ids:
        return "there is no such place on that page"
    return None


def check_history(repo: Path, revisions: str | None = None) -> Iterator[Finding]:
    """Look for paths, private notes and keys in every version of every file, and in commit messages."""
    selection = [revisions, "--"] if revisions else ["--branches", "--tags", "--remotes"]
    named = _git(repo, "log", "-m", "--no-renames", "--diff-filter=AMT", "--name-only", "-z", "--format=", *selection)
    for name in sorted({name.lstrip("\n") for name in _names(named)}):
        if is_local_notes(name):
            yield Finding(FindingKind.LOCAL_NOTES, f"history:{name}", "private notes must stay out of git")

    names: dict[bytes, str] = {}
    for line in _git(repo, "rev-list", "--objects", *selection).splitlines():
        object_id, _, name = line.partition(b" ")
        names[object_id] = os.fsdecode(name)
    raw = _git(repo, "cat-file", "--batch", data=b"".join(object_id + b"\n" for object_id in names))
    position = 0
    for object_id, name in names.items():
        header_end = raw.index(b"\n", position)
        _, kind, size = raw[position:header_end].split()
        body = raw[header_end + 1 : header_end + 1 + int(size)]
        position = header_end + 2 + int(size)
        if kind != b"tree":
            where = f"history:{object_id.decode()[:12]}:{name or kind.decode()}"
            yield from scan_text(body.decode("utf-8", errors="replace"), where)


def check(
    repo: Path, *, site: Path | None = None, base_url: str = DEFAULT_BASE_URL,
    history: bool = False, revisions: str | None = None,
) -> list[Finding]:
    """Run the checks and return what must be fixed. An empty list means fit to publish."""
    records, findings = check_targets(repo)
    findings += check_tracked_files(repo)
    if site is not None:
        active = [record.name for record in records if record.active]
        findings += check_site(repo, site, active, base_url)
    if history or revisions:
        findings += check_history(repo, revisions)
    return sorted(set(findings))


def _printable(text: str) -> str:
    """Keep a file name or a file's content from breaking up the log."""
    return "".join(char if char.isprintable() else f"\\x{ord(char):02x}" for char in text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that the repository and the site are fit to publish.")
    parser.add_argument("--repo", type=Path, default=REPO, help="repository to check")
    parser.add_argument("--site", type=Path, help="built site to check as well")
    parser.add_argument("--base-url", type=parse_base_url, default=DEFAULT_BASE_URL, help="default: %(default)s")
    parser.add_argument(
        "--history", nargs="?", const="", metavar="RANGE",
        help="check past versions too, on every branch and tag or only in RANGE",
    )
    parser.add_argument("--json", action="store_true", help="print the findings as JSON")
    args = parser.parse_args(argv)
    try:
        findings = check(
            args.repo.resolve(), site=args.site.resolve() if args.site else None, base_url=args.base_url,
            history=args.history is not None, revisions=args.history or None,
        )
    except subprocess.CalledProcessError as exc:
        print(f"error: git {exc.cmd[3]} failed", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([asdict(finding) for finding in findings], indent=2))
    else:
        for finding in findings:
            print(f"- [{finding.kind.value}] {_printable(finding.where)}: {_printable(finding.detail)}")
        print(f"{len(findings)} finding(s)." if findings else "OK: fit to publish.")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
