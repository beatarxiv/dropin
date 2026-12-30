"""Structured target verification: pure vetting, JUnit XML tests, waivers, and swap checks."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .local_paths import scrub_local_paths
from .swap import SwappedModuleInfo, SwapVerdict, run_with_swap
from .targets import (
    WAIVERS_SCHEMA,
    SwapCheckSpec,
    WaiverEntry,
    load_target_spec,
    resolve_target_test_dirs,
)
from .vetting import (
    VETTING_POLICY_VERSION,
    VettingFinding,
    audit_harmlessness,
    load_vetting_receipt,
)

STATUS_SCHEMA = "dropin-status/1"
_PYTEST_EXIT_NO_TESTS = 5


@dataclass(frozen=True)
class VettingCheckSummary:
    passed: bool
    harmlessness_profile: str
    policy_version: str
    tree_sha256: str
    files_scanned: tuple[str, ...]
    finding_count: int
    findings: tuple[VettingFinding, ...]
    allowed_imports: tuple[str, ...] | None
    receipt_present: bool
    receipt_matches: bool | None
    receipt_detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "harmlessness_profile": self.harmlessness_profile,
            "policy_version": self.policy_version,
            "tree_sha256": self.tree_sha256,
            "files_scanned": list(self.files_scanned),
            "finding_count": self.finding_count,
            "findings": [f.to_dict() for f in self.findings],
            "allowed_imports": list(self.allowed_imports) if self.allowed_imports is not None else None,
            "receipt_present": self.receipt_present,
            "receipt_matches": self.receipt_matches,
            "receipt_detail": self.receipt_detail,
        }


@dataclass(frozen=True)
class TestSuiteSummary:
    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    exit_code: int
    failed_tests: tuple[str, ...]
    error_tests: tuple[str, ...]
    skipped_tests: tuple[str, ...]
    all_test_ids: tuple[str, ...]
    ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "exit_code": self.exit_code,
            "failed_tests": list(self.failed_tests),
            "error_tests": list(self.error_tests),
            "skipped_tests": list(self.skipped_tests),
            "ok": self.ok,
        }


@dataclass(frozen=True)
class UpstreamTestSummary:
    total: int
    unmodified_passed: int
    failed: int
    errors: int
    skipped: int
    exit_code: int
    waived_failed: tuple[str, ...]
    unwaived_failed: tuple[str, ...]
    invalid_waivers: tuple[str, ...]
    unused_waivers: tuple[str, ...]
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "unmodified_passed": self.unmodified_passed,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "exit_code": self.exit_code,
            "waived_failed": list(self.waived_failed),
            "unwaived_failed": list(self.unwaived_failed),
            "invalid_waivers": list(self.invalid_waivers),
            "unused_waivers": list(self.unused_waivers),
            "passed": self.passed,
        }


@dataclass(frozen=True)
class SwapCheckReport:
    name: str
    passed: bool
    verdict: SwapVerdict
    exit_code: int
    hook_loaded: bool
    exercised_modules: tuple[str, ...]
    unexercised_modules: tuple[str, ...]
    swapped_modules: dict[str, SwappedModuleInfo]
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "verdict": self.verdict.value,
            "exit_code": self.exit_code,
            "hook_loaded": self.hook_loaded,
            "exercised_modules": list(self.exercised_modules),
            "unexercised_modules": list(self.unexercised_modules),
            "swapped_modules": {k: v.to_dict() for k, v in self.swapped_modules.items()},
            "detail": self.detail,
        }


@dataclass(frozen=True)
class VerifyReport:
    target: str
    package_name: str
    harmlessness_profile: str
    verified_at_utc: str
    passed: bool
    vetting: VettingCheckSummary
    upstream: UpstreamTestSummary
    added: TestSuiteSummary
    swap_checks: tuple[SwapCheckReport, ...]
    swap_checks_skipped: bool
    failure_reasons: tuple[str, ...]
    schema: str = STATUS_SCHEMA

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "target": self.target,
            "package_name": self.package_name,
            "harmlessness_profile": self.harmlessness_profile,
            "verified_at_utc": self.verified_at_utc,
            "passed": self.passed,
            "vetting": self.vetting.to_dict(),
            "upstream": self.upstream.to_dict(),
            "added": self.added.to_dict(),
            "swap_checks": [item.to_dict() for item in self.swap_checks],
            "swap_checks_skipped": self.swap_checks_skipped,
            "failure_reasons": list(self.failure_reasons),
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent) + "\n"


def _shm_dir() -> str | None:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return str(shm)
    return None


def _resolve_testcase_nodeid(
    testcase: ET.Element,
    *,
    target_dir: Path,
    suite_dir: Path,
) -> str:
    """Reconstruct a deterministic pytest nodeid from a JUnit XML ``<testcase>`` element."""
    name = testcase.attrib.get("name", "")
    classname = testcase.attrib.get("classname", "")
    file_attr = testcase.attrib.get("file")

    if file_attr:
        rel_file = Path(file_attr).as_posix()
        class_parts: list[str] = []
        if classname:
            stem = Path(file_attr).with_suffix("").as_posix().replace("/", ".")
            if classname.startswith(stem + "."):
                class_parts = classname[len(stem) + 1:].split(".")
        if class_parts:
            return f"{rel_file}::{'::'.join(class_parts)}::{name}"
        return f"{rel_file}::{name}"

    if not classname:
        return name

    parts = classname.split(".")
    for base in (target_dir, suite_dir):
        for idx in range(len(parts), 0, -1):
            candidate = (base / Path(*parts[:idx])).with_suffix(".py")
            if candidate.is_file():
                rel_posix = candidate.relative_to(target_dir).as_posix()
                class_parts = parts[idx:]
                if class_parts:
                    return f"{rel_posix}::{'::'.join(class_parts)}::{name}"
                return f"{rel_posix}::{name}"

    return f"{classname}::{name}"


def _parse_junit_xml(
    xml_path: Path,
    *,
    target_dir: Path,
    suite_dir: Path,
    exit_code: int,
    allow_empty: bool,
) -> TestSuiteSummary:
    if not xml_path.is_file():
        return TestSuiteSummary(
            total=0,
            passed=0,
            failed=0,
            errors=1 if exit_code != 0 else 0,
            skipped=0,
            exit_code=exit_code,
            failed_tests=(),
            error_tests=(f"{suite_dir.relative_to(target_dir).as_posix()}::<pytest-no-junitxml>",)
            if exit_code != 0
            else (),
            skipped_tests=(),
            all_test_ids=(),
            ok=(exit_code == 0 and allow_empty),
        )

    tree = ET.parse(xml_path)
    root = tree.getroot()
    all_ids: list[str] = []
    failed_tests: list[str] = []
    error_tests: list[str] = []
    skipped_tests: list[str] = []
    passed_count = 0

    for testcase in root.iter("testcase"):
        nodeid = _resolve_testcase_nodeid(testcase, target_dir=target_dir, suite_dir=suite_dir)
        all_ids.append(nodeid)
        if testcase.find("error") is not None:
            error_tests.append(nodeid)
        elif testcase.find("failure") is not None:
            failed_tests.append(nodeid)
        elif testcase.find("skipped") is not None:
            skipped_tests.append(nodeid)
        else:
            passed_count += 1

    total = len(all_ids)
    if total == 0 and exit_code == _PYTEST_EXIT_NO_TESTS:
        ok = allow_empty
    else:
        ok = (
            exit_code == 0
            and len(failed_tests) == 0
            and len(error_tests) == 0
            and (total > 0 or allow_empty)
        )

    return TestSuiteSummary(
        total=total,
        passed=passed_count,
        failed=len(failed_tests),
        errors=len(error_tests),
        skipped=len(skipped_tests),
        exit_code=exit_code,
        failed_tests=tuple(sorted(failed_tests)),
        error_tests=tuple(sorted(error_tests)),
        skipped_tests=tuple(sorted(skipped_tests)),
        all_test_ids=tuple(all_ids),
        ok=ok,
    )


def _run_pytest_suite(
    target_dir: Path,
    suite_dir: Path,
    *,
    tmp_dir: Path,
    label: str,
    allow_empty: bool,
) -> TestSuiteSummary:
    if not suite_dir.is_dir():
        return TestSuiteSummary(
            total=0,
            passed=0,
            failed=0,
            errors=0 if allow_empty else 1,
            skipped=0,
            exit_code=_PYTEST_EXIT_NO_TESTS,
            failed_tests=(),
            error_tests=() if allow_empty else (f"{label}::<missing-directory>",),
            skipped_tests=(),
            all_test_ids=(),
            ok=allow_empty,
        )

    xml_path = tmp_dir / f"{label}.xml"
    cache_dir = tmp_dir / f"pytest_cache_{label}"
    src_path = str((target_dir / "src").resolve())

    child_env = dict(os.environ)
    existing_pypath = child_env.get("PYTHONPATH", "")
    child_env["PYTHONPATH"] = (
        f"{src_path}{os.pathsep}{existing_pypath}" if existing_pypath else src_path
    )
    shm = _shm_dir()
    if shm is not None:
        child_env["TMPDIR"] = shm

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            f"cache_dir={cache_dir}",
            f"--junitxml={xml_path}",
            str(suite_dir),
        ],
        cwd=str(target_dir),
        env=child_env,
        capture_output=True,
        text=True,
        check=False,
    )
    return _parse_junit_xml(
        xml_path,
        target_dir=target_dir,
        suite_dir=suite_dir,
        exit_code=completed.returncode,
        allow_empty=allow_empty,
    )


def _parse_waivers_for_verify(waivers_path: Path) -> tuple[list[WaiverEntry], list[str]]:
    """Parse waivers.json into valid entries plus structured validation errors."""
    if not waivers_path.is_file():
        return ([], ["missing required waivers.json"])
    try:
        raw = json.loads(waivers_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return ([], [f"invalid JSON in waivers.json: {exc}"])

    if isinstance(raw, list):
        raw_items = raw
    elif isinstance(raw, dict):
        if raw.get("schema") != WAIVERS_SCHEMA:
            return (
                [],
                [f"unsupported waivers schema: {raw.get('schema')!r} (expected {WAIVERS_SCHEMA!r})"],
            )
        if not isinstance(raw.get("waivers"), list):
            return ([], ["waivers.json 'waivers' field must be a list"])
        raw_items = raw["waivers"]
    else:
        return ([], ["waivers.json must be a JSON object or legacy list"])

    valid_entries: list[WaiverEntry] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append(f"waiver[{idx}] must be a JSON object")
            continue
        try:
            entry = WaiverEntry.from_dict(item)
        except ValueError as exc:
            tid = item.get("test_id", f"index:{idx}")
            errors.append(f"waiver {tid!r} invalid: {exc}")
            continue
        if entry.test_id in seen_ids:
            errors.append(f"duplicate waiver for test_id {entry.test_id!r}")
            continue
        seen_ids.add(entry.test_id)
        valid_entries.append(entry)
    return (valid_entries, errors)


def _replacement_exists(
    replacement: str,
    *,
    target_dir: Path,
    added_summary: TestSuiteSummary,
) -> bool:
    added_ids = set(added_summary.all_test_ids)
    added_bad = set(added_summary.failed_tests) | set(added_summary.error_tests)
    if replacement in added_ids:
        return replacement not in added_bad
    if "::" not in replacement:
        candidate = target_dir / replacement
        if candidate.is_file():
            rel_posix = candidate.relative_to(target_dir).as_posix()
            return not any(bad.startswith(rel_posix + "::") for bad in added_bad)
    return False


def _evaluate_upstream_with_waivers(
    upstream_summary: TestSuiteSummary,
    added_summary: TestSuiteSummary,
    *,
    target_dir: Path,
    waivers_path: Path,
) -> UpstreamTestSummary:
    entries, invalid_waivers = _parse_waivers_for_verify(waivers_path)
    all_upstream_ids = set(upstream_summary.all_test_ids)
    failing_ids = sorted(set(upstream_summary.failed_tests) | set(upstream_summary.error_tests))
    failing_set = set(failing_ids)

    valid_waived_ids: set[str] = set()
    unused_waivers: list[str] = []
    for entry in entries:
        if entry.test_id not in all_upstream_ids:
            invalid_waivers.append(
                f"waiver test_id {entry.test_id!r} does not match any executed upstream test"
            )
            continue
        if not _replacement_exists(
            entry.replacement_test,
            target_dir=target_dir,
            added_summary=added_summary,
        ):
            invalid_waivers.append(
                f"waiver for {entry.test_id!r} references missing or failing replacement_test "
                f"{entry.replacement_test!r}"
            )
            continue
        valid_waived_ids.add(entry.test_id)
        if entry.test_id not in failing_set:
            unused_waivers.append(entry.test_id)

    waived_failed = tuple(sorted(tid for tid in failing_ids if tid in valid_waived_ids))
    unwaived_failed = tuple(sorted(tid for tid in failing_ids if tid not in valid_waived_ids))

    upstream_passed = (
        upstream_summary.passed > 0
        and len(unwaived_failed) == 0
        and len(invalid_waivers) == 0
        and (upstream_summary.exit_code == 0 or len(waived_failed) == len(failing_ids))
    )

    return UpstreamTestSummary(
        total=upstream_summary.total,
        unmodified_passed=upstream_summary.passed,
        failed=upstream_summary.failed,
        errors=upstream_summary.errors,
        skipped=upstream_summary.skipped,
        exit_code=upstream_summary.exit_code,
        waived_failed=waived_failed,
        unwaived_failed=unwaived_failed,
        invalid_waivers=tuple(sorted(invalid_waivers)),
        unused_waivers=tuple(sorted(unused_waivers)),
        passed=upstream_passed,
    )


def _check_existing_vetting_receipt(
    receipt_path: Path,
    *,
    live_sha256: str,
) -> tuple[bool, bool | None, str]:
    if not receipt_path.is_file():
        return (False, None, "no vetting.json present")
    try:
        receipt = load_vetting_receipt(receipt_path)
    except ValueError as exc:
        return (True, False, f"invalid vetting.json: {exc}")
    if not receipt.passed:
        return (True, False, "vetting.json records passed != true")
    if receipt.policy_version != VETTING_POLICY_VERSION:
        return (
            True,
            False,
            f"vetting.json was issued under {receipt.policy_version!r}, but the rules are now "
            f"{VETTING_POLICY_VERSION!r}; review the source and issue a new receipt",
        )
    if receipt.tree_sha256 != live_sha256:
        return (
            True,
            False,
            f"stale vetting.json tree_sha256 ({receipt.tree_sha256}) != live ({live_sha256})",
        )
    return (True, True, "vetting.json matches live tree_sha256 with passed=true")


def _run_swap_check(check: SwapCheckSpec, *, target_dir: Path) -> SwapCheckReport:
    resolved_mappings: dict[str, Path | str] = {}
    for orig, repl in check.mappings.items():
        candidate = target_dir / repl
        resolved_mappings[orig] = candidate if candidate.exists() else repl

    command: list[str] = []
    for idx, token in enumerate(check.command):
        if token == "{python}" or (idx == 0 and token in {"python", "python3"}):
            command.append(sys.executable)
        else:
            command.append(token)

    try:
        result = run_with_swap(
            resolved_mappings,
            command,
            cwd=target_dir,
            capture_output=True,
        )
    except (ValueError, FileNotFoundError, ModuleNotFoundError) as exc:
        return SwapCheckReport(
            name=check.name,
            passed=False,
            verdict=SwapVerdict.FAILED,
            exit_code=2,
            hook_loaded=False,
            exercised_modules=(),
            unexercised_modules=tuple(sorted(check.mappings.keys())),
            swapped_modules={},
            detail=str(exc),
        )

    if result.ok:
        detail = "swap exercised and command exited 0"
    elif result.verdict == SwapVerdict.UNEXERCISED:
        detail = (
            f"swap unexercised (hook_loaded={result.hook_loaded}, "
            f"unexercised={list(result.unexercised_modules)})"
        )
    else:
        stderr = (result.stderr or "").strip()
        detail = stderr.splitlines()[-1] if stderr else f"command exited {result.exit_code}"

    return SwapCheckReport(
        name=check.name,
        passed=result.ok,
        verdict=result.verdict,
        exit_code=result.exit_code,
        hook_loaded=result.hook_loaded,
        exercised_modules=result.exercised_modules,
        unexercised_modules=result.unexercised_modules,
        swapped_modules=result.swapped_modules,
        detail=detail,
    )


def verify_target(
    target_dir: Path | str,
    *,
    skip_swap: bool = False,
    write_vetting: bool = False,
    write_status: bool = False,
    auditor: str = "dropin.verify",
    notes: str = "",
) -> VerifyReport:
    """Run full pure-harmlessness, upstream/added JUnit XML tests, waiver, and swap checks."""
    root = Path(target_dir).resolve()
    spec = load_target_spec(root)

    src_dir = root / "src"
    if not src_dir.is_dir():
        raise FileNotFoundError(f"target src/ directory not found: {src_dir}")

    vetting_path = root / "vetting.json"
    allowed_imports: set[str] | None = None
    if spec.allowed_imports is not None:
        allowed_imports = set(spec.allowed_imports)
    elif vetting_path.is_file():
        try:
            existing_receipt = json.loads(vetting_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing_receipt = {}
        if isinstance(existing_receipt, dict) and isinstance(
            existing_receipt.get("allowed_imports"), list
        ):
            allowed_imports = {str(item) for item in existing_receipt["allowed_imports"]}

    vetting_report = audit_harmlessness(src_dir, allowed_imports=allowed_imports)
    if write_vetting:
        receipt = vetting_report.to_receipt(auditor=auditor, notes=notes)
        vetting_path.write_text(receipt.to_json(), encoding="utf-8")

    receipt_present, receipt_matches, receipt_detail = _check_existing_vetting_receipt(
        vetting_path,
        live_sha256=vetting_report.tree_sha256,
    )
    vetting_summary = VettingCheckSummary(
        passed=vetting_report.passed,
        harmlessness_profile=vetting_report.harmlessness_profile,
        policy_version=vetting_report.policy_version,
        tree_sha256=vetting_report.tree_sha256,
        files_scanned=vetting_report.files_scanned,
        finding_count=len(vetting_report.findings),
        findings=vetting_report.findings,
        allowed_imports=vetting_report.allowed_imports,
        receipt_present=receipt_present,
        receipt_matches=receipt_matches,
        receipt_detail=receipt_detail,
    )

    upstream_dir, added_dir = resolve_target_test_dirs(root)
    tmp_dir = Path(tempfile.mkdtemp(prefix="dropin_verify_", dir=_shm_dir()))
    try:
        upstream_raw = _run_pytest_suite(
            root,
            upstream_dir,
            tmp_dir=tmp_dir,
            label="upstream",
            allow_empty=False,
        )
        added_summary = _run_pytest_suite(
            root,
            added_dir,
            tmp_dir=tmp_dir,
            label="added",
            allow_empty=True,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    upstream_summary = _evaluate_upstream_with_waivers(
        upstream_raw,
        added_summary,
        target_dir=root,
        waivers_path=root / "waivers.json",
    )

    swap_reports: list[SwapCheckReport] = []
    if not skip_swap:
        for check in spec.swap_checks:
            swap_reports.append(_run_swap_check(check, target_dir=root))

    failure_reasons: list[str] = []
    if not vetting_summary.passed:
        failure_reasons.append(f"harmlessness audit failed with {vetting_summary.finding_count} finding(s)")
    if vetting_summary.receipt_matches is False:
        failure_reasons.append(vetting_summary.receipt_detail)
    if upstream_summary.total == 0:
        failure_reasons.append("upstream test suite collected 0 tests")
    elif upstream_summary.unmodified_passed == 0:
        failure_reasons.append(f"no upstream test passed ({upstream_summary.skipped} skipped)")
    if upstream_summary.unwaived_failed:
        failure_reasons.append(
            f"{len(upstream_summary.unwaived_failed)} unwaived upstream test failure(s)"
        )
    if upstream_summary.invalid_waivers:
        failure_reasons.append(f"{len(upstream_summary.invalid_waivers)} invalid waiver(s)")
    if not upstream_summary.passed and not any(
        r.startswith(("upstream test suite",)) or "upstream" in r or "waiver" in r
        for r in failure_reasons
    ):
        failure_reasons.append(f"upstream test suite exited {upstream_summary.exit_code}")
    if not added_summary.ok:
        failure_reasons.append(
            f"added test suite failed (failed={added_summary.failed}, errors={added_summary.errors})"
        )
    if not skip_swap:
        for swap_item in swap_reports:
            if not swap_item.passed:
                failure_reasons.append(f"swap check {swap_item.name!r} failed: {swap_item.detail}")

    report = VerifyReport(
        schema=STATUS_SCHEMA,
        target=spec.name,
        package_name=spec.package_name,
        harmlessness_profile=spec.harmlessness_profile,
        verified_at_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
        passed=len(failure_reasons) == 0,
        vetting=vetting_summary,
        upstream=upstream_summary,
        added=added_summary,
        swap_checks=tuple(swap_reports),
        swap_checks_skipped=skip_swap,
        failure_reasons=tuple(failure_reasons),
    )

    if write_status:
        # This file is meant to be committed.
        text = json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"
        (root / "status.json").write_text(
            scrub_local_paths(text, target_root=root, target_name=spec.name), encoding="utf-8"
        )

    return report
