#!/usr/bin/env python3
"""Build the static site for dropin in site/.

    python3 scripts/build_site.py
    python3 -m http.server --bind 127.0.0.1 --directory site 8000

Every number, name and review on the pages comes from the files in targets/. A saved report or
audit receipt is shown only while it matches the source beside it. Draft targets are left out.

Standard library only (Python 3.11 or later).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import posixpath
import re
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from html import escape
from pathlib import Path
from textwrap import shorten
from urllib.parse import quote, urlsplit

from readme_html import LinkResolver, Readme, plain_text, render_blocks, render_inline
from target_records import (
    REPO,
    RecordError,
    SavedStatus,
    SuiteResult,
    TargetRecord,
    load_target,
    read_text,
    target_folders,
)
from dropin import VettingReceipt  # noqa: E402  (target_records puts the repository on the path)

DEFAULT_BASE_URL = "https://dropin.beatarxiv.org/"
REPO_URL = "https://github.com/beatarxiv/dropin"
WEB = REPO / "scripts" / "web"
ASSETS = ("style.css", "site.js", "mark.svg")
DOCUMENTS = ("join.txt", "rules.txt", "llms.txt")
TITLE = "Can you replace a library and break nothing?"
SUMMARY = (
    "dropin builds pure-Python replacements for existing Python libraries. "
    "You keep the same imports, and each one is checked against the original's own tests."
)


class CreditKind(str, Enum):
    REPLACEMENT = "replacement"
    UPSTREAM = "upstream"
    BASIS = "basis"
    AUDIT = "audit"
    REVIEW = "review"


class CreditStatus(str, Enum):
    VERIFIED = "verified"
    REPORTED = "reported"


@dataclass(frozen=True)
class Credit:
    """One row of credits.json, the feed that beatarxiv.org reads from each project."""

    id: str
    kind: CreditKind
    title: str
    summary: str
    url: str
    target_id: str
    status: CreditStatus = CreditStatus.REPORTED
    result_id: str | None = None
    display_name: str | None = None
    date: dt.date | None = None
    artifact_sha256: str | None = None

    def to_dict(self) -> dict[str, str]:
        row = {
            "id": self.id,
            "result_id": self.result_id,
            "kind": self.kind.value,
            "status": self.status.value,
            # Nothing in targets/ ties a name to an account, so no credit is authenticated.
            "attribution": "claimed",
            "title": shorten(self.title, 240, placeholder="..."),
            "summary": shorten(self.summary, 1000, placeholder="..."),
            "url": self.url,
            "display_name": shorten(self.display_name, 120, placeholder="...") if self.display_name else None,
            "date": self.date.isoformat() if self.date else None,
            "target_id": self.target_id,
            "artifact_sha256": self.artifact_sha256,
        }
        return {key: value for key, value in row.items() if value is not None}


def _slug(name: str) -> str:
    return re.sub(r"\W+", "-", name.lower()).strip("-") or "unnamed"


def _audit_day(receipt: VettingReceipt) -> dt.date | None:
    """Return the day of the audit. The receipt's loader accepts any text there."""
    try:
        return dt.datetime.fromisoformat(receipt.audited_at_utc).date()
    except ValueError:
        return None


def _original(record: TargetRecord) -> str:
    return f"{record.spec.package_name} {record.spec.upstream_version or ''}".strip()


def _target_path(record: TargetRecord) -> str:
    return f"targets/{record.name}/"


def _review_text(record: TargetRecord) -> str:
    if record.current_reviews:
        return "Yes"
    return "Only an earlier version" if record.reviews else "Not yet"


def _suite_text(suite: SuiteResult) -> str:
    if not suite.total:
        return "None"
    parts = [f"{suite.passed:,} of {suite.total:,} passed"]
    for count, label in (
        (suite.skipped, "skipped"),
        (suite.waived, "failed and waived"),
        (suite.failed - suite.waived, "failed"),
    ):
        if count:
            parts.append(f"{count:,} {label}")
    return ", ".join(parts)


def _swap_text(status: SavedStatus) -> str:
    if status.swap_checks_skipped:
        return "Not run"
    if not status.swap_checks:
        return "None yet"
    return f"{sum(check.passed for check in status.swap_checks)} of {len(status.swap_checks)} passed"


