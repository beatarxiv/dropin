"""Export verified targets as installable packages inside a release repository.

``export_target`` writes this layout under its output directory::

    INDEX.json                 dropin-packages-index/1, one entry per package
    packages/<distribution>/
        src/                   the vetted source tree
        pyproject.toml, README.md, LICENSE*, NOTICE*
        VETTING.json           audit receipt for the src/ beside it
        STATUS.json            verification report from this export
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import keyword
import os
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .local_paths import HOME_DIR_RE, scrub_local_paths
from .targets import (
    DROPIN_REPO_URL,
    MAINTAINER_EMAIL,
    MAINTAINER_NAME,
    TargetSpec,
    TargetStatus,
    load_target_spec,
    render_target_pyproject,
)
from .verify import VerifyReport, verify_target
from .vetting import (
    VettingReceipt,
    audit_harmlessness,
    compute_tree_sha256,
    is_generated_dir,
    load_vetting_receipt,
)

PACKAGES_INDEX_SCHEMA = "dropin-packages-index/1"
DEFAULT_PACKAGES_REPO_URL = "https://github.com/beatarxiv/dropin-packages.git"
UNPINNED_REF = "<pinned-sha>"

_LICENSE_PREFIXES = ("LICENSE", "LICENCE", "COPYING")
_DISTRIBUTION_NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


class ExportFailureReason(str, Enum):
    INVALID_TARGET_METADATA = "invalid_target_metadata"
    TARGET_NOT_ACTIVE = "target_not_active"
    INVALID_PACKAGE_NAME = "invalid_package_name"
    INVALID_IMPORT_NAME = "invalid_import_name"
    MISSING_VETTING_RECEIPT = "missing_vetting_receipt"
    INVALID_VETTING_RECEIPT = "invalid_vetting_receipt"
    VETTING_NOT_PASSED = "vetting_not_passed"
    TREE_DIGEST_MISMATCH = "tree_digest_mismatch"
    INVALID_SOURCE_LAYOUT = "invalid_source_layout"
    MISSING_LICENSE = "missing_license"
    INVALID_CONSUMER_REPORT = "invalid_consumer_report"
    OUTPUT_CONFLICT = "output_conflict"
    INVALID_INDEX = "invalid_index"
    VERIFICATION_FAILED = "verification_failed"
    IMPORT_REWRITE_FAILED = "import_rewrite_failed"
    HARMLESSNESS_AUDIT_FAILED = "harmlessness_audit_failed"
    LOCAL_PATH_LEAK = "local_path_leak"


class ExportError(Exception):
    """An export was refused. ``reason`` says why; existing output is left as it was."""

    def __init__(self, reason: ExportFailureReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ExportIndexEntry:
    """One package in ``INDEX.json``.

    ``tree_sha256`` is the tree the receipt vetted and ``exported_tree_sha256`` the tree that
    ships. They differ only when the import name was changed.
    """

    target: str
    package_name: str
    import_name: str
    original_import_name: str
    version: str
    upstream_version: str | None
    upstream_source: str
    license: str | None
    policy_version: str
    tree_sha256: str
    exported_tree_sha256: str
    subdirectory: str
    pinned_ref: str
    install_command: str
    exported_at_utc: str


@dataclass(frozen=True)
class ExportResult:
    entry: ExportIndexEntry
    package_dir: Path
    index_path: Path
    files_written: tuple[str, ...]
    verify_report: VerifyReport

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self.entry),
            "package_dir": str(self.package_dir),
            "index_path": str(self.index_path),
            "files_written": list(self.files_written),
            "verify_passed": self.verify_report.passed,
            "swap_checks_skipped": self.verify_report.swap_checks_skipped,
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent) + "\n"


def _load_active_spec(root: Path) -> TargetSpec:
    try:
        spec = load_target_spec(root)
    except (FileNotFoundError, ValueError) as exc:
        raise ExportError(ExportFailureReason.INVALID_TARGET_METADATA, str(exc)) from exc
    if spec.status is not TargetStatus.ACTIVE:
        raise ExportError(
            ExportFailureReason.TARGET_NOT_ACTIVE,
            f"target {spec.name!r} is {spec.status.value!r}; activate it before exporting",
        )
    return spec


def _resolve_names(
    spec: TargetSpec, package_name: str | None, import_name: str | None
) -> tuple[str, str]:
    """Return (distribution name, import name), keeping both of upstream's names when that can work."""
    if import_name is None:
        shadowed = spec.package_name in sys.stdlib_module_names
        import_name = f"dropin_{spec.package_name}" if shadowed else spec.package_name
    if not import_name.isidentifier() or keyword.iskeyword(import_name):
        raise ExportError(
            ExportFailureReason.INVALID_IMPORT_NAME, f"invalid import name: {import_name!r}"
        )
    if import_name in sys.stdlib_module_names:
        raise ExportError(
            ExportFailureReason.INVALID_IMPORT_NAME,
            f"Python would import its own {import_name!r} instead of an installed package",
        )
    if package_name is None:
        # Two distributions that own the same files overwrite each other, so a package that keeps
        # the import name takes upstream's distribution name too.
        package_name = spec.name if import_name == spec.package_name else f"dropin-{spec.name}"
    if not _DISTRIBUTION_NAME_RE.fullmatch(package_name):
        raise ExportError(
            ExportFailureReason.INVALID_PACKAGE_NAME,
            f"invalid distribution name: {package_name!r}",
        )
    return package_name, import_name


