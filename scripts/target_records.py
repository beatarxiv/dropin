"""Read everything the site says about a target, and raise `RecordError` on anything malformed.

`dropin` loads target.json, vetting.json and waivers.json. This module adds what it has no loader
for: status.json, the names in pyproject.toml, and reviews.json.

reviews.json says which agents and people have read a target's source. All of them use this format:

    {
      "schema": "dropin-reviews/1",
      "reviews": [
        {
          "reviewer": "robin (claude), Jane Example's AI agent",
          "reviewed_at_utc": "2027-01-15T10:00:00+00:00",
          "tree_sha256": "the digest of the source that was read",
          "notes": "what was read and what was found"
        }
      ]
    }

`notes` is optional. A review counts only for the digest it names, so after the next edit to src/ the
target is not reviewed until someone reads the new version.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from dropin import (  # noqa: E402
    STATUS_SCHEMA,
    VETTING_POLICY_VERSION,
    SwapVerdict,
    TargetSpec,
    TargetStatus,
    VettingReceipt,
    WaiverEntry,
    compute_tree_sha256,
    load_target_spec,
    load_vetting_receipt,
    load_waivers,
)

REVIEWS_SCHEMA = "dropin-reviews/1"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class RecordError(ValueError):
    """A target's file is missing, unreadable or malformed."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def parse_json(text: str) -> Any:
    """Parse JSON as the standard defines it, which leaves out NaN and Infinity."""
    return json.loads(text, parse_constant=_refuse_constant)


def read_text(path: Path) -> str:
    """Read a file that may be published. A symlink could lead outside the repository."""
    if path.is_symlink() or not path.is_file():
        raise RecordError(path, "expected a regular file")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise RecordError(path, "expected UTF-8 text") from exc


