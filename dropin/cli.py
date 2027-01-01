"""Command-line interface for dropin."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .export import DEFAULT_PACKAGES_REPO_URL, UNPINNED_REF, ExportError, export_target
from .swap import (
    SWAP_UNEXERCISED_EXIT_CODE,
    SwapVerdict,
    parse_swap_spec,
    run_with_swap,
)
from .targets import activate_target, scaffold_target
from .verify import verify_target
from .vetting import audit_harmlessness


def _parse_allow_imports(values: list[str] | None) -> set[str] | None:
    if not values:
        return None
    allowed: set[str] = set()
    for raw in values:
        for item in raw.split(","):
            name = item.strip()
            if name:
                allowed.add(name)
    return allowed


def _cmd_audit(args: argparse.Namespace) -> int:
    allowed = _parse_allow_imports(args.allow_imports)
    report = audit_harmlessness(Path(args.path), allowed_imports=allowed)
    receipt = report.to_receipt(auditor=args.auditor, notes=args.note)

    if args.receipt:
        out_path = Path(args.receipt)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(receipt.to_json(), encoding="utf-8")

    if args.json:
        sys.stdout.write(receipt.to_json())
    else:
        status = "PASS" if report.passed else "FAIL"
        print(f"status: {status}")
        print(f"harmlessness_profile: {report.harmlessness_profile}")
        print(f"policy_version: {report.policy_version}")
        print(f"root: {report.root}")
        print(f"tree_sha256: {report.tree_sha256}")
        print(f"files_scanned: {len(report.files_scanned)}")
        print(f"findings: {len(report.findings)}")
        for finding in report.findings:
            print(
                f"  - [{finding.category.value}] {finding.path}:{finding.line} "
                f"{finding.symbol}: {finding.detail}"
            )
    return 0 if report.passed else 1


def _cmd_swap(raw_args: list[str]) -> int:
    if "--" not in raw_args:
        sys.stderr.write(
            "usage: dropin swap <orig>=<replacement> [...] -- <command...>\n"
            "error: missing '--' separator before command\n"
        )
        return 2

    sep_index = raw_args.index("--")
    mapping_tokens = raw_args[:sep_index]
    command = raw_args[sep_index + 1:]

    if not mapping_tokens:
        sys.stderr.write("error: at least one <orig>=<replacement> mapping is required\n")
        return 2
    if not command:
        sys.stderr.write("error: command after '--' must not be empty\n")
        return 2

    mappings: dict[str, str] = {}
    for token in mapping_tokens:
        orig, repl = parse_swap_spec(token)
        mappings[orig] = repl

    result = run_with_swap(mappings, command)
    if result.verdict == SwapVerdict.EXERCISED:
        return 0
    if result.verdict == SwapVerdict.UNEXERCISED:
        sys.stderr.write(
            f"error: swap unexercised (hook_loaded={result.hook_loaded}, "
            f"unexercised={list(result.unexercised_modules)})\n"
        )
        return SWAP_UNEXERCISED_EXIT_CODE
    return result.exit_code if result.exit_code != 0 else 1


def _cmd_target(args: argparse.Namespace) -> int:
    allowed = _parse_allow_imports(args.allow_imports)
    created = scaffold_target(
        args.name,
        source=args.source,
        package_name=args.package_name,
        oracle=args.oracle,
        upstream_version=args.upstream_version,
        license=args.license,
        allowed_imports=allowed,
        from_kenosis=args.from_kenosis,
        targets_root=Path(args.targets_dir),
        activate=args.activate,
    )
    print(created)
    return 0


def _cmd_activate(args: argparse.Namespace) -> int:
    spec = activate_target(Path(args.target_dir))
    print(f"{spec.name}: {spec.status.value}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    report = verify_target(
        Path(args.target_dir),
        skip_swap=args.skip_swap,
        write_vetting=args.write_vetting,
        write_status=args.write_status,
        auditor=args.auditor,
        notes=args.note,
    )
    if args.json:
        sys.stdout.write(report.to_json())
    else:
        status = "PASS" if report.passed else "FAIL"
        print(f"status: {status}")
        print(f"target: {report.target} (package={report.package_name}, profile={report.harmlessness_profile})")
        print(
            f"vetting: {'PASS' if report.vetting.passed else 'FAIL'} "
            f"(tree_sha256={report.vetting.tree_sha256}, findings={report.vetting.finding_count}, "
            f"receipt_present={report.vetting.receipt_present}, receipt_matches={report.vetting.receipt_matches})"
        )
        print(
            f"upstream: {report.upstream.unmodified_passed}/{report.upstream.total} unmodified passed, "
            f"skipped={report.upstream.skipped}, "
            f"waived={len(report.upstream.waived_failed)}, "
            f"unwaived={len(report.upstream.unwaived_failed)}, "
            f"invalid_waivers={len(report.upstream.invalid_waivers)}"
        )
        print(
            f"added: {report.added.passed}/{report.added.total} passed, "
            f"skipped={report.added.skipped}, failed={report.added.failed}, "
            f"errors={report.added.errors}"
        )
        if report.swap_checks_skipped:
            print("swap_checks: skipped")
        else:
            passed_swaps = sum(1 for item in report.swap_checks if item.passed)
            print(f"swap_checks: {passed_swaps}/{len(report.swap_checks)} passed")
        for reason in report.failure_reasons:
            print(f"  - {reason}")
    return 0 if report.passed else 1


def _cmd_export(args: argparse.Namespace) -> int:
    result = export_target(
        Path(args.target_dir),
        Path(args.out),
        package_name=args.package_name,
        import_name=args.import_name,
        packages_repo_url=args.packages_repo_url,
        pinned_ref=args.pinned_ref,
        skip_swap=args.skip_swap,
    )
    if args.json:
        sys.stdout.write(result.to_json())
    else:
        entry = result.entry
        print(f"exported: {entry.target} -> {result.package_dir}")
        print(f"import_name: {entry.import_name} (original: {entry.original_import_name})")
        print(f"tree_sha256: {entry.tree_sha256}")
        print(f"exported_tree_sha256: {entry.exported_tree_sha256}")
        if result.verify_report.swap_checks_skipped:
            print("swap_checks: skipped")
        print(f"index: {result.index_path}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dropin",
        description="Vetted, interchangeable drop-in replacements via public-contract TDD, pure harmlessness auditing, and transparent module swapping.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_audit = sub.add_parser("audit", help="Run static AST harmlessness checks and emit a tree digest.")
    p_audit.add_argument("path", help="Python file or directory tree to audit.")
    p_audit.add_argument(
        "--allow-imports",
        action="append",
        help="Optional comma-separated or repeated top-level import allowlist.",
    )
    p_audit.add_argument("--json", action="store_true", help="Emit a dropin-vetting/1 JSON receipt.")
    p_audit.add_argument("--receipt", help="Write the JSON receipt to this file path.")
    p_audit.add_argument("--auditor", default="dropin.vetting", help="Auditor identifier for receipt.")
    p_audit.add_argument("--note", default="", help="Optional review note for receipt.")

    p_swap = sub.add_parser(
        "swap",
        help="Run a command with transparent module swaps: swap <orig>=<repl> [...] -- <cmd...>",
    )
    p_swap.add_argument(
        "swap_args",
        nargs=argparse.REMAINDER,
        help="Swap mappings followed by '--' and the command to execute.",
    )

    p_target = sub.add_parser("target", help="Scaffold a new draft target package under targets/<name>/.")
    p_target.add_argument("name", help="Target slug (letters, digits, '-' or '_').")
    p_target.add_argument("--source", required=True, help="Source path or URL for the target library.")
    p_target.add_argument(
        "--package-name",
        default=None,
        help="Python import package name (defaults to target name with '-' -> '_').",
    )
    p_target.add_argument(
        "--oracle",
        default=None,
        help="Concrete behavioral oracle identifier or URL (defaults to --source).",
    )
    p_target.add_argument(
        "--upstream-version",
        default=None,
        help="Upstream release being replaced (PEP 440). The exported version is based on it.",
    )
    p_target.add_argument(
        "--license",
        default=None,
        help="Upstream license as an SPDX expression, such as MIT or PSF-2.0.",
    )
    p_target.add_argument(
        "--allow-imports",
        action="append",
        help="Optional comma-separated or repeated top-level import allowlist.",
    )
    p_target.add_argument(
        "--from-kenosis",
        default=None,
        help="Id of the Kenosis library this target starts from, such as statistics_core.",
    )
    p_target.add_argument(
        "--targets-dir",
        default="targets",
        help="Parent directory for targets (default: targets).",
    )
    p_target.add_argument(
        "--activate",
        action="store_true",
        help="Validate source existence and activate the target immediately.",
    )

    p_activate = sub.add_parser(
        "activate",
        help="Validate layout and source provenance to activate a draft target.",
    )
    p_activate.add_argument("target_dir", help="Path to target directory containing target.json.")

    p_verify = sub.add_parser(
        "verify",
        help="Run harmlessness audit, upstream/added pytest JUnit XML suites, waiver checks, and swap checks.",
    )
    p_verify.add_argument("target_dir", help="Path to target directory containing target.json.")
    p_verify.add_argument("--json", action="store_true", help="Emit a dropin-status/1 JSON report.")
    p_verify.add_argument(
        "--write-vetting",
        action="store_true",
        help="Write a fresh vetting.json receipt to the target directory.",
    )
    p_verify.add_argument(
        "--write-status",
        action="store_true",
        help="Write status.json (dropin-status/1) to the target directory.",
    )
    p_verify.add_argument(
        "--skip-swap",
        action="store_true",
        help="Skip configured swap_checks (e.g. when running offline).",
    )
    p_verify.add_argument("--auditor", default="dropin.verify", help="Auditor identifier for --write-vetting.")
    p_verify.add_argument("--note", default="", help="Optional review note for --write-vetting.")

    p_export = sub.add_parser(
        "export",
        help="Verify a target and write it as an installable package in a release repository.",
    )
    p_export.add_argument("target_dir", help="Path to target directory containing target.json and vetting.json.")
    p_export.add_argument(
        "--out",
        required=True,
        help="Release repository root; writes packages/<package-name>/ and INDEX.json there.",
    )
    p_export.add_argument(
        "--package-name",
        default=None,
        help="Distribution name (default: upstream's, or dropin-<target> if the import name changes).",
    )
    p_export.add_argument(
        "--import-name",
        default=None,
        help="Import name (default: the original, or dropin_<module> for standard library modules).",
    )
    p_export.add_argument(
        "--packages-repo-url",
        default=DEFAULT_PACKAGES_REPO_URL,
        help="Release repository URL used in the install command (default: %(default)s).",
    )
    p_export.add_argument(
        "--pinned-ref",
        default=UNPINNED_REF,
        help="Commit or tag used in the install command (default: the placeholder %(default)s).",
    )
    p_export.add_argument(
        "--skip-swap",
        action="store_true",
        help="Skip configured swap_checks. The exported README and STATUS.json say so.",
    )
    p_export.add_argument("--json", action="store_true", help="Emit export summary as JSON.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arg_list = list(sys.argv[1:] if argv is None else argv)
    # Handle `swap` before argparse so flags inside the child command after `--`
    # are never intercepted by argparse.
    if arg_list and arg_list[0] == "swap" and not any(
        flag in arg_list[1:2] for flag in ("-h", "--help")
    ):
        try:
            return _cmd_swap(arg_list[1:])
        except (ValueError, FileNotFoundError, ModuleNotFoundError) as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 2

    parser = _build_parser()
    args = parser.parse_args(arg_list)
    try:
        if args.subcommand == "audit":
            return _cmd_audit(args)
        if args.subcommand == "swap":
            return _cmd_swap(args.swap_args)
        if args.subcommand == "target":
            return _cmd_target(args)
        if args.subcommand == "activate":
            return _cmd_activate(args)
        if args.subcommand == "verify":
            return _cmd_verify(args)
        if args.subcommand == "export":
            return _cmd_export(args)
    except ExportError as exc:
        sys.stderr.write(f"error: [{exc.reason.value}] {exc}\n")
        return 2
    except (ValueError, FileNotFoundError, FileExistsError, ModuleNotFoundError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