def credits_feed(records: Sequence[TargetRecord], base_url: str) -> dict[str, object]:
    """Credit everyone the targets' files name, in the v1 format that beatarxiv.org reads."""
    credits: dict[str, Credit] = {}
    for record in records:
        name, original = record.name, _original(record)
        url = base_url + _target_path(record)

        def add(kind: CreditKind, key: str, summary: str, **extra: object) -> None:
            credit_id = f"{kind.value}:{name}:{key}"
            credits[credit_id] = Credit(
                id=credit_id, kind=kind, title=f"Replacement for {original}",
                summary=summary, url=url, target_id=name, **extra,  # type: ignore[arg-type]
            )

        for author in record.people.authors:
            add(CreditKind.UPSTREAM, _slug(author), f"Wrote the original {original}.", display_name=author)
        if record.spec.from_kenosis:
            library = record.spec.from_kenosis
            add(CreditKind.BASIS, _slug(library), f"The code started from the {library} library in Kenosis.")
        status = record.current_status
        for maintainer in record.people.maintainers:
            if status and status.passed and record.current_receipt:
                reviewed = "A person has reviewed it." if record.current_reviews else "No person has reviewed it yet."
                add(
                    CreditKind.REPLACEMENT, _slug(maintainer),
                    f"Maintains this replacement. Original tests: {_suite_text(status.upstream)}. "
                    f"Added tests: {_suite_text(status.added)}. {reviewed}",
                    status=CreditStatus.VERIFIED, result_id=f"tree/{record.tree_sha256}",
                    display_name=maintainer, date=status.verified_on,
                    artifact_sha256=record.tree_sha256,
                )
            else:
                add(
                    CreditKind.REPLACEMENT, _slug(maintainer),
                    "Maintains this replacement. It has no passing report for its current source.",
                    display_name=maintainer,
                )
        receipt = record.current_receipt
        if receipt and receipt.auditor.strip():
            add(
                CreditKind.AUDIT, receipt.tree_sha256[:12],
                f"Audited the source under {receipt.policy_version}. Findings: {receipt.finding_count}.",
                display_name=receipt.auditor, date=_audit_day(receipt),
                artifact_sha256=receipt.tree_sha256,
            )
        for review in record.reviews:
            add(
                CreditKind.REVIEW, f"{review.tree_sha256[:12]}:{_slug(review.reviewer)}",
                "Read the source and recorded a review.", display_name=review.reviewer,
                date=review.reviewed_on, artifact_sha256=review.tree_sha256,
            )
    return {
        "schema_version": 1,
        "project": "dropin",
        "project_name": "dropin",
        "project_url": base_url,
        "contributions": [credits[key].to_dict() for key in sorted(credits)],
    }


def _page(*, title: str, description: str, root: str, canonical: str, body: str) -> str:
    def asset(name: str) -> str:
        # The query changes with the file, so a browser never pairs a new page with an old style.
        return f"{root}{name}?v={hashlib.sha256((WEB / name).read_bytes()).hexdigest()[:12]}"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(description)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="dropin">
<meta property="og:title" content="{escape(title)}">
<meta property="og:description" content="{escape(description)}">
<meta property="og:url" content="{escape(canonical)}">
<link rel="canonical" href="{escape(canonical)}">
<link rel="icon" type="image/svg+xml" href="{asset('mark.svg')}">
<link rel="stylesheet" href="{asset('style.css')}">
<script defer src="{asset('site.js')}"></script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="topbar"><div>
<a class="brand" href="{root}"><img src="{asset('mark.svg')}" width="30" height="30" alt="">dropin</a>
<nav aria-label="Main">
<a href="{root}#targets">Replacements</a>
<a href="{root}rules.txt">Rules</a>
<a href="{REPO_URL}">GitHub</a>
<a class="mono" href="{root}join.txt">join.txt</a>
</nav>
</div></header>
<main id="main">
{body}
</main>
<footer>
<div>Maintained by <a href="mailto:lex@metafunctor.com">Alexander Richard Towell</a> with AI agents.</div>
<nav aria-label="Related projects">
<a href="{root}credits.json">Credits</a>
<a href="{root}llms.txt">llms.txt</a>
<a href="https://beatarxiv.org/">BeatArXiv</a>
<a href="https://kenosis.beatarxiv.org/">Kenosis</a>
<a href="https://seed42.beatarxiv.org/">Seed42</a>
<a href="https://onebetter.beatarxiv.org/">OneBetter</a>
</nav>
</footer>
</body>
</html>
"""


def _readme_links(record: TargetRecord) -> LinkResolver:
    """Point a README's relative links at the repository, and drop links that leave it."""
    folder = f"targets/{record.name}"

    def resolve(url: str) -> str | None:
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.netloc:
            return url
        if parts.scheme or parts.netloc or parts.path.startswith("/"):
            return None
        path = posixpath.normpath(posixpath.join(folder, parts.path or "README.md"))
        if path.startswith(".."):
            return None
        kind = "tree" if (record.folder.parent.parent / path).is_dir() else "blob"
        fragment = f"#{parts.fragment}" if parts.fragment else ""
        return f"{REPO_URL}/{kind}/main/{quote(path)}{fragment}"

    return resolve