def _load_passing_receipt(root: Path) -> VettingReceipt:
    path = root / "vetting.json"
    try:
        receipt = load_vetting_receipt(path)
    except FileNotFoundError as exc:
        raise ExportError(
            ExportFailureReason.MISSING_VETTING_RECEIPT,
            f"{path} not found; run `dropin verify --write-vetting` after reviewing the source",
        ) from exc
    except ValueError as exc:
        raise ExportError(
            ExportFailureReason.INVALID_VETTING_RECEIPT, f"{path}: {exc}"
        ) from exc
    if not receipt.passed:
        raise ExportError(
            ExportFailureReason.VETTING_NOT_PASSED,
            f"{path} records {receipt.finding_count} finding(s)",
        )
    return receipt


def _require_vetted_tree(src_dir: Path, receipt: VettingReceipt) -> None:
    live = compute_tree_sha256(src_dir)
    if live != receipt.tree_sha256:
        raise ExportError(
            ExportFailureReason.TREE_DIGEST_MISMATCH,
            f"{src_dir} has digest {live}, but the receipt vetted {receipt.tree_sha256}",
        )


def _locate_source(src_dir: Path, package_name: str) -> Path:
    """Return ``src/<package_name>/`` or ``src/<package_name>.py``, the only entry allowed there."""
    entries = [
        entry
        for entry in src_dir.iterdir()
        if not (is_generated_dir(entry.name, at_root=True) and entry.is_dir())
    ]
    package, module = src_dir / package_name, src_dir / f"{package_name}.py"
    if entries == [package] and (package / "__init__.py").is_file():
        return package
    if entries == [module] and module.is_file():
        return module
    raise ExportError(
        ExportFailureReason.INVALID_SOURCE_LAYOUT,
        f"{src_dir} must hold only {package_name}/ (with __init__.py) or {package_name}.py; "
        f"found {sorted(entry.name for entry in entries)}",
    )


def _find_notices(root: Path) -> list[Path]:
    """Return the target's license and notice files. A license is required and never written here."""
    notices = sorted(
        path
        for path in root.iterdir()
        if path.name.upper().startswith((*_LICENSE_PREFIXES, "NOTICE"))
        and path.is_file()
        and not path.is_symlink()
        and path.stat().st_size > 0
    )
    if not any(path.name.upper().startswith(_LICENSE_PREFIXES) for path in notices):
        raise ExportError(
            ExportFailureReason.MISSING_LICENSE,
            f"{root} has no LICENSE file; copy upstream's license text there verbatim",
        )
    return notices


def _load_consumer_report(root: Path) -> dict[str, Any] | None:
    path = root / "consumer_results.json"
    if not path.is_file():
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ExportError(ExportFailureReason.INVALID_CONSUMER_REPORT, f"{path}: {exc}") from exc
    if not isinstance(report, dict):
        raise ExportError(
            ExportFailureReason.INVALID_CONSUMER_REPORT, f"{path} must hold a JSON object"
        )
    return report


def _require_replaceable(package_dir: Path) -> None:
    """Only a package this exporter wrote may be replaced. Its receipt identifies it."""
    if not os.path.lexists(package_dir):
        return
    try:
        load_vetting_receipt(package_dir / "VETTING.json")
    except (OSError, ValueError) as exc:
        raise ExportError(
            ExportFailureReason.OUTPUT_CONFLICT,
            f"{package_dir} exists and was not written by dropin export; move it away first",
        ) from exc


