"""Tests for the site builder and for the check that runs before anything is published."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import pytest

from dropin import activate_target, scaffold_target, verify_target

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_site import main as build_main  # noqa: E402
from build_site import render_site, write_site  # noqa: E402
from check_public import FindingKind, check  # noqa: E402
from target_records import load_target  # noqa: E402

TARGET = Path("targets/lib")
PAGE = "targets/lib/index.html"
# Joined here so that this file passes the check itself.
REAL_HOME = "/home/" + "mallory/project"
TOKEN = "ghp_" + "a1B2" * 9


class Page(HTMLParser):
    """Collects what a browser would act on."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    def reviews(self) -> int:
        """Count the reviews that a target's page shows for the source as it is now."""
        return sum("review" in (attrs.get("class") or "").split() for _, attrs in self.tags)


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=Alice", "-c", "user.email=alice@example.org", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, stdout=subprocess.DEVNULL)


@pytest.fixture(scope="module")
def verified(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One active target with a real receipt and report, and one draft."""
    repo = tmp_path_factory.mktemp("verified")
    targets = repo / "targets"
    for name in ("lib", "draft"):
        scaffold_target(name, source="https://example.org/lib", targets_root=targets, license="MIT")
    folder = repo / TARGET
    (folder / "tests/upstream/test_lib.py").write_text("import lib\n\ndef test_it(): assert lib.__all__ == []\n")
    activate_target(folder)
    assert verify_target(folder, write_vetting=True, write_status=True).passed
    (repo / "docs").mkdir()
    for name in ("join.txt", "rules.txt", "llms.txt"):
        (repo / "docs" / name).write_text("See https://dropin.beatarxiv.org/rules.txt.\n")
    return repo


@pytest.fixture
def repo(verified: Path, tmp_path: Path) -> Path:
    copy = tmp_path / "repo"
    shutil.copytree(verified, copy, ignore=shutil.ignore_patterns("__pycache__"))
    _git(copy, "init", "-q")
    return copy


def _findings(repo: Path) -> set[tuple[FindingKind, str]]:
    """Build the site, check everything, and leave out line numbers."""
    write_site(render_site(repo), repo.parent / "site")
    _git(repo, "add", "-A")
    found = check(repo, site=repo.parent / "site")
    return {(finding.kind, finding.where.partition(":")[0]) for finding in found}


def _edit_json(path: Path, **changes: object) -> None:
    path.write_text(json.dumps(json.loads(path.read_text()) | changes))


def test_a_clean_repository_passes_and_its_draft_stays_private(repo: Path) -> None:
    assert _findings(repo) == set()
    files = render_site(repo)
    assert {name for name in files if name.startswith("targets/")} == {PAGE}
    assert {row["target_id"] for row in json.loads(files["credits.json"])["contributions"]} == {"lib"}


Change = Callable[[Path], object]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda r: (r / "notes.txt").write_text(f"see {REAL_HOME}"), {(FindingKind.HOME_PATH, "notes.txt")}),
        (
            lambda r: (r / "log.json").write_text(json.dumps({"cwd": "/dev/shm/" + "dropin_run_abcdefgh"})),
            {(FindingKind.TEMP_PATH, "log.json")},
        ),
        (lambda r: (r / "Plan.LOCAL.md").write_text("x"), {(FindingKind.LOCAL_NOTES, "Plan.LOCAL.md")}),
        (lambda r: (r / "ci.yml").write_text(f"token: {TOKEN}"), {(FindingKind.SECRET, "ci.yml")}),
        (lambda r: (r / "README.md").write_text("[a](../other/x)"), {(FindingKind.OUTSIDE_LINK, "README.md")}),
        (lambda r: (r / "data.json").write_text('{"a": NaN}'), {(FindingKind.INVALID_JSON, "data.json")}),
        (
            lambda r: (r / TARGET / "src/lib/__init__.py").write_text("__all__ = []\n"),
            {
                (FindingKind.STALE_RECEIPT, "targets/lib/vetting.json"),
                (FindingKind.STALE_STATUS, "targets/lib/status.json"),
            },
        ),
        (
            lambda r: _edit_json(r / TARGET / "vetting.json", policy_version="dropin-policy/1"),
            {(FindingKind.OLD_POLICY, "targets/lib/vetting.json")},
        ),
        (
            lambda r: (r / "docs/join.txt").write_text("[guide](GUIDE.md)"),
            {(FindingKind.BROKEN_LINK, "site/join.txt")},
        ),
    ],
    ids=["home", "temp", "notes", "token", "outside", "json", "source", "policy", "link"],
)
def test_one_mistake_is_found_where_it_is(
    repo: Path, change: Change, expected: set[tuple[FindingKind, str]]
) -> None:
    change(repo)
    assert _findings(repo) == expected


def test_a_page_left_over_from_an_active_target_is_found(repo: Path) -> None:
    site = repo.parent / "site"
    write_site(render_site(repo), site)
    _edit_json(repo / TARGET / "target.json", status="draft")
    found = {(finding.kind, finding.where) for finding in check(repo, site=site)}
    assert (FindingKind.UNEXPECTED_PAGE, PAGE) in found


def test_broken_target_data_stops_the_build(repo: Path) -> None:
    """A page that quietly leaves out a damaged file would look better than the target is."""
    (repo / TARGET / "status.json").write_text("{")
    assert build_main(["--repo", str(repo), "--out", str(repo.parent / "out")]) == 1
    assert not (repo.parent / "out").exists()
    found = {(finding.kind, finding.where) for finding in check(repo)}
    assert (FindingKind.INVALID_RECORD, "targets/lib/status.json") in found


def test_history_remembers_what_the_latest_commit_removed(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Start")
    (repo / "secret.local.md").write_text(f"{REAL_HOME} {TOKEN}")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Oops")
    _git(repo, "rm", "-q", "secret.local.md")
    _git(repo, "commit", "-q", "-m", "Remove it")
    assert check(repo) == []
    leaks = {FindingKind.LOCAL_NOTES, FindingKind.HOME_PATH, FindingKind.SECRET}
    assert {finding.kind for finding in check(repo, history=True)} == leaks
    assert {finding.kind for finding in check(repo, revisions="HEAD~2..HEAD")} == leaks
    assert check(repo, revisions="HEAD~1..HEAD") == []


def test_agents_and_people_review_alike_and_only_the_source_they_name(repo: Path) -> None:
    def shown() -> tuple[int, set[str]]:
        files = render_site(repo)
        rows = json.loads(files["credits.json"])["contributions"]
        return Page(files[PAGE]).reviews(), {row["display_name"] for row in rows if row["kind"] == "review"}

    assert shown() == (0, set())
    digest = json.loads((repo / TARGET / "vetting.json").read_text())["tree_sha256"]
    agent, person = "robin (claude), Alice's AI agent", "Alice"
    reviews = [
        {"reviewer": person, "reviewed_at_utc": "2027-01-02T03:04:05+00:00", "tree_sha256": digest},
        {"reviewer": agent, "reviewed_at_utc": "2027-01-03", "tree_sha256": digest, "notes": "No problems found."},
    ]
    path = repo / TARGET / "reviews.json"
    path.write_text(json.dumps({"schema": "dropin-reviews/1", "reviews": reviews}))
    current = load_target(repo / TARGET).current_reviews
    assert [(review.reviewer, review.reviewed_on) for review in current] == [
        (agent, date(2027, 1, 3)),
        (person, date(2027, 1, 2)),
    ]
    assert shown() == (2, {agent, person})
    (repo / TARGET / "src/lib/__init__.py").write_text("__all__ = []\n")
    assert load_target(repo / TARGET).current_reviews == ()
    assert shown() == (0, {agent, person})


def test_target_data_cannot_add_markup(repo: Path) -> None:
    attack = "\"'><script>alert(1)</script><img src=x onerror=alert(1)>"
    folder = repo / TARGET
    (folder / "README.md").write_text(
        f"# lib\n\nA {attack} [a](javascript:alert%281%29) `{attack}`.\n\n## {attack}\n\n"
        "[b](https://example.org/\"onclick=\"alert%281%29) [c](JaVaScRiPt:alert%281%29)\n\n"
        f"- {attack}\n\n| {attack} |\n| --- |\n| {attack} |\n\n```\n{attack}\n```\n"
    )
    _edit_json(folder / "target.json", source=f"https://example.org/{attack}", oracle=attack)
    _edit_json(folder / "vetting.json", auditor=attack, notes=attack)
    digest = load_target(folder).tree_sha256
    review = {"reviewer": attack, "reviewed_at_utc": "2027-01-02", "tree_sha256": digest, "notes": attack}
    (folder / "reviews.json").write_text(json.dumps({"schema": "dropin-reviews/1", "reviews": [review]}))
    waiver = {key: attack for key in ("test_id", "reason", "replacement_test", "auditor", "audited_at_utc")}
    _edit_json(folder / "waivers.json", waivers=[waiver])
    files = render_site(repo)
    for name in ("index.html", PAGE):
        for tag, attrs in Page(files[name]).tags:
            assert not any(attribute.startswith("on") for attribute in attrs)
            assert tag != "script" or (attrs["src"] or "").partition("?")[0].endswith("site.js")
            assert not (attrs.get("href") or "").lower().startswith("javascript:")