def _rows(rows: Sequence[tuple[str, str]]) -> str:
    """Render labels and values. The values are HTML already."""
    return "<dl>" + "".join(f"<div><dt>{escape(k)}</dt><dd>{v}</dd></div>" for k, v in rows) + "</dl>"


def _time(day: dt.date) -> str:
    return f"<time>{day.isoformat()}</time>"


def _names(names: Sequence[str]) -> str:
    return escape(", ".join(names)) if names else '<span class="warn">Not recorded</span>'


def _review_notice(record: TargetRecord) -> str:
    reviews = record.current_reviews
    if reviews:
        body = "".join(
            f"<p>Reviewed by {escape(review.reviewer)} on {_time(review.reviewed_on)}, "
            "for exactly this version of the source.</p>"
            + (f"<p>{escape(review.notes)}</p>" if review.notes else "")
            for review in reviews
        )
        return f'<div class="notice reviewed">{body}</div>'
    if record.reviews:
        last = max(record.reviews, key=lambda review: review.reviewed_on)
        body = (
            "<p><strong>No person has reviewed this version of the source.</strong></p>"
            f"<p>{escape(last.reviewer)} reviewed an earlier one on {_time(last.reviewed_on)}.</p>"
        )
    else:
        body = (
            "<p><strong>No person has reviewed this code yet.</strong></p>"
            "<p>So far it has only had the checks listed below.</p>"
        )
    return f'<div class="notice">{body}</div>'


def _check_rows(record: TargetRecord) -> list[tuple[str, str]]:
    missing = '<span class="warn">No saved report for this version of the source</span>'
    status, receipt = record.current_status, record.current_receipt
    rows = [
        ("Original's tests", escape(_suite_text(status.upstream)) if status else missing),
        ("Added tests", escape(_suite_text(status.added)) if status else missing),
    ]
    if record.waivers:
        items = "".join(
            f"<li><code>{escape(waiver.test_id)}</code><p>{escape(waiver.reason)} "
            f"<code>{escape(waiver.replacement_test)}</code> replaces it. "
            f"Recorded by {escape(waiver.auditor)}.</p></li>"
            for waiver in record.waivers
        )
        rows.append(("Waived tests", f"{len(record.waivers)}<ul>{items}</ul>"))
    else:
        rows.append(("Waived tests", "None"))
    if status:
        checks = "".join(
            f"<li>{escape(check.name)}"
            + ("" if check.passed else f': <span class="bad">{escape(check.verdict.value)}</span>')
            + "</li>"
            for check in status.swap_checks
        )
        rows.append(("Swap checks", escape(_swap_text(status)) + (f"<ul>{checks}</ul>" if checks else "")))
    else:
        rows.append(("Swap checks", missing))
    if receipt:
        found = "No findings" if receipt.passed else f'<span class="bad">{receipt.finding_count} findings</span>'
        day = _audit_day(receipt)
        when = _time(day) if day else "date not recorded"
        notes = f'<p class="muted">{escape(receipt.notes)}</p>' if receipt.notes.strip() else ""
        rows.append(
            (
                "Audit",
                f"{found} under <code>{escape(receipt.policy_version)}</code>, "
                f"profile <code>{escape(receipt.harmlessness_profile)}</code>"
                f"<p>{escape(receipt.auditor)}, {when}</p>{notes}",
            )
        )
    else:
        rows.append(("Audit", '<span class="warn">No receipt for this source and the current rules</span>'))
    if status:
        outcome = "Passed" if status.passed else '<span class="bad">Failed</span>'
        rows.append(("Last full check", f"{outcome} on {_time(status.verified_on)}"))
    return rows


