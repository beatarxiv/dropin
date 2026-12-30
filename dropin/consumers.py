"""End-to-end real consumer verification and negative controls for dropin targets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .swap import SwapResult, SwapVerdict, run_with_swap

_DIFFLIB_FIXTURE_A = "first\nsecond\nthird\nfourth\n"
_DIFFLIB_FIXTURE_B = "first\nsecond\nTHIRD\nfourth\n"

_UNITTEST_PROBE_CODE = """
import json
import sys
import unittest

a = sys.argv[1]
b = sys.argv[2]
expected = sys.argv[3] if len(sys.argv) > 3 else None

tc = unittest.TestCase()
try:
    tc.assertMultiLineEqual(a, b)
except AssertionError as exc:
    actual = str(exc)
    difflib_mod = sys.modules.get("difflib")
    payload = {
        "ok": expected is None or actual == expected,
        "output": actual,
        "difflib_file": getattr(difflib_mod, "__file__", None),
        "error_type": None if (expected is None or actual == expected) else "ParityMismatch",
        "error_detail": None if (expected is None or actual == expected) else "assertMultiLineEqual diff did not match reference",
        "missing_symbol": None,
    }
    print(json.dumps(payload))
    raise SystemExit(0 if payload["ok"] else 1)
except Exception as exc:
    difflib_mod = sys.modules.get("difflib")
    payload = {
        "ok": False,
        "output": None,
        "difflib_file": getattr(difflib_mod, "__file__", None),
        "error_type": type(exc).__name__,
        "error_detail": str(exc),
        "missing_symbol": getattr(exc, "name", None),
    }
    print(json.dumps(payload))
    raise SystemExit(1)

difflib_mod = sys.modules.get("difflib")
payload = {
    "ok": False,
    "output": None,
    "difflib_file": getattr(difflib_mod, "__file__", None),
    "error_type": "NoAssertionError",
    "error_detail": "assertMultiLineEqual did not raise AssertionError on differing inputs",
    "missing_symbol": None,
}
print(json.dumps(payload))
raise SystemExit(1)
"""

_DOCTEST_UDIFF_PROBE_CODE = """
import doctest
import json
import sys

a = sys.argv[1]
b = sys.argv[2]
expected = sys.argv[3] if len(sys.argv) > 3 else None

checker = doctest.OutputChecker()
example = doctest.Example("x", a)
try:
    actual = checker.output_difference(example, b, doctest.REPORT_UDIFF)
except Exception as exc:
    difflib_mod = sys.modules.get("difflib")
    payload = {
        "ok": False,
        "output": None,
        "difflib_file": getattr(difflib_mod, "__file__", None),
        "error_type": type(exc).__name__,
        "error_detail": str(exc),
        "missing_symbol": getattr(exc, "name", None),
    }
    print(json.dumps(payload))
    raise SystemExit(1)

difflib_mod = sys.modules.get("difflib")
ok = expected is None or actual == expected
payload = {
    "ok": ok,
    "output": actual,
    "difflib_file": getattr(difflib_mod, "__file__", None),
    "error_type": None if ok else "ParityMismatch",
    "error_detail": None if ok else "doctest REPORT_UDIFF output did not match reference",
    "missing_symbol": None,
}
print(json.dumps(payload))
raise SystemExit(0 if ok else 1)
"""

_BROKEN_NDIFF_SOURCE = """
\"\"\"Deliberately broken ndiff negative-control replacement.\"\"\"


def ndiff(a, b, linejunk=None, charjunk=None):
    return ["- BROKEN_NDIFF_CONTROL\\n", "+ BROKEN_NDIFF_CONTROL\\n"]