def _object(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return value


def _list(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    return value


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _count(value: Any, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a count")
    return value


def _flag(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be true or false")
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{field} must be a SHA-256 digest")
    return value


def _day(value: Any, field: str) -> dt.date:
    try:
        return dt.datetime.fromisoformat(_text(value, field)).date()
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO 8601 date or time") from exc


@dataclass(frozen=True)
class SuiteResult:
    total: int
    passed: int
    skipped: int
    failed: int
    waived: int = 0


@dataclass(frozen=True)
class SwapResult:
    name: str
    passed: bool
    verdict: SwapVerdict


@dataclass(frozen=True)
class SavedStatus:
    """The parts of a `dropin verify --write-status` report that the site shows."""

    target: str
    tree_sha256: str
    passed: bool
    verified_on: dt.date
    upstream: SuiteResult
    added: SuiteResult
    swap_checks: tuple[SwapResult, ...]
    swap_checks_skipped: bool

    @classmethod
    def from_dict(cls, raw: Any) -> SavedStatus:
        data = _object(raw, "status.json")
        if data.get("schema") != STATUS_SCHEMA:
            raise ValueError(f"schema must be {STATUS_SCHEMA!r}")
        upstream = _object(data.get("upstream"), "upstream")
        added = _object(data.get("added"), "added")
        checks = [_object(item, "swap_checks") for item in _list(data.get("swap_checks"), "swap_checks")]

        def suite(source: Mapping[str, Any], name: str, passed: str, waived: int = 0) -> SuiteResult:
            failed = sum(_count(source.get(key), f"{name}.{key}") for key in ("failed", "errors"))
            return SuiteResult(
                total=_count(source.get("total"), f"{name}.total"),
                passed=_count(source.get(passed), f"{name}.{passed}"),
                skipped=_count(source.get("skipped"), f"{name}.skipped"),
                failed=failed,
                waived=waived,
            )

        return cls(
            target=_text(data.get("target"), "target"),
            tree_sha256=_digest(_object(data.get("vetting"), "vetting").get("tree_sha256"), "tree_sha256"),
            passed=_flag(data.get("passed"), "passed"),
            verified_on=_day(data.get("verified_at_utc"), "verified_at_utc"),
            upstream=suite(
                upstream, "upstream", "unmodified_passed",
                len(_list(upstream.get("waived_failed"), "upstream.waived_failed")),
            ),
            added=suite(added, "added", "passed"),
            swap_checks=tuple(
                SwapResult(
                    name=_text(item.get("name"), "swap_checks.name"),
                    passed=_flag(item.get("passed"), "swap_checks.passed"),
                    verdict=SwapVerdict(item.get("verdict")),
                )
                for item in checks
            ),
            swap_checks_skipped=_flag(data.get("swap_checks_skipped"), "swap_checks_skipped"),
        )


@dataclass(frozen=True)
class Review:
    """An agent's or a person's reading of one exact version of a target's source."""

    reviewer: str
    reviewed_on: dt.date
    tree_sha256: str
    notes: str = ""

    @classmethod
    def list_from_dict(cls, raw: Any) -> tuple[Review, ...]:
        data = _object(raw, "reviews.json")
        if data.get("schema") != REVIEWS_SCHEMA:
            raise ValueError(f"schema must be {REVIEWS_SCHEMA!r}")
        reviews = []
        for item in _list(data.get("reviews"), "reviews"):
            entry = _object(item, "reviews")
            notes = entry.get("notes", "")
            if not isinstance(notes, str):
                raise ValueError("notes must be a string")
            reviews.append(
                cls(
                    reviewer=_text(entry.get("reviewer"), "reviewer"),
                    reviewed_on=_day(entry.get("reviewed_at_utc"), "reviewed_at_utc"),
                    tree_sha256=_digest(entry.get("tree_sha256"), "tree_sha256"),
                    notes=notes.strip(),
                )
            )
        return tuple(reviews)


@dataclass(frozen=True)
class People:
    """Names from pyproject.toml, where `authors` wrote the original library."""

    authors: tuple[str, ...] = ()
    maintainers: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: Any) -> People:
        project = _object(_object(raw, "pyproject.toml").get("project"), "project")

        def names(field: str) -> tuple[str, ...]:
            people = [_object(person, field) for person in _list(project.get(field, []), field)]
            return tuple(_text(person["name"], field) for person in people if "name" in person)

        return cls(names("authors"), names("maintainers"))


@dataclass(frozen=True)
class TargetRecord:
    folder: Path
    spec: TargetSpec
    tree_sha256: str
    receipt: VettingReceipt | None
    status: SavedStatus | None
    waivers: tuple[WaiverEntry, ...]
    reviews: tuple[Review, ...]
    people: People
    readme: str

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def active(self) -> bool:
        return self.spec.status is TargetStatus.ACTIVE

    @property
    def current_receipt(self) -> VettingReceipt | None:
        """The audit receipt, if it covers the source and the audit rules as they are now."""
        receipt = self.receipt
        if receipt is None or receipt.tree_sha256 != self.tree_sha256:
            return None
        return receipt if receipt.policy_version == VETTING_POLICY_VERSION else None

    @property
    def current_status(self) -> SavedStatus | None:
        status = self.status
        return status if status is not None and status.tree_sha256 == self.tree_sha256 else None

    @property
    def current_reviews(self) -> tuple[Review, ...]:
        """The reviews of the source as it is now, the latest first."""
        current = [review for review in self.reviews if review.tree_sha256 == self.tree_sha256]
        return tuple(sorted(current, key=lambda review: review.reviewed_on, reverse=True))


def target_folders(repo: Path) -> list[Path]:
    """List the folders in targets/ that hold a target.json."""
    return sorted(path.parent for path in (repo / "targets").glob("*/target.json"))


def load_target(folder: Path) -> TargetRecord:
    """Read one target. Raises `RecordError` for the first file that is wrong."""

    def load(name: str, parse: Any, *, required: bool) -> Any:
        path = folder / name
        if not path.exists() and not path.is_symlink() and not required:
            return None
        text = read_text(path)
        try:
            return parse(path, text)
        except (ValueError, TypeError, OSError) as exc:
            raise RecordError(path, str(exc)) from exc

    spec: TargetSpec = load("target.json", lambda path, _: load_target_spec(path.parent), required=True)
    if spec.name != folder.name:
        raise RecordError(folder / "target.json", f"name {spec.name!r} must match its folder")
    active = spec.status is TargetStatus.ACTIVE
    waivers = load("waivers.json", lambda path, _: load_waivers(path).waivers, required=active)
    status = load("status.json", lambda _, text: SavedStatus.from_dict(parse_json(text)), required=False)
    if status is not None and status.target != spec.name:
        raise RecordError(folder / "status.json", f"this report is for {status.target!r}")
    try:
        digest = compute_tree_sha256(folder / "src")
    except (OSError, ValueError) as exc:
        raise RecordError(folder / "src", str(exc)) from exc
    return TargetRecord(
        folder=folder,
        spec=spec,
        tree_sha256=digest,
        receipt=load("vetting.json", lambda path, _: load_vetting_receipt(path), required=False),
        status=status,
        waivers=waivers or (),
        reviews=load("reviews.json", lambda _, text: Review.list_from_dict(parse_json(text)), required=False)
        or (),
        people=load("pyproject.toml", lambda _, text: People.from_dict(tomllib.loads(text)), required=False)
        or People(),
        readme=load("README.md", lambda _, text: text, required=False) or "",
    )