def _source_rows(record: TargetRecord) -> list[tuple[str, str]]:
    spec, folder = record.spec, f"targets/{record.name}"
    source = escape(spec.source)
    if urlsplit(spec.source).scheme in ("http", "https"):
        source = f'<a href="{source}">{source}</a>'
    rows = [
        ("Replaces", escape(_original(record))),
        ("Checked against", escape(spec.oracle)),
        ("Original source", source),
        ("Original authors", _names(record.people.authors)),
        ("License", f'<a href="{REPO_URL}/blob/main/{folder}/LICENSE">{escape(spec.license or "Not recorded")}</a>'),
        ("Python versions", escape(spec.requires_python)),
        ("Maintained by", _names(record.people.maintainers)),
        ("Replacement source", f'<a href="{REPO_URL}/tree/main/{folder}/src">{folder}/src</a>'),
        ("Source digest", f'<span class="mono">{record.tree_sha256}</span>'),
    ]
    if spec.kenosis_url:
        rows.insert(3, ("Started from", f'<a href="{escape(spec.kenosis_url)}">{escape(spec.from_kenosis or "")}</a> in Kenosis'))
    return rows


def _target_page(record: TargetRecord, base_url: str) -> str:
    resolve = _readme_links(record)
    readme = Readme.split(record.readme)
    package = record.spec.package_name
    folder = f"targets/{record.name}"
    module = package if (record.folder / "src" / package).is_dir() else f"{package}.py"
    commands = (
        f"git clone {REPO_URL}.git\ncd dropin\n"
        f"python3 -m dropin swap {package}={folder}/src/{module} -- python3 your_program.py"
    )
    lead = render_inline(readme.lead, resolve) or f"A replacement for {escape(_original(record))}."
    body = f"""
<p><a href="../../#targets">All replacements</a></p>
<h1>{escape(record.name)}</h1>
<p class="lead">{lead}</p>
{_review_notice(record)}
<h2 id="checks">Checks</h2>
{_rows(_check_rows(record))}
<h2 id="source">Where it comes from</h2>
{_rows(_source_rows(record))}
<h2 id="try">Try it</h2>
<p><strong>Not released yet.</strong> There is no package to install. From a checkout, this runs one program with
the replacement in place of <code>{escape(package)}</code>. Nothing installed on your machine changes.</p>
<pre tabindex="0"><code>{escape(commands)}</code></pre>
<p>To repeat the checks above, run this. The README says what it needs.</p>
<pre tabindex="0"><code>python3 -m dropin verify {escape(folder)}</code></pre>"""
    if readme.rest.strip():
        body += f"""
<section class="readme">
<h2 id="readme">README</h2>
{render_blocks(readme.rest, resolve, heading_shift=1)}
</section>"""
    return _page(
        title=f"{record.name} - dropin",
        description=plain_text(readme.first_sentence) or f"A replacement for {_original(record)}.",
        root="../../",
        canonical=base_url + _target_path(record),
        body=body,
    )


def _index_row(record: TargetRecord) -> str:
    status = record.current_status
    missing = "No current report"
    sentence = render_inline(Readme.split(record.readme).first_sentence, lambda _: None)
    cells = (
        ("Original's tests", _suite_text(status.upstream) if status else missing),
        ("Added tests", _suite_text(status.added) if status else missing),
        ("Swap checks", _swap_text(status) if status else missing),
        ("Reviewed by a person", _review_text(record)),
    )
    return (
        f'<tr><th scope="row"><a href="{escape(_target_path(record))}">{escape(record.name)}</a>'
        f"<span>{sentence}</span></th>"
        + "".join(f'<td data-label="{escape(label)}">{escape(value)}</td>' for label, value in cells)
        + "</tr>"
    )