"""


@dataclass(frozen=True)
class ConsumerCheckResult:
    name: str
    consumer: str
    swap_result: SwapResult
    passed: bool
    reference_output: str | None
    candidate_output: str | None
    error_type: str | None = None
    error_detail: str | None = None
    missing_symbol: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "consumer": self.consumer,
            "passed": self.passed,
            "swap_result": self.swap_result.to_dict(),
            "reference_output": self.reference_output,
            "candidate_output": self.candidate_output,
            "error_type": self.error_type,
            "error_detail": self.error_detail,
            "missing_symbol": self.missing_symbol,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class DifflibConsumerSuiteResult:
    candidate_path: str
    unittest_check: ConsumerCheckResult
    doctest_udiff_check: ConsumerCheckResult
    broken_ndiff_control: ConsumerCheckResult
    isolated_python_control: ConsumerCheckResult

    @property
    def controls_valid(self) -> bool:
        return (
            not self.broken_ndiff_control.passed
            and self.broken_ndiff_control.swap_result.verdict == SwapVerdict.FAILED
            and not self.isolated_python_control.passed
            and self.isolated_python_control.swap_result.hook_loaded is False
            and self.isolated_python_control.swap_result.verdict == SwapVerdict.UNEXERCISED
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_path": self.candidate_path,
            "controls_valid": self.controls_valid,
            "unittest_check": self.unittest_check.to_dict(),
            "doctest_udiff_check": self.doctest_udiff_check.to_dict(),
            "broken_ndiff_control": self.broken_ndiff_control.to_dict(),
            "isolated_python_control": self.isolated_python_control.to_dict(),
        }


def _parse_probe_json(stdout: str | None) -> dict[str, Any]:
    if not stdout:
        return {}
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for line in reversed(lines):
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def _run_reference_probe(probe_code: str, a: str, b: str) -> str:
    completed = subprocess.run(
        [sys.executable, "-c", probe_code, a, b],
        capture_output=True,
        text=True,
        check=False,
    )
    payload = _parse_probe_json(completed.stdout)
    if completed.returncode != 0 or not payload.get("ok") or not isinstance(payload.get("output"), str):
        raise RuntimeError(
            f"reference consumer probe failed (rc={completed.returncode}): {completed.stderr or completed.stdout}"
        )
    return payload["output"]


def verify_unittest_multiline_diff(
    candidate_path: Path | str,
    *,
    python_args: Sequence[str] = (),
    name: str = "unittest_assert_multiline_equal",
) -> ConsumerCheckResult:
    """Exercise CPython's unittest.TestCase.assertMultiLineEqual against a difflib candidate."""
    reference_output = _run_reference_probe(
        _UNITTEST_PROBE_CODE,
        _DIFFLIB_FIXTURE_A,
        _DIFFLIB_FIXTURE_B,
    )
    swap_result = run_with_swap(
        {"difflib": Path(candidate_path)},
        [
            sys.executable,
            *python_args,
            "-c",
            _UNITTEST_PROBE_CODE,
            _DIFFLIB_FIXTURE_A,
            _DIFFLIB_FIXTURE_B,
            reference_output,
        ],
        capture_output=True,
    )
    payload = _parse_probe_json(swap_result.stdout)
    candidate_output = payload.get("output")
    error_type = payload.get("error_type")
    error_detail = payload.get("error_detail")
    missing_symbol = payload.get("missing_symbol")

    passed = (
        swap_result.verdict == SwapVerdict.EXERCISED
        and bool(payload.get("ok"))
        and candidate_output == reference_output
    )
    if passed:
        detail = "unittest assertMultiLineEqual matched reference with swapped difflib exercised"
    elif swap_result.verdict == SwapVerdict.UNEXERCISED:
        detail = (
            f"swap was unexercised (hook_loaded={swap_result.hook_loaded}, "
            f"unexercised={list(swap_result.unexercised_modules)})"
        )
    else:
        detail = error_detail or (swap_result.stderr or "").strip() or "consumer check failed"

    return ConsumerCheckResult(
        name=name,
        consumer="unittest.TestCase.assertMultiLineEqual",
        swap_result=swap_result,
        passed=passed,
        reference_output=reference_output,
        candidate_output=candidate_output,
        error_type=error_type,
        error_detail=error_detail,
        missing_symbol=missing_symbol,
        detail=detail,
    )


def verify_doctest_udiff(
    candidate_path: Path | str,
    *,
    python_args: Sequence[str] = (),
    name: str = "doctest_report_udiff",
) -> ConsumerCheckResult:
    """Exercise CPython's doctest.OutputChecker.output_difference(REPORT_UDIFF) against a difflib candidate."""
    reference_output = _run_reference_probe(
        _DOCTEST_UDIFF_PROBE_CODE,
        _DIFFLIB_FIXTURE_A,
        _DIFFLIB_FIXTURE_B,
    )
    swap_result = run_with_swap(
        {"difflib": Path(candidate_path)},
        [
            sys.executable,
            *python_args,
            "-c",
            _DOCTEST_UDIFF_PROBE_CODE,
            _DIFFLIB_FIXTURE_A,
            _DIFFLIB_FIXTURE_B,
            reference_output,
        ],
        capture_output=True,
    )
    payload = _parse_probe_json(swap_result.stdout)
    candidate_output = payload.get("output")
    error_type = payload.get("error_type")
    error_detail = payload.get("error_detail")
    missing_symbol = payload.get("missing_symbol")

    passed = (
        swap_result.verdict == SwapVerdict.EXERCISED
        and bool(payload.get("ok"))
        and candidate_output == reference_output
    )
    if passed:
        detail = "doctest REPORT_UDIFF matched reference with swapped difflib exercised"
    elif error_type == "AttributeError" and missing_symbol:
        detail = f"slice boundary gap: AttributeError missing '{missing_symbol}'"
    elif swap_result.verdict == SwapVerdict.UNEXERCISED:
        detail = (
            f"swap was unexercised (hook_loaded={swap_result.hook_loaded}, "
            f"unexercised={list(swap_result.unexercised_modules)})"
        )
    else:
        detail = error_detail or (swap_result.stderr or "").strip() or "consumer check failed"

    return ConsumerCheckResult(
        name=name,
        consumer="doctest.OutputChecker.output_difference(REPORT_UDIFF)",
        swap_result=swap_result,
        passed=passed,
        reference_output=reference_output,
        candidate_output=candidate_output,
        error_type=error_type,
        error_detail=error_detail,
        missing_symbol=missing_symbol,
        detail=detail,
    )


def _shm_dir() -> str | None:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return str(shm)
    return None


def run_difflib_consumer_suite(candidate_path: Path | str) -> DifflibConsumerSuiteResult:
    """Run the full difflib consumer verification pair plus both required negative controls."""
    resolved = Path(candidate_path).resolve()
    unittest_check = verify_unittest_multiline_diff(resolved)
    doctest_udiff_check = verify_doctest_udiff(resolved)
    isolated_python_control = verify_unittest_multiline_diff(
        resolved,
        python_args=("-I",),
        name="negative_control_isolated_python",
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="dropin_negctrl_", dir=_shm_dir()))
    try:
        broken_file = tmp_dir / "broken_difflib.py"
        broken_file.write_text(_BROKEN_NDIFF_SOURCE, encoding="utf-8")
        broken_ndiff_control = verify_unittest_multiline_diff(
            broken_file,
            name="negative_control_broken_ndiff",
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return DifflibConsumerSuiteResult(
        candidate_path=str(resolved),
        unittest_check=unittest_check,
        doctest_udiff_check=doctest_udiff_check,
        broken_ndiff_control=broken_ndiff_control,
        isolated_python_control=isolated_python_control,
    )