def _load_index(index_path: Path) -> dict[str, ExportIndexEntry]:
    if not os.path.lexists(index_path):
        return {}
    try:
        raw = json.loads(index_path.read_text(encoding="utf-8"))
        if raw["schema"] != PACKAGES_INDEX_SCHEMA:
            raise ValueError(f"unsupported schema {raw['schema']!r}")
        entries = [ExportIndexEntry(**item) for item in raw["packages"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ExportError(
            ExportFailureReason.INVALID_INDEX,
            f"{index_path} is not a valid {PACKAGES_INDEX_SCHEMA} index ({exc!r}); "
            "repair or remove it first",
        ) from exc
    return {entry.package_name: entry for entry in entries}


def _write_index(
    index_path: Path, entries: dict[str, ExportIndexEntry], *, packages_repo_url: str, updated_at: str
) -> None:
    payload = {
        "schema": PACKAGES_INDEX_SCHEMA,
        "packages_repo_url": packages_repo_url,
        "updated_at_utc": updated_at,
        "packages": [asdict(entries[name]) for name in sorted(entries)],
    }
    partial = index_path.with_name(".INDEX.json.partial")
    partial.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    partial.replace(index_path)


def _require_no_local_paths(package_dir: Path, target_root: Path) -> None:
    """Refuse files copied verbatim that name this machine's paths. Scrubbing would alter them."""
    needles = [str(target_root)]
    home = os.path.expanduser("~")
    if HOME_DIR_RE.fullmatch(home):
        needles.append(home)
    for path in sorted(package_dir.rglob("*")):
        if path.is_file() and any(needle.encode() in path.read_bytes() for needle in needles):
            raise ExportError(
                ExportFailureReason.LOCAL_PATH_LEAK,
                f"{path.relative_to(package_dir)} contains a path from this machine",
            )


def _copy_vetted_files(src_dir: Path, dest: Path) -> None:
    """Copy what the digest covers, without file modes."""

    def ignore(directory: str, names: list[str]) -> set[str]:
        at_root = Path(directory) == src_dir
        return {
            name
            for name in names
            if is_generated_dir(name, at_root=at_root) and Path(directory, name).is_dir()
        }

    shutil.copytree(src_dir, dest, ignore=ignore, copy_function=shutil.copyfile)


def _rewrite_self_imports(source: bytes, old: str, new: str) -> bytes:
    """Point absolute imports of ``old`` at ``new``, changing no bytes outside those imports."""
    line_starts = [0]
    for line in source.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line))
    from_old = re.compile(rb"from(?:[ \t\f]|\\(?:\r\n|\r|\n))+(" + re.escape(old.encode()) + rb")")

    splices: list[tuple[int, int, str]] = []
    for node in ast.walk(ast.parse(source.decode("utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] != old:
                    continue
                renamed = new + alias.name[len(old):]
                if alias.asname is not None:
                    text = f"{renamed} as {alias.asname}"
                elif renamed == new:
                    text = f"{new} as {old}"
                else:
                    # `import old.sub` loads the submodule and binds `old`, so do both.
                    text = f"{renamed}, {new} as {old}"
                splices.append((
                    line_starts[alias.lineno - 1] + alias.col_offset,
                    line_starts[alias.end_lineno - 1] + alias.end_col_offset,
                    text,
                ))
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module.split(".")[0] == old
        ):
            match = from_old.match(source, line_starts[node.lineno - 1] + node.col_offset)
            if match is None:
                raise SyntaxError(f"cannot locate {node.module!r} in the import on line {node.lineno}")
            splices.append((match.start(1), match.end(1), new))

    for start, end, text in sorted(splices, reverse=True):
        source = source[:start] + text.encode() + source[end:]
    return source


def _rename_package(source: Path, old: str, new: str) -> Path:
    """Rename a staged package or module and its imports of itself. Return the new path."""
    renamed = source.rename(source.with_name(f"{new}{source.suffix}"))
    for path in [renamed, *sorted(renamed.rglob("*"))]:
        if path.suffix not in {".py", ".pyi"} or not path.is_file():
            continue
        try:
            path.write_bytes(_rewrite_self_imports(path.read_bytes(), old, new))
        except (SyntaxError, UnicodeDecodeError) as exc:
            raise ExportError(
                ExportFailureReason.IMPORT_REWRITE_FAILED,
                f"cannot rewrite imports of {old!r} in {path.relative_to(renamed.parent)}: {exc}",
            ) from exc
    return renamed


def _render_readme(
    spec: TargetSpec,
    entry: ExportIndexEntry,
    report: VerifyReport,
    *,
    target_folder: str,
    source_name: str,
    notice_names: list[str],
    consumer_report: dict[str, Any] | None,
) -> str:
    original, shipped = entry.original_import_name, entry.import_name
    version = f" {spec.upstream_version}" if spec.upstream_version else ""
    uses_upstream_name = spec.uses_upstream_name(entry.package_name)

    role = f"pure-Python drop-in replacement for `{original}`{version}, with no runtime dependencies"
    if uses_upstream_name:
        intro = f"**This is not the official `{entry.package_name}` package.** It is a {role}."
    else:
        intro = f"A {role}."
    intro += (
        f" It comes from [dropin]({DROPIN_REPO_URL}), which makes such replacements and checks them "
        "against the original's own tests."
    )
    folder_url = f"{DROPIN_REPO_URL}/tree/main/targets/{quote(target_folder)}"
    folder_note = (
        f"Before you rely on it, look in [its folder in dropin]({folder_url}) for the changes from "
        "the original, the known differences and the source reviews (`reviews.json`)."
    )

    if entry.pinned_ref == UNPINNED_REF:
        install_note = f"Replace `{UNPINNED_REF}` with the commit or tag you want:"
    else:
        install_note = "This installs the pinned revision:"
    if uses_upstream_name:
        install_note = (
            "Install it from Git only. On PyPI, this name belongs to the official package. "
            + install_note
        )

    shipped_src = f"/path/to/dropin-packages/{entry.subdirectory}/src"
    if shipped == original:
        import_note = (
            f"The import name is `{original}`, the same as upstream, so your imports stay the "
            "same. "
        )
        if uses_upstream_name:
            import_note += (
                "The package name is upstream's too, so pip puts this package in place of the "
                "official one and keeps it when you install something that depends on "
                f"`{entry.package_name}`. In `pip list`, the version `{entry.version}` tells you "
                "which one you have. Upgrading to a newer version, or installing something that needs "
                "one, brings the official package back. To go back yourself, run "
                f"`pip uninstall {entry.package_name}` and then `pip install {entry.package_name}`."
            )
        else:
            import_note += (
                "pip treats this as a separate distribution, so uninstall upstream first. If you "
                "later install something that depends on upstream, pip brings upstream back and "
                "overwrites these files. When that happens, uninstall both and install this "
                "package again."
            )
        import_line = f"import {original}"
        swap_note = (
            "To try it on an existing project without installing it, use `dropin swap`. Run this from "
            "a checkout of dropin:"
        )
        replacement = f"{shipped_src}/{source_name}"
    else:
        if original in sys.stdlib_module_names:
            import_note = (
                f"The import name is `{shipped}`. Python finds its own `{original}` before any "
                "installed package, so this one needs a different name."
            )
        else:
            import_note = (
                f"The import name is `{shipped}`, so this package can be installed beside "
                f"upstream `{original}`."
            )
        import_line = f"import {shipped} as {original}"
        swap_note = (
            "To run existing code against it without editing imports, install it and use "
            "`dropin swap`. Run this from a checkout of dropin:"
        )
        replacement = shipped

    provenance = [
        f"- Upstream source: {entry.upstream_source}",
        f"- Upstream version: {spec.upstream_version or 'not recorded'}",
        f"- License: {spec.license or 'see the files listed below'}",
    ]
    if spec.oracle != spec.source:
        provenance.append(f"- Behavior checked against: {spec.oracle}")
    if spec.kenosis_url is not None:
        provenance.append(f"- Kenosis library: [`{spec.from_kenosis}`]({spec.kenosis_url})")

    upstream, added = report.upstream, report.added
    added_line = f"{added.passed} of {added.total} passed" if added.total else "none"
    if added.skipped:
        added_line += f", {added.skipped} skipped"
    upstream_line = f"{upstream.unmodified_passed} of {upstream.total} passed"
    if upstream.skipped:
        upstream_line += f", {upstream.skipped} skipped"
    upstream_line += f", {len(upstream.waived_failed)} waived"
    if report.swap_checks_skipped:
        swap_line = "skipped for this export"
    elif not report.swap_checks:
        swap_line = "none configured"
    else:
        names = ", ".join(f"`{check.name}`" for check in report.swap_checks)
        passed = sum(check.passed for check in report.swap_checks)
        swap_line = f"{passed} of {len(report.swap_checks)} passed ({names})"
    checks = [
        f"- Static audit (`{report.harmlessness_profile}` profile, `{entry.policy_version}`): "
        f"{report.vetting.finding_count} findings",
        f"- Upstream tests: {upstream_line}",
        f"- Added tests: {added_line}",
        f"- Downstream swap checks: {swap_line}",
        f"- Digest of the vetted source tree: `{entry.tree_sha256}`",
    ]
    if entry.exported_tree_sha256 == entry.tree_sha256:
        digest_note = "`src/` is that exact tree."
    else:
        checks.append(f"- Digest of `src/` in this package: `{entry.exported_tree_sha256}`")
        digest_note = (
            "The digests differ because the import name changed. Only the package's name and its "
            "imports of itself were rewritten, and the result was audited again with 0 findings."
        )

    files = ["- `VETTING.json`: audit receipt for `src/`"]
    if entry.exported_tree_sha256 != entry.tree_sha256:
        files.append("- `VETTING.original.json`: receipt for the tree before the name changed")
    files.append("- `STATUS.json`: full verification report from this export")
    if consumer_report is not None:
        measured = consumer_report.get("candidate_tree_sha256")
        scope = (
            "the vetted tree"
            if measured == entry.tree_sha256
            else f"another tree (`{measured or 'not stated'}`)"
        )
        files.append(f"- `CONSUMER_REPORT.json`: downstream and benchmark results for {scope}")
    files += [f"- `{name}`: copied verbatim from the target" for name in notice_names]

    return "\n".join([
        f"# {entry.package_name}",
        "",
        intro,
        "",
        folder_note,
        "",
        "## Install",
        "",
        install_note,
        "",
        "```sh",
        entry.install_command,
        "```",
        "",
        import_note,
        "",
        "```python",
        import_line,
        "```",
        "",
        swap_note,
        "",
        "```sh",
        f"python3 -m dropin swap {original}={replacement} -- pytest -q /path/to/your/project",
        "```",
        "",
        "## Provenance",
        "",
        *provenance,
        "",
        "## Checks",
        "",
        *checks,
        "",
        f"{digest_note} To recompute it, run `python3 -m dropin audit {shipped_src}` from a "
        "checkout of dropin. The audit is static, so read the source before you rely on it.",
        "",
        "## Files",
        "",
        *files,
        "",
        f"Maintained by {MAINTAINER_NAME} (`{MAINTAINER_EMAIL}`).",
        "",
    ])


def export_target(
    target_dir: Path | str,
    out_dir: Path | str,
    *,
    package_name: str | None = None,
    import_name: str | None = None,
    packages_repo_url: str = DEFAULT_PACKAGES_REPO_URL,
    pinned_ref: str = UNPINNED_REF,
    skip_swap: bool = False,
) -> ExportResult:
    """Verify an active target, then write it to ``<out_dir>/packages/`` and index it.

    The import name stays the original one, so callers find the package and its digest matches the
    vetted tree. Standard library replacements become ``dropin_<module>`` instead, because Python
    would never import an installed copy. ``import_name`` overrides either choice.

    A package that keeps the import name also takes upstream's distribution name, so that pip lets
    it satisfy a dependency on upstream. Any other package is named ``dropin-<target>``.
    ``package_name`` overrides either choice. The version is upstream's, then ``+dropin`` and the
    start of the exported tree's digest, so it changes whenever the code does.

    Raises ``ExportError`` with a typed ``reason`` when any check fails.
    """
    root = Path(target_dir).resolve()
    out_root = Path(out_dir).resolve()

    # Cheap checks first. Running the target's tests is the slow part.
    spec = _load_active_spec(root)
    distribution, shipped_name = _resolve_names(spec, package_name, import_name)
    receipt = _load_passing_receipt(root)
    src_dir = root / "src"
    if not src_dir.is_dir():
        raise ExportError(ExportFailureReason.INVALID_SOURCE_LAYOUT, f"{src_dir} not found")
    _require_vetted_tree(src_dir, receipt)
    source = _locate_source(src_dir, spec.package_name)
    notices = _find_notices(root)
    consumer_report = _load_consumer_report(root)
    package_dir = out_root / "packages" / distribution
    index_path = out_root / "INDEX.json"
    _require_replaceable(package_dir)
    _load_index(index_path)

    report = verify_target(root, skip_swap=skip_swap)
    if not report.passed:
        raise ExportError(
            ExportFailureReason.VERIFICATION_FAILED,
            f"target {spec.name!r} failed verification: {'; '.join(report.failure_reasons)}",
        )

    def scrub(text: str) -> str:
        return scrub_local_paths(text, target_root=root, target_name=spec.name)

    package_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=package_dir.parent) as tmp:
        staged = Path(tmp) / "new"
        staged_src = staged / "src"
        _copy_vetted_files(src_dir, staged_src)
        # The target's own tests just ran, so check the copy rather than trust the earlier digest.
        _require_vetted_tree(staged_src, receipt)

        staged_source = staged_src / source.name
        shipped_receipt = receipt
        if shipped_name != spec.package_name:
            staged_source = _rename_package(staged_source, spec.package_name, shipped_name)
            allowed = report.vetting.allowed_imports
            audit = audit_harmlessness(
                staged_src,
                allowed_imports=None
                if allowed is None
                else {shipped_name if name == spec.package_name else name for name in allowed},
            )
            if not audit.passed:
                raise ExportError(
                    ExportFailureReason.HARMLESSNESS_AUDIT_FAILED,
                    f"audit after renaming to {shipped_name!r} found: "
                    + "; ".join(f"{f.path}:{f.line} {f.detail}" for f in audit.findings[:5]),
                )
            shipped_receipt = audit.to_receipt(
                auditor="dropin.export",
                notes=f"Import name changed from {spec.package_name} to {shipped_name} after "
                f"{receipt.auditor} vetted tree {receipt.tree_sha256}.",
            )

        subdirectory = f"packages/{distribution}"
        exported_at = dt.datetime.now(dt.timezone.utc).isoformat()
        entry = ExportIndexEntry(
            target=spec.name,
            package_name=distribution,
            import_name=shipped_name,
            original_import_name=spec.package_name,
            version=spec.package_version(shipped_receipt.tree_sha256),
            upstream_version=spec.upstream_version,
            upstream_source=scrub(spec.source),
            license=spec.license,
            policy_version=report.vetting.policy_version,
            tree_sha256=receipt.tree_sha256,
            exported_tree_sha256=shipped_receipt.tree_sha256,
            subdirectory=subdirectory,
            pinned_ref=pinned_ref,
            install_command=(
                f'pip install "git+{packages_repo_url}@{pinned_ref}#subdirectory={subdirectory}"'
            ),
            exported_at_utc=exported_at,
        )

        notice_names = [path.name for path in notices]
        documents = {"VETTING.json": shipped_receipt.to_dict(), "STATUS.json": report.to_dict()}
        if shipped_receipt is not receipt:
            documents["VETTING.original.json"] = receipt.to_dict()
        if consumer_report is not None:
            documents["CONSUMER_REPORT.json"] = consumer_report
        generated = {
            "pyproject.toml": render_target_pyproject(
                spec,
                distribution_name=distribution,
                import_name=shipped_name,
                version=entry.version,
                single_module=staged_source.is_file(),
                data_files=sorted(
                    path.relative_to(staged_source).as_posix()
                    for path in staged_source.rglob("*")
                    if path.is_file() and path.suffix != ".py"
                ),
                license_files=notice_names,
                repository_url=packages_repo_url,
                with_tests=False,
            ),
            "README.md": _render_readme(
                spec,
                entry,
                report,
                target_folder=root.name,
                source_name=source.name,
                notice_names=notice_names,
                consumer_report=consumer_report,
            ),
            # Unescaped, so that scrubbing also sees non-ASCII paths.
            **{
                name: json.dumps(document, indent=2, ensure_ascii=False) + "\n"
                for name, document in documents.items()
            },
        }
        for name, text in generated.items():
            (staged / name).write_text(scrub(text), encoding="utf-8")
        for path in notices:
            shutil.copyfile(path, staged / path.name)
        _require_no_local_paths(staged, root)

        if os.path.lexists(package_dir):
            package_dir.rename(Path(tmp) / "old")
        staged.rename(package_dir)

    # Read the index again, since another export may have updated it while the tests ran.
    entries = _load_index(index_path)
    entries[distribution] = entry
    _write_index(
        index_path, entries, packages_repo_url=packages_repo_url, updated_at=exported_at
    )
    return ExportResult(
        entry=entry,
        package_dir=package_dir,
        index_path=index_path,
        files_written=tuple(
            sorted(
                path.relative_to(package_dir).as_posix()
                for path in package_dir.rglob("*")
                if path.is_file()
            )
        ),
        verify_report=report,
    )