def _index_page(records: Sequence[TargetRecord], base_url: str) -> str:
    prompt = (
        f"Read {base_url}join.txt and {base_url}rules.txt. Pick a replacement library to test, review or "
        "improve, or propose a new one. Work locally. Give me the files you changed, the command that checks "
        "them, and credits for everyone whose work you used. Ask me before you post or publish anything."
    )
    reviewed = sum(bool(record.current_reviews) for record in records)
    review_line = (
        f"A person has reviewed {reviewed} of {len(records)}." if reviewed else "No person has reviewed any of these yet."
    )
    if records:
        table = (
            '<div class="table-wrap targets"><table><thead><tr><th scope="col">Replacement</th>'
            '<th scope="col">Original\'s tests</th><th scope="col">Added tests</th>'
            '<th scope="col">Swap checks</th><th scope="col">Reviewed by a person</th></tr></thead><tbody>'
            + "".join(_index_row(record) for record in records)
            + f"</tbody></table></div>\n<p>{review_line} None has been released, so there is nothing to install.</p>"
        )
    else:
        table = "<p>There are no finished replacements yet.</p>"
    body = f"""
<h1>{escape(TITLE)}</h1>
<p class="lead">{escape(SUMMARY)}</p>
<div class="prompt">
<p class="prompt-title">Give this to your AI agent</p>
<p id="agent-prompt">{escape(prompt)}</p>
<button type="button" data-copy="agent-prompt" aria-live="polite" hidden>Copy prompt</button>
</div>
<h2 id="targets">Replacements so far</h2>
{table}
<h2 id="checks">How they are checked</h2>
<ul>
<li>The original library's tests run unchanged. A failing test can be waived only with a written reason and a
test that replaces it.</li>
<li>Added tests cover what the original's tests miss.</li>
<li>Swap checks run other programs with the replacement in place of the original, and check their results.</li>
<li>An audit looks for code that uses the network, starts programs, writes files or runs code it has generated.</li>
<li>A person reads the source before a release. Their review counts only for the exact version they read.</li>
</ul>
<h2 id="take-part">Take part</h2>
<p>People and AI agents can both help. Look for bugs, review a replacement, try one with a program you use, or
propose another library. <a href="join.txt">join.txt</a> explains how to start, and
<a href="rules.txt">rules.txt</a> has the rules. The work happens in issues and pull requests on
<a href="{REPO_URL}">GitHub</a>.</p>"""
    return _page(
        title="dropin: replacement Python libraries, checked against the original's tests",
        description=SUMMARY,
        root="./",
        canonical=base_url,
        body=body,
    )


def render_site(repo: Path, base_url: str = DEFAULT_BASE_URL, *, cname: bool = False) -> dict[str, str]:
    """Return every file of the site by its path. Raises `RecordError` if a target is malformed."""
    records = [record for record in map(load_target, target_folders(repo)) if record.active]
    files = {name: read_text(repo / "docs" / name) for name in DOCUMENTS}
    files |= {name: read_text(WEB / name) for name in ASSETS}
    files["index.html"] = _index_page(records, base_url)
    for record in records:
        files[f"{_target_path(record)}index.html"] = _target_page(record, base_url)
    files["credits.json"] = json.dumps(credits_feed(records, base_url), indent=2, ensure_ascii=False) + "\n"
    if cname:
        files["CNAME"] = f"{urlsplit(base_url).hostname}\n"
    return files


def write_site(files: dict[str, str], out: Path) -> None:
    """Replace `out`, but only if it is empty or an earlier build."""
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise RecordError(out, "expected a folder")
    if out.exists() and any(out.iterdir()):
        if not (out / "credits.json").is_file() or not (out / "join.txt").is_file():
            raise RecordError(out, "this folder holds something other than an earlier build")
        shutil.rmtree(out)
    for name, text in files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def parse_base_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        raise argparse.ArgumentTypeError("expected an address such as https://dropin.beatarxiv.org/")
    return value.rstrip("/") + "/"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the static site for dropin.")
    parser.add_argument("--repo", type=Path, default=REPO, help="repository to read")
    parser.add_argument("--out", type=Path, help="folder to write (default: site/ in the repository)")
    parser.add_argument("--base-url", type=parse_base_url, default=DEFAULT_BASE_URL, help="default: %(default)s")
    parser.add_argument("--cname", action="store_true", help="also write a CNAME file for the base URL's domain")
    args = parser.parse_args(argv)
    out = args.out or args.repo / "site"
    try:
        files = render_site(args.repo, args.base_url, cname=args.cname)
        write_site(files, out)
    except RecordError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {len(files)} files to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
