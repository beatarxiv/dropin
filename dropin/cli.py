"""Command-line interface for dropin."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .swap import (
    SWAP_UNEXERCISED_EXIT_CODE,
    SwapVerdict,
    parse_swap_spec,
    run_with_swap,
)
from .targets import activate_target, scaffold_target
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
    created = scaffold_target(
        args.name,
        source=args.source,
        from_kolmolib=args.from_kolmolib,
        targets_root=Path(args.targets_dir),
        activate=args.activate,
    )
    print(created)
    return 0


def _cmd_activate(args: argparse.Namespace) -> int:
    spec = activate_target(Path(args.target_dir))
    print(f"{spec.name}: {spec.status.value}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dropin",
        description="Vetted, interchangeable drop-in replacements via public-contract TDD, harmlessness auditing, and transparent module swapping.",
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

    p_target = sub.add_parser("target", help="Scaffold a new draft target directory under targets/<name>/.")
    p_target.add_argument("name", help="Target slug (letters, digits, '-' or '_').")
    p_target.add_argument("--source", required=True, help="Source path or URL for the target library.")
    p_target.add_argument(
        "--from-kolmolib",
        dest="from_kolmolib",
        default=None,
        help="Optional kolmolib library id for provenance backlinking.",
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
    except (ValueError, FileNotFoundError, FileExistsError, ModuleNotFoundError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
